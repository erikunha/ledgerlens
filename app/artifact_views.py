"""Display recordings from PostgreSQL alongside published investigation artifacts."""

import ast
import json
import re
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import psycopg
import streamlit as st

from app.interactive_views import CASE_NAMES_PT
from app.language import is_pt, localized_key, tr
from ledgerlens.replay.bundle import EVENTS_FILE, MANIFEST_FILE, BundleError
from ledgerlens.replay.postgres import StoredRecording, validated_recording

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
OPENAI_REPORT = ROOT / "data/eval/report_openai_verifier.json"
CATALOGS = {"Scripted recording": "replay", "Real-model recording": "replay-real"}
MODULES = {
    "Query guard": "ledgerlens/tools/sql_guard.py",
    "Scoped ledger copy": "ledgerlens/api/accounts.py",
    "Decimal calculator": "ledgerlens/tools/calculator.py",
    "Deterministic simulator": "ledgerlens/sim/pipeline.py",
    "Verifier": "ledgerlens/verify/checks.py",
    "Trace recorder": "ledgerlens/observability/trace.py",
}


@contextmanager
def _artifact_errors():
    try:
        yield
    except BundleError:
        st.error(
            tr(
                "This recording could not be verified. Select another recording or check the published catalog.",
                "Não foi possível validar a gravação. Selecione outra gravação ou confira o catálogo publicado.",
            )
        )
    except psycopg.Error:
        st.error(
            tr(
                "Could not load this recording from PostgreSQL. "
                "Check the connection and published catalog, then reload this page.",
                "Não foi possível carregar esta gravação do PostgreSQL. "
                "Verifique a conexão e o catálogo publicado e recarregue a página.",
            )
        )
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        st.error(
            tr(
                "The selected artifact is missing or unreadable. "
                "Check the files in this installation and reload this page.",
                "O artefato selecionado está ausente ou ilegível. "
                "Verifique os arquivos desta instalação e recarregue a página.",
            )
        )


def _read(path):
    return json.loads(path.read_bytes())


def _download(path, label, mime="application/json"):
    st.download_button(label, path.read_bytes(), file_name=path.name, mime=mime, on_click="ignore")


CATALOG_LABELS = {slug: name for name, slug in CATALOGS.items()}
TOOL_LABELS = {
    "query_ledger": "Ledger query",
    "get_ledger_record": "Ledger record",
    "calculate": "Calculation",
    "get_reference_fx": "Reference exchange rate",
    "search_policies": "Payment policy",
}
VERDICT_LABELS = {
    "supported": "Supported",
    "contradicted": "Contradicted",
    "not_enough_evidence": "Insufficient evidence",
}


def _catalog_name(name):
    return {
        "Scripted recording": tr("Scripted recording", "Gravação roteirizada"),
        "Real-model recording": tr("Real-model recording", "Gravação com modelo real"),
    }[name]


def _module_name(name):
    return {
        "Query guard": tr("Query guard", "Proteção de consultas"),
        "Scoped ledger copy": tr("Scoped ledger copy", "Cópia do livro-razão por escopo"),
        "Decimal calculator": tr("Decimal calculator", "Calculadora Decimal"),
        "Deterministic simulator": tr("Deterministic simulator", "Simulador determinístico"),
        "Verifier": tr("Verifier", "Verificador"),
        "Trace recorder": tr("Trace recorder", "Gravador de rastreamento"),
    }[name]


def _tool_label(name):
    labels = {
        "query_ledger": "Consulta ao livro-razão",
        "get_ledger_record": "Registro do livro-razão",
        "calculate": "Cálculo",
        "get_reference_fx": "Taxa de câmbio de referência",
        "search_policies": "Política de pagamentos",
    }
    return tr(TOOL_LABELS.get(name, name), labels.get(name, name))


def _verdict_label(label):
    labels = {
        "supported": "Sustentado",
        "contradicted": "Contradito",
        "not_enough_evidence": "Evidência insuficiente",
    }
    return tr(VERDICT_LABELS.get(label, label), labels.get(label, label))


def _verdict_count(label, count):
    english = VERDICT_LABELS.get(label, label).lower()
    singular = {
        "supported": "afirmação sustentada",
        "contradicted": "afirmação contradita",
        "not_enough_evidence": "afirmação com evidência insuficiente",
    }
    plural = {
        "supported": "afirmações sustentadas",
        "contradicted": "afirmações contraditas",
        "not_enough_evidence": "afirmações com evidência insuficiente",
    }
    return tr(
        f"{count} {english} claim{'s' if count != 1 else ''}",
        f"{count} {(singular if count == 1 else plural).get(label, label)}",
    )


def _recordings(catalog):
    if catalog not in CATALOG_LABELS:
        raise ValueError("Unknown recording")
    return {row["id"]: row for row in _read(SITE / catalog / "index.json")}


def _recording(catalog, scenario, record):
    if not re.fullmatch(r"S[0-9]+", scenario) or record["bundle_path"] != scenario.lower():
        raise ValueError("Unknown recording")
    manifest, files = validated_recording(StoredRecording(record["bundle_digest"]))
    if manifest.scenario != scenario or manifest.run_id != f"{catalog}-{scenario.lower()}":
        raise BundleError("the recording does not match the selected catalog entry")
    events = [json.loads(line) for line in files[EVENTS_FILE].splitlines() if line.strip()]
    return files, events


def _tool_results(events):
    for event in events:
        payload = event["payload"]
        if payload.get("run_type") == "tool" and payload.get("outputs"):
            yield event["seq"], payload["name"], payload["outputs"]


def local_correctness(value):
    """Format the published correctness ratio consistently throughout the portal."""
    percentage = f"{Decimal(value):.2%}"
    return tr(percentage, percentage.replace(".", ","))


def _case_name(record):
    scenario = record["id"]
    name = record["name"].replace("_", " ").capitalize()
    return tr(name, CASE_NAMES_PT.get(scenario, name))


def _case_label(record):
    return f"{record['id']} · {_case_name(record)}"


def _calculation_currency(tools):
    currencies = {
        output["data"]["to_currency"]
        for _, name, output in tools
        if name == "get_reference_fx" and output.get("ok") and output["data"].get("to_currency")
    }
    return currencies.pop() if len(currencies) == 1 else ""


def _formula(data, currency=""):
    result = data.get("result")
    if data.get("operation") == "fx_markup_check" and isinstance(result, dict):

        def amount(key):
            value = f"{Decimal(result[key]):,.2f}"
            value = tr(value, value.translate(str.maketrans(",.", ".,")))
            return f"{currency} {value}".strip()

        st.write(
            tr(
                f"Payment **{amount('charge')}** · Refund **{amount('refund')}**\n\n"
                f"Difference **{amount('gap')}** = exchange-rate movement **{amount('rate_move')}** "
                f"+ markup **{amount('markup')}**.",
                f"Pagamento **{amount('charge')}** · Reembolso **{amount('refund')}**\n\n"
                f"Diferença **{amount('gap')}** = variação cambial **{amount('rate_move')}** "
                f"+ margem cambial **{amount('markup')}**.",
            )
        )
    if data.get("formula"):
        with st.expander(tr("Recorded formula", "Fórmula registrada"), expanded=True):
            st.code(data["formula"], language=None, wrap_lines=True)


def _tool_summary(name, output):
    """Apresenta os resultados gravados antes do JSON original."""
    data = output.get("data") or {}
    if not output.get("ok"):
        error = output.get("error") or {}
        st.text(tr("Tool reported an error", "A ferramenta registrou um erro"))
        if error.get("message"):
            st.text(error["message"])
        return
    if name == "query_ledger":
        count = data.get("row_count")
        st.text(tr(f"Rows returned: {count}", f"Linhas retornadas: {count}"))
        if data.get("truncated"):
            st.caption(tr("The result was truncated.", "O resultado foi truncado."))
        if data.get("sql"):
            st.code(data["sql"], language="sql", wrap_lines=True)
    elif name == "search_policies":
        results = data.get("results", [])
        st.text(tr(f"Policy excerpts: {len(results)}", f"Trechos de políticas: {len(results)}"))
        for result in results:
            st.text(f"{result.get('document', '')} · {result.get('section', '')}")
    elif name == "get_reference_fx":
        rate = str(data.get("rate", ""))
        rate = tr(rate, rate.replace(".", ","))
        st.text(f"1 {data.get('from_currency', '')} = {rate} {data.get('to_currency', '')}")
        source = data.get("source", "")
        date = data.get("rate_date", "")
        st.text(tr(f"Source: {source} · Rate date: {date}", f"Fonte: {source} · Data da taxa: {date}"))
    elif name == "calculate":
        result = data.get("result")
        if result is not None and not isinstance(result, dict):
            st.text(tr(f"Recorded result: {result}", f"Resultado registrado: {result}"))
        elif isinstance(result, dict):
            st.caption(
                tr(
                    "Calculation components are shown in the recorded calculation.",
                    "Os componentes constam no cálculo registrado.",
                )
            )
    elif name == "get_ledger_record":
        record = data.get("transaction") or data.get("settlement") or {}
        record_id = record.get("id") or data.get("aggregate_id") or data.get("merchant_id")
        if record_id:
            st.text(tr(f"Ledger record: {record_id}", f"Registro do livro-razão: {record_id}"))
    if output.get("evidence_ids"):
        ids = ", ".join(output["evidence_ids"])
        st.text(tr(f"Evidence: {ids}", f"Evidências: {ids}"))


def _open_proof(catalog, scenario):
    st.session_state["proof_target"] = (catalog, scenario)
    st.session_state["go_to"] = "proof-artifacts"


def _open_recording(catalog, scenario):
    st.session_state["replay_target"] = (catalog, scenario)
    st.session_state["go_to"] = "recordings"


def _claim_checks(events):
    """Use the same recorded verdicts for playback and proof inspection."""
    for event in events:
        payload = event["payload"]
        output = payload.get("outputs")
        if payload.get("run_type") == "verifier" and isinstance(output, dict) and "claim_id" in output:
            yield output


def _verdict_summary(counts):
    return " · ".join(_verdict_count(label, count) for label, count in counts.items())


def _recorded_status(result, events):
    """Keep the review decision distinct from the evidence behind individual claims."""
    counts = Counter(item["label"] for item in _claim_checks(events))
    review = result.get("requires_human_review")
    status = []
    if review is True:
        status.append(tr("**Human review required**", "**Revisão humana necessária**"))
    elif review is False:
        status.append(tr("**No human review required**", "**Revisão humana dispensada**"))
    if counts:
        status.append(_verdict_summary(counts))
    if status:
        display = st.warning if review is True or counts.keys() - {"supported"} else st.info
        display(" · ".join(status))


def _recorded_answer(result, events):
    """Separate commentary only when exactly one marker identifies the final answer."""
    original = result.get("answer") or ""
    marker = "\n\nFinal answer: "
    before, _, after = original.partition(marker)
    split = bool(before.strip() and after.strip() and marker not in after)
    answer = after if split else original
    st.write(answer or tr("This recording has no final answer.", "Esta gravação não tem resposta final."))
    _recorded_status(result, events)
    return split


def _original_details(result, split):
    if split or result.get("summary"):
        with st.expander(tr("Original recording details", "Detalhes originais da gravação"), expanded=True):
            if split:
                st.caption(tr("Full response with execution notes", "Resposta completa com comentários de execução"))
                st.text(result["answer"])
            if result.get("summary"):
                st.text(result["summary"])


def _hide_previous_result(key, scenario, result_key, *, catalog_label=None, catalog_index=None):
    """Hide the old result when the browser commits a new selection."""
    if not re.fullmatch(r"S[0-9]+", scenario):
        return
    # Keep case names from the dataset out of CSS. Only the validated ID and fixed catalog label are needed.
    prefix = f"{scenario} ·"
    if catalog_label:
        prefix += f" {catalog_label} ·"
    condition = (
        f'.block-container:has(.st-key-{key} input[role="combobox"][aria-expanded="false"]'
        f'[value]:not([value^="{prefix}"]))'
    )
    targets = [f"{condition} .st-key-{result_key}"]
    if catalog_label:
        targets.append(f"{condition} .st-key-open_proof_recording")
    if catalog_index is not None:
        targets.append(
            f'.block-container:has(.st-key-recording_kind input[type="radio"]'
            f':checked:not([value="{catalog_index}"])) .st-key-{result_key}'
        )
    st.html(f"<style>{', '.join(targets)} {{ display: none; }}</style>")


def render_replay():
    """Show the recorded answer, its calculation and links to the same recording's proof."""
    st.title(tr("Recordings", "Gravações"))
    target = st.session_state.pop("replay_target", None)
    if target and target[0] in CATALOG_LABELS:
        st.session_state["recording_kind"] = CATALOG_LABELS[target[0]]
        st.session_state["recording_scenario"] = target[1]
    elif "last_recording" in st.session_state:
        last_catalog, last_scenario = st.session_state["last_recording"]
        st.session_state.setdefault("recording_kind", CATALOG_LABELS[last_catalog])
        st.session_state.setdefault("recording_scenario", last_scenario)
    left, right = st.columns(2)
    catalog_names = {name: _catalog_name(name) for name in CATALOGS}
    catalog = CATALOGS[
        left.radio(
            tr("Recording", "Gravação"),
            CATALOGS.keys(),
            horizontal=True,
            key=localized_key("recording_kind"),
            format_func=catalog_names.__getitem__,
        )
    ]
    with _artifact_errors():
        records = _recordings(catalog)
        if not records:
            st.info(tr("No recordings in this catalog.", "Nenhuma gravação neste catálogo."))
            return
        scenario_names = {key: _case_label(record) for key, record in records.items()}
        scenario = right.selectbox(
            tr("Scenario", "Cenário"),
            records.keys(),
            key=localized_key("recording_scenario"),
            format_func=scenario_names.__getitem__,
        )
        st.session_state["last_recording"] = (catalog, scenario)
        record = records[scenario]
        files, events = _recording(catalog, scenario, record)
        _render_recording_result(catalog, scenario, record, files, events, target)


def _render_recording_result(catalog, scenario, record, files, events, target):
    """Group the answer, events and downloads for the selected recording."""
    catalog_index = list(CATALOGS.values()).index(catalog)
    _hide_previous_result("recording_scenario", scenario, "replay_result", catalog_index=catalog_index)
    with st.container(key="replay_result"):
        bundle = SITE / catalog / record["bundle_path"]
        result = events[-1]["payload"].get("outputs") or {}
        with st.container():
            if is_pt():
                st.caption("Pergunta, resposta e evidências originais da gravação")
            st.subheader(record["question"])
            split = _recorded_answer(result, events)

            tools = list(_tool_results(events))
            for seq, name, output in tools:
                if name == "calculate" and output.get("ok"):
                    st.subheader(tr("Recorded calculation", "Cálculo registrado"))
                    _formula(output["data"], _calculation_currency(tools))
                    st.caption(tr(f"Event {seq}", f"Evento {seq}") + f" · {', '.join(output.get('evidence_ids', []))}")

            st.button(
                tr("Open proof for this recording", "Abrir evidências desta gravação"),
                on_click=_open_proof,
                args=(catalog, scenario),
                key="open_recording_proof",
                type="primary",
            )
        with st.container():
            st.subheader(tr("Supporting records", "Registros de apoio"))
            tool_count = len(tools)
            tool_label = (
                tr("tool result", "resultado de ferramenta")
                if tool_count == 1
                else tr("tool results", "resultados de ferramentas")
            )
            st.caption(
                tr(
                    f"{tool_count} {tool_label} · {len(events)} recorded events",
                    f"{tool_count} {tool_label} · {len(events)} eventos gravados",
                )
            )
            with st.expander(tr("Event timeline", "Cronologia dos eventos"), expanded=True):
                by_sequence = {event["seq"]: event for event in events}

                def event_label(sequence):
                    event = by_sequence[sequence]
                    return f"{sequence}. {event['payload'].get('name', '')} · {event['event_type']}"

                trace_key = f"{catalog}-{scenario}"
                history = st.session_state.setdefault("recording_events", {})
                first_event = next(iter(by_sequence))
                if target:
                    st.session_state[trace_key] = first_event
                else:
                    st.session_state.setdefault(trace_key, history.get(trace_key, first_event))
                controls, event = st.columns([1, 2])
                selected = controls.selectbox(
                    tr("Trace event", "Evento do rastreamento"),
                    by_sequence.keys(),
                    format_func=event_label,
                    key=trace_key,
                )
                history[trace_key] = selected
                with controls:
                    st.download_button(
                        tr("Download recorded events", "Baixar eventos gravados"),
                        files[EVENTS_FILE],
                        file_name=EVENTS_FILE,
                        mime="application/x-ndjson",
                        on_click="ignore",
                    )
                event.json(by_sequence[selected])
        tools_per_row = 2
        for start in range(0, len(tools), tools_per_row):
            row = tools[start : start + tools_per_row]
            columns = st.columns(tools_per_row) if len(row) == tools_per_row else [st.container()]
            for column, (seq, name, output) in zip(columns, row, strict=True):
                with (
                    column,
                    st.expander(
                        tr(f"{_tool_label(name)} · event {seq}", f"{_tool_label(name)} · evento {seq}"), expanded=True
                    ),
                ):
                    _tool_summary(name, output)
                    st.json(output, expanded=1)
        _original_details(result, split)
        ledger_column, provenance_column = st.columns(2)
        with ledger_column:
            with st.expander(tr("Ledger reads", "Consultas ao livro-razão"), expanded=True):
                ledger = _read(bundle / "ledger.json")
                accounts = ledger.get("accounts", [])
                reads = sum(len(account.get("reads", [])) for account in accounts)
                st.text(
                    tr(f"Accounts: {len(accounts)} · Reads: {reads}", f"Contas: {len(accounts)} · Consultas: {reads}")
                )
                st.json(ledger, expanded=1)
        with provenance_column:
            with st.expander(tr("Recording provenance", "Proveniência da gravação"), expanded=True):
                provenance = _read(bundle / "provenance.json")
                manifest = json.loads(files[MANIFEST_FILE])
                if model := manifest.get("model_profile"):
                    st.text(tr(f"Model profile: {model}", f"Perfil do modelo: {model}"))
                if recorded := manifest.get("recorded_at"):
                    st.text(tr(f"Recorded at: {recorded}", f"Gravado em: {recorded}"))
                st.json(provenance, expanded=1)
        with st.expander(tr("Recording manifest", "Manifesto da gravação"), expanded=True):
            st.json(manifest, expanded=1)
            st.download_button(
                tr("Download recording manifest", "Baixar manifesto da gravação"),
                files[MANIFEST_FILE],
                file_name=MANIFEST_FILE,
                mime="application/json",
                on_click="ignore",
            )


def _evaluation_evidence(evidence):
    """Decodifica os registros do relatório local publicado, sem executar seu conteúdo."""
    try:
        records = ast.literal_eval(evidence)
    except (ValueError, SyntaxError):
        return None
    if not isinstance(records, list) or not all(
        isinstance(record, dict) and isinstance(record.get("content"), str) and "id" in record for record in records
    ):
        return None
    decoded = []
    for record in records:
        try:
            content = json.loads(record["content"])
        except json.JSONDecodeError:
            content = record["content"]
        decoded.append({**record, "content": content})
    return decoded


def render_evaluation(*, embedded=False):
    """Compare published measurements while keeping their denominators and purposes visible."""
    if not embedded:
        st.title(tr("Evaluation", "Avaliação"))
    with _artifact_errors():
        path = SITE / "eval" / "index.json"
        report = _read(path)
        tuning, heldout = report["evaluation"], report["verification"]
        left, right = st.columns(2)
        left.metric(
            tr("Agent correctness · tuning set", "Precisão do agente · conjunto de ajuste"),
            local_correctness(tuning["correctness_mean"]),
        )
        left.caption(
            tr(
                f"{tuning['denominator']} cases · {tuning['repeats']} repeats",
                f"{tuning['denominator']} casos · {tuning['repeats']} repetições",
            )
        )
        candidate = _read(OPENAI_REPORT)
        right.metric(
            tr("OpenAI verifier accuracy · held-out set", "Acurácia do verificador OpenAI · conjunto reservado"),
            f"{candidate['correct']} / {candidate['total']}",
        )
        right.caption(
            tr(
                f"DeBERTa baseline: {heldout['correct']}/{heldout['denominator']} on the same cases.",
                f"Referência DeBERTa: {heldout['correct']}/{heldout['denominator']} nos mesmos casos.",
            )
        )
        with st.expander(tr("How to interpret the scores", "Como interpretar as pontuações"), expanded=True):
            st.write(
                tr(
                    tuning["restriction"].capitalize() + ".",
                    "Os limites, prompts e hiperparâmetros do repositório foram ajustados com este conjunto. "
                    "Nenhum resultado dele pode ser generalizado para dados inéditos.",
                )
            )
            st.write(
                tr(
                    heldout["restriction"].capitalize() + ".",
                    "Este conjunto é reservado para a pontuação final. "
                    "Nenhuma decisão do repositório foi tomada com base nele.",
                )
            )
        corpus = ROOT / "data/eval/verification_heldout.jsonl"
        cases = {case["id"]: case for case in map(json.loads, corpus.read_text().splitlines())}
        mismatches = [
            (cases[row["id"]], row["prediction"])
            for row in candidate["predictions"]
            if cases[row["id"]]["label"] != row["prediction"]
        ]
        st.subheader(tr("OpenAI verifier errors", "Erros do verificador OpenAI"))
        st.caption(
            tr(
                f"{len(mismatches)} disagreements among {candidate['total']} evaluated claims.",
                f"{len(mismatches)} divergências entre {candidate['total']} afirmações avaliadas.",
            )
        )
        if is_pt():
            st.caption(
                "Rótulos técnicos: supported (sustentado), contradicted (contradito) e "
                "not_enough_evidence (evidência insuficiente). As afirmações estão no idioma original."
            )
        st.table(
            [
                {
                    tr("Case", "Caso"): case["id"],
                    tr("Claim", "Afirmação"): case["claim"],
                    tr("Expected", "Esperado"): case["label"],
                    tr("Predicted", "Previsto"): prediction,
                }
                for case, prediction in mismatches
            ]
        )
        matrix = report["confusion_matrix"]
        _download(OPENAI_REPORT, tr("Download OpenAI verifier predictions", "Baixar previsões do verificador OpenAI"))
        st.subheader(tr("DeBERTa baseline confusion matrix", "Matriz de confusão da referência DeBERTa"))
        st.caption(
            tr(
                "Each row groups the reader’s labels. The remaining columns count the verifier’s decisions.",
                "Cada linha agrupa os rótulos do leitor. As demais colunas contam as decisões do verificador.",
            )
        )
        # Compact headers keep every decision visible on narrow screens.
        short = {
            "supported": tr("Yes", "Sim"),
            "contradicted": tr("No", "Não"),
            "not_enough_evidence": tr("Unsure", "Incerto"),
        }
        labels = matrix["labels"]
        st.table(
            [
                {tr("Reader", "Leitor"): short[label], **{short[col]: matrix["counts"][label][col] for col in labels}}
                for label in labels
            ]
        )
        st.caption(
            tr(
                "Yes = supported · No = contradicted · Unsure = insufficient evidence",
                "Sim = sustentado · Não = contradito · Incerto = evidência insuficiente",
            )
        )
        failures = {f"{row['set_name']} · {row['id']}": row for row in report["failed_cases"]}
        if failures:
            st.subheader(tr("Other evaluation failures", "Outras falhas de avaliação"))
            st.caption(
                tr(
                    "These examples come from the verification_live and eval_cases datasets.",
                    "Estes exemplos vêm dos conjuntos de dados verification_live e eval_cases.",
                )
            )
            selector, outcome = st.columns([1, 1.8], vertical_alignment="bottom")
            chosen = selector.selectbox(
                tr("Inspect a failed case", "Inspecionar um caso com falha"),
                failures.keys(),
                key="evaluation_failure",
                width=320,
            )
            case = failures[chosen]
            outcome.caption(
                tr(
                    f"Expected: {case['expected']} · Recorded: {case['got']}",
                    f"Esperado: {case['expected']} · Registrado: {case['got']}",
                )
            )
            st.write(case["claim"])
            evidence = case["evidence"]
            decoded = _evaluation_evidence(evidence)
            with st.expander(tr("Evidence for this case", "Evidências deste caso"), expanded=True):
                if decoded is None:
                    st.text(evidence)
                else:
                    st.json(decoded, expanded=True)
                    st.download_button(
                        tr("Download original evidence", "Baixar evidência original"),
                        evidence,
                        file_name=f"{case['id']}-evidence.txt",
                        mime="text/plain",
                        on_click="ignore",
                    )
        _download(path, tr("Download evaluation report", "Baixar relatório de avaliação"))


def render_proof(*, embedded=False):
    """Show a selected recording's verdicts and evidence with its original receipt."""
    if not embedded:
        st.title(tr("Proof artifacts", "Artefatos de evidência"))
    with _artifact_errors():
        proofs = _read(SITE / "proof" / "index.json")["artifacts"]
        entries = {(row["catalog"], row["scenario_id"]): row for row in proofs}
        target = st.session_state.pop("proof_target", None)
        if target in entries:
            st.session_state["proof_recording"] = target
        if not entries:
            st.info(tr("No proof artifacts have been published.", "Nenhum artefato de evidência foi publicado."))
            return
        catalogs = {catalog: _recordings(catalog) for catalog in {key[0] for key in entries}}
        catalog_names = {"replay": tr("Scripted", "Roteirizada"), "replay-real": tr("Real model", "Modelo real")}
        case_names = {(catalog, scenario): _case_name(catalogs[catalog][scenario]) for catalog, scenario in entries}
        entry_names = {key: f"{key[1]} · {catalog_names[key[0]]} · {name}" for key, name in case_names.items()}
        with st.container(horizontal=True, vertical_alignment="bottom"):
            selected = st.selectbox(
                tr("Investigation", "Investigação"),
                entries.keys(),
                key=localized_key("proof_recording"),
                width=560,
                format_func=entry_names.__getitem__,
            )
            st.button(
                tr("Return to recording", "Voltar à gravação"),
                key="open_proof_recording",
                on_click=_open_recording,
                args=selected,
            )
        row = entries[selected]
        digest = row["artifact_id"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid proof ID")
        path = SITE / "proof" / f"{digest}.json"
        artifact = _read(path)
        catalog, scenario = selected
        _, events = _recording(catalog, scenario, catalogs[catalog][scenario])
        _hide_previous_result("proof_recording", scenario, "proof_result", catalog_label=catalog_names[catalog])
        _render_proof_result(case_names[selected], row, digest, path, artifact, events)


def _render_proof_result(case_name, row, digest, path, artifact, events):
    """Keep the verdict, evidence and receipt together for the selected case."""
    with st.container(key="proof_result"):
        st.write(case_name)
        tools = list(_tool_results(events))
        verifier = list(_claim_checks(events))
        st.subheader(tr("Recorded verdict", "Veredito registrado"))
        counts = Counter(item["label"] for item in verifier)
        st.write(_verdict_summary(counts) or artifact["verdict_summary"])
        _download(path, tr("Download proof JSON", "Baixar JSON de evidências"))
        if is_pt():
            st.caption("Afirmação e comprovante no idioma original")
        st.write(row["claim"])
        if verifier:
            claim_labels = {item["claim_id"]: _verdict_label(item["label"]) for item in verifier}
            check = st.selectbox(
                tr("Inspect a claim", "Inspecionar uma afirmação"),
                verifier,
                format_func=lambda item: f"{item['claim_id']} · {claim_labels[item['claim_id']]}",
                key=localized_key(f"proof_claim_{digest}"),
                width=320,
            )
            refs = check["evidence_ids"]
            st.caption(f"{_verdict_label(check['label'])} · {', '.join(refs)}")
            if check.get("note"):
                st.write(check["note"])
            for seq, name, output in tools:
                if set(refs).intersection(output.get("evidence_ids", [])):
                    with st.expander(
                        tr(f"{_tool_label(name)} · event {seq}", f"{_tool_label(name)} · evento {seq}"), expanded=True
                    ):
                        _tool_summary(name, output)
                        if name == "calculate" and output.get("ok"):
                            _formula(output["data"], _calculation_currency(tools))
                        st.json(output, expanded=1)
        else:
            st.info(tr("No recorded claim checks.", "Nenhuma verificação de afirmação registrada."))
        with st.expander(tr("Receipt details and limitations", "Detalhes e limitações do comprovante"), expanded=True):
            for limitation in artifact["known_limitations"]:
                st.write(limitation)
            st.json(artifact, expanded=1)


def render_engineering(*, embedded=False):
    """Show each subsystem's purpose before its full documentation and implementation."""
    if not embedded:
        st.title(tr("Engineering", "Engenharia"))
    with _artifact_errors():
        module_names = {name: _module_name(name) for name in MODULES}
        with st.container(horizontal=True, vertical_alignment="bottom"):
            name = st.selectbox(
                tr("Subsystem", "Subsistema"),
                MODULES.keys(),
                format_func=module_names.__getitem__,
                key=localized_key("engineering_subsystem"),
                width=340,
            )
            path = ROOT / MODULES[name]
            _download(path, tr("Download module", "Baixar módulo"), "text/x-python")
        source = path.read_text(encoding="utf-8")
        description = ast.get_docstring(ast.parse(source)) or name
        purpose, _, details = description.partition("\n\n")
        st.subheader(_module_name(name))
        purposes = {
            "Query guard": "Valida o PostgreSQL gerado pelo modelo antes de permitir acesso às visões de pagamentos.",
            "Scoped ledger copy": "Seleciona no PostgreSQL o extrato da conta e de suas contrapartes.",
            "Decimal calculator": "Calcula valores monetários, taxas de câmbio e tarifas com precisão exata.",
            "Deterministic simulator": "Constrói o livro-razão a partir de uma fonte de notas fiscais.",
            "Verifier": "Verifica números por código, coerência por regras e texto pelo modelo NLI.",
            "Trace recorder": "Registra a árvore de execução da investigação à medida que cada etapa ocorre.",
        }
        st.write(tr(purpose, purposes[name]))
        st.caption(MODULES[name])
        if details or is_pt():
            with st.expander(tr("Module documentation", "Documentação original do módulo"), expanded=True):
                st.write(description if is_pt() else details)
        with st.expander(tr("Inspect source", "Inspecionar código-fonte"), expanded=True):
            st.code(source, language="python", wrap_lines=True)
