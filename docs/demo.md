# Demo recording

[Open the demo on Hugging Face](https://huggingface.co/spaces/erikunha/ledgerlens) and select **Use this question**, then **Send**. The scripted refund case works without an API key.

The [workspace guide](frontend.md) describes the guided demo, its OpenAI mode and the published recordings.

## Run the current demo locally

From the checkout root, with Docker running, run:

```bash
bash scripts/run_local.sh
```

Open the printed portal URL. The launcher installs the locked Python dependencies, starts local Supabase PostgreSQL, and loads the ledger, policies and recordings. **Investigations** accepts a payment question. **Explore data** shows the underlying payments. **Recordings** replays stored events. **Case simulator** uses the local API to create a branch of the ledger.

Choose **EN** in the header and open **Case review**. The default case (EC-11) starts running at once, and choosing another case runs it. Follow the case through the supervisor, investigation, audit and human decision. The [workspace guide](frontend.md#review-a-local-langgraph-investigation) covers decisions and recovery.

Use `bash scripts/run_local.sh --check` to start the services, check both HTTP endpoints, and stop the application processes. Use `bash scripts/run_local.sh --help` for port options. Ctrl+C stops the foreground demo. Its database keeps your local history between runs.

## Choose your database and tracing

Both profiles run the portal on your machine and start with scripted answers. To use your own account for a supported case, select **Investigations**, then **Use my OpenAI key**. Review the limits and price before connecting. **Send to OpenAI** starts a billable request. To disable this option, set `LEDGERLENS_OFFLINE=1`. Database preparation and CLI investigations always use the scripted demo in these launchers.
Run the commands from the repository root with [uv](https://docs.astral.sh/uv/getting-started/installation/).
The three files are optional when the corresponding values are in the process environment.

| File | Scope | Settings |
| --- | --- | --- |
| `.env` | Both profiles | The launcher reads `LEDGERLENS_DEMO_PORT`, `LEDGERLENS_DEMO_API_PORT` and `LEDGERLENS_OFFLINE`. |
| `.env.dev` | Local Supabase in Docker | [Local template](../examples/dev.env.example), including the database port. |
| `.env.prod` | Your dedicated hosted Supabase project | [Hosted template](../examples/prod.env.example), including optional LangSmith tracing. |

The selected file overrides shared settings. Explicit process variables take precedence for allowed names.
Values are literal. The launcher ignores provider credentials in the common file and in dev.
Keep all three files private. Copy a template only if you do not already have that file.

### Local database

Install Docker and the [Supabase CLI](https://supabase.com/docs/guides/local-development/cli/getting-started).
Use the local profile for the review workbench, which requires loopback database connections.

```bash
cp -n examples/dev.env.example .env.dev
uv run --locked --extra app --extra api python -m scripts.provider_env dev --check
uv run --locked --extra app --extra api python -m scripts.provider_env dev
```

### Your hosted Supabase and LangSmith

1. Create a **new dedicated project** in [Supabase](https://supabase.com/dashboard). Check the price before creating it. The setup creates roles, extensions, tables and synthetic data. Keep personal and business data in other projects.
2. Run `cp -n examples/prod.env.example .env.prod` and open the copy locally. Set `LEDGERLENS_SUPABASE_PROJECT_REF` to the project reference.
3. In **Connect**, copy the [direct or session pooler URI](https://supabase.com/docs/guides/database/connecting-to-postgres). Use port 5432 and the postgres database. Set `LEDGERLENS_DATABASE_URL` to that URI with your URL-encoded database password. Append `?sslmode=verify-full&sslrootcert=%2Fabsolute%2Fpath%2Fto%2Fprod-ca.crt` using the encoded absolute path to your project's CA certificate. Use `sslrootcert=system` only if the system trusts the issuer. Use the session pooler on IPv4-only networks.
4. For tracing, set `LEDGERLENS_TRACE_PROJECT` to a project name such as `my-ledgerlens` and `LEDGERLENS_TRACE_KEY` to a [Tracing Only key](https://docs.langchain.com/langsmith/create-account-api-key#tracing-keys) for one US LangSmith workspace. Use letters, digits, dots, underscores and hyphens, starting with a letter or digit. To disable tracing, leave both fields blank in `.env.prod` and unset both variables in the shell.
5. Prepare the database, check the imported sample and a stored replay, then launch the portal.

```bash
uv run --locked --extra app --extra api python -m scripts.provider_env prod --prepare
uv run --locked --extra app --extra api python -m scripts.provider_env prod --check
uv run --locked --extra app --extra api python -m scripts.provider_env prod
```

Preparation can resume on the same project with the same migrations. A different migration set needs a fresh project.
If the check fails, confirm the selected project, certificate and completed preparation. The portal and simulator API listen on loopback.
Use Ctrl+C to stop them. The hosted database retains its data.

With tracing enabled, each explicit check submits one synthetic run and prints its ID when LangSmith accepts it.
Open **Tracing** in the selected workspace and find `ledgerlens-public-demo-check` with that ID to confirm storage.
In **Investigations**, select **Use this question** and **Send**. Look for the BRL 17.48 difference on TX-2048
and a `ledgerlens-public-demo` trace. It contains timing, success and counts of spans and tool calls.
On the public **Case review** page, opening a fresh case, resuming it or confirming a decision can produce
a `ledgerlens-public-review` trace. The metadata contains `duration_ms`, `event_count`, `succeeded` and
`waiting_for_review`. Success means the operation returned, even if a reviewer still needs to act.
The event count covers only the current operation. Changing language or opening a confirmation dialog
does not execute the case again. When LangSmith accepts the submission, the server prints a random
run ID. Find that ID in the project's tracing dashboard to verify storage.

Questions, responses, edits, customer identifiers, SQL, error messages and keys stay out of both payloads.
Investigations and reviews share one limit of one attempt per minute and 50 per UTC day per process. Restarting resets the counter.
Check provider usage separately. These limits do not enforce a billing cap.

### Hosted demo

The [Space](https://huggingface.co/spaces/erikunha/ledgerlens) uses a dedicated Supabase project through the [session pooler](https://supabase.com/docs/guides/database/connecting-to-postgres).
Investigations run SQL on the hosted database. The simulator stores each branch under its visitor session.
Recordings come from the same database. A browser session must retain its cookie to reopen an active branch.

A deployment needs outbound access to the session pooler on port 5432. Check this from the running host.
After preparing a dedicated project, apply [the runtime grants](../scripts/space_access.sql) once as the owner.
Enable login for `ledgerlens_space` with a unique password in a secure administration session.
Keep the owner connection out of the web service. Set these values in the Space settings.

| Setting | Purpose |
| --- | --- |
| `LEDGERLENS_SUPABASE_PROJECT_REF` | The public demo's project reference. |
| `LEDGERLENS_DATABASE_URL` (secret) | Session pooler URI for `ledgerlens_space.<project-ref>` on port 5432, database `postgres`, with `sslmode=verify-full` and `sslrootcert=/etc/ssl/certs/ledgerlens-supabase.crt`. |
| `LEDGERLENS_OFFLINE` | `0` on the Space, so a visitor can connect their own OpenAI key. The container image defaults to `1`. |
| `LEDGERLENS_TRACE_PROJECT` and `LEDGERLENS_TRACE_KEY` (secret key) | Optional operational tracing as described above. |

To enable **Case review**, prepare the [checkpoint tables and synthetic sources](multiagent-investigations.md#set-up-postgresql)
as the database owner. For the single server process, grant the existing roles after creating `ledgerlens_space`.

```sql
GRANT ledgerlens_policy_reader, ledgerlens_ledger_reader, ledgerlens_supervisor, ledgerlens_auditor
    TO ledgerlens_space;
```

Pass `LEDGERLENS_PUBLIC_REVIEW=1` to the portal process through the host's environment allowlist.
Open **Case review**. EC-11 pauses for a decision and EC-01 completes automatically. Open a second
session to check that the first session's decision stays private. To disable review, unset the flag
and restart the portal. Revoke the four roles from the server login when retiring the feature.

The [startup check](../scripts/check_space_database.py) validates the endpoint, role, recording access and [sample digest](../data/ledger.ref.json).
A failed check stops startup. See [the deployment boundaries](decisions/ADR-112-demo-providers.md).

## Recorded walkthrough

The video shows the interface used for the recording. The current guided demo opens with an editable refund question.

- Date of the run: 2026-11-11.
- Mode: online (`LEDGERLENS_OFFLINE=0`). Model `gpt-4.1-mini` (`LEDGERLENS_MODEL`), live exchange rates from Frankfurter, real NLI in the verifier.
- File: [`ledgerlens_demo.mp4`](img/ledgerlens_demo.mp4), 28 s, 3024x1890, 30 fps, H.264, no audio. sha256 `9a891e787bc7b35baf10ac33a84c654e3be47d415f04ae812a0cd7292773a574`.

## Read the evidence for a recorded run

With the demo API running locally, request the graph for the published synthetic run `replay-s01`:

```sh
curl 'http://127.0.0.1:8011/evidence/replay-s01?account=C-0412'
```

The response includes the graph nodes, edges and the number of evidence items filtered by account. The
`account` parameter must match the account recorded for the run. An unknown run or a mismatched account
returns HTTP 404. This endpoint reads the public replay fixtures in `data/eval/replay`. Live runs and
visitor branches use separate storage. A policy node carries the corpus digest recorded in the matching
published graph artifact. An empty digest means the recording has no verifiable digest.

## What the video shows

1. LedgerLens Pay open, signed in as Mariana Albuquerque Costa (customer C-0412, simulated data), with the Help panel on the right.
2. The suggested question "Why was the BRL refund for TX-2048 lower than the EUR payment?" filled into the Help box, then sent.
3. The agent trace growing live while the agent works: `chain · triage`, `chain · agent`, each `llm · gpt-4.1-mini` call with its latency and token count, and each tool call (`tool · query_ledger`, `tool · search_policies`, `tool · get_reference_fx`, `tool · calculate`) with the SQL it generated.
4. The one-line summary: "Checked 7 sources in 17.4 s, 30109 tokens: 2 claims supported, 2 contradicted, 2 without evidence; goes to human review".
5. The answer, with the citations of the sources it used: `[sql:2]`, `[fx:2026-10-20:EUR-BRL]`, `[calc:2]` and the policy ids.
6. On the statement, the lines the assistant read, marked "read by assistant".

## The numbers on screen

The refund of TX-2048 was processed on 2026-10-20. The ECB market reference rate for EUR to BRL on that date was 5.6339, so the refunded 100.00 EUR would convert to 563.39 BRL, while the payout was 549.31 BRL. The answer names the policy behind the gap: a cross-currency refund converts at the rate of the refund date, so the gap between the market reference and the payout is the applied markup and the rate difference.

## How it was recorded

The Mac screen was recorded with OpenScreen 2.2.2, capturing the "LedgerLens Pay" window (browser window, 1512x945 points on a Retina display, so 3024x1890 pixels). The clicks are real: a Playwright script opened the portal, waited for the page, clicked the suggested question, waited for the box to be filled and clicked "Send". The question box is a form with a submit button, so the agent receives typed text and not a preset answer.

The raw recording is not in this repository. The file here is the master cut to its first 28 seconds and re-encoded, so it fits in git without losing resolution:

```bash
ffmpeg -ss 0 -t 28 -i master.mp4 -vf scale=3024:1890 -r 30 -c:v libx264 -crf 21 -preset slow -pix_fmt yuv420p -an ledgerlens_demo.mp4
```

**The audio track.** The OpenScreen export always attaches an AAC track, even when the capture has no audio at all, and that track is digital silence (every sample zero, -91 dB). The `-an` above removes it, so the file in this repository has no audio track. The raw capture has none either: `record` was called without `--mic` and without `--system-audio`.

## The output is probabilistic

The same question on another run can take a different path, call a different set of tools and land on a different set of verdicts. What does not change is the discipline: every claim in the answer gets a verdict, the numbers are checked against the cited evidence by code instead of by the model, and a case that cannot be settled goes to human review.

## No secrets

No key, no authentication header and no real personal data appear in the video. The customer name comes from the simulated sample the project generates.
