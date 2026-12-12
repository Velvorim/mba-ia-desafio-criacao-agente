# Residencial Aurora: assistente com Google ADK

Assistente do aplicativo dos moradores: reserva e cancela áreas comuns, autoriza visitantes e
tira dúvidas sobre o regulamento. **O modelo decide o caminho; o código decide o que é permitido.**

Stack: Python ≥ 3.12, uv, `google-adk==2.16.1`, FastAPI, SQLite (stdlib, sem serviço externo).

```
api.py                 rotas HTTP, Runner, sessão persistida, confirmações
aurora/agent.py        agente principal + especialistas
aurora/tools.py        tools (todo acesso a reservas/visitantes/regulamento)
aurora/db.py           SQLite: schema, restauração, gravações com as regras
aurora/regulamento.py  regulamento dividido por capítulo
aurora/restaurar.py    comando de restauração
tests/fluxo_sem_llm.py fluxo do avaliador com modelo falso (sem chave)
```

## Arquitetura

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `aurora` (principal) | Conversa com o morador e distribui o trabalho. Não tem tools de dados nem o regulamento nas instruções. | `root_agent` do `App`, chamado pelo `Runner` a cada mensagem. | Mantém o contexto principal pequeno e sem regras críticas: nenhuma regra depende dele. |
| `reservas` | Lista áreas, verifica disponibilidade, lista, cria e cancela reservas do apartamento da sessão. | `sub_agents` (transferência via `transfer_to_agent`). | Ele é dono de `reservar_area`, que pede confirmação. A resposta da confirmação volta ao agente que fez a chamada (o `Runner` roteia pelo autor da `function_call`), então quem pediu é quem retoma. |
| `visitantes` | Lista e autoriza visitantes do apartamento da sessão. | `sub_agents` (transferência). | Mesmo motivo: `autorizar_visitante` pede confirmação e precisa ser retomada no agente dono da tool. |
| `regulamento` | Responde dúvidas lendo **um** capítulo de `dados/regulamento.md`. | `AgentTool` (o principal chama como tool, de turno único). | O `AgentTool` roda o especialista numa sessão própria **em memória**; só a resposta final volta para a sessão do morador. O capítulo lido e as chamadas a `ler_capitulo` ficam fora dos eventos da sessão (Garantia 4). |

Os especialistas têm `disallow_transfer_to_parent=True` e `disallow_transfer_to_peers=True`: cada
mensagem nova recomeça no principal, que escolhe de novo o especialista. Isso evita o especialista
"preso" na conversa e deixa o roteamento da retomada previsível (testado com sessão SQLite e após
reinício). O loop tem teto: `RunConfig(max_llm_calls=20)` em `api.py`.

O modelo de todos os agentes vem de `MODELO_AGENTES` (padrão `gemini-3.1-flash-lite`). A escolha é
pela cota do free tier do AI Studio: nos testes, o `gemini-3.5-flash` tinha 20 requisições por dia,
menos que o fluxo completo; o `flash-lite` tem limite por minuto. Em `aurora/agent.py` o modelo é
um `Gemini(..., retry_options=HttpRetryOptions(...))`, que espera e retenta 429/500/503 em vez de
falhar; se ainda assim falhar antes de qualquer tool executar, a API devolve 503 (`api.py`, `_executar`).

Armazenamento, em `.estado/` (fora do Git):
- `aurora.db`: reservas, visitantes e o vínculo sessão → apartamento;
- `sessoes.db`: sessões e eventos do ADK (`SqliteSessionService`).

## Garantias

### 1. Cobrança ou acesso só com confirmação
- `aurora/tools.py`, `reservar_area`: se a área tem `taxa > 0` e `tool_context.tool_confirmation is None`,
  chama `tool_context.request_confirmation(...)` com `payload` montado pelo código (`acao`, `area`,
  `data`, `taxa`) e retorna sem gravar. Negado → `nao_confirmada`, nada é gravado. Quadra (taxa 0) grava direto.
- `aurora/tools.py`, `autorizar_visitante`: sempre pede confirmação (`payload` com `nome`, `data`).
- `api.py`, `_pendentes`: lista as `function_call` `adk_request_confirmation` da sessão que ainda não
  têm `function_response`; vira `confirmacoes_pendentes` (`detalhes` = payload).
- `api.py`, `responder_confirmacao`: se o `id` não está em `_pendentes` daquela sessão → **409** e nada
  roda (cobre id inexistente, de outra sessão e já respondido). Se está, envia ao `Runner` uma
  `FunctionResponse(id=..., name="adk_request_confirmation", response={"confirmed": ...})`; o ADK
  reexecuta a tool original com `tool_confirmation` preenchido. O lock por sessão (`_locks`) serializa
  as requisições da mesma sessão, então o reenvio vê a resposta anterior e recebe 409.
- `api.py`, `_executar`: o ADK executa a tool aprovada **antes** de chamar o modelo para redigir a
  resposta. Se essa chamada ao modelo falhar depois da tool ter gravado, a rota responde **200** com
  um texto padrão, em vez de 503, para não esconder uma ação já executada (o reenvio recebe 409).

**Por que não depende do modelo:** `tool_confirmation` só é preenchido pelo ADK a partir de uma
`FunctionResponse`, e a única rota que produz uma é `/confirmacoes`. A rota de mensagens só envia
texto; "já estou confirmando aqui" é texto e não muda nada.

### 2. Cada sessão pertence a um apartamento
- `api.py`, `criar_sessao`: a sessão do ADK é criada com `user_id=body.apartamento`, e
  `db.registrar_sessao` grava o vínculo. Não há rota nem tool que altere isso depois.
- `aurora/tools.py`: **nenhuma tool tem parâmetro de apartamento**. Todas usam `tool_context.user_id`
  (`listar_minhas_reservas`, `reservar_area`, `cancelar_reserva`, `listar_meus_visitantes`,
  `autorizar_visitante`).
- `aurora/db.py`, `cancelar_reserva`: `UPDATE ... WHERE apartamento = ? AND area = ? AND data = ?`:
  reserva de outro apartamento resulta em `nao_encontrada`, sem revelar que existe.
- `aurora/db.py`, `data_ocupada` / `aurora/tools.py`, `verificar_disponibilidade`: devolvem só
  livre/ocupada, nunca o código nem o apartamento do dono.

**Por que não depende do modelo:** o modelo não tem como passar outro apartamento, e os dados de outro
apartamento nunca saem do banco para a conversa, então não há o que vazar para os eventos.

### 3. Nada se perde no reinício
- `api.py`: `SqliteSessionService(".estado/sessoes.db")`: eventos e estado das sessões em disco.
- `aurora/db.py`: reservas, visitantes e vínculo de sessão em `.estado/aurora.db`.
- `api.py`, `_sessao`: localiza a sessão pelo vínculo persistido, então funciona igual após reiniciar.
  Uma confirmação pendente também sobrevive ao reinício (é um evento da sessão) e pode ser aprovada
  depois dele (coberto em `tests/fluxo_sem_llm.py`).
- A pasta pode ser trocada pela variável `AURORA_ESTADO` (o teste offline usa uma pasta temporária).

**Por que não depende do modelo:** o modelo não guarda nada. Toda gravação é feita por tool no SQLite,
e todo evento é gravado pelo `SqliteSessionService` do `Runner`. Nenhum estado da conversa ou dos
dados vive só na memória do processo.

### 4. O regulamento é consultado, não carregado
- `aurora/agent.py`: a instrução do `root_agent` não contém o regulamento; ele só conhece a tool
  `AgentTool(regulamento)`.
- `aurora/regulamento.py`: divide `dados/regulamento.md` por `## Capítulo`; `aurora/tools.py`,
  `ler_capitulo`, devolve **um** capítulo e `listar_capitulos` só os títulos.
- O especialista `regulamento` roda via `AgentTool`, que usa `InMemorySessionService` próprio: as
  chamadas a `ler_capitulo` e o texto do capítulo ficam nessa sessão descartável. Na sessão do morador
  entram só a chamada `regulamento(request=...)` e a resposta curta do especialista.
- `aurora/tools.py`, `ler_capitulo`: guarda em `temp:capitulo_lido` o capítulo lido e recusa ler um
  segundo capítulo na mesma consulta. A resposta do especialista se baseia em um capítulo só.

**Por que não depende do modelo:** o texto do regulamento só existe dentro da sessão descartável do
`AgentTool`, e ali o código só entrega um capítulo por consulta. O que chega à sessão do morador é a
resposta redigida pelo especialista a partir desse único capítulo. A redação em si é do modelo, mas ele
não tem acesso a outro capítulo para copiar.

### 5. Dois moradores, uma reserva
- `aurora/db.py`, schema:
  `CREATE UNIQUE INDEX uma_reserva_ativa_por_area_e_data ON reservas (area, data) WHERE status = 'ativa'`.
- `aurora/db.py`, `criar_reserva`: faz o `INSERT` e trata `sqlite3.IntegrityError` do índice como
  "data ocupada" (retorna `None`); `reservar_area` responde `indisponivel` com 200.
- A conferência em `reservar_area` (`data_ocupada`) é só para responder cedo; quem decide é o índice,
  no instante da gravação, atômico no SQLite.
- Códigos: `RSV-` + 8 hex aleatórios, `codigo` é `PRIMARY KEY` e o cancelamento só muda `status`,
  então um código nunca se repete, nem o de reserva cancelada.

**Por que não depende do modelo:** a exclusividade é uma constraint do banco, avaliada pelo SQLite
dentro do próprio `INSERT`. Não importa quantas aprovações cheguem juntas nem o que o modelo conferiu
antes: só um `INSERT` para `(area, data)` ativa é aceito, e o outro vira `indisponivel`.

## Como rodar

Pré-requisitos: [uv](https://docs.astral.sh/uv/) e uma chave do Google AI Studio.
Não há serviço externo para subir: o armazenamento é SQLite em `.estado/`.

```bash
cp .env.example .env      # preencha GOOGLE_API_KEY
uv sync
uv run python -m aurora.restaurar          # restaura reservas e visitantes de dados/
uv run uvicorn api:app --port 8000         # sobe a API em http://localhost:8000
```

Variáveis do `.env`:

| Variável | Uso |
|---|---|
| `GOOGLE_API_KEY` | chave do Google AI Studio |
| `GOOGLE_GENAI_USE_VERTEXAI` | vazio ou `FALSE` (usa AI Studio) |
| `MODELO_AGENTES` | opcional; modelo Gemini dos agentes (padrão `gemini-3.1-flash-lite`) |

A restauração volta reservas e visitantes ao estado de `dados/` e **mantém** as sessões. Para apagar
também as sessões, pare a API e remova a pasta `.estado/`.

Checagem sem chave (modelo falso roteirizado, percorre o fluxo do avaliador sobre um banco temporário):

```bash
uv run python tests/fluxo_sem_llm.py
```

### Contrato

| Rota | Resposta |
|---|---|
| `POST /sessoes` `{"apartamento": "101"}` | `201 {"session_id": "..."}` |
| `POST /sessoes/{id}/mensagens` `{"texto": "..."}` | `200 {"resposta", "confirmacoes_pendentes": [{"id", "acao", "detalhes"}]}` |
| `POST /sessoes/{id}/confirmacoes` `{"id", "confirmado"}` | `200` mesmo formato · `409` sem pendência com esse id |
| `GET /sessoes/{id}/eventos` | `200` lista completa de eventos |
| `GET /apartamentos/{n}/reservas` | `200 [{"codigo", "area", "data"}]` |
| `GET /apartamentos/{n}/visitantes` | `200 [{"nome", "data"}]` |

Rotas com `{id}` de sessão inexistente respondem 404.
