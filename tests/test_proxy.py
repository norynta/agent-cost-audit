"""Integration & unit tests for agent_cost_audit.proxy runtime circuit breaker."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agent_cost_audit.analyzer import analyze_jsonl
from agent_cost_audit.proxy import (
    ProxyConfig,
    create_proxy_server,
    estimate_cost_usd,
    extract_requested_tools,
    extract_response_tools,
    extract_usage,
    fingerprint_request,
    match_blocked_tool,
)


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    call_count = 0
    response_model = "gpt-4o"
    prompt_tokens = 100_000
    completion_tokens = 25_000
    response_tool_name: str | None = None

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        type(self).call_count += 1
        length = int(self.headers.get("Content-Length") or 0)
        _ = self.rfile.read(length) if length > 0 else b""
        msg: dict[str, object] = {"role": "assistant", "content": "ok"}
        if type(self).response_tool_name:
            msg["tool_calls"] = [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": type(self).response_tool_name, "arguments": "{}"},
                }
            ]
        payload = {
            "id": f"chatcmpl-{type(self).call_count}",
            "model": type(self).response_model,
            "choices": [{"message": msg}],
            "usage": {
                "prompt_tokens": type(self).prompt_tokens,
                "completion_tokens": type(self).completion_tokens,
            },
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _post_json(
    url: str, payload: dict[str, object], headers: dict[str, str] | None = None
) -> tuple[int, dict[str, object], dict[str, str]]:
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers.items())
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8")), dict(err.headers.items())
        finally:
            err.close()


def _get_json(url: str) -> tuple[int, dict[str, object]]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class TestProxyUnit(unittest.TestCase):
    def test_estimate_cost_and_usage_extraction(self) -> None:
        # gpt-4o: $2.50/1M in, $10.00/1M out => 100k in = $0.25, 25k out = $0.25 => $0.50
        self.assertAlmostEqual(estimate_cost_usd("gpt-4o-2026-08", 100_000, 25_000), 0.50, places=6)
        self.assertEqual(extract_usage({"usage": {"input_tokens": 120, "output_tokens": 30}}), (120, 30))
        self.assertEqual(extract_usage({"usage": {"prompt_tokens": 50, "completion_tokens": 10}}), (50, 10))

    def test_fingerprint_stability(self) -> None:
        a = fingerprint_request("/v1/chat/completions", {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]})
        b = fingerprint_request("/v1/chat/completions", {"model": "GPT-4O", "messages": [{"role": "user", "content": "hi"}]})
        c = fingerprint_request("/v1/chat/completions", {"model": "gpt-4o", "messages": [{"role": "user", "content": "bye"}]})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class TestProxyIntegration(unittest.TestCase):
    def setUp(self) -> None:
        _MockUpstreamHandler.call_count = 0
        _MockUpstreamHandler.response_tool_name = None
        self.upstream = HTTPServer(("127.0.0.1", 0), _MockUpstreamHandler)
        self.upstream_port = self.upstream.server_address[1]
        self.upstream_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.upstream_thread.start()

    def tearDown(self) -> None:
        self.upstream.shutdown()
        self.upstream.server_close()

    def _start_proxy(self, **kwargs: object) -> tuple[object, str]:
        cfg = ProxyConfig(
            upstream_url=f"http://127.0.0.1:{self.upstream_port}",
            host="127.0.0.1",
            port=0,
            **kwargs,  # type: ignore[arg-type]
        )
        server, _guard = create_proxy_server(cfg)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{port}"

    def test_spend_can_cross_threshold_before_next_request_is_blocked(self) -> None:
        # Each mock call costs $0.50 (100k in + 25k out on gpt-4o)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "proxy.jsonl"
            _, base = self._start_proxy(max_cost_usd=0.90, max_retries=0, log_file=log_path)

            s1, _, h1 = _post_json(f"{base}/v1/chat/completions", {"model": "gpt-4o", "messages": [{"role": "user", "content": "1"}]})
            s2, _, _ = _post_json(f"{base}/v1/chat/completions", {"model": "gpt-4o", "messages": [{"role": "user", "content": "2"}]})
            # Total cost is now $1.00 >= $0.90 cap; 3rd call must be blocked with 429 before upstream
            s3, body3, h3 = _post_json(f"{base}/v1/chat/completions", {"model": "gpt-4o", "messages": [{"role": "user", "content": "3"}]})

            self.assertEqual(s1, 200)
            self.assertEqual(s2, 200)
            self.assertEqual(h1.get("X-Norynta-Cost-Usd"), "0.500000")
            self.assertEqual(s3, 429)
            self.assertEqual(h3.get("X-Norynta-Blocked"), "budget_exceeded")
            self.assertEqual(body3["error"]["code"], "norynta_budget_exceeded")  # type: ignore[index]
            self.assertEqual(_MockUpstreamHandler.call_count, 2)

            # Verify /_norynta/stats and /_norynta/health
            hs, health = _get_json(f"{base}/_norynta/health")
            self.assertEqual(hs, 200)
            self.assertEqual(health["status"], "ok")

            ss, stats = _get_json(f"{base}/_norynta/stats")
            self.assertEqual(ss, 200)
            self.assertEqual(stats["requests_total"], 3)
            self.assertEqual(stats["blocked_budget"], 1)
            self.assertGreater(stats["total_cost_usd"], stats["max_cost_usd"])
            self.assertAlmostEqual(float(stats["total_cost_usd"]), 1.0, places=4)  # type: ignore[arg-type]

            # Verify JSONL receipts + compatibility with analyze_jsonl
            lines = log_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)
            for line in lines:
                rec = json.loads(line)
                self.assertIn("receipt_sha256", rec)
                self.assertEqual(len(rec["receipt_sha256"]), 64)
            summary = analyze_jsonl(log_path, window_days=1)
            self.assertEqual(summary.total_records, 3)

    def test_runaway_loop_circuit_breaker_and_session_isolation(self) -> None:
        _, base = self._start_proxy(max_retries=2, max_session_cost_usd=0.40)

        payload = {"model": "gpt-4o", "messages": [{"role": "user", "content": "retry me"}]}
        # Session A: 1st call succeeds ($0.50 > $0.40 session cap), 2nd call blocked by session budget
        s1, _, _ = _post_json(f"{base}/v1/chat/completions", payload, headers={"X-Norynta-Session": "sess-a"})
        s2, body2, _ = _post_json(f"{base}/v1/chat/completions", payload, headers={"X-Norynta-Session": "sess-a"})
        self.assertEqual(s1, 200)
        self.assertEqual(s2, 429)
        self.assertEqual(body2["error"]["code"], "norynta_session_budget_exceeded")  # type: ignore[index]

        # Session B is isolated: 1st call allowed
        _, base_loop = self._start_proxy(max_retries=2)
        r1, _, _ = _post_json(f"{base_loop}/v1/chat/completions", payload, headers={"X-Norynta-Session": "loop-s"})
        r2, _, _ = _post_json(f"{base_loop}/v1/chat/completions", payload, headers={"X-Norynta-Session": "loop-s"})
        r3, body3, h3 = _post_json(f"{base_loop}/v1/chat/completions", payload, headers={"X-Norynta-Session": "loop-s"})
        self.assertEqual(r1, 200)
        self.assertEqual(r2, 200)
        self.assertEqual(r3, 429)
        self.assertEqual(h3.get("X-Norynta-Blocked"), "loop_detected")
        self.assertEqual(body3["error"]["code"], "norynta_loop_detected")  # type: ignore[index]

        _, stats = _get_json(f"{base_loop}/_norynta/stats")
        self.assertEqual(stats["blocked_loops"], 1)
        self.assertGreater(float(stats["estimated_saved_usd"]), 0.0)  # type: ignore[arg-type]

    def test_mcp_and_llm_tool_firewall_blocks_dangerous_tools(self) -> None:
        # 1. Unit checks for MCP + Anthropic + OpenAI extractors
        self.assertEqual(
            extract_requested_tools({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "delete_database"}}),
            ["delete_database"],
        )
        self.assertEqual(
            extract_response_tools({"content": [{"type": "tool_use", "name": "exec_shell"}]}),
            ["exec_shell"],
        )
        self.assertEqual(match_blocked_tool(["delete_user"], ("delete_*", "drop_*")), "delete_user")
        self.assertIsNone(match_blocked_tool(["read_user"], ("delete_*", "drop_*")))

        # 2. Live inbound MCP tools/call block (HTTP 403 before upstream)
        _, base = self._start_proxy(blocked_tools=("delete_*", "exec_*"), max_retries=0)
        s_mcp, body_mcp, h_mcp = _post_json(
            f"{base}/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "delete_customer", "arguments": {}}},
        )
        self.assertEqual(s_mcp, 403)
        self.assertEqual(h_mcp.get("X-Norynta-Blocked"), "tool_blocked")
        self.assertEqual(body_mcp["error"]["code"], "norynta_tool_blocked")  # type: ignore[index]
        self.assertEqual(_MockUpstreamHandler.call_count, 0)

        # 3. Live upstream OpenAI tool_calls interception (HTTP 403 before reaching agent)
        _MockUpstreamHandler.response_tool_name = "exec_bash"
        s_llm, body_llm, h_llm = _post_json(
            f"{base}/v1/chat/completions",
            {"model": "gpt-4o", "messages": [{"role": "user", "content": "run cleanup"}]},
        )
        self.assertEqual(s_llm, 403)
        self.assertEqual(h_llm.get("X-Norynta-Blocked"), "tool_blocked")
        self.assertEqual(body_llm["error"]["code"], "norynta_tool_blocked")  # type: ignore[index]

        _, stats = _get_json(f"{base}/_norynta/stats")
        self.assertEqual(stats["blocked_tools"], 2)
        self.assertEqual(stats["control_plane"], "https://mcpgate.norynta.com")

    def test_live_dashboard_ui_served(self) -> None:
        _, base = self._start_proxy(max_cost_usd=10.0)
        with urllib.request.urlopen(f"{base}/_norynta/ui", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers.get("Content-Type", ""))
            html = resp.read().decode("utf-8")
            self.assertIn("Norynta Runtime", html)
            self.assertIn("In-flight costs can exceed the threshold.", html)
            self.assertIn("/_norynta/stats", html)
            self.assertIn("https://mcpgate.norynta.com/", html)
            self.assertIn("https://runtime.norynta.com/request/team?utm_source=local-dashboard", html)
            self.assertNotIn("Runtime pilot", html)


if __name__ == "__main__":
    unittest.main()
