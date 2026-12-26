# LedgerLens

[![gate](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml/badge.svg)](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-green)
![LangChain](https://img.shields.io/badge/LangChain-1.4-green)
![runs offline](https://img.shields.io/badge/offline-no%20keys-lightgrey)
[![license MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

[English](README.md) · **Português** · [Abrir o portal](https://erikunha-ledgerlens.hf.space/?view=investigations&lang=pt-BR) · [Hugging Face Space](https://huggingface.co/spaces/erikunha/ledgerlens) · [Documentação](docs/README.md)

**Por que uma compra de R$ 566,79 gerou um reembolso de R$ 549,31?** O LedgerLens investiga pagamentos com LangChain, confere as evidências e usa LangGraph para encaminhar conclusões incertas a uma pessoa. As ferramentas consultam o histórico e as políticas. O código calcula os valores com `Decimal`.

## Compare o mesmo reembolso com e sem a cotação de referência

A demonstração usa dados de exemplo e dispensa cadastro e chave de API. Escolha **PT** no cabeçalho.

1. Em [Investigações](https://erikunha-ledgerlens.hf.space/?view=investigations&lang=pt-BR), escolha **Usar esta pergunta** para TX-2048 e clique em **Enviar**. Com a cotação de referência, a resposta explica a diferença de R$ 17,48 em duas parcelas. São R$ 3,40 de variação cambial e R$ 14,08 de margem.
2. Em [Revisão de casos](https://erikunha-ledgerlens.hf.space/?view=review-cases&caso=EC-11&lang=pt-BR), acompanhe o investigador e o auditor no EC-11. Neste cenário, a cotação do BCE está indisponível. O extrato confirma os R$ 17,48, mas falta evidência para separar as parcelas.
3. Selecione **Aprovar parte confirmada** para ler a resposta proposta. Volte sem salvar ou confirme a decisão. A revisão afeta apenas o caso de demonstração.

[Explorar dados](https://erikunha-ledgerlens.hf.space/?view=explore-data&lang=pt-BR) mostra os eventos. [Gravações](https://erikunha-ledgerlens.hf.space/?view=recordings&lang=pt-BR) permite conferir as fontes de cada afirmação. No [Simulador de casos](https://erikunha-ledgerlens.hf.space/?view=case-simulator&lang=pt-BR), altere a taxa em uma cópia privada. [Detalhes do projeto](https://erikunha-ledgerlens.hf.space/?view=project-details&lang=pt-BR) reúne a arquitetura, as avaliações, as evidências e o código.

![Investigações em português com a pergunta sobre TX-2048 e o extrato de exemplo](docs/img/streamlit_hero.pt-BR.png)

<details>
<summary>Ver a interface em inglês</summary>

![Investigações em inglês](docs/img/streamlit_hero.png)

</details>

## Rodar na sua máquina

Com o Docker em execução, instale o [uv](https://docs.astral.sh/uv/getting-started/installation/) e a [CLI do Supabase](https://supabase.com/docs/guides/local-development/cli/getting-started). Na raiz do repositório, rode:

```bash
bash scripts/run_local.sh
```

O comando prepara o PostgreSQL do Supabase local, aplica as migrações, carrega os dados e inicia o portal Streamlit e a API. Na primeira execução, aguarde o download das dependências e das imagens. Abra o endereço impresso no terminal.

| Serviço local | Endereço padrão |
| --- | --- |
| Portal | http://127.0.0.1:55524 |
| API | http://127.0.0.1:8011/openapi.json |
| PostgreSQL | `127.0.0.1:55622` |

Use `Ctrl+C` para encerrar o portal e a API. O banco permanece disponível. Para conferir a inicialização e sair, execute `bash scripts/run_local.sh --check`.

As respostas começam no modo de demonstração. Para bloquear o uso de uma chave OpenAI, execute `LEDGERLENS_OFFLINE=1 bash scripts/run_local.sh`. Para usar seu próprio Supabase ou enviar métricas ao LangSmith, siga o [guia dos perfis](docs/demo.md#choose-your-database-and-tracing). O perfil `dev` inclui a revisão local. O perfil `prod` usa o banco hospedado e inicia cinco páginas na sua máquina. A revisão no servidor requer a [configuração do serviço](docs/demo.md#hosted-demo).

Para desenvolver, instale as dependências de teste nas versões do projeto e confira os casos de exemplo:

```bash
uv sync --locked --extra dev --extra api --extra app
.venv/bin/python -m pytest -q tests/multiagent/test_profile.py
```

O [guia multiagente](docs/multiagent-investigations.md) descreve a CLI, a revisão humana e os papéis de acesso ao PostgreSQL.

## Por que um agente

Um analista de operações de pagamento recebe reclamações como "o reembolso voltou menor", "me cobraram duas vezes" ou "o chargeback não foi lançado". Para responder, ele combina quatro fontes: o ledger de transações, as políticas, uma taxa de câmbio de referência e uma aritmética que não pode dar errado. O caminho muda a cada caso:

- um pedido de status precisa só de SQL;
- um reembolso em outra moeda precisa de SQL, política, taxa de câmbio e aritmética, nessa ordem;
- um pedido ambíguo pede uma pergunta de volta.

Uma chain fixa ou executa todas as etapas todas as vezes, ou deixa casos de fora. O agente escolhe as etapas a partir do pedido e da evidência, e a resposta mostra o que ele escolheu.

## O que ele faz

- Transforma a reclamação em um objeto de triagem validado (Pydantic): intenção, entidades, urgência e um plano passo a passo. A triagem roda antes do agente, e o plano entra no contexto do agente.
- Usa seis ferramentas:
  - `query_ledger`: text-to-SQL em um banco somente leitura, com uma guarda que recusa `UPDATE`, `DROP` e tabelas internas;
  - `get_ledger_record`: a API interna do ledger;
  - `search_policies`: busca de políticas sobre um índice FAISS pré-construído, com reescrita de consulta;
  - `get_reference_fx`: taxas de câmbio de referência do BCE pela API Frankfurter;
  - `calculate`: uma calculadora construída sobre `Decimal`, de modo que os números nunca vêm do modelo;
  - `recall_cases`: memória de casos de longo prazo.
- Mantém a conversa do portal clássico na memória da sessão. O AgentExecutor guarda o [histórico da conversa](docs/conversation-history.md) no PostgreSQL. Os agentes recuperam casos anteriores por significado.
- Verifica as afirmações contra as evidências citadas. A demonstração usa verificações determinísticas. No modo OpenAI, um modelo verifica o texto. O avaliador de NLI também está disponível para avaliar a relação entre texto e evidência. O código confere valores, taxas e datas de câmbio.
- Escala para revisão humana por regra: prazo de disputa perto de expirar, texto suspeito em um registro, fonte de taxa de câmbio fora do ar, afirmações sem evidência.
- Retorna um `InvestigationResult`: a resposta, cada afirmação com sua evidência, um veredito por afirmação (`supported`, `contradicted`, `not_enough_evidence`), o que falta e se a revisão humana é necessária.
- Nunca altera dados. O agente apenas recomenda.

## Arquitetura

| Fluxo | O que acontece | Código e guia |
| --- | --- | --- |
| Investigações | O agente LangChain planeja consultas, chama ferramentas e verifica as afirmações antes de responder. | [Integrador](ledgerlens/agents/integrator.py) · [Ferramentas](docs/tools.md) |
| Revisão de casos | O supervisor LangGraph registra a proposta. Um auditor independente confere as fontes. Se precisar de uma decisão, o fluxo pausa e retoma a partir do estado salvo no PostgreSQL. | [Implementação](ledgerlens/multiagent/) · [Guia multiagente](docs/multiagent-investigations.md) |
| Simulador | A API aplica alterações a uma cópia do cenário. A prévia só vale para os parâmetros e a revisão que a geraram. | [API](docs/api/sandbox.md) · [Portal](docs/frontend.md) |

O [experimento de orquestração](docs/orchestration/comparison.md) compara o investigador clássico com um conjunto de especialistas. Cada variante acertou 22 de 31 casos em uma execução por caso. O estudo avalia uma alternativa ao integrador clássico. A revisão com LangGraph tem um [fluxo próprio](docs/multiagent-investigations.md).

O diagrama abaixo mostra a investigação clássica e o roteamento de perguntas avulsas.

```mermaid
flowchart TB
  U["Analista: CLI ou Streamlit"] --> S["Sessão do analista"]
  S --> T["Triagem: intenção, entidades, plano (Pydantic)"]
  T -->|"plano no contexto"| A["Agente integrador<br/>create_agent: checkpoint<br/>AgentExecutor: histórico de mensagens no Supabase"]
  Q["Pergunta avulsa"] --> R{"Roteador: LLMRouterChain ou equivalente LCEL"}
  R -->|"pergunta de política"| PC["Prompt de política"]
  R -->|"investigação"| IC["Chain de investigação"]
  R -->|"outra"| D["Rota padrão"]
  A --> TL["Ferramentas"]
  TL --> T1["query_ledger: text-to-SQL, só leitura"]
  TL --> T2["get_ledger_record: API interna"]
  TL --> T3["search_policies: FAISS"]
  TL --> T4["get_reference_fx: Frankfurter, BCE"]
  TL --> T5["calculate: Decimal"]
  TL --> T6["recall_cases: memória de casos"]
  A --> V["Verificador: afirmações citadas, números e coerência"]
  V --> O["InvestigationResult com vereditos"]
  O --> W["Gravação na memória de casos"]
```

Uma investigação, passo a passo:

```mermaid
sequenceDiagram
  participant An as Analista
  participant Tr as Triagem
  participant Ag as Agente
  participant Fe as Ferramentas
  participant Ve as Verificador
  An->>Tr: "o reembolso veio menor"
  Tr->>Ag: plano: SQL, política, câmbio, cálculo
  Ag->>Fe: query_ledger, search_policies, get_reference_fx
  Fe-->>Ag: linhas, trechos, taxa (com ids de evidência)
  Ag->>Fe: calculate(diferença)
  Ag->>Ve: resposta com afirmações
  Ve-->>An: afirmações com veredito e o que falta
```

O integrador vem em duas versões com as mesmas ferramentas, o mesmo prompt e o mesmo verificador: `create_agent` (LangChain 1.x, com checkpointer) e `AgentExecutor` com `RunnableWithMessageHistory` sobre um histórico no PostgreSQL do Supabase. As APIs legadas ficam ao lado das equivalentes atuais, para comparação ([ADR-010](docs/decisions/ADR-010-modern-integrator-legacy-as-demonstration.md)).

Os detalhes estão em [`docs/architecture.md`](docs/architecture.md), [`docs/tools.md`](docs/tools.md) e nos [registros de decisão (ADRs)](docs/decisions/). A [auditoria de prontidão para 2027](docs/readiness-2027.md) examina doze áreas do sistema e diz o que cada um ainda precisa provar, com o arquivo e a linha por trás de cada afirmação.

## Dados

Dados públicos reais primeiro, simulação apenas onde nenhuma fonte pública cobre a necessidade ([ADR-009](docs/decisions/ADR-009-public-data-first-simulation-for-gaps.md)):

| Camada | Fonte |
|---|---|
| Pedidos e cancelamentos | UCI Online Retail II (CC BY 4.0) |
| Taxas de câmbio de referência | BCE via Frankfurter v1, conferidas com a taxa PTAX do banco central brasileiro |
| Dias úteis | a biblioteca `holidays` (calendários TARGET e B3) |
| Bandeiras de cartão | lista de BINs CC BY 4.0 |
| Simulado com uma semente fixa | merchants, chargebacks, settlements e fees, markup de câmbio, anomalias plantadas |

Os eventos entram em uma tabela `events` append-only, e um projetor constrói as tabelas que o agente lê. `data/scenarios.json` lista cada anomalia plantada com sua ground truth. As atribuições estão em [`NOTICE`](NOTICE).

## Início rápido

Use esta preparação manual para desenvolver e testar com a CLI do Supabase na porta 55522. O [iniciador da demonstração](#rodar-na-sua-máquina) já prepara seu próprio banco na porta 55622.

### Offline, sem chaves

Instale Python 3.12, uv, Docker e a CLI do Supabase. Execute os comandos na raiz do repositório. [uv](https://docs.astral.sh/uv/) · [Desenvolvimento local com Supabase](https://supabase.com/docs/guides/local-development).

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

No modo offline, o chat segue um roteiro, o HTTP lê respostas gravadas e os dados vêm da amostra versionada. A busca de políticas e casos conta palavras em 64 posições de hash, sem baixar modelos. A busca online usa OpenAI por padrão. Para usar FastEmbed, defina `LEDGERLENS_EMBEDDINGS=fastembed` e construa o índice correspondente. O índice de políticas offline fica em `data/index/policies_offline/`. Para reconstruí-lo, execute `LEDGERLENS_OFFLINE=1 uv run python scripts/build_index.py`.

## Razão e gravações no Supabase

O simulador publica as nove tabelas de cada geração no PostgreSQL. O arquivo `data/ledger.ref.json` contém o identificador da geração. As consultas do agente abrem sete views de pagamentos para a conta selecionada. O PostgreSQL restringe a conexão à leitura. A API lê os eventos da mesma geração e entrega os webhooks em ordem de ingestão.

Com as migrações aplicadas e `LEDGERLENS_DATABASE_URL` exportada para o projeto escolhido, execute os comandos a partir da raiz correspondente.

```bash
uv run python -c 'from ledgerlens.eval.dataset import build_sample_ledger; build_sample_ledger("data/ledger.ref.json")'
uv run python -m scripts.seed_recording_snapshots
uv run python -m scripts.replay_store sync
uv run python -m scripts.replay_store play HASH_DO_MANIFESTO
```

O primeiro comando cria ou recupera a amostra. O segundo importa os dados sintéticos das gravações publicadas. O terceiro imprime o hash de cada manifesto. O último recupera o fluxo de eventos do banco. As gravações históricas conservam o hash dos bytes originais. As novas usam o hash da geração PostgreSQL.

Antes de subir o Docker Compose, prepare o mesmo Supabase local. A API e o portal acessam a porta 55522 da máquina pelo host do Docker. Para selecionar outro projeto, configure `LEDGERLENS_COMPOSE_DATABASE_URL` com uma conexão acessível nos contêineres. O simulador guarda as revisões, os eventos e os recibos dos comandos no mesmo banco. Para usar um PostgreSQL dedicado, configure `LEDGERLENS_SANDBOX_DATABASE_URL` e prepare o esquema com `uv run python -m scripts.apply_sandbox_schema`.

Para importar um histórico antigo em arquivos, pare os processos que gravam nele e preserve o diretório original. Execute `uv run python -m scripts.import_sandbox_branches --source data/runtime/sandbox`. O comando confere os registros antes de confirmar a transação. O perfil `legacy-sandbox` do Compose permite reabrir um volume PostgreSQL antigo.

### Portal Streamlit

Para iniciar os serviços separadamente, siga o [guia da API](docs/frontend.md#connect-the-api). Esse modo usa as portas 8501 e 8010. Para incluir a revisão local, use `bash scripts/run_local.sh`.

Em **Investigações**, ative **Mostrar o rastreamento do agente** para ver as fontes e as verificações. A opção começa desligada. A [gravação de 28 segundos](docs/img/ledgerlens_demo.mp4) mostra uma execução com modelo real em uma versão anterior da interface. O [guia da demonstração](docs/demo.md) explica o resultado.

### Execução com chave própria

A chave é opcional e vale para **Investigações**. A **Revisão de casos** continua com os casos roteirizados.

1. Selecione **Usar minha chave OpenAI**. Leia o aviso de privacidade, preços e limites antes de autorizar a conexão.
2. Use **Conectar chave** e confira o estado da conexão. **Enviar para OpenAI** inicia uma execução que pode gerar cobrança.
3. **Voltar à demonstração** mantém a conexão. **Esquecer chave** encerra a credencial.

O Streamlit encaminha a chave à API. A API guarda o segredo na memória da sessão e devolve um identificador temporário. A chave não entra no banco, nos logs nem nos traces. Recarregar a página inicia outra sessão. Sem atividade ou sinal da página, a chave antiga expira em cinco minutos. O limite total é de uma hora. O descarte da credencial não garante a limpeza física de todas as cópias na memória.

O servidor escolhe o modelo de cada tarefa. Cancelar uma execução impede as próximas chamadas. Uma chamada em andamento ainda pode gerar cobrança. Consulte [configuração e limites](docs/frontend.md#use-your-own-openai-key), [roteamento](docs/routing.md) e [expiração da chave](docs/decisions/ADR-107-a-reload-of-the-page-drops-the-key-of-the-old-page.md).

## Resultados

Avaliação online: 30 casos, três execuções de cada variante, `gpt-4.1-mini` a temperatura 0. Média [mín, máx] sobre as três execuções.

| Variante | Corretude | Groundedness | Trajetória de ferramentas (equivalente, sem ordem) | Explicação (juiz LLM) | Enviadas para revisão humana (de 30) |
|---|---|---|---|---|---|
| A: chain sem ferramentas | 0.17 [0.17, 0.17] | 0.00 | 0.00 | 0.70 [0.69, 0.72] | 30.0 |
| B: agente ReAct | 0.55 [0.51, 0.58] | 0.00 | 0.68 [0.60, 0.73] | 0.83 [0.80, 0.87] | 29.0 [28, 30] |
| C: agente completo com verificador | 0.82 [0.79, 0.85] | 0.74 [0.71, 0.76] | 0.73 [0.73, 0.73] | 0.79 [0.77, 0.81] | 9.3 [8, 10] |

- O agente completo (C) acerta os fatos com muito mais frequência que a chain sem ferramentas (A) e o agente ReAct (B), e é a única variante cujas respostas estão ancoradas em evidência citada.
- A variante A enviou os 30 casos para revisão. A média foi de 29 casos em B e 9,3 em C.
- A trajetória de ferramentas de C chega a 0.73 com a equivalência declarada (ler um registro por id com `query_ledger` ou `get_ledger_record`), abaixo da meta de 0.80.
- No seu conjunto de verificação de 43 casos (`data/eval/verification_set.jsonl`) o verificador acerta todos os vereditos: recall de contradição 1.00, sem falsos positivos. Esse número é o verificador INTEIRO sobre os seus 43 registros, o NLI e as verificações de código juntos, e não a acurácia do NLI da calibração, que é medida sobre 70 casos de NLI. Os 30 casos de texto desse conjunto são o conjunto de ajuste da varredura do [ADR-007](docs/decisions/ADR-007-nli-verification.md), então esta é uma medida sobre os dados em que os limiares foram escolhidos, e não uma generalização para dados nunca vistos: o conjunto reservado do verificador é outro conjunto, declarado com o papel `held_out` ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md), [ADR-059](docs/decisions/ADR-059-the-held-out-set-is-read-by-two-blind-machines-and-adjudicated.md)).
- Nos mesmos 48 casos de verificação, o modelo OpenAI acertou 43 (89,6%) e o DeBERTa acertou 24 (50,0%). O OpenAI marcou duas afirmações como sustentadas e uma como contradita de forma incorreta. [Previsões OpenAI](data/eval/report_openai_verifier.json) · [Resultados DeBERTa](data/eval/report_heldout.json).
- Nas 17 perguntas de política usadas no desenvolvimento, a nova execução da versão de referência resolveu 9, a primeira execução da candidata resolveu 12 e a repetição resolveu 14. A candidata resolveu três de quatro perguntas reformuladas. [Respostas e avaliações](data/eval/reports/policy-resolution-comparison.json).
- Um caso de B falhou em uma execução porque o modelo escreveu um passo ReAct malformado; o harness agora pula esses passos em vez de descartar o caso.
- Trinta casos mostram uma tendência, não significância estatística. São os casos de `data/eval/eval_cases.jsonl`, um conjunto de ajuste deste repositório, então a corretude das três variantes é uma medida do ajuste delas e não uma generalização para dados nunca vistos ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md)). A execução custou cerca de US$ 0.59 a preço de tabela.

O relatório completo está em [`data/eval/report_online.md`](data/eval/report_online.md); o relatório offline, com o modelo scriptado, está em [`data/eval/report_offline.md`](data/eval/report_offline.md).

[`docs/evaluation.md`](docs/evaluation.md) diz o que cada número acima pode afirmar: o papel do conjunto de dados em que ele foi medido, o manifesto que o prende, a política de contaminação, o pino da calibração e o conjunto reservado com o número sobre ele e as três contagens da sua leitura cega.

## Testes e gate

Prepare o [ambiente local de desenvolvimento](#offline-sem-chaves) e use um banco de testes descartável. O [fluxo de integração contínua](.github/workflows/gate.yml) documenta os bancos e as variáveis necessárias para a suíte completa.

```bash
bash scripts/gate.sh
bash scripts/gate_web.sh
```

O primeiro comando executa o Ruff, os testes offline e as verificações dos dados publicados. O segundo testa a interface, as interações e os artefatos que o portal oferece.

## Estrutura

- [Portal](app/) e [serviços Python](ledgerlens/) com [agentes de revisão](ledgerlens/multiagent/).
- [Migrações](supabase/migrations/), [dados e avaliações](data/) e [gravações publicadas](site/).
- [Comandos](scripts/), [testes](tests/) e [documentação](docs/README.md).

## Limitações

- A taxa de câmbio é uma referência do BCE, não a taxa que o adquirente aplicou. O agente diz isso.
- Os pedidos de origem são reais, mas antigos, com datas deslocadas. Chargebacks, settlements, fees e markups são simulados e marcados na coluna `origin`.
- Trinta casos de avaliação mostram uma tendência, não significância estatística.
- O benchmark com FastEmbed mede a recuperação nas perguntas difíceis com e sem reescrita da consulta ([ADR-006](docs/decisions/ADR-006-embeddings-and-index.md)).
- O modelo de NLI costuma marcar frases verdadeiras como sem evidência suficiente, então muitas respostas reais ainda vão para revisão humana. Números, taxas e datas de câmbio são conferidos por código.
- A resposta é produzida por um agente de IA, e uma pessoa revisa os casos que precisam de revisão.
- O agente recomenda ações. A revisão registra uma decisão e o simulador muda apenas uma cópia dos dados. Nenhum dos dois movimenta dinheiro.

## Licença

MIT, consulte [`LICENSE`](LICENSE). As fontes de dados mantêm suas próprias licenças (consulte [`NOTICE`](NOTICE)).
