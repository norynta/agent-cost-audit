# Norynta AI — `agent-cost-audit` (`v0.8.2`)

**What does each successful AI agent task cost you?** This tool divides your total agent spend by the tasks that succeeded, then shows which failed runs and repeated calls raise the number. The Python 3.9+ proxy limits spend and blocks runaway loops and unwanted tool calls. It is a safety net: in [our own benchmark](benchmark/README.md) it did not make a well-behaved agent cheaper. Use the CLI, GitHub Action or browser demo without sending traces to a model.

```text
Observed Window Spend: $113.00
Cost per Successful Task: $37.67 (3 of 4 tasks)
```

That is the bundled synthetic demo (`agent-cost-audit demo`). [Try different numbers locally in your browser](https://runtime.norynta.com/demo?utm_source=github-readme) or [record your first outcome](https://runtime.norynta.com/docs?utm_source=github-readme) without calling a model.

Comparing releases for a client? On the same 100 tickets, $90 for 90 resolutions costs $1 each. Spending $84 for 70 resolutions raises that to $1.20. Include retries in both totals. [Open Norynta Runtime](https://runtime.norynta.com/?utm_source=buyer&utm_medium=referral&utm_campaign=r682-4759) and choose **Compare two agent releases** for the free calculator. Eligible businesses outside the EU and UK can choose **Buy a $399 release review** for a one-time comparison of one workflow.

### How a task is counted

One `trace_id` is one task. A task that ended in an error, timeout or escalation is not successful. Otherwise a recorded `trace_outcome` decides, such as `success` or `failed`. A task with a call the proxy blocked is not successful unless its outcome says so. A task with no failure and no recorded outcome counts as successful, and the report says how many there were, so record outcomes for a number you can trust. When you log through the proxy, send the same `X-Norynta-Trace-Id` header on every call of a task. Without it, each call counts as its own task.

[Explore a seven-day sample audit](https://norynta.com/pilots/agent-cost-audit/?utm_source=github&utm_medium=referral&utm_campaign=agent-cost-audit&utm_content=readme-v1). See why the tool flags $34 from two repeated CRM lookups and what to check before cutting retries.

## What did a resolved support ticket cost?

[Check call costs against final case outcomes](https://norynta.github.io/agent-cost-audit/support.html) or open `support.html` offline. In the synthetic example, seven calls cost $0.84. Two of five cases stayed resolved without a human handoff. That comes to **$0.42 per resolution** after including calls on reopened, escalated and pending cases.

Use one client's anonymized data from a single review period. Map each call, including retries, to `request_id,case_id,cost_usd`. Map the case outcome to `case_id,outcome` after your review window. The calculator rejects duplicate requests and duplicate case outcomes. It flags unmatched records and saves only aggregate totals if you choose to download them. For the vendor's billed outcomes, use the separate `resolution_csv` check below.

## Check a provider invoice against your ledger

[Compare two CSV exports locally](https://norynta.github.io/agent-cost-audit/reconcile.html) or open `reconcile.html` offline. No installation, login or API key required.

Use one row per request from each source for the same period and account. Map the shared request ID and USD cost to this unquoted CSV format. Remove all other fields.

```csv
request_id,cost_usd
req_001,0.00375
req_002,0.018
```

The report separates price differences from duplicate IDs and missing records on either side. Only one-to-one matches count toward the net difference. Repeated IDs may reflect split charges. Check taxes, cached tokens, discounts and billing windows before disputing an invoice. This tool cannot reconcile aggregated invoices without request IDs.

For a business workflow, [compare Team and a trace audit](https://norynta.github.io/agent-cost-audit/scope.html?from=repo) or [get Runtime Team for $169/month](https://runtime.norynta.com/request/team?utm_source=github-readme). Keep logs and keys private.

## In-Line Runtime Circuit Breaker & Tool Firewall (`v0.4.0`)

Drop Norynta in front of any OpenAI, Anthropic, or MCP agent in **one line** (zero external dependencies):

```bash
python3 -m agent_cost_audit proxy \
  --port 8787 \
  --upstream https://api.openai.com \
  --max-cost-usd 25.00 \
  --max-session-cost-usd 2.00 \
  --max-retries 10 \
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

**Prices.** Spend is counted from list prices for current OpenAI, Claude and Gemini models, read on 24 December 2026. A model that is not in the table counts as an expensive one ($10 in and $50 out per 1M tokens, or $30 and $180 for a "-pro" model), so the limit stops early instead of late, and the proxy tells you. Set your own with `--price my-model=0.50,2.00`. Fast or priority tiers cost more than we count: use `--price` for them.

**Upgrade to v0.8.1 if you set a limit.** Earlier versions counted GPT-6 Astra at a fifth to a third of its price and GPT-5.5 Pro at as little as a twelfth, so a limit let too much through.

In-flight requests can exceed the threshold. Missing usage or estimated pricing can make totals differ from the invoice. Totals are local to the running proxy and reset on restart. If your budget cannot be exceeded, use a separately enforced provider limit.

- **Spend thresholds**. Set `--max-cost-usd` for this process or `--max-session-cost-usd` for each `X-Norynta-Session`. The corresponding responses use `norynta_budget_exceeded` and `norynta_session_budget_exceeded`.
- **Runaway Retry / Loop Breaker** (`--max-retries`, `--loop-window-sec`): fingerprints identical prompts and tool calls (same tool, same input, same result, ignoring call IDs and wording) and trips with HTTP `429` (`norynta_loop_detected`) instead of burning tokens in an infinite loop.
- **MCP & LLM Tool-Execution Firewall** (`--block-tools`): blocks unauthorized MCP JSON-RPC `tools/call` requests *and* intercepts OpenAI `tool_calls` / Anthropic `tool_use` responses matching glob patterns with HTTP `403` (`norynta_tool_blocked`).
- **Cryptographic JSONL Audit Trail** (`--log-file`): logs every allowed & blocked call with a `receipt_sha256`, directly auditable by `agent-cost-audit <log> --format jsonl`.
- **Live Telemetry**: `GET http://127.0.0.1:8787/_norynta/stats` reports live spend, blocked loops, blocked tools, and estimated dollars saved.

### What the loop breaker does and does not save

We [tested it on 560 agent runs](benchmark/README.md). With an agent that already gives up by itself, it brought no real saving. A limit of 3 halved the cost of tasks that could not succeed, but also stopped 1 in 5 tasks that would have. The default is therefore 10: a safety net for an agent that never stops, not a way to trim a healthy one. Set it lower only for agents that never wait on slow tools.

### Upgrade to v0.7.1 if you use the proxy

Versions before v0.7.0 missed real SDK traffic. All four faults are fixed and tested:

- **Compressed replies** (most SDKs ask for them) were not read. Spend was recorded as $0 and blocked tools got through.
- **Streamed replies** had the same problem. The proxy now reads usage and tool calls from the stream. It buffers the full reply first, so tokens do not arrive live. OpenAI streams only report usage when you set `stream_options: {"include_usage": true}`.
- **Tool loops** were not caught, because each repeated call carries a new ID. An agent that polls a tool and keeps getting the identical answer now also trips the breaker after `--max-retries`. Raise it, or set it to `0`, for agents that poll on purpose.
- **Current Claude models** were missing from the price table, and cached prompt tokens were not counted.

## One limit for all your proxies (beta)

The limits above belong to one running proxy. To share a limit across processes and servers, [create a free workspace](https://runtime.norynta.com/?utm_source=github-readme) and set your limits. Supply its key locally in each terminal. Keep it out of your code, shell history and request headers to the model provider.

**Terminal 1** — start the proxy and leave it running. In Bash, enter the workspace key at the hidden prompt.

```bash
read -r -s -p "Runtime workspace key: " NORYNTA_KEY
echo
export NORYNTA_KEY
agent-cost-audit proxy --upstream https://api.anthropic.com --shared-budget stop
```

**Your agent** — point your Anthropic client at `http://127.0.0.1:8787`. Send an opaque, unique task ID such as `X-Norynta-Trace-Id: job-1042` on each call for that job. Keep the same ID across retries. Your provider's normal charges apply.

**Terminal 2** — once a call for this ID has passed through the proxy, report the actual business result. Replace `job-1042` with that ID and choose `success` or `failed`. Leave unknown results unreported.

```bash
read -r -s -p "Runtime workspace key: " NORYNTA_KEY
echo
export NORYNTA_KEY
read -r -p "Result (success or failed): " result
agent-cost-audit outcome job-1042 "$result"
unset NORYNTA_KEY
```

Check the outcome and cost in your workspace. A successful HTTP response alone doesn't tell you whether the job succeeded.

- **Before each call** the proxy reserves a cautious estimate: the prompt, plus the `max_tokens` you set or 4,096. If that would pass a limit, the call gets HTTP `429` with `norynta_shared_budget` and never reaches the model. The real cost replaces the estimate afterwards.
- **It is an estimate.** Hidden reasoning, files or long answers without `max_tokens` can cost more than was reserved.
- **If the service cannot be reached,** `stop` refuses calls and `continue` lets them through without the shared limit.
- **What is sent:** task id, model, token counts, cost and status. Prompts, answers and provider keys stay with you.

Without `--shared-budget` nothing is sent.

## Spending limits for agents that pay with x402

The x402 Python SDK caps each payment at $1 by default. It has no daily or total budget, so an agent in a loop can keep paying. `PaymentGuard` adds those limits and checks them before the wallet signs.

```bash
python -m pip install "agent-cost-audit[x402]" "x402[evm,httpx]"   # Python 3.10+
```

```python
from agent_cost_audit.payments import PaymentGuard, PaymentPolicy

guard = PaymentGuard("payments.db", PaymentPolicy(
    max_per_payment_usd="0.10",
    max_per_day_usd="5",            # rolling 24 hours
    max_total_usd="50",
    allowed_payees=("0xSellerAddress",),  # leave out to allow any seller
))
guard.attach(x402_client)           # your x402Client or x402ClientSync
```

A refused payment raises the SDK's `PaymentAbortedError` with the reason, such as `daily_limit_exceeded`. Nothing is signed.

```bash
agent-cost-audit payments payments.db   # spend, payees, refusals, tamper check
```

What to know before you rely on it:

- **Signed counts as spent.** A seller can collect a signed payment until it expires, even after returning an error. The budget is given back only if signing itself failed.
- **USDC only by default**, on Base, Ethereum, Avalanche and Solana. Other tokens, `upto` and batch payments, Permit2 transfers and authorizations longer than one hour are refused.
- **One ledger file per wallet, on a local disk.** Processes sharing the file share the budget. Deleting the file resets it, so keep it where the agent cannot write.
- **It guards the client you attach it to.** Code that can reach the wallet key directly can bypass it. Keep only what you can afford to lose in an agent's wallet.
- **The tamper check** finds edited or removed rows. It cannot tell if the newest rows were cut off or the file was rebuilt. Save the reported `head` value elsewhere to catch that.

It holds no keys, moves no money and sends nothing to Norynta.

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

## Business services

Businesses outside the EU and UK can order directly. Create or open a Runtime workspace and save its key. Stripe shows applicable tax before payment. For one-time services, a specialist arranges a secure handoff after payment. Never send credentials or raw customer records.

- **[Runtime Cloud Team ($169 per month)](https://runtime.norynta.com/request/team?utm_source=github-readme)**. Track cost per successful task across up to 1,000,000 calls per calendar month in one workspace. Renews monthly. Cancel in the billing portal to stop at the end of the paid period. Your model provider bills separately.
- **[48-hour trace audit ($999 once)](https://runtime.norynta.com/request/audit?utm_source=github-readme)**. Receive a ranked cost breakdown and recommendations within 48 hours after providing one usable, anonymized sample.
- **[Agent release review ($399 once)](https://runtime.norynta.com/request/review?utm_source=github-readme)**. Compare the cost and actions of two releases on the same cases. Includes a reusable local checker.
- **[MCPGate](https://mcpgate.norynta.com)**. Check public tool manifests for risky permissions before installation.

> DISCLAIMER: Informational technical cost & reliability audit only. Not formal SOC 2, ISO 42001, AIUC-1 certification, legal, or accounting advice. All savings estimates are derived strictly from the submitted sample window and should be verified against your billing ledger before vendor dispute or config changes.
