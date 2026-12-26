"""
Norynta AI — In-Line Agent Runtime Circuit Breaker & Spend Proxy.

Drop-in OpenAI/Anthropic-compatible HTTP reverse proxy with zero external
dependencies (Python 3.9+ stdlib only):
  1. Spend thresholds (--max-cost-usd, --max-session-cost-usd): reject later
     requests (HTTP 429) when recorded spend reaches the threshold.
  2. Runaway Loop Circuit Breaker (--max-retries, --loop-window-sec): detects
     repeated identical prompts/tool loops and trips with HTTP 429.
  3. Deterministic JSONL Trace Log (--log-file): emits OTel-compatible JSONL
     records with SHA-256 receipts, directly auditable by `agent-cost-audit`.
  4. Live Stats Endpoint: GET /_norynta/stats and GET /_norynta/health.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from .analyzer import __version__, is_priced, limit_price_per_1m
from .cloud import SharedBudget

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        # The proxy must be able to read the reply: a compressed one would hide its cost and tool calls.
        "accept-encoding",
    }
)


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate USD cost from list prices, using the longest matching model name."""
    in_rate, out_rate = limit_price_per_1m(model, prompt_tokens)
    cost = (max(0, prompt_tokens) / 1_000_000.0) * in_rate + (
        max(0, completion_tokens) / 1_000_000.0
    ) * out_rate
    return round(cost, 8)


def _tool_result_text(content: Any) -> Any:
    """Tool output without per-call ids or cache markers, which change on every request."""
    if isinstance(content, dict):
        return {k: _tool_result_text(v) for k, v in content.items() if k not in _VOLATILE_KEYS}
    if isinstance(content, list):
        return [_tool_result_text(v) for v in content]
    return content


_VOLATILE_KEYS = frozenset({"id", "tool_use_id", "tool_call_id", "call_id", "cache_control"})


def _last_tool_step(payload: dict[str, Any]) -> list[Any] | None:
    """The newest tool calls and their results, or None if the request does not end in a tool result.

    Ids, thinking and the model's wording are left out: they differ on every turn even
    when an agent repeats exactly the same call and gets exactly the same answer.
    """
    calls: list[Any] = []
    results: list[Any] = []

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if not isinstance(msg, dict):
                return None
            role, content = msg.get("role"), msg.get("content")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        calls.append(tc.get("function") or _tool_result_text(tc))
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        calls.append([block.get("name"), block.get("input")])
                break
            if role == "tool":
                results.append(_tool_result_text(content))
            elif isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content
            ):
                results.append(_tool_result_text(content))
            else:
                return None  # new user input: not a tool loop
    elif isinstance(payload.get("input"), list):  # OpenAI Responses API
        for item in reversed(payload["input"]):
            kind = item.get("type") if isinstance(item, dict) else None
            if kind == "function_call_output":
                if calls:
                    break  # an earlier step
                results.append(_tool_result_text(item.get("output")))
            elif kind == "function_call":
                calls.append([item.get("name"), item.get("arguments")])
            elif kind != "reasoning":
                break
    return [calls, results] if calls and results else None


def fingerprint_request(path: str, payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 fingerprint for loop detection."""
    model = str(payload.get("model", "")).strip().lower()
    messages = payload.get("messages")
    tail: Any = _last_tool_step(payload)
    if tail is None:
        if isinstance(messages, list) and messages:
            # Focus on the trailing 2 messages so identical retry loops match
            tail = messages[-2:]
        elif payload.get("method") == "tools/call":  # MCP: the tool and its arguments
            tail = payload.get("params")
        else:
            tail = payload.get("input") or payload.get("prompt") or ""
    canonical = json.dumps(
        {"path": path, "model": model, "tail": tail},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def parse_sse_response(body: bytes) -> dict[str, Any] | None:
    """Rebuild the model, usage and tool names from an OpenAI or Anthropic event stream."""
    usage: dict[str, Any] = {}
    model = ""
    content: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    seen = False
    for line in body.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:].strip())
        except json.JSONDecodeError:
            continue  # includes the closing [DONE]
        if not isinstance(event, dict):
            continue
        seen = True
        # Anthropic nests the first usage in "message", the OpenAI Responses API in "response".
        for part in (event, event.get("message"), event.get("response")):
            if isinstance(part, dict):
                model = str(part.get("model") or model)
                if isinstance(part.get("usage"), dict):
                    usage.update({k: v for k, v in part["usage"].items() if v is not None})
        block = event.get("content_block")
        if isinstance(block, dict):
            content.append(block)
        item = event.get("item")
        if event.get("type") == "response.output_item.added" and isinstance(item, dict):
            content.append(item)
        for choice in event.get("choices") or []:
            delta = choice.get("delta") if isinstance(choice, dict) else None
            for tc in (delta or {}).get("tool_calls") or []:
                if isinstance(tc, dict):
                    tool_calls.append(tc)
    if not seen:
        return None
    return {
        "model": model,
        "usage": usage,
        "content": content,
        "choices": [{"message": {"tool_calls": tool_calls}}],
    }


def cache_cost_usd(model: str, response_json: dict[str, Any]) -> float:
    """Anthropic reports cached prompt tokens outside input_tokens. Price them at list multiples.

    Writes cost 1.25x input (2x for the one-hour cache). Reads are counted at 0.1x, the
    highest Anthropic rate, so newer models with cheaper reads are slightly overstated.
    """
    usage = response_json.get("usage")
    if not isinstance(usage, dict):
        return 0.0
    read = int(usage.get("cache_read_input_tokens") or 0)
    write = int(usage.get("cache_creation_input_tokens") or 0)
    if not read and not write:
        return 0.0
    detail = usage.get("cache_creation")
    hour = int(detail.get("ephemeral_1h_input_tokens") or 0) if isinstance(detail, dict) else 0
    prompt = int(usage.get("input_tokens") or 0) + read + write
    in_rate = limit_price_per_1m(model, prompt)[0]
    return round((read * 0.1 + (write - hour) * 1.25 + hour * 2.0) * in_rate / 1_000_000.0, 8)


def extract_usage(response_json: dict[str, Any]) -> tuple[int, int]:
    """Extract (prompt_tokens, completion_tokens) from OpenAI or Anthropic JSON."""
    usage = response_json.get("usage")
    if not isinstance(usage, dict):
        return (0, 0)
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return (max(0, prompt), max(0, completion))


@dataclass
class ProxyConfig:
    upstream_url: str = "https://api.openai.com"
    host: str = "127.0.0.1"
    port: int = 8787
    max_cost_usd: float | None = None
    max_session_cost_usd: float | None = None
    max_retries: int = 10
    loop_window_sec: float = 300.0
    timeout_sec: float = 120.0
    log_file: Path | None = None
    blocked_tools: tuple[str, ...] = ()
    shared_budget: SharedBudget | None = None


def extract_requested_tools(payload: dict[str, Any]) -> list[str]:
    """Extract tool names from MCP JSON-RPC `tools/call` requests."""
    if payload.get("method") == "tools/call":
        params = payload.get("params")
        if isinstance(params, dict) and params.get("name"):
            return [str(params["name"])]
    return []


def extract_response_tools(response_json: dict[str, Any]) -> list[str]:
    """Extract tool names from OpenAI `tool_calls` or Anthropic `tool_use` responses."""
    found: list[str] = []
    # OpenAI Chat Completions format
    choices = response_json.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            msg = choice.get("message")
            if not isinstance(msg, dict):
                continue
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if isinstance(tc, dict):
                        fn = tc.get("function")
                        if isinstance(fn, dict) and fn.get("name"):
                            found.append(str(fn["name"]))
            fn_call = msg.get("function_call")
            if isinstance(fn_call, dict) and fn_call.get("name"):
                found.append(str(fn_call["name"]))
    # Anthropic Messages format, then the OpenAI Responses API
    for content in (response_json.get("content"), response_json.get("output")):
        if not isinstance(content, list):
            continue
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") in ("tool_use", "function_call")
                and block.get("name")
            ):
                found.append(str(block["name"]))
    return found


def match_blocked_tool(tool_names: list[str], patterns: tuple[str, ...]) -> str | None:
    """Return the first tool name matching any glob pattern in `patterns`, else None."""
    if not patterns or not tool_names:
        return None
    for tool in tool_names:
        t_low = tool.strip().lower()
        for pat in patterns:
            p_low = pat.strip().lower()
            if p_low and fnmatch.fnmatch(t_low, p_low):
                return tool
    return None


@dataclass
class GuardDecision:
    allowed: bool
    reason: str = ""
    code: str = ""
    message: str = ""
    fingerprint: str = ""


class BudgetGuard:
    """Thread-safe runtime spend threshold and runaway-loop circuit breaker."""

    def __init__(self, config: ProxyConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self.started_at = time.time()
        self.total_cost_usd: float = 0.0
        self.estimated_saved_usd: float = 0.0
        self.session_costs: dict[str, float] = defaultdict(float)
        self.requests_total: int = 0
        self.requests_allowed: int = 0
        self.blocked_budget: int = 0
        self.blocked_loops: int = 0
        self.blocked_tools: int = 0
        self.upstream_errors: int = 0
        self._fp_timestamps: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._fp_last_cost: dict[str, float] = {}
        self._unpriced: set[str] = set()

    def check_request(self, session_id: str, path: str, payload: dict[str, Any]) -> GuardDecision:
        """Check recorded spend and runaway-loop rules before forwarding upstream."""
        now = time.time()
        fp = fingerprint_request(path, payload)

        with self._lock:
            self.requests_total += 1

            # 0. Inbound MCP tools/call firewall
            req_tools = extract_requested_tools(payload)
            blocked_tool = match_blocked_tool(req_tools, self.config.blocked_tools)
            if blocked_tool is not None:
                self.blocked_tools += 1
                return GuardDecision(
                    allowed=False,
                    reason="tool_blocked",
                    code="norynta_tool_blocked",
                    message=(
                        f"Norynta tool firewall blocked MCP tool call '{blocked_tool}' "
                        f"matching policy {list(self.config.blocked_tools)}."
                    ),
                    fingerprint=fp,
                )

            # 1. Process spend threshold
            if (
                self.config.max_cost_usd is not None
                and self.total_cost_usd >= self.config.max_cost_usd
            ):
                self.blocked_budget += 1
                est = self._fp_last_cost.get(fp, 0.01)
                self.estimated_saved_usd = round(self.estimated_saved_usd + est, 6)
                return GuardDecision(
                    allowed=False,
                    reason="budget_exceeded",
                    code="norynta_budget_exceeded",
                    message=(
                        f"Norynta runtime spend threshold reached: "
                        f"${self.total_cost_usd:.4f} >= ${self.config.max_cost_usd:.4f} max_cost_usd."
                    ),
                    fingerprint=fp,
                )

            # 2. Per-session spend threshold
            sess_cost = self.session_costs.get(session_id, 0.0)
            if (
                self.config.max_session_cost_usd is not None
                and sess_cost >= self.config.max_session_cost_usd
            ):
                self.blocked_budget += 1
                est = self._fp_last_cost.get(fp, 0.01)
                self.estimated_saved_usd = round(self.estimated_saved_usd + est, 6)
                return GuardDecision(
                    allowed=False,
                    reason="session_budget_exceeded",
                    code="norynta_session_budget_exceeded",
                    message=(
                        f"Norynta session '{session_id}' spend threshold reached: "
                        f"${sess_cost:.4f} >= ${self.config.max_session_cost_usd:.4f}."
                    ),
                    fingerprint=fp,
                )

            # 3. Runaway retry / identical-prompt loop breaker
            if self.config.max_retries > 0:
                key = (session_id, fp)
                q = self._fp_timestamps[key]
                cutoff = now - self.config.loop_window_sec
                while q and q[0] < cutoff:
                    q.popleft()
                if len(q) >= self.config.max_retries:
                    self.blocked_loops += 1
                    est = self._fp_last_cost.get(fp, 0.01)
                    self.estimated_saved_usd = round(self.estimated_saved_usd + est, 6)
                    return GuardDecision(
                        allowed=False,
                        reason="loop_detected",
                        code="norynta_loop_detected",
                        message=(
                            f"Norynta circuit breaker tripped: identical request repeated "
                            f"{len(q)} times within {int(self.config.loop_window_sec)}s "
                            f"(limit: {self.config.max_retries})."
                        ),
                        fingerprint=fp,
                    )
                q.append(now)

            self.requests_allowed += 1
            return GuardDecision(allowed=True, fingerprint=fp)

    def record_completion(
        self,
        *,
        session_id: str,
        model: str,
        fingerprint: str,
        prompt_tokens: int,
        completion_tokens: int,
        status_code: int,
        explicit_cost_usd: float | None = None,
        extra_cost_usd: float = 0.0,
    ) -> float:
        cost = (
            explicit_cost_usd
            if explicit_cost_usd is not None
            else round(estimate_cost_usd(model, prompt_tokens, completion_tokens) + extra_cost_usd, 8)
        )
        with self._lock:
            if cost > 0 and explicit_cost_usd is None and not is_priced(model) and model not in self._unpriced:
                self._unpriced.add(model)
                sys.stderr.write(
                    f"No price for model {model!r}: counting it at ${estimate_cost_usd(model, 10**6, 0):g} in, "
                    f"${estimate_cost_usd(model, 0, 10**6):g} out per 1M tokens. Set yours with --price MODEL=IN,OUT\n"
                )
            self.total_cost_usd = round(self.total_cost_usd + cost, 8)
            self.session_costs[session_id] = round(self.session_costs[session_id] + cost, 8)
            if cost > 0:
                self._fp_last_cost[fingerprint] = cost
            if status_code >= 400:
                self.upstream_errors += 1
        if status_code == 429 or status_code >= 500:
            self.forget_attempt(session_id, fingerprint)
        return cost

    def forget_attempt(self, session_id: str, fingerprint: str) -> None:
        """Do not count a call the provider never answered: SDKs resend those by themselves."""
        with self._lock:
            attempts = self._fp_timestamps.get((session_id, fingerprint))
            if attempts:
                attempts.pop()

    def write_log(self, record: dict[str, Any]) -> None:
        if self.config.log_file is None:
            return
        receipt_src = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record_with_receipt = dict(record)
        record_with_receipt["receipt_sha256"] = hashlib.sha256(receipt_src).hexdigest()
        line = json.dumps(record_with_receipt, separators=(",", ":")) + "\n"
        with self._lock:
            if self.config.log_file.parent and not self.config.log_file.parent.exists():
                self.config.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.config.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def check_response_tools(self, response_json: dict[str, Any]) -> str | None:
        """Inspect upstream LLM response for blocked tool_calls / tool_use."""
        resp_tools = extract_response_tools(response_json)
        blocked = match_blocked_tool(resp_tools, self.config.blocked_tools)
        if blocked is not None:
            with self._lock:
                self.blocked_tools += 1
        return blocked

    def count_shared_refusal(self) -> None:
        with self._lock:
            self.blocked_budget += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "service": "norynta-agent-runtime-proxy",
                "version": __version__,
                "control_plane": "https://mcpgate.norynta.com",
                "uptime_sec": round(time.time() - self.started_at, 2),
                "upstream_url": self.config.upstream_url,
                "requests_total": self.requests_total,
                "requests_allowed": self.requests_allowed,
                "blocked_budget": self.blocked_budget,
                "blocked_loops": self.blocked_loops,
                "blocked_tools": self.blocked_tools,
                "upstream_errors": self.upstream_errors,
                "total_cost_usd": round(self.total_cost_usd, 6),
                "estimated_saved_usd": round(self.estimated_saved_usd, 6),
                "max_cost_usd": self.config.max_cost_usd,
                "max_session_cost_usd": self.config.max_session_cost_usd,
                "max_retries": self.config.max_retries,
                "loop_window_sec": self.config.loop_window_sec,
                "blocked_tool_patterns": list(self.config.blocked_tools),
            }


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Norynta Runtime — Live Spend &amp; Tool Firewall</title>
<style>
:root{--bg:#070b12;--card:#0d1421;--border:#1e293b;--text:#e2e8f0;--muted:#94a3b8;--cyan:#38bdf8;--green:#10b981;--red:#ef4444;--amber:#f59e0b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:ui-sans-serif,system-ui,-apple-system,sans-serif;line-height:1.5}
.wrap{max-width:960px;margin:0 auto;padding:24px 18px}.top{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:20px}
.badge{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;background:rgba(16,185,129,.15);color:var(--green);border:1px solid rgba(16,185,129,.4)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px}
.k{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}.v{font-size:26px;font-weight:800;margin-top:4px}
.bar{height:10px;background:#111c2d;border-radius:999px;overflow:hidden;margin-top:10px}.fill{height:100%;background:linear-gradient(90deg,var(--cyan),var(--green));width:0%;transition:width .3s}
.cta{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;border-color:rgba(56,189,248,.45);background:linear-gradient(135deg,rgba(14,165,233,.08),rgba(16,185,129,.08))}
.btn{display:inline-block;padding:9px 15px;border-radius:8px;font-weight:700;font-size:13px;text-decoration:none;background:var(--cyan);color:#041019}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:var(--cyan)}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div><strong style="font-size:20px;">Norynta Runtime</strong> <span class="badge" id="ver">LIVE</span></div>
    <div style="font-size:12px;color:var(--muted)">Polling <code>/_norynta/stats</code> every 2s</div>
  </div>
  <div class="grid">
    <div class="card"><div class="k">Recorded Spend</div><div class="v" id="cost">$0.00</div><div class="bar"><div class="fill" id="bar"></div></div><div style="font-size:12px;color:var(--muted);margin-top:6px" id="cap">No threshold configured</div><small>In-flight costs can exceed the threshold.</small></div>
    <div class="card"><div class="k">Estimated Saved</div><div class="v" style="color:var(--green)" id="saved">$0.00</div><div style="font-size:12px;color:var(--muted);margin-top:6px">Blocked before upstream</div></div>
    <div class="card"><div class="k">Loops Killed (429)</div><div class="v" style="color:var(--amber)" id="loops">0</div><div style="font-size:12px;color:var(--muted);margin-top:6px" id="budget">Budget blocks: 0</div></div>
    <div class="card"><div class="k">Tools Blocked (403)</div><div class="v" style="color:var(--red)" id="tools">0</div><div style="font-size:12px;color:var(--muted);margin-top:6px" id="reqs">Requests: 0</div></div>
  </div>
  <div class="card" style="margin-bottom:16px">
    <div class="k">Active Policy</div>
    <div style="margin-top:8px;font-size:13px;color:var(--muted)">
      Upstream: <code id="up">-</code> &nbsp;|&nbsp; Blocked Tools: <code id="pat">none</code> &nbsp;|&nbsp; Uptime: <code id="uptime">0s</code>
    </div>
  </div>
  <div class="card cta">
    <div>
      <strong>Need help reviewing team spending and tool policies?</strong>
      <div style="font-size:13px;color:var(--muted)">Compare tool permissions with MCPGate or track costs across agents with Runtime Cloud Team.</div>
    </div>
    <a class="btn" href="https://mcpgate.norynta.com/?utm_source=runtime_ui&utm_medium=local_dashboard" target="_blank" rel="noopener noreferrer">MCPGate Team Guard ($149/mo) &rarr;</a>
    <a class="btn" href="https://runtime.norynta.com/request/team?utm_source=local-dashboard" target="_blank" rel="noopener noreferrer">Runtime Team ($499/mo) &rarr;</a>
  </div>
</div>
<script>
async function tick(){
  try{
    const s = await (await fetch('/_norynta/stats')).json();
    document.getElementById('ver').textContent = 'v' + (s.version || '');
    document.getElementById('cost').textContent = '$' + Number(s.total_cost_usd||0).toFixed(4);
    document.getElementById('saved').textContent = '$' + Number(s.estimated_saved_usd||0).toFixed(4);
    document.getElementById('loops').textContent = s.blocked_loops || 0;
    document.getElementById('budget').textContent = 'Budget blocks: ' + (s.blocked_budget || 0);
    document.getElementById('tools').textContent = s.blocked_tools || 0;
    document.getElementById('reqs').textContent = 'Requests: ' + (s.requests_total || 0);
    document.getElementById('up').textContent = s.upstream_url || '-';
    document.getElementById('pat').textContent = (s.blocked_tool_patterns||[]).join(', ') || 'none';
    document.getElementById('uptime').textContent = (s.uptime_sec||0) + 's';
    const total = Number(s.total_cost_usd || 0);
    const limit = s.max_cost_usd;
    const reached = limit != null && total >= limit;
    const pct = limit == null ? 0 : reached ? 100 : 100 * total / limit;
    document.getElementById('bar').style.width = pct.toFixed(1) + '%';
    const usd = n => '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 8 });
    const status = reached ? (total > limit ? ' · ' + usd(total-limit) + ' over' : ' · reached') : '';
    document.getElementById('cap').textContent = limit == null
      ? 'No threshold configured'
      : 'Threshold: ' + usd(limit) + status;
  }catch(e){}
}
tick(); setInterval(tick, 2000);
</script>
</body>
</html>
"""


def _make_handler(guard: BudgetGuard) -> type[BaseHTTPRequestHandler]:
    class NoryntaProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Silence default stderr logging during tests/library runs unless desired
            return

        def _send_json(self, status: int, data: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(data, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Norynta-Runtime", __version__)
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/_norynta/health":
                self._send_json(200, {"status": "ok", "version": __version__})
                return
            if self.path == "/_norynta/stats":
                self._send_json(200, guard.stats())
                return
            if self.path in ("/_norynta/ui", "/_norynta/ui/"):
                body = _DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Norynta-Runtime", __version__)
                self.end_headers()
                self.wfile.write(body)
                return
            self._forward("GET", b"")

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b""
            session_id = self.headers.get("X-Norynta-Session") or "default"
            trace_id = self.headers.get("X-Norynta-Trace-Id") or f"tr_{uuid.uuid4().hex[:12]}"

            payload: dict[str, Any] = {}
            if raw_body:
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                    if isinstance(parsed, dict):
                        payload = parsed
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = {}

            model = str(payload.get("model") or "unknown")
            decision = guard.check_request(session_id=session_id, path=self.path, payload=payload)

            if not decision.allowed:
                guard.write_log(
                    {
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "trace_id": trace_id,
                        "span_id": f"sp_{uuid.uuid4().hex[:10]}",
                        "session_id": session_id,
                        "model": model,
                        "path": self.path,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "cost_usd": 0.0,
                        "status": "blocked",
                        "blocked_reason": decision.reason,
                        "fingerprint": decision.fingerprint,
                    }
                )
                http_status = 403 if decision.reason == "tool_blocked" else 429
                self._send_json(
                    http_status,
                    {
                        "error": {
                            "type": decision.code,
                            "code": decision.code,
                            "message": decision.message,
                        }
                    },
                    extra_headers={
                        "X-Norynta-Blocked": decision.reason,
                        # The OpenAI and Anthropic SDKs would otherwise resend a blocked call.
                        "X-Should-Retry": "false",
                    },
                )
                return

            reservation = ""
            shared = guard.config.shared_budget
            if shared is not None and payload.get("model"):
                reserved, why = shared.reserve(trace_id, payload)
                if reserved is None:
                    guard.count_shared_refusal()
                    self._send_json(
                        429,
                        {
                            "error": {
                                "type": "norynta_shared_budget",
                                "code": "norynta_shared_budget",
                                "message": f"Norynta shared budget refused this call: {why}. See {shared.url}/w",
                            }
                        },
                        extra_headers={"X-Norynta-Blocked": f"shared_{why}", "X-Should-Retry": "false"},
                    )
                    return
                reservation = reserved

            self._forward(
                "POST",
                raw_body,
                reservation=reservation,
                session_id=session_id,
                trace_id=trace_id,
                model=model,
                fingerprint=decision.fingerprint,
            )

        def _forward(
            self,
            method: str,
            raw_body: bytes,
            *,
            session_id: str = "default",
            trace_id: str = "",
            model: str = "unknown",
            fingerprint: str = "",
            reservation: str = "",
        ) -> None:
            base = guard.config.upstream_url.rstrip("/") + "/"
            target_url = urljoin(base, self.path.lstrip("/"))

            fwd_headers: dict[str, str] = {}
            for k, v in self.headers.items():
                if k.lower() not in HOP_BY_HOP_HEADERS:
                    fwd_headers[k] = v

            req = urllib.request.Request(
                target_url,
                data=raw_body if method == "POST" else None,
                headers=fwd_headers,
                method=method,
            )

            status_code = 502
            resp_body = b""
            resp_headers: list[tuple[str, str]] = []

            try:
                with urllib.request.urlopen(req, timeout=guard.config.timeout_sec) as resp:
                    status_code = resp.status
                    resp_body = resp.read()
                    resp_headers = list(resp.headers.items())
            except urllib.error.HTTPError as err:
                status_code = err.code
                resp_body = err.read()
                resp_headers = list(err.headers.items()) if err.headers else []
            except urllib.error.URLError as err:
                guard.forget_attempt(session_id, fingerprint)
                if guard.config.shared_budget is not None:
                    guard.config.shared_budget.settle(
                        reservation, cost_usd=0.0, tokens_in=0, tokens_out=0, model=model, status="error"
                    )
                self._send_json(
                    502,
                    {
                        "error": {
                            "type": "norynta_upstream_error",
                            "code": "norynta_upstream_error",
                            "message": f"Upstream unreachable: {err.reason}",
                        }
                    },
                )
                return

            prompt_tokens = 0
            completion_tokens = 0
            resp_model = model
            parsed_resp_obj: dict[str, Any] | None = None
            if method == "POST" and resp_body:
                try:
                    parsed_resp = json.loads(resp_body.decode("utf-8"))
                    if isinstance(parsed_resp, dict):
                        parsed_resp_obj = parsed_resp
                        prompt_tokens, completion_tokens = extract_usage(parsed_resp)
                        if parsed_resp.get("model"):
                            resp_model = str(parsed_resp["model"])
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed_resp_obj = parse_sse_response(resp_body)
                    if parsed_resp_obj is not None:
                        prompt_tokens, completion_tokens = extract_usage(parsed_resp_obj)
                        resp_model = parsed_resp_obj["model"] or model

            cost_usd = 0.0
            if method == "POST":
                cost_usd = guard.record_completion(
                    session_id=session_id,
                    model=resp_model,
                    fingerprint=fingerprint,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    status_code=status_code,
                    extra_cost_usd=cache_cost_usd(resp_model, parsed_resp_obj or {}),
                )
                blocked_resp_tool = (
                    guard.check_response_tools(parsed_resp_obj)
                    if parsed_resp_obj is not None
                    else None
                )
                # A good answer without usage data has an unknown cost, so it stays charged at the estimate.
                if guard.config.shared_budget is not None and (cost_usd > 0 or status_code >= 400):
                    guard.config.shared_budget.settle(
                        reservation,
                        cost_usd=cost_usd,
                        tokens_in=prompt_tokens,
                        tokens_out=completion_tokens,
                        model=resp_model,
                        status="blocked" if blocked_resp_tool is not None else "ok" if status_code < 400 else "error",
                    )
                if blocked_resp_tool is not None:
                    guard.write_log(
                        {
                            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "trace_id": trace_id or f"tr_{uuid.uuid4().hex[:12]}",
                            "span_id": f"sp_{uuid.uuid4().hex[:10]}",
                            "session_id": session_id,
                            "model": resp_model,
                            "path": self.path,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "cost_usd": cost_usd,
                            "status": "blocked",
                            "blocked_reason": "tool_blocked",
                            "blocked_tool": blocked_resp_tool,
                            "fingerprint": fingerprint,
                        }
                    )
                    self._send_json(
                        403,
                        {
                            "error": {
                                "type": "norynta_tool_blocked",
                                "code": "norynta_tool_blocked",
                                "message": (
                                    f"Norynta tool firewall intercepted unauthorized tool call "
                                    f"'{blocked_resp_tool}' in LLM response."
                                ),
                            }
                        },
                        extra_headers={
                            "X-Norynta-Blocked": "tool_blocked",
                            "X-Norynta-Cost-Usd": f"{cost_usd:.6f}",
                        },
                    )
                    return

                guard.write_log(
                    {
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "trace_id": trace_id or f"tr_{uuid.uuid4().hex[:12]}",
                        "span_id": f"sp_{uuid.uuid4().hex[:10]}",
                        "session_id": session_id,
                        "model": resp_model,
                        "path": self.path,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "cost_usd": cost_usd,
                        "status": "ok" if status_code < 400 else "error",
                        "http_status": status_code,
                        "fingerprint": fingerprint,
                    }
                )

            self.send_response(status_code)
            for k, v in resp_headers:
                if k.lower() not in HOP_BY_HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp_body)))
            self.send_header("X-Norynta-Runtime", __version__)
            if method == "POST":
                self.send_header("X-Norynta-Cost-Usd", f"{cost_usd:.6f}")
            self.end_headers()
            self.wfile.write(resp_body)

    return NoryntaProxyHandler


def create_proxy_server(config: ProxyConfig) -> tuple[ThreadingHTTPServer, BudgetGuard]:
    """Create a configured ThreadingHTTPServer + BudgetGuard (useful for CLI and tests)."""
    guard = BudgetGuard(config)
    handler_cls = _make_handler(guard)
    server = ThreadingHTTPServer((config.host, config.port), handler_cls)
    return server, guard
