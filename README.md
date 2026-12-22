# LedgerLens

[![gate](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml/badge.svg)](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![LangChain 1.4](https://img.shields.io/badge/langchain-1.4-green)
![runs offline](https://img.shields.io/badge/offline-no%20keys-lightgrey)
[![license MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

A LangChain agent that investigates payment complaints. It queries a transaction ledger, searches operations policies, compares against a reference exchange rate, does the arithmetic in code, and checks every claim in its own answer against the evidence it used. When the evidence is not enough, the answer says what is missing and the case goes to human review.

[Try LedgerLens on Hugging Face](https://huggingface.co/spaces/erikunha/ledgerlens). In **Investigations**, select **Use this question**, then **Send** to investigate the TX-2048 refund without an API key. Open **Project details → Evaluation** to inspect the scored answers and their evidence.

![Investigations showing the TX-2048 refund, the suggested question and activity for the demo account](docs/img/streamlit_hero.png)

![The same Investigations view in Brazilian Portuguese](docs/img/streamlit_hero.pt-BR.png)

## Run locally

With Docker running, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and the [Supabase CLI](https://supabase.com/docs/guides/local-development/cli/getting-started). From the root of your checkout, run:

```bash
bash scripts/run_local.sh
```

This command starts the local PostgreSQL/Supabase database (migrations and synthetic data), the API and the Streamlit portal. You enter the OpenAI key on the page; `LEDGERLENS_OFFLINE=1` is an optional mode with scripted answers and no token cost.

Open the address printed in the terminal. The first start downloads Python dependencies and container images. The app runs on your machine with the bundled data, without a model API key or a cloud account. Try **Investigations** for a payment question, **Recordings** for a saved run, or **Case simulator** to explore a change on a copy of the ledger.

Choose **EN** in the header. Open **Case review**. **EC-11** starts running at once, and choosing another case runs it. Follow the agents, inspect the refund and decide which findings to accept. [Workspace guide](docs/frontend.md)

The portal defaults to `http://127.0.0.1:55524`, the simulator API to port `8011`, and the demo database to port `55622`. Stop the app with Ctrl+C. Run the same command to reopen it with your local data.

To use your own hosted Supabase and optional LangSmith account, follow the [profile setup](docs/demo.md#choose-your-database-and-tracing). Choose `dev` for a local database or `prod` for a dedicated hosted project. Both run the portal on your machine.

For development, install the locked test dependencies and check the bundled case profile:

```bash
uv sync --locked --extra dev --extra api --extra app
.venv/bin/python -m pytest -q tests/multiagent/test_profile.py
```

See [multiagent investigations](docs/multiagent-investigations.md) for CLI commands, human review and PostgreSQL permissions.

## Why an agent

For the LangGraph investigator, independent auditor and resumable review, see [Multiagent payment investigations](docs/multiagent-investigations.md).

A payment operations analyst gets complaints like "the refund came back lower", "I was charged twice" or "the chargeback did not post". To answer, they combine four sources: the transaction ledger, policies, a reference exchange rate, and arithmetic that cannot be wrong. The path changes with every case:

- a status request needs only SQL;
- a refund in another currency needs SQL, policy, exchange rate and arithmetic, in that order;
- an ambiguous request needs a question back.

A fixed chain either runs every step every time or leaves cases out. The agent picks its steps from the request and the evidence, and the answer shows what it picked.

## What it does

- Turns the complaint into a validated triage object (Pydantic): intent, entities, urgency and a step-by-step plan. Triage runs before the agent, and the plan goes into the agent's context.
- Uses six tools:
  - `query_ledger`: text-to-SQL on a read-only database, with a guard that refuses `UPDATE`, `DROP` and internal tables;
  - `get_ledger_record`: the internal ledger API;
  - `search_policies`: policy search over a prebuilt FAISS index, with query rewriting;
  - `get_reference_fx`: ECB reference exchange rates through the Frankfurter API;
  - `calculate`: a calculator built on `Decimal`, so numbers never come from the model;
  - `recall_cases`: long-term case memory.
- Keeps the classic portal conversation in session memory. The AgentExecutor stores [conversation history](docs/conversation-history.md) in PostgreSQL. The agents retrieve similar past cases by meaning.
- Checks claims against cited evidence. The scripted demo uses deterministic checks. In OpenAI mode a model checks text claims. The NLI (natural language inference) verifier is also available for evaluating textual support. Code checks amounts, rates and exchange-rate dates.
- Escalates to human review by rule: a dispute deadline close to expiring, suspicious text in a record, an exchange-rate source that is down, claims with no evidence.
- Returns an `InvestigationResult`: the answer, each claim with its evidence, a verdict per claim (`supported`, `contradicted`, `not_enough_evidence`), what is missing, and whether human review is needed.
- Never changes data. The agent only recommends.

## The direction of the work

The roadmap of this repository is the design package imported in [`docs/design/`](docs/design/), and the plan that runs it is [`docs/roadmap-v3.md`](docs/roadmap-v3.md). Four things are moving at once, and each one says what it has proved and what it has not.

- **The model of each task is chosen by the task.** The four investigation slots are the plan of the investigation, the statement that reads the ledger, the rewrite of the search of the policies and the answer with the tools. For deployment-managed routing, the deployment declares the cascade of models it may run, from the lightest to the most capable, and every slot takes the cheapest model of the cascade that fits its task and that really calls the tools when the task needs it ([ADR-078](docs/decisions/ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md)). The decision is written before the run starts and published with the recording, so a reader sees which model did which part.
- **A studio of specialist agents is being built, and it is experimental.** The dispatcher of the specialists, the checkpoints of the graph and the budget that bounds them are defined in [the orchestration module](ledgerlens/orchestration/). The plan of a case, the registry of the specialists, the dispatcher and the scheduler are built in [`ledgerlens/orchestration/`](ledgerlens/orchestration/), behind a flag that is off in the shipped configuration, and the comparison that would open it was registered before it ran ([`docs/orchestration/baseline.md`](docs/orchestration/baseline.md)). The main runtime uses one investigation agent, and the studio only becomes the default when a paired comparison over the same cases measures a gain ([ADR-P007](docs/design/adrs/ADR-P007-no-multiagent-by-default.md)). No such measurement exists yet, and this README does not claim one.
- **Routing in OpenAI mode.** GPT-4.1 writes the SQL. GPT-4.1 mini plans the investigation, rewrites policy searches, answers and verifies claims. Across three repeats of 31 cases, this route and mini alone each covered all expected facts in 51 of 93 attempts. [Routing measurements and limits](docs/routing.md).
- **The economics of a cohort is computed and never measured from a guess.** The cost per case that was actually resolved, the money of a review and the loss a wrong decision carries are built in [`ledgerlens/economics/`](ledgerlens/economics/). The module reads the results of the runs that already happened and it never calls a model, every amount is a `Decimal`, and a price that was never verified or a probability that was never calibrated stays unknown and is never a zero ([ADR-086](docs/decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)).
- **A case that needs a person is a typed task, and the agent never decides it.** The task, the table of its states and the route that takes the decision are built in [`ledgerlens/review/`](ledgerlens/review/), and the page that says what the review is and what it refuses to do is [`docs/review.md`](docs/review.md). The identity of the reviewer is the session of the request and never the content of the case, the history is append only, a decision over a stale revision is a conflict, and a refusal discloses nothing about the task. The queue of the review does not exist yet: what exists is a simulator of it, whose defaults are fictional and whose capacity is never a plan of a team ([ADR-087](docs/decisions/ADR-087-the-review-is-a-typed-task-the-identity-of-the-reviewer-is-the-session-and-the-agent-never-decides.md), [ADR-088](docs/decisions/ADR-088-the-queue-of-the-review-is-a-simulation-with-fictional-defaults-and-its-capacity-is-never-a-plan-of-a-team.md), [`docs/queue.md`](docs/queue.md)).

## Architecture

```mermaid
flowchart TB
  U["Analyst: CLI or Streamlit"] --> S["Analyst session"]
  S --> T["Triage: intent, entities, plan (Pydantic)"]
  T -->|"plan in context"| A["Integrator agent<br/>create_agent: checkpoint<br/>AgentExecutor: PostgreSQL message history"]
  Q["Standalone question"] --> R{"Router: LLMRouterChain or LCEL equivalent"}
  R -->|"policy question"| PC["Policy prompt"]
  R -->|"investigation"| IC["Investigation chain"]
  R -->|"other"| D["Default route"]
  A --> TL["Tools"]
  TL --> T1["query_ledger: text-to-SQL, read-only"]
  TL --> T2["get_ledger_record: internal API"]
  TL --> T3["search_policies: FAISS"]
  TL --> T4["get_reference_fx: Frankfurter, ECB"]
  TL --> T5["calculate: Decimal"]
  TL --> T6["recall_cases: case memory"]
  A --> V["Verifier: cited claims, numbers and coherence"]
  V --> O["InvestigationResult with verdicts"]
  O --> W["Write to case memory"]
```

One investigation, step by step:

```mermaid
sequenceDiagram
  participant An as Analyst
  participant Tr as Triage
  participant Ag as Agent
  participant To as Tools
  participant Ve as Verifier
  An->>Tr: "the refund came back lower"
  Tr->>Ag: plan: SQL, policy, exchange rate, calculation
  Ag->>To: query_ledger, search_policies, get_reference_fx
  To-->>Ag: rows, passages, rate (with evidence ids)
  Ag->>To: calculate(difference)
  Ag->>Ve: answer with claims
  Ve-->>An: claims with verdicts and what is missing
```

The integrator comes in two versions with the same tools, the same prompt and the same verifier: `create_agent` (LangChain 1.x, with a checkpointer) and `AgentExecutor` with `RunnableWithMessageHistory` over a PostgreSQL history in Supabase. The legacy APIs sit next to their current equivalents, for comparison ([ADR-010](docs/decisions/ADR-010-modern-integrator-legacy-as-demonstration.md)).

Details are in [`docs/architecture.md`](docs/architecture.md), [`docs/tools.md`](docs/tools.md) and the [decision records (ADRs)](docs/decisions/). The [readiness audit of 2027](docs/readiness-2027.md) covers twelve areas of the system and says what each one still has to prove, with the file and the line behind every claim.

## Data

Real public data first, simulation only where no public source covers the need ([ADR-009](docs/decisions/ADR-009-public-data-first-simulation-for-gaps.md)):

| Layer | Source |
|---|---|
| Orders and cancellations | UCI Online Retail II (CC BY 4.0) |
| Reference exchange rates | ECB through Frankfurter v1, cross-checked against the Brazilian central bank PTAX rate |
| Business days | the `holidays` library (TARGET and B3 calendars) |
| Card brands | CC BY 4.0 BIN list |
| Simulated with a fixed seed | merchants, chargebacks, settlements and fees, exchange-rate markup, planted anomalies |

Events go into an append-only `events` table, and a projector builds the tables the agent reads. `data/scenarios.json` lists every planted anomaly with its ground truth. Attributions are in [`NOTICE`](NOTICE).

## Quickstart

### Offline, no keys

Install Python 3.12, uv, Docker and the Supabase CLI. Run these commands from the repository root. [uv](https://docs.astral.sh/uv/) · [Supabase local development](https://supabase.com/docs/guides/local-development).

```bash
uv sync --extra dev --extra app --extra api --extra comparison --extra deployment
supabase start
supabase migration up --local
export LEDGERLENS_OFFLINE=1
export LEDGERLENS_DATABASE_URL='postgresql://postgres@127.0.0.1:55522/postgres'
export PGPASSWORD=postgres
uv run python -c 'from ledgerlens.eval.dataset import build_sample_ledger; build_sample_ledger("data/ledger.ref.json")'
uv run python -m scripts.seed_recording_snapshots
uv run python -m scripts.replay_store sync
```

Offline mode uses scripted chat, recorded HTTP responses and a ledger built from the versioned sample data. Policy and case search use deterministic word counts with 64 hash buckets. They require no model download. Online search defaults to OpenAI. Set `LEDGERLENS_EMBEDDINGS=fastembed` and build its index to use FastEmbed explicitly. The offline policy index lives in `data/index/policies_offline/`. Rebuild it with `LEDGERLENS_OFFLINE=1 uv run python scripts/build_index.py`.

## Ledger and recordings in PostgreSQL

The simulator publishes all nine relations as one immutable PostgreSQL generation. `data/ledger.ref.json` contains its identifier. The agent reads seven payment views scoped to one account. The API replays webhooks by ingestion order from the same generation.

Apply the SQL migrations in `supabase/migrations/` to the selected Supabase project. Export its database owner's connection as `LEDGERLENS_DATABASE_URL` for the following setup commands.

```bash
uv run python -c 'from ledgerlens.eval.dataset import build_sample_ledger; build_sample_ledger("data/ledger.ref.json")'
uv run python -m scripts.seed_recording_snapshots
uv run python -m scripts.replay_store sync
uv run python -m scripts.replay_store play MANIFEST_SHA256
```

The commands prepare the sample, import the published synthetic snapshots and print each recording's manifest digest. Playback reads the original event stream from PostgreSQL by that digest. Historical recordings retain their original byte hashes. New recordings pin the PostgreSQL generation.

For Docker Compose, prepare the same local Supabase project first. The API and portal reach it through the Docker host on port 55522. To select another project, set `LEDGERLENS_COMPOSE_DATABASE_URL` to a database connection reachable inside the containers. The case simulator stores branches, mutations and command receipts in the same project. Set `LEDGERLENS_SANDBOX_DATABASE_URL` only to use a dedicated PostgreSQL database. Run `uv run python -m scripts.apply_sandbox_schema` against a dedicated database before starting the API.

To reopen an existing Compose branch database, run `docker compose --profile legacy-sandbox up -d postgres` and set the dedicated URL to that service before starting the API. To copy a previous file-based branch store, stop writers, retain its runtime directory and run `uv run python -m scripts.import_sandbox_branches --source data/runtime/sandbox`. The import checks every branch, event and command receipt before it commits.

### Demo app (Streamlit)

The guided demo opens on a synthetic refund for customer C-0412. Compare the amount paid with the amount refunded, then investigate the payment. **Switch demo account** opens another customer or merchant. Statement entries open with their dates, fees and exchange rates visible. **Ask about this** prepares an editable question about that entry. The tools can read only the selected account’s records.

Enable **Show the agent trace** to inspect tool inputs, citations, claim verification and escalation. The trace is hidden by default. Turning it on shows the expanded details. The scripted cases cover refunds, duplicate charges, disputes, payouts and missing transactions.

```bash
uv run uvicorn app.server:portal --host 127.0.0.1 --port 8501
```

### Streamlit workspace

Open http://localhost:8501. Choose **Use this question**, review the question and press **Send**. Open **Explore data** to check the full sample database. A payment shortcut opens the corresponding account records and events. Open the recorded calculation to inspect the evidence. **Recordings** works without a key. The mode indicator shows whether answers are scripted or use your key. **Use my OpenAI key** opens the settings panel. **Project details** explains how the agent works and shows published scores, evaluation data and proofs. For Case simulator and Live, open a second terminal. Export the same `LEDGERLENS_DATABASE_URL` and `PGPASSWORD` as in the quickstart, then start the API.

```bash
uv run ledgerlens-demo --port 8010
```

[Streamlit](docs/frontend.md)

### Watch it run

The video below is the demo app running online with a real model, recorded on 2026-11-11: the question, the agent trace drawn live while the agent works, and the answer with the citations of the sources it used.

[Watch the 28-second recording (MP4)](docs/img/ledgerlens_demo.mp4)

[docs/demo.md](docs/demo.md) has the recording notes: the mode, what the video shows, the numbers on screen and how it was recorded.

### Use OpenAI in the guided demo

The local launcher and hosted demo start with scripted answers. In **Investigations**, choose **Use my OpenAI key** for a supported case. Review the model prices and limits, confirm consent and select **Connect key**. Only **Send to OpenAI** starts a paid investigation. **Switch to demo** keeps your key available for reuse. **Forget key** removes it from the session. The key stays available on every view while the page is open, and a reload loses it. Case review stays scripted.

For a strictly offline session, run `LEDGERLENS_OFFLINE=1 bash scripts/run_local.sh`. When starting Streamlit and the API separately, set `LEDGERLENS_OFFLINE=0` on both to offer the optional key.

## Live runs with your own key

Live uses the API from the quickstart above. The Streamlit server shares one API session between Case simulator and Live for each visitor.

- Streamlit forwards the key to the API through `POST /v1/credentials`. The vault holds it in process memory: no file, no database, no log, no trace, no URL. The answer carries an opaque handle, the provider and the expiry, and never the key itself;
- the handle is bound to the session of the visitor. A handle of another session is refused with the same message as a handle that never existed;
- the credential dies when the visitor forgets it, when the session ends, when its time to live passes, when the vault is full, when the server restarts, or when the provider refuses the key too many times. A credential never outlives the session that holds it;
- the open page sends a heartbeat every minute through `POST /v1/credentials/heartbeat`. A key that nobody uses and no page keeps alive for five minutes is dropped, so a reload or a closed tab drops the key of the old page within five minutes instead of its time to live of one hour ([ADR-107](docs/decisions/ADR-107-a-reload-of-the-page-drops-the-key-of-the-old-page.md));
- the visitor chooses no model: the server routes each step to a model of its allowlist of tested models, refuses a route with a model whose price was never verified, and refuses a request that names a model (ADR-109);
- the run is bounded by the caps the visitor sets: the calls of the model, the calls of the tools, the output tokens, the wall clock and the money. The contract also accepts the optional cap of the input tokens, which is checked on the plan of the run, before the call, because the size of the request is known before the call. The cost report shows the observed cost and the estimated cost apart, and a model whose price was never verified shows no amount at all;
- forgetting a key takes effect at once, and cancelling a run stops the calls that have not started. A call that was already at the provider is a best effort, and the answer says so.

**The disclosure.** It travels in headers, because the contract of the handle accepts no other field:

| Header | What it says |
|---|---|
| `X-LedgerLens-Key-Storage` | the key is not stored: it lives in the memory of the server and the credential is dropped when the session ends |
| `X-LedgerLens-Billing-Disclosure` | your provider may charge you for the calls of this run |
| `X-LedgerLens-Key-Erasure` | the memory of the machine cannot be guaranteed to be erased: the server drops the key when the credential ends, but no runtime can promise that no copy of the text of the key survives in the memory of the interpreter or in a swap of the operating system |

**The limitation.** The product never writes the key anywhere and drops it when the credential ends, but nobody can promise that no copy of the text of the key survives in the memory of the interpreter or in a swap of the operating system. The server wipes what it can and says out loud that it cannot promise the rest.

While the product runs offline (`LEDGERLENS_OFFLINE=1`) the live mode is refused with a readable reason, and the replay and the sandbox keep working exactly as before.

## Results

Online evaluation: 30 cases, three runs of each variant, `gpt-4.1-mini` at temperature 0. Mean [min, max] over the three runs.

| Variant | Correctness | Groundedness | Tool trajectory (equivalent, unordered) | Explanation (LLM judge) | Sent to human review (of 30) |
|---|---|---|---|---|---|
| A: chain with no tools | 0.17 [0.17, 0.17] | 0.00 | 0.00 | 0.70 [0.69, 0.72] | 30.0 |
| B: ReAct agent | 0.55 [0.51, 0.58] | 0.00 | 0.68 [0.60, 0.73] | 0.83 [0.80, 0.87] | 29.0 [28, 30] |
| C: full agent with verifier | 0.82 [0.79, 0.85] | 0.74 [0.71, 0.76] | 0.73 [0.73, 0.73] | 0.79 [0.77, 0.81] | 9.3 [8, 10] |

- The full agent (C) gets the facts right far more often than the tool-free chain (A) and the ReAct agent (B), and it is the only variant whose answers are grounded in cited evidence.
- Verification keeps about two thirds of C's answers out of the human review queue. A and B cite no evidence, so every answer goes to review.
- C's tool trajectory reaches 0.73 with the declared equivalence (reading one record by id with `query_ledger` or `get_ledger_record`), short of the 0.80 target.
- On its 43-case verification set (`data/eval/verification_set.jsonl`) the verifier gets every verdict right: contradiction recall 1.00, no false positives. That number is the WHOLE verifier over its 43 records, the NLI and the code checks together, and not the NLI accuracy of the calibration, which is measured over 70 NLI cases. The 30 text cases of that set are the tuning set of the sweep of [ADR-007](docs/decisions/ADR-007-nli-verification.md), so this is a measure over the data the thresholds were chosen on, and not a generalization to unseen data: the held out set of the verifier is a different set, declared with the role `held_out` ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md), [ADR-059](docs/decisions/ADR-059-the-held-out-set-is-read-by-two-blind-machines-and-adjudicated.md)).
- On the same 48 held-out claims, the OpenAI verifier matched the adjudicated label in 43 cases (89.6%) and the DeBERTa baseline in 24 (50.0%). OpenAI incorrectly marked two claims as supported and one as contradicted. These scores measure claim verification. Agent answer quality is evaluated separately. [OpenAI predictions](data/eval/report_openai_verifier.json) · [Baseline results](data/eval/report_heldout.json).
- On the 17 development policy questions, the baseline rerun resolved 9, the first candidate run resolved 12 and the repeat resolved 14. Three of four additional phrasings were resolved. [Answers and judgments](data/eval/reports/policy-resolution-comparison.json).
- One B case failed in one run because the model wrote a malformed ReAct step; the harness now skips such steps instead of dropping the case.
- Thirty cases show a trend, not statistical significance. They are the cases of `data/eval/eval_cases.jsonl`, a tuning set of this repository, so the correctness of the three variants is a measure of their fit and not a generalization to unseen data ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md)). The run cost about US$ 0.59 at list price.

The full report is in [`data/eval/report_online.md`](data/eval/report_online.md); the offline report, with the scripted model, is in [`data/eval/report_offline.md`](data/eval/report_offline.md).

[`docs/evaluation.md`](docs/evaluation.md) says what each number above is allowed to claim: the split role of the dataset it was measured over, the manifest that pins it, the contamination policy, the calibration pin, and the held out set with the number over it and the three counts of its blind reading.

## Tests and gate

`bash scripts/gate.sh` runs `ruff check` and `pytest -q` with `LEDGERLENS_OFFLINE=1`. Prepare the local Supabase database and recordings using the [quickstart](#offline-no-keys). Run the gate in the same shell.

```bash
bash scripts/gate.sh
```

CI prepares its own PostgreSQL test database. The replay checks verify the original recording bytes and the PostgreSQL ledger generation. The tests also cover the SQL guard, the calculator, the tools, the verifier and escalation, both integrators with deterministic scripts, the simulator and the evaluation. [Python CI configuration](.github/workflows/gate.yml) · [Archiving and restoring ledger files](docs/ledger-archives.md).

## Layout

```text
ledgerlens/   package: config, schemas, prompts, chains, tools, memory, agents, verify, observability, eval, sim
app/          Streamlit demo portal (LedgerLens Pay) with the Help assistant
scripts/      gate, build_index, fetch_public_data, record_fixtures
data/         policies, fixtures, prebuilt FAISS index, sample, evaluation sets and reports
tests/        pytest suites mirroring the package
docs/         architecture, tools, contracts, the roadmap and decisions (ADRs)
```

## Limitations

- The exchange rate is an ECB reference, not the rate the acquirer applied. The agent says so.
- The source orders are real but old, with shifted dates. Chargebacks, settlements, fees and markups are simulated and marked in the `origin` column.
- Thirty evaluation cases show a trend, not statistical significance.
- The FastEmbed benchmark measures recall on the hard questions with and without query rewriting ([ADR-006](docs/decisions/ADR-006-embeddings-and-index.md)).
- The NLI model often marks true sentences as not enough evidence, so many real answers still go to human review. Numbers, rates and exchange-rate dates are checked by code.
- The answer is produced by an AI agent, and a person reviews the cases that need review.
- The model of each task of a run is chosen by the task, and the claim that this costs less for the same answer is a hypothesis until the paired comparison of the evaluation measures it. The studio of specialist agents is experimental and becomes the default only if that comparison measures a gain ([ADR-P007](docs/design/adrs/ADR-P007-no-multiagent-by-default.md)).
- The agent only recommends. It does not move money or change records.
- The live mode never writes the key to a file, a log or a trace and drops it when the credential ends, but no runtime can promise that no copy of the text of the key survives in the memory of the interpreter or in a swap of the operating system.
- A live run is paid for by the visitor: the provider of the visitor may charge the visitor for the calls of the run.

## License

MIT, see [`LICENSE`](LICENSE). Data sources keep their own licenses (see [`NOTICE`](NOTICE)).
