"""uv run python -m aurora.restaurar — volta reservas e visitantes aos dados/*.json."""

from aurora import db

if __name__ == "__main__":
    db.restaurar()
    print(f"Dados restaurados em {db.DB_PATH}")
