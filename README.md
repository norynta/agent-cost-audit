# Norynta AI — `agent-cost-audit` (`v0.4.0`)

Zero-dependency Python 3.9+ stdlib-only **in-line AI-agent runtime circuit breaker, MCP/LLM tool firewall**, deterministic trace-cost CLI, GitHub Action, and self-contained browser demo. Stop runaway agent spend, retry loops, unauthorized tool calls, and false-positive resolution billing **before the invoice or damage hits**.

## Check a provider invoice against your ledger

[Compare two CSV exports locally](https://norynta.github.io/agent-cost-audit/reconcile.html) or open `reconcile.html` offline. No installation, login or API key required.

Use one row per request from each source for the same period and account. Map the shared request ID and USD cost to this unquoted CSV format. Remove all other fields.

```csv
request_id,cost_usd
req_001,0.00375
req_002,0.018
```

The report separates price differences from duplicate IDs and missing records on either side. Only one-to-one matches count toward the net difference. Repeated IDs may reflect split charges. Check taxes, cached tokens, discounts and billing windows before disputing an invoice. This tool cannot reconcile aggregated invoices without request IDs.

For a scoped [48-hour trace audit inquiry](mailto:zach@norynta.com?subject=Invoice%20match%20audit%20inquiry), describe the provider and the decision you need to make. Keep raw logs and keys private.

## In-Line Runtime Circuit Breaker & Tool Firewall (`v0.4.0`)

Drop Norynta in front of any OpenAI, Anthropic, or MCP agent in **one line** (zero external dependencies):

```bash
python3 -m agent_cost_audit proxy \
  --port 8787 \
  --upstream https://api.openai.com \
  --max-cost-usd 25.00 \
  --max-session-cost-usd 2.00 \
  --max-retries 3 \
  --block-tools "delete_*,drop_*,exec_*,shell_*" \
  --log-file ./norynta-traces.jsonl

# Point your agent SDK at the local circuit breaker:
export OPENAI_BASE_URL=http://127.0.0.1:8787/v1
```

Or run as a Docker / Kubernetes sidecar:

```bash
docker build -t norynta-runtime .
docker run -p 8787:8787 norynta-runtime --max-cost-usd 50 --block-tools "delete_*,drop_*,exec_*"
```

What the runtime proxy enforces in real time:
- **Hard Global & Per-Session Spend Caps** (`--max-cost-usd`, `--max-session-cost-usd` via `X-Norynta-Session`): blocks runaway spend with HTTP `429` (`norynta_budget_exceeded`) *before* the upstream call executes.
- **Runaway Retry / Loop Breaker** (`--max-retries`, `--loop-window-sec`): fingerprints identical prompts/tool calls and trips with HTTP `429` (`norynta_loop_detected`) instead of burning tokens in an infinite loop.
- **MCP & LLM Tool-Execution Firewall** (`--block-tools`): blocks unauthorized MCP JSON-RPC `tools/call` requests *and* intercepts OpenAI `tool_calls` / Anthropic `tool_use` responses matching glob patterns with HTTP `403` (`norynta_tool_blocked`).
- **Cryptographic JSONL Audit Trail** (`--log-file`): logs every allowed & blocked call with a `receipt_sha256`, directly auditable by `agent-cost-audit <log> --format jsonl`.
- **Live Telemetry**: `GET http://127.0.0.1:8787/_norynta/stats` reports live spend, blocked loops, blocked tools, and estimated dollars saved.

## Supported Formats

1. **OTel / LangSmith JSONL (`jsonl`)** — flags 3rd+ repeated calls of the same `tool_name` per trace, failed/timed-out/escalated traces (without double-counting retry loops), and frontier-model over-provisioning on trivial spans (`<= 400` input tokens, `<= 120` output tokens, no tool call).
2. **Salesforce Agentforce Flex Credit CSV (`flex_csv`)** — defaults to `$0.005/credit` (`$0.10` per 20-credit action) when `unit_cost_usd` is omitted; flags 3rd+ identical `action_type` loops and abandoned/failed/escalated sessions with zero CRM record updates.
3. **Intercom Fin / Zendesk Resolution CSV (`resolution_csv`)** — reconciles `billed_usd` against `customer_reopened_within_72h` and `human_escalated` flags without double-counting rows with both flags set.

## Quickstart (Zero Dependencies)

### Install v0.4.0 from GitHub

In a Python 3.9+ virtual environment, install the source archive pinned to the v0.4.0 release commit. This command works without a published PyPI package. The build uses setuptools.

```bash
python -m pip install "https://github.com/norynta/agent-cost-audit/archive/6d216cbe01f80d4ceb393409f401606c7324d28a.zip"
agent-cost-audit --version
agent-cost-audit demo --json
```

The demo reads bundled synthetic data. Expect seven records in four sessions. No API key or live billing account is required.

### Run from a checkout

Run the bundled synthetic demo in the repository root without installing:

```bash
python3 -m agent_cost_audit demo
```

Analyze your own trace or billing export:

```bash
python3 -m agent_cost_audit sample_data/synthetic_otel_7d.jsonl --format jsonl --window-days 7
python3 -m agent_cost_audit audit path/to/flex_credits.csv --format flex_csv --window-days 7 --json
python3 analyze_traces.py path/to/resolutions.csv --format resolution_csv --out-md report.md --out-json report.json
```

Or install locally as an editable CLI (`agent-cost-audit`):

```bash
pip install --no-build-isolation -e .
agent-cost-audit demo
```

## GitHub Action Usage

Use the bundled composite action (`action.yml`) in any repository:

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with:
    python-version: "3.11"
- uses: ./
  with:
    trace-file: sample_data/synthetic_otel_7d.jsonl
    format: jsonl
    window-days: "7"
    audit-fee: "999"
```

See `.github/workflows/agent-cost-audit.yml` for a complete CI workflow that auto-detects both standalone and monorepo (`work/agent-cost-audit/`) layouts.

## Static Browser Demo

**Live Demo:** [https://norynta.github.io/agent-cost-audit/](https://norynta.github.io/agent-cost-audit/)

Or open `index.html` directly in any browser (or serve locally with `python3 -m http.server`). It runs 100% locally in vanilla JavaScript with zero external network calls or CDN scripts and matches the Python engine across all three formats.

## Run Tests

```bash
python3 -m unittest -v test_analyze_traces.py
python3 -m unittest discover -s tests -p "test_*.py" -v
```

## Next Steps

- **Pre-Audit MCP & Tool Guardrails:** Scan tool manifests in 10 seconds at [https://mcpgate.norynta.com](https://mcpgate.norynta.com) (`$49` Pro Pass / `$149/mo` Team Guard).
- **48-Hour Deterministic Trace Audit:** `$999` flat fee with a **3x Fee Guarantee** (if we do not identify at least `$3,000/yr` in verifiable recoverable waste, 100% refund). Visit [https://mcpgate.norynta.com](https://mcpgate.norynta.com).

> DISCLAIMER: Informational technical cost & reliability audit only. Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. All savings estimates are derived strictly from the submitted sample window and should be verified against your billing ledger before vendor dispute or config changes.
