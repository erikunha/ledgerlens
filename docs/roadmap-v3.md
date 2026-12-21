# Roadmap v3: the LedgerLens as a public laboratory of applied AI engineering

The roadmap groups the work into verifiable releases, as defined in
[ADR-011](decisions/ADR-011-v3-roadmap-in-verifiable-slices.md). The public design package is in
[`docs/design/ORIGEM.md`](design/ORIGEM.md).

## The decision

The LedgerLens is a **public laboratory of applied AI engineering** that uses payment operations as a domain rich in
constraints. It is not a fintech, not a banking product, not a SaaS, and it will never move real money. Whoever visits
the repository or the site finds an engineering machine that can be inspected, not a promise.

Three outcomes to optimise, in this order:

1. **Engineering**: real depth in frontend, Python, agents, tools, data, security, tests, evals, observability and cost.
2. **Demonstration**: one person can experiment without a key and without a login, and understand the result with
   evidence.
3. **Career**: verifiable material to show to engineers, interviewers, managers and founders. No promise of financial
   return.

## The red lines

1. Never fake a live execution, a retrieved value, a benchmark result or a certificate.
2. Never make real money movement available. Every change is a sandbox event.
3. Never leak the key of a visitor who brings their own, not in a log, not in a trace, not in a replay.
4. Never claim that multiple agents are better without a paired comparative test.
5. Never simplify a financial problem to the point of hiding its difficulty.
6. Never call "live" what is a replay or a simulation.

## The loop

One task per commit. The repository gate green before each commit. Each slice delivers evidence a third party can
rerun: a hash of origin, a test, a fixture or a trace, and the exact command.

What counts as evidence comes from the design package itself: for the engineering tasks, "reproducible test +
trace/fixture + source link"; for the economic ones, "economic/functional oracle + paired test + assumptions".

## R0: freeze the truth

Without this, nothing after it is comparable. No behaviour change enters this phase.

| ID | Task | Evidence | State |
|---|---|---|---|
| LL-V3-R0-01 | Freeze the commit, the lockfile and the hash of the scenarios | [`verification/baseline.md`](../verification/baseline.md) | done |
| LL-V3-R0-02 | Run the offline tests and record the exact output | [`verification/baseline.md`](../verification/baseline.md) | done |
| LL-V3-R0-03 | Normalise the current `Span` into the public `TraceEvent` schema | [`ledgerlens/observability/trace_event.py`](../ledgerlens/observability/trace_event.py) and [`tests/observability/test_trace_event.py`](../tests/observability/test_trace_event.py) | done |
| LL-V3-R0-04 | Capture and redact the canonical replay bundle | [`data/eval/replay/s01`](../data/eval/replay/s01) and [`tests/replay/test_bundle.py`](../tests/replay/test_bundle.py) | done |
| LL-V3-R0-05 | Reconcile the divergence between the 30 and the 43 cases of the verifier | [`docs/verification_sets.md`](verification_sets.md) and [`tests/verify/test_verification_sets.py`](../tests/verify/test_verification_sets.py) | done |
| LL-V3-R0-06 | `RunContext` in Python, without global state per visitor | [`ledgerlens/run_context.py`](../ledgerlens/run_context.py) and [`tests/agents/test_run_context.py`](../tests/agents/test_run_context.py) | done |
| LL-V3-R0-07 | Document the SQL guard and the account isolation | [`docs/tools.md`](tools.md) and [`docs/architecture.md`](architecture.md) | done |

The public `TraceEvent` is the contract of `contracts/schemas/trace-event.schema.json` of the package, implemented in
[`ledgerlens/observability/trace_event.py`](../ledgerlens/observability/trace_event.py) with the decision in the
[ADR-013](decisions/ADR-013-public-trace-as-a-versioned-contract.md): `schema_version`, `run_id`, `seq`, `at`,
`event_type`, `span_id`, `parent_span_id`, `payload`, `snapshot_sha256` and `mode`, with `mode` in `recorded_replay`,
`deterministic_sandbox` or `live_agent`.

## R1: the visitor without a key

| ID | Task | Evidence | State |
|---|---|---|---|
| LL-V3-R1-01 | Next.js shell and responsive design tokens | [`docs/decisions/ADR-105-streamlit-frontend.md`](decisions/ADR-105-streamlit-frontend.md) and [`docs/frontend.md`](frontend.md) | done |
| LL-V3-R1-02 | Zero-auth scenario gallery, with provenance | [`app/artifact_views.py`](../app/artifact_views.py) and [`tests/app/test_artifact_views.py`](../tests/app/test_artifact_views.py) | done |
| LL-V3-R1-03 | Render the recorded trace, step by step | [`app/artifact_views.py`](../app/artifact_views.py) and [`tests/replay/test_bundle.py`](../tests/replay/test_bundle.py) | done |
| LL-V3-R1-04 | Payment record explorer | [`app/data_explorer.py`](../app/data_explorer.py) and [`tests/app/test_data_explorer.py`](../tests/app/test_data_explorer.py) | done |
| LL-V3-R1-05 | Linked claim, verdict and evidence inspector | [`ledgerlens/api/evidence.py`](../ledgerlens/api/evidence.py) and [`tests/api/test_evidence_api.py`](../tests/api/test_evidence_api.py) | done |
| LL-V3-R1-06 | Architecture explorer with source anchors | [`app/project_view.py`](../app/project_view.py) and [`tests/app/test_project_view.py`](../tests/app/test_project_view.py) | done |
| LL-V3-R1-07 | Automated accessibility and mobile tests | [`docs/decisions/ADR-051-the-structural-baseline-and-the-paint-of-the-replay.md`](decisions/ADR-051-the-structural-baseline-and-the-paint-of-the-replay.md) and [`tests/app/test_composer_layout.py`](../tests/app/test_composer_layout.py) | done |

R1 records the original delivery. The current frontend is Streamlit, as defined in
[ADR-105](decisions/ADR-105-streamlit-frontend.md).

The frontend consumes versioned API schemas and never reimplements a domain rule. Python stays the authority.

## R2: the sandbox

| ID | Task | Evidence | State |
|---|---|---|---|
| LL-V3-R2-01 | Typed mutation commands for the sandbox | [`tests/sandbox/test_mutation_jsonschema.py`](../tests/sandbox/test_mutation_jsonschema.py) and [`tests/sandbox/test_mutation_commit.py`](../tests/sandbox/test_mutation_commit.py) | done |
| LL-V3-R2-02 | Fork the immutable base snapshot per session | [`tests/sandbox/test_branch_fork.py`](../tests/sandbox/test_branch_fork.py) | done |
| LL-V3-R2-03 | Idempotent append and projection | [`tests/sandbox/test_branch_events.py`](../tests/sandbox/test_branch_events.py) and [`tests/sandbox/test_branch_projection.py`](../tests/sandbox/test_branch_projection.py) | done |
| LL-V3-R2-04 | Preview and diff of the mutations | [`tests/sandbox/test_mutation_preview.py`](../tests/sandbox/test_mutation_preview.py) and [`tests/sandbox/test_diff_artifact.py`](../tests/sandbox/test_diff_artifact.py) | done |
| LL-V3-R2-05 | Recompute the scenario oracle after the mutation | [`tests/sandbox/test_acceptance_conformance.py`](../tests/sandbox/test_acceptance_conformance.py) | done |
| LL-V3-R2-06 | Reset, hash consistency and time to live | [`tests/sandbox/test_reset.py`](../tests/sandbox/test_reset.py) and [`tests/sandbox/test_ttl.py`](../tests/sandbox/test_ttl.py) | done |
| LL-V3-R2-07 | End to end isolation between two visitors, and the conflict case | [`tests/sandbox/test_isolation.py`](../tests/sandbox/test_isolation.py) and [`tests/sandbox/test_sandbox_api.py`](../tests/sandbox/test_sandbox_api.py) | done |

The public base is immutable: each visitor gets an isolated branch and can reset deterministically. Nothing writes
directly to the domain table; an event is written and the projector recomputes.

## R3: bring your own key, last

| ID | Task | Evidence | State |
|---|---|---|---|
| LL-V3-R3-01 | Provider registry and the list of tested capabilities | [`tests/byok/test_registry.py`](../tests/byok/test_registry.py) | done |
| LL-V3-R3-02 | Ephemeral secret handle, with the delete path | [`tests/byok/test_vault.py`](../tests/byok/test_vault.py) | done |
| LL-V3-R3-03 | Run coordinator with a strict budget | [`tests/byok/test_budget.py`](../tests/byok/test_budget.py) and [`tests/byok/test_live_run.py`](../tests/byok/test_live_run.py) | done |
| LL-V3-R3-04 | Typed server-sent events and cancellation | [`tests/api/test_byok_api.py`](../tests/api/test_byok_api.py) | done |
| LL-V3-R3-05 | Model picker and a transparent consent | [`docs/decisions/ADR-066-the-pages-of-the-live-mode-exist-and-the-readme-was-the-one-that-was-wrong.md`](decisions/ADR-066-the-pages-of-the-live-mode-exist-and-the-readme-was-the-one-that-was-wrong.md) and [`docs/decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md`](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md) | done |
| LL-V3-R3-06 | Tool calling conformance test for the provider | [`tests/byok/test_adapter.py`](../tests/byok/test_adapter.py) | done |
| LL-V3-R3-07 | Redaction of the key and of the trace under failure | [`tests/byok/test_vault.py`](../tests/byok/test_vault.py) and [`tests/api/test_byok_api.py`](../tests/api/test_byok_api.py) | done |

R3 records the original delivery. The current live mode routes models on the server, as defined in
[ADR-109](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md).

BYOK only comes after the per-session isolation tests and the redaction tests are green. The key stays on the server,
in the session, and disappears at the exit.

## After R3

R4 brings the comparable experiments and the reconciliation of the verifier with the right denominators; R5 brings the
deployment with a static fallback, the security hardening and the real measurement of latency and cost. R6 onwards are
research tracks: multiagent, versioned memory, durable execution, digital twin, multimodal and causality, each one with
the proof gate the package defines.

The public references for subsequent research tracks identify their engineering dependencies:

| Track | Public reference | Dependency |
|---|---|---|
| Cold start | [`docs/decisions/ADR-100-the-guide-of-the-cold-start-is-data-that-names-regions-of-the-reader.md`](decisions/ADR-100-the-guide-of-the-cold-start-is-data-that-names-regions-of-the-reader.md) | the guided replay of the visitor |
| Mutations of the sandbox | [`docs/decisions/ADR-101-the-conformance-of-the-sandbox-runs-over-the-seeded-scenarios-and-the-diff-is-published-as-data.md`](decisions/ADR-101-the-conformance-of-the-sandbox-runs-over-the-seeded-scenarios-and-the-diff-is-published-as-data.md) | the branch layer of the sandbox |
| Paired arena | [`docs/evaluation.md`](evaluation.md) | the paired comparison of the variants |
| Evidence graph | [`docs/decisions/ADR-103-the-evidence-graph-is-a-read-over-the-evidence-of-the-run-and-it-is-never-a-second-verdict.md`](decisions/ADR-103-the-evidence-graph-is-a-read-over-the-evidence-of-the-run-and-it-is-never-a-second-verdict.md) | the provenance of the published bundles |
| Cost and utility | [`docs/decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md`](decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md) | the measured cost of a case |
| Human review and approval | [`docs/review.md`](review.md) | the queue of the cases that need a person |
| Studio of specialists | [`docs/decisions/ADR-089-the-studio-stays-off-in-the-shipped-configuration-and-the-comparison-was-registered-before-it-ran.md`](decisions/ADR-089-the-studio-stays-off-in-the-shipped-configuration-and-the-comparison-was-registered-before-it-ran.md) | a paired comparison that measures a gain |
| Versioned memory | [`docs/memory.md`](memory.md) | the memory of the cases |
| Adversarial laboratory | [`docs/adversarial-lab.md`](adversarial-lab.md) | the measured defense of the sandbox |
| Inference routing | [`docs/routing.md`](routing.md) | the router that ADR-078 starts |
| Durable execution | [`docs/decisions/ADR-092-the-journal-of-a-run-reuses-the-idempotence-of-the-branch-and-a-step-that-is-not-idempotent-is-not-run-again.md`](decisions/ADR-092-the-journal-of-a-run-reuses-the-idempotence-of-the-branch-and-a-step-that-is-not-idempotent-is-not-run-again.md) | the journal of a run |
| Digital twin | [`docs/twin.md`](twin.md) | the measured cost of the operations |
| Source grounded extraction | [`docs/documents.md`](documents.md) | the sources with their dates |
| Causality | [`docs/causal.md`](causal.md) | the paired comparison of the counterfactual |
| Verified feedback | [`docs/feedback.md`](feedback.md) | the verdict of the verifier as the gate |
| Proof of work | [`docs/proof.md`](proof.md) | the digest of the published artifacts |

The studio of specialists stays behind a flag until a paired comparison over the same cases measures a gain.
Verified feedback requires the verdict of the deterministic verifier before it can become training data.

## Where the design package is

The public package is versioned in [`docs/design/`](design/ORIGEM.md). The origin record documents its contents and
integrity. The provenance decision is in [ADR-012](decisions/ADR-012-v3-package-versioned-in-docs-v3.md).

## What has not been measured

The central economic number of the project, the cost per correctly resolved case, **has no measurement**. Every value
in the package is a premise, a simulated profile, or labelled as such. Before any cost or economy number is published,
there has to be a measurement with the right denominator and a declared premise.

The quality numbers the repository publishes come from real runs. The reconciliation of the denominators is the
LL-V3-R0-05 and it is done: the combined NLI accuracy of 0.786 is measured over 70 NLI cases, the 30 text cases of the
verification set plus the 40 live ones, and not over the 43 records of the verification set. Each number says what it
counts in [`docs/verification_sets.md`](verification_sets.md).
