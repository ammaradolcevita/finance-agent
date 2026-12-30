"""The handbook must be true: every worked example is really previewed and saved on the practice branch (rolled back),
and the texts may only name tools that exist."""

import re
from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.guide import RECIPES, TOPICS, guide
from app.instructions import SERVER_INSTRUCTIONS
from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services import categories as cats
from app.services.dashboard import dashboard
from app.services.overview import accounts_overview
from tests.helpers import AMS, preview, record


@pytest.fixture
def anyio_backend():
    return "asyncio"


NAMES = {"Card": "Test Card", "Savings": "Test Main Bank", "Dollars": "Test Dollars", "Coins": "Test Guide Coins", "Desk": "Test Desk", "Rent": "Test Rent Omega", "Salary": "Test Salary Sigma",
         "Cafe": "Test Groceries Alpha", "Loans": "Test Loans Zeta"}


def _tx(example: dict) -> T:
    return T(**{k: NAMES.get(v, v) if k in ("account", "to_account", "category") else v for k, v in example.items()})


def _state(conn, now):
    out = accounts_overview(conn, AMS, now, date_from="2026-06-15")
    card = next(a for a in out.accounts if a.account == "Test Card")
    assert not out.warnings
    return card.end_eur, out.spending_eur, out.income_eur


def _card(conn, now):
    d = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15", account="Test Card")
    return d.spending_eur, d.received_eur, d.borrowed_eur


def _dollar_account(conn, now):
    conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES ('2026-06-15', 'USD', 'EUR', 0.9, 'test') "
                 "ON CONFLICT DO NOTHING")
    acc.add_account(conn, name="Test Dollars", description=None, unit="USD", opening_amount_eur=D("1000"),
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None, tz=AMS,
                    now=now - timedelta(hours=1))


@pytest.mark.parametrize("recipe", RECIPES, ids=lambda r: r.situation)
def test_every_example_in_the_handbook_really_works(world, recipe):
    conn, now = world
    _dollar_account(conn, now)
    acc.add_account(conn, name="Test Guide Coins", description=None, unit="BTC", currency="EUR", opening_amount_eur=None,
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None, tz=AMS,
                    now=now - timedelta(hours=1))
    acc.add_account(conn, name="Test Desk", description=None, unit="EUR", opening_amount_eur=D("900"), opening_units=None,
                    opening_date=None, opening_time=None, default_for=None, price_ref=None, tz=AMS, now=now - timedelta(hours=1), kind="work")
    for needed in recipe.needs:
        record(conn, now, _tx(needed))
    before, card = _state(conn, now), _card(conn, now)
    record(conn, now, *[_tx(t) for t in recipe.transactions])
    after = _state(conn, now)
    assert [a - b for a, b in zip(after, before)] == [D(recipe.card), D(recipe.spending), D(recipe.income)]
    assert [a - b for a, b in zip(_card(conn, now), card)] == [D(recipe.spending), D(recipe.received), D(recipe.borrowed)]
    assert f"{recipe.situation}: balance {recipe.card}, " in guide("what_counts")


def test_the_rules_fit_where_clients_cut_them():
    assert len(SERVER_INSTRUCTIONS) < 2000


@pytest.mark.anyio
async def test_the_texts_name_only_tools_that_exist_and_every_tool_for_claude():
    from mcp import Client

    from app.server import mcp
    async with Client(mcp) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
    text = SERVER_INSTRUCTIONS + "".join(guide(t) for t in TOPICS)
    verbs = r"\b(?:get|open|save|find|run|list|update|void|merge|add|mark|preview|repeat|forecast)_[a-z_]+\b"
    named = set(re.findall(verbs, text))
    assert named <= tools, f"these don't exist: {named - tools}"
    missing = {t for t in tools if t not in text and not t.startswith("app_")}
    assert not missing, f"the handbook never mentions: {missing}"


@pytest.mark.anyio
async def test_what_changes_something_is_on_the_only_after_a_yes_list_and_the_readme_counts_the_tools():
    """A new tool can't be forgotten: Claude must know that it needs a yes, and the README must not lag behind."""
    from pathlib import Path

    from mcp import Client

    from app.server import mcp
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    page_only = {n for n in tools if n.startswith("app_") and n != "app_guide"}
    listed = guide("about").split("ONLY AFTER A YES:")[1].split("IMPOSSIBLE:")[0]
    changing = {n for n, t in tools.items() if not (t.annotations and t.annotations.read_only_hint)} - page_only - {"preview_transactions"}
    assert not {n for n in changing if n not in listed}
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert {int(n) for n in re.findall(r"(\d+) (?:typed )?tools", readme)} == {len(tools)}
    assert f"{len(tools) - len(page_only)} are for Claude. {len(page_only)} are visible only" in readme
    assert f"A {len(TOPICS)}-topic handbook" in readme


# --- the bugs the examples would have hit ------------------------------------------------------------------

def test_lending_works_even_if_the_loans_category_is_marked_as_income(world):
    conn, now = world
    conn.execute("UPDATE categories SET side = 'income' WHERE name = 'Test Loans Zeta'")
    assert preview(conn, now, T(amount_eur=D("30"), category="Test Loans Zeta", merchant="Sam")).status == "ready"


def test_everything_inside_a_loans_category_is_a_loan(world):
    conn, _ = world
    c = cats.add_category(conn, "Test Loans Friends", kind="regular", parent="Test Loans Zeta").category
    assert (c.kind, c.side) == ("excluded", "both")
    child = cats.add_category(conn, "Test Rent Garage", parent="Test Rent Omega").category
    assert child.kind == "structural"                                  # a subcategory follows its parent


def test_the_new_value_of_a_dollar_account_is_in_dollars(world):
    conn, now = world
    _dollar_account(conn, now)
    asked = preview(conn, now, T(type="revaluation", account="Test Dollars"))
    assert "in dollars" in asked.questions[0]
    p = preview(conn, now, T(type="revaluation", account="Test Dollars", new_value_eur=D("1100")))
    assert "new value 1100.00 $ (was 1000.00 $)" in p.transactions[0].summary


def test_a_back_dated_value_is_compared_with_the_balance_of_that_day(world):
    conn, now = world
    later = now + timedelta(days=5)
    record(conn, later, T(amount_eur=D("50"), category="Test Groceries Alpha"))          # after the day we talk about
    record(conn, later, T(type="revaluation", account="Test Card", new_value_eur=D("160"), date="2026-06-17"))
    balance = next(a.balance for a in acc.list_accounts(conn) if a.name == "Test Card")
    assert balance == D("110")                                          # 160 on 17 June, then 50 spent


def test_product_prices_are_kept_in_the_accounts_money(world):
    conn, now = world
    p = preview(conn, now, T(amount=D("10"), currency="USD", amount_eur=D("9.40"), category="Test Groceries Alpha",
                             items=[{"name_raw": "test soup"}]))
    assert p.transactions[0].items[0].price_eur == D("9.40")


def test_an_impossible_date_is_explained(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        preview(conn, now, T(amount_eur=D("1"), category="Test Groceries Alpha"),
                T(amount_eur=D("1"), category="Test Groceries Alpha", date="2026-02-30"))
    assert e.value.code == "invalid_date" and e.value.message.startswith("#2: ")
