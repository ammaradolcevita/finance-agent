"""The savings screen: balance over time and the records behind it. Made-up names and numbers, rolled back."""

from datetime import date
from decimal import Decimal as D

from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services.savings import balance_history, savings
from tests.helpers import AMS, balance, record

TODAY = date(2026, 6, 15)


def test_history_has_one_point_per_day_and_ends_today():
    moves = [(1, date(2026, 6, 1), "opening", D("100"), "Other"), (2, date(2026, 6, 3), "transfer", D("50"), "Work"),
             (3, date(2026, 6, 3), "transfer", D("-20"), "Card"), (4, date(2026, 6, 9), "income", D("5"), "Interest")]
    points = balance_history(moves, TODAY)
    assert [(p.day.day, p.balance) for p in points] == [(1, D("100")), (3, D("130")), (9, D("135")), (15, D("135"))]
    assert [(m.label, m.direction, m.amount) for m in points[1].moves] == [("Work", "in", D("50")), ("Card", "out", D("20"))]
    assert not points[0].moves                                     # the opening is the start, not a move
    assert balance_history([], TODAY) == []


def test_savings_screen_matches_the_ledger(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="savings")
    record(conn, now, T(type="transfer", amount_eur=D("40"), account="Test Main Bank", to_account="Test Card"),
           T(type="transfer", amount_eur=D("15"), account="Test Card", to_account="Test Main Bank"))
    s = savings(conn, AMS, now, "test main bank")
    assert s.balance == s.points[-1].balance == balance(conn, "Test Main Bank") == D("575")
    assert (s.month_in, s.month_out) == (D("15"), D("40"))
    assert {(m.label, m.direction) for p in s.points for m in p.moves} == {("Test Card", "out"), ("Test Card", "in")}
    assert {m.transaction_id for p in s.points for m in p.moves} <= {t.id for t in s.records}   # each dot has its row
    assert len(s.records) == 3                                     # both transfers and the opening
