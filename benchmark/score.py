"""Score benchmark runs: cost per successful task by arm and group. Usage: python score.py results.jsonl [--rounds N]"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter, defaultdict

PRICE = {"claude-haiku-5-5": (0.10, 0.50)}  # USD per 1M input and output tokens
GROUPS = ["all", "healthy", "transient", "polling", "dead"]


def cost(run: dict) -> float:
    i, o = PRICE[run["model"]]
    return sum(s["in"] * i + s["out"] * o for s in run["steps"]) / 1e6


def cps(runs: list[dict]) -> float | None:
    wins = sum(r["success"] for r in runs)
    return sum(map(cost, runs)) / wins if wins else None


def bootstrap(a: list[dict], b: list[dict] | None = None, n: int = 4000) -> tuple[float, float]:
    """95% interval for cps(a), or for the change from b to a, resampling runs within each task."""
    rng = random.Random(1)

    def draw(runs: list[dict]) -> float:
        by_task = defaultdict(list)
        for r in runs:
            by_task[r["task"]].append((cost(r), r["success"]))
        picked = [x for group in by_task.values() for x in rng.choices(group, k=len(group))]
        return sum(c for c, _ in picked) / max(1, sum(s for _, s in picked))

    values = sorted(draw(a) if b is None else draw(a) / draw(b) - 1 for _ in range(n))
    return values[int(n * 0.025)], values[int(n * 0.975)]


def main() -> None:
    args = sys.argv[1:]
    rounds = int(args.pop(args.index("--rounds") + 1)) if "--rounds" in args else None
    runs = [json.loads(line) for path in args if path != "--rounds" for line in open(path, encoding="utf-8")]
    if rounds is not None:
        runs = [r for r in runs if r["rep"] < rounds]
    bad = [r for r in runs if r["end"].startswith("api_error")]
    arms: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        if r not in bad:
            arms[r["arm"]].append(r)
    print(f"{len(runs)} runs, {len(bad)} excluded for network or provider errors: {dict(Counter(r['arm'] for r in bad))}\n")
    for group in GROUPS:
        print(f"## {group}\n| Arm | Success | Total cost | Cost per successful task | Change |\n| --- | --- | --- | --- | --- |")
        base = [r for r in arms["direct"] if group in ("all", r["fault"])]
        for arm in ("direct", "runtime", "runtime-5", "runtime-10"):
            rs = [r for r in arms[arm] if group in ("all", r["fault"])]
            value, change = cps(rs), "n/a"
            if value and arm != "direct" and cps(base):
                lo, hi = bootstrap(rs, base)
                change = f"{value / cps(base) - 1:+.1%} ({lo:+.1%} to {hi:+.1%})"
            shown = f"${value:.6f}" if value else "none succeeded"
            print(f"| {arm} | {sum(r['success'] for r in rs)}/{len(rs)} | ${sum(map(cost, rs)):.4f} | {shown} | {change} |")
        print()
    print("## stopped by Runtime")
    for arm in ("runtime", "runtime-5", "runtime-10"):
        print(arm, dict(sorted(Counter((r["fault"], r["depth"]) for r in arms[arm] if r["end"].startswith("norynta_")).items())))
    print("\n## how runs ended")
    for arm, rs in arms.items():
        print(arm, dict(Counter((r["fault"], r["end"], r["success"]) for r in rs)))


if __name__ == "__main__":
    main()
