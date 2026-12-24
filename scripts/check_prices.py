"""Compare our price table with the providers' public price pages. Exit 1 if a limit could stop late.

Run: python scripts/check_prices.py
Prints every difference. Fails when a listed model costs more than we count, or a page can no longer be read.
"""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_cost_audit.analyzer import limit_price_per_1m  # noqa: E402

OPENAI = "https://developers.openai.com/api/docs/pricing.md"
CLAUDE = "https://platform.claude.com/docs/en/about-claude/pricing.md"
GEMINI = "https://ai.google.dev/gemini-api/docs/pricing.md.txt"
# Not chat models priced per text token.
SKIP = re.compile(r"image|audio|live|tts|transcribe|embedding|realtime|omni|banana|decision|robotics|computer-use|translate|native")


def openai_prices(text: str) -> dict[str, tuple[float, float]]:
    standard = text.split("### Standard pricing data", 1)[1].split("pricing data", 1)[0]
    rows = {}
    for line in standard.splitlines():
        cells = [c.strip() for c in line.strip("| ").split("|")]
        money = [float(c[1:]) for c in cells[1:3] if re.fullmatch(r"\$[\d.]+", c)]
        if cells[0].startswith(("gpt-", "o")) and len(money) == 2:
            rows[cells[0].split(" ")[0]] = (money[0], money[1])
    return rows


def claude_prices(text: str) -> dict[str, tuple[float, float]]:
    rows = {}
    for line in text.splitlines():
        name = re.match(r"\| Claude (\w+) ([\d.]+)", line)
        money = re.findall(r"\$([\d.]+) / MTok", line)
        if name and len(money) == 5 and "over 100,000" not in line:
            model = f"claude-{name[1].lower()}-{name[2].replace('.', '-')}"
            rows.setdefault(model, (float(money[0]), float(money[4])))
    return rows


def gemini_prices(text: str) -> dict[str, tuple[float, float]]:
    rows = {}
    for part in re.split(r"\n(?=## )", text):
        model = re.search(r"\*\[?`(gemini-[\w.-]+)`", part)
        if not model or SKIP.search(model[1]):
            continue
        cells = []
        for label in ("Input price", "Output price"):
            row = part[part.find(label):].split("</tr>", 1)[0] if label in part else ""
            paid = re.findall(r"\$([\d.]+)", row)
            # With an announced increase, the first two amounts are now and later. Use the first.
            cells.append(float(paid[0].rstrip(".")) if paid else None)
        if None not in cells:
            rows[model[1]] = (cells[0], cells[1])
    return rows


def main() -> int:
    failed = False
    for url, read, least in ((OPENAI, openai_prices, 15), (CLAUDE, claude_prices, 12), (GEMINI, gemini_prices, 6)):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "agent-cost-audit price check"})
            with urllib.request.urlopen(request, timeout=30) as reply:
                listed = {m: p for m, p in read(reply.read().decode("utf-8")).items() if not SKIP.search(m)}
        except (OSError, IndexError, ValueError) as err:
            print(f"UNREADABLE {url}: {err}")
            failed = True
            continue
        if len(listed) < least:
            print(f"UNREADABLE {url}: only {len(listed)} models found, expected at least {least}")
            failed = True
        for model, price in sorted(listed.items()):
            ours = limit_price_per_1m(model)
            if ours[0] < price[0] or ours[1] < price[1]:
                print(f"TOO LOW  {model}: we count {ours}, list price {price}")
                failed = True
            elif ours != price:
                print(f"higher   {model}: we count {ours}, list price {price}")
        print(f"{len(listed)} models read from {url}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
