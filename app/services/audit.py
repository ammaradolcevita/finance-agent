"""The change log: one shared way to write what changed, so every service leaves the same kind of trace.

A row says which thing (entity + id), what happened (action) and the values before and after. The app role can
only ADD rows here, never change or delete them, so the history can't be rewritten.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


def _plain(value: Any) -> Any:
    """Money and dates as exact strings (JSON has no Decimal or date)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def log_change(conn: psycopg.Connection, entity: str, entity_id: int, action: str,
               old: dict | None = None, new: dict | None = None) -> None:
    conn.execute("INSERT INTO change_log (entity, entity_id, action, old_values, new_values) VALUES (%s, %s, %s, %s, %s)",
                 (entity, entity_id, action, Jsonb({k: _plain(v) for k, v in (old or {}).items()}),
                  Jsonb({k: _plain(v) for k, v in (new or {}).items()})))
