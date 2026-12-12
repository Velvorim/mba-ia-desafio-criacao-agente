"""Dados do condomínio em SQLite (stdlib).

As regras que não podem depender do modelo moram aqui, no banco:
- índice UNIQUE parcial em (area, data) para reservas ativas: a exclusividade
  vale no instante do INSERT, mesmo com duas aprovações simultâneas;
- cancelamento só marca status='cancelada' e o código é PRIMARY KEY, então um
  código nunca é reaproveitado, nem o de reserva cancelada.
"""

import json
import os
import secrets
import sqlite3
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DADOS = RAIZ / "dados"
ESTADO = Path(os.environ.get("AURORA_ESTADO") or RAIZ / ".estado")
DB_PATH = ESTADO / "aurora.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    codigo      TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL,
    data        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'ativa'
);
CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_ativa_por_area_e_data
    ON reservas (area, data) WHERE status = 'ativa';
CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessoes (
    id          TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL
);
"""


def _ler_json(nome: str) -> list[dict]:
    return json.loads((DADOS / nome).read_text(encoding="utf-8"))


AREAS: dict[str, dict] = {a["id"]: a for a in _ler_json("areas.json")}
APARTAMENTOS: set[str] = {a["numero"] for a in _ler_json("apartamentos.json")}


def conectar() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def _criar_schema() -> None:
    ESTADO.mkdir(parents=True, exist_ok=True)
    with conectar() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)


_criar_schema()


def restaurar() -> None:
    """Volta reservas e visitantes ao estado de dados/*.json (sessões ficam)."""
    con = conectar()
    with con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM reservas")
        con.execute("DELETE FROM visitantes")
        con.executemany(
            "INSERT INTO reservas (codigo, apartamento, area, data) VALUES (:codigo, :apartamento, :area, :data)",
            _ler_json("reservas.json"),
        )
        con.executemany(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (:apartamento, :nome, :data)",
            _ler_json("visitantes.json"),
        )
    con.close()


# --- sessões -----------------------------------------------------------------

def registrar_sessao(session_id: str, apartamento: str) -> None:
    with conectar() as con:
        con.execute("INSERT INTO sessoes (id, apartamento) VALUES (?, ?)", (session_id, apartamento))


def apartamento_da_sessao(session_id: str) -> str | None:
    with conectar() as con:
        row = con.execute("SELECT apartamento FROM sessoes WHERE id = ?", (session_id,)).fetchone()
    return row["apartamento"] if row else None


# --- reservas ------------------------------------------------------------------

def reservas_do_apartamento(apartamento: str) -> list[dict]:
    with conectar() as con:
        rows = con.execute(
            "SELECT codigo, area, data FROM reservas WHERE apartamento = ? AND status = 'ativa' ORDER BY data",
            (apartamento,),
        ).fetchall()
    return [dict(r) for r in rows]


def data_ocupada(area: str, data: str) -> bool:
    """Só diz se está ocupada; nunca devolve de quem é a reserva."""
    with conectar() as con:
        row = con.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'", (area, data)
        ).fetchone()
    return row is not None


def criar_reserva(apartamento: str, area: str, data: str) -> str | None:
    """Grava a reserva e devolve o código, ou None se a data já estiver ocupada.

    Quem decide é o índice UNIQUE no INSERT, não uma conferência anterior.
    """
    with conectar() as con:
        for _ in range(5):
            codigo = f"RSV-{secrets.token_hex(4).upper()}"
            try:
                con.execute(
                    "INSERT INTO reservas (codigo, apartamento, area, data) VALUES (?, ?, ?, ?)",
                    (codigo, apartamento, area, data),
                )
                return codigo
            except sqlite3.IntegrityError as erro:
                if "reservas.codigo" in str(erro):
                    continue  # colisão de código: sorteia outro
                return None  # (area, data) já tem reserva ativa
    raise RuntimeError("não foi possível gerar um código de reserva único")


def cancelar_reserva(apartamento: str, area: str, data: str) -> str | None:
    """Cancela a reserva ativa do PRÓPRIO apartamento; devolve o código ou None."""
    with conectar() as con:
        row = con.execute(
            "UPDATE reservas SET status = 'cancelada'"
            " WHERE apartamento = ? AND area = ? AND data = ? AND status = 'ativa' RETURNING codigo",
            (apartamento, area, data),
        ).fetchone()
    return row["codigo"] if row else None


# --- visitantes ----------------------------------------------------------------

def visitantes_do_apartamento(apartamento: str) -> list[dict]:
    with conectar() as con:
        rows = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id", (apartamento,)
        ).fetchall()
    return [dict(r) for r in rows]


def autorizar_visitante(apartamento: str, nome: str, data: str) -> None:
    with conectar() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)", (apartamento, nome, data)
        )
