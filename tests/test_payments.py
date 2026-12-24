import asyncio
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from agent_cost_audit.cli import main
from agent_cost_audit.payments import USDC, PaymentGuard, PaymentPolicy, read_ledger

try:
    import x402  # noqa: F401
    from eth_account import Account

    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False

BASE = "eip155:8453"
TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SHOP = "0x" + "Ab" * 20
OTHER = "0x" + "cd" * 20


def _spend_dime(path):
    guard = PaymentGuard(path, PaymentPolicy(max_per_day_usd="1"))
    return guard.authorize(network=BASE, asset=TOKEN, amount="100000", payee=SHOP).allowed


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pay.db"
        self.now = 1_800_000_000.0

    def guard(self, **policy):
        return PaymentGuard(self.path, PaymentPolicy(**policy), clock=lambda: self.now)

    def pay(self, guard, amount="100000", **kw):
        args = dict(network=BASE, asset=TOKEN, amount=amount, payee=SHOP)
        args.update(kw)
        return guard.authorize(**args)


class PolicyTest(Base):
    def test_limits_are_inclusive(self):
        g = self.guard(max_per_payment_usd="0.10", max_per_day_usd="0.20")
        self.assertEqual(self.pay(g, "100001").code, "payment_limit_exceeded")
        self.assertTrue(self.pay(g).allowed)
        self.assertTrue(self.pay(g).allowed)
        self.assertEqual(self.pay(g, "1").code, "daily_limit_exceeded")

    def test_day_rolls_but_total_does_not(self):
        g = self.guard(max_per_day_usd="0.10", max_total_usd="0.20")
        self.assertTrue(self.pay(g).allowed)
        self.assertFalse(self.pay(g).allowed)
        self.now += 86_401
        self.assertTrue(self.pay(g).allowed)
        self.now += 86_401
        self.assertEqual(self.pay(g, "1").code, "total_limit_exceeded")

    def test_budget_survives_restart(self):
        self.assertTrue(self.pay(self.guard(max_per_day_usd="0.10")).allowed)
        self.assertFalse(self.pay(self.guard(max_per_day_usd="0.10")).allowed)

    def test_payee_rules_ignore_evm_case(self):
        g = self.guard(allowed_payees=(SHOP.upper().replace("0X", "0x"),), max_per_payee_day_usd="0.10")
        self.assertTrue(self.pay(g, payee=SHOP.lower()).allowed)
        self.assertEqual(self.pay(g, "1").code, "payee_daily_limit_exceeded")
        self.assertEqual(self.pay(g, payee=OTHER).code, "payee_not_allowed")
        self.assertEqual(self.pay(self.guard(allowed_payees=())).code, "payee_not_allowed")

    def test_refuses_what_it_cannot_value(self):
        g = self.guard(max_per_payment_usd=None, max_per_day_usd=None)
        cases = {
            "asset_not_allowed": dict(asset=OTHER),
            "scheme_not_allowed": dict(scheme="upto"),
            "transfer_method_not_allowed": dict(transfer_method="permit2"),
            "authorization_too_long": dict(timeout_seconds=315_360_000),
            "invalid_timeout": dict(timeout_seconds=0),
        }
        for code, kw in cases.items():
            self.assertEqual(self.pay(g, **kw).code, code)
        for amount in ("0", "-5", "1.5", "1e9", "", " 1", "\u0661", "9" * 25, "9" * 31):
            self.assertEqual(self.pay(g, amount).code, "invalid_amount", amount)
        # A real token's address on the wrong chain is a different token.
        self.assertEqual(self.pay(g, network="eip155:1").code, "asset_not_allowed")

    def test_v1_network_name_shares_the_rules(self):
        g = self.guard(allowed_networks=("base",))
        self.assertTrue(self.pay(g).allowed)
        self.assertTrue(self.pay(g, network="base").allowed)

    def test_extra_asset_decimals_round_up(self):
        g = self.guard(extra_assets={("eip155:4326", OTHER): 18})
        self.assertEqual(self.pay(g, "1", network="eip155:4326", asset=OTHER).usd_micros, 1)

    def test_release_only_once(self):
        g = self.guard(max_per_day_usd="0.10")
        d = self.pay(g)
        self.assertTrue(g.release(d.reservation))
        self.assertFalse(g.release(d.reservation))
        self.assertTrue(self.pay(g).allowed)
        self.assertFalse(self.pay(g).allowed)

    def test_bad_config_fails_early(self):
        with self.assertRaises(TypeError):
            self.guard(max_per_day_usd=0.1)
        with self.assertRaises(ValueError):
            self.guard(max_per_day_usd="-1")
        with self.assertRaises(ValueError):
            self.guard(max_per_day_usd="NaN")
        with self.assertRaises(TypeError):
            self.guard(allowed_payees=SHOP)
        with self.assertRaises(ValueError):
            PaymentGuard(":memory:")

    def test_processes_cannot_overspend_together(self):
        with ProcessPoolExecutor(8) as pool:
            results = list(pool.map(_spend_dime, [str(self.path)] * 40))
        self.assertEqual(sum(results), 10)
        self.assertTrue(read_ledger(self.path)["intact"])


class LedgerTest(Base):
    def test_report_and_tamper_check(self):
        g = self.guard(max_per_day_usd="0.25")
        self.pay(g, resource="https://user:pw@api.example.com/data?key=secret")
        self.pay(g, payee=OTHER)
        self.pay(g)
        report = read_ledger(self.path, now=self.now)
        self.assertTrue(report["intact"])
        self.assertEqual((report["payments"], report["total_usd"]), (2, "$0.20"))
        self.assertEqual(report["denied"], {"daily_limit_exceeded": 1})
        self.assertNotIn(b"secret", self.path.read_bytes())
        self.assertNotIn(b"user:pw", self.path.read_bytes())

        db = sqlite3.connect(self.path)
        db.execute("UPDATE events SET usd_micros=1 WHERE seq=2")
        db.commit()
        db.close()
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["payments", str(self.path)]), 1)
        self.assertEqual(json.loads(out.getvalue())["first_bad_row"], 2)

    def test_missing_ledger_is_not_created(self):
        self.assertEqual(main(["payments", str(self.path)]), 2)
        self.assertFalse(self.path.exists())


@unittest.skipUnless(HAVE_SDK, "x402 SDK not installed")
class SdkTest(Base):
    """Runs the real SDK with a throwaway key. Nothing is sent to any network."""

    def required(self, amount="100000", version=2, **kw):
        from x402.schemas import PaymentRequired, PaymentRequirements
        from x402.schemas.v1 import PaymentRequiredV1, PaymentRequirementsV1

        extra = {"name": "USD Coin", "version": "2"}
        if version == 1:
            req = PaymentRequirementsV1(
                scheme="exact", network="base", max_amount_required=amount, asset=TOKEN,
                resource="https://api.example.com/v1", pay_to=SHOP, max_timeout_seconds=60, extra=extra)
            return PaymentRequiredV1(x402_version=1, accepts=[req])
        args = dict(scheme="exact", network=BASE, asset=TOKEN, amount=amount, pay_to=SHOP,
                    max_timeout_seconds=60, extra=extra)
        args.update(kw)
        return PaymentRequired(x402_version=2, accepts=[PaymentRequirements(**args)])

    def client(self, guard, cls=None, signer=None):
        from x402 import x402ClientSync
        from x402.mechanisms.evm.exact import ExactEvmScheme
        from x402.mechanisms.evm.exact.v1.client import ExactEvmSchemeV1

        signer = signer or Account.create()
        c = (cls or x402ClientSync)()
        c.register(BASE, ExactEvmScheme(signer))
        c.register_v1("base", ExactEvmSchemeV1(signer))
        return guard.attach(c)

    def test_signs_within_budget_then_stops(self):
        from x402.schemas import PaymentAbortedError

        c = self.client(self.guard(max_per_day_usd="0.20"))
        self.assertTrue(c.create_payment_payload(self.required()).payload["signature"])
        self.assertTrue(c.create_payment_payload(self.required(version=1)).payload["signature"])
        for version in (1, 2):
            with self.assertRaisesRegex(PaymentAbortedError, "daily_limit_exceeded"):
                c.create_payment_payload(self.required(version=version))

    def test_async_burst_cannot_overspend(self):
        from x402 import x402Client

        c = self.client(self.guard(max_per_day_usd="0.50"), x402Client)

        async def burst():
            return await asyncio.gather(
                *(c.create_payment_payload(self.required()) for _ in range(20)), return_exceptions=True)

        results = asyncio.run(burst())
        self.assertEqual(sum(not isinstance(r, Exception) for r in results), 5)

    def test_failed_signing_returns_the_budget(self):
        class Broken:
            address = SHOP

            def sign_typed_data(self, *a, **k):
                raise RuntimeError("wallet offline")

        g = self.guard()
        with self.assertRaisesRegex(RuntimeError, "wallet offline"):
            self.client(g, signer=Broken()).create_payment_payload(self.required())
        self.assertEqual(read_ledger(self.path)["payments"], 0)

    def test_failure_after_signing_keeps_the_budget_used(self):
        c = self.client(self.guard())

        def boom(ctx):
            raise RuntimeError("after")

        c.on_after_payment_creation(boom)
        for version in (1, 2):
            with self.assertRaisesRegex(RuntimeError, "after"):
                c.create_payment_payload(self.required(version=version))
        self.assertEqual(read_ledger(self.path)["payments"], 2)

    def test_unwritable_ledger_blocks_signing(self):
        c = self.client(self.guard())
        self.path.write_bytes(b"not a database" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            c.create_payment_payload(self.required())

    def test_known_tokens_match_the_sdk(self):
        from x402.mechanisms.evm.default_assets import DEFAULT_ASSETS
        try:
            from x402.mechanisms.svm import constants as svm
        except ImportError:
            self.skipTest("x402[svm] not installed")

        for (network, asset), decimals in USDC.items():
            if network.startswith("eip155:"):
                self.assertIn((asset, decimals), [(a["asset"], a["decimals"]) for a in DEFAULT_ASSETS[network]])
            else:
                self.assertIn(asset, (svm.USDC_MAINNET_ADDRESS, svm.USDC_DEVNET_ADDRESS))

    def test_http_round_trip_records_the_response(self):
        import httpx
        from x402 import x402Client
        from x402.http.clients.httpx import x402AsyncTransport
        from x402.http.utils import encode_payment_required_header, encode_payment_response_header
        from x402.schemas import SettleResponse

        paid = []

        def server(request):
            if "payment-signature" not in request.headers:
                return httpx.Response(402, headers={
                    "PAYMENT-REQUIRED": encode_payment_required_header(self.required())})
            paid.append(1)
            settled = SettleResponse(success=True, transaction="0xabc", network=BASE, payer=SHOP)
            return httpx.Response(200, text="data", headers={
                "PAYMENT-RESPONSE": encode_payment_response_header(settled)})

        async def run():
            c = self.client(self.guard(max_per_day_usd="0.10"), x402Client)
            async with httpx.AsyncClient(
                transport=x402AsyncTransport(c, httpx.MockTransport(server))) as http:
                self.assertEqual((await http.get("https://api.example.com/x")).text, "data")
                with self.assertRaisesRegex(Exception, "daily_limit_exceeded"):
                    await http.get("https://api.example.com/x")

        asyncio.run(run())
        self.assertEqual(len(paid), 1)
        self.assertIn(b"0xabc", self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
