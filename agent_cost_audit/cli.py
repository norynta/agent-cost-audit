"""CLI entrypoint for Norynta AI deterministic agent trace-cost analyzer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .analyzer import (
    AuditSummary,
    __version__,
    analyze_flex_csv,
    analyze_jsonl,
    analyze_resolution_csv,
    get_sample_trace_path,
    render_json,
    render_markdown,
)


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
        help="Audit fee in USD for 3x guarantee check (default: 999.0)",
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

    if json_stdout:
        sys.stdout.write(json_str)
    elif out_md is None:
        sys.stdout.write(md)


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if not raw_argv:
        _build_direct_parser().parse_args([])
        return 2  # pragma: no cover (parse_args([]) raises SystemExit(2))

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
            json_stdout=args.json,
        )
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    return 0
