"""CLI entrypoint for Norynta AI deterministic agent trace-cost analyzer."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.error
from pathlib import Path
from typing import Sequence

from .analyzer import (
    PRICE_OVERRIDES,
    AuditSummary,
    __version__,
    analyze_flex_csv,
    analyze_jsonl,
    analyze_resolution_csv,
    get_sample_trace_path,
    render_badge_svg,
    render_json,
    render_markdown,
)
from .cloud import SharedBudget
from .payments import read_ledger
from .proxy import ProxyConfig, create_proxy_server


def _add_common_options(parser: argparse.ArgumentParser, *, default_label: str = "") -> None:
    parser.add_argument(
        "--window-days",
        type=int,
        default=7,
        help="Number of days represented in input file (default: 7)",
    )
    parser.add_argument(
        "--audit-fee",
        type=float,
        default=999.0,
        help="Audit fee in USD to compare the waste found with (default: 999.0)",
    )
    parser.add_argument(
        "--label",
        default=default_label,
        help="Optional report label (e.g. 'SYNTHETIC DEMO')",
    )
    parser.add_argument(
        "--out-md",
        type=Path,
        default=None,
        help="Optional path to write Markdown report",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=None,
        help="Optional path to write JSON summary",
    )
    parser.add_argument(
        "--out-badge",
        type=Path,
        default=None,
        help="Optional path to write a shareable SVG audit badge",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON summary to stdout instead of Markdown",
    )


def _build_demo_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agent-cost-audit demo",
        description="Run a 60-second deterministic audit on the bundled synthetic OTel trace.",
    )
    _add_common_options(p, default_label="60-SECOND DEMO")
    return p


def _build_proxy_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agent-cost-audit proxy",
        description=(
            "Start the zero-dependency in-line AI-agent runtime circuit breaker proxy "
            "(recorded spend thresholds, runaway loop blocking, SHA-256 JSONL receipts)."
        ),
    )
    p.add_argument(
        "--upstream",
        default="https://api.openai.com",
        help="Upstream LLM API base URL (default: https://api.openai.com)",
    )
    p.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host (default: 127.0.0.1)",
    )
    p.add_argument(
        "--port",
        type=int,
        default=8787,
        help="Bind port (default: 8787)",
    )
    p.add_argument(
        "--max-cost-usd",
        type=float,
        default=None,
        help="Block further requests at this recorded USD total. In-flight costs can exceed it.",
    )
    p.add_argument(
        "--max-session-cost-usd",
        type=float,
        default=None,
        help="Recorded USD threshold per X-Norynta-Session. In-flight costs can exceed it.",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=10,
        help="Max identical prompt/tool retries allowed inside --loop-window-sec (0 disables; default: 10)",
    )
    p.add_argument(
        "--loop-window-sec",
        type=float,
        default=300.0,
        help="Sliding window in seconds for loop detection (default: 300)",
    )
    p.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Optional JSONL file path for cryptographic cost & block receipts",
    )
    p.add_argument(
        "--block-tools",
        default="",
        help=(
            "Comma-separated glob patterns of MCP/OpenAI/Anthropic tool names to block at runtime "
            "(e.g. 'delete_*,drop_*,exec_*,shell_*')"
        ),
    )
    p.add_argument(
        "--price",
        action="append",
        default=[],
        metavar="MODEL=IN,OUT",
        help="Your price in USD per 1M tokens for a model, e.g. my-model=0.50,2.00. Repeat for more models",
    )
    p.add_argument(
        "--shared-budget",
        choices=("stop", "continue"),
        default=None,
        help=(
            "Share one spending limit with your other proxies through runtime.norynta.com. Needs NORYNTA_KEY. "
            "Choose what happens to calls when the service cannot be reached: stop or continue"
        ),
    )
    return p


def _report_outcome(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="agent-cost-audit outcome",
        description="Tell your Norynta Runtime workspace if a task worked. Needs NORYNTA_KEY.",
    )
    p.add_argument("task", help="The id you sent as X-Norynta-Trace-Id")
    p.add_argument("result", choices=("success", "failed"))
    args = p.parse_args(argv)
    try:
        SharedBudget.from_env().outcome(args.task, args.result == "success")
    except urllib.error.HTTPError as err:
        reason = {401: "the key is not valid", 404: "no call was recorded for this task"}.get(err.code, f"HTTP {err.code}")
        sys.stderr.write(f"Not recorded: {reason}\n")
        return 1
    except (OSError, ValueError) as err:
        sys.stderr.write(f"Not recorded: {err}\n")
        return 1
    return 0


def _build_direct_parser(prog: str = "agent-cost-audit") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Norynta AI deterministic agent trace-cost analyzer. "
            "Use `agent-cost-audit demo` for a 60-second bundled trace demo, "
            "or pass `<input_path> --format {jsonl,flex_csv,resolution_csv}`."
        ),
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("input_path", type=Path, help="Path to JSONL or CSV export")
    p.add_argument(
        "--format",
        choices=["jsonl", "flex_csv", "resolution_csv"],
        required=True,
        help="Input trace/billing export format",
    )
    _add_common_options(p, default_label="")
    return p


def _run_analysis(input_path: Path, fmt: str, window_days: int, audit_fee: float) -> AuditSummary:
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if input_path.is_dir():
        raise ValueError(f"Input path is a directory, expected file: {input_path}")
    if fmt == "jsonl":
        return analyze_jsonl(input_path, window_days=window_days, audit_fee_usd=audit_fee)
    if fmt == "flex_csv":
        return analyze_flex_csv(input_path, window_days=window_days, audit_fee_usd=audit_fee)
    if fmt == "resolution_csv":
        return analyze_resolution_csv(input_path, window_days=window_days, audit_fee_usd=audit_fee)
    raise ValueError(f"Unsupported format: {fmt}")


def _emit_outputs(
    summary: AuditSummary,
    *,
    label: str,
    out_md: Path | None,
    out_json: Path | None,
    out_badge: Path | None = None,
    json_stdout: bool,
) -> None:
    md = render_markdown(summary, label=label)
    json_str = render_json(summary)

    if out_md is not None:
        if out_md.parent and not out_md.parent.exists():
            out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")

    if out_json is not None:
        if out_json.parent and not out_json.parent.exists():
            out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json_str, encoding="utf-8")

    if out_badge is not None:
        if out_badge.parent and not out_badge.parent.exists():
            out_badge.parent.mkdir(parents=True, exist_ok=True)
        out_badge.write_text(render_badge_svg(summary, label=label), encoding="utf-8")

    if json_stdout:
        sys.stdout.write(json_str)
    elif out_md is None:
        sys.stdout.write(md)


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if not raw_argv:
        _build_direct_parser().parse_args([])
        return 2  # pragma: no cover (parse_args([]) raises SystemExit(2))

    if raw_argv[0] == "outcome":
        return _report_outcome(raw_argv[1:])

    if raw_argv[0] == "proxy":
        args = _build_proxy_parser().parse_args(raw_argv[1:])
        for item in args.price:
            try:
                name, rates = item.rsplit("=", 1)
                rate_in, rate_out = (float(x) for x in rates.split(","))
                if not name.strip() or not (0 <= rate_in < 10_000 and 0 <= rate_out < 10_000):
                    raise ValueError
            except ValueError:
                sys.stderr.write(f"--price must look like my-model=0.50,2.00 (got {item!r})\n")
                return 2
            PRICE_OVERRIDES[name.strip().lower()] = (rate_in, rate_out)
        shared = None
        if args.shared_budget:
            try:
                shared = SharedBudget.from_env(stop_when_offline=args.shared_budget == "stop")
            except ValueError as err:
                sys.stderr.write(f"{err}\n")
                return 2
        blocked_tools = tuple(
            p.strip() for p in (args.block_tools or "").split(",") if p.strip()
        )
        cfg = ProxyConfig(
            upstream_url=args.upstream,
            host=args.host,
            port=args.port,
            max_cost_usd=args.max_cost_usd,
            max_session_cost_usd=args.max_session_cost_usd,
            max_retries=args.max_retries,
            loop_window_sec=args.loop_window_sec,
            log_file=args.log_file,
            blocked_tools=blocked_tools,
            shared_budget=shared,
        )
        server, _guard = create_proxy_server(cfg)
        bound_host, bound_port = server.server_address[:2]
        sys.stderr.write(
            f"norynta agent-cost-audit proxy v{__version__} listening on "
            f"http://{bound_host}:{bound_port} -> {cfg.upstream_url}\n"
            f"  max_cost_usd={cfg.max_cost_usd} max_session_cost_usd={cfg.max_session_cost_usd} "
            f"max_retries={cfg.max_retries} blocked_tools={list(cfg.blocked_tools)} "
            f"stats=http://{bound_host}:{bound_port}/_norynta/stats\n"
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if raw_argv[0] == "payments":
        p = argparse.ArgumentParser(
            prog="agent-cost-audit payments",
            description="Report what an agent paid over x402 and check the ledger for edits.",
        )
        p.add_argument("ledger", type=Path, help="Ledger file written by PaymentGuard")
        try:
            report = read_ledger(p.parse_args(raw_argv[1:]).ledger)
        except (OSError, sqlite3.Error) as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 2
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        return 0 if report["intact"] else 1

    has_format_flag = any(arg == "--format" or arg.startswith("--format=") for arg in raw_argv)

    if raw_argv[0] == "demo" and not has_format_flag:
        args = _build_demo_parser().parse_args(raw_argv[1:])
        input_path = get_sample_trace_path()
        fmt = "jsonl"
    elif raw_argv[0] == "audit" and len(raw_argv) > 1 and not raw_argv[1].startswith("-"):
        args = _build_direct_parser(prog="agent-cost-audit audit").parse_args(raw_argv[1:])
        input_path = args.input_path
        fmt = args.format
    else:
        args = _build_direct_parser().parse_args(raw_argv)
        input_path = args.input_path
        fmt = args.format

    try:
        summary = _run_analysis(
            input_path=input_path,
            fmt=fmt,
            window_days=args.window_days,
            audit_fee=args.audit_fee,
        )
        _emit_outputs(
            summary,
            label=args.label,
            out_md=args.out_md,
            out_json=args.out_json,
            out_badge=args.out_badge,
            json_stdout=args.json,
        )
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    return 0
