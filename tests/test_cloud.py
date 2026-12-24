"""Shared budget client and its proxy hook, against a local stand-in for runtime.norynta.com."""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from agent_cost_audit.cli import main
from agent_cost_audit.cloud import SharedBudget, estimate_ceiling_usd
from agent_cost_audit.proxy import ProxyConfig, create_proxy_server

KEY = "nrt_" + "k" * 43


class _Json(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def body(self) -> dict:
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def answer(self, status: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _Cloud(_Json):
    seen: list = []
    reserve_answer: tuple = (200, {"allowed": True, "id": "r1"})

    def do_POST(self) -> None:  # noqa: N802
        type(self).seen.append((self.path, self.headers["Authorization"], self.body()))
        self.answer(*(type(self).reserve_answer if self.path == "/v1/reserve" else (200, {"ok": True})))


class _Model(_Json):
    calls = 0
    reply: tuple = (200, {"model": "gpt-4o", "usage": {"prompt_tokens": 1000, "completion_tokens": 100}, "choices": []})

    def do_POST(self) -> None:  # noqa: N802
        type(self).calls += 1
        self.body()
        self.answer(*type(self).reply)


def _serve(handler: type) -> HTTPServer:
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class SharedBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cloud_cls = type("Cloud", (_Cloud,), {"seen": []})
        self.model_cls = type("Model", (_Model,), {"calls": 0})
        self.cloud, self.model = _serve(self.cloud_cls), _serve(self.model_cls)
        self.start_proxy(stop=True)

    def start_proxy(self, *, stop: bool, url: str | None = None) -> None:
        shared = SharedBudget(KEY, url or f"http://127.0.0.1:{self.cloud.server_port}", stop_when_offline=stop, timeout_sec=2)
        server, self.guard = create_proxy_server(
            ProxyConfig(upstream_url=f"http://127.0.0.1:{self.model.server_port}", port=0, shared_budget=shared)
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def tearDown(self) -> None:
        for server in (self.cloud, self.model):
            server.shutdown()
            server.server_close()

    def ask(self, **extra: object) -> tuple[int, dict]:
        payload = {"model": "gpt-4o", "max_tokens": 100, "messages": [{"role": "user", "content": "very secret words"}], **extra}
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "X-Norynta-Trace-Id": "job-7", "Authorization": "Bearer sk-provider"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def settled(self) -> list:
        for _ in range(100):
            found = [body for path, _, body in self.cloud_cls.seen if path == "/v1/settle"]
            if found:
                return found
            time.sleep(0.02)
        return []

    def test_reserves_then_reports_the_real_cost_without_prompt_or_provider_key(self) -> None:
        self.assertEqual(self.ask()[0], 200)
        done = self.settled()[0]
        self.assertEqual((done["id"], done["status"], done["tokens_in"], done["tokens_out"]), ("r1", "ok", 1000, 100))
        self.assertAlmostEqual(done["cost_usd"], 0.0035)
        path, auth, reserved = self.cloud_cls.seen[0]
        self.assertEqual((path, auth, reserved["task"]), ("/v1/reserve", f"Bearer {KEY}", "job-7"))
        sent = json.dumps(self.cloud_cls.seen)
        self.assertNotIn("secret words", sent)
        self.assertNotIn("sk-provider", sent)

    def test_a_refused_call_never_reaches_the_model(self) -> None:
        self.cloud_cls.reserve_answer = (200, {"allowed": False, "reason": "day_limit"})
        status, body = self.ask()
        self.assertEqual((status, body["error"]["code"]), (429, "norynta_shared_budget"))
        self.assertIn("day_limit", body["error"]["message"])
        self.assertEqual((self.model_cls.calls, self.guard.stats()["blocked_budget"]), (0, 1))

    def test_offline_choice(self) -> None:
        self.cloud_cls.reserve_answer = (503, {"error": "unavailable"})
        self.assertEqual(self.ask()[0], 429)
        self.start_proxy(stop=False)
        self.assertEqual(self.ask()[0], 200)
        self.start_proxy(stop=False, url="http://127.0.0.1:1")
        self.assertEqual(self.ask()[0], 200)
        self.cloud_cls.reserve_answer = (401, {"error": "invalid_key"})
        self.start_proxy(stop=False)
        self.assertEqual(self.ask()[0], 429, "a wrong key must not look like a working limit")

    def test_failed_calls_cost_nothing_and_unknown_costs_stay_reserved(self) -> None:
        self.model_cls.reply = (500, {"error": "x"})
        self.assertEqual(self.ask()[0], 500)
        self.assertEqual((self.settled()[0]["cost_usd"], self.settled()[0]["status"]), (0.0, "error"))
        self.cloud_cls.seen.clear()
        self.model_cls.reply = (200, {"model": "gpt-4o", "choices": []})
        self.assertEqual(self.ask(max_tokens=99)[0], 200)
        time.sleep(0.2)
        self.assertEqual([p for p, _, _ in self.cloud_cls.seen], ["/v1/reserve"])

    def test_estimate_is_cautious(self) -> None:
        base = {"model": "gpt-4o", "messages": [{"role": "user", "content": "word " * 2000}]}
        self.assertGreater(estimate_ceiling_usd({**base, "max_tokens": 1000}), 2000 * 2.5e-6 + 1000 * 10e-6)
        self.assertGreater(estimate_ceiling_usd(base), estimate_ceiling_usd({**base, "max_tokens": 1000}))
        self.assertGreater(estimate_ceiling_usd({**base, "max_tokens": 1000, "n": 3}), 3 * 1000 * 10e-6)
        image = {"model": "gpt-4o", "max_tokens": 1, "messages": [{"content": [{"image_url": {"url": "data:image/png;base64," + "A" * 3_000_000}}]}]}
        self.assertLess(estimate_ceiling_usd(image), 0.02)

    def test_command_line(self) -> None:
        env = {"NORYNTA_KEY": KEY, "NORYNTA_URL": f"http://127.0.0.1:{self.cloud.server_port}"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(main(["outcome", "job-7", "success"]), 0)
        self.assertEqual(self.cloud_cls.seen[-1][2], {"task": "job-7", "outcome": "success"})
        with mock.patch.dict(os.environ, {"NORYNTA_KEY": ""}), mock.patch("sys.stderr"):
            self.assertEqual(main(["outcome", "job-7", "success"]), 1)
            self.assertEqual(main(["proxy", "--shared-budget", "stop"]), 2)
        with self.assertRaises(ValueError):
            SharedBudget(KEY, "http://example.com")


if __name__ == "__main__":
    unittest.main()
