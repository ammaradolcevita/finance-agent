"""analysis_context: facts by code, every text labelled with what it belongs to (no scope mix-ups).
On the practice branch, every test rolled back. All names, amounts and notes are made up.
Fixed clock: Monday 15 June 2026."""

from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import ItemIn as I
from app.models import TransactionIn as T
from app.services import analysis
from app.services import transactions as tx
from app.services.notes import save_note
from tests.helpers import AMS, record

G = "Test Groceries Alpha"


def _setup(conn, now):
    """June: 4 taxi rides (only one with extra context), groceries with products, a salary, a voided purchase,
    and notes: a trip partly before June, a day note, an About on another account."""
    ids = {}
    for day, ctx in [("2026-06-02", "missed the last bus"), ("2026-06-05", None), ("2026-06-09", None),
                     ("2026-06-12", None)]:
        ids[day] = record(conn, now, T(amount_eur=D("9.50"), category=G, merchant="City Taxi", date=day,
                                       context=ctx)).transaction_ids[0]
    ids["shop"] = record(conn, now, T(amount_eur=D("8.40"), category=G, merchant="Corner Shop", date="2026-06-10",
                                      items=[I(name_raw="Nut bar", price_eur=D("3.60")), I(name_raw="Crisps"),
                                             I(name_raw="Kiwi")])).transaction_ids[0]
    record(conn, now, T(type="income", amount_eur=D("100"), category="Test Salary Sigma", date="2026-06-01"))
    gone = record(conn, now, T(amount_eur=D("50"), category=G, date="2026-06-03", context="voided one")).transaction_ids[0]
    tx.void_transaction(conn, gone, "test")
    save_note(conn, account="Test Card", title="Trip", date_from="2026-05-28", date_to="2026-06-03",
              body="ate out a lot")
    save_note(conn, account="Test Card", title="Birthday", date_from="2026-06-10", date_to="2026-06-10", body="party")
    save_note(conn, account="Test Card", title="Old trip", date_from="2026-04-01", date_to="2026-04-05", body="x")
    save_note(conn, account="Test Main Bank", title="About", body="savings only", pinned=True)
    return ids


def _june(conn, now, **kw):
    return analysis.analysis_context(conn, AMS, now, "2026-06-01", "2026-06-15", **kw)


def test_facts_are_calculated_and_voided_records_never_count(world):
    conn, now = world
    _setup(conn, now)
    a = _june(conn, now)
    assert a.facts.spent_eur == D("46.40") and a.facts.income_eur == D("100")      # 4 × 9.50 + 8.40
    assert [(c.category, c.count) for c in a.facts.by_category] == [(G, 5)]
    assert all(t.purchase_context != "voided one" for t in a.transactions)


def test_each_reason_stays_inside_its_own_purchase(world):
    conn, now = world
    ids = _setup(conn, now)
    a = _june(conn, now)
    by_id = {t.id: t for t in a.transactions}
    assert by_id[ids["2026-06-02"]].purchase_context == "missed the last bus"
    assert [by_id[ids[d]].purchase_context for d in ("2026-06-05", "2026-06-09", "2026-06-12")] == [None] * 3
    # one reason among four taxi rides: coverage tells Claude it is a one-off, not a pattern
    assert (a.coverage.transactions_total, a.coverage.with_purchase_context, a.coverage.with_items) == (6, 1, 1)


def test_products_keep_unknown_prices_unknown(world):
    conn, now = world
    ids = _setup(conn, now)
    shop = next(t for t in _june(conn, now).transactions if t.id == ids["shop"])
    assert [(i.name, i.price) for i in shop.items] == [("Nut bar", D("3.60")), ("Crisps", None),
                                                       ("Kiwi", None)]


def test_notes_are_separate_labelled_and_only_those_that_touch_the_period(world):
    conn, now = world
    _setup(conn, now)
    notes = {n.title: n for n in _june(conn, now).account_notes}
    assert "Old trip" not in notes                                                 # April: outside June
    assert (notes["Trip"].scope, notes["Trip"].overlap) == ("account_period", "partial")
    assert (notes["Birthday"].scope, notes["Birthday"].overlap) == ("account_day", "full")
    assert (notes["About"].scope, notes["About"].overlap, notes["About"].account) == \
        ("account_about", "no_dates", "Test Main Bank")


def test_one_account_shows_only_its_own_records_and_notes(world):
    conn, now = world
    _setup(conn, now)
    a = _june(conn, now, account="Test Card")
    assert {t.account for t in a.transactions} == {"Test Card"}
    assert {n.account for n in a.account_notes} == {"Test Card"}                   # the other About stays out
    assert a.facts.income_eur == 0                                                  # salary went to the bank


def test_older_free_text_is_labelled_as_original_note(world):
    conn, now = world
    ids = _setup(conn, now)
    conn.execute("UPDATE transactions SET note = 'taxi 9,50 after a late meeting' WHERE id = %s", (ids["2026-06-05"],))
    t = next(t for t in _june(conn, now).transactions if t.id == ids["2026-06-05"])
    assert t.original_note == "taxi 9,50 after a late meeting" and t.purchase_context is None


def test_period_rules(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        analysis.analysis_context(conn, AMS, now, "2026-06-10", "2026-06-01")
    assert e.value.code == "invalid_period"
    with pytest.raises(UserError) as e:
        analysis.analysis_context(conn, AMS, now, "2024-01-01", "2026-06-01")
    assert e.value.code == "period_too_long"
    default = analysis.analysis_context(conn, AMS, now)
    assert (default.period_from.isoformat(), default.period_to.isoformat()) == ("2026-06-01", "2026-06-15")
