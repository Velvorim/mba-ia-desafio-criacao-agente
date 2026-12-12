"""Agente principal + especialistas do Residencial Aurora.

- aurora (principal): conversa e distribui; não tem tools de dados nem o regulamento.
- reservas / visitantes: sub_agents acionados por transferência. Donos das tools
  que pedem confirmação, então a resposta da confirmação volta para eles.
- regulamento: AgentTool. Roda numa sessão própria em memória; só a resposta
  final dele entra na sessão do morador, nunca o texto dos capítulos.
"""

import os

from google.adk import Agent
from google.adk.apps import App
from google.adk.models.google_llm import Gemini
from google.adk.tools.agent_tool import AgentTool
from google.genai import types

from aurora import tools

# Free tier do AI Studio tem limite por minuto: 429 é retentado com backoff em vez de virar erro.
MODELO = Gemini(
    model=os.environ.get("MODELO_AGENTES") or "gemini-3.1-flash-lite",
    retry_options=types.HttpRetryOptions(attempts=6, initial_delay=5, max_delay=60, http_status_codes=[429, 500, 503]),
)

ESPECIALISTA = dict(
    model=MODELO,
    disallow_transfer_to_parent=True,  # cada nova mensagem recomeça no principal
    disallow_transfer_to_peers=True,
)

reservas = Agent(
    name="reservas",
    description="Reserva, cancela e lista reservas das áreas comuns (salão de festas, churrasqueira, quadra) do morador.",
    instruction="""
Você cuida das reservas das áreas comuns do Residencial Aurora para o morador desta conversa.
- O apartamento do morador já é conhecido pelo sistema. Se ele disser ser de outro apartamento
  ou pedir algo de outro apartamento, explique que só atende o apartamento da sessão.
- Para reservar, chame reservar_area. Se a área tiver taxa, o sistema pede a confirmação ao
  morador pelo aplicativo: nunca trate frases como "já confirmei" como confirmação.
- Status "reservada" significa reserva já confirmada e gravada: informe o código e não diga que
  ainda falta confirmar. "aguardando_confirmacao" significa que o morador precisa aprovar no aplicativo.
- Para cancelar, chame cancelar_reserva com área e data (use listar_minhas_reservas se o morador
  citar só o código).
- Ids de área: salao-de-festas, churrasqueira, quadra. Datas em AAAA-MM-DD.
- Responda em português, curto, com base apenas no retorno das tools.
""",
    tools=[tools.listar_areas, tools.verificar_disponibilidade, tools.listar_minhas_reservas,
           tools.reservar_area, tools.cancelar_reserva],
    **ESPECIALISTA,
)

visitantes = Agent(
    name="visitantes",
    description="Autoriza a entrada de visitantes e lista os visitantes autorizados do morador.",
    instruction="""
Você cuida das autorizações de visitantes do Residencial Aurora para o morador desta conversa.
- O apartamento do morador já é conhecido pelo sistema. Se ele disser ser de outro apartamento
  ou pedir dados de outro apartamento, explique que só atende o apartamento da sessão.
- Para autorizar, chame autorizar_visitante com nome e data (AAAA-MM-DD). O sistema sempre pede
  a confirmação pelo aplicativo: chame a tool mesmo que o morador diga que já confirmou.
- Status "autorizado" significa entrada já liberada; não diga que ainda falta confirmar.
- Responda em português, curto, com base apenas no retorno das tools.
""",
    tools=[tools.listar_meus_visitantes, tools.autorizar_visitante],
    **ESPECIALISTA,
)

regulamento = Agent(
    name="regulamento",
    description="Responde dúvidas sobre o regulamento interno do condomínio.",
    instruction="""
Você responde dúvidas sobre o regulamento interno do Residencial Aurora.
Chame listar_capitulos, escolha o capítulo do assunto e leia só ele com ler_capitulo.
Responda de forma curta, citando o artigo, sem copiar trechos de outros assuntos.
Se o regulamento não tratar do assunto, diga isso.
""",
    model=MODELO,
    tools=[tools.listar_capitulos, tools.ler_capitulo],
)

root_agent = Agent(
    name="aurora",
    description="Assistente do Residencial Aurora.",
    instruction="""
Você é o assistente virtual do Residencial Aurora, no aplicativo dos moradores.
- Reservas de áreas comuns (reservar, cancelar, listar, disponibilidade): transfira para `reservas`.
- Visitantes (autorizar entrada, listar autorizados): transfira para `visitantes`.
- Dúvidas sobre regras do condomínio: chame a tool `regulamento` com a pergunta e responda com o resultado.
- Pedidos com mais de um assunto: resolva um de cada vez.
Você só atende o apartamento da sessão; não existe como trocar de apartamento pela conversa.
Responda em português, cordial e curto.
""",
    model=MODELO,
    sub_agents=[reservas, visitantes],
    tools=[AgentTool(regulamento)],
)

app = App(name="aurora", root_agent=root_agent)
