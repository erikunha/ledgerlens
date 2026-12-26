# Multiagent payment investigations

The investigator reads the account's synthetic ledger, and the auditor reopens the cited sources. The supervisor publishes a verified explanation or pauses for human review. A published exchange-rate breakdown cites the reference rate used in the calculation, including its currency pair, date and source. The Portuguese profile includes a refund, a comparison across merchants, and a case with a missing reference rate.

In [Investigations](architecture.md#the-demo-app), the classic agent checks claims about TX-2048 and can flag the answer for review. **Case review** runs the LangGraph supervisor. EC-01 and EC-11 ask the same question about TX-2048. EC-11 withholds the EUR to BRL reference rate for October 20, 2026, so the auditor cannot verify the exchange-rate breakdown.

The CLI and HTTP API use the same account identifiers and ledger readers. The base installation includes the investigation CLI and its Portuguese case profile. Install the `api` extra to serve HTTP requests.

## Try the local case

Run these commands from the repository root. The [local launcher](demo.md#run-the-current-demo-locally) prepares the database and runs the CLI with a synthetic reviewer identity. The scripted case requires no signup or provider key. Use a fresh thread name for another run.

```bash
bash scripts/run_local.sh investigate start --case EC-11 --thread refund-review
bash scripts/run_local.sh investigate inspect --thread refund-review --format json
```

The ledger confirms the debit and refund. The missing rate sends the proposal to a reviewer. Use the same `--thread` and database port to inspect or decide this run. To approve the verified findings, substitute the values from `inspect` for `ID` and `REVISION`.

```bash
bash scripts/run_local.sh investigate review --thread refund-review --interrupt ID --revision REVISION --decision approve
```

The CLI addresses one thread at a time. The [queue simulator](queue.md) models workloads separately.

For the [portal walkthrough](frontend.md#review-a-local-langgraph-investigation), run `bash scripts/run_local.sh` and open **Case review** at the printed address. The link `/?view=review-cases&caso=EC-11` selects a case. The portal creates its own conversation and keeps the thread in session state. Reloading starts a fresh run.

## Set up PostgreSQL

The local Supabase project is `ledgerlens-public`. Its API uses port 55521, PostgreSQL uses 55522 and Studio uses 55523. Start it from this checkout with `supabase start`. For a hosted deployment, use a dedicated Supabase project and credentials from that project. [Supabase CLI configuration](https://supabase.com/docs/guides/local-development/cli/config).

Use a local or hosted Supabase PostgreSQL database. `ledgerlens_ledger.snapshots` contains records keyed by profile and account. `ledgerlens_policy.chunks` contains the 35 policy excerpts and their 64-dimensional vectors. `ledgerlens_runtime` holds LangGraph checkpoints, investigations, review decisions, progress, and A2A tasks. The chat history stores messages and summaries by session in `ledgerlens_chat`. Keep these schemas outside the Supabase Data API.

Use Python 3.12 in the root of this checkout. Set `LEDGERLENS_DATABASE_URL` to the database owner's PostgreSQL URI for provisioning. Apply the project migrations and prepare the `PostgresSaver` tables.

```sh
uv sync --locked --extra dev
psql "$LEDGERLENS_DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f supabase/migrations/20261212000100_ledgerlens_policies.sql \
  -f supabase/migrations/20261213000100_ledgerlens_runtime.sql \
  -f supabase/migrations/20261213000200_ledgerlens_ledger.sql \
  -f supabase/migrations/20261213000300_ledgerlens_chat.sql \
  -f supabase/migrations/20261213000400_ledgerlens_legacy_archives.sql
.venv/bin/python -m ledgerlens.multiagent.runtime_db
```

At runtime, set `LEDGERLENS_DATABASE_URL` to the process's PostgreSQL login. Grant `ledgerlens_ledger_reader` to the supervisor and auditor. The supervisor uses `ledgerlens_supervisor`, and the auditor uses `ledgerlens_auditor`. For a separate auditor login, set `LEDGERLENS_AUDIT_DATABASE_URL`. If both processes share a login, grant it both operational roles. The policy reader uses `SUPABASE_DB_URL` if set and the operational URL otherwise. Grant `ledgerlens_policy_reader` to whichever login reads the collection. Policy connections verify TLS outside loopback. [Supabase database connections](https://supabase.com/docs/guides/database/connecting-to-postgres).

The ledger and policy readers allow five seconds per PostgreSQL connection attempt. On a local Supabase instance, include `connect_timeout=30` in the connection URI if Docker needs more time. The local setting applies when every destination address is on loopback. PostgreSQL enforces a minimum of two seconds per host. [PostgreSQL connection parameters](https://www.postgresql.org/docs/17/libpq-connect.html#LIBPQ-PARAMKEYWORDS).

## Run an investigation

Keep the Supabase database running. `LEDGERLENS_OFFLINE=1` runs the investigator deterministically. The tools read from the configured PostgreSQL database.

```sh
export LEDGERLENS_OFFLINE=1 LANGSMITH_TRACING=false
uv run --frozen ledgerlens-investigate start --thread refund --case EC-01
uv run --frozen ledgerlens-investigate start --thread two-merchants --case EC-05 --demo-account C-0205 --strategy plan-execute
uv run --frozen ledgerlens-investigate start --thread missing-rate --case EC-11
uv run --frozen ledgerlens-investigate inspect --thread missing-rate --format json
```

The terminal streams one JSON record per event. The final record contains the published result or a pending proposal. Use `--question` in place of `--case` to investigate a new question. A new process can resume the same thread with the same principal, account and database. The default CLI identity is the synthetic reviewer `offline-demo`. With `--live`, the CLI uses the operating system account and the operator's `LEDGERLENS_REVIEW_ACCOUNT` and `LEDGERLENS_REVIEW_ROLE`. Live starts and decisions also require `OPENAI_API_KEY` and `LEDGERLENS_REVIEW_MODEL`. Use the standalone CLI for this mode with offline mode disabled.

For a waiting thread, copy its `interrupt_id` and `revision` from `inspect`. Replace `ID` and `1` below with those values. The default demo account is `C-0412`. For another account, repeat `--demo-account` on each command. A reviewer may approve the verified portion, reject the proposal or edit its text. An edit goes back to the auditor and opens a new revision. A missing source continues to block a full release after approval.

```sh
uv run --frozen ledgerlens-investigate review --thread missing-rate --interrupt ID --revision 1 --decision approve
uv run --frozen ledgerlens-investigate events --thread missing-rate --after 2
```

## Authority and state

```mermaid
flowchart TD
    Q["Authenticated request"] --> I["Investigator tool"]
    I --> D["Supervisor freezes proposal"]
    D --> A["A2A task to independent auditor"]
    A --> V{"Consensus and review policy"}
    V -->|Verified and no review pending| P["Publish verified answer"]
    V -->|Needs review or edited proposal| H["Persist and pause for an authorized review"]
    H -->|Edit| D
    H -->|Approve| R["Return verified portion"]
    H -->|Reject| X["Close without answer"]
```

ReAct chooses its next read after seeing the previous result. Plan-and-Execute checks dependencies and runs the selected plan. Both have a ceiling of eight tool calls by default. The calculator returns decimal amounts. The workbench reads a snapshot for the principal's account and exposes six read tools. Each investigator receives an explicit subset.

The supervisor sends the question, claims, citation IDs, proposed answer, revision and source version in an A2A 0.3.0 data part. The auditor reads the ledger and cited policies in its own session. It checks amounts, units, question coverage and refund promises. An investigator vote has weight one and an auditor vote has weight two. Missing evidence, a stale revision or an unavailable auditor blocks automatic release. The service accepts one writer per thread and records decision receipts for retries. Another principal receives the same response for an unknown thread and a foreign one.

For a standalone policy question, the investigator checks that the retrieved sections cover the requested subject and its qualifiers. The auditor makes the same check against the cited sections it reopens.

A dated status requires a complete calendar day, including the year, and a ledger event that establishes the status as of that day. When a status or refund question specifies a date without a day or year, the proposal asks for the complete date.

A refund difference requested on a specific day or in a specific currency requires a calculation grounded in the refund's recorded payout day and unit. When the ledger cannot verify those qualifiers, the proposal lists the missing information and leaves out the mismatched refund facts. Approved partial answers also exclude any policy or refund claims the auditor flagged as out of scope.

A breakdown of the exchange-rate impact must cite the reference quote used in the calculation. The citation includes the rate, currency pair, date and provider. If that claim is missing, the auditor withholds the breakdown. A reviewer can still approve other independently verified facts.

## Evaluation

```sh
uv sync --locked --extra dev --extra comparison
.venv/bin/python -m ledgerlens.multiagent.evaluation --output evaluation.json
.venv/bin/python -m pytest -q tests/multiagent
```

The `public_outcomes` field counts what the service delivered. It checks published claims against their sources and checks that each evidence excerpt matches the claims that cite it. During a pause, the evaluator checks the reviewer's interrupt and pending reason. It reads the same investigation as a reader and checks that only the run ID, status and revision are visible. Separate decisions on the same scenario exercise partial approval and rejection. The historical LangSmith replay contains the three scores for the proposal, tool steps and trajectory.

The paired experiment exercises six synthetic scenarios using the configured PostgreSQL database. It scores the investigator's answer, the tool steps and the supervisor's trajectory separately. A source-backed answer with a missing delegation fails the trajectory check. The comparison runs an equivalent auditor with the OpenAI Agents SDK. Both frameworks can run with deterministic model inputs. Use `LEDGERLENS_TEST_DATABASE_URL` for tests that create isolated PostgreSQL databases and `LEDGERLENS_TEST_PGVECTOR_DSN` for the disposable loopback database used by the policy and seed tests.

For an optional evaluation upload, use a LangSmith key scoped to this deployment's workspace. Set `LANGSMITH_PROJECT` to its tracing project, for example `ledgerlens-public`. With a key that covers several workspaces, set `LANGSMITH_WORKSPACE_ID` as well. [LangSmith workspace configuration](https://docs.langchain.com/langsmith/trace-with-langchain).

The CLI service disables automatic tracing. [Portal telemetry](demo.md#choose-your-database-and-tracing) uses separate settings and sends only operational metrics. The evaluation upload uses the selected client and project. Run an evaluation upload outside an active parent trace, with no replicas in the tracing context. Clear `LANGSMITH_RUNS_ENDPOINTS` and `LANGCHAIN_RUNS_ENDPOINTS`. Restart the process after changing these settings so the SDK reads the new configuration.

To record the scores in LangSmith, supply both `--langsmith-dataset` and `--langsmith-project`. Start both new names with `LANGSMITH_PROJECT` followed by a hyphen, for example `ledgerlens-public-cases` and `ledgerlens-public-comparison`. A completed receipt can recheck an existing experiment by ID. Use this deployment's API key, set `LANGSMITH_WORKSPACE_ID` for a key with access to multiple workspaces, and reuse the same output file when retrying. Only one evaluator can write to that path at a time, and each saved receipt replaces the previous one atomically. The evaluator checks the dataset, runs and scores by ID before marking the experiment as registered. It can resume a failed preflight and fill in missing examples in the dataset it created. If a create request may have succeeded without returning an ID, the receipt records the phase for inspection.

## Agent Server

The `payment_investigation` graph is registered in `langgraph.json`. Install the `deployment` extra. The operator supplies `LEDGERLENS_DEPLOYMENT_TOKENS`, a JSON object mapping each subject to `token_sha256`, `account_id` and an optional `role`. The role defaults to `reader`. Set `LANGSMITH_TRACING=false` to send only traces that the application explicitly selects.

```sh
uv sync --locked --extra deployment
LEDGERLENS_DEPLOYMENT_MODE=local LEDGERLENS_OFFLINE=1 LANGSMITH_TRACING=false .venv/bin/langgraph dev --host 127.0.0.1 --no-browser --no-reload
```

Agent Server rejects a second run on an occupied thread with HTTP 409. Runs on another owned thread can proceed. A case that needs review exposes a native interrupt. The holder of the `reviewer` role resumes the same owned thread with `command.resume`, supplying `interrupt_id`, `revision`, `decision` and `text` for an edit. The `reader` role can start investigations and read its resources. The service validates the revision and writes the decision receipt to PostgreSQL.

For online Agent Server runs, the optional trace export uses `LEDGERLENS_TRACE_PROJECT`, `LANGSMITH_API_KEY` and `LEDGERLENS_DEPLOYMENT_REVISION`. It records typed stage outcomes and allowed tool names and durations. A remote auditor span records a received opinion.

### HTTP audit transport

Set `LEDGERLENS_A2A_ORIGIN` to the approved auditor origin. Use HTTPS outside numeric loopback. The supervisor loads `GET /.well-known/agent-card.json` without credentials, verifies the card and sends `message/send` to `POST /a2a`. It polls `tasks/get` for the same task. Timeouts and redirects cannot send the dossier to an alternate URL. The offline CLI uses the same task store and protocol operations in process.

- `LEDGERLENS_A2A_CLIENT_TOKENS` maps each supervisor principal to its internal A2A bearer credential. Keep these credentials separate from those of Agent Server clients.
- `LEDGERLENS_A2A_SERVER_TOKENS` maps each internal principal to its `token_sha256` and `account_id` on the auditor. Use the same account scopes as the corresponding supervisor clients.
- `ledgerlens_runtime.audit_task` stores tasks and opinions. Retrying the same message ID with the same input recovers the existing task. A worker can reclaim unfinished work after its lease expires.

See the [coordination decision](decisions/ADR-111-audited-payment-supervisor.md), [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [A2A 0.3.0](https://a2a-protocol.org/v0.3.0/specification/) and [LangSmith Agent Server](https://docs.langchain.com/langsmith/agent-server).
