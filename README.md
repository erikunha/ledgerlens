# LedgerLens

[![gate](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml/badge.svg)](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-green)
![LangChain](https://img.shields.io/badge/LangChain-1.4-green)
![runs offline](https://img.shields.io/badge/offline-no%20keys-lightgrey)
[![license MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

**English** · [Brazilian Portuguese](README.pt-BR.md) · [Open the portal](https://erikunha-ledgerlens.hf.space/) · [Hugging Face Space](https://huggingface.co/spaces/erikunha/ledgerlens) · [Documentation](docs/README.md)

**Why did a BRL 566.79 payment result in a BRL 549.31 refund?** LedgerLens investigates payment disputes with LangChain, checks each claim against evidence and uses LangGraph to bring uncertain findings to a human reviewer. The tools read the ledger and policies. Code calculates amounts with `Decimal`.

## Try the same refund with different evidence

Use the sample data without signing in or supplying an API key. Choose **EN** or **PT** in the header.

1. In [Investigations](https://erikunha-ledgerlens.hf.space/?view=investigations), select **Use this question** for TX-2048 and **Send**. With the reference rate available, the scripted answer explains the BRL 17.48 gap as BRL 3.40 in currency movement and BRL 14.08 in markup.
2. In [Case review](https://erikunha-ledgerlens.hf.space/?view=review-cases&caso=EC-11), follow the investigator and auditor through EC-11. In this scenario the ECB reference rate is unavailable. The ledger proves the BRL 17.48 difference, but the split remains open.
3. Select **Approve verified findings** to read the proposed answer. Go back without saving or confirm the decision. The decision applies only to the sample case.

Use [Explore data](https://erikunha-ledgerlens.hf.space/?view=explore-data) to find the events and [Recordings](https://erikunha-ledgerlens.hf.space/?view=recordings) to inspect the evidence for each claim. Change a rate on a private copy in [Case simulator](https://erikunha-ledgerlens.hf.space/?view=case-simulator). [Project details](https://erikunha-ledgerlens.hf.space/?view=project-details) brings together the architecture, evaluations, proofs and source code.

![Investigations showing the TX-2048 question and sample statement](docs/img/streamlit_hero.png)

<details>
<summary>View the Brazilian Portuguese interface</summary>

![Investigations in Brazilian Portuguese](docs/img/streamlit_hero.pt-BR.png)

</details>

## Run locally

With Docker running, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and the [Supabase CLI](https://supabase.com/docs/guides/local-development/cli/getting-started). From the root of your checkout, run:

```bash
bash scripts/run_local.sh
```

The launcher prepares local Supabase PostgreSQL, applies migrations, loads the sample data and starts the Streamlit portal and API. The first run downloads dependencies and container images. Open the address printed in the terminal.

| Local service | Default address |
| --- | --- |
| Portal | http://127.0.0.1:55524 |
| API | http://127.0.0.1:8011/openapi.json |
| PostgreSQL | `127.0.0.1:55622` |

Press `Ctrl+C` to stop the portal and API. The database stays available. To check startup and exit, run `bash scripts/run_local.sh --check`.

Answers start in demo mode. To disable the optional OpenAI connection, run `LEDGERLENS_OFFLINE=1 bash scripts/run_local.sh`. To use your own hosted Supabase database or send metrics to LangSmith, follow the [profile guide](docs/demo.md#choose-your-database-and-tracing). The `dev` profile includes local case review. The `prod` profile uses a hosted database and runs five pages on your machine. Review on a hosted server requires [separate configuration](docs/demo.md#hosted-demo).

For development, install the locked test dependencies and check the bundled case profile:

```bash
uv sync --locked --extra dev --extra api --extra app
.venv/bin/python -m pytest -q tests/multiagent/test_profile.py
```

See [multiagent investigations](docs/multiagent-investigations.md) for CLI commands, human review and PostgreSQL permissions.

## Why an agent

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

## Architecture

| Workflow | What happens | Code and guide |
| --- | --- | --- |
| Investigations | The LangChain agent plans the investigation, calls tools and verifies claims before answering. | [Integrator](ledgerlens/agents/integrator.py) · [Tools](docs/tools.md) |
| Case review | A LangGraph supervisor records a proposal. An independent auditor checks the sources. If a decision is needed, the workflow pauses and resumes from state saved in PostgreSQL. | [Implementation](ledgerlens/multiagent/) · [Multiagent guide](docs/multiagent-investigations.md) |
| Case simulator | The API applies changes to a private copy. A preview is valid only for the inputs and revision that produced it. | [API](docs/api/sandbox.md) · [Portal](docs/frontend.md) |

The [orchestration experiment](docs/orchestration/comparison.md) compares the classic investigator with a team of specialists. Both variants got 22 of 31 cases right in one run per case. The experiment evaluates an alternative to the classic integrator. LangGraph case review follows its [own workflow](docs/multiagent-investigations.md).

The diagram below covers the classic investigation and standalone question routing.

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

Use this manual setup for development and testing with the Supabase CLI on port 55522. The [demo launcher](#run-locally) prepares its own database on port 55622.

### Offline, no keys

Install Python 3.12, uv, Docker and the Supabase CLI. Run these commands from the repository root. [uv](https://docs.astral.sh/uv/) · [Supabase local development](https://supabase.com/docs/guides/local-development).

```bash
uv sync --locked --extra dev --extra app --extra api --extra comparison --extra deployment
supabase start
supabase migration up --local
export LEDGERLENS_OFFLINE=1
export LEDGERLENS_DATABASE_URL='postgresql://postgres@127.0.0.1:55522/postgres'
export PGPASSWORD=postgres
uv run python -m ledgerlens.multiagent.runtime_db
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

### Streamlit workspace

To start the services separately, follow the [API connection guide](docs/frontend.md#connect-the-api). This setup uses ports 8501 and 8010. For local case review use `bash scripts/run_local.sh`.

In **Investigations**, enable **Show the agent trace** to inspect sources and claim checks. The trace is off by default. The [28-second recording](docs/img/ledgerlens_demo.mp4) shows a real-model run in an earlier interface. The [demo guide](docs/demo.md) explains the result.

### Live runs with your own key

The key is optional and applies to **Investigations**. **Case review** continues to use scripted cases.

1. Select **Use my OpenAI key**. Read the privacy notice, prices and limits before giving consent.
2. Select **Connect key** and check the connection status. **Send to OpenAI** starts a potentially billable run.
3. **Switch to demo** keeps the connection available. **Forget key** revokes the session credential.

Streamlit forwards the key to the API. The API keeps it in session memory and returns a temporary handle. The key stays out of the database, logs and traces. Reloading starts a new session. Without activity or a heartbeat, the old key expires within five minutes. The maximum lifetime is one hour. Dropping a credential cannot guarantee erasure of every copy in memory.

The server routes each task to a model. Cancelling a run prevents future calls. A call already in progress may still incur charges. See [setup and limits](docs/frontend.md#use-your-own-openai-key), [model routing](docs/routing.md) and [credential expiry](docs/decisions/ADR-107-a-reload-of-the-page-drops-the-key-of-the-old-page.md).

## Results

Online evaluation: 30 cases, three runs of each variant, `gpt-4.1-mini` at temperature 0. Mean [min, max] over the three runs.

| Variant | Correctness | Groundedness | Tool trajectory (equivalent, unordered) | Explanation (LLM judge) | Sent to human review (of 30) |
|---|---|---|---|---|---|
| A: chain with no tools | 0.17 [0.17, 0.17] | 0.00 | 0.00 | 0.70 [0.69, 0.72] | 30.0 |
| B: ReAct agent | 0.55 [0.51, 0.58] | 0.00 | 0.68 [0.60, 0.73] | 0.83 [0.80, 0.87] | 29.0 [28, 30] |
| C: full agent with verifier | 0.82 [0.79, 0.85] | 0.74 [0.71, 0.76] | 0.73 [0.73, 0.73] | 0.79 [0.77, 0.81] | 9.3 [8, 10] |

- The full agent (C) gets the facts right far more often than the tool-free chain (A) and the ReAct agent (B), and it is the only variant whose answers are grounded in cited evidence.
- Out of 30 cases, A sent all 30 to review. B averaged 29 and C averaged 9.3.
- C's tool trajectory reaches 0.73 with the declared equivalence (reading one record by id with `query_ledger` or `get_ledger_record`), short of the 0.80 target.
- On its 43-case verification set (`data/eval/verification_set.jsonl`) the verifier gets every verdict right: contradiction recall 1.00, no false positives. That number is the WHOLE verifier over its 43 records, the NLI and the code checks together, and not the NLI accuracy of the calibration, which is measured over 70 NLI cases. The 30 text cases of that set are the tuning set of the sweep of [ADR-007](docs/decisions/ADR-007-nli-verification.md), so this is a measure over the data the thresholds were chosen on, and not a generalization to unseen data: the held out set of the verifier is a different set, declared with the role `held_out` ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md), [ADR-059](docs/decisions/ADR-059-the-held-out-set-is-read-by-two-blind-machines-and-adjudicated.md)).
- On the same 48 held-out claims, the OpenAI verifier matched the adjudicated label in 43 cases (89.6%) and the DeBERTa baseline in 24 (50.0%). OpenAI incorrectly marked two claims as supported and one as contradicted. These scores measure claim verification. Agent answer quality is evaluated separately. [OpenAI predictions](data/eval/report_openai_verifier.json) · [Baseline results](data/eval/report_heldout.json).
- On the 17 development policy questions, the baseline rerun resolved 9, the first candidate run resolved 12 and the repeat resolved 14. Three of four additional phrasings were resolved. [Answers and judgments](data/eval/reports/policy-resolution-comparison.json).
- One B case failed in one run because the model wrote a malformed ReAct step; the harness now skips such steps instead of dropping the case.
- Thirty cases show a trend, not statistical significance. They are the cases of `data/eval/eval_cases.jsonl`, a tuning set of this repository, so the correctness of the three variants is a measure of their fit and not a generalization to unseen data ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md)). The run cost about US$ 0.59 at list price.

The full report is in [`data/eval/report_online.md`](data/eval/report_online.md); the offline report, with the scripted model, is in [`data/eval/report_offline.md`](data/eval/report_offline.md).

[`docs/evaluation.md`](docs/evaluation.md) says what each number above is allowed to claim: the split role of the dataset it was measured over, the manifest that pins it, the contamination policy, the calibration pin, and the held out set with the number over it and the three counts of its blind reading.

## Tests and gate

Prepare the [local development environment](#offline-no-keys) and use a disposable test database. The [CI workflow](.github/workflows/gate.yml) lists the databases and environment variables for the full suite.

```bash
bash scripts/gate.sh
bash scripts/gate_web.sh
```

The first command runs Ruff, offline tests and checks on published data. The second checks Streamlit rendering, interactions and the artifacts available in the portal.

## Layout

- [Portal](app/) and [Python services](ledgerlens/), including the [review agents](ledgerlens/multiagent/).
- [Migrations](supabase/migrations/), [data and evaluations](data/) and [published recordings](site/).
- [Scripts](scripts/), [tests](tests/) and [documentation](docs/README.md).

## Limitations

- The exchange rate is an ECB reference, not the rate the acquirer applied. The agent says so.
- The source orders are real but old, with shifted dates. Chargebacks, settlements, fees and markups are simulated and marked in the `origin` column.
- Thirty evaluation cases show a trend, not statistical significance.
- The FastEmbed benchmark measures recall on the hard questions with and without query rewriting ([ADR-006](docs/decisions/ADR-006-embeddings-and-index.md)).
- The NLI model often marks true sentences as not enough evidence, so many real answers still go to human review. Numbers, rates and exchange-rate dates are checked by code.
- The answer is produced by an AI agent, and a person reviews the cases that need review.
- The agent recommends actions. Case review records a decision and the simulator changes only a copy of the data. Neither moves money.

## License

MIT, see [`LICENSE`](LICENSE). Data sources keep their own licenses (see [`NOTICE`](NOTICE)).
