"""Notes per account, on the practice branch (every test rolled back). All names are made up."""

from datetime import date

import pytest

from app.errors import UserError
from app.services import notes
from app.services.dashboard import dashboard
from tests.helpers import AMS


def test_a_period_finds_every_note_that_overlaps_it(world):
    conn, now = world
    notes.save_note(conn, account="Test Card", title="Trip week", date_from="2026-05-28", date_to="2026-06-03",
                    body="## Why\n- train tickets")
    notes.save_note(conn, account="Test Card", title="One day", date_from="2026-06-10")
    notes.save_note(conn, account="Test Card", title="April", date_from="2026-04-01", date_to="2026-04-30")
    notes.save_note(conn, account="Test Card", title="About", body="general", pinned=True)
    found = notes.list_notes(conn, "Test Card", "2026-06-01", "2026-06-30").notes
    assert [n.title for n in found] == ["About", "One day", "Trip week"]       # pinned first, then newest
    one = next(n for n in found if n.title == "One day")
    assert one.date_from == one.date_to == date(2026, 6, 10)                  # one date = that day
    d = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15", account="Test Card")
    assert {n.title for n in d.notes} == {"About", "One day", "Trip week"}
    assert d.notes_count == 4 and dashboard(conn, AMS, now, account="Test Main Bank").notes_count == 0   # all dates


def test_notes_can_be_changed_searched_and_removed(world):
    conn, _ = world
    n = notes.save_note(conn, account="Test Card", title="Plan", body="buy a coffee machine").note
    notes.save_note(conn, note_id=n.id, date_from="2026-07-01", date_to="2026-07-31")
    assert notes.list_notes(conn, text="coffee").notes[0].date_to == date(2026, 7, 31)
    notes.save_note(conn, note_id=n.id, remove=True)
    assert notes.list_notes(conn, "Test Card").notes == []
    logged = conn.execute("SELECT action FROM change_log WHERE entity = 'note' AND entity_id = %s ORDER BY id",
                          (n.id,)).fetchall()
    assert [a for (a,) in logged] == ["create", "update", "remove"]


def test_bad_notes_are_refused(world):
    conn, _ = world
    with pytest.raises(UserError):
        notes.save_note(conn, account="Test Card", title="")
    with pytest.raises(UserError):
        notes.save_note(conn, account="Test Card", title="Backwards", date_from="2026-06-10", date_to="2026-06-01")
    with pytest.raises(UserError):
        notes.save_note(conn, account="Nope", title="x")


def test_each_note_says_what_it_is_about_like_the_view(world):
    conn, _ = world
    from app.services.notes import save_note
    for title, start, end, pinned in [("About", None, None, True), ("Thoughts", None, None, False),
                                      ("One day", "2026-06-10", "2026-06-10", False),
                                      ("Weekend", "2026-06-12", "2026-06-14", False)]:
        save_note(conn, account="Test Card", title=title, date_from=start, date_to=end, pinned=pinned)
    mine = {n.title: n.scope for n in notes.list_notes(conn, "Test Card").notes}
    view = dict(conn.execute("SELECT title, scope FROM v_account_notes WHERE account = 'Test Card'").fetchall())
    assert mine == view == {"About": "account_about", "Thoughts": "account_general", "One day": "account_day",
                            "Weekend": "account_period"}
