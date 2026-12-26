"""
Norynta AI — Deterministic Agent Action-Inflation & Failure-Tax Analyzer.
Supports:
  1. OTel / LangSmith JSONL traces (jsonl)
  2. Salesforce Agentforce Flex Credit CSV (flex_csv)
  3. Intercom Fin / Zendesk Resolution CSV (resolution_csv)

Zero external dependencies (Python 3.9+ stdlib only). Ready for norynta-box1.
"""

from __future__ import annotations

import csv
import importlib.resources
import io
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__version__ = "0.8.2"

ZERO_LIABILITY_DISCLAIMER = (
    "DISCLAIMER: Informational technical cost & reliability audit only. "
    "Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. "
    "All savings estimates are derived strictly from the submitted sample window and "
    "should be verified against your billing ledger before vendor dispute or config changes."
)

CTA_MCPGATE_URL = "https://mcpgate.norynta.com"
CTA_AUDIT_OFFER = (
    "$999 once for a review of one workflow. Receive ranked costs, supporting evidence and "
    "recommended changes within 48 hours of providing a usable anonymized sample."
)

# Standard list prices ($ per 1M tokens), read from the OpenAI, Anthropic and Google price pages on 2026-12-24.
# The proxy counts spend with them; the analyzer uses them only when input records omit cost_usd.
# "gpt-5" also covers gpt-5.x versions not listed. Gemini 3.6 and 3.8 Flash use their January 2027 price.
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-5": (5.00, 30.00),
    "gpt-5.1": (1.25, 10.00),
    "gpt-5.2": (1.75, 14.00),
    "gpt-5.2-pro": (21.00, 168.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.4-pro": (30.00, 180.00),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.5-pro": (30.00, 180.00),
    "gpt-5.6-sol": (5.00, 30.00),
    "gpt-5.6-terra": (2.00, 12.00),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-6-astra": (10.00, 50.00),
    "gpt-6.2-astra": (8.00, 40.00),
    "gpt-6.3-astra": (8.00, 40.00),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "claude-mythos-5": (10.00, 50.00),
    "claude-mythos-5-2": (8.00, 40.00),
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-helium": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.6-flash": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.1-pro": (2.00, 12.00),
    "gemini-3-flash": (0.50, 3.00),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gpt-4o": (2.50, 10.00),
    "o3": (10.00, 40.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-4": (15.00, 75.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4": (3.00, 15.00),
    "gemini-2.5-pro": (1.25, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "claude-haiku-4": (0.80, 4.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100K tokens; see LONG_PROMPT_PRICING_PER_1M
    "gemini-2.5-flash": (0.15, 0.60),
}

# Models that charge more per token once the prompt passes a size: (prompt tokens, input, output).
LONG_PROMPT_PRICING_PER_1M: dict[str, tuple[int, float, float]] = {
    "claude-haiku-5-5": (100_000, 0.50, 2.50),
    "gpt-6-astra": (272_000, 20.00, 75.00),
    "gpt-6.2-astra": (272_000, 16.00, 60.00),
    "gpt-6.3-astra": (272_000, 16.00, 60.00),
    "gpt-6-sol": (272_000, 4.00, 15.00),
    "gpt-6.1-sol": (272_000, 4.00, 15.00),
    "gpt-6.2-sol": (272_000, 4.00, 15.00),
    "gpt-6.1-terra": (272_000, 2.00, 7.50),
    "gpt-6-luna": (272_000, 0.20, 0.75),
    "gpt-5.6-sol": (272_000, 10.00, 45.00),
    "gpt-5.6-terra": (272_000, 4.00, 18.00),
    "gpt-5.6-luna": (272_000, 0.40, 1.80),
    "gpt-5.5": (272_000, 10.00, 45.00),
    "gpt-5.5-pro": (272_000, 60.00, 270.00),
    "gpt-5.4": (272_000, 5.00, 22.50),
    "gpt-5.4-pro": (272_000, 60.00, 270.00),
    "gemini-3.1-pro": (200_000, 4.00, 18.00),
}

FRONTIER_MODELS = {
    "gpt-5", "gpt-4o", "o3", "gemini-2.5-pro",
    "claude-opus-4", "claude-sonnet-4", "claude-opus-5", "claude-sonnet-5", "claude-fable-5",
}


def price_per_1m(model: str, prompt_tokens: float = 0) -> tuple[float, float] | None:
    """Return (input, output) list prices for the longest matching model name, or None if unknown."""
    m = (model or "").strip().lower()
    key = max((k for k in MODEL_PRICING_PER_1M if k in m), key=len, default=None)
    if key is None:
        return None
    long = LONG_PROMPT_PRICING_PER_1M.get(key)
    if long and prompt_tokens > long[0]:
        return long[1], long[2]
    return MODEL_PRICING_PER_1M[key]


# Prices the user set with `proxy --price`. They win over the table.
PRICE_OVERRIDES: dict[str, tuple[float, float]] = {}


def limit_price_per_1m(model: str, prompt_tokens: float = 0) -> tuple[float, float]:
    """Price for a spending limit. A model we do not know counts as an expensive one, so the limit stops early, not late."""
    m = (model or "").strip().lower()
    override = max((k for k in PRICE_OVERRIDES if k in m), key=len, default=None)
    if override is not None:
        return PRICE_OVERRIDES[override]
    known = max((k for k in MODEL_PRICING_PER_1M if k in m), key=len, default=None)
    if "-pro" in m and "gemini" not in m and (known is None or "-pro" not in known):
        return 30.00, 180.00
    return price_per_1m(m, prompt_tokens) or (10.00, 50.00)


def is_priced(model: str) -> bool:
    m = (model or "").strip().lower()
    return any(k in m for k in (*MODEL_PRICING_PER_1M, *PRICE_OVERRIDES))


FAST_MODEL_HINTS = ("mini", "flash", "haiku", "nano", "lite")
FAST_MODEL_DISCOUNT = 0.80  # Conservative 80% cost reduction when routing trivial spans to mini/flash


def _validate_params(window_days: int, audit_fee_usd: float) -> None:
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 1:
        raise ValueError("window_days must be an integer >= 1")
    if isinstance(audit_fee_usd, bool) or math.isnan(audit_fee_usd) or math.isinf(audit_fee_usd) or audit_fee_usd < 0:
        raise ValueError("audit_fee_usd must be a finite number >= 0")


def _read_utf8_text(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Input file is not valid UTF-8: {path}") from exc


def get_sample_trace_path() -> Path:
    """Return path to bundled synthetic_otel_7d.jsonl sample trace."""
    try:
        resource = importlib.resources.files("agent_cost_audit").joinpath("data/synthetic_otel_7d.jsonl")
        candidate = Path(str(resource))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    return Path(__file__).resolve().parent / "data" / "synthetic_otel_7d.jsonl"


def _is_frontier_model(model: str) -> bool:
    m = model.strip().lower()
    if any(h in m for h in FAST_MODEL_HINTS):
        return False
    return any(fm in m for fm in FRONTIER_MODELS)


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


SUCCESS_OUTCOMES = frozenset({"ok", "success", "successful", "succeeded", "completed", "resolved", "recovered"})


def _task_result(outcomes: list[Any], failed: bool) -> tuple[bool, bool]:
    """Return (successful, assumed). Without a recorded outcome, a task with no failure is assumed successful."""
    recorded = [str(o).strip().lower() for o in outcomes if o is not None and str(o).strip()]
    if failed:
        return False, False
    if recorded:
        return recorded[-1] in SUCCESS_OUTCOMES, False
    return True, True


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "y"}


def _estimate_span_cost(row: dict[str, Any]) -> float:
    if row.get("cost_usd") not in (None, ""):
        return _to_float(row.get("cost_usd"))
    model = str(row.get("model", "")).strip().lower()
    in_tok = _to_float(row.get("input_tokens"))
    out_tok = _to_float(row.get("output_tokens"))
    rates = price_per_1m(model, in_tok)
    if rates:
        return (in_tok / 1_000_000.0) * rates[0] + (out_tok / 1_000_000.0) * rates[1]
    return 0.0


@dataclass
class AuditSummary:
    source_format: str
    window_days: int
    audit_fee_usd: float
    total_records: int
    total_sessions: int
    total_spend_usd: float
    recoverable_waste_usd: float
    annualized_spend_usd: float
    annualized_recoverable_usd: float
    passes_3x_fee_bar: bool
    breakdown: dict[str, float]
    top_offenders: list[dict[str, Any]]
    notes: list[str]
    successful_tasks: int = 0
    tasks_without_outcome: int = 0
    cost_per_successful_task_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_format": self.source_format,
            "window_days": self.window_days,
            "audit_fee_usd": self.audit_fee_usd,
            "total_records": self.total_records,
            "total_sessions": self.total_sessions,
            "total_spend_usd": self.total_spend_usd,
            "recoverable_waste_usd": self.recoverable_waste_usd,
            "annualized_spend_usd": self.annualized_spend_usd,
            "annualized_recoverable_usd": self.annualized_recoverable_usd,
            "passes_3x_fee_bar": self.passes_3x_fee_bar,
            "breakdown": dict(self.breakdown),
            "top_offenders": [dict(item) for item in self.top_offenders],
            "notes": list(self.notes),
            "successful_tasks": self.successful_tasks,
            "tasks_without_outcome": self.tasks_without_outcome,
            "cost_per_successful_task_usd": self.cost_per_successful_task_usd,
        }


def analyze_jsonl_text(text: str, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    traces: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total_records = 0

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON on line {lineno}: {exc.msg}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"Expected JSON object on line {lineno}, got {type(row).__name__}")
        total_records += 1
        trace_id = str(row.get("trace_id") or row.get("run_id") or f"unknown-{total_records}")
        row["_cost"] = _estimate_span_cost(row)
        traces[trace_id].append(row)

    total_spend = 0.0
    retry_loop_waste = 0.0
    failure_tax_waste = 0.0
    model_overprovision_waste = 0.0
    successful = without_outcome = 0
    offenders: list[dict[str, Any]] = []

    for trace_id, spans in traces.items():
        trace_cost = sum(s["_cost"] for s in spans)
        total_spend += trace_cost

        # 1. Failure tax: trace ended in error or escalation
        trace_failed = any(
            str(s.get("status", "")).lower() in {"error", "failed", "timeout", "escalated"}
            for s in spans
        ) and not any(str(s.get("trace_outcome", "")).lower() == "recovered" for s in spans)

        # A call the proxy blocked means the task did not finish, unless an outcome says it did.
        blocked = ["blocked"] if any(str(s.get("status", "")).lower() == "blocked" for s in spans) else []
        ok, assumed = _task_result(blocked + [s.get("trace_outcome") for s in spans], trace_failed)
        successful += ok
        without_outcome += assumed

        # 2. Retry loops: same tool_name called > 2 times in one trace
        tool_counts: dict[str, list[float]] = defaultdict(list)
        for s in spans:
            tname = str(s.get("tool_name") or "").strip()
            if tname:
                tool_counts[tname].append(s["_cost"])

        trace_retry_waste = 0.0
        looped_tools: list[str] = []
        for tname, costs in tool_counts.items():
            if len(costs) > 2:
                # Keep first 2 calls as legitimate; flag 3rd+ calls as retry-loop waste
                trace_retry_waste += sum(costs[2:])
                looped_tools.append(f"{tname}x{len(costs)}")

        # Avoid double-counting if entire trace is a failure
        trace_fail_waste = 0.0
        trace_routing_waste = 0.0
        if trace_failed:
            trace_fail_waste = max(0.0, trace_cost - trace_retry_waste)
        else:
            # 3. Model over-provisioning on short/simple spans (<= 400 in, <= 120 out, no tool call)
            for s in spans:
                model = str(s.get("model", "")).strip().lower()
                in_tok = _to_float(s.get("input_tokens"))
                out_tok = _to_float(s.get("output_tokens"))
                has_tool = bool(s.get("tool_name"))
                if (
                    _is_frontier_model(model)
                    and not has_tool
                    and in_tok <= 400
                    and out_tok <= 120
                    and s["_cost"] > 0
                ):
                    trace_routing_waste += s["_cost"] * FAST_MODEL_DISCOUNT

        retry_loop_waste += trace_retry_waste
        failure_tax_waste += trace_fail_waste
        model_overprovision_waste += trace_routing_waste

        trace_total_waste = trace_retry_waste + trace_fail_waste + trace_routing_waste
        if trace_total_waste > 0:
            reasons = []
            if trace_retry_waste > 0:
                reasons.append(f"retry_loops({','.join(looped_tools)})")
            if trace_fail_waste > 0:
                reasons.append("failed_trace")
            if trace_routing_waste > 0:
                reasons.append("frontier_model_on_trivial_span")
            offenders.append(
                {
                    "id": trace_id,
                    "spend_usd": round(trace_cost, 4),
                    "waste_usd": round(trace_total_waste, 4),
                    "spans": len(spans),
                    "reasons": reasons,
                }
            )

    recoverable = retry_loop_waste + failure_tax_waste + model_overprovision_waste
    return _build_summary(
        source_format="otel_langsmith_jsonl",
        window_days=window_days,
        audit_fee_usd=audit_fee_usd,
        total_records=total_records,
        total_sessions=len(traces),
        successful=successful,
        without_outcome=without_outcome,
        total_spend=total_spend,
        recoverable=recoverable,
        breakdown={
            "retry_loop_waste_usd": round(retry_loop_waste, 2),
            "failed_trace_tax_usd": round(failure_tax_waste, 2),
            "model_overprovisioning_usd": round(model_overprovision_waste, 2),
        },
        offenders=offenders,
        notes=[
            "Retry loops counted strictly on 3rd+ repeated invocations of the same tool within a single trace.",
            "No double-counting between retry-loop waste and failed-trace tax.",
        ],
    )


def analyze_jsonl(path: Path, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    return analyze_jsonl_text(_read_utf8_text(path), window_days=window_days, audit_fee_usd=audit_fee_usd)


def analyze_flex_csv_text(text: str, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if reader.fieldnames is None:
        raise ValueError("CSV input is missing a header row")
    fieldnames = set(reader.fieldnames)
    if "action_type" not in fieldnames or not ({"credits_used", "unit_cost_usd"} & fieldnames):
        raise ValueError(
            "Flex CSV missing required columns: requires 'action_type' and at least one of 'credits_used' or 'unit_cost_usd'"
        )

    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total_records = 0
    for row in reader:
        total_records += 1
        sid = str(row.get("session_id") or f"session-{total_records}")
        # Default Salesforce Flex Credit: $500 / 100k credits = $0.005/credit ($0.10 per 20-credit action)
        cost = _to_float(row.get("unit_cost_usd"))
        if cost == 0.0 and row.get("credits_used"):
            cost = _to_float(row.get("credits_used")) * 0.005
        row["_cost"] = cost
        sessions[sid].append(row)

    total_spend = 0.0
    redundant_action_waste = 0.0
    no_crm_impact_waste = 0.0
    successful = without_outcome = 0
    offenders: list[dict[str, Any]] = []

    for sid, rows in sessions.items():
        s_cost = sum(r["_cost"] for r in rows)
        total_spend += s_cost

        action_counts: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            atype = str(r.get("action_type") or "unknown").strip()
            action_counts[atype].append(r["_cost"])

        s_redundant = sum(sum(costs[2:]) for costs in action_counts.values() if len(costs) > 2)
        crm_updated = any(_to_bool(r.get("crm_record_updated")) for r in rows)
        failed = all(str(r.get("outcome_status", "")).lower() in {"abandoned", "failed", "escalated"} for r in rows)

        ok, assumed = _task_result(
            ["completed"] if crm_updated else [r.get("outcome_status") for r in rows], failed and not crm_updated
        )
        successful += ok
        without_outcome += assumed

        s_no_impact = 0.0
        if not crm_updated and failed:
            s_no_impact = max(0.0, s_cost - s_redundant)

        redundant_action_waste += s_redundant
        no_crm_impact_waste += s_no_impact
        s_waste = s_redundant + s_no_impact
        if s_waste > 0:
            reasons = []
            if s_redundant > 0:
                reasons.append("redundant_flex_actions")
            if s_no_impact > 0:
                reasons.append("abandoned_no_crm_update")
            offenders.append(
                {
                    "id": sid,
                    "spend_usd": round(s_cost, 4),
                    "waste_usd": round(s_waste, 4),
                    "actions": len(rows),
                    "reasons": reasons,
                }
            )

    recoverable = redundant_action_waste + no_crm_impact_waste
    return _build_summary(
        source_format="salesforce_flex_credits_csv",
        window_days=window_days,
        audit_fee_usd=audit_fee_usd,
        total_records=total_records,
        total_sessions=len(sessions),
        successful=successful,
        without_outcome=without_outcome,
        total_spend=total_spend,
        recoverable=recoverable,
        breakdown={
            "redundant_action_loops_usd": round(redundant_action_waste, 2),
            "abandoned_no_crm_impact_usd": round(no_crm_impact_waste, 2),
        },
        offenders=offenders,
        notes=[
            "Defaults to $0.005/Flex Credit ($0.10 per 20-credit standard action) when unit_cost_usd is omitted.",
            "Flags sessions with 3+ repeated identical action_types or zero CRM record updates + abandoned/escalated status.",
        ],
    )


def analyze_flex_csv(path: Path, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    return analyze_flex_csv_text(_read_utf8_text(path), window_days=window_days, audit_fee_usd=audit_fee_usd)


def analyze_resolution_csv_text(text: str, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if reader.fieldnames is None:
        raise ValueError("CSV input is missing a header row")
    if "billed_usd" not in set(reader.fieldnames):
        raise ValueError("Resolution CSV missing required column: 'billed_usd'")

    total_records = 0
    total_spend = 0.0
    reopened_waste = 0.0
    escalated_waste = 0.0
    successful = 0
    offenders: list[dict[str, Any]] = []

    for row in reader:
        total_records += 1
        cid = str(row.get("conversation_id") or f"conv-{total_records}")
        billed = _to_float(row.get("billed_usd"))
        total_spend += billed
        if billed <= 0:
            continue

        reopened = _to_bool(row.get("customer_reopened_within_72h"))
        escalated = _to_bool(row.get("human_escalated"))
        reasons = []
        waste = 0.0
        if reopened:
            reopened_waste += billed
            waste = billed
            reasons.append("reopened_within_72h")
        elif escalated:
            escalated_waste += billed
            waste = billed
            reasons.append("billed_despite_human_escalation")
        else:
            successful += 1

        if waste > 0:
            offenders.append(
                {
                    "id": cid,
                    "spend_usd": round(billed, 2),
                    "waste_usd": round(waste, 2),
                    "reasons": reasons,
                }
            )

    recoverable = reopened_waste + escalated_waste
    return _build_summary(
        source_format="outcome_resolution_csv",
        window_days=window_days,
        audit_fee_usd=audit_fee_usd,
        total_records=total_records,
        total_sessions=total_records,
        successful=successful,
        without_outcome=0,
        total_spend=total_spend,
        recoverable=recoverable,
        breakdown={
            "false_positive_reopened_72h_usd": round(reopened_waste, 2),
            "billed_after_human_escalation_usd": round(escalated_waste, 2),
        },
        offenders=offenders,
        notes=[
            "Reconciles vendor-declared automated resolutions (e.g., Intercom Fin $0.99, Zendesk $1.50) against 72h reopen and human-escalation logs.",
        ],
    )


def analyze_resolution_csv(path: Path, window_days: int = 7, audit_fee_usd: float = 999.0) -> AuditSummary:
    _validate_params(window_days, audit_fee_usd)
    return analyze_resolution_csv_text(_read_utf8_text(path), window_days=window_days, audit_fee_usd=audit_fee_usd)


def _build_summary(
    *,
    source_format: str,
    window_days: int,
    audit_fee_usd: float,
    total_records: int,
    total_sessions: int,
    successful: int,
    without_outcome: int,
    total_spend: float,
    recoverable: float,
    breakdown: dict[str, float],
    offenders: list[dict[str, Any]],
    notes: list[str],
) -> AuditSummary:
    scale = 365.0 / max(1, window_days)
    ann_spend = total_spend * scale
    ann_recov = recoverable * scale
    top = sorted(offenders, key=lambda x: x["waste_usd"], reverse=True)[:10]
    return AuditSummary(
        source_format=source_format,
        window_days=window_days,
        audit_fee_usd=audit_fee_usd,
        total_records=total_records,
        total_sessions=total_sessions,
        total_spend_usd=round(total_spend, 2),
        recoverable_waste_usd=round(recoverable, 2),
        annualized_spend_usd=round(ann_spend, 2),
        annualized_recoverable_usd=round(ann_recov, 2),
        passes_3x_fee_bar=(ann_recov > 0.0 and ann_recov >= 3.0 * audit_fee_usd),
        breakdown=breakdown,
        top_offenders=top,
        notes=notes,
        successful_tasks=successful,
        tasks_without_outcome=without_outcome,
        cost_per_successful_task_usd=round(total_spend / successful, 2) if successful else None,
    )


def render_json(summary: AuditSummary) -> str:
    return json.dumps(summary.to_dict(), indent=2) + "\n"


def _success_line(s: AuditSummary) -> str:
    if s.cost_per_successful_task_usd is None:
        return "n/a (no successful tasks in this window)"
    line = f"${s.cost_per_successful_task_usd:,.2f} ({s.successful_tasks:,} of {s.total_sessions:,} tasks)"
    if s.tasks_without_outcome:
        line = f"Estimate of {line}. {s.tasks_without_outcome:,} had no recorded outcome and count as successful because no failure was logged"
    return line


def render_markdown(s: AuditSummary, label: str = "", include_cta: bool = True) -> str:
    waste_pct = (s.recoverable_waste_usd / s.total_spend_usd * 100.0) if s.total_spend_usd > 0 else 0.0
    lines = [
        f"# Norynta AI — Agent Action-Inflation & Failure-Tax Audit{f' ({label})' if label else ''}",
        "",
        f"- **Source Format:** `{s.source_format}`",
        f"- **Sample Window:** {s.window_days} days ({s.total_records:,} records across {s.total_sessions:,} traces/sessions)",
        f"- **Observed Window Spend:** ${s.total_spend_usd:,.2f}",
        f"- **Cost per Successful Task:** {_success_line(s)}",
        f"- **Flagged Cost in Sample:** ${s.recoverable_waste_usd:,.2f} ({waste_pct:.1f}%)",
        f"- **Annualized Spend Run-Rate:** ${s.annualized_spend_usd:,.2f}/yr",
        f"- **Projected Flagged Cost if the Sample Repeats:** **${s.annualized_recoverable_usd:,.2f}/yr**",
        f"- **Break-even:** A ${s.audit_fee_usd:,.2f} fee requires ${s.audit_fee_usd/12:,.2f}/month in savings over one year, before implementation costs.",
        "- **Check the estimate:** Some flagged calls may be necessary. Confirm any savings against your bills.",
        "",
        "## Waste Breakdown (Sample Window)",
        "| Category | Flagged Cost (USD) |",
        "|---|---:|",
    ]
    for k, v in s.breakdown.items():
        lines.append(f"| `{k}` | ${v:,.2f} |")

    lines.extend(
        [
            "",
            "## Top Offending Traces / Sessions (Evidence Log)",
            "| ID | Spend (USD) | Flagged Waste (USD) | Reasons |",
            "|---|---:|---:|---|",
        ]
    )
    for o in s.top_offenders:
        lines.append(f"| `{o['id']}` | ${o['spend_usd']:,.4f} | ${o['waste_usd']:,.4f} | {', '.join(o['reasons'])} |")

    lines.extend(["", "## Methodology Notes"])
    for n in s.notes:
        lines.append(f"- {n}")

    lines.extend(["", f"> {ZERO_LIABILITY_DISCLAIMER}"])

    if include_cta:
        lines.extend(
            [
                "",
                "## Next Steps",
                f"- **Guardrails & MCP Pre-Audit:** Scan tool manifests at {CTA_MCPGATE_URL} ($49 Pro Pass / $149/mo Team Guard).",
                f"- **Trace audit** · {CTA_AUDIT_OFFER} https://runtime.norynta.com/request/audit?utm_source=cli-report",
            ]
        )

    return "\n".join(lines) + "\n"


def evaluate_dec29_stop_rule(
    qualified_conversations: int,
    prepaid_audits: int,
    conversation_limit: int = 20,
) -> dict[str, Any]:
    """Evaluate the Norynta AI Dec 29 (#7042) pivot trigger."""
    if qualified_conversations < 0 or prepaid_audits < 0 or conversation_limit <= 0:
        raise ValueError("Counts must be non-negative and conversation_limit > 0")
    if prepaid_audits > 0:
        return {
            "trigger_fallback": False,
            "decision": "CONTINUE_OR_DELIVER_PILOT",
            "qualified_conversations": qualified_conversations,
            "prepaid_audits": prepaid_audits,
            "conversation_limit": conversation_limit,
        }
    if qualified_conversations >= conversation_limit:
        return {
            "trigger_fallback": True,
            "decision": "STOP_HOME_SERVICE_AND_TRIGGER_48H_AGENT_COST_TEST",
            "qualified_conversations": qualified_conversations,
            "prepaid_audits": prepaid_audits,
            "conversation_limit": conversation_limit,
        }
    return {
        "trigger_fallback": False,
        "decision": "INSUFFICIENT_REACH",
        "qualified_conversations": qualified_conversations,
        "prepaid_audits": prepaid_audits,
        "conversation_limit": conversation_limit,
    }


def evaluate_48h_demand_gate(
    *,
    paid_checkouts: int,
    booked_audit_calls: int,
    leads_contacted: int,
    positive_replies: int,
    paid_revenue_usd: float,
    successful_outcomes: int,
    audit_fee_usd: float = 999.0,
    total_spend_usd: float = 0.0,
    recoverable_waste_usd: float = 0.0,
    window_days: int = 7,
) -> dict[str, Any]:
    """Evaluate Track A 48h GO / ITERATE / KILL thresholds and unit-economics metrics."""
    if min(paid_checkouts, booked_audit_calls, leads_contacted, positive_replies, successful_outcomes) < 0:
        raise ValueError("Counts must be non-negative")
    positive_reply_rate = (positive_replies / leads_contacted) if leads_contacted > 0 else 0.0
    paid_invoices_per_outcome = (
        round(paid_checkouts / successful_outcomes, 4) if successful_outcomes > 0 else None
    )
    cost_delta_pct = (
        round((recoverable_waste_usd / total_spend_usd) * 100.0, 2) if total_spend_usd > 0 else 0.0
    )
    annualized_recoverable = recoverable_waste_usd * (365.0 / max(1, window_days))
    monthly_savings = annualized_recoverable / 12.0
    payback_months = round(audit_fee_usd / monthly_savings, 2) if monthly_savings > 0 else None

    if (paid_checkouts >= 2 and paid_revenue_usd >= 998.0) or (
        paid_checkouts >= 1 and booked_audit_calls >= 3
    ):
        verdict = "GO"
    elif paid_checkouts == 0 and positive_reply_rate >= 0.08:
        verdict = "ITERATE"
    elif paid_checkouts == 0 and leads_contacted >= 100 and positive_reply_rate < 0.03:
        verdict = "KILL"
    else:
        verdict = "HOLD_INSUFFICIENT_REACH"

    return {
        "track": "A_AGENT_COST_AUDIT",
        "verdict": verdict,
        "paid_checkouts": paid_checkouts,
        "booked_audit_calls": booked_audit_calls,
        "leads_contacted": leads_contacted,
        "positive_replies": positive_replies,
        "positive_reply_rate": round(positive_reply_rate, 4),
        "paid_revenue_usd": round(paid_revenue_usd, 2),
        "successful_outcomes": successful_outcomes,
        "paid_invoices_per_outcome": paid_invoices_per_outcome,
        "cost_delta_pct": cost_delta_pct,
        "payback_months": payback_months,
    }


def evaluate_48h_robotics_gate(
    *,
    labs_prepaid_willing: int,
    supply_rigs_confirmed: int,
    labs_demand_interest: int,
    labs_contacted: int = 25,
    franka_only_demand: bool = False,
) -> dict[str, Any]:
    """Evaluate Track B (Robotics Eval Exchange) 48h GO / ITERATE / KILL thresholds."""
    if labs_prepaid_willing >= 2 and supply_rigs_confirmed >= 5:
        verdict = "GO"
    elif supply_rigs_confirmed >= 5 and franka_only_demand:
        verdict = "ITERATE"
    elif labs_demand_interest == 0 and labs_contacted >= 25:
        verdict = "KILL"
    else:
        verdict = "HOLD_INSUFFICIENT_REACH"
    return {
        "track": "B_ROBOTICS_EVAL",
        "verdict": verdict,
        "labs_prepaid_willing": labs_prepaid_willing,
        "supply_rigs_confirmed": supply_rigs_confirmed,
        "labs_demand_interest": labs_demand_interest,
        "labs_contacted": labs_contacted,
    }


def _xml_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def render_badge_svg(summary: AuditSummary, *, label: str = "") -> str:
    """Render a zero-dependency flat SVG badge summarizing the audit for READMEs/reports."""
    left_text = (label.strip() if label and label.strip() else "Norynta Runtime")[:40]
    monthly = summary.annualized_recoverable_usd / 12.0
    if monthly >= 1.0:
        right_text = f"${monthly:,.0f}/mo recoverable"
        right_color = "#105845"
    elif summary.recoverable_waste_usd > 0:
        right_text = f"${summary.recoverable_waste_usd:,.2f} recoverable"
        right_color = "#105845"
    else:
        right_text = "Spend Guard Verified"
        right_color = "#126554"

    left_w = max(96, len(left_text) * 7 + 18)
    right_w = max(124, len(right_text) * 7 + 18)
    total_w = left_w + right_w
    left_x = left_w / 2.0
    right_x = left_w + right_w / 2.0
    title = _xml_escape(f"{left_text}: {right_text}")
    left_esc = _xml_escape(left_text)
    right_esc = _xml_escape(right_text)

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="24" role="img" aria-label="{title}">'
        f"<title>{title}</title>"
        f'<rect width="{left_w}" height="24" rx="4" fill="#172f2a"/>'
        f'<rect x="{left_w - 4}" width="{right_w + 4}" height="24" rx="4" fill="{right_color}"/>'
        f'<rect x="{left_w - 4}" width="4" height="24" fill="{right_color}"/>'
        f'<g fill="#ffffff" text-anchor="middle" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11" font-weight="600">'
        f'<text x="{left_x:.1f}" y="16">{left_esc}</text>'
        f'<text x="{right_x:.1f}" y="16">{right_esc}</text>'
        f"</g></svg>\n"
    )
