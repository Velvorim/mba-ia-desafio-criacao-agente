"""API do assistente do Residencial Aurora.

Subir:  uv run uvicorn api:app --port 8000
"""

import asyncio
import logging
from collections import defaultdict

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException  # noqa: E402
from google.adk import Runner  # noqa: E402
from google.adk.agents.run_config import RunConfig  # noqa: E402
from google.adk.sessions import Session  # noqa: E402
from google.adk.sessions.sqlite_session_service import SqliteSessionService  # noqa: E402
from google.genai import types  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from aurora import db  # noqa: E402
from aurora.agent import app as adk_app  # noqa: E402

CONFIRMACAO = "adk_request_confirmation"
logger = logging.getLogger("aurora")

db.ESTADO.mkdir(exist_ok=True)
session_service = SqliteSessionService(str(db.ESTADO / "sessoes.db"))
runner = Runner(app=adk_app, session_service=session_service)
app = FastAPI(title="Assistente do Residencial Aurora")

# Uma execução por vez em cada sessão: duas requisições na mesma sessão não
# disputam a mesma confirmação. Sessões diferentes rodam em paralelo.
# ponytail: lock em memória, vale para um processo só do uvicorn.
# O lock só é criado depois que a sessão existe (404 não cria lock).
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class NovaSessao(BaseModel):
    apartamento: str


class Mensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


async def _sessao(session_id: str) -> Session:
    apartamento = db.apartamento_da_sessao(session_id)
    sessao = apartamento and await session_service.get_session(
        app_name=adk_app.name, user_id=apartamento, session_id=session_id
    )
    if not sessao:
        raise HTTPException(404, "Sessão não encontrada.")
    return sessao


def _pendentes(sessao: Session) -> list[dict]:
    """Pedidos de confirmação do ADK ainda sem resposta nesta sessão."""
    pendentes: dict[str, dict] = {}
    for evento in sessao.events:
        for fc in evento.get_function_calls():
            if fc.name == CONFIRMACAO and fc.id:
                confirmacao = (fc.args or {}).get("toolConfirmation") or {}
                detalhes = dict(confirmacao.get("payload") or {})
                pendentes[fc.id] = {
                    "id": fc.id,
                    "acao": detalhes.pop("acao", (fc.args or {}).get("originalFunctionCall", {}).get("name", "")),
                    "detalhes": detalhes,
                }
        for fr in evento.get_function_responses():
            if fr.name == CONFIRMACAO:
                pendentes.pop(fr.id, None)
    return list(pendentes.values())


async def _executar(sessao: Session, conteudo: types.Content) -> dict:
    textos: list[str] = []
    executou_tool = False
    try:
        async for evento in runner.run_async(user_id=sessao.user_id, session_id=sessao.id, new_message=conteudo,
                                              run_config=RunConfig(max_llm_calls=20)):
            if evento.author != "user" and evento.content and not evento.partial:
                textos += [p.text for p in evento.content.parts or [] if p.text and not p.thought]
                executou_tool |= any(fr.name != "transfer_to_agent" for fr in evento.get_function_responses())
    except Exception:
        logger.exception("falha ao executar o agente na sessão %s", sessao.id)
        if not executou_tool:
            raise HTTPException(503, "O assistente está indisponível no momento. Tente novamente.")
        # A tool já gravou (ex.: reserva aprovada) e só a redação da resposta falhou:
        # 503 esconderia uma ação feita, e o reenvio receberia 409. Responde 200.
        textos = ["Sua solicitação foi processada, mas não consegui redigir a resposta agora. "
                  "Pergunte pelas suas reservas ou visitantes para conferir."]
    atualizada = await _sessao(sessao.id)
    return {"resposta": "\n".join(textos).strip(), "confirmacoes_pendentes": _pendentes(atualizada)}


@app.post("/sessoes", status_code=201)
async def criar_sessao(body: NovaSessao):
    if body.apartamento not in db.APARTAMENTOS:
        raise HTTPException(422, "Apartamento inexistente.")
    sessao = await session_service.create_session(app_name=adk_app.name, user_id=body.apartamento)
    db.registrar_sessao(sessao.id, body.apartamento)
    return {"session_id": sessao.id}


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, body: Mensagem):
    await _sessao(session_id)
    async with _locks[session_id]:
        sessao = await _sessao(session_id)
        return await _executar(sessao, types.Content(role="user", parts=[types.Part.from_text(text=body.texto)]))


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, body: RespostaConfirmacao):
    await _sessao(session_id)
    async with _locks[session_id]:
        sessao = await _sessao(session_id)
        if body.id not in {p["id"] for p in _pendentes(sessao)}:
            raise HTTPException(409, "Não existe confirmação pendente com esse id nesta sessão.")
        resposta = types.Part(function_response=types.FunctionResponse(
            id=body.id, name=CONFIRMACAO, response={"confirmed": body.confirmado},
        ))
        return await _executar(sessao, types.Content(role="user", parts=[resposta]))


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str):
    sessao = await _sessao(session_id)
    return [e.model_dump(mode="json", exclude_none=True) for e in sessao.events]


@app.get("/apartamentos/{apartamento}/reservas")
def reservas(apartamento: str):
    return db.reservas_do_apartamento(apartamento)


@app.get("/apartamentos/{apartamento}/visitantes")
def visitantes(apartamento: str):
    return db.visitantes_do_apartamento(apartamento)
