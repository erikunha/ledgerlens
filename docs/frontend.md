# Streamlit workspace

[Open the public portal](https://erikunha-ledgerlens.hf.space/) or [run it locally](demo.md#run-the-current-demo-locally). Select **EN** or **PT** in the header. The links below open the public demo in English. For your local portal, use the same query string after the printed address.

| Page | What to try |
| --- | --- |
| [Case review](https://erikunha-ledgerlens.hf.space/?view=review-cases&caso=EC-11) | Compare the proposed findings with the sources and decide what to publish. |
| [Investigations](https://erikunha-ledgerlens.hf.space/?view=investigations) | Ask about TX-2048 and follow the calculation. |
| [Explore data](https://erikunha-ledgerlens.hf.space/?view=explore-data) | Find a payment, inspect its events and draft a question about it. |
| [Recordings](https://erikunha-ledgerlens.hf.space/?view=recordings) | Replay a scripted or real-model run and download its evidence. |
| [Case simulator](https://erikunha-ledgerlens.hf.space/?view=case-simulator) | Preview a change on a private copy of a published case. |
| [Project details](https://erikunha-ledgerlens.hf.space/?view=project-details) | Open **Evaluation**, **Proofs** or **Engineering**. |

English is the default. Add `&lang=pt-BR` to open a page in Brazilian Portuguese. Switching languages keeps the current account, draft and project tab. Free text, original records and downloads retain their source language.

## Investigate a refund

1. In **Investigations**, use **Switch demo account** to select C-0412 if necessary.
2. Select **Use this question** for TX-2048. This replaces the draft. Edit the text or press Enter to add a line.
3. Turn on **Show the agent trace** to inspect the tools and evidence checks. Select **Send** for a scripted answer.
4. Compare the BRL 566.79 payment with the BRL 549.31 refund. The scripted answer attributes BRL 3.40 to the exchange rate change and BRL 14.08 to the markup.

A question matching one published case for the account gives you shortcuts to its recording and simulator. For a question about a missing payment, check the requested ID separately from the records returned. Each scripted question has its own evidence references.

## Inspect and download evidence

Select **See the recorded calculation** for TX-2048. In **Recordings**, check the scenario ID, catalog and verdict counts. Select an event in the timeline to inspect it. Compare the ledger reads with their provenance. Use **Download recorded events** and **Download recording manifest** to save the run.

Select **Open proof for this recording**. Compare each claim with its verdict and supporting evidence. Use **Download proof JSON** to save the artifact, then **Return to recording** to resume playback. These controls use published artifacts. To query the evidence graph directly, see the [local API example](demo.md#read-the-evidence-for-a-recorded-run).

In **Project details**, open **Evaluation** to inspect a case. Expand **Evidence for this case** and use **Download original evidence** when available. **Engineering** offers **Download module** for the selected source file. Downloads keep the current selection open.

## Simulate a change

1. From the refund investigation, select **Simulate a change to this case**. You can also choose a published case in **Case simulator**. Browsing uses no private branch slots.
2. Select **Adjust refund exchange rate** for a refund with a payout and an exchange operation. Enter a positive rate with up to eight decimal places.
3. Select **Preview change** and compare the proposed values with the originals. Select **Commit change** to save a valid preview on your private copy.
4. Use **Undo last change** to keep the form for another preview. **Reset to published case** restores the original values and the default form.

For an unpaid or same-currency refund, select **Simulate duplicate payment** if a transaction exists. A missing transaction leaves no ledger to edit. Return to the case in the same tab to recover committed changes. An expired copy reopens the published case. **End session** removes private copies and forgets the connected key.

## Review a local LangGraph investigation

The [local launcher](demo.md#run-the-current-demo-locally) prepares the review database and starts the portal. Open **Case review** or use `/?view=review-cases&caso=EC-11&lang=pt-BR`. The older `?view=langgraph-review` link also works. The same controls are available on the public portal.

The selected case starts automatically. Follow the supervisor, investigator and auditor. EC-01 completes automatically. EC-11 pauses for a human decision because the ECB reference rate is missing. The ledger confirms the BRL 17.48 difference. The missing rate prevents the auditor from verifying the breakdown shown in the scripted investigation.

1. Match the numbers in **Findings by source** with **Sources**. Select **Show original text** for the Portuguese record. **LangGraph events** lists the sequence and revision of each step.
2. Choose **Approve verified findings**, **Reject findings** or **Edit findings**. Check the revision and the proposed outcome before confirming. You can cancel at this point.
3. For EC-11, **Confirm approval** publishes the verified facts and lists the missing evidence under **Left open**. **Confirm rejection** closes the investigation without publishing a response. For an edit, **Submit for a new audit** creates a revision for another decision.

Select **Refresh status** if the conversation changes. Use **Resume investigation** after an interruption or **View current revision** after a conflict. If the connection drops during a save, select **Check receipt** before deciding again. If the receipt is still pending, you can resubmit the same decision for the same revision.

Switching pages within the tab preserves the conversation. Choosing another case, reloading the tab or selecting **New investigation** starts a fresh run. Start a new investigation if the sources change. The [CLI guide](multiagent-investigations.md) covers separate command-line threads.

## Use your own OpenAI key

OpenAI is optional. Use a published case with a snapshot for the current account. A deployment with `LEDGERLENS_OFFLINE=1` offers scripted answers only.

1. In **Investigations**, select **Use my OpenAI key**. Review the route, verified prices, run limits and billing notice. A cost estimate depends on verified pricing.
2. Check the consent box to agree to send your key to the investigation API and pay for each investigation you send to OpenAI. Enter the key in **Provider API key** and select **Connect key**.
3. Check the connected status and edit the question. Select **Send to OpenAI** to start a potentially billable run. The recording and simulator shortcuts refer to the snapshot used for that run.
4. To return to scripted answers, select **Switch to demo**. To disconnect, select **Forget key** directly in **Investigations**. This control is available in both modes while the key is connected.

The API keeps the key in memory for the session. It stays connected across pages, language changes and demo mode. The portal signals activity on each render and every minute while the tab is open. The key expires at the earliest of five minutes since the last use or signal, one hour after connection or the end of the session. Reloading starts a session without the key.

An active run can keep using its copy after you forget the key. Cancel it or wait for it to finish before ending the session. OpenAI may charge for a request already in progress.

## Connect the API

The [local launcher](demo.md#run-the-current-demo-locally) and [profile commands](demo.md#choose-your-database-and-tracing) start both processes. The portal listens on `127.0.0.1:55524` and the API on `127.0.0.1:8011` by default. Check the printed addresses. The API publishes its contract at `/openapi.json`.

For a separate setup, prepare the [sample and recordings](../README.md#quickstart) and use the same database configuration in both processes. Start `uv run ledgerlens-demo --host 127.0.0.1 --port 8010`. The Streamlit server connects to `http://127.0.0.1:8010` by default. Set `LEDGERLENS_API_BASE_URL` in its environment for a different address.

In the other terminal, start the portal and open http://127.0.0.1:8501.

```bash
uv run uvicorn app.server:portal --host 127.0.0.1 --port 8501
```

Set `LEDGERLENS_OFFLINE=0` on both processes to offer OpenAI. The server routes the plan, policy search rewrite, text checks and answer to GPT-4.1 mini and SQL to GPT-4.1. Retrieval and numeric checks run in code. Each call counts toward the same run limits. [Routing decisions](decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md) and [SQL routing](decisions/ADR-110-the-live-route-keeps-gpt-4-1-only-for-the-sql.md).

The local launcher sets `LEDGERLENS_LOCAL_REVIEW=1` and runs `app/case_review.py` with loopback connections. The standard portal opens **Investigations** when the URL omits a view or names an unknown one. To enable review on a hosted deployment, follow the [database and server setup](demo.md#hosted-demo). The public review flag is `LEDGERLENS_PUBLIC_REVIEW=1`.

A deployment must serve Streamlit's WebSocket connection and package the published artifacts from `site/`. Run one API worker or route each visitor to the same worker throughout the session. The credential vault and live-run coordinator are process-local. Use HTTPS for visitor traffic and remote API connections carrying credentials. Run `bash scripts/gate_web.sh` to check the application and its artifacts.

### Consult the sample database

**Explore data** at `/?view=explore-data` opens the full synthetic sample. **Records** contains payments, refunds, disputes, currency conversions, settlements, customers, merchants and the projector checkpoint. **Events** shows the event history. Filter by payment or inspect the whole database. The full sample includes simulator-generated card fingerprints and the shortened hashes stored as invoice references. Browsing does not require an OpenAI key.

A payment shortcut opens **Current demo account** with the payment selected. In this scope **Ask about this record** prepares an editable investigation draft. The full database is for inspection. Live questions are sent only when the visitor submits a supported case against its account snapshot.

The investigation acknowledges short greetings and test messages, including `teste`, in either mode without calling a provider. If an investigation finishes without answer text, the chat suggests a more specific question.

On the **Evaluation** tab in **Project details**, the paired answer summary links to the eight complete answers and their sentence-level citation judgments. The [evaluation guide](evaluation.md#paired-answer-review) explains the scoring. On the same tab, the cutoff verifier experiment shows the valid dates cleared, the required reviews retained and the paraphrases that still went to review. Its link opens the [case definitions and comparison](evaluation.md#receipt-backed-cutoff-verification).

## Reading the workspace

In **Investigations**, the account picker lists each ID before the name. **Payouts** is specific to merchant accounts. **Clear filters** resets the period, status and ID search together. Switching languages keeps the account selected.

In **Explore data**, filters appear beside the results on wide screens. **Records** and **Events** each show the matching count and page. The table toolbar opens below the page controls. The event UID column has room for the full identifier in the sample data. **No value** marks an absent field. If a filter hides every row, use **Clear filters** in the empty result.

The table toolbar offers **Download as CSV** for the displayed page. Simulator expiration times use UTC.

## Recover from a failed investigation or recording

A failed investigation keeps the question editable. The trace marks the failed step without displaying the exception text. Review the question and try again.

If the simulator limits requests, wait for the time shown before retrying. If a recording fails verification, select another recording or check its catalog entry. If the database is unavailable, check the PostgreSQL connection and reload the page.
