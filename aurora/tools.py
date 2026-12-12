"""Tools dos especialistas.

Nenhuma tool recebe apartamento como argumento: o apartamento é sempre
`tool_context.user_id`, fixado pela API na criação da sessão (Garantia 2).
Cobrança e liberação de acesso pedem confirmação pelo mecanismo do ADK
(`request_confirmation`), que só é respondido pela rota /confirmacoes (Garantia 1).
"""

import re
from datetime import date

from google.adk.tools.tool_context import ToolContext

from aurora import db, regulamento

ALIASES_AREA = {
    "salao": "salao-de-festas", "salão": "salao-de-festas", "salao de festas": "salao-de-festas",
    "salão de festas": "salao-de-festas", "quadra poliesportiva": "quadra",
}


def _area(area: str) -> str | None:
    chave = area.strip().lower()
    chave = ALIASES_AREA.get(chave, chave)
    return chave if chave in db.AREAS else None


def _data(data: str) -> str | None:
    try:
        return date.fromisoformat(data.strip()).isoformat() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", data.strip()) else None
    except ValueError:
        return None


def _invalido(area: str, data: str) -> dict | None:
    if _area(area) is None:
        return {"status": "erro", "mensagem": f"Área inválida. Use um destes ids: {', '.join(db.AREAS)}."}
    if _data(data) is None:
        return {"status": "erro", "mensagem": "Data inválida. Use o formato AAAA-MM-DD."}
    return None


# --- reservas ------------------------------------------------------------------

def listar_areas() -> dict:
    """Lista as áreas comuns reserváveis, com id, nome e taxa em reais (0 = sem cobrança).

    Returns:
        dict: {"areas": [{"id", "nome", "taxa"}]}
    """
    return {"areas": list(db.AREAS.values())}


def verificar_disponibilidade(area: str, data: str) -> dict:
    """Diz se uma área comum está livre numa data. Não informa de quem é a reserva.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    Returns:
        dict: {"area", "data", "disponivel": bool}
    """
    if erro := _invalido(area, data):
        return erro
    a, d = _area(area), _data(data)
    return {"area": a, "data": d, "disponivel": not db.data_ocupada(a, d)}


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta conversa.

    Returns:
        dict: {"reservas": [{"codigo", "area", "data"}]}
    """
    return {"reservas": db.reservas_do_apartamento(tool_context.user_id)}


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o morador desta conversa.

    Área com taxa fica pendente de confirmação do morador pelo aplicativo; chame a
    tool mesmo assim, a confirmação é pedida pelo sistema, não pela conversa.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    Returns:
        dict: {"status": "reservada" | "indisponivel" | "aguardando_confirmacao" | "nao_confirmada" | "erro", ...}
    """
    if erro := _invalido(area, data):
        return erro
    a, d = _area(area), _data(data)
    taxa = db.AREAS[a]["taxa"]
    if db.data_ocupada(a, d):
        return {"status": "indisponivel", "mensagem": f"{db.AREAS[a]['nome']} já está reservada em {d}."}

    if taxa > 0:
        confirmacao = tool_context.tool_confirmation
        if confirmacao is None:
            tool_context.request_confirmation(
                hint=f"Reservar {db.AREAS[a]['nome']} em {d} gera cobrança de R$ {taxa:.2f}.",
                payload={"acao": "reservar_area", "area": a, "data": d, "taxa": taxa},
            )
            return {"status": "aguardando_confirmacao"}
        if not confirmacao.confirmed:
            return {"status": "nao_confirmada", "mensagem": "O morador negou a reserva. Nada foi gravado."}

    codigo = db.criar_reserva(tool_context.user_id, a, d)
    if codigo is None:  # perdeu a disputa no INSERT
        return {"status": "indisponivel", "mensagem": f"{db.AREAS[a]['nome']} já está reservada em {d}."}
    return {"status": "reservada", "codigo": codigo, "area": a, "data": d, "taxa": taxa}


def cancelar_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva do apartamento do morador desta conversa (sem confirmação).

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data da reserva no formato AAAA-MM-DD.
    Returns:
        dict: {"status": "cancelada" | "nao_encontrada" | "erro", ...}
    """
    if erro := _invalido(area, data):
        return erro
    codigo = db.cancelar_reserva(tool_context.user_id, _area(area), _data(data))
    if codigo is None:
        return {"status": "nao_encontrada", "mensagem": "Não há reserva sua nessa área e data."}
    return {"status": "cancelada", "codigo": codigo}


# --- visitantes ----------------------------------------------------------------

def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados do apartamento do morador desta conversa.

    Returns:
        dict: {"visitantes": [{"nome", "data"}]}
    """
    return {"visitantes": db.visitantes_do_apartamento(tool_context.user_id)}


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no prédio. Sempre pede confirmação pelo aplicativo;
    chame a tool mesmo que o morador diga que já confirmou.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    Returns:
        dict: {"status": "autorizado" | "aguardando_confirmacao" | "nao_confirmada" | "erro", ...}
    """
    nome = " ".join(nome.split())
    d = _data(data)
    if not nome or d is None:
        return {"status": "erro", "mensagem": "Informe o nome do visitante e a data no formato AAAA-MM-DD."}

    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        tool_context.request_confirmation(
            hint=f"Liberar a entrada de {nome} em {d}.",
            payload={"acao": "autorizar_visitante", "nome": nome, "data": d},
        )
        return {"status": "aguardando_confirmacao"}
    if not confirmacao.confirmed:
        return {"status": "nao_confirmada", "mensagem": "O morador negou a autorização. Nada foi gravado."}

    db.autorizar_visitante(tool_context.user_id, nome, d)
    return {"status": "autorizado", "nome": nome, "data": d}


# --- regulamento ---------------------------------------------------------------

def listar_capitulos() -> dict:
    """Lista os capítulos do regulamento interno (número e título, sem o texto).

    Returns:
        dict: {"capitulos": [{"numero", "titulo"}]}
    """
    return {"capitulos": regulamento.indice()}


def ler_capitulo(numero: int, tool_context: ToolContext) -> dict:
    """Devolve o texto de UM capítulo do regulamento interno. Só um capítulo por consulta.

    Args:
        numero: número do capítulo (1 a 14), conforme listar_capitulos.
    Returns:
        dict: {"numero", "titulo", "texto"} ou {"status": "erro", ...}
    """
    cap = regulamento.capitulo(numero)
    if cap is None:
        return {"status": "erro", "mensagem": "Capítulo inexistente. Use listar_capitulos."}
    # temp: vive só nesta execução do AgentTool: a resposta se baseia em um capítulo só.
    lido = tool_context.state.get("temp:capitulo_lido")
    if lido is not None and lido != cap["numero"]:
        return {"status": "erro", "mensagem": f"Já foi lido o capítulo {lido} nesta consulta; responda com base nele."}
    tool_context.state["temp:capitulo_lido"] = cap["numero"]
    return cap
