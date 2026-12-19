"""The app screen's numbers on a real PostgreSQL (practice branch), every test rolled back.
All names are made up. Skipped unless run with: uv run --env-file .env pytest"""

from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services.dashboard import dashboard
from tests.helpers import AMS, record


def _month(world_now):
    return world_now.date().replace(day=1).isoformat(), world_now.date().isoformat()


def test_totals_follow_the_ledger_rules(world):
    conn, now = world
    record(conn, now,
           T(amount_eur=D("2.40"), category="Test Groceries Alpha", note="<b>hungry</b>"),
           T(type="refund", amount_eur=D("1.00"), category="Test Groceries Alpha"),
           T(type="income", amount_eur=D("1000")),
           T(amount_eur=D("50"), category="Test Loans Zeta"),                  # loans never count
           T(type="transfer", amount_eur=D("100"), account="Test Main Bank", to_account="Test Card"))
    d = dashboard(conn, AMS, now, *_month(now))
    assert d.spending_eur == D("1.40") and d.income_eur == D("1000") and d.net_eur == D("998.60")
    assert [(c.category, c.amount_eur, c.count) for c in d.spending_by_category] == [
        ("Test Groceries Alpha", D("1.40"), 2)]
    assert d.balance_eur == D("600") + D("150") + D("1000") - D("2.40") + D("1.00") - D("50")
    assert len([t for t in d.transactions if t.type != "opening"]) == 5
    assert d.bucket == "day" and sum(p.spent_eur for p in d.by_period) == d.spending_eur
    assert any(t.note == "<b>hungry</b>" for t in d.transactions)   # raw text; the page escapes it


def test_account_filter(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("5"), category="Test Groceries Alpha"),
           T(type="income", amount_eur=D("700")),
           T(type="transfer", amount_eur=D("100"), account="Test Main Bank", to_account="Test Card"))
    d = dashboard(conn, AMS, now, *_month(now), account="test card")
    assert d.account == "Test Card"
    assert d.spending_eur == D("5") and d.income_eur == 0
    assert d.balance_eur == D("150") - D("5") + D("100")
    assert {t.type for t in d.transactions} == {"expense", "transfer", "opening"}   # the incoming transfer too


def test_unknown_account_is_a_clear_error(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        dashboard(conn, AMS, now, account="No Such Account")
    assert e.value.code == "unknown_account"


def test_long_periods_are_grouped_by_month_and_start_at_the_first_record(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("3"), category="Test Groceries Alpha"))
    d = dashboard(conn, AMS, now, "2000-01-01", now.date().isoformat())
    first = conn.execute("SELECT min(occurred_at)::date FROM transactions WHERE status = 'active'").fetchone()[0]
    assert d.date_from == first
    if (d.date_to - d.date_from) > timedelta(days=62):
        assert d.bucket == "month" and all(p.day.day == 1 for p in d.by_period)


def test_voided_records_disappear(world):
    from app.services import transactions as tx

    conn, now = world
    saved = record(conn, now, T(amount_eur=D("9.99"), category="Test Groceries Alpha"))
    tx.void_transaction(conn, saved.transaction_ids[0], "entered twice")
    d = dashboard(conn, AMS, now, *_month(now))
    assert d.spending_eur == 0 and all(t.id != saved.transaction_ids[0] for t in d.transactions)
