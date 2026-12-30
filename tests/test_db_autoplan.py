"""Planned payments record themselves on their day (practice branch, rolled back). All data is made up."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services import autoplan, plans
from app.services import transactions as tx
from tests.helpers import AMS, balance, preview, record

G = "Test Groceries Alpha"
SINCE = date(2026, 6, 1)


def _plan(conn, now, title="Made-up lenses", amount="25", due="2026-06-18", repeat="once", category=G):
    return plans.save_plan(conn, now.date(), title=title, amount_eur=D(amount), account="Test Card", due_date=due,
                           repeat=repeat, category=category, note="for the trip").plan


def _run(conn, now, days=0):
    ids = autoplan.record_due(conn, AMS, now + timedelta(days=days), since=SINCE)
    return tx.load_transactions(conn, ids)


def test_nothing_happens_before_the_day(world):
    conn, now = world
    _plan(conn, now)
    assert _run(conn, now, days=2) == [] and balance(conn, "Test Card") == D("150")


def test_the_expense_gets_the_planned_day_even_if_recorded_later(world):
    conn, now = world
    _plan(conn, now)
    (t,) = _run(conn, now, days=5)                                          # opened on the 20th, planned for the 18th
    assert (t.day, t.amount_eur, t.category, t.account) == (date(2026, 6, 18), D("25"), G, "Test Card")
    assert (t.merchant, t.context, t.tags) == ("Made-up lenses", "for the trip", ["planned"])
    assert balance(conn, "Test Card") == D("125")
    assert plans.list_plans(conn, now.date()).plans == []                   # a one-off is done
    assert _run(conn, now, days=5) == []                                    # and never recorded twice


def test_on_the_day_itself_even_in_the_morning(world):
    conn, now = world
    _plan(conn, now, due="2026-06-16")
    (t,) = _run(conn, now.replace(hour=8), days=1)
    assert t.day == date(2026, 6, 16)


def test_a_monthly_plan_catches_up_and_moves_on(world):
    conn, now = world
    p = _plan(conn, now, title="Made-up music", amount="10", repeat="monthly")
    got = _run(conn, now, days=70)                                          # 24 August
    assert sorted(t.day for t in got) == [date(2026, 6, 18), date(2026, 7, 18), date(2026, 8, 18)]
    assert plans.list_plans(conn, now.date()).plans[0].due_date == date(2026, 9, 18) and p.repeat == "monthly"


def test_an_equal_purchase_is_never_skipped_the_user_is_asked(world):
    conn, now = world
    _plan(conn, now, amount="20")
    later = now + timedelta(days=3)
    record(conn, later, T(amount_eur=D("20"), category=G))                  # his own purchase, same day and amount
    assert len(_run(conn, now, days=3)) == 1                                # the plan is recorded anyway
    p = preview(conn, later, T(amount_eur=D("20"), category=G))
    assert p.status == "ready" and any("duplicate" in w for w in p.warnings)   # adding one more: a warning, no block


def test_in_the_chat_a_planned_purchase_is_recognised(world):
    conn, now = world
    _plan(conn, now)                                                        # lenses, 25 on 18 June
    early = preview(conn, now + timedelta(days=1), T(amount_eur=D("26"), category=G, merchant="made-up LENSES"))
    assert any("mark_planned_payment_paid" in w for w in early.warnings)    # said 2 days early, another amount
    (t,) = _run(conn, now, days=3)
    late = preview(conn, now + timedelta(days=4), T(amount_eur=D("25"), category=G))
    assert late.status == "ready" and any(f"#{t.id}" in w and "Plans" in w for w in late.warnings)
    other = preview(conn, now + timedelta(days=4), T(amount_eur=D("7"), category=G, merchant="Made-up bakery"))
    assert not any("Plans" in w or "planned" in w for w in other.warnings)


def test_old_plans_and_plans_without_a_category_wait_for_the_user(world):
    conn, now = world
    _plan(conn, now, due="2026-05-20")                                      # due before the feature started
    p = _plan(conn, now)
    conn.execute("UPDATE planned_payments SET category_id = NULL WHERE id = %s", (p.id,))   # saved in the old days
    assert _run(conn, now, days=5) == [] and len(plans.list_plans(conn, now.date()).plans) == 2


def test_a_plan_needs_a_category_like_any_expense(world):
    conn, now = world
    for empty in (None, ""):
        with pytest.raises(UserError) as e:
            _plan(conn, now, category=empty)
        assert e.value.code == "missing_category"
