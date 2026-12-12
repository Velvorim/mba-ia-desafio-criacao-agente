"""Regulamento dividido por capítulo (## Capítulo ...), lido sob demanda."""

import re

from aurora.db import DADOS

_TEXTO = (DADOS / "regulamento.md").read_text(encoding="utf-8")
_CAPITULOS = [
    {"numero": i, "titulo": titulo.strip(), "texto": corpo.strip()}
    for i, (titulo, corpo) in enumerate(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", _TEXTO, re.S | re.M), 1)
]


def indice() -> list[dict]:
    return [{"numero": c["numero"], "titulo": c["titulo"]} for c in _CAPITULOS]


def capitulo(numero) -> dict | None:
    try:
        numero = int(numero)
    except (TypeError, ValueError):
        return None
    return next((c for c in _CAPITULOS if c["numero"] == numero), None)
