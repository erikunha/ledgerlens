# The routing of the inference

The router of [ADR-078](decisions/ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md) chooses the model
of each slot of a run by the task the slot does. This page says what the cascade is, what the router writes down,
the rules that keep the routing honest and the numbers of the comparison of the two routes, with the set they were
measured over.

A number without its dataset is a claim about nothing in particular. Every number of this page names the cohort
and the ledger it was measured over.

## The cascade

The deployment declares the cascade in `LEDGERLENS_MODEL_CASCADE`, from the lightest model to the most capable:
`gpt-4.1-mini` and then `gpt-4.1`. A slot takes the cheapest model of the cascade that is at or above the level its
task demands and that really has the capability the task needs.

| Slot | The task of the slot | The level | The model of the cascade |
| --- | --- | --- | --- |
| `triage` | read the question and write the plan of the investigation | light | `gpt-4.1-mini` |
| `policy` | rewrite the question of the analyst into the words of the corpus of the policies | light | `gpt-4.1-mini` |
| `sql` | write the statement that reads the ledger | standard | `gpt-4.1` |
| `agent` | plan the investigation and answer with the tools | robust | `gpt-4.1` |
| `verifier` | check each cited claim against its evidence (live run only) | light | `gpt-4.1-mini` |

A deployment that declares no cascade puts the model of `LEDGERLENS_MODEL` in every slot of the offline paths, which
is the behaviour the product had before the router existed.

The offline paths check the claims with the deterministic judge of the repository, which runs on the machine of the
server and is never routed. The live run of a visitor checks each cited claim with a model of the provider, and that
fifth slot, `verifier`, is routed to `gpt-4.1-mini`, the model the benchmark of the classifier measured
(`data/eval/report_openai_verifier.json`). The comparison of the routes below measured the four other slots.

## The nine fields of the decision

The router writes the decision down before the run starts, and it writes it once. The decision is a value, so a
reader can check what was decided and when, and a run whose decision changed in the middle is a run that can be
read as two runs.

| The field | What it carries |
| --- | --- |
| `case_id` | the case the decision is about |
| `case_type` | the type of the case |
| `risk_tier` | the tier of the case, verified before the routing decided |
| `allowed_provider_models` | the models of the allowlist that the deployment allowed |
| `chosen_model` | the model that runs the slot |
| `reason` | why that model and not another one |
| `budget` | the ceiling of the run, in words |
| `price_snapshot` | the price of the model, and the day it was verified, when the price was verified at all |
| `confidence_kind` | whether the capability of the model was really exercised or only declared |

The decision is published: the manifest of the bundle, the provenance of the site and the card of the catalogue
name the model of each slot, so a reader of a recording sees the division of the work and not only the model that
wrote the answer.

## The rules of the honesty

1. **A model only runs a task when the capability that task needs was really verified for it.** A model that never
   called a tool does not plan the answer with the tools. A model outside the allowlist is still a candidate,
   because a deployment may run a model the repository never exercised, but its capabilities are undeclared and the
   decision carries that kind of confidence.
2. **The server chooses, the visitor does not, and a model of a route is never silently replaced.** The router
   chooses among the models the deployment allowed, a route the server cannot build is refused with its reason, and
   no request of a visitor names a model ([ADR-109](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md)).
3. **A price that was never verified is unknown, and unknown is never zero.** A price of zero would say that the
   call was free. The price of `gpt-4.1` was verified on 2026-12-08 against the page of the model on the site of
   OpenAI (2.00 US$ per million input tokens, 8.00 US$ per million output tokens). The measurements below ran before
   that day, so the money of their `gpt-4.1` calls stays unknown in the published reports, and nothing here
   re-measures them.
4. **The decision is written once and never changes.** It is written before the run starts, it is carried by the
   trace as it is, and a run whose model changed in the middle is a run nobody can reason about.

A level that the cascade does not reach is said in words: the most capable model of the cascade runs the task and
the reason says that the level was not reached, because a silent downgrade is a lie about what ran.

## The live path is routed by the server

The live run of a visitor uses the same router ([ADR-109](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md)). The visitor chooses no model. When the run is admitted, the
server resolves the route, the model of each of the five slots, from the live cascade `gpt-4.1-mini` then `gpt-4.1`
restricted to the models the allowlist enables, and the route is frozen for the whole run. It is code and not
configuration: there is no override of the environment.

Since [ADR-110](decisions/ADR-110-the-live-route-keeps-gpt-4-1-only-for-the-sql.md) the route is: `gpt-4.1-mini` plans,
rewrites the policy search, writes the answer and checks the claims, and `gpt-4.1` writes the SQL. The answer still
needs a model that calls tools, so the capability gate decides before the level does. The route of ADR-109, with
`gpt-4.1` also in the answer, cost 3.4 times the model alone for the same 21 correct cases of 31 once the price of
`gpt-4.1` was verified (one run per case). The three-arm comparison below includes the SQL-only upgrade.

1. **The route is frozen.** A second start of the same run with another route is refused, and a call that asks a slot
   for another model is refused before the provider is called. The refusal sticks: every later call is refused and
   the run ends failed, even when the triage or the policy search swallowed the refusal.
2. **Every model of the route is priced.** A route with a model whose price was never verified is refused before any
   call, because the cap of the money cannot hold a call it cannot price
   ([ADR-086](decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)).
3. **The worst case is priced slot by slot.** Before each call, the guard of the money adds the call about to happen at
   its own model and every call the cap of the calls still allows at the dearest model of the route, because a call of
   a light slot may be followed by calls of the capable model.
4. **The key is checked before the first paid call.** The server reads each model of the route from the list of the
   models of the provider with the key of the visitor, which is not billed. A `404` ends the run with the name of the
   model; a `401` with the code `invalid_api_key` ends it as a refused key, and that is the only answer of the check
   that counts toward the bound of the failures of the credential. Any other `401` and every `403`, such as a
   restricted key without the scope `api.model.read`, make the check unavailable for that model, and the first paid
   call is the check. A `500` or a timeout stops the run without blaming the key or the model. These shapes were not
   observed with a real key in this repository and are unverified.
5. **The route is published.** The event `run.started`, the result and the state of the run carry `model_selection`
   `server_routed`, the route slot by slot and the decisions of the router, every span of a model call names its
   slot, and `GET /v1/models` shows the route with the price of each model before the visitor connects a key.

## The fallback of a run

A model that fails a task is a model that was not capable enough for it, and the cascade has a model above it. The
retry of that task with the next model of the cascade is the fallback, and it is the one place of a run where a call
happens that the plan of the run did not ask for, so it is the one place where two rules hold.

1. **The consent comes from the deployment.** `LEDGERLENS_FALLBACK_ATTEMPTS` says how many retries a failed task may
   get, and `LEDGERLENS_FALLBACK_DIRECTION` says in which direction of the cascade they go.
   The default is no retry at all: the shipped paths behave exactly as they behaved before, and a run that spends a
   call nobody asked for is a run that spends money nobody approved.
2. **The remaining budget has to cover the retry, and the check happens before the call.** The reservation of the
   retry is what checks the caps, so the money of a retry the budget does not cover is never spent, and the caps of
   the run are the same before and after the decision. The reservation carries the tokens the caller plans, because
   a cap of the tokens and a cap of the money are caps of a planned call.

The retry goes up the cascade by default, because a model that failed a task is a model that was not capable enough
for it. A failure with no retry left stops the run with the reason and with no further call. The retry is never the
model that just failed: two providers may know a model by the same name, and the neighbour of the retry is the one
above the position of the failed model in the cascade.

The decision is a value: it carries the action, the model, the reason, the number of the attempts and the strategy,
so a reader of a recording of a run that retried sees the model of the retry and the reason of it. The decision moves
no counter of the budget, and the reservation is a step of its own that comes after it and before the call. The
module decides and reserves, and the caller calls.

The retry is wired into the run in the two places where a model of the run fails: the triage of the run and the
model of the graph. The models that the tools call, the statement that reads the ledger and the rewrite of the
search of the policies, are not wired yet.

Four of the rules of the wiring hold here, and they are the rules of the module:

1. **The retry never repeats a model that this task already tried.** The call that failed already happened and the
   money of it is already spent, and a retry that answers the same model would spend the budget of the run twice for
   the same failure. The rule is wider than the neighbour of the failed model: a cascade that holds the same model
   twice, or a retry whose model was the model of an earlier failure of the same task, stops the retry too.
2. **The retry is outside the reservation of the graph.** The reservation books the usage of a call under the model
   of that call, and a retry that ran inside it would book the tokens of the model of the retry under the model that
   failed. Every attempt of the turn is therefore reserved under its own model, and the reservation of the retry
   carries the input it is about to send and the output it asks for, so the cap of the money and the cap of the
   tokens are checked before the call. The model of the retry is built before it is reserved, so a deployment that
   cannot build it is not charged for a call that never happens. The plan of the retry of the triage is the whole
   prompt of the triage, its system message included, and not the complaint alone: the system message is the
   largest part of the call, and a plan built from the complaint alone would undercount it by two orders of
   magnitude and would let a cap pass a call that does not fit.
3. **The consent counts the retries of a task, and a task is a call of a model.** The triage is a task and each call
   of the graph is a task of its own, so a task that fails gets the retries the deployment consented to and the task
   that comes after it gets its own.
4. **The side that holds the provider is the one that reserves the call.** A turn that does not own the counting
   refuses the retry, because a retry that nobody reserves would spend the money of the run outside the caps of the
   run.

The caller that holds the provider builds the model of a retry, and the live path of the visitor holds the credential
of the visitor and not the key of the server, so the live path has no retry at all and keeps the frozen route of
ADR-109.

A turn of the graph that stops because the retry did not happen comes back as a result that names the reason, and
not as an exception that nobody reads. The result is the answer of a turn that owns the counting, and a turn whose
budget belongs to the caller raises the stop, because the caller is the one that has to read it. The decision of
the retry is in the trace of the turn, with the model of the retry and the reason of it, and a stop leaves a
decision in the trace too, so a reader of the trace sees a run that stopped and why. The decision of a stop carries
no model, because no model ran the retry, and the reason names the model that the retry would have used when there
was one. The cap that the budget recorded is the cap the result names.

The name of the model of the triage comes from the deployment when the router named the slot of the triage, and from
the model of the triage itself when the caller routed nothing. The demo of the repository names no slot at all. The
comparison of the routes carries the four names of the arm, and the retry of the triage reads the one of the slot of
the triage: the other three arrive at the run as the model objects of their slots, and the router named them where it
decided. The model of the graph is not named that way either: the graph knows the model it is running with, and the
retry of a call of the graph reads that one.

The tokens of the triage are not in the report of the coordinator: the chain of the triage answers with the plan and
not with the message of the provider, and the tokens of the provider are in the message. The tokens of the triage
are in the trace of the run, the plan of the retry of the triage is the whole prompt, and the gap is of the triage
path and not of the wiring.

The rate of the fallback of the comparison of the routes is still not measured: the comparison builds no runner, so
the zero it publishes says that the question was not asked.

## The economics of a cohort

The cost of a run is what the coordinator of the budget counts. The cost of a cohort is what the economics module
computes, and it is a different number: the total of the cohort, the number of cases the code resolved and the money
of a case that was actually settled.

The module reads the results of the runs that already happened and it never calls a model
([ADR-086](decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)).
The oracle of a resolved case comes from the code that resolved it, and a case that went to a person is not a
resolved case: it pays the money of its review and it is not in the denominator.

Every amount is a `Decimal`, and every result carries the assumptions that produced it: the minutes of a review, the
rate of an hour and the price snapshot are assumptions of the reader and not facts of the repository.

The economics of the cohort of the comparison above are published in `data/eval/`, and the script
`scripts/export_economics.py` writes them from the published measurement:

| The measure | The arm `one_model` | The arm `cascade` |
| --- | --- | --- |
| the total of the cohort | 0.1127396 dollars | unknown |
| the cases the code resolved | 21 of 31 | 21 of 31 |
| the cost of a resolved case | 0.005369 dollars | unknown |
| the cases that went to a person | 0 | 0 |

The money of the arm of the cascade is unknown because the price of `gpt-4.1` was not verified when the measurement
ran, and unknown is never zero. The price verified on 2026-12-08 is not applied backwards to a published measurement.
The cost of a resolved case of the arm of one model is the same number the comparison
above publishes, because the denominator is the same: the cases the code resolved with every expected fact found.

The comparison of the two arms publishes no difference, because the money of one of them is unknown, and the artifact
names the reason instead of printing a difference of nothing. The cost of a review is an assumption, and the cohort
of this measurement holds no case that went to a person, so no review money enters the published total.

[ADR-086](decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)
is the decision that says what the economics module computes and what it refuses to publish.

[ADR-084](decisions/ADR-084-the-fallback-of-a-run-happens-only-with-a-consent-of-the-deployment-and-with-the-budget-that-is-left.md)
is the decision that says what a fallback has to carry to be allowed, and
[ADR-085](decisions/ADR-085-the-retry-of-a-failed-model-is-wired-into-the-triage-of-the-run-and-into-the-model-of-the-graph.md)
is the decision that says where the retry is wired into the run.

## The comparison of the routes

The comparison runs the same cohort of cases twice, over the same ledger: once with one model in the four slots,
which is the behaviour the product had before the router, and once with the cascade. The numbers are below, with
the set they were measured over.

The cohort is 31 cases, the file is `data/eval/eval_cases.jsonl`, its digest is
`28f16cabcbb7391112ac6a7bbe6567ec877eeba3207dd1caa3c3933761362351` and the ledger of the two arms is the versioned
sample of the repository, `994667ee48fb14a1f59858b2861716e291e9bd235c0817bf9c34904a9e10e91a`. The measurement ran on
2026-11-25 with a real model, and the full report is `data/eval/routing_comparison.json` with the same numbers as
prose in `data/eval/routing_comparison.md`.

One run per case and one arm per model: the numbers are a trend and not a statistical significance.

| The measure | The arm `one_model` | The arm `cascade` |
| --- | --- | --- |
| the accuracy over 31 cases | 0.7638 | 0.76 |
| the cases that carried every expected fact | 21 of 31 | 21 of 31 |
| the tokens per correct case | 12243 | 10161 |
| the money per correct case | 0.005369 dollars | unknown |
| the p95 of the latency | 10520 ms | 7168 ms |
| the calls | 143 | 128 |
| the fallbacks | 0 | 0 |
| the models | `gpt-4.1-mini` in the four slots | `gpt-4.1` in `agent` and `sql`, `gpt-4.1-mini` in `triage` and `policy` |

The accuracy by intent, with the number of cases behind every share:

| Intent | The cases | `one_model` | `cascade` |
| --- | --- | --- | --- |
| `chargeback_status` | 1 | 1.0 | 0.6667 |
| `duplicate_charge` | 1 | 1.0 | 1.0 |
| `fx_question` | 2 | 0.75 | 0.75 |
| `other` | 2 | 0.0 | 0.5 |
| `policy_question` | 4 | 0.5 | 0.5 |
| `refund_discrepancy` | 5 | 0.6357 | 0.5786 |
| `settlement_question` | 1 | 1.0 | 1.0 |
| `status_lookup` | 15 | 0.9333 | 0.9 |

What the numbers say and what they do not say:

1. **Over this run neither arm was the more accurate one.** Both arms carried every expected fact in 21 of the 31
   cases, and the page says it because the page publishes the measurement and not the hope of it. The routing does
   not win here.
2. **The comparison ran three times and the runs disagreed.** The first run of the same comparison, over the cohort
   and the ledger of that time, gave the cascade the higher accuracy: 21 of the 31 cases against 18 of the one
   model. The second run gave the one model 22 and the cascade 21. This run, over the corrected cohort, gave both
   arms 21. Runs of the same comparison that disagree about which arm is more accurate are the proof that one run
   per case is a trend and not a significance, and the difference of the accuracy of the two arms is not
   established by this comparison.
3. **The tokens and the latency are on the side of the cascade, in this run and in the one before.** The cascade
   used 10161 tokens per correct case against 12243, and its p95 of the latency was 7168 ms against 10520 ms, and
   it made 15 calls less over the same cohort. The tokens were counted, so they can be put side by side.
4. **The cascade cannot be called cheaper, because its money is unknown.** The price of `gpt-4.1` was not verified
   when this comparison ran, so the money of the 90 calls of that model is unknown in this report, and unknown is
   never zero. The
   `one_model` arm paid a price that is known, 0.005369 dollars per correct case, and the comparison cannot put the
   two arms side by side in dollars.
5. **The intents with one or two cases do not decide anything.** `chargeback_status` is a single case that the two
   arms answered differently, and the one case says that the answer was not the same, and not which arm is better.
   The `refund_discrepancy`, with five cases, is the intent with the largest difference among the intents with four
   or five cases, and five cases over one run is not a measure.
6. **The rate of fallback is zero in both arms, and the number was not measured.** The repository does not have a
   fallback with a budget in this path, so the zero says that the question was not asked, and not that the routes
   never need one.
7. **The absolute numbers are not the numbers of the published online report.** The judge of the arms is the
   deterministic one with the stub of the NLI of the repository, and the client of the exchange runs on the
   fixtures of the repository. The report carries the judge in the field `judge`, and the two arms of the
   comparison are the ones that are comparable with each other.
8. **The live path is not measured here.** The live mode of a visitor now runs this route with a fifth slot for the
   check of the claims ([ADR-109](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md)), and the comparison is a measurement of the routing over the cohort of the evaluation
   and not of the live mode.

The comparison is a hypothesis until it is measured, and
[ADR-083](decisions/ADR-083-the-routing-is-measured-against-one-model-over-the-same-cases-and-every-number-carries-its-set.md)
is the decision that says what a measured comparison has to carry to be published.

## The re-measure of ADR-110: three arms, several runs

The comparison above is the evidence of 2026-11-25 and it is never rewritten. Its money for the cascade is unknown
because the price of `gpt-4.1` was not verified then. Recomputed from the published per-model tokens with the prices
verified on 2026-12-08 (cached input at the full input price, so it can only overestimate), the money per correct case
is 0.005369 dollars for `one_model` and 0.018318 dollars for `cascade`, 3.4 times as much, with 21 correct cases of 31
in both arms. That is one run per case, so it is a trend and not a significance.

[ADR-110](decisions/ADR-110-the-live-route-keeps-gpt-4-1-only-for-the-sql.md) asks for a second measurement with three
arms over the same cases and the same ledger, and several runs per case:

| The arm | `triage` | `policy` | `sql` | `agent` |
| --- | --- | --- | --- | --- |
| `one_model` | `gpt-4.1-mini` | `gpt-4.1-mini` | `gpt-4.1-mini` | `gpt-4.1-mini` |
| `cascade_v1`, the route of ADR-109 | `gpt-4.1-mini` | `gpt-4.1-mini` | `gpt-4.1` | `gpt-4.1` |
| `cascade_sql`, the route of ADR-110 | `gpt-4.1-mini` | `gpt-4.1-mini` | `gpt-4.1` | `gpt-4.1-mini` |

For every arm the report gives the mean, the minimum and the maximum across the runs of the accuracy, the correct
cases, the cost per correct case, the total money and the p95 of the latency, each with the number of runs and of
cases behind it. A run with no money, or with no correct case, stays out of the mean of the money and is counted in
`runs_known`, because unknown is never zero. The report carries the verified price of each model.

Each arm ran three times on 31 cases. Both `one_model` and `cascade_sql` covered all expected facts in 51 of 93 attempts. The corresponding mean costs per fully covered attempt were USD 0.007431 and USD 0.008101. The earlier `cascade_v1` covered all expected facts in 49 attempts, at USD 0.032073 per fully covered attempt. Costs use the recorded model prices. The p95 measures summed model call time. End-to-end request time was not recorded.

The [three-arm report](../data/eval/routing_comparison_3arms.md) lists every arm. The [offline diagnostic](evaluation.md#offline-evidence-from-a-saved-routing-comparison) explains the paired differences and what matching the expected text can establish.

## How the comparison is run

The three arms, several runs. It refuses offline, prints the estimated cost before it calls anything, and spends
only with `--yes`:

```bash
# the estimate only, nothing is called
LEDGERLENS_OFFLINE=0 LEDGERLENS_MODEL=gpt-4.1-mini LEDGERLENS_MODEL_CASCADE="gpt-4.1-mini,gpt-4.1" \
  uv run python scripts/measure_routing.py --runs 3

# a cheap smoke run over the first two cases, then the measurement (OPENAI_API_KEY in the environment)
LEDGERLENS_OFFLINE=0 LEDGERLENS_MODEL=gpt-4.1-mini LEDGERLENS_MODEL_CASCADE="gpt-4.1-mini,gpt-4.1" \
  uv run python scripts/measure_routing.py --runs 1 --cases 2 --yes
LEDGERLENS_OFFLINE=0 LEDGERLENS_MODEL=gpt-4.1-mini LEDGERLENS_MODEL_CASCADE="gpt-4.1-mini,gpt-4.1" \
  uv run python scripts/measure_routing.py --runs 3 --yes
```

The script writes `data/eval/routing_comparison_3arms.json`, the numbers with their denominators, and
`data/eval/routing_comparison_3arms.md`, the same numbers as prose. A run limited with `--cases` writes files with
`_smoke` in the name. The estimate prices the tokens per case of the published comparison at the verified prices, and
it prices `cascade_sql` as `cascade_v1`, so its figure is an upper bound.

The first comparison was run with the earlier form of the script, which ran two arms once:

```bash
LEDGERLENS_MODEL=gpt-4.1-mini LEDGERLENS_MODEL_CASCADE="gpt-4.1-mini,gpt-4.1" \
  uv run python scripts/measure_routing.py
```

Its files, `data/eval/routing_comparison.json` and `data/eval/routing_comparison.md`, are the ones published above.
