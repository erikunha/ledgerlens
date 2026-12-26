"""Explain how LedgerLens works and let visitors inspect the published evidence."""

import streamlit as st

from app.artifact_views import (
    ROOT,
    SITE,
    _artifact_errors,
    _read,
    local_correctness,
    render_engineering,
    render_evaluation,
    render_proof,
)
from app.interactive_views import CASE_SIMULATOR
from app.language import LANGUAGE, PT, localized_tabs, tr

REPOSITORY_URL = "https://github.com/erikunha/ledgerlens"
REPOSITORY = f"{REPOSITORY_URL}/blob/main"
EVALUATION_INDEX = SITE / "eval" / "index.json"
CANDIDATE_REVIEW = "data/eval/reports/policy-resolution-comparison.json"
OPENAI_VERIFIER = "data/eval/report_openai_verifier.json"
POLICY_REVIEW = "data/eval/policy_journey_review.json"


def _render_scores() -> None:
    st.header(tr("Published scores", "Pontuações publicadas"))
    with _artifact_errors():
        report = _read(EVALUATION_INDEX)
        tuning = report["evaluation"]
        held_out = report["verification"]
        runs = _read(ROOT / CANDIDATE_REVIEW)["runs"]
        policy = runs["repeat"]
        candidate = _read(ROOT / OPENAI_VERIFIER)

        st.metric(
            tr("Agent correctness · tuning set", "Precisão do agente no ajuste"),
            local_correctness(tuning["correctness_mean"]),
        )
        st.caption(
            tr(
                f"{tuning['denominator']} cases · {tuning['repeats']} repeats. Mean over the development set. "
                f"[Agent evaluation report]({REPOSITORY}/data/eval/report_online.json)",
                f"{tuning['denominator']} casos · {tuning['repeats']} repetições. "
                "Média do conjunto de desenvolvimento. "
                f"[Relatório de avaliação do agente]({REPOSITORY}/data/eval/report_online.json)",
            )
        )
        st.metric(
            tr("OpenAI verifier accuracy · held-out set", "Acertos do verificador em dados reservados"),
            f"{candidate['correct']} / {candidate['total']}",
        )
        st.caption(
            tr(
                f"Evaluated model: {candidate['model']}. "
                f"Baseline: {held_out['correct']}/{held_out['denominator']}. "
                "Two models assigned the labels in a blind evaluation. "
                f"[OpenAI verifier results]({REPOSITORY}/{OPENAI_VERIFIER}) · "
                f"[Held-out verifier report]({REPOSITORY}/data/eval/report_heldout.json)",
                f"Modelo avaliado: {candidate['model']}. "
                f"Referência: {held_out['correct']}/{held_out['denominator']}. "
                "Dois modelos atribuíram os rótulos em uma avaliação cega. "
                f"[Resultados do verificador OpenAI]({REPOSITORY}/{OPENAI_VERIFIER}) · "
                f"[Relatório do verificador no conjunto reservado]({REPOSITORY}/data/eval/report_heldout.json)",
            )
        )
        st.metric(
            tr(
                "Policy questions resolved · development rerun",
                "Perguntas sobre políticas resolvidas na reavaliação",
            ),
            f"{policy['resolved_cases']} / {policy['total_cases']}",
        )
        st.caption(
            tr(
                f"First candidate run: {runs['candidate']['resolved_cases']}/17. "
                f"Baseline rerun: {runs['control']['resolved_cases']}/17. Same 17 questions. "
                "A case counts as resolved when the answer is definitive, "
                f"supported and gives an appropriate action. [Candidate results]({REPOSITORY}/{CANDIDATE_REVIEW}) · "
                f"[Baseline review]({REPOSITORY}/{POLICY_REVIEW})",
                f"Primeira execução do candidato: {runs['candidate']['resolved_cases']}/17. "
                f"Nova execução da referência: {runs['control']['resolved_cases']}/17. As mesmas 17 questões. "
                "Um caso é considerado resolvido quando a resposta é definitiva, "
                "fundamentada e orienta uma ação adequada. "
                f"[Resultados do candidato]({REPOSITORY}/{CANDIDATE_REVIEW}) · "
                f"[Revisão da referência]({REPOSITORY}/{POLICY_REVIEW})",
            )
        )
        st.caption(
            tr(
                "The two development scores describe their test sets. Production accuracy is unknown.",
                "As duas pontuações de desenvolvimento descrevem seus conjuntos de teste. "
                "A acurácia em produção é desconhecida.",
            )
        )


def _render_evidence() -> None:
    st.header(tr("Evidence and references", "Evidências e referências"))
    st.markdown(
        tr(
            f"[Data sources]({REPOSITORY}/NOTICE) · [Architecture]({REPOSITORY}/docs/architecture.md) · "
            f"[Tool catalog]({REPOSITORY}/docs/tools.md) · [Evaluation methods]({REPOSITORY}/docs/evaluation.md)",
            f"[Fontes de dados]({REPOSITORY}/NOTICE) · [Arquitetura]({REPOSITORY}/docs/architecture.md) · "
            f"[Catálogo de ferramentas]({REPOSITORY}/docs/tools.md) · "
            f"[Métodos de avaliação]({REPOSITORY}/docs/evaluation.md)",
        )
    )


def _render_architecture() -> None:
    st.header(tr("From public data to an investigation", "Dos dados públicos à investigação"))
    st.markdown(
        tr(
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
""",
            """
A amostra incluída começa com pedidos e cancelamentos públicos do UCI Online Retail II. Usa taxas de câmbio de
referência do BCE. As investigações também podem solicitar a taxa de referência PTAX brasileira para pares com BRL.
Um simulador com semente fixa acrescenta comportamentos de pagamento que os dados de origem não abrangem,
incluindo disputas, repasses, tarifas e margens cambiais. O simulador grava um fluxo de eventos somente por adição.
Um projetor constrói uma geração imutável do PostgreSQL a partir dos eventos. O explorador de contas e o agente
consultam visualizações de somente leitura dessa geração.

Quando você envia uma pergunta, a triagem identifica a intenção e os registros envolvidos. Um fluxo LangGraph usa
esse contexto para planejar chamadas de ferramentas. Elas consultam o livro-razão de somente leitura da conta,
buscam registros por ID e recuperam trechos de políticas. Outras ferramentas buscam taxas de referência,
recuperam casos relevantes e calculam valores com `Decimal`. Cada resultado pode fornecer um ID de evidência
para a resposta final.

Verificações determinísticas validam afirmações frente às evidências, incluindo valores monetários e datas.
As afirmações podem ser sustentadas, contraditas ou marcadas como tendo evidências insuficientes. O fluxo pode
encaminhar resultados incertos para revisão humana. No modo OpenAI ao vivo, o LedgerLens direciona cada etapa
para um modelo: GPT-4.1 mini planeja, reescreve buscas de políticas, verifica as afirmações com o texto citado
e escreve a resposta. GPT-4.1 escreve apenas o SQL. Essas chamadas usam a chave do visitante e compartilham
o orçamento da investigação. A demonstração roteirizada funciona sem chave.
""",
        )
    )
    st.header(tr("Scripted, recorded and live", "Roteirizado, gravado e ao vivo"))
    st.markdown(
        tr(
            f"""
- **Scripted demo** runs supported questions against the bundled sample with scripted model responses and recorded
  rate data. You can browse all nine tables in the sample database without a key.
- **Recordings** play back previously captured scripted and real-model runs. Proofs contain evidence IDs,
  deterministic verdicts and the recording's receipt.
- **OpenAI** runs a new investigation with the key you supply. This requires a published snapshot matching the
  selected account and case. The key lives in a session-bound, in-memory vault. The run uses the configured limits,
  and OpenAI may charge for calls. The paid model still investigates demo data.

Use the [case simulator](?view={CASE_SIMULATOR}) to change a published case on a private branch and preview the result.
""",
            f"""
- **Demonstração roteirizada** executa perguntas compatíveis na amostra incluída com respostas roteirizadas do modelo e
  taxas registradas. Você pode explorar as nove tabelas do banco de amostra sem chave.
- **Gravações** reproduzem execuções capturadas anteriormente, tanto roteirizadas quanto com modelos reais.
  As evidências contêm IDs de evidência, vereditos determinísticos e o comprovante da gravação.
- **OpenAI** executa uma nova investigação com a chave que você fornece. Exige um snapshot publicado que corresponda
  à conta e ao caso selecionados. A chave fica em um cofre em memória vinculado à sessão. A execução usa os limites
  configurados e a OpenAI pode cobrar pelas chamadas. O modelo pago ainda investiga dados de demonstração.

Use o [simulador de casos](?view={CASE_SIMULATOR}&{LANGUAGE}={PT}) para alterar um caso publicado
em uma ramificação privada e visualizar o resultado.
""",
        )
    )


def _render_research() -> None:
    """Connect each excerpt to the local evaluation method it informs."""
    st.subheader(tr("Research behind the evaluation", "Pesquisa por trás da avaliação"))
    st.markdown(
        tr(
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
""",
            f"""
**Precisão por afirmação** · Sewon Min et al. (2023), *FActScore*, resumo.
[Leia o artigo](https://aclanthology.org/2023.emnlp-main.741/)

Trecho original em inglês:
> “the percentage of atomic facts supported by a reliable knowledge source”

Na avaliação de disputas, um revisor confere cada afirmação factual com as políticas citadas.
Também avaliamos se a resposta resolve a pergunta do estabelecimento.
[Veja os casos avaliados]({REPOSITORY}/docs/cutoff-answer-precision.md)

**Confiabilidade entre tentativas** · Shunyu Yao et al. (2024), *τ-bench*, resumo.
[Leia o artigo](https://arxiv.org/abs/2406.12045)

Trecho original em inglês:
> “the reliability of agent behavior over multiple trials”

Nosso relatório de comparação acompanha o sucesso por tentativa e os casos que têm sucesso em todas as repetições.
[Veja a avaliação de tentativas repetidas]({REPOSITORY}/docs/evaluation.md#blinded-comparisons-across-scenario-families)

**Avaliação específica da aplicação** · Chip Huyen (2024), *AI Engineering*, capítulo 4, parágrafo inicial.
[Leia o capítulo](https://www.oreilly.com/library/view/ai-engineering/9781098166298/ch04.html)

Trecho original em inglês:
> “You need to evaluate models in the context of your application.”

Para um prazo de disputa, verificamos o cálculo de calendário, se a política sustenta a explicação
e se a ação registrada corresponde à orientação. [Consulte a avaliação de políticas]({REPOSITORY}/{CANDIDATE_REVIEW})

**Projeto de um experimento com visitantes** · Ron Kohavi, Diane Tang e Ya Xu (2020),
*Trustworthy Online Controlled Experiments*, capítulo 11, “Observational Causal Studies,” resumo do capítulo.
[Leia o capítulo](https://www.cambridge.org/core/books/abs/trustworthy-online-controlled-experiments/observational-causal-studies/020126527877A19CF7D9AF05CE23518E)

Trecho original em inglês:
> “Randomized controlled experiments are the gold standard for establishing causality”

O ensaio do experimento com visitantes verifica o número de atribuições, a exposição e os resultados ausentes.
As pontuações de política publicadas vêm de perguntas sintéticas.
[Consulte o ensaio]({REPOSITORY}/docs/evaluation.md#visitor-experiment-rehearsal)
""",
        )
    )


def render_project() -> None:
    """Present the architecture and scores alongside the existing evidence browsers."""
    st.title(tr("Project details", "Detalhes do projeto"))
    st.write(
        tr(
            "LedgerLens investigates payment complaints and shows the evidence behind its answers.",
            "O LedgerLens investiga reclamações de pagamento e mostra as evidências das respostas.",
        )
    )
    overview, evaluation, proofs, engineering = localized_tabs(
        "project_tabs",
        [
            tr("How it works", "Como funciona"),
            tr("Evaluation", "Avaliação"),
            tr("Proofs", "Evidências"),
            tr("Engineering", "Engenharia"),
        ],
    )
    with overview, st.container(key="project-overview"):
        st.html("""
<style>
@media (max-width: 780px) {
  .st-key-project-overview [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
  .st-key-project-overview [data-testid="stColumn"] { width: 100% !important; flex: 1 1 100% !important; }
}
</style>
""")
        evidence, flow = st.columns([5, 6], gap="large")
        with evidence:
            _render_scores()
            _render_evidence()
        with flow:
            _render_architecture()
    with evaluation:
        render_evaluation(embedded=True)
        st.markdown(
            tr(
                "**Paired answer review** · Two readers assessed 8 complete answers to 4 questions. "
                "The records supported 15 of 20 sentences. The citations supported 11. "
                f"[Read the answers and judgments]({REPOSITORY}/data/eval/reports/paired-answer-review.json)",
                f"**Revisão de respostas em pares** · Dois leitores avaliaram 8 respostas completas a 4 perguntas. "
                "Os registros sustentaram 15 de 20 frases. As citações sustentaram 11. "
                f"[Leia as respostas e os pareceres]({REPOSITORY}/data/eval/reports/paired-answer-review.json)",
            )
        )
        st.markdown(
            tr(
                "**Receipt-backed cutoff verifier** · Offline experiment. The candidate cleared 8 valid dates "
                "and kept all 40 required reviews. All 8 paraphrases still went to review. "
                f"[Cases, comparison and limitations]({REPOSITORY}/docs/evaluation.md"
                "#receipt-backed-cutoff-verification)",
                f"**Verificador de prazo apoiado por comprovante** · Experimento offline. "
                "O candidato liberou 8 datas válidas "
                "e manteve todas as 40 revisões necessárias. As 8 paráfrases ainda foram encaminhadas para revisão. "
                f"[Casos, comparação e limitações]({REPOSITORY}/docs/evaluation.md"
                "#receipt-backed-cutoff-verification)",
            )
        )
        _render_research()
    with proofs:
        render_proof(embedded=True)
    with engineering:
        render_engineering(embedded=True)
