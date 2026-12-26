# Norynta AI — Agent Action-Inflation & Failure-Tax Audit (SYNTHETIC DEMO — NOT CUSTOMER DATA)

- **Source Format:** `otel_langsmith_jsonl`
- **Sample Window:** 7 days (7 records across 4 traces/sessions)
- **Observed Window Spend:** $113.00
- **Cost per Successful Task:** Estimate of $37.67 (3 of 4 tasks). 3 had no recorded outcome and count as successful because no failure was logged
- **Flagged Cost in Sample:** $81.00 (71.7%)
- **Annualized Spend Run-Rate:** $5,892.14/yr
- **Projected Flagged Cost if the Sample Repeats:** **$4,223.57/yr**
- **Break-even:** A $999.00 fee requires $83.25/month in savings over one year, before implementation costs.
- **Check the estimate:** Some flagged calls may be necessary. Confirm any savings against your bills.

## Waste Breakdown (Sample Window)
| Category | Flagged Cost (USD) |
|---|---:|
| `retry_loop_waste_usd` | $34.00 |
| `failed_trace_tax_usd` | $35.00 |
| `model_overprovisioning_usd` | $12.00 |

## Top Offending Traces / Sessions (Evidence Log)
| ID | Spend (USD) | Flagged Waste (USD) | Reasons |
|---|---:|---:|---|
| `syn-trace-002` | $35.0000 | $35.0000 | failed_trace |
| `syn-trace-001` | $60.5000 | $34.0000 | retry_loops(crm_lookupx4) |
| `syn-trace-003` | $15.0000 | $12.0000 | frontier_model_on_trivial_span |

## Methodology Notes
- Retry loops counted strictly on 3rd+ repeated invocations of the same tool within a single trace.
- No double-counting between retry-loop waste and failed-trace tax.

> DISCLAIMER: Informational technical cost & reliability audit only. Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. All savings estimates are derived strictly from the submitted sample window and should be verified against your billing ledger before vendor dispute or config changes.
