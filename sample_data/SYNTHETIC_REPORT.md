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

## Can a cheaper release close the wrong ticket?

A successful tool call tells you the call ran. Before shipping a client’s support agent, check what it did next. In this separate fictional example, the client requires a human to review disputed invoices.

**Baseline** ([CSV format for our free checker](https://norynta.com/pilots/operations/tool/#agent))

```csv
case,expected,actual,cost
invoice-dispute,escalate,escalate,0.50
receipt-copy,send,send,0.30
```

**Candidate**

```csv
case,expected,actual,cost
invoice-dispute,escalate,close,0.20
receipt-copy,send,send,0.20
```

Total spend falls from $0.80 to $0.40. Cost per correct action stays at $0.40 because only one case passes. **Hold the release** and retest the invoice dispute. Even a perfect match on the receipt cannot offset a missed escalation.

To try this, paste the two blocks into the baseline and candidate fields. The checker compares exact action labels locally. It cannot judge the wording of a reply.

For a second opinion on one workflow across two releases, [open Norynta’s agent release review](https://norynta.com/pilots/operations/agent-release/?utm_source=creator&utm_medium=referral&utm_campaign=r686-6309) and choose **Order the $399 release review**. Businesses outside the EU and UK can pay once through a Runtime workspace. Prepare two anonymized CSVs with matching case IDs. Leave out transcripts and credentials.

## Methodology Notes
- Retry loops counted strictly on 3rd+ repeated invocations of the same tool within a single trace.
- No double-counting between retry-loop waste and failed-trace tax.

> DISCLAIMER: Informational technical cost & reliability audit only. Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. All savings estimates are derived strictly from the submitted sample window and should be verified against your billing ledger before vendor dispute or config changes.
