> Nota de tradução: este arquivo é a tradução em português brasileiro do original em inglês [`README.md`](README.md). O texto em inglês é a fonte da verdade: em caso de divergência entre os dois, prevalece o texto em inglês, conforme o [ADR-016](docs/decisions/ADR-016-brazilian-portuguese-translation-layer.md).

# LedgerLens

[![gate](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml/badge.svg)](https://github.com/erikunha/ledgerlens/actions/workflows/gate.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![LangChain 1.4](https://img.shields.io/badge/langchain-1.4-green)
![runs offline](https://img.shields.io/badge/offline-no%20keys-lightgrey)
[![license MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

Um agente LangChain que investiga reclamações de pagamento. Ele consulta o ledger de transações, busca políticas de operações, compara com uma taxa de câmbio de referência, faz a aritmética em código e verifica cada afirmação da própria resposta contra as evidências que usou. Quando a evidência não é suficiente, a resposta diz o que falta e o caso vai para revisão humana.

[Abrir a demonstração no Hugging Face](https://huggingface.co/spaces/erikunha/ledgerlens). Em **Investigations**, escolha **Use this question** e depois **Send** para investigar o reembolso de TX-2048 sem chave de API. Em **Project details → Evaluation**, veja as respostas avaliadas e as evidências de cada uma.

![Tela Investigações com o reembolso de TX-2048, a pergunta sugerida e a atividade da conta de demonstração](docs/img/streamlit_hero.pt-BR.png)

![A mesma tela em inglês](docs/img/streamlit_hero.png)

## Rodar na sua máquina

Com o Docker em execução, instale o [uv](https://docs.astral.sh/uv/getting-started/installation/) e a [CLI do Supabase](https://supabase.com/docs/guides/local-development/cli/getting-started). Na raiz do repositório, rode:

```bash
bash scripts/run_local.sh
```

O comando inicia o banco PostgreSQL/Supabase local (migrações e dados sintéticos), a API e o portal Streamlit. Você informa a chave da OpenAI na página; `LEDGERLENS_OFFLINE=1` é um modo opcional com respostas roteirizadas e sem custo de tokens.

Abra o endereço indicado no terminal. A primeira execução baixa as dependências do Python e as imagens dos contêineres. O aplicativo usa os dados que acompanham o projeto e dispensa conta na nuvem ou chave de modelo. Em **Investigations**, faça uma pergunta sobre um pagamento. Em **Recordings**, acompanhe uma execução gravada. Em **Case simulator**, explore alterações em uma cópia do razão.

Escolha **PT** no cabeçalho. Abra **Revisão de casos**. O caso **EC-11** começa a rodar na hora, e escolher outro caso o executa. Acompanhe os agentes, confira o reembolso e decida quais conclusões aceitar. [Guia do portal](docs/frontend.md)

O portal abre por padrão em `http://127.0.0.1:55524`. A API do simulador usa a porta `8011` e o banco da demonstração usa a `55622`. Encerre o aplicativo com Ctrl+C. Rode o mesmo comando para reabri-lo com seus dados locais.

Para usar seu próprio Supabase e ativar o LangSmith, siga o [guia dos perfis](docs/demo.md#choose-your-database-and-tracing). Escolha `dev` para o banco local ou `prod` para seu projeto hospedado. Nos dois casos o portal roda na sua máquina.

Para desenvolver, instale as dependências de teste nas versões do projeto e confira os casos de exemplo:

```bash
uv sync --locked --extra dev --extra api --extra app
.venv/bin/python -m pytest -q tests/multiagent/test_profile.py
```

O [guia multiagente](docs/multiagent-investigations.md) descreve a CLI, a revisão humana e os papéis de acesso ao PostgreSQL.

## Por que um agente

O modo LangGraph reúne um investigador, um auditor independente e revisão com retomada pela CLI. Consulte o [guia do modo multiagente](docs/multiagent-investigations.md).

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

## A direção do trabalho

O roadmap deste repositório é o pacote de design importado em [`docs/design/`](docs/design/), e o plano que o executa é [`docs/roadmap-v3.md`](docs/roadmap-v3.md). Quatro coisas andam ao mesmo tempo, e cada uma diz o que já provou e o que ainda não provou.

- **O modelo de cada tarefa é escolhido pela tarefa.** As quatro tarefas do investigador são o plano da investigação, a instrução que lê o ledger, a reescrita da busca de políticas e a resposta com as ferramentas. Quando o roteamento é definido pelo deployment, ele declara a cascata de modelos que pode rodar, do mais leve ao mais capaz, e cada slot pega o modelo mais barato da cascata que cabe na tarefa e que realmente chama as ferramentas quando a tarefa precisa ([ADR-078](docs/decisions/ADR-078-the-model-of-each-slot-is-chosen-by-the-work-it-does.md)). A decisão é escrita antes da execução começar e publicada com a gravação, então quem lê vê qual modelo fez cada parte.
- **Um estúdio de agentes especialistas está sendo construído, e ele é experimental.** O dispatcher dos especialistas, os checkpoints do grafo e o orçamento que os limita estão especificados no [módulo de orquestração](ledgerlens/orchestration/). O plano de um caso, o registo dos especialistas, o dispatcher e o scheduler estão construídos em [`ledgerlens/orchestration/`](ledgerlens/orchestration/), atrás de uma flag que está desligada na configuração publicada, e a comparação que a abriria foi registada antes de correr ([`docs/orchestration/baseline.md`](docs/orchestration/baseline.md)). O sistema principal usa um único agente de investigação, e o estúdio só vira o padrão quando uma comparação pareada sobre os mesmos casos medir um ganho ([ADR-P007](docs/design/adrs/ADR-P007-no-multiagent-by-default.md)). Essa medição ainda não existe, e este README não afirma que ela existe.
- **Roteamento no modo OpenAI.** O GPT-4.1 escreve o SQL. O GPT-4.1 mini planeja a investigação, reformula a busca de políticas, responde e verifica as afirmações. Em três repetições de 31 casos, tanto essa rota quanto o mini sozinho cobriram todos os fatos esperados em 51 de 93 tentativas. [Medição e limites](docs/routing.md).
- **A economia de um coorte é calculada e nunca medida a partir de uma adivinhação.** O custo por caso que foi mesmo resolvido, o dinheiro de uma revisão e a perda que uma decisão errada carrega estão construídos em [`ledgerlens/economics/`](ledgerlens/economics/). O módulo lê os resultados das execuções que já aconteceram e nunca chama um modelo, cada montante é um `Decimal`, e um preço que nunca foi verificado ou uma probabilidade que nunca foi calibrada continua desconhecida e nunca é zero ([ADR-086](docs/decisions/ADR-086-the-economics-module-computes-and-never-calls-a-model-and-an-unknown-stays-unknown.md)).
- **Um caso que precisa de uma pessoa é uma tarefa tipada, e o agente nunca a decide.** A tarefa, a tabela dos seus estados e a rota que toma a decisão estão construídos em [`ledgerlens/review/`](ledgerlens/review/), e a página que diz o que a revisão é e o que ela recusa está em [`docs/review.md`](docs/review.md). A identidade do revisor é a sessão do pedido e nunca o conteúdo do caso, o histórico é só de acréscimo, uma decisão sobre uma revisão desatualizada é um conflito, e uma recusa não revela nada da tarefa. A fila da revisão ainda não existe: o que existe é um simulador dela, cujos padrões são fictícios e cuja capacidade nunca é um plano de equipa ([ADR-087](docs/decisions/ADR-087-the-review-is-a-typed-task-the-identity-of-the-reviewer-is-the-session-and-the-agent-never-decides.md), [ADR-088](docs/decisions/ADR-088-the-queue-of-the-review-is-a-simulation-with-fictional-defaults-and-its-capacity-is-never-a-plan-of-a-team.md), [`docs/queue.md`](docs/queue.md)).

## Arquitetura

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

### Offline, sem chaves

Instale Python 3.12, uv, Docker e a CLI do Supabase. Execute os comandos na raiz do repositório. [uv](https://docs.astral.sh/uv/) · [Desenvolvimento local com Supabase](https://supabase.com/docs/guides/local-development).

```bash
uv sync --extra dev --extra app --extra api --extra comparison --extra deployment
supabase start
supabase migration up --local
export LEDGERLENS_OFFLINE=1
export LEDGERLENS_DATABASE_URL='postgresql://postgres@127.0.0.1:55522/postgres'
export PGPASSWORD=postgres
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

### Aplicativo de demonstração (Streamlit)

A demonstração começa com um reembolso simulado do cliente C-0412. Compare o valor pago com o valor devolvido e investigue o pagamento. **Switch demo account** abre a conta de outro cliente ou lojista. Os lançamentos já mostram datas, tarifas e taxas de câmbio. **Ask about this** prepara uma pergunta editável sobre o lançamento. As ferramentas só consultam os registros da conta selecionada.

Ative **Show the agent trace** para consultar chamadas de ferramentas, citações, verificação das afirmações e encaminhamentos. Essa opção começa desligada. Os casos simulados cobrem reembolsos, cobranças duplicadas, disputas, repasses e transações ausentes.

```bash
uv run uvicorn app.server:portal --host 127.0.0.1 --port 8501
```

### Portal Streamlit

Abra http://localhost:8501. Clique em **Use this question**, revise a pergunta e pressione **Send**. Abra **Explore data** para consultar a base de demonstração completa. O atalho de um pagamento abre os registros e eventos daquela conta. Abra o cálculo gravado para conferir as evidências. **Recordings** funciona sem chave. O indicador mostra se as respostas são simuladas ou usam sua chave. **Use my OpenAI key** abre o painel de configuração. **Project details** explica como o agente funciona e reúne os scores publicados, os dados da avaliação e os comprovantes. Para usar Case simulator e Live, abra outro terminal. Exporte `LEDGERLENS_DATABASE_URL` e `PGPASSWORD` com os mesmos valores da preparação e inicie a API.

```bash
uv run ledgerlens-demo --port 8010
```

[Streamlit](docs/frontend.md)

### Veja a execução

O vídeo abaixo é o app de demonstração rodando online com um modelo real, gravado em 2026-11-11: a pergunta, o trace do agente desenhado ao vivo enquanto o agente trabalha, e a resposta com as citações das fontes usadas.

[Assistir à gravação de 28 segundos (MP4)](docs/img/ledgerlens_demo.mp4)

[docs/demo.md](docs/demo.md) tem as notas da gravação: o modo, o que o vídeo mostra, os números na tela e como ele foi gravado.

### Usar a OpenAI no modo Live

A demonstração local e a hospedada começam com respostas roteirizadas. Em **Investigações**, escolha **Usar minha chave OpenAI** para um caso compatível. Confira preços e limites, confirme o consentimento e clique em **Conectar chave**. Só **Enviar para OpenAI** inicia uma investigação paga. **Voltar à demonstração** mantém a chave disponível para reutilização. **Esquecer chave** remove a credencial da sessão. A chave continua disponível em todas as telas enquanto a página estiver aberta, e um recarregamento a perde. A Revisão de casos continua roteirizada.

Para bloquear o uso de modelos externos, execute `LEDGERLENS_OFFLINE=1 bash scripts/run_local.sh`. Se iniciar o Streamlit e a API separadamente, defina `LEDGERLENS_OFFLINE=0` nos dois processos para oferecer a chave opcional.

## Execução com chave própria

O modo Live usa a API iniciada no guia acima. O servidor Streamlit compartilha uma sessão de API entre Case simulator e Live para cada visitante.

- o Streamlit encaminha a chave para a API com `POST /v1/credentials`. O cofre a mantém em memória: nem arquivo, nem banco de dados, nem log, nem trace, nem URL. A resposta carrega um handle opaco, o provedor e o prazo de validade, e nunca a chave em si;
- a página aberta envia um sinal de vida a cada minuto por `POST /v1/credentials/heartbeat`. Uma chave que ninguém usa e que nenhuma página mantém viva por cinco minutos é descartada, então um recarregamento ou uma aba fechada descarta a chave da página antiga em até cinco minutos, em vez do prazo de uma hora ([ADR-107](docs/decisions/ADR-107-a-reload-of-the-page-drops-the-key-of-the-old-page.md));
- o handle fica preso à sessão do visitante. Um handle de outra sessão é recusado com a mesma mensagem de um handle que nunca existiu;
- a credencial morre quando o visitante a esquece, quando a sessão termina, quando passa o tempo de vida, quando o cofre enche, quando o servidor reinicia ou quando o provedor recusa a chave vezes demais. Uma credencial nunca sobrevive à sessão que a segura;
- o visitante não escolhe modelo: o servidor encaminha cada etapa para um modelo testado da lista, recusa uma rota com modelo sem preço verificado e recusa um pedido que nomeia um modelo (ADR-109);
- a execução é limitada pelos tetos que o visitante define: as chamadas do modelo, as chamadas das ferramentas, os tokens de saída, o relógio de parede e o dinheiro. O contrato também aceita o teto opcional dos tokens de entrada, verificado no plano da execução, antes da chamada, porque o tamanho do pedido é conhecido antes da chamada. O relatório de custo mostra o custo observado e o custo estimado separados, e um modelo cujo preço nunca foi verificado não mostra valor nenhum;
- esquecer a chave tem efeito imediato, e cancelar uma execução interrompe as chamadas que ainda não começaram. Uma chamada que já estava no provedor é um esforço máximo, e a resposta diz isso.

**A divulgação.** Ela viaja em cabeçalhos, porque o contrato do handle não aceita nenhum outro campo:

| Cabeçalho | O que diz |
|---|---|
| `X-LedgerLens-Key-Storage` | a chave não é guardada: ela vive na memória do servidor e a credencial é descartada quando a sessão termina |
| `X-LedgerLens-Billing-Disclosure` | o seu provedor pode cobrar por você as chamadas desta execução |
| `X-LedgerLens-Key-Erasure` | a memória da máquina não pode ser garantida como apagada: o servidor descarta a chave quando a credencial termina, mas nenhum runtime pode prometer que nenhuma cópia do texto da chave sobrevive na memória do interpretador ou em uma swap do sistema operacional |

**A limitação.** O produto nunca escreve a chave em lugar nenhum e a descarta quando a credencial termina, mas ninguém pode prometer que nenhuma cópia do texto da chave sobreviva na memória do interpretador ou em uma swap do sistema operacional. O servidor limpa o que pode e diz em voz alta que não pode prometer o resto.

Enquanto o produto roda offline (`LEDGERLENS_OFFLINE=1`), o modo ao vivo é recusado com um motivo legível, e o replay e o sandbox continuam funcionando exatamente como antes.

## Resultados

Avaliação online: 30 casos, três execuções de cada variante, `gpt-4.1-mini` a temperatura 0. Média [mín, máx] sobre as três execuções.

| Variante | Corretude | Groundedness | Trajetória de ferramentas (equivalente, sem ordem) | Explicação (juiz LLM) | Enviadas para revisão humana (de 30) |
|---|---|---|---|---|---|
| A: chain sem ferramentas | 0.17 [0.17, 0.17] | 0.00 | 0.00 | 0.70 [0.69, 0.72] | 30.0 |
| B: agente ReAct | 0.55 [0.51, 0.58] | 0.00 | 0.68 [0.60, 0.73] | 0.83 [0.80, 0.87] | 29.0 [28, 30] |
| C: agente completo com verificador | 0.82 [0.79, 0.85] | 0.74 [0.71, 0.76] | 0.73 [0.73, 0.73] | 0.79 [0.77, 0.81] | 9.3 [8, 10] |

- O agente completo (C) acerta os fatos com muito mais frequência que a chain sem ferramentas (A) e o agente ReAct (B), e é a única variante cujas respostas estão ancoradas em evidência citada.
- A verificação mantém cerca de dois terços das respostas de C fora da fila de revisão humana. A e B não citam evidência, então toda resposta vai para revisão.
- A trajetória de ferramentas de C chega a 0.73 com a equivalência declarada (ler um registro por id com `query_ledger` ou `get_ledger_record`), abaixo da meta de 0.80.
- No seu conjunto de verificação de 43 casos (`data/eval/verification_set.jsonl`) o verificador acerta todos os vereditos: recall de contradição 1.00, sem falsos positivos. Esse número é o verificador INTEIRO sobre os seus 43 registros, o NLI e as verificações de código juntos, e não a acurácia do NLI da calibração, que é medida sobre 70 casos de NLI. Os 30 casos de texto desse conjunto são o conjunto de ajuste da varredura do [ADR-007](docs/decisions/ADR-007-nli-verification.md), então esta é uma medida sobre os dados em que os limiares foram escolhidos, e não uma generalização para dados nunca vistos: o conjunto reservado do verificador é outro conjunto, declarado com o papel `held_out` ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md), [ADR-059](docs/decisions/ADR-059-the-held-out-set-is-read-by-two-blind-machines-and-adjudicated.md)).
- Nos mesmos 48 casos de verificação, o modelo OpenAI acertou 43 (89,6%) e o DeBERTa acertou 24 (50,0%). O OpenAI marcou duas afirmações como sustentadas e uma como contradita de forma incorreta. [Previsões OpenAI](data/eval/report_openai_verifier.json) · [Resultados DeBERTa](data/eval/report_heldout.json).
- Nas 17 perguntas de política usadas no desenvolvimento, a nova execução da versão de referência resolveu 9, a primeira execução da candidata resolveu 12 e a repetição resolveu 14. A candidata resolveu três de quatro perguntas reformuladas. [Respostas e avaliações](data/eval/reports/policy-resolution-comparison.json).
- Um caso de B falhou em uma execução porque o modelo escreveu um passo ReAct malformado; o harness agora pula esses passos em vez de descartar o caso.
- Trinta casos mostram uma tendência, não significância estatística. São os casos de `data/eval/eval_cases.jsonl`, um conjunto de ajuste deste repositório, então a corretude das três variantes é uma medida do ajuste delas e não uma generalização para dados nunca vistos ([ADR-052](docs/decisions/ADR-052-the-manifest-of-the-eval-datasets.md)). A execução custou cerca de US$ 0.59 a preço de tabela.

O relatório completo está em [`data/eval/report_online.md`](data/eval/report_online.md); o relatório offline, com o modelo scriptado, está em [`data/eval/report_offline.md`](data/eval/report_offline.md).

[`docs/evaluation.md`](docs/evaluation.md) diz o que cada número acima pode afirmar: o papel do conjunto de dados em que ele foi medido, o manifesto que o prende, a política de contaminação, o pino da calibração e o conjunto reservado com o número sobre ele e as três contagens da sua leitura cega.

## Testes e gate

`bash scripts/gate.sh` executa `ruff check` e `pytest -q` com `LEDGERLENS_OFFLINE=1`. É o mesmo comando que o CI executa ([`.github/workflows/gate.yml`](.github/workflows/gate.yml)). Os testes cobrem a guarda de SQL, a calculadora, as ferramentas, o verificador e o escalonamento, os dois integradores com scripts determinísticos, o simulador e a avaliação. Prepare o Supabase e as gravações conforme o [início rápido](#offline-sem-chaves). Rode o gate no mesmo terminal. O CI prepara seu próprio banco de teste.

## Estrutura

```text
ledgerlens/   package: config, schemas, prompts, chains, tools, memory, agents, verify, observability, eval, sim
app/          Streamlit demo portal (LedgerLens Pay) with the Help assistant
scripts/      gate, build_index, fetch_public_data, record_fixtures
data/         policies, fixtures, prebuilt FAISS index, sample, evaluation sets and reports
tests/        pytest suites mirroring the package
docs/         architecture, tools, contracts, the roadmap and decisions (ADRs)
```

## Limitações

- A taxa de câmbio é uma referência do BCE, não a taxa que o adquirente aplicou. O agente diz isso.
- Os pedidos de origem são reais, mas antigos, com datas deslocadas. Chargebacks, settlements, fees e markups são simulados e marcados na coluna `origin`.
- Trinta casos de avaliação mostram uma tendência, não significância estatística.
- O benchmark com FastEmbed mede a recuperação nas perguntas difíceis com e sem reescrita da consulta ([ADR-006](docs/decisions/ADR-006-embeddings-and-index.md)).
- O modelo de NLI costuma marcar frases verdadeiras como sem evidência suficiente, então muitas respostas reais ainda vão para revisão humana. Números, taxas e datas de câmbio são conferidos por código.
- A resposta é produzida por um agente de IA, e uma pessoa revisa os casos que precisam de revisão.
- O modelo de cada tarefa de uma execução é escolhido pela tarefa, e a afirmação de que isso custa menos para a mesma resposta é uma hipótese até a comparação pareada da avaliação medir isso. O estúdio de agentes especialistas é experimental e só vira o padrão se essa comparação medir um ganho ([ADR-P007](docs/design/adrs/ADR-P007-no-multiagent-by-default.md)).
- O agente apenas recomenda. Ele não move dinheiro nem altera registros.
- O modo ao vivo nunca escreve a chave em um arquivo, um log ou um trace e a descarta quando a credencial termina, mas nenhum runtime pode prometer que nenhuma cópia do texto da chave sobrevive na memória do interpretador ou em uma swap do sistema operacional.
- Uma execução ao vivo é paga pelo visitante: o provedor do visitante pode cobrar do visitante pelas chamadas da execução.

## Licença

MIT, consulte [`LICENSE`](LICENSE). As fontes de dados mantêm suas próprias licenças (consulte [`NOTICE`](NOTICE)).
