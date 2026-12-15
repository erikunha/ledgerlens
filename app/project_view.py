"""Explain how LedgerLens works and let visitors inspect the published evidence."""

import streamlit as st

from app.artifact_views import ROOT, SITE, _artifact_errors, _read, render_engineering, render_evaluation, render_proof
from app.interactive_views import CASE_SIMULATOR

REPOSITORY_URL = "https://github.com/erikunha/ledgerlens"
REPOSITORY = f"{REPOSITORY_URL}/blob/main"
EVALUATION_INDEX = SITE / "eval" / "index.json"
CANDIDATE_REVIEW = "data/eval/reports/policy-resolution-comparison.json"
OPENAI_VERIFIER = "data/eval/report_openai_verifier.json"
POLICY_REVIEW = "data/eval/policy_journey_review.json"


def _render_scores() -> None:
    st.header("Published scores")
    with _artifact_errors():
        report = _read(EVALUATION_INDEX)
        tuning = report["evaluation"]
        held_out = report["verification"]
        runs = _read(ROOT / CANDIDATE_REVIEW)["runs"]
        policy = runs["repeat"]
        candidate = _read(ROOT / OPENAI_VERIFIER)

        agent, verifier, policy_runs = st.columns(3)
        agent.metric("Agent correctness · tuning set", f"{float(tuning['correctness_mean']):.2%}")
        agent.caption(
            f"{tuning['denominator']} cases · {tuning['repeats']} repeats. Mean over the development set. "
            f"[Agent evaluation report]({REPOSITORY}/data/eval/report_online.json)"
        )
        verifier.metric("OpenAI verifier accuracy · held-out set", f"{candidate['correct']} / {candidate['total']}")
        verifier.caption(
            f"Evaluated model: {candidate['model']}. "
            f"Baseline: {held_out['correct']}/{held_out['denominator']}. Two blind model readers supplied the labels. "
            f"[OpenAI verifier results]({REPOSITORY}/{OPENAI_VERIFIER}) · "
            f"[Held-out verifier report]({REPOSITORY}/data/eval/report_heldout.json)"
        )
        policy_runs.metric(
            "Policy questions resolved · development rerun", f"{policy['resolved_cases']} / {policy['total_cases']}"
        )
        policy_runs.caption(
            f"First candidate run: {runs['candidate']['resolved_cases']}/17. "
            f"Baseline rerun: {runs['control']['resolved_cases']}/17. Same 17 questions. "
            "A case counts as resolved when the answer is definitive, "
            f"supported and gives an appropriate action. [Candidate results]({REPOSITORY}/{CANDIDATE_REVIEW}) · "
            f"[Baseline review]({REPOSITORY}/{POLICY_REVIEW})"
        )
    st.caption("The two development scores describe their test sets. Production accuracy is unknown.")


def _render_architecture() -> None:
    st.header("From public data to an investigation")
    st.markdown(
        """
The bundled sample starts with public UCI Online Retail II orders and cancellations. It uses reference exchange
rates from the ECB. Investigations can also request Brazil's PTAX reference rate for BRL pairs.
A seeded simulator adds payment behavior the source data
does not cover, including disputes, payouts, fees and exchange-rate margins. The simulator writes an append-only
event stream. A projector builds an immutable PostgreSQL generation from those events. The account browser and agent
query read-only views of that generation.

When you send a question, triage identifies the intent and the records involved. A LangGraph workflow uses that
context to plan tool calls. The tools can query the account's read-only ledger, look up records by ID and retrieve
policy passages. Other tools fetch reference rates, recall relevant cases and calculate amounts with `Decimal`.
Each tool result can supply an evidence ID for the final answer.

Deterministic checks validate claims against evidence, including money and dates. Claims can be supported,
contradicted or marked as having insufficient evidence. The workflow can flag uncertain results for human review.
In live OpenAI mode, LedgerLens routes each step to a model: GPT-4.1 mini plans, rewrites policy searches, checks
claims against the cited text and writes the answer; GPT-4.1 writes the SQL only. These calls use the visitor's key
and share the investigation budget. The scripted demo works without a key.
"""
    )
    st.markdown(
        f"[Data sources]({REPOSITORY}/NOTICE) · [Architecture]({REPOSITORY}/docs/architecture.md) · "
        f"[Tool catalog]({REPOSITORY}/docs/tools.md) · [Evaluation methods]({REPOSITORY}/docs/evaluation.md)"
    )

    st.header("Scripted, recorded and live")
    st.markdown(
        f"""
- **Scripted demo** runs supported questions against the bundled sample with scripted model responses and recorded
  rate data. You can browse all nine tables in the sample database without a key.
- **Recordings** play back previously captured scripted and real-model runs. Proofs contain evidence IDs,
  deterministic verdicts and the recording's receipt.
- **OpenAI** runs a new investigation with the key you supply. This requires a published snapshot matching the
  selected account and case. The key lives in a session-bound, in-memory vault. The run uses the configured limits,
  and OpenAI may charge for calls. The paid model still investigates demo data.

Use the [case simulator](?view={CASE_SIMULATOR}) to change a published case on a private branch and preview the result.
"""
    )


def _render_research() -> None:
    """Connect each excerpt to the local evaluation method it informs."""
    st.subheader("Research behind the evaluation")
    st.markdown(
        f"""
**Claim-level precision** · Sewon Min et al. (2023), *FActScore*, abstract.
[Read the paper](https://aclanthology.org/2023.emnlp-main.741/)

> “the percentage of atomic facts supported by a reliable knowledge source”

In the dispute evaluation, a reviewer checks each factual assertion against the cited policies.
We also score whether the answer resolves the merchant's question.
[See the scored cases]({REPOSITORY}/docs/cutoff-answer-precision.md)

**Reliability across attempts** · Shunyu Yao et al. (2024), *τ-bench*, abstract.
[Read the paper](https://arxiv.org/abs/2406.12045)

> “the reliability of agent behavior over multiple trials”

Our comparison report tracks both success per trial and which cases succeed on every repeat.
[See how repeated trials are scored]({REPOSITORY}/docs/evaluation.md#blinded-comparisons-across-scenario-families)

**Application-specific evaluation** · Chip Huyen (2024), *AI Engineering*, chapter 4, opening paragraph.
[Read the chapter](https://www.oreilly.com/library/view/ai-engineering/9781098166298/ch04.html)

> “You need to evaluate models in the context of your application.”

For a dispute deadline, we check the calendar calculation, whether the policy supports the explanation,
and whether the recorded action matches the advice. [Inspect the policy evaluation]({REPOSITORY}/{CANDIDATE_REVIEW})

**Designing a visitor experiment** · Ron Kohavi, Diane Tang and Ya Xu (2020),
*Trustworthy Online Controlled Experiments*, chapter 11, “Observational Causal Studies,” chapter summary.
[Read the chapter](https://www.cambridge.org/core/books/abs/trustworthy-online-controlled-experiments/observational-causal-studies/020126527877A19CF7D9AF05CE23518E)

> “Randomized controlled experiments are the gold standard for establishing causality”

The visitor experiment rehearsal checks assignment counts, exposure and missing outcomes.
The published policy scores come from synthetic questions.
[Inspect the rehearsal]({REPOSITORY}/docs/evaluation.md#visitor-experiment-rehearsal)
"""
    )


def render_project() -> None:
    """Present the architecture and scores alongside the existing evidence browsers."""
    st.title("Project details")
    st.write("LedgerLens investigates payment complaints and shows the evidence behind its answers.")
    overview, evaluation, proofs, engineering = st.tabs(["How it works", "Evaluation", "Proofs", "Engineering"])
    with overview:
        _render_scores()
        _render_architecture()
    with evaluation:
        st.markdown(
            "**Paired answer review** · Two readers assessed 8 complete answers to 4 questions. "
            "The records supported 15 of 20 sentences. The citations supported 11. "
            f"[Read the answers and judgments]({REPOSITORY}/data/eval/reports/paired-answer-review.json)"
        )
        st.markdown(
            "**Receipt-backed cutoff verifier** · Offline experiment. The candidate cleared 8 valid dates "
            "and kept all 40 required reviews. All 8 paraphrases still went to review. "
            f"[Cases, comparison and limitations]({REPOSITORY}/docs/evaluation.md#receipt-backed-cutoff-verification)"
        )
        render_evaluation(embedded=True)
        _render_research()
    with proofs:
        render_proof(embedded=True)
    with engineering:
        render_engineering(embedded=True)
