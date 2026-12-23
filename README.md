# Norynta AI — `agent-cost-audit` (`v0.4.0`)

Find repeated calls and failed runs in AI agent traces. The Python 3.9+ proxy can block repeated requests and unwanted tool calls. Use the CLI, GitHub Action or browser demo to investigate costs without sending traces to a model.

[Explore a seven-day sample audit](https://norynta.com/pilots/agent-cost-audit/?utm_source=github&utm_medium=referral&utm_campaign=agent-cost-audit&utm_content=readme-v1). See why the tool flags $34 from two repeated CRM lookups and what to check before cutting retries.

## Check a provider invoice against your ledger

[Compare two CSV exports locally](https://norynta.github.io/agent-cost-audit/reconcile.html) or open `reconcile.html` offline. No installation, login or API key required.

Use one row per request from each source for the same period and account. Map the shared request ID and USD cost to this unquoted CSV format. Remove all other fields.

```csv
request_id,cost_usd
req_001,0.00375
req_002,0.018
```

The report separates price differences from duplicate IDs and missing records on either side. Only one-to-one matches count toward the net difference. Repeated IDs may reflect split charges. Check taxes, cached tokens, discounts and billing windows before disputing an invoice. This tool cannot reconcile aggregated invoices without request IDs.

[Scope a $999, 48-hour audit](https://norynta.github.io/agent-cost-audit/scope.html?from=repo) for a single bill or [explore a Runtime pilot](https://norynta.github.io/agent-cost-audit/scope.html?from=repo&offer=pilot) for recurring controls at a proposed $499/month. Check availability and scope before purchase. Each requires a separate decision. Keep logs and keys private.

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

### How spend thresholds work

The proxy checks recorded spend before forwarding each request. It updates the total after receiving usage. At a $0.90 threshold, two $0.50 calls can both succeed. Recorded spend then reaches $1.00 and the third request returns HTTP `429` without reaching the provider. See the [local test](tests/test_proxy.py) for this example.

In-flight requests can exceed the threshold. Missing usage or estimated pricing can make totals differ from the invoice. Totals are local to the running proxy and reset on restart. If your budget cannot be exceeded, use a separately enforced provider limit.

- **Spend thresholds**. Set `--max-cost-usd` for this process or `--max-session-cost-usd` for each `X-Norynta-Session`. The corresponding responses use `norynta_budget_exceeded` and `norynta_session_budget_exceeded`.
- **Runaway Retry / Loop Breaker** (`--max-retries`, `--loop-window-sec`): fingerprints identical prompts/tool calls and trips with HTTP `429` (`norynta_loop_detected`) instead of burning tokens in an infinite loop.
- **MCP & LLM Tool-Execution Firewall** (`--block-tools`): blocks unauthorized MCP JSON-RPC `tools/call` requests *and* intercepts OpenAI `tool_calls` / Anthropic `tool_use` responses matching glob patterns with HTTP `403` (`norynta_tool_blocked`).
- **Cryptographic JSONL Audit Trail** (`--log-file`): logs every allowed & blocked call with a `receipt_sha256`, directly auditable by `agent-cost-audit <log> --format jsonl`.
- **Live Telemetry**: `GET http://127.0.0.1:8787/_norynta/stats` reports live spend, blocked loops, blocked tools, and estimated dollars saved.

## Supported Formats

1. **OTel / LangSmith JSONL (`jsonl`)** — flags 3rd+ repeated calls of the same `tool_name` per trace, failed/timed-out/escalated traces (without double-counting retry loops), and frontier-model over-provisioning on trivial spans (`<= 400` input tokens, `<= 120` output tokens, no tool call).
2. **Salesforce Agentforce Flex Credit CSV (`flex_csv`)** — defaults to `$0.005/credit` (`$0.10` per 20-credit action) when `unit_cost_usd` is omitted; flags 3rd+ identical `action_type` loops and abandoned/failed/escalated sessions with zero CRM record updates.
3. **Intercom Fin / Zendesk Resolution CSV (`resolution_csv`)** — reconciles `billed_usd` against `customer_reopened_within_72h` and `human_escalated` flags without double-counting rows with both flags set.

## Quickstart (Zero Dependencies)

### Install from PyPI

In a Python 3.9+ virtual environment:

```bash
python -m pip install agent-cost-audit
agent-cost-audit demo --json
```

### Install v0.4.0 from GitHub

In a Python 3.9+ virtual environment, install the [prebuilt wheel](https://norynta.github.io/agent-cost-audit/downloads/0.4.0/agent_cost_audit-0.4.0-py3-none-any.whl). The command checks the file against the [release checksum](downloads/0.4.0/SHA256SUMS). It skips package indexes and dependency downloads.

```bash
python -m pip install --no-index --no-deps "https://norynta.github.io/agent-cost-audit/downloads/0.4.0/agent_cost_audit-0.4.0-py3-none-any.whl#sha256=d1e3959740b3bc493594084165ff636dd935a4f50cf11fc1cdfd80ee8cdd30e0"
agent-cost-audit demo --json
```

Alternatively, build from the source archive pinned to the v0.4.0 release commit. This uses setuptools.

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

[Copy the budget check workflow](examples/agent-budget.yml) to `.github/workflows/agent-budget.yml` on your default branch. In **Actions**, choose **Agent cost check** and **Run workflow**. The example uses a pinned version of the action and bundled synthetic data. There is no model call or API key. Standard GitHub runner usage applies.

The seven-day fixture spends $113. A $120 limit passes. Lower `LIMIT_USD` to `"110"` to see the job fail. This checks observed spend after a run. For live controls see the proxy above.

To check your own sanitized test fixture, check out your code before the audit step and set `trace-file` to your fixture path and `window-days` to its duration. The report includes identifiers in Actions logs and the job summary. Use only synthetic or sanitized records. Keep production traces local.

If this helped, [star the project](https://github.com/norynta/agent-cost-audit) or [report an unsupported format with a synthetic example](https://github.com/norynta/agent-cost-audit/issues/new).

## Static Browser Demo

**Live Demo:** [https://norynta.github.io/agent-cost-audit/](https://norynta.github.io/agent-cost-audit/)

Or open `index.html` directly in any browser (or serve locally with `python3 -m http.server`). It runs 100% locally in vanilla JavaScript with zero external network calls or CDN scripts and matches the Python engine across all three formats.

## Run Tests

```bash
python3 -m unittest -v test_analyze_traces.py
python3 -m unittest discover -s tests -p "test_*.py" -v
```

## Next Steps & Direct Checkout

- **Norynta Runtime Team Cloud (`$499/mo`):** Org-wide budget circuit breakers, MCP tool firewall, and CI/CD policy locks. [Start via Stripe](https://buy.stripe.com/aFadR93Rf1GT9qW1S68Vi08) or [scope a pilot](https://norynta.github.io/agent-cost-audit/scope.html?from=repo&offer=pilot).
- **48-Hour Deterministic Trace Audit (`$999` one-time):** Ranked waste breakdown with cryptographic proof and a **3x Fee Guarantee** (100% refund if we do not identify at least `$3,000/yr` in verifiable recoverable waste). [Order via Stripe](https://buy.stripe.com/00w28rdrP85h8mSaoC8Vi09) or [discuss scope](https://norynta.github.io/agent-cost-audit/scope.html?from=repo).
- **Agent Release Comparison (`$399` one-time):** Side-by-side cost, latency, and tool-call diff across two agent releases. [Order via Stripe](https://buy.stripe.com/00wbJ1drP99leLg2Wa8Vi0b).
- **Pre-Audit MCP & Tool Guardrails:** Scan tool manifests in 10 seconds at [https://mcpgate.norynta.com](https://mcpgate.norynta.com).

> DISCLAIMER: Informational technical cost & reliability audit only. Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. All savings estimates are derived strictly from the submitted sample window and should be verified against your billing ledger before vendor dispute or config changes.
