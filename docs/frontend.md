# Streamlit workspace

Prepare the database, sample ledger and recording catalog using the [quickstart](../README.md#quickstart). Keep its database connection settings in the shell that starts the portal. Install the application and API dependencies with `uv sync --extra app --extra api`.

```sh
LEDGERLENS_OFFLINE=1 uv run uvicorn app.server:portal --host 127.0.0.1 --port 8501
```

Open http://localhost:8501. **Use this question** replaces the entire draft. Press Enter to add a line. Select **Send** when ready. Examples appear beside the question on wide screens and below it on narrow screens. The conversation and statement span the full workspace. The trace is optional. Use **See the recorded calculation** to inspect the featured refund and its published proof. After a scripted answer, the recording and simulator shortcuts appear only when the question matches a single case for that account. For OpenAI investigations, both shortcuts use the snapshot selected for the run, even if you edited the question. The mode indicator above the case shows whether the next answer is scripted or uses your key. Offline mode offers scripted answers and explains why OpenAI is unavailable. When live investigations are enabled, choose **Use my OpenAI key** to configure OpenAI on the same page. Configure the key and run limits in the side panel. It closes when the API accepts the key. The connected status appears in the investigation, and the current question stays editable. Press **Send to OpenAI** to submit it. **Switch to demo** returns to scripted answers. A paid run requires a published snapshot for the selected account and case. **Recordings** opens the published cases. **Project details** presents published scores, evidence and the technical implementation. Use `?view=review-cases` for **Case review** (`?view=langgraph-review` opens the same view). Other views use the lowercase page title with hyphens between words. The default is `/?view=investigations`. An unknown view opens Investigations. A link such as `/?view=recordings` opens that workspace.

| Workspace | What you can do |
| --- | --- |
| Investigations | Switch demo accounts, inspect synthetic payments and ask a scripted question. Enable the trace to see the evidence behind an answer. A search with no matching row lists the requested ID separately from records the agent found. Each scripted question starts a fresh set of evidence references within the account conversation. |
| Explore data | Browse eight record types and their events, or switch to the current demo account. The selector shows readable labels in both languages. The schema retains the SQL identifiers. The full sample uses localized display values while preserving the underlying data. |
| Project details | Read how the agent works and inspect published evaluation results, proofs and implementation. The recording selector starts with the scenario ID and catalog. The full case title appears below it. Each claim in the proof selector includes its recorded verdict. |
| Recordings | Browse scripted and real-model recordings, then inspect an answer, its evidence and recorded events. The review status and verdict counts use the selected language. A warning highlights missing evidence or a required review. When a recording marks a final answer separately, the expanded details preserve the complete response. The answer and its proof link sit above the open timeline. Select an event to view its details. Ledger reads and provenance appear side by side. The manifest spans the row below them. Playback requires no credentials. |
| Case simulator | Open `/?view=case-simulator` to load the first published case, or follow an investigation link to load that case. Choosing another case shows it immediately. Browsing uses no private branch slots. The first branch action opens a private copy, and revisiting the case restores its committed changes for the active session. The simulator opens a change that uses the selected case’s records. A refund needs a payout and an exchange operation before its rate can be adjusted. For an unpaid refund or a payment refunded in the same currency, the simulator offers a duplicate payment when a transaction exists. Reset restores the published values and the default form. Undo preserves the form for the next preview. The missing-transaction case has no ledger to edit. If a ledger lookup fails, check the account ID for the selected case and retry. If the API limits requests temporarily, wait for the time shown and retry. An expired private copy opens the published case again. An exchange rate must be positive and have at most eight decimal places. |
| Case review | Opens with the default case (EC-11) or the case named in the link already running. Choosing another case runs it, and no start button is needed. Follow the agents, compare the evidence and review the proposed answer. Before confirming a partial approval, compare the amounts with the open question. Evidence numbers follow sorted source IDs, so an unchanged set retains its numbering after approval. You can cancel before saving the decision. New investigation brings the next review to the top of the page. |
| OpenAI mode in Investigations | Connect a key with consent and investigate the selected payment using the same question field. |
| Evaluation | Inspect published evaluation results and download the underlying data. |
| Proof artifacts | Inspect and download published evidence. |
| Engineering | Inspect the implementation behind the payment investigation. |

Select **EN** or **PT** in the header. English is the default. The URL keeps the language, so a link such as `/?view=recordings&lang=pt-BR` opens in Brazilian Portuguese. Switching language preserves the active account, draft and selected project tab. Scripted answers have a translated view with the original available for inspection. Free text, raw events, stored responses and exported evidence retain their source language.

The language selector also sets the accessible names of dropdown buttons, calendar navigation and table actions. On narrow screens, long proof options wrap in the open list. The full case name appears below the selection.

Selecting a different scenario or recording catalog hides the previous answer, evidence, and download controls while the new result loads. Opening the list to search keeps the current result visible. Downloading a recording, proof, evaluation file or source module keeps the current selection and view open. For structured evaluation evidence, **Download original evidence** saves the original text. The CSV control in Explore data exports the rows on the displayed page.

The active account appears beside the account switcher. The statement spans the page below the conversation. Statement entries and all other accordions start open. Select a heading to collapse or reopen it. Large JSON records scroll within each section. Nested JSON trees have separate controls. If an investigation fails, the question stays editable. Check it and send it again.

If Investigations or Explore data cannot read the sample ledger, restore the PostgreSQL connection and select **Retry**. If a connection drops while preparing **Ask about this record**, the selected record stays open. Select the same button to prepare the question again.

## Review a local LangGraph investigation

The local review launcher adds the bilingual Case review to the same navigation bar as the five public workspaces. It uses the bundled synthetic profile and loads each investigation from local Supabase. Complete the [portal quickstart](../README.md#quickstart), provision the [investigation database](multiagent-investigations.md), export its loopback connection URL as `LEDGERLENS_DATABASE_URL` and run the launcher from the repository root.

```sh
LEDGERLENS_OFFLINE=1 PYTHONPATH=. .venv/bin/python -m streamlit run app/case_review.py \
  --server.address 127.0.0.1 --server.port 55424
```

The root opens Investigations. Open **Case review** or follow `/?view=review-cases&caso=EC-11&lang=pt-BR`. The case selected in the page header (EC-11 unless the link names another) starts running as soon as the page opens, and the agent panel shows each stage alongside the findings. Inspect the evidence, then approve verified findings, reject them or edit the text for another audit. Review the confirmation before saving. After the decision, the findings column shows the outcome: the published answer, the rejection, or the edited text under a new audit. For a partial approval, **Left open** lists what still needs checking. In EC-11, it explains why the missing ECB rate prevents a breakdown of the refund difference. If a cited source is also missing, the panel lists that issue separately. Only verified findings appear in the published answer, even after an edit. If the revision changes while you are confirming, select **Refresh status** in the same tab. If a save conflicts with another decision, select **View current revision**. Reloading the tab starts a different investigation. If a decision was saved without a receipt, resume that decision. If the evidence version changes, start a new investigation to compare findings.

The address carries only `view`, `lang` and `caso`. Choosing another case runs that case in a new conversation. Moving to another view and back keeps the conversation of the open page. Reloading the page starts a fresh run of the selected case. The local launcher requires loopback connections to both the server and database. It sets `LEDGERLENS_LOCAL_REVIEW=1` for Streamlit so Case review uses the synthetic profile while Investigations offers an optional visitor key. The public deployment uses its own review settings.

The [hosted setup](demo.md#hosted-demo) covers database grants and optional [operational traces](demo.md#your-hosted-supabase-and-langsmith). The public server exposes review only when `LEDGERLENS_PUBLIC_REVIEW=1`. Provision the [investigation database](multiagent-investigations.md) and verify the server role, profile, checkpoint schema and read/write permissions before enabling it. The hosted path requires matching database connections and the Space pooler configuration. Each visitor gets a session-specific identity. Reloading starts another session. Use synthetic data only.

## Connect the API

Start `uv run ledgerlens-demo --port 8010` in a second terminal for Case simulator and Live. Streamlit connects from its server process. Set `LEDGERLENS_API_BASE_URL` if the API listens elsewhere. Each visitor's Streamlit session holds its own API cookies. The simulator previews the changed refund before you apply it and offers Undo afterward. Live shows the route, the price of each model and the budget before you enter a key. Finish or cancel an active investigation before ending its session from either workspace. The API returns HTTP 409 (`RUN_RUNNING`) if a run is still active. Its credential and case remain available. Forgetting a key or letting it expire blocks new runs. An active run can continue using its copy. Cancellation can still incur charges for a request already in progress. The running API publishes its contract at `/openapi.json`. Reloading starts a new session without access to the previous key.

To enable Live, start both processes with `LEDGERLENS_OFFLINE=0`. The investigation starts in scripted mode. Switch to OpenAI to use your own key. Live uses deterministic retrieval and numeric checks. The visitor chooses no model: the API routes each step, with GPT-4.1 mini for the plan, the rewrite of the policy search and the check of text claims against their cited evidence and the answer, and GPT-4.1 only for the SQL ([ADR-109](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md), [ADR-110](decisions/ADR-110-the-live-route-keeps-gpt-4-1-only-for-the-sql.md)). Every call uses the visitor's key and counts toward the same run limits. The settings keep only those limits, and the run body names no model. Each investigation sent to OpenAI can incur charges.

The setup panel shows the source and verification date for each verified price. Review the limits and billing notice, then select the consent checkbox to enable the password field. The portal rejects empty and whitespace-only keys before contacting the credentials endpoint. Streamlit forwards accepted keys to the API, which returns a handle scoped to the current session. Remote API connections carrying credentials require HTTPS.

Switching views, changing languages and switching back to the demo keep the key connected. Select **Forget key** to prevent further use in new runs. With a key connected, the portal sends one signal to the API each time it renders a page. It also sends a signal every minute while the tab stays open, including in demo mode. Closing or reloading the tab stops those signals. The key expires at the earliest of three deadlines. By default these are five minutes after its last use or signal, one hour after connection, and the end of the session.

A deployment must serve Streamlit's WebSocket connection and package the published artifacts from `site/`. Run one API worker or route each visitor to the same worker throughout the session. The credential vault and live-run coordinator are process-local. Use HTTPS for visitor traffic. Run `bash scripts/gate_web.sh` to check the application and its artifacts.

### Consult the sample database

**Explore data** at `/?view=explore-data` opens the full synthetic sample. **Records** contains payments, refunds, disputes, currency conversions, settlements, customers, merchants and the projector checkpoint. **Events** shows the event history. Filter by payment or inspect the whole database. The full sample includes simulator-generated card fingerprints and the shortened hashes stored as invoice references. Browsing does not require an OpenAI key.

A payment shortcut opens **Current demo account** with the payment selected. In this scope **Ask about this record** prepares an editable investigation draft. The full database is for inspection. Live questions are sent only when the visitor submits a supported case against its account snapshot.

The investigation acknowledges short greetings and test messages, including `teste`, in either mode without calling a provider. If an investigation finishes without answer text, the chat suggests a more specific question.

In **Project details** → **Evaluation**, the paired answer summary links to the eight complete answers and their sentence-level citation judgments. The [evaluation guide](evaluation.md#paired-answer-review) explains the scoring. On the same tab, the cutoff verifier experiment shows the valid dates cleared, the required reviews retained and the paraphrases that still went to review. Its link opens the [case definitions and comparison](evaluation.md#receipt-backed-cutoff-verification).

## Reading the workspace

In **Investigations**, the account picker lists each ID before the name. **Payouts** is specific to merchant accounts. **Clear filters** resets the period, status and ID search together. Switching languages keeps the account selected.

In **Explore data**, filters appear beside the results on wide screens. **Records** and **Events** each show the matching count and page. The table toolbar opens below the page controls. The event UID column has room for the full identifier in the sample data. **No value** marks an absent field. If a filter hides every row, use **Clear filters** in the empty result.

In **Recordings**, compare the answer and calculation with the supporting records. Open an event to inspect its data. In **Case simulator**, compare the preview with the original value before applying a change. Expiration times use UTC.

In **Case review**, numbered references in **Findings by source** match the identifiers in **Sources**. Choose **Show original text** to compare the exact record. **LangGraph events** shows the sequence and revision of each step.

## Recover from a failed investigation or recording

A failed investigation keeps the question editable. The trace marks the failed step without displaying the exception text. Review the question and try again.
If a recording fails verification, select another recording or check its catalog entry. If the database is unavailable, check the PostgreSQL connection and reload the page.
