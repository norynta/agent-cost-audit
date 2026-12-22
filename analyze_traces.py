#!/usr/bin/env python3
"""
Backward-compatible shim for Norynta AI deterministic agent trace-cost analyzer.
Delegates all functionality to the zero-dependency `agent_cost_audit` package.
"""

from __future__ import annotations

import agent_cost_audit
from agent_cost_audit import (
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
    main,
    render_badge_svg,
    render_json,
    render_markdown,
)

__all__ = list(agent_cost_audit.__all__)

if __name__ == "__main__":
    raise SystemExit(main())
