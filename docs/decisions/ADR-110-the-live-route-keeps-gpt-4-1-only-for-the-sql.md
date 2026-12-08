---
type: adr
status: accepted
date: 2026-12-08
---

# ADR-110: The live route keeps gpt-4.1 only for the SQL

Status: accepted. Date: 2026-12-08.

## Context

[ADR-109](ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md) shipped a live route with
`gpt-4.1-mini` in the plan, the rewrite of the policy search and the check of the claims, and `gpt-4.1` in the SQL and
the answer. The evidence for it was the comparison of 2026-11-25, one run per case over 31 cases, in which the price
of `gpt-4.1` was still unknown, so the money of the cascade was unknown.

The price was verified on 2026-12-08 (2.00 US$ per million input tokens and 8.00 US$ per million output tokens, see
the registry). Applied to the published per-model tokens of that comparison, with the cached input counted at the
full input price, it gives:

| The arm | Correct cases | Money of the arm | Money per correct case |
| --- | --- | --- | --- |
| `one_model` | 21 of 31 | 0.1127 dollars | 0.005369 dollars |
| `cascade` of ADR-109 | 21 of 31 | 0.3847 dollars | 0.018318 dollars |

The route of ADR-109 cost 3.4 times the model alone for the same number of correct cases, because 90 of its 128 calls
went to `gpt-4.1`. That is one run per case, so it is a trend and not a significance, and the accuracy of the two arms
was equal in that run. It is enough to stop shipping the route as it is: the capable model in two slots buys no
measured accuracy and costs 3.4 times as much.

The idea that a cascade sends easy work to a cheap model and hard work to a capable one is the one of FrugalGPT (Chen,
Zaharia and Zou, arXiv:2305.05176, 2023). It supports routing by the task, and it does not say which slots need the
capable model in this repository. That is what the measurement below is for. The SQL is the slot kept on the capable
model because a wrong statement is read as a fact by the answer, and the answer then has nothing to correct it with.
That is a design choice and not a result.

One run per case cannot separate a route from the day of the provider: the published comparison itself ran three
times and the runs disagreed about which arm was more accurate. Reporting the spread across repeated runs, and not a
single number, is the evaluation practice of Miller, "Adding Error Bars to Evals: A Statistical Approach to Language
Model Evaluations" (arXiv:2411.00640, 2024).

## Decision

1. **The live route keeps `gpt-4.1` only for the SQL.** `gpt-4.1-mini` plans, rewrites the policy search, writes the
   answer and checks the claims; `gpt-4.1` writes the statement that reads the ledger. The router of ADR-078 does it:
   the task of the answer is at the light level, and it still needs the capability of calling tools, so a cascade
   whose light model cannot call tools sends the answer up. The route stays frozen for the run, and the cap of the
   money is unchanged.
2. **The interface says it.** The caption of the settings of the live run reads: "LedgerLens routes each step to a
   model: GPT-4.1 mini plans, rewrites policy searches, checks claims and writes the answer; GPT-4.1 writes the SQL.
   These calls use your key and count toward your run limits."
3. **The decision is re-measured over three arms and three runs.** `scripts/measure_routing.py` runs `one_model`
   (the light model everywhere), `cascade_v1` (the route of ADR-109) and `cascade_sql` (the route of this decision)
   over the same cases and the same ledger, `--runs 3` by default. It reports the mean, the minimum and the maximum
   across runs of the accuracy, the correct cases, the cost per correct case, the total money and the p95 of the
   latency, each with its runs and its cases, with the money priced by the verified prices of the registry, which
   the report carries. It prints the estimated cost before it calls anything and spends only with `--yes`.
   Its files do not replace the published comparison of 2026-11-25.
4. **The measurement can revert this decision.** If `cascade_sql` is less accurate than `cascade_v1` by more than the
   spread of the runs, the answer returns to the capable model by a new decision. This record does not decide that in
   advance.

### What this supersedes, sentence by sentence

- [ADR-109](ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md), item 1 of the decision:
  "`gpt-4.1-mini` plans, rewrites the policy search and checks the claims; `gpt-4.1` writes the SQL and the answer" is
  replaced by: `gpt-4.1-mini` plans, rewrites the policy search, writes the answer and checks the claims; `gpt-4.1`
  writes the SQL.
- ADR-109, item 9: the sentence of the caption is replaced by the caption of item 2 above.
- Everything else in ADR-109 stands: the server routes, the verifier is a slot, the route is frozen, the money is priced
  slot by slot, the key is checked before the first paid call and the visitor chooses no model.

## Measured result

Measured on 2026-12-08 with a real key: three arms, the same 31 cases, the same ledger, 3 runs each, the deterministic judge of the repository and the verified prices of the registry (`data/eval/routing_comparison_3arms.json`, `data/eval/routing_comparison_3arms.md`). The mean is shown with the minimum and the maximum across the runs.

| Arm | Accuracy | Cases with every fact (of 31) | Money per correct case (USD) | p95 latency (ms) |
| --- | --- | --- | --- | --- |
| `one_model` (mini in every slot) | 0.648 (0.626 to 0.682) | 17.0 (16 to 18) | 0.007431 (0.007208 to 0.007622) | 12155 (11140 to 13881) |
| `cascade_v1` (ADR-109: SQL and answer on gpt-4.1) | 0.627 (0.609 to 0.642) | 16.3 (16 to 17) | 0.032073 (0.030369 to 0.033866) | 8425 (8242 to 8635) |
| `cascade_sql` (this route: only the SQL on gpt-4.1) | 0.650 (0.639 to 0.659) | 17.0 (17 to 17) | 0.008101 (0.007940 to 0.008230) | 10620 (8835 to 11747) |

What the numbers say, over 3 runs and 31 cases (a trend, not a statistical significance):

- The route of ADR-109 costs about 4.3 times the money per correct case of this route and is not more accurate.
- This route matches the accuracy of one model everywhere, at about 9 percent more money per correct case and a lower p95 latency.
- The cached input is priced at the full input price, so every money figure can only overestimate.

## Alternatives considered

- **Keep the route of ADR-109.** Rejected by Erik on the cost: 3.4 times the money for equal accuracy on one run.
- **One model in every slot.** Not chosen. The SQL on the capable model is a design choice that the measurement tests
  through the arm `cascade_sql` against `one_model`.
- **Move the SQL to the light model too.** That is the arm `one_model`, and the measurement covers it.

## Consequences

- A live run with the shipped allowlist makes one call type on `gpt-4.1` and the rest on `gpt-4.1-mini`, so a run
  costs less than under ADR-109. The cap of the money still prices the worst case at the dearest model of the route.
- A key whose project cannot use `gpt-4.1` still fails before any paid call, because the SQL still needs it.
- The offline comparison keeps its four slots. Its second arm, built by `arms_of`, follows the router and is now the
  route of this record.
- The published comparison of 2026-11-25 is unchanged and stays the evidence of its day.

## Links

- [The routing](../routing.md)
- [ADR-078, the model of each slot is chosen by the work it does](ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md)
- [ADR-083, the routing is measured against one model](ADR-083-the-routing-is-measured-against-one-model-over-the-same-cases-and-every-number-carries-its-set.md)
- [ADR-109, the live run is routed by the server](ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md)
