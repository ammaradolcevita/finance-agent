"""Notes per account: a diary next to the numbers.

A note has a title, an optional period (from–to, a day, a week or a month) and markdown text. Listing a period
returns the notes that OVERLAP it, so "November" also finds "28 Oct – 3 Nov". Pinned notes (like an
investment's "About") come first. Nothing is deleted: removing a note sets its status to 'removed'.
Changes go to the change log, like every other change.
"""

from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from app.errors import UserError
from app.models import NoteChangeOut, NoteOut, NotesOut

MAX_BODY = 50000
SELECT = ("SELECT n.id, a.name, n.title, n.date_from, n.date_to, n.body, n.pinned, n.created_at, n.updated_at "
          "FROM account_notes n JOIN accounts a ON a.id = n.account_id ")


def scope_of(date_from: date | None, date_to: date | None, pinned: bool) -> str:
    """The same rule as the v_account_notes view (migration 008)."""
    if date_from is None:
        return "account_about" if pinned else "account_general"
    return "account_day" if date_from == date_to else "account_period"


def _note(r: tuple) -> NoteOut:
    return NoteOut(id=r[0], account=r[1], title=r[2], date_from=r[3], date_to=r[4], body=r[5], pinned=r[6],
                   created_at=r[7], updated_at=r[8], scope=scope_of(r[3], r[4], r[6]))


def _date(text: str | None, what: str) -> date | None:
    if text is None or not str(text).strip():
        return None
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError as e:
        raise UserError("invalid_date", f"{what} must be YYYY-MM-DD.") from e


def _account_id(conn: psycopg.Connection, name: str) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE lower(name) = lower(%s)", (name.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{name}". Use the exact name.')
    return row[0]


def list_notes(conn: psycopg.Connection, account: str | None = None, date_from: str | None = None,
               date_to: str | None = None, text: str | None = None, limit: int = 100) -> NotesOut:
    """Notes of one account (or all), overlapping a period if one is given; pinned first, then newest period."""
    start, end = _date(date_from, "date_from"), _date(date_to, "date_to")
    acc = _account_id(conn, account) if account else None
    like = None
    if text and text.strip():
        like = "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute(
        SELECT + "WHERE n.status = 'active' AND (%(acc)s::int IS NULL OR n.account_id = %(acc)s) "
        "AND (%(start)s::date IS NULL OR n.date_to IS NULL OR n.date_to >= %(start)s) "
        "AND (%(end)s::date IS NULL OR n.date_from IS NULL OR n.date_from <= %(end)s) "
        "AND (%(like)s::text IS NULL OR n.title ILIKE %(like)s OR n.body ILIKE %(like)s) "
        "ORDER BY n.pinned DESC, n.date_from DESC NULLS LAST, n.created_at DESC LIMIT %(limit)s",
        {"acc": acc, "start": start, "end": end, "like": like, "limit": max(1, min(limit, 500))}).fetchall()
    return NotesOut(notes=[_note(r) for r in rows])


def save_note(conn: psycopg.Connection, *, note_id: int | None = None, account: str | None = None,
              title: str | None = None, date_from: str | None = None, date_to: str | None = None,
              body: str | None = None, pinned: bool | None = None, remove: bool = False) -> NoteChangeOut:
    """Add a note (account + title needed) or change / remove one (note_id). A period needs both dates;
    one date alone means that single day. "" as date_from clears the period."""
    old = None
    if note_id is not None:
        old = conn.execute("SELECT account_id, title, date_from, date_to, body, pinned, status FROM account_notes "
                           "WHERE id = %s", (note_id,)).fetchone()
        if not old or old[6] == "removed":
            raise UserError("not_found", f"There is no note #{note_id}.")
        if remove:
            conn.execute("UPDATE account_notes SET status = 'removed', updated_at = now() WHERE id = %s", (note_id,))
            _log(conn, note_id, "remove", {"title": old[1]}, {})
            return NoteChangeOut(message=f'Removed the note "{old[1]}".')
    elif remove:
        raise UserError("not_found", "Give note_id to remove a note.")

    account_id = _account_id(conn, account) if account else (old[0] if old else None)
    if account_id is None:
        raise UserError("unknown_account", "Which account is the note for?")
    title = " ".join(title.split()) if title is not None else (old[1] if old else "")
    if not title or len(title) > 120:
        raise UserError("invalid_title", "Give the note a short title (up to 120 characters), e.g. '12–18 Jan: weekend away'.")
    if date_from is not None and not str(date_from).strip():
        start = end = None                               # "" clears the period
    elif date_from is not None or date_to is not None:
        start = _date(date_from, "date_from") if date_from is not None else (old[2] if old else None)
        end = _date(date_to, "date_to") if date_to is not None else start      # one date = that single day
        start = start or end
        if end < start:
            raise UserError("invalid_period", "The period ends before it starts.")
    else:
        start, end = (old[2], old[3]) if old else (None, None)
    body = body if body is not None else (old[4] if old else "")
    if len(body) > MAX_BODY:
        raise UserError("too_long", "A note can be at most 50 000 characters.")
    pinned = pinned if pinned is not None else (old[5] if old else False)

    if old:
        conn.execute("UPDATE account_notes SET account_id = %s, title = %s, date_from = %s, date_to = %s, body = %s, "
                     "pinned = %s, updated_at = now() WHERE id = %s",
                     (account_id, title, start, end, body, pinned, note_id))
        _log(conn, note_id, "update", {"title": old[1]}, {"title": title})
        msg = f'Saved the note "{title}".'
    else:
        note_id = conn.execute("INSERT INTO account_notes (account_id, title, date_from, date_to, body, pinned) "
                               "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                               (account_id, title, start, end, body, pinned)).fetchone()[0]
        _log(conn, note_id, "create", {}, {"title": title})
        msg = f'Added the note "{title}".'
    return NoteChangeOut(note=_note(conn.execute(SELECT + "WHERE n.id = %s", (note_id,)).fetchone()), message=msg)


# --- the account's "About" text ----------------------------------------------------------
# There is exactly ONE place for it: the pinned note titled "About" with no period. The old column
# accounts.notes (migration 005) is no longer read or written; migration 007 copied it into this note.

ABOUT = "About"


def count_notes(conn: psycopg.Connection, account_id: int) -> int:
    """How many notes the account has (removed ones don't count): the small number on its balance card."""
    return conn.execute("SELECT count(*) FROM account_notes WHERE account_id = %s AND status = 'active'",
                        (account_id,)).fetchone()[0]


def about_note(conn: psycopg.Connection, account_id: int) -> tuple[int, str] | None:
    """(note id, text) of the account's "About" note, or None."""
    return conn.execute("SELECT id, body FROM account_notes WHERE account_id = %s AND status = 'active' AND pinned "
                        "AND lower(title) = lower(%s) AND date_from IS NULL ORDER BY id LIMIT 1",
                        (account_id, ABOUT)).fetchone()


def set_about(conn: psycopg.Connection, account_id: int, body: str) -> None:
    """Replace the "About" text (creates the pinned note if missing); empty text removes it."""
    found = about_note(conn, account_id)
    text = body.strip()
    if not text:
        if found:
            save_note(conn, note_id=found[0], remove=True)
        return
    if found:
        save_note(conn, note_id=found[0], body=text)
    else:
        name = conn.execute("SELECT name FROM accounts WHERE id = %s", (account_id,)).fetchone()[0]
        save_note(conn, account=name, title=ABOUT, body=text, pinned=True)


def _log(conn: psycopg.Connection, note_id: int, action: str, old: dict, new: dict) -> None:
    """Only the title goes into the change log; the text itself stays in the note."""
    conn.execute("INSERT INTO change_log (entity, entity_id, action, old_values, new_values) "
                 "VALUES ('note', %s, %s, %s, %s)", (note_id, action, Jsonb(old), Jsonb(new)))
