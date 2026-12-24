"""The proxy must guard traffic shaped like real SDKs send it: compressed, streamed, new ids each turn."""

from __future__ import annotations

import gzip
import json
import re
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agent_cost_audit.analyzer import LONG_PROMPT_PRICING_PER_1M, MODEL_PRICING_PER_1M, PRICE_OVERRIDES, analyze_jsonl_text
from agent_cost_audit.cloud import estimate_ceiling_usd
from agent_cost_audit.cli import _build_proxy_parser, main
from agent_cost_audit.proxy import (
    BudgetGuard,
    ProxyConfig,
    cache_cost_usd,
    create_proxy_server,
    estimate_cost_usd,
    extract_response_tools,
    parse_sse_response,
)

MODEL = "claude-opus-5-6"
USAGE = {"input_tokens": 100_000, "output_tokens": 50_000}


def _json_reply(tool: str) -> bytes:
    return json.dumps(
        {"model": MODEL, "content": [{"type": "tool_use", "id": "t", "name": tool, "input": {}}], "usage": USAGE}
    ).encode()


def _sse_reply(tool: str) -> bytes:
    events = [
        {"type": "message_start", "message": {"model": MODEL, "usage": {"input_tokens": 100_000, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t", "name": tool}},
        {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 50_000}},
    ]
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


class _Upstream(BaseHTTPRequestHandler):
    reply = b""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = type(self).reply
        zipped = "gzip" in (self.headers.get("Accept-Encoding") or "")
        if zipped:
            body = gzip.compress(body)
        self.send_response(200)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RealTrafficTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = HTTPServer(("127.0.0.1", 0), _Upstream)
        config = ProxyConfig(
            upstream_url=f"http://127.0.0.1:{self.upstream.server_port}", port=0, blocked_tools=("delete_*",)
        )
        self.proxy, self.guard = create_proxy_server(config)
        for server in (self.upstream, self.proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def _call(self) -> tuple[int, bytes]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.proxy.server_port}/v1/messages",
            data=json.dumps({"model": MODEL, "messages": []}).encode(),
            headers={"Accept-Encoding": "gzip, deflate"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read()

    def test_blocks_tools_and_counts_cost_for_sdk_clients(self) -> None:
        for name, build in (("json", _json_reply), ("stream", _sse_reply)):
            with self.subTest(name):
                before = self.guard.total_cost_usd
                _Upstream.reply = build("delete_db")
                self.assertEqual(self._call()[0], 403)
                self.assertAlmostEqual(self.guard.total_cost_usd - before, 1.40)

    def test_allowed_stream_reaches_the_client_unchanged(self) -> None:
        _Upstream.reply = _sse_reply("read_db")
        self.assertEqual(self._call(), (200, _Upstream.reply))


class LoopTests(unittest.TestCase):
    def _allowed(self, requests: list[dict[str, object]]) -> list[bool]:
        guard = BudgetGuard(ProxyConfig(max_retries=3))
        return [guard.check_request("s", "/v1/x", r).allowed for r in requests]

    @staticmethod
    def _anthropic(turn: int, query: str = "a", result: str = "timeout") -> dict[str, object]:
        return {
            "model": MODEL,
            "messages": [
                {"role": "user", "content": "task"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": f"Attempt {turn}"},
                        {"type": "tool_use", "id": f"toolu_{turn}", "name": "search", "input": {"q": query}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"toolu_{turn}",
                            "content": result,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                },
            ],
        }

    def test_same_call_and_result_trips_despite_new_ids(self) -> None:
        def chat(i: int) -> dict[str, object]:
            call = {"id": f"call_{i}", "type": "function", "function": {"name": "f", "arguments": "{}"}}
            return {
                "messages": [
                    {"role": "assistant", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": f"call_{i}", "content": "timeout"},
                ]
            }

        def responses(i: int) -> dict[str, object]:
            steps: list[dict[str, object]] = [{"role": "user", "content": "task"}]
            for n in range(i + 1):
                steps.append({"type": "function_call", "call_id": f"c{n}", "name": "f", "arguments": "{}"})
                steps.append({"type": "function_call_output", "call_id": f"c{n}", "output": "timeout"})
            return {"input": steps}

        for name, build in (("anthropic", self._anthropic), ("chat", chat), ("responses", responses)):
            with self.subTest(name):
                self.assertEqual(self._allowed([build(i) for i in range(5)]), [True] * 3 + [False] * 2)

    def test_progress_is_not_a_loop(self) -> None:
        self.assertTrue(all(self._allowed([self._anthropic(i, query=str(i)) for i in range(8)])))
        self.assertTrue(all(self._allowed([self._anthropic(i, result=str(i)) for i in range(8)])))

    def test_provider_retries_are_not_a_loop(self) -> None:
        guard = BudgetGuard(ProxyConfig(max_retries=3))
        for status in (429, 529, 503, 500, 429, 200, 200, 200):
            decision = guard.check_request("s", "/v1/x", self._anthropic(0))
            self.assertTrue(decision.allowed)
            guard.record_completion(
                session_id="s",
                model=MODEL,
                fingerprint=decision.fingerprint,
                prompt_tokens=0,
                completion_tokens=0,
                status_code=status,
            )
        self.assertFalse(guard.check_request("s", "/v1/x", self._anthropic(0)).allowed)

    def test_different_mcp_calls_are_not_a_loop(self) -> None:
        calls = [{"method": "tools/call", "params": {"name": "f", "arguments": {"n": i}}} for i in range(8)]
        self.assertTrue(all(self._allowed(calls)))


class PriceTests(unittest.TestCase):
    def test_current_claude_prices(self) -> None:
        for model, total in (("claude-opus-5-6", 24), ("claude-sonnet-5-6", 12), ("claude-fable-5-2", 48)):
            self.assertAlmostEqual(estimate_cost_usd(model, 10**6, 10**6), total)
            row = json.dumps({"trace_id": "a", "model": model, "input_tokens": 10**6, "output_tokens": 10**6})
            self.assertAlmostEqual(analyze_jsonl_text(row).total_spend_usd, total)
        self.assertAlmostEqual(estimate_cost_usd("claude-haiku-5-5", 100_000, 0), 0.01)
        self.assertAlmostEqual(estimate_cost_usd("claude-haiku-5-5", 200_000, 0), 0.10)

    def test_openai_and_gemini_prices(self) -> None:
        for model, total in (
            ("gpt-6.3-astra", 48), ("gpt-6-astra", 60), ("gpt-6.2-sol", 12), ("gpt-6-luna", 0.6), ("gpt-5.5", 35),
            ("gpt-5.5-pro", 210), ("gpt-5.4-mini-2026-03", 5.25), ("gemini-4-carbon", 24), ("gemini-2.5-flash-lite", 0.5),
        ):
            one = estimate_cost_usd(model, 100_000, 0) + estimate_cost_usd(model, 0, 100_000)
            self.assertAlmostEqual(one * 10, total, msg=model)
        self.assertAlmostEqual(estimate_cost_usd("gpt-6.3-astra", 300_000, 0), 4.8)

    def test_unknown_models_count_as_expensive(self) -> None:
        self.assertAlmostEqual(estimate_cost_usd("brand-new-model", 10**6, 10**6), 60)
        self.assertAlmostEqual(estimate_cost_usd("gpt-7-pro", 10**6, 10**6), 210)
        self.assertGreaterEqual(estimate_ceiling_usd({"model": "brand-new-model", "max_tokens": 10**6}), 50)
        with mock.patch.dict(PRICE_OVERRIDES, {"brand-new": (1.0, 2.0)}):
            self.assertAlmostEqual(estimate_cost_usd("brand-new-model", 10**6, 10**6), 3)

    def test_bad_price_option_is_refused(self) -> None:
        for bad in ("x", "x=1", "x=a,b", "=1,2", "x=-1,2", "x=nan,1"):
            with mock.patch("sys.stderr"):
                self.assertEqual(main(["proxy", "--price", bad]), 2, bad)

    def test_cached_tokens_cost_money(self) -> None:
        usage = {"input_tokens": 0, "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000}
        self.assertAlmostEqual(cache_cost_usd(MODEL, {"usage": usage}), 0.4 + 5.0)
        usage["cache_creation"] = {"ephemeral_1h_input_tokens": 1_000_000}
        self.assertAlmostEqual(cache_cost_usd(MODEL, {"usage": usage}), 0.4 + 8.0)

    def test_browser_prices_match(self) -> None:
        html = (Path(__file__).resolve().parents[1] / "index.html").read_text(encoding="utf-8")
        table = html.split("var MODEL_PRICING_PER_1M = {", 1)[1].split("};", 1)[0]
        found = {k: (float(a), float(b)) for k, a, b in re.findall(r'"([^"]+)": \[([\d.]+), ([\d.]+)\]', table)}
        self.assertEqual(found, MODEL_PRICING_PER_1M)
        table = html.split("var LONG_PROMPT_PRICING_PER_1M = {", 1)[1].split("};", 1)[0]
        found = {k: (int(n), float(a), float(b)) for k, n, a, b in re.findall(r'"([^"]+)": \[(\d+), ([\d.]+), ([\d.]+)\]', table)}
        self.assertEqual(found, LONG_PROMPT_PRICING_PER_1M)


class DefaultTests(unittest.TestCase):
    def test_default_limit_leaves_room_for_slow_tools(self) -> None:
        self.assertEqual(ProxyConfig().max_retries, 10)
        self.assertEqual(_build_proxy_parser().parse_args([]).max_retries, 10)

    def test_blocked_calls_tell_sdks_not_to_retry(self) -> None:
        proxy, _ = create_proxy_server(ProxyConfig(port=0, max_cost_usd=0.0))
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"http://127.0.0.1:{proxy.server_port}/v1/messages", data=b"{}", timeout=5)
        with caught.exception as err:
            self.assertEqual((err.code, err.headers["X-Should-Retry"]), (429, "false"))


class StreamParsingTests(unittest.TestCase):
    def test_openai_stream(self) -> None:
        body = (
            b'data: {"model":"gpt-4o","choices":[{"delta":{"tool_calls":[{"function":{"name":"rm"}}]}}],"usage":null}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":7}}\n\ndata: [DONE]\n\n'
        )
        parsed = parse_sse_response(body)
        assert parsed is not None
        self.assertEqual(extract_response_tools(parsed), ["rm"])
        self.assertEqual(parsed["usage"], {"prompt_tokens": 5, "completion_tokens": 7})
        self.assertIsNone(parse_sse_response(b"not a stream"))


if __name__ == "__main__":
    unittest.main()
