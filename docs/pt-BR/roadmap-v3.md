> Nota de tradução: este arquivo é a tradução em português brasileiro do original em inglês [`docs/roadmap-v3.md`](../roadmap-v3.md). O texto em inglês é a fonte da verdade: em caso de divergência entre os dois, prevalece o texto em inglês, conforme o [ADR-016](../decisions/ADR-016-brazilian-portuguese-translation-layer.md).

# Roadmap v3: o LedgerLens como laboratório público de engenharia de IA aplicada

O roadmap organiza o trabalho em releases verificáveis, conforme o
[ADR-011](../decisions/ADR-011-v3-roadmap-in-verifiable-slices.md). O pacote público de design está em
[`docs/design/ORIGEM.md`](../design/ORIGEM.md).

## A decisão

O LedgerLens é um **laboratório público de engenharia de IA aplicada** que usa operações de pagamento como um domínio
rico em restrições. Não é uma fintech, não é um produto bancário, não é um SaaS e nunca vai movimentar dinheiro real.
Quem visita o repositório ou o site encontra uma máquina de engenharia que pode ser inspecionada, não uma promessa.

Três resultados a otimizar, nesta ordem:

1. **Engenharia**: profundidade real em frontend, Python, agentes, ferramentas, dados, segurança, testes, evals,
   observabilidade e custo.
2. **Demonstração**: qualquer pessoa pode experimentar sem chave e sem login, e entender o resultado com evidência.
3. **Carreira**: material verificável para mostrar a engenheiros, entrevistadores, gestores e fundadores. Sem promessa
   de retorno financeiro.

## As linhas vermelhas

1. Nunca forjar uma execução ao vivo, um valor recuperado, um resultado de benchmark ou um certificado.
2. Nunca disponibilizar movimentação de dinheiro real. Toda mudança é um evento do sandbox.
3. Nunca vazar a chave de um visitante que traz a própria, nem em um log, nem em um trace, nem em um replay.
4. Nunca afirmar que múltiplos agentes são melhores sem um teste comparativo pareado.
5. Nunca simplificar um problema financeiro a ponto de esconder sua dificuldade.
6. Nunca chamar de "ao vivo" o que é um replay ou uma simulação.

## O ciclo

Uma tarefa por commit. O gate do repositório verde antes de cada commit. Cada fatia entrega evidência que um terceiro
pode reexecutar: um hash de origem, um teste, um fixture ou um trace, e o comando exato.

O que conta como evidência vem do próprio pacote de design: para as tarefas de engenharia, "teste reprodutível +
trace/fixture + link da fonte"; para as econômicas, "oráculo econômico/funcional + teste pareado + premissas".

## R0: congelar a verdade

Sem isso, nada depois dela é comparável. Nenhuma mudança de comportamento entra nesta fase.

| ID | Tarefa | Evidência | Estado |
|---|---|---|---|
| LL-V3-R0-01 | Congelar o commit, o lockfile e o hash dos cenários | [`verification/baseline.md`](../../verification/baseline.md) | feito |
| LL-V3-R0-02 | Executar os testes offline e registrar a saída exata | [`verification/baseline.md`](../../verification/baseline.md) | feito |
| LL-V3-R0-03 | Normalizar o `Span` atual no esquema público `TraceEvent` | [`ledgerlens/observability/trace_event.py`](../../ledgerlens/observability/trace_event.py) e [`tests/observability/test_trace_event.py`](../../tests/observability/test_trace_event.py) | feito |
| LL-V3-R0-04 | Capturar e sanitizar o bundle canônico de replay | [`data/eval/replay/s01`](../../data/eval/replay/s01) e [`tests/replay/test_bundle.py`](../../tests/replay/test_bundle.py) | feito |
| LL-V3-R0-05 | Reconciliar a divergência entre os 30 e os 43 casos do verificador | [`docs/verification_sets.md`](../verification_sets.md) e [`tests/verify/test_verification_sets.py`](../../tests/verify/test_verification_sets.py) | feito |
| LL-V3-R0-06 | `RunContext` em Python, sem estado global por visitante | [`ledgerlens/run_context.py`](../../ledgerlens/run_context.py) e [`tests/agents/test_run_context.py`](../../tests/agents/test_run_context.py) | feito |
| LL-V3-R0-07 | Documentar a guarda de SQL e o isolamento de contas | [`docs/tools.md`](../tools.md) e [`docs/architecture.md`](../architecture.md) | feito |

O `TraceEvent` público é o contrato de `contracts/schemas/trace-event.schema.json` do pacote, implementado em
[`ledgerlens/observability/trace_event.py`](../../ledgerlens/observability/trace_event.py) com a decisão no
[ADR-013](../decisions/ADR-013-public-trace-as-a-versioned-contract.md): `schema_version`, `run_id`, `seq`, `at`,
`event_type`, `span_id`, `parent_span_id`, `payload`, `snapshot_sha256` e `mode`, com `mode` em `recorded_replay`,
`deterministic_sandbox` ou `live_agent`.

## R1: o visitante sem chave

| ID | Tarefa | Evidência | Estado |
|---|---|---|---|
| LL-V3-R1-01 | Shell Next.js e tokens de design responsivos | [`docs/decisions/ADR-105-streamlit-frontend.md`](../decisions/ADR-105-streamlit-frontend.md) e [`docs/frontend.md`](../frontend.md) | feito |
| LL-V3-R1-02 | Galeria de cenários sem autenticação, com procedência | [`app/artifact_views.py`](../../app/artifact_views.py) e [`tests/app/test_artifact_views.py`](../../tests/app/test_artifact_views.py) | feito |
| LL-V3-R1-03 | Renderizar o trace gravado, passo a passo | [`app/artifact_views.py`](../../app/artifact_views.py) e [`tests/replay/test_bundle.py`](../../tests/replay/test_bundle.py) | feito |
| LL-V3-R1-04 | Explorador de registros de pagamento | [`app/data_explorer.py`](../../app/data_explorer.py) e [`tests/app/test_data_explorer.py`](../../tests/app/test_data_explorer.py) | feito |
| LL-V3-R1-05 | Inspetor vinculado de afirmação, veredito e evidência | [`ledgerlens/api/evidence.py`](../../ledgerlens/api/evidence.py) e [`tests/api/test_evidence_api.py`](../../tests/api/test_evidence_api.py) | feito |
| LL-V3-R1-06 | Explorador de arquitetura com âncoras na fonte | [`app/project_view.py`](../../app/project_view.py) e [`tests/app/test_project_view.py`](../../tests/app/test_project_view.py) | feito |
| LL-V3-R1-07 | Testes automatizados de acessibilidade e mobile | [`docs/decisions/ADR-051-the-structural-baseline-and-the-paint-of-the-replay.md`](../decisions/ADR-051-the-structural-baseline-and-the-paint-of-the-replay.md) e [`tests/app/test_composer_layout.py`](../../tests/app/test_composer_layout.py) | feito |

O R1 registra a entrega original. O frontend atual usa Streamlit, conforme o
[ADR-105](../decisions/ADR-105-streamlit-frontend.md).

O frontend consome esquemas de API versionados e nunca reimplementa uma regra de domínio. O Python continua sendo a
autoridade.

## R2: o sandbox

| ID | Tarefa | Evidência | Estado |
|---|---|---|---|
| LL-V3-R2-01 | Comandos de mutação tipados para o sandbox | [`tests/sandbox/test_mutation_jsonschema.py`](../../tests/sandbox/test_mutation_jsonschema.py) e [`tests/sandbox/test_mutation_commit.py`](../../tests/sandbox/test_mutation_commit.py) | feito |
| LL-V3-R2-02 | Fork do snapshot base imutável por sessão | [`tests/sandbox/test_branch_fork.py`](../../tests/sandbox/test_branch_fork.py) | feito |
| LL-V3-R2-03 | Append e projeção idempotentes | [`tests/sandbox/test_branch_events.py`](../../tests/sandbox/test_branch_events.py) e [`tests/sandbox/test_branch_projection.py`](../../tests/sandbox/test_branch_projection.py) | feito |
| LL-V3-R2-04 | Pré-visualização e diff das mutações | [`tests/sandbox/test_mutation_preview.py`](../../tests/sandbox/test_mutation_preview.py) e [`tests/sandbox/test_diff_artifact.py`](../../tests/sandbox/test_diff_artifact.py) | feito |
| LL-V3-R2-05 | Recalcular o oráculo do cenário após a mutação | [`tests/sandbox/test_acceptance_conformance.py`](../../tests/sandbox/test_acceptance_conformance.py) | feito |
| LL-V3-R2-06 | Reset, consistência de hash e tempo de vida | [`tests/sandbox/test_reset.py`](../../tests/sandbox/test_reset.py) e [`tests/sandbox/test_ttl.py`](../../tests/sandbox/test_ttl.py) | feito |
| LL-V3-R2-07 | Isolamento ponta a ponta entre dois visitantes, e o caso de conflito | [`tests/sandbox/test_isolation.py`](../../tests/sandbox/test_isolation.py) e [`tests/sandbox/test_sandbox_api.py`](../../tests/sandbox/test_sandbox_api.py) | feito |

A base pública é imutável: cada visitante recebe um branch isolado e pode resetar de forma determinística. Nada escreve
direto na tabela de domínio; um evento é escrito e o projetor recalcula.

## R3: traga a sua própria chave, por último

| ID | Tarefa | Evidência | Estado |
|---|---|---|---|
| LL-V3-R3-01 | Registro de provedores e a lista de capacidades testadas | [`tests/byok/test_registry.py`](../../tests/byok/test_registry.py) | feito |
| LL-V3-R3-02 | Handle efêmero de segredo, com o caminho de exclusão | [`tests/byok/test_vault.py`](../../tests/byok/test_vault.py) | feito |
| LL-V3-R3-03 | Coordenador de execução com orçamento estrito | [`tests/byok/test_budget.py`](../../tests/byok/test_budget.py) e [`tests/byok/test_live_run.py`](../../tests/byok/test_live_run.py) | feito |
| LL-V3-R3-04 | Server-sent events tipados e cancelamento | [`tests/api/test_byok_api.py`](../../tests/api/test_byok_api.py) | feito |
| LL-V3-R3-05 | Seletor de modelo e um consentimento transparente | [`docs/decisions/ADR-066-the-pages-of-the-live-mode-exist-and-the-readme-was-the-one-that-was-wrong.md`](../decisions/ADR-066-the-pages-of-the-live-mode-exist-and-the-readme-was-the-one-that-was-wrong.md) e [`docs/decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md`](../decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md) | feito |
| LL-V3-R3-06 | Teste de conformidade de tool calling para o provedor | [`tests/byok/test_adapter.py`](../../tests/byok/test_adapter.py) | feito |
| LL-V3-R3-07 | Sanitização da chave e do trace em caso de falha | [`tests/byok/test_vault.py`](../../tests/byok/test_vault.py) e [`tests/api/test_byok_api.py`](../../tests/api/test_byok_api.py) | feito |

O R3 registra a entrega original. O modo ao vivo atual roteia modelos no servidor, conforme o
[ADR-109](../decisions/ADR-109-the-live-run-is-routed-by-the-server-and-the-visitor-chooses-no-model.md).

O BYOK só chega depois que os testes de isolamento por sessão e os testes de sanitização estiverem verdes. A chave fica
no servidor, na sessão, e desaparece na saída.

## Depois do R3

O R4 traz os experimentos comparáveis e a reconciliação do verificador com os denominadores certos; o R5 traz o
deployment com um fallback estático, o hardening de segurança e a medição real de latência e custo. Do R6 em diante são
trilhas de pesquisa: multiagente, memória versionada, execução durável, digital twin, multimodalidade e causalidade,
cada uma com o gate de prova que o pacote define.

As referências públicas das trilhas de pesquisa posteriores identificam suas dependências de engenharia:

| Trilha | Referência pública | Dependência |
|---|---|---|
| Partida a frio | [`docs/decisions/ADR-100-the-guide-of-the-cold-start-is-data-that-names-regions-of-the-reader.md`](../decisions/ADR-100-the-guide-of-the-cold-start-is-data-that-names-regions-of-the-reader.md) | o replay guiado do visitante |
| Mutações do sandbox | [`docs/decisions/ADR-101-the-conformance-of-the-sandbox-runs-over-the-seeded-scenarios-and-the-diff-is-published-as-data.md`](../decisions/ADR-101-the-conformance-of-the-sandbox-runs-over-the-seeded-scenarios-and-the-diff-is-published-as-data.md) | a camada de branches do sandbox |
| Arena pareada | [`docs/evaluation.md`](../evaluation.md) | a comparação pareada das variantes |
| Grafo de evidências | [`docs/decisions/ADR-103-the-evidence-graph-is-a-read-over-the-evidence-of-the-run-and-it-is-never-a-second-verdict.md`](../decisions/ADR-103-the-evidence-graph-is-a-read-over-the-evidence-of-the-run-and-it-is-never-a-second-verdict.md) | a procedência dos bundles publicados |
| Custo e utilidade | [`docs/decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md`](../decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md) | o custo medido de um caso |
| Revisão e aprovação humana | [`docs/review.md`](../review.md) | a fila dos casos que precisam de uma pessoa |
| Estúdio de especialistas | [`docs/decisions/ADR-089-the-studio-stays-off-in-the-shipped-configuration-and-the-comparison-was-registered-before-it-ran.md`](../decisions/ADR-089-the-studio-stays-off-in-the-shipped-configuration-and-the-comparison-was-registered-before-it-ran.md) | uma comparação pareada que mede um ganho |
| Memória versionada | [`docs/memory.md`](../memory.md) | a memória dos casos |
| Laboratório adversarial | [`docs/adversarial-lab.md`](../adversarial-lab.md) | a defesa medida do sandbox |
| Roteamento de inferência | [`docs/routing.md`](../routing.md) | o roteador definido no ADR-078 |
| Execução durável | [`docs/decisions/ADR-092-the-journal-of-a-run-reuses-the-idempotence-of-the-branch-and-a-step-that-is-not-idempotent-is-not-run-again.md`](../decisions/ADR-092-the-journal-of-a-run-reuses-the-idempotence-of-the-branch-and-a-step-that-is-not-idempotent-is-not-run-again.md) | o diário de uma execução |
| Gêmeo digital | [`docs/twin.md`](../twin.md) | o custo medido das operações |
| Extração fundamentada em fontes | [`docs/documents.md`](../documents.md) | as fontes e suas datas |
| Causalidade | [`docs/causal.md`](../causal.md) | a comparação pareada do contrafactual |
| Feedback verificado | [`docs/feedback.md`](../feedback.md) | o veredito do verificador como gate |
| Prova de trabalho | [`docs/proof.md`](../proof.md) | o digest dos artefatos publicados |

O estúdio de especialistas permanece atrás de uma flag até uma comparação pareada com os mesmos casos medir um ganho.
O feedback verificado exige o veredito do verificador determinístico antes de se tornar dado de treinamento.

## Onde está o pacote de design

O pacote público está versionado em [`docs/design/`](../design/ORIGEM.md). O registro de origem documenta seu conteúdo e
integridade. A decisão de procedência está no [ADR-012](../decisions/ADR-012-v3-package-versioned-in-docs-v3.md).

## O que não foi medido

O número econômico central do projeto, o custo por caso resolvido corretamente, **não tem medição**. Todo valor do
pacote é uma premissa, um perfil simulado, ou está rotulado como tal. Antes de qualquer número de custo ou economia ser
publicado, tem que existir uma medição com o denominador certo e uma premissa declarada.

Os números de qualidade que o repositório publica vêm de execuções reais. A reconciliação dos denominadores é a
LL-V3-R0-05 e está feita: a acurácia NLI combinada de 0.786 é medida sobre 70 casos de NLI, os 30 casos de texto do
conjunto de verificação mais os 40 ao vivo, e não sobre os 43 registros do conjunto de verificação. Cada número diz o
que conta em [`docs/verification_sets.md`](../verification_sets.md).
