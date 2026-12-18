"""Norynta AI deterministic agent trace-cost analyzer package."""

from __future__ import annotations

from .analyzer import (
    CTA_AUDIT_OFFER,
    CTA_MCPGATE_URL,
    FAST_MODEL_DISCOUNT,
    FAST_MODEL_HINTS,
    FRONTIER_MODELS,
    MODEL_PRICING_PER_1M,
    ZERO_LIABILITY_DISCLAIMER,
    AuditSummary,
    __version__,
    analyze_flex_csv,
    analyze_flex_csv_text,
    analyze_jsonl,
    analyze_jsonl_text,
    analyze_resolution_csv,
    analyze_resolution_csv_text,
    evaluate_48h_demand_gate,
    evaluate_48h_robotics_gate,
    evaluate_dec29_stop_rule,
    get_sample_trace_path,
    render_json,
    render_markdown,
)
from .cli import main

__all__ = [
    "AuditSummary",
    "CTA_AUDIT_OFFER",
    "CTA_MCPGATE_URL",
    "FAST_MODEL_DISCOUNT",
    "FAST_MODEL_HINTS",
    "FRONTIER_MODELS",
    "MODEL_PRICING_PER_1M",
    "ZERO_LIABILITY_DISCLAIMER",
    "__version__",
    "analyze_flex_csv",
    "analyze_flex_csv_text",
    "analyze_jsonl",
    "analyze_jsonl_text",
    "analyze_resolution_csv",
    "analyze_resolution_csv_text",
    "evaluate_48h_demand_gate",
    "evaluate_48h_robotics_gate",
    "evaluate_dec29_stop_rule",
    "get_sample_trace_path",
    "main",
    "render_json",
    "render_markdown",
]
