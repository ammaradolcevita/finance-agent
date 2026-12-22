"""Products (items) and the reason for a purchase (context), kept apart (decisions D41, D42).
On the practice branch, every test rolled back. All names and amounts are made up."""

from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from app.errors import UserError
from app.models import ItemIn as I
from app.models import TransactionIn as T
from app.services import transactions as tx
from tests.helpers import AMS, preview, record

SHOP = dict(category="Test Groceries Alpha", merchant="Corner Shop")


def _saved(conn, tid):
    return tx.load_transactions(conn, [tid])[0]


def test_products_and_reason_are_shown_apart_and_saved_apart(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("8.40"), **SHOP, context="The nut bar was a gift for a friend",
                             items=[I(name_raw="Nut bar", price_eur=D("3.60")),
                                    I(name_raw="Crisps", price_eur=D("2.10")),
                                    I(name_raw="Kiwi", price_eur=D("2.70"))]))
    one = p.transactions[0]
    lines = one.summary.splitlines()
    assert lines[1] == "Products (3):"
    assert "  • Nut bar — 3.60 €" in lines and "  ✓ products add up to the total" in lines
    assert lines[-1] == 'Context (your words): "The nut bar was a gift for a friend"'
    assert [i.price_eur for i in one.items] == [D("3.60"), D("2.10"), D("2.70")] and not p.warnings

    t = _saved(conn, tx.save_draft(conn, p.draft_id).transaction_ids[0])
    assert t.context == "The nut bar was a gift for a friend"
    assert t.original_note is None                                   # new records never use the old column
    assert [(i.name_raw, i.origin) for i in t.items] == [("Nut bar", "chat"), ("Crisps", "chat"),
                                                          ("Kiwi", "chat")]


def test_no_reason_says_none(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("3.10"), **SHOP, items=[I(name_raw="Tea", price_eur=D("3.10"))]))
    assert p.transactions[0].summary.splitlines()[-1] == "Context: none"
    assert p.transactions[0].context is None


def test_one_product_without_price_gets_the_purchase_total(world):
    conn, now = world
    tid = record(conn, now, T(amount_eur=D("5.40"), **SHOP, items=[I(name_raw="Honey")])).transaction_ids[0]
    assert _saved(conn, tid).items[0].price_eur == D("5.40")       # not a guess: it IS the whole purchase


def test_several_products_without_prices_are_never_guessed(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("9.00"), **SHOP, items=[I(name_raw="Milk"), I(name_raw="Bread"),
                                                                  I(name_raw="Honey")]))
    assert any("ask the user ONCE" in w for w in p.warnings)
    assert "  • Milk — price not known" in p.transactions[0].summary.splitlines()
    assert "0 of 3 prices known" in p.transactions[0].items_check
    t = _saved(conn, tx.save_draft(conn, p.draft_id).transaction_ids[0])
    assert [i.price_eur for i in t.items] == [None, None, None]     # NULL, never 3.00 each
    known = conn.execute("SELECT bool_or(price_known) FROM v_items WHERE transaction_id = %s", (t.id,)).fetchone()[0]
    assert known is False


def test_products_that_do_not_add_up_are_flagged(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("10.00"), **SHOP, items=[I(name_raw="Rice", price_eur=D("1.40")),
                                                                   I(name_raw="Cocoa", price_eur=D("3.30"))]))
    assert p.transactions[0].items_check.startswith("✗ products add up to 4.70 €")
    assert any("difference -5.30" in w for w in p.warnings)


def test_a_price_inside_the_reason_is_flagged(world):
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("3.90"), category="Test Groceries Alpha",
                             context="sandwich 3,90 at the station"))
    assert any("context contains a price" in w for w in p.warnings)


def test_products_only_on_expenses_and_refunds(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        preview(conn, now, T(type="income", amount_eur=D("50"), items=[I(name_raw="Salary", price_eur=D("50"))]))
    assert e.value.code == "items_not_allowed"


def test_the_old_note_field_is_refused_not_silently_dropped():
    with pytest.raises(ValidationError):
        T(amount_eur=D("1"), category="x", note="hungry")


def test_reason_can_be_fixed_but_the_original_note_never_changes(world):
    conn, now = world
    tid = record(conn, now, T(amount_eur=D("2.00"), **SHOP)).transaction_ids[0]
    conn.execute("UPDATE transactions SET note = 'tea 2,00 - old text' WHERE id = %s", (tid,))   # an older record
    out = tx.update_transaction(conn, tid, AMS, now, context="  needed   a break ")
    assert out.transaction.context == "needed a break" and out.changed == ["context"]
    assert out.transaction.original_note == "tea 2,00 - old text"
    with pytest.raises(TypeError):
        tx.update_transaction(conn, tid, AMS, now, note="")                                     # no such field


def test_discounts_are_kept_shown_and_summed(world):
    from app.services import analysis
    conn, now = world
    p = preview(conn, now, T(amount_eur=D("15.00"), **SHOP, date="2026-06-11",
                             items=[I(name_raw="Coffee beans", price_eur=D("11.20")),
                                    I(name_raw="Kiwi", price_eur=D("1.30"), discount_eur=D("1.30")),
                                    I(name_raw="Sardines", quantity=D("2"), quantity_unit="pcs", price_eur=D("2.50"))]))
    assert "  • Kiwi — 1.30 € (saved 1.30 €)" in p.transactions[0].summary.splitlines()
    assert "  • Sardines × 2 pcs — 2.50 €" in p.transactions[0].summary.splitlines()
    tx.save_draft(conn, p.draft_id)
    a = analysis.analysis_context(conn, AMS, now, "2026-06-01", "2026-06-15")
    assert a.facts.saved_on_discounts_eur == D("1.30")
    kiwi = next(i for t in a.transactions for i in t.items if i.name == "Kiwi")
    assert kiwi.discount == D("1.30")
    with pytest.raises(ValidationError):
        I(name_raw="x", price_eur=D("1"), discount_eur=D("-1"))           # saved money is never negative
