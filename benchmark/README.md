# Does Runtime lower cost per successful task?

## Result (2026-12-24)

**Not for this agent.** It already gives up on a broken tool by itself, so there was little waste to cut.

| Arm | Tasks completed | Total cost | Cost per successful task | Change (95% interval) |
| --- | --- | --- | --- | --- |
| `direct` | 112 of 140 | $0.1661 | $0.001483 | |
| `runtime` (limit 3) | **91** of 140 | $0.1305 | $0.001434 | -3.3% (-5.1% to -1.6%) |
| `runtime-5` | **105** of 140 | $0.1513 | $0.001441 | -2.8% (-4.3% to -1.2%) |
| `runtime-10` | 112 of 140 | $0.1702 | $0.001520 | +2.5% (0.0% to +5.1%) |

28 of the 140 tasks in each arm could not be solved, so 112 is the best possible score.

- **The small savings are not a win.** With a limit of 3, Runtime stopped 21 tasks that finish without it: slow jobs and tools that recovered on a later try. A limit of 5 stopped 7.
- **They are also close to noise.** `runtime-10` never stepped in, yet differs from `direct` by 2.5%.
- **It did cut the cost of hopeless tasks,** by 49% with a limit of 3 ($0.0491 to $0.0249).
- **It changed nothing for healthy tasks:** 56 of 56 in every arm, cost within 0.2%.

Because of this, the default limit is now 10 instead of 3 (v0.7.1). It is a safety net for agents that never stop. This test has no such agent, so it does not show what Runtime saves there. It covers one model, one small set of synthetic tasks and no spend limits.

**What was counted.** 800 runs were made, but our daily budget ran out near the end and 98 runs in two arms were refused. The table uses the 7 rounds that every arm completed, 560 runs. Leaving out only the refused runs, as first planned, gives -3.5%, -2.2% and +1.5%. All 800 runs are in [`results.jsonl`](results.jsonl).

```bash
python score.py results.jsonl --rounds 7   # the table above
python score.py results.jsonl              # all runs except refused ones
```

## Plan (written before the main run)

The same agent (Claude Haiku 5.5, default settings, official Anthropic Python SDK) does the same 20 synthetic shop-operations tasks. Only the path to the model changes:

| Arm | Path |
| --- | --- |
| `direct` | Straight to the model |
| `runtime` | Through the proxy with its v0.7.0 default loop limit (`--max-retries 3`) |
| `runtime-5` | The same proxy with `--max-retries 5` |

The tasks: 8 healthy, 4 with a tool that times out 1 to 4 times and then recovers, 4 that wait for an export job reporting "processing" 1 to 6 times, and 4 with a tool that never works. The last group cannot be solved, so the best result there is a cheap failure. The recovering and slow-job tasks are included because a loop breaker can wrongly stop them.

- **Size:** 10 runs of each task in each arm, 600 runs. All arms run at the same time.
- **Main result:** total cost divided by tasks with the correct answer, for all tasks together, with a 95% bootstrap interval that resamples runs within each task.
- **Also reported:** cost and success for each group, and every task Runtime stopped.
- **Cost:** tokens reported by the provider times list price. It is calculated outside the proxy and compared with the proxy's own total.
- **Exclusions:** only runs that end in a network or provider error. Their number is reported.
- We publish the result whether or not Runtime helps.

A pilot of 20 `direct` runs was used to check that the tasks work. It is not in the results. It showed that this agent gives up on a dead tool by itself after about 10 calls, and that some recoverable tasks need more than 3 identical calls, so the default limit may stop them.

The share of broken tasks is our choice, not a measurement of real workloads. Read the groups, not only the total.

## Change to the plan after a first attempt

The first attempt of 600 runs is not used. We sent requests too fast, the provider rate-limited us, and 55 runs were lost unevenly between tasks. It also showed a fault in the proxy: it counted the SDK's automatic retries of provider errors as an agent loop. In that attempt `runtime` cost 8.8% less per successful task but finished 110 of 181 runs, against 145 of 181 for `direct`.

Before the second attempt we fixed that fault, slowed down, let the SDK retry provider errors up to 8 times, and added a fourth arm, `runtime-10` (`--max-retries 10`), for 800 runs. We also report the change in tasks completed next to every cost change, because a lower cost per success can hide lost work.

## What would the extra failures cost your team?

The benchmark above measures model spend. To include staff time, use your own cost per failed task. Here is a separate hypothetical example.

Suppose your team runs the same 600 refund requests through two releases. Model spend falls from $90 to $66, but failures rise from 6 to 14. At $4 of staff time per failure, those eight extra fixes cost $32. Total cost rises from **$114 to $122**.

Try this example in our free [Batch Review checker](https://norynta.com/try/batch-review/?utm_source=directory&utm_medium=referral&utm_campaign=r684-6298#impact). Replace the sample with these rows and select **Check rows**. The checker runs in your browser.

```csv
workflow,tasks,old_failures,new_failures,old_spend,new_spend,cost_per_failure
Refunds,600,6,14,90,66,4
```

For an independent decision and retest list for one workflow across two releases, follow **See the $399 release review**, then **Order the $399 release review**. Online checkout requires a Runtime workspace and is available to businesses outside the EU and UK.
