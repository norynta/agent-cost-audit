# Does Runtime lower cost per successful task?

## Plan (written before the main run)

The same agent (Claude Haiku 5.5, default settings, official Anthropic Python SDK) does the same 20 synthetic shop-operations tasks. Only the path to the model changes:

| Arm | Path |
| --- | --- |
| `direct` | Straight to the model |
| `runtime` | Through the v0.7.0 proxy with its default loop limit (`--max-retries 3`) |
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
