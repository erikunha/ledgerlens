---
type: adr
status: accepted
date: 2026-12-08
---

# ADR-109: The live run is routed by the server and the visitor chooses no model

Status: accepted. Date: 2026-12-08. The route of item 1 and the caption of item 9 are superseded by
[ADR-110](ADR-110-the-live-route-keeps-gpt-4-1-only-for-the-sql.md), which keeps `gpt-4.1` only for the SQL.

## Context

The live mode let the visitor pick one model from the catalog, and one run used that model in every slot: the plan,
the rewrite of the policy search, the statement that reads the ledger, the answer with the tools and the check of the
cited claims ([ADR-034](ADR-034-the-registry-the-budget-and-the-endpoint.md),
[ADR-037](ADR-037-the-case-of-the-demo-runs-on-a-bridge-over-the-caller.md)). The router of
[ADR-078](ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md) already chose a model per slot for the
offline paths, and [ADR-104](ADR-104-the-routing-reads-the-registry-and-the-budget-and-never-writes-them.md) kept the
live path out of it.

Erik decided that LedgerLens owns the choice of the model: the visitor never picks one, and the live run must not use
one model for everything. The evidence for the route is the comparison of
[ADR-083](ADR-083-the-routing-is-measured-against-one-model-over-the-same-cases-and-every-number-carries-its-set.md),
published in [the page of the routing](../routing.md): over the same 31 cases, the cascade and one model both carried
every expected fact in 21 of 31 cases, and the cascade used fewer tokens per correct case (10161 against 12243) with a
lower p95 of the latency (7168 ms against 10520 ms). One run per case is a trend and not a significance, and the
accuracy of the two arms is equal in that run.

The idea of a cascade that sends easy work to a cheap model and hard work to a capable one is the one of FrugalGPT
(Chen, Zaharia and Zou, "FrugalGPT: How to Use Large Language Models While Reducing Cost and Improving Performance",
arXiv:2305.05176, 2023), which reports cost reductions at matched quality from such cascades. It supports the routing
by task of this repository; the effect in this repository is the measurement above and not the paper.

The check of the cited claims was measured on `gpt-4.1-mini` (`data/eval/report_openai_verifier.json`, 43 of 48), so
a route that sends that check to another model would run a classifier nobody measured.

## Decision

1. **The server routes the live run.** The live cascade is code, `gpt-4.1-mini` then `gpt-4.1`, restricted to the
   models the allowlist enables. The router of ADR-078 gives each slot the lightest model that reaches its level:
   `gpt-4.1-mini` plans, rewrites the policy search and checks the claims; `gpt-4.1` writes the SQL and the answer.
2. **The verifier is a slot.** The live run has a fifth slot, `verifier`, at the light level. The offline paths keep
   their four slots, so the published comparison keeps the slots it measured.
3. **The route is frozen at admission.** The facade resolves the route when it admits the run, the plan carries it,
   and the coordinator checks it against the allowlist again. A second start of the same run with another route is
   refused. A call that asks a slot for another model is refused before the provider is called, and the refusal sticks:
   every later call is refused and the run ends failed, even when the triage or the policy search swallowed it.
4. **Every bridge asks for the model of its slot.** The bridges of the agent of the demo read the model of their slot
   from the route and name their slot in every call.
5. **The route is published.** The event `run.started`, the result, the state of the run and the trace carry
   `model_selection` `server_routed`, the model of each slot and the decisions of the router. `GET /v1/models` shows
   the route with the price of each model.
6. **The money is priced slot by slot, and a route with an unpriced model is refused.** The budget counts each model
   at its own price. Before each call, the worst case adds the call about to happen at its own model and every call
   the cap still allows at the dearest model of the route. A route with a model whose price was never verified is
   refused before any call ([ADR-086](ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)).
   The price of `gpt-4.1` was verified on 2026-12-08 against
   https://developers.openai.com/api/docs/models/gpt-4.1: 2.00 US$ per million input tokens, 0.50 US$ per million
   cached input tokens and 8.00 US$ per million output tokens. The registry carries no cached price, so a cached token
   is counted at the full input price, which can only overestimate.
7. **The key is checked before the first paid call.** The coordinator asks the adapter, for each model of the route,
   whether the project of the key reaches it; the real adapter reads the model from the list of the models of OpenAI,
   which is not billed. Reading a model is not calling it, so only two answers decide: `404` ends the run with the
   name of the model, and `401` with the code `invalid_api_key` ends it as a refused key. Any other `401` and every
   `403`, the answer of a restricted key without the scope `api.model.read` for example, makes the check unavailable
   for that model, and the first paid call is the check, as before this record. A check that broke, a `500` or a
   timeout, stops the run without saying that the key cannot use the model. Only `invalid_api_key` counts toward the
   bound of the failures of the credential. These shapes were not observed with a real key in this repository and
   are unverified.
8. **The request names no model.** `model_profile_id` leaves the request and its published schema. A body that names a
   model is refused with `INVALID_REQUEST`, and the answer repeats no value of the body.
9. **The interface has no picker.** The settings of the live run say "LedgerLens routes each step to a model: GPT-4.1
   mini plans, rewrites policy searches and checks claims; GPT-4.1 writes the SQL and the answer. These calls use your
   key and count toward your run limits.", show the price of each model from the API, keep only the limits and build
   the body of the run field by field.

```mermaid
flowchart LR
    A[POST /v1/live-runs, no model] --> B[resolve the route from the allowlist]
    B -->|a model unpriced or not allowed| R[refused, no call]
    B --> C[plan carries the frozen route]
    C --> D[check the key against each model]
    D -->|a model out of reach| F[run failed, model named]
    D --> E[calls by slot, priced by model]
```

### What this supersedes, sentence by sentence

- [ADR-034](ADR-034-the-registry-the-budget-and-the-endpoint.md): "The visitor picks a model from a list" is replaced
  by: the server routes the run over the models of that list, and the visitor picks none. The allowlist, the
  capabilities and the refusal of an unknown model stay.
- [ADR-037](ADR-037-the-case-of-the-demo-runs-on-a-bridge-over-the-caller.md): "A run has one model" and "the four
  slots of the agent are four views of that one model" are replaced by: a run has one route, every slot is a view of
  the model the route gives it, and the route may not change in the middle of the run (FR-013 now reads as the route).
- [ADR-078](ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md), item 7, "The live mode of the visitor is
  not touched", is replaced by: the live mode is routed by the same router, with the verifier as a fifth slot.
- [ADR-104](ADR-104-the-routing-reads-the-registry-and-the-budget-and-never-writes-them.md): "the live path keeps one
  model" is replaced by: the live path keeps one frozen route. The routing still reads the registry and the budget and
  never writes them.
- `specs/003-r3-bring-your-own-key/spec.md`: the first scenario of User Story 1 no longer chooses a model, and User
  Story 4 is rewritten as the route the server chooses.

## Alternatives considered

- **The visitor picks the model.** Rejected by Erik. The product owns the trade between cost and quality, and a picker
  asks the visitor to make a decision the repository has measured and the visitor has not.
- **One fixed model for every slot.** Rejected by Erik. The comparison shows equal accuracy with fewer tokens and a
  lower p95 for the route, so one model in every slot spends the capable model on light work, or the light model on
  the answer.
- **An override of the route in the environment.** Rejected. A deployment could then run a route nobody measured, and
  the route the trace publishes would depend on a variable no reader can see.

## Consequences

- A visitor's key pays for two models in one run, and the cost report shows the calls of each model.
- A deployment whose allowlist enables only one model of the cascade routes every slot to it, which is how the router
  treats a cascade of one model. A test pins the route of the shipped allowlist, so that change cannot happen silently.
- A key whose project cannot use `gpt-4.1` fails before any paid call instead of in the middle of the run.
- The money of the published comparison stays unknown: it ran before the price was verified, and the price is not
  applied backwards.

## Links

- [The routing](../routing.md)
- [The frontend](../frontend.md)
- [ADR-083, the routing is measured against one model](ADR-083-the-routing-is-measured-against-one-model-over-the-same-cases-and-every-number-carries-its-set.md)
- [ADR-086, the economics module and the unknown price](ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)
