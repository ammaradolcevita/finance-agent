"""Accounts in EUR and USD, on the practice branch (every test rolled back). Rates come from a fake ECB service:
1 USD = 0.90 EUR. Fixed clock: Monday 15 June 2026, 15:00 Amsterdam. All names are made up."""

from datetime import date
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services import coins, fx
from app.services import transactions as tx
from app.services.dashboard import dashboard
from tests.helpers import AMS, preview, record

RATE = {"USD": {"EUR": "0.90"}, "EUR": {"USD": "1.1111"}}


@pytest.fixture
def rates(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        base = url.split("from=")[1][:3]
        quote = url.split("to=")[1][:3]
        return {"rates": {quote: RATE[base][quote]}}
    monkeypatch.setattr(fx, "_get_json", fake)
    return calls


def _usd_account(conn, now, name="Test Work", opening="1000"):
    return acc.add_account(conn, name=name, description=None, unit="USD", opening_amount_eur=D(opening),
                           opening_units=None, opening_date=None, opening_time=None, default_for=None,
                           price_ref=None, tz=AMS, now=now, kind="work")


def test_a_dollar_account_keeps_dollars_and_shows_euros_in_the_total(world, rates):
    conn, now = world
    a = _usd_account(conn, now).account
    assert (a.unit, a.currency, a.balance, a.balance_eur) == ("USD", "USD", D("1000"), None)
    record(conn, now, T(type="income", amount=D("200"), account="Test Work", category="Test Salary Sigma"))
    d = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15", account="Test Work")
    assert (d.currency, d.hero.balance_eur, d.income_eur) == ("USD", D("1200"), D("200"))
    total = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15")
    assert total.total_eur == D("600") + D("150") + D("1080.00") and total.total_complete   # 1200 $ × 0.90
    work = next(x for x in total.accounts if x.name == "Test Work")
    assert work.balance_eur == D("1080.00")


def test_dollars_paid_from_a_euro_card_are_converted_and_kept(world, rates):
    conn, now = world
    p = preview(conn, now, T(amount=D("12"), currency="USD", category="Test Groceries Alpha"))
    assert p.status == "ready" and "10.80 €" in p.transactions[0].summary
    tid = tx.save_draft(conn, p.draft_id).transaction_ids[0]
    row = conn.execute("SELECT amount, amount_eur, units, unit FROM transactions WHERE id = %s", (tid,)).fetchone()
    assert row == (D("10.80"), D("10.80"), D("12"), "USD")
    assert {a.name: a.balance for a in acc.list_accounts(conn)}["Test Card"] == D("139.20")


def test_transfer_from_dollars_to_euros_records_both_sides(world, rates):
    conn, now = world
    _usd_account(conn, now)
    record(conn, now, T(type="transfer", amount=D("500"), account="Test Work", to_account="Test Card"))
    bal = {a.name: a.balance for a in acc.list_accounts(conn)}
    assert (bal["Test Work"], bal["Test Card"]) == (D("500"), D("600.00"))          # 150 € + 450 €
    record(conn, now, T(type="transfer", amount=D("100"), account="Test Work", to_account="Test Card",
                        to_amount=D("88.50")))                                    # what really arrived wins
    assert {a.name: a.balance for a in acc.list_accounts(conn)}["Test Card"] == D("688.50")


def test_without_a_rate_nothing_is_guessed(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        preview(conn, now, T(amount=D("12"), currency="USD", category="Test Groceries Alpha"))
    assert e.value.code == "rate_unavailable"


def test_rates_are_saved_once(world, rates):
    conn, _ = world
    assert fx.rate(conn, date(2026, 6, 12), "USD", "EUR") == D("0.90")
    assert fx.rate(conn, date(2026, 6, 12), "USD", "EUR") == D("0.90")
    assert len(rates) == 1


def test_currency_changes_only_before_any_records(world, rates):
    conn, now = world
    acc.add_account(conn, name="Test Fresh", description=None, unit="EUR", opening_amount_eur=D("100"),
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    a = acc.update_account(conn, "Test Fresh", currency="USD").account
    assert (a.unit, a.currency, a.balance) == ("USD", "USD", D("100"))
    with pytest.raises(UserError) as e:
        acc.update_account(conn, "Test Card", currency="USD")
    assert e.value.code in ("has_records", "invalid_default")


def test_coins_valued_in_dollars(world, rates, monkeypatch):
    conn, now = world
    acc.add_account(conn, name="Test Coin A", description=None, unit="BTC", opening_amount_eur=D("400"),
                    opening_units=D("5"), opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    monkeypatch.setattr(coins, "_get_json", lambda url: {"bitcoin": {"eur": 72, "usd": 80}} if "simple" in url
                        else {"prices": []})
    inv = coins.investment(conn, AMS, now, "Test Coin A")
    assert (inv.currency, inv.invested_eur, inv.value_eur, inv.gain_eur) == ("USD", D("400"), D("400.00"), D("0.00"))
    d = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15")
    lite = next(x for x in d.accounts if x.name == "Test Coin A")
    assert (lite.value, lite.value_eur) == (D("400.00"), D("360.00"))
