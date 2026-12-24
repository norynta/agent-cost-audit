"""Spending limits for AI agents that pay over x402.

The guard runs before the wallet signs. A payment outside the policy is never
signed. It holds no keys and moves no money.

    from agent_cost_audit.payments import PaymentGuard, PaymentPolicy

    guard = PaymentGuard("payments.db", PaymentPolicy(max_per_day_usd="5"))
    guard.attach(x402_client)

A signed authorization can be collected until it expires, even if the seller
returned an error. So a payment counts against the budget once it is signed.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import warnings
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple, Union
from urllib.parse import urlsplit

DAY_MS = 86_400_000
GENESIS = "0" * 64
_ATOMIC = re.compile(r"[0-9]{1,30}")

# x402 v1 network names and their v2 (CAIP-2) equivalents.
V1_NETWORKS = {
    "base": "eip155:8453",
    "base-sepolia": "eip155:84532",
    "ethereum": "eip155:1",
    "avalanche": "eip155:43114",
    "avalanche-fuji": "eip155:43113",
    "solana": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
    "solana-devnet": "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
}

# USDC only, valued at $1. The token's decimals come from here, never from the
# seller's response. Any other token is refused unless the policy adds it.
USDC: Dict[Tuple[str, str], int] = {
    ("eip155:8453", "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"): 6,
    ("eip155:84532", "0x036CbD53842c5426634e7929541eC2318f3dCF7e"): 6,
    ("eip155:1", "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"): 6,
    ("eip155:11155111", "0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238"): 6,
    ("eip155:43114", "0xB97EF9Ef8734C71904D8002F8b6Bc66Dd9c48a6E"): 6,
    ("eip155:43113", "0x5425890298aed601595a70AB815c96711a31Bc65"): 6,
    ("solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"): 6,
    ("solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"): 6,
}

Usd = Union[str, int, Decimal]


def _network(value: str) -> str:
    return V1_NETWORKS.get(value, value)


def _address(network: str, value: str) -> str:
    # EVM addresses ignore case. Solana addresses do not.
    return value.lower() if network.startswith("eip155:") else value


def _limit(name: str, value: Optional[Usd]) -> Optional[int]:
    """A dollar limit in millionths of a dollar, rounded down."""
    if value is None:
        return None
    if isinstance(value, (bool, float)):
        raise TypeError(f"{name}: use a string such as '0.10', not {type(value).__name__}")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{name}: {value!r} is not a dollar amount") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{name}: must be zero or more")
    return int((amount * 1_000_000).to_integral_value(ROUND_FLOOR))


def _usd(micros: int) -> str:
    text = f"{Decimal(micros) / 1_000_000:.6f}"
    whole, cents = text.split(".")
    return f"${whole}.{cents.rstrip('0').ljust(2, '0')}"


@dataclass(frozen=True)
class PaymentPolicy:
    """What an agent may pay. Limits are inclusive. ``None`` means no limit.

    ``allowed_payees=None`` allows any payee. An empty tuple allows none.
    ``extra_assets`` maps ``(network, token address)`` to the token's decimals.
    Add only tokens worth $1: the guard counts one token as one dollar.
    """

    max_per_payment_usd: Optional[Usd] = "1"
    max_per_day_usd: Optional[Usd] = "10"
    max_total_usd: Optional[Usd] = None
    max_per_payee_day_usd: Optional[Usd] = None
    allowed_payees: Optional[Tuple[str, ...]] = None
    allowed_networks: Optional[Tuple[str, ...]] = None
    max_authorization_seconds: int = 3600
    extra_assets: Mapping[Tuple[str, str], int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("allowed_payees", "allowed_networks"):
            if isinstance(getattr(self, name), str):
                raise TypeError(f"{name}: use a tuple of strings, not one string")


@dataclass(frozen=True)
class PaymentDecision:
    allowed: bool
    code: str
    message: str
    usd_micros: Optional[int] = None
    reservation: Optional[int] = None


class PaymentGuard:
    """Checks payments against a policy and records each decision.

    The ledger is one SQLite file. Every process using the same file shares its
    budget, and the budget survives restarts. Use one file per wallet, on a
    local disk the agent itself cannot write to.
    """

    def __init__(
        self,
        ledger: Union[str, Path],
        policy: Optional[PaymentPolicy] = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if str(ledger) in ("", ":memory:"):
            raise ValueError("ledger must be a file: an in-memory budget resets on restart")
        self.ledger = Path(ledger)
        self.policy = policy = policy or PaymentPolicy()
        self._clock = clock
        self._per_payment = _limit("max_per_payment_usd", policy.max_per_payment_usd)
        self._per_day = _limit("max_per_day_usd", policy.max_per_day_usd)
        self._total = _limit("max_total_usd", policy.max_total_usd)
        self._per_payee_day = _limit("max_per_payee_day_usd", policy.max_per_payee_day_usd)
        self._networks = (
            None
            if policy.allowed_networks is None
            else {_network(n) for n in policy.allowed_networks}
        )
        self._payees = None if policy.allowed_payees is None else set(policy.allowed_payees)
        self._assets: Dict[Tuple[str, str], int] = {}
        for source in (USDC, policy.extra_assets):
            for (network, asset), decimals in source.items():
                if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 36:
                    raise ValueError(f"extra_assets: bad decimals for {asset}")
                net = _network(network)
                self._assets[(net, _address(net, asset))] = decimals
        self._calls: "weakref.WeakKeyDictionary[Any, int]" = weakref.WeakKeyDictionary()
        with self._transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "seq INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL, kind TEXT NOT NULL, "
                "ref INTEGER, payee TEXT, usd_micros INTEGER, body TEXT NOT NULL, "
                "prev_hash TEXT NOT NULL, hash TEXT NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS events_kind_ts ON events (kind, ts_ms)")
            db.execute("CREATE INDEX IF NOT EXISTS events_ref ON events (ref) WHERE ref IS NOT NULL")

    # -- ledger ---------------------------------------------------------------

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        # IMMEDIATE takes the write lock before the budget is read, so two
        # processes cannot both spend the last dollar.
        db = sqlite3.connect(str(self.ledger), timeout=10, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    def _append(
        self,
        db: sqlite3.Connection,
        kind: str,
        body: Mapping[str, Any],
        *,
        ref: Optional[int] = None,
        payee: Optional[str] = None,
        usd_micros: Optional[int] = None,
    ) -> int:
        last = db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
        text = json.dumps(body, sort_keys=True, separators=(",", ":"))
        row = (seq, int(self._clock() * 1000), kind, ref, payee, usd_micros, text, prev)
        db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?)", row + (_row_hash(row),))
        return seq

    @staticmethod
    def _spent(db: sqlite3.Connection, since_ms: Optional[int] = None, payee: Optional[str] = None) -> int:
        # SUM raises on 64-bit overflow, which refuses the payment.
        query = (
            "SELECT COALESCE(SUM(usd_micros), 0) FROM events e WHERE kind='signed' AND NOT EXISTS "
            "(SELECT 1 FROM events r WHERE r.kind='released' AND r.ref=e.seq)"
        )
        args: List[Any] = []
        if since_ms is not None:
            query += " AND ts_ms > ?"
            args.append(since_ms)
        if payee is not None:
            query += " AND payee = ?"
            args.append(payee)
        return int(db.execute(query, args).fetchone()[0])

    # -- decisions ------------------------------------------------------------

    def authorize(
        self,
        *,
        network: str,
        asset: str,
        amount: str,
        payee: str,
        scheme: str = "exact",
        timeout_seconds: int = 60,
        transfer_method: Optional[str] = None,
        resource: str = "",
    ) -> PaymentDecision:
        """Check one payment. If allowed, reserve its amount in the budget.

        ``amount`` is in the token's smallest unit, as x402 sends it. Call this
        directly to guard a client that does not use the x402 Python SDK.
        """
        net = _network(str(network))
        token = _address(net, str(asset))
        to = _address(net, str(payee))
        usd, code, message = self._check(
            net, token, str(amount), to, scheme, timeout_seconds, transfer_method
        )
        body = {
            "network": net[:100],
            "asset": token[:100],
            "amount": str(amount)[:40],
            "scheme": str(scheme)[:40],
            "resource": _safe_url(resource),
        }
        with self._transaction() as db:
            if not code:
                code, message = self._check_budget(db, usd or 0, to)
            if code:
                self._append(db, "denied", dict(body, code=code), payee=to[:100])
                return PaymentDecision(False, code, message, usd)
            seq = self._append(db, "signed", body, payee=to, usd_micros=usd)
        return PaymentDecision(True, "ok", f"{_usd(usd or 0)} to {to}", usd, seq)

    def _check(
        self,
        net: str,
        token: str,
        amount: str,
        payee: str,
        scheme: str,
        timeout: Any,
        method: Optional[str],
    ) -> Tuple[Optional[int], str, str]:
        if scheme != "exact":
            return None, "scheme_not_allowed", f"scheme {scheme!r} is not a fixed-price payment"
        if method not in (None, "eip3009"):
            return None, "transfer_method_not_allowed", f"transfer method {method!r} is not allowed"
        if self._networks is not None and net not in self._networks:
            return None, "network_not_allowed", f"network {net} is not allowed"
        decimals = self._assets.get((net, token))
        if decimals is None:
            return None, "asset_not_allowed", f"token {token} on {net} is not a known dollar token"
        if self._payees is not None and payee not in {_address(net, p) for p in self._payees}:
            return None, "payee_not_allowed", f"payee {payee} is not allowed"
        if not _ATOMIC.fullmatch(amount) or int(amount) == 0:
            return None, "invalid_amount", "amount must be a positive whole number"
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            return None, "invalid_timeout", "authorization lifetime must be a positive whole number"
        if timeout > self.policy.max_authorization_seconds:
            return (
                None,
                "authorization_too_long",
                f"seller asked for {timeout}s to collect, limit is "
                f"{self.policy.max_authorization_seconds}s",
            )
        usd = int((Decimal(int(amount)).scaleb(6 - decimals)).to_integral_value(ROUND_CEILING))
        if usd > 10**15:  # a billion dollars; also keeps ledger values within 64 bits
            return None, "invalid_amount", "amount is out of range"
        if self._per_payment is not None and usd > self._per_payment:
            return (
                usd,
                "payment_limit_exceeded",
                f"{_usd(usd)} is over the {_usd(self._per_payment)} limit per payment",
            )
        return usd, "", ""

    def _check_budget(self, db: sqlite3.Connection, usd: int, payee: str) -> Tuple[str, str]:
        since = int(self._clock() * 1000) - DAY_MS
        checks = (
            ("total_limit_exceeded", "total", self._total, None, None),
            ("daily_limit_exceeded", "24-hour", self._per_day, since, None),
            ("payee_daily_limit_exceeded", "24-hour payee", self._per_payee_day, since, payee),
        )
        for code, label, limit, start, who in checks:
            if limit is None:
                continue
            spent = self._spent(db, start, who)
            if spent + usd > limit:
                return code, (
                    f"{_usd(usd)} would pass the {_usd(limit)} {label} limit "
                    f"({_usd(spent)} already used)"
                )
        return "", ""

    def release(self, reservation: int) -> bool:
        """Give back a reservation. Only safe if nothing was ever signed for it."""
        with self._transaction() as db:
            found = db.execute(
                "SELECT 1 FROM events e WHERE seq=? AND kind='signed' AND NOT EXISTS "
                "(SELECT 1 FROM events r WHERE r.kind='released' AND r.ref=e.seq)",
                (reservation,),
            ).fetchone()
            if not found:
                return False
            self._append(db, "released", {}, ref=reservation)
            return True

    # -- x402 Python SDK --------------------------------------------------------

    def attach(self, client: Any) -> Any:
        """Guard an ``x402Client`` or ``x402ClientSync``. Returns the client.

        Attach after your own before-payment hooks so the guard sees the final
        payment. If the ledger cannot be written, the payment is not signed.
        """
        from x402.schemas import AbortResult

        def before(ctx: Any) -> Any:
            req = ctx.selected_requirements
            # The v1 and v2 models name the amount differently; both have this.
            decision = self.authorize(
                network=req.network,
                asset=req.asset,
                amount=req.get_amount(),
                payee=req.pay_to,
                scheme=req.scheme,
                timeout_seconds=req.max_timeout_seconds,
                transfer_method=(req.extra or {}).get("assetTransferMethod"),
                resource=_resource(ctx),
            )
            if not decision.allowed:
                return AbortResult(reason=f"{decision.code}: {decision.message}")
            call = getattr(ctx, "call", None)
            if call is not None and decision.reservation is not None:
                self._calls[call] = decision.reservation
            return None

        def failed(ctx: Any) -> None:
            call = getattr(ctx, "call", None)
            seq = self._calls.pop(call, None) if call is not None else None
            # v1 does not say whether a signature exists, so its budget stays used.
            if seq is None or ctx.payment_required.x402_version != 2 or ctx.payment_payload is not None:
                return
            self.release(seq)

        def response(ctx: Any) -> None:
            settled = ctx.settle_response
            body = {
                "success": bool(settled and settled.success),
                "delivered": ctx.delivered,
                "transaction": str(getattr(settled, "transaction", "") or "")[:200],
            }
            try:
                with self._transaction() as db:
                    self._append(db, "response", body)
            except sqlite3.Error as exc:
                # The money has moved. Do not also lose what it bought.
                warnings.warn(f"payment response not recorded: {exc}", RuntimeWarning)

        client.on_before_payment_creation(before)
        client.on_payment_creation_failure(failed)
        client.on_payment_response(response)
        return client


def _resource(ctx: Any) -> str:
    v1 = getattr(ctx.selected_requirements, "resource", None)
    if isinstance(v1, str):
        return v1
    return str(getattr(getattr(ctx.payment_required, "resource", None), "url", "") or "")


def _safe_url(url: str) -> str:
    """Drop credentials and the query string, which may hold keys."""
    try:
        parts = urlsplit(str(url))
        host = parts.netloc.rsplit("@", 1)[-1]
        return f"{parts.scheme}://{host}{parts.path}"[:300] if host else ""
    except ValueError:
        return ""


def _row_hash(row: Tuple[Any, ...]) -> str:
    return hashlib.sha256(json.dumps(row, separators=(",", ":")).encode("utf-8")).hexdigest()


def read_ledger(path: Union[str, Path], *, now: Optional[float] = None) -> Dict[str, Any]:
    """Summarize a ledger and check its hash chain. Opens the file read-only.

    The chain shows edited, removed or reordered rows. It cannot show that the
    newest rows were cut off or the whole file rebuilt. For that, keep a copy of
    ``head`` somewhere else and compare.
    """
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"Ledger not found: {file}")
    db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        rows = db.execute(
            "SELECT seq, ts_ms, kind, ref, payee, usd_micros, body, prev_hash, hash "
            "FROM events ORDER BY seq"
        ).fetchall()
    finally:
        db.close()

    prev, broken = GENESIS, None
    for number, row in enumerate(rows, 1):
        if row[0] != number or row[7] != prev or row[8] != _row_hash(row[:8]):
            broken = number
            break
        prev = row[8]

    since = int((time.time() if now is None else now) * 1000) - DAY_MS
    released = {r[3] for r in rows if r[2] == "released"}
    signed = [r for r in rows if r[2] == "signed" and r[0] not in released]
    payees: Dict[str, int] = {}
    for r in signed:
        payees[r[4]] = payees.get(r[4], 0) + r[5]
    denied: Dict[str, int] = {}
    for r in rows:
        if r[2] == "denied":
            code = json.loads(r[6]).get("code", "unknown") if broken is None else "unverified"
            denied[code] = denied.get(code, 0) + 1
    return {
        "intact": broken is None,
        "first_bad_row": broken,
        "head": rows[-1][8] if rows else GENESIS,
        "events": len(rows),
        "payments": len(signed),
        "total_usd": _usd(sum(r[5] for r in signed)),
        "last_24h_usd": _usd(sum(r[5] for r in signed if r[1] > since)),
        "by_payee_usd": {k: _usd(v) for k, v in sorted(payees.items(), key=lambda i: -i[1])},
        "denied": denied,
    }
