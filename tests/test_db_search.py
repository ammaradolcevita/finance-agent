"""The app's search: filters, suggestions while typing, е = ё. Made-up names and numbers, rolled back."""

from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import ItemIn, TransactionIn as T
from app.services import accounts as acc
from app.services.dashboard import amount_typed
from app.services.search import search
from tests.helpers import AMS, record


@pytest.fixture
def shop(world):
    conn, now = world
    record(conn, now,
           T(amount_eur=D("9"), category="Test Groceries Alpha", merchant="Oat Corner", date="2026-06-10",
             items=[ItemIn(name_raw="Свёкла Zzruby", price_eur=D("6")), ItemIn(name_raw="Zzrye bread", price_eur=D("3"))]),
           T(amount_eur=D("7"), category="Test Groceries Alpha", merchant="Oat Corner", date="2026-05-02",
             items=[ItemIn(name_raw="свекла zzruby", price_eur=D("7"))]),
           T(amount_eur=D("50"), category="Test Rent Omega", account="Test Main Bank", date="2026-06-01"))
    return conn, now


def ids(out):
    return [t.amount_eur for t in out.transactions]


def test_typing_finds_the_product_whatever_the_letters(shop):
    conn, now = shop
    for typed in ("свекла zz", "СВЁКЛА ZZ", "Свёкла zzruby"):
        out = search(conn, AMS, now, typed)
        assert ids(out) == [D("9"), D("7")] and out.count == 2 and out.spent == D("16")
        assert [(s.kind, s.count) for s in out.suggestions] == [("product", 2)]      # one product, two spellings


def test_no_such_product_means_no_suggestions(shop):
    conn, now = shop
    out = search(conn, AMS, now, "zzhone")
    assert (out.count, out.suggestions, out.elsewhere, out.transactions) == (0, [], 0, [])


def test_filters_narrow_the_list_and_say_when_it_is_elsewhere(shop):
    conn, now = shop
    june = dict(date_from="2026-06-01", date_to="2026-06-30")
    assert ids(search(conn, AMS, now, "zzruby", **june)) == [D("9")]
    assert ids(search(conn, AMS, now, account="Test Main Bank", category="Test Rent Omega")) == [D("50")]
    out = search(conn, AMS, now, "zzruby", account="Test Main Bank")
    assert out.count == 0 and out.elsewhere == 2
    with pytest.raises(UserError):
        search(conn, AMS, now, category="Test Nothing")


def test_type_filter_and_amounts(shop):
    conn, now = shop
    record(conn, now, T(type="transfer", amount_eur=D("9.40"), account="Test Main Bank", to_account="Test Card"))
    assert [t.type for t in search(conn, AMS, now, type_="transfer", account="Test Card").transactions] == ["transfer"]
    mine = lambda typed: {(t.type, t.amount_eur) for t in search(conn, AMS, now, typed, account="Test Card").transactions}  # noqa: E731
    assert ("transfer", D("9.40")) in mine("9,40") and ("expense", D("9")) not in mine("9,40")
    assert {("transfer", D("9.40")), ("expense", D("9"))} <= mine("9")          # 9 = anything from 9.00 to 9.99
    assert ("expense", D("9")) in mine("€ 6")                                   # the price of one product on it


def test_what_counts_as_an_amount():
    assert amount_typed("12,50") == (D("12.50"), D("12.50")) and amount_typed("€12") == (D("12"), D("12.99"))
    assert amount_typed("oat 12") is None and amount_typed("2026-06-01") is None


def test_every_account_is_searched_and_work_costs_are_not_spending(shop):
    conn, now = shop
    acc.update_account(conn, "Test Main Bank", kind="work")
    out = search(conn, AMS, now, category="Test Rent Omega")
    assert ids(out) == [D("50")] and out.spent == 0
    assert (out.transactions[0].own_amount, out.transactions[0].own_currency) == (D("50"), "EUR")


def test_type_and_category_work_together(shop):
    conn, now = shop
    record(conn, now, T(type="refund", amount_eur=D("2"), category="Test Groceries Alpha", merchant="Oat Corner", date="2026-06-12"))
    only = lambda type_: ids(search(conn, AMS, now, category="Test Groceries Alpha", type_=type_))  # noqa: E731
    assert only("expense") == [D("9"), D("7")] and only("refund") == [D("2")]
    assert len(only(None)) == 3
