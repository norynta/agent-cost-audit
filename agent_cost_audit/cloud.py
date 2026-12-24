"""One spending limit shared by every proxy, on any number of machines.

Before a model call the proxy reserves the most it could cost at runtime.norynta.com,
then reports the real cost. Sent: task id, model, token counts, cost and status.
Never sent: prompts, answers, tool data or provider keys.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from .analyzer import __version__, price_per_1m

DEFAULT_URL = "https://runtime.norynta.com"
_DEFAULT_MAX_OUTPUT = 4096
_IMAGE_TOKENS = 1600


def _text_bytes(value: Any) -> int:
    """Size of the text in a request. Inline image data counts as one image, not as its encoding."""
    if isinstance(value, str):
        return _IMAGE_TOKENS * 3 if value.startswith("data:image/") else len(value.encode("utf-8", "replace"))
    if isinstance(value, dict):
        if value.get("type") == "base64" and str(value.get("media_type")).startswith("image/"):
            return _IMAGE_TOKENS * 3
        return sum(len(str(k)) + 4 + _text_bytes(v) for k, v in value.items())
    if isinstance(value, list):
        return sum(1 + _text_bytes(v) for v in value)
    return 5


def estimate_ceiling_usd(payload: dict[str, Any]) -> float:
    """A cautious cost for one call: one token per 3 bytes in, and the full output allowance."""
    tokens_in = _text_bytes(payload) // 3 + 1
    tokens_out = _DEFAULT_MAX_OUTPUT
    for key in ("max_completion_tokens", "max_output_tokens", "max_tokens"):
        value = payload.get(key)
        if isinstance(value, int) and value > 0:
            tokens_out = value
            break
    answers = payload.get("n")
    if isinstance(answers, int) and answers > 1:
        tokens_out *= answers
    in_rate, out_rate = price_per_1m(str(payload.get("model") or ""), tokens_in) or (2.50, 10.00)
    if "cache_control" in json.dumps(payload):
        in_rate *= 2.0  # the dearest cache write
    return round((tokens_in * in_rate + tokens_out * out_rate) / 1_000_000.0, 6)


class SharedBudget:
    """Client for the shared limit. `stop_when_offline` decides what happens if it cannot be reached."""

    def __init__(self, key: str, url: str = DEFAULT_URL, *, stop_when_offline: bool = True, timeout_sec: float = 5.0) -> None:
        if not key.startswith("nrt_"):
            raise ValueError("NORYNTA_KEY must be a workspace key that starts with nrt_")
        if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ValueError("The shared budget URL must use https")
        self._key = key
        self.url = url.rstrip("/")
        self.stop_when_offline = stop_when_offline
        self.timeout_sec = timeout_sec
        self.offline_calls = 0

    @classmethod
    def from_env(cls, *, stop_when_offline: bool = True) -> SharedBudget:
        key = os.environ.get("NORYNTA_KEY", "").strip()
        if not key:
            raise ValueError(f"Set NORYNTA_KEY first. Create a free workspace at {DEFAULT_URL}")
        return cls(key, os.environ.get("NORYNTA_URL", DEFAULT_URL), stop_when_offline=stop_when_offline)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._key}",
                "Content-Type": "application/json",
                "User-Agent": f"agent-cost-audit/{__version__}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("unexpected answer")
        return data

    def reserve(self, task: str, payload: dict[str, Any]) -> tuple[str | None, str]:
        """Returns (reservation id, ""), or (None, reason) when the call must not run.

        An empty id means the call may run but nothing was recorded.
        """
        body = {"task": task[:120], "model": str(payload.get("model") or "unknown")[:100], "estimate_usd": estimate_ceiling_usd(payload)}
        try:
            data = self._post("/v1/reserve", body)
        except urllib.error.HTTPError as err:
            if err.code == 401:
                return None, "invalid_key"
            if err.code == 422:
                return None, "invalid_request"
            return self._offline()
        except (OSError, ValueError):
            return self._offline()
        if data.get("allowed") is True:
            return str(data.get("id") or ""), ""
        reason = str(data.get("reason") or "refused")
        return self._offline(reason) if reason == "plan_limit" else (None, reason)

    def _offline(self, reason: str = "unreachable") -> tuple[str | None, str]:
        self.offline_calls += 1
        return (None, reason) if self.stop_when_offline else ("", "")

    def settle(self, reservation: str, *, cost_usd: float, tokens_in: int, tokens_out: int, model: str, status: str) -> threading.Thread | None:
        """Reports the real cost in the background, so the agent does not wait for it."""
        if not reservation:
            return None
        body = {"id": reservation, "cost_usd": cost_usd, "tokens_in": tokens_in, "tokens_out": tokens_out, "model": model, "status": status}

        def send() -> None:
            for wait in (0, 1, 4):
                time.sleep(wait)
                try:
                    self._post("/v1/settle", body)
                    return
                except urllib.error.HTTPError as err:
                    if err.code < 500 and err.code != 429:
                        return
                except (OSError, ValueError):
                    pass

        thread = threading.Thread(target=send)
        thread.start()
        return thread

    def outcome(self, task: str, success: bool) -> None:
        """Say if a task worked. Raises urllib.error.HTTPError with code 404 for an unknown task."""
        self._post("/v1/outcome", {"task": task[:120], "outcome": "success" if success else "failed"})
