"""The month map from real records, on the practice branch (rolled back). All data is made up.
The world: "Test Card" (the everyday account) opened on 15 June 2026 with 150 euros: 16 days, 9.375 a day."""

from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.month_map import service
from app.services import accounts as acc
from app.services import plans
from app.services import transactions as tx
from tests.helpers import AMS, balance, record

G = "Test Groceries Alpha"


def _map(conn, now, month=None):
    return service.load(conn, AMS, now, month)


def _day(m, d):
    return next(x for x in m.days if x.day == d)


def test_the_map_starts_when_the_balance_is_known(world):
    conn, now = world
    m = _map(conn, now)
    assert (m.available, m.account, m.first_day, m.today, m.last_day, len(m.days)) == (True, "Test Card", 15, 15, 30, 16)
    assert (m.per_day, m.today_left, m.buffer, m.started_with) == (D("9.38"), D("9.38"), D("0.00"), D("150.00"))
    assert not _map(conn, now, "2026-05").available and not _map(conn, now, "2026-07").available
    with pytest.raises(UserError):
        _map(conn, now, "June")


def test_everyday_categories_take_coins_rent_and_loans_do_not(world):
    conn, now = world
    later = now + timedelta(days=4)                                       # 19 June, four quiet days before
    record(conn, later, T(amount_eur=D("25"), category=G))
    m = _map(conn, later)
    assert _day(m, 19).spent == D("25.00") and m.buffer == D("21.88") and m.fills[0].from_day == 15
    record(conn, later, T(amount_eur=D("36"), category="Test Rent Omega"), T(amount_eur=D("12"), category="Test Loans Zeta"))
    m = _map(conn, later)
    assert _day(m, 19).spent == D("25.00") and _day(m, 19).other == D("-48.00")
    assert m.per_day == D("5.38")                                         # (150 - 48 - 37.50 kept) / 12


def test_income_and_transfers_change_the_days_left_not_the_buffer(world):
    conn, now = world
    later = now + timedelta(days=2)
    record(conn, later, T(type="income", amount_eur=D("70"), category="Test Salary Sigma", account="Test Card"))
    m = _map(conn, later)
    assert (m.buffer, m.per_day) == (D("18.75"), D("14.38"))              # (220 - 18.75) / 14
    record(conn, later, T(type="transfer", amount_eur=D("70"), account="Test Card", to_account="Test Main Bank"))
    assert _map(conn, later).per_day == D("9.38")                         # in and out on one day: nothing changed
    record(conn, later, T(type="income", amount_eur=D("2000"), category="Test Salary Sigma", account="Test Main Bank"))
    assert _map(conn, later).per_day == D("9.38")                         # money on another account isn't seen


def test_money_that_came_in_is_named_even_on_the_first_day_and_next_to_rent(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    record(conn, now, T(type="transfer", amount_eur=D("32"), account="Test Main Bank", to_account="Test Card"),
           T(amount_eur=D("48"), category="Test Rent Omega"))
    m = _map(conn, now)
    assert [(i.title, i.amount) for i in _day(m, 15).came_in] == [("profit from Test Main Bank", D("32.00"))]
    assert _day(m, 15).other == D("-16.00") and m.per_day == D("8.38")            # (150 + 32 - 48) / 16
    record(conn, now, T(type="income", amount_eur=D("16"), category="Test Salary Sigma", account="Test Card"))
    assert [i.title for i in _day(_map(conn, now), 15).came_in] == ["profit from Test Main Bank", "Test Salary Sigma"]
    acc.update_account(conn, "Test Main Bank", kind="savings")
    assert _day(_map(conn, now), 15).came_in[0].title == "from Test Main Bank"     # only the work account is profit


def test_own_money_coming_back_from_work_is_not_called_profit(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    record(conn, now, T(type="transfer", amount_eur=D("88"), account="Test Main Bank", to_account="Test Card", tags=["own-money"]))
    m = _map(conn, now)
    assert _day(m, 15).came_in[0].title == "own money from Test Main Bank" and m.left == balance(conn, "Test Card") == D("238")


def test_a_refund_bigger_than_the_purchases_is_not_spending(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("11"), category=G), T(type="refund", amount_eur=D("27"), category=G))
    m = _map(conn, now)
    assert (_day(m, 15).spent, _day(m, 15).refunds) == (D("-16.00"), D("27.00"))       # 11 bought, 27 back
    assert m.today_left == D("25.38") and m.left == balance(conn, "Test Card") == D("166")


def test_correcting_or_deleting_a_record_changes_the_map(world):
    conn, now = world
    later = now + timedelta(days=5)
    tid = record(conn, now, T(amount_eur=D("30"), category=G)).transaction_ids[0]
    assert _map(conn, later).buffer == D("16.88")
    tx.void_transaction(conn, tid, reason="deleted in the app", trash=True)
    m = _map(conn, later)
    assert m.buffer == D("46.88") and m.left == balance(conn, "Test Card") == D("150")


def test_planned_payments_are_only_marked(world):
    conn, now = world
    before = _map(conn, now)
    plans.save_plan(conn, now.date(), title="Made-up lenses", amount_eur=D("25"), account="Test Card", due_date="2026-06-20",
                    repeat="once", category=G)
    m = _map(conn, now)
    assert [(p.day, p.title, p.amount) for p in m.planned] == [(20, "Made-up lenses", D("25.00"))]
    assert (m.per_day, m.buffer, m.days) == (before.per_day, before.buffer, before.days)


def test_the_harvest_leaves_the_picture_as_it_was_and_the_next_month_starts_clean(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="savings")
    last_day = now + timedelta(days=15)
    record(conn, last_day, T(type="transfer", amount_eur=D("150"), account="Test Card", to_account="Test Main Bank"))
    m = _map(conn, last_day)
    assert (m.harvested, m.buffer) == (D("150.00"), D("140.63"))
    july = last_day + timedelta(days=1)
    done = _map(conn, july, "2026-06")
    assert done.finished and (done.harvested, done.left, done.buffer) == (D("150.00"), D("150.00"), D("150.00"))
    assert (_map(conn, july).started_with, _map(conn, july).first_day) == (D("0.00"), 1)


def test_each_day_shows_what_the_account_held_when_it_began(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("30"), category=G))
    second = now + timedelta(days=1)
    record(conn, second, T(type="income", amount_eur=D("70"), category="Test Salary Sigma", account="Test Card"),
           T(amount_eur=D("36"), category="Test Rent Omega"))
    m = _map(conn, now + timedelta(days=3))
    assert [_day(m, d).balance for d in (15, 16, 17, 18, 19)] == [D("150.00"), D("120.00"), D("154.00"), D("154.00"), None]
    assert _day(m, m.today).balance == balance(conn, "Test Card")           # nothing recorded today yet


def test_it_only_reads(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("30"), category=G))
    count = lambda: conn.execute("SELECT (SELECT count(*) FROM transactions), (SELECT count(*) FROM change_log)").fetchone()  # noqa: E731
    before = count()
    _map(conn, now)
    assert count() == before
