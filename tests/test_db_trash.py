"""Recently deleted + emptied drafts, on the practice branch (every test is rolled back). All data is made up."""

import os
from decimal import Decimal as D

import psycopg
import pytest

from app.models import TransactionIn as T
from app.services import trash
from app.services import transactions as tx
from tests.conftest import _host
from tests.helpers import balance, preview, record

G = "Test Groceries Alpha"


def _payload(conn, draft_id):
    return conn.execute("SELECT payload FROM drafts WHERE id = %s", (draft_id,)).fetchone()[0]


def test_deleted_in_the_app_can_be_restored(world):
    conn, now = world
    tid = record(conn, now, T(amount_eur=D("20"), category=G)).transaction_ids[0]
    tx.void_transaction(conn, tid, reason="deleted in the app", trash=True)
    assert balance(conn, "Test Card") == D("150")
    row = next(t for t in trash.list_trash(conn).transactions if t.id == tid)
    assert (row.days_left, row.amount_eur, row.category) == (7, D("20"), G)
    trash.purge(conn)                                                   # too early: nothing happens to it
    tx.void_transaction(conn, tid, undo=True)
    assert balance(conn, "Test Card") == D("130")
    assert tid not in [t.id for t in trash.list_trash(conn).transactions]


def test_cancelled_in_the_chat_never_goes_to_the_trash(world):
    conn, now = world
    tid = record(conn, now, T(amount_eur=D("20"), category=G)).transaction_ids[0]
    tx.void_transaction(conn, tid, reason="entered twice")
    assert conn.execute("SELECT trashed_at FROM transactions WHERE id = %s", (tid,)).fetchone()[0] is None
    assert tid not in [t.id for t in trash.list_trash(conn).transactions]


def test_the_server_cannot_choose_the_date(world):
    conn, now = world
    tid = record(conn, now, T(amount_eur=D("20"), category=G)).transaction_ids[0]
    conn.execute("UPDATE transactions SET status = 'void', trashed_at = now() - interval '30 days' WHERE id = %s", (tid,))
    conn.execute("UPDATE transactions SET trashed_at = now() - interval '30 days' WHERE id = %s", (tid,))
    assert conn.execute("SELECT trashed_at = now() FROM transactions WHERE id = %s", (tid,)).fetchone()[0]


def test_the_agents_sql_role_cannot_purge(reader_conn):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader_conn.execute("SELECT purge_trash()")


def test_only_records_older_than_seven_days_are_erased(db_conn):
    """Only the owner, with the guard switched off, can pretend that days have passed."""
    url = os.environ.get("DATABASE_URL")
    plain = lambda u: (_host(u) or "").replace("-pooler", "")   # noqa: E731
    if not url or plain(url) != plain(os.environ["APP_DATABASE_URL"]):
        pytest.skip("DATABASE_URL missing or not the same database")
    with psycopg.connect(url) as conn:
        try:
            acc = conn.execute("INSERT INTO accounts (name) VALUES ('Trash Test Card') RETURNING id").fetchone()[0]
            cat = conn.execute("INSERT INTO categories (name) VALUES ('Trash Test Food') RETURNING id").fetchone()[0]
            conn.execute("ALTER TABLE transactions DISABLE TRIGGER transactions_guard_trashed_at")
            ids = {}
            for name, status, age in (("active", "active", None), ("chat", "void", None),
                                      ("fresh", "void", "6 days 23 hours"), ("old", "void", "7 days 1 hour")):
                tid = conn.execute(
                    "INSERT INTO transactions (occurred_at, type, amount_eur, amount, account_id, category_id, source,"
                    " status, trashed_at) VALUES (now(), 'expense', 7, 7, %s, %s, 'chat', %s, now() - %s::interval) "
                    "RETURNING id", (acc, cat, status, age)).fetchone()[0]
                conn.execute("INSERT INTO items (transaction_id, name_raw) VALUES (%s, 'made-up apple')", (tid,))
                conn.execute("INSERT INTO change_log (entity, entity_id, action) VALUES ('transaction', %s, 'void')", (tid,))
                ids[name] = tid
            trash.purge(conn)
            every = list(ids.values())
            stay = {ids["active"], ids["chat"], ids["fresh"]}
            for query in ("SELECT id FROM transactions WHERE id = ANY(%s)",
                          "SELECT transaction_id FROM items WHERE transaction_id = ANY(%s)",
                          "SELECT entity_id FROM change_log WHERE entity = 'transaction' AND entity_id = ANY(%s)"):
                assert {r[0] for r in conn.execute(query, (every,))} == stay
        finally:
            conn.rollback()


# --- drafts keep nothing once they are done -------------------------------------------------------------

def test_a_saved_draft_is_emptied_and_still_cannot_be_saved_twice(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("4"), category=G))
    assert _payload(conn, p.draft_id) != {}                            # needed until the user says yes
    first = tx.save_draft(conn, p.draft_id)
    assert _payload(conn, p.draft_id) == {}
    again = tx.save_draft(conn, p.draft_id)
    assert (again.status, again.transaction_ids) == ("already_saved", first.transaction_ids)


def test_replaced_and_expired_drafts_are_emptied_by_the_next_preview(world):
    conn, now = world
    replaced = preview(conn, now, T(amount_eur=D("4"), category=G)).draft_id
    expired = preview(conn, now, T(amount_eur=D("5"), category=G)).draft_id
    waiting = preview(conn, now, T(amount_eur=D("6"), category=G)).draft_id
    conn.execute("UPDATE drafts SET created_at = now() - interval '1 hour' WHERE id = %s", (expired,))
    preview(conn, now, T(amount_eur=D("4.50"), category=G), replaces_draft_id=replaced)
    assert _payload(conn, replaced) == {} and _payload(conn, expired) == {}
    assert _payload(conn, waiting) != {}                               # still waiting for a yes: untouched
