# Simulate a review queue

The [queue simulator](../ledgerlens/economics/queue.py) models synthetic workloads. For a pending LangGraph proposal, use [Case review](frontend.md#review-a-local-langgraph-investigation) or [inspect the named CLI thread](multiagent-investigations.md#run-an-investigation). The [sandbox task model](review.md) records individual decisions.

## The simulator

Call `simulate(experiment)` with a `QueueExperiment`. The simulator schedules each eligible arrival, assigns available reviewers and returns a `QueueReport` with the event trace. Waiting time equals the start minute minus the arrival minute. The fictional defaults describe a scenario.

## The experiment

Set the six fields of the experiment.

| The field | What it is |
| --- | --- |
| `arrivals` | the cases that ask for a person, each with an arrival minute, score, class and optional review duration |
| `reviewers` | the number of reviewers |
| `policy` | the threshold that decides which cases go to a person and the order the queue is served in |
| `review_time` | the distribution of review durations in minutes |
| `seed` | the seed for drawing review durations |
| `horizon_minutes` | the observation window in minutes |

The simulator sorts arrivals by minute and draws a duration for each one using the seed. An explicit duration overrides the draw. Only arrivals at or above the threshold and within the horizon enter the queue. Events at the same minute follow their creation sequence.

## The orders of the queue

Two orders are available.

- `fifo`: the case that arrived first is served first.
- `easiest_first`: the case whose review takes less time is served first.

Serving shorter reviews first can delay longer cases. The report marks a class as `starved` when at least one of its arrivals has yet to start review at the horizon.

## What the report says

| The number | What it means |
| --- | --- |
| `utilization` | the share of the window the reviewers spent working, or nothing when nobody is serving |
| `throughput_per_hour` | the cases that were completed inside the window, per hour |
| `mean_wait_minutes` | the mean of the waiting times of the cases that reached a reviewer |
| `wait_p50_minutes` and `wait_p95_minutes` | the 50th and 95th percentiles of waits for cases that started review |
| `backlog_at_horizon` | the cases that were still waiting at the end of the window |
| `overloaded` | whether the utilization reached one |
| `steady_state_wait_minutes` | total case-minutes in the system divided by completions, when available |
| `classes` | the waiting time of every class of cases, and whether the class starved |

The simulator omits `steady_state_wait_minutes` when utilization reaches one, no reviewer serves the queue or no case finishes. With zero reviewers, utilization and mean wait are also unavailable.

## The policy and the threshold

Raising the threshold can reduce the number of cases sent to review. `compare_policies` requires matching arrival digests. Keep the seed, review times, reviewer count and horizon fixed to isolate the effect of a policy change.

## Interpreting the result

A simulated case carries timing, priority and class data. The calculation uses the supplied service times and reviewer count. It does not measure interface latency or predict staffing needs.

The simulator has no connection to live arrivals or a reviewer inbox. Its reports describe the supplied experiment. Use the [CLI review command](multiagent-investigations.md#run-an-investigation) to decide an actual demo thread.

[ADR-088](decisions/ADR-088-the-queue-of-the-review-is-a-simulation-with-fictional-defaults-and-its-capacity-is-never-a-plan-of-a-team.md)
defines the simulation and its limits.
