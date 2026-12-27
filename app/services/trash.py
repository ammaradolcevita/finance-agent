"""Recently deleted: records the user deleted in the app. They can be restored for 7 days, then they are erased.

- Only app_delete (the app's own button) puts a record here. A record cancelled through the chat is kept.
- Nothing here can choose what to erase: purge() calls the database function purge_trash(), which takes no
  parameters and only erases what has been in the trash for more than 7 days (migration 009).
"""

import psycopg

from app.models import TrashOut, TrashRow
from app.services.dashboard import IN_TRASH, select_rows

MAX_ROWS = 200


def list_trash(conn: psycopg.Connection) -> TrashOut:
    """The deleted records that can still be restored, last deleted first, with the days each has left."""
    rows, _ = select_rows(conn, IN_TRASH, {}, None, MAX_ROWS, order="t.trashed_at DESC, t.id DESC")
    left = dict(conn.execute(
        "SELECT t.id, GREATEST(1, ceil(extract(epoch FROM t.trashed_at + interval '7 days' - now()) / 86400))::int "
        f"FROM transactions t WHERE {IN_TRASH}").fetchall())
    return TrashOut(transactions=[TrashRow(**r.model_dump(), days_left=left[r.id]) for r in rows])


def purge(conn: psycopg.Connection) -> int:
    """Erases what was deleted in the app more than 7 days ago. Returns how many records were erased."""
    return conn.execute("SELECT purge_trash()").fetchone()[0]
