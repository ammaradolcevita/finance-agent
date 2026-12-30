"""The app screen's numbers on a real PostgreSQL (practice branch), every test rolled back.
All names are made up. Skipped unless run with: uv run --env-file .env pytest"""

from datetime import date
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services import transactions as tx
from app.services.dashboard import dashboard, previous_period
from tests.helpers import AMS, preview, record

MONTH = ("2026-06-01", "2026-06-15")          # the fixed test clock is 15 June 2026


def _coin_account(conn, now):
    acc.add_account(conn, name="Test Coins", description=None, unit="BTC", currency="EUR", opening_amount_eur=D("500"),
                    opening_units=D("0.01"), opening_date=None, opening_time=None, default_for=None,
                    price_ref=None, tz=AMS, now=now)


def test_totals_follow_the_ledger_rules(world):
    conn, now = world
    record(conn, now,
           T(amount_eur=D("2.40"), category="Test Groceries Alpha", context="<b>hungry</b>"),
           T(type="refund", amount_eur=D("1.00"), category="Test Groceries Alpha"),
           T(type="income", amount_eur=D("1000")),
           T(amount_eur=D("50"), category="Test Loans Zeta"),                  # loans never count
           T(type="transfer", amount_eur=D("100"), account="Test Main Bank", to_account="Test Card"))
    d = dashboard(conn, AMS, now, *MONTH)
    assert d.spending_eur == D("1.40") and d.income_eur == D("1000")
    assert d.hero.balance_eur == D("600") + D("150") + D("1000") - D("2.40") + D("1.00") - D("50")
    assert d.hero.label == "All accounts" and d.hero.accounts_count == 2
    g = d.spending_groups[0]
    assert (g.name, g.amount_eur, g.count, g.pct) == ("Test Groceries Alpha", D("1.40"), 2, 100)
    assert sum(x.spent_eur for x in d.days) == d.spending_eur
    assert any(t.context == "<b>hungry</b>" for t in d.transactions)   # raw text; the page escapes it


def test_profit_moved_from_the_work_account_is_received_once(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    record(conn, now, T(type="income", amount_eur=D("90"), account="Test Main Bank"),                # the profit itself
           T(type="transfer", amount_eur=D("34"), account="Test Main Bank", to_account="Test Card"),
           T(type="transfer", amount_eur=D("21"), account="Test Main Bank", to_account="Test Card", category="Test Loans Zeta"),
           T(type="income", amount_eur=D("7"), account="Test Card"))
    card = dashboard(conn, AMS, now, *MONTH, account="Test Card")
    assert card.income_eur == D("41") == sum(d.income_eur for d in card.days)                     # 34 + 7, not the borrowed 21
    assert {g.name: g.amount_eur for g in card.income_groups} == {"Profit from Test Main Bank": D("34"), "No category": D("7")}
    assert dashboard(conn, AMS, now, *MONTH).income_eur == D("41")                                # the work account is left out there
    assert dashboard(conn, AMS, now, *MONTH, account="Test Main Bank").income_eur == D("90")

    for name, kind in (("Test Savings", "savings"), ("Test Second Desk", "work")):
        acc.add_account(conn, name=name, description=None, unit="EUR", opening_amount_eur=D("0"), opening_units=None, opening_date=None,
                        opening_time=None, default_for=None, price_ref=None, tz=AMS, now=now, kind=kind)
    record(conn, now, T(type="transfer", amount_eur=D("52"), account="Test Main Bank", to_account="Test Savings"),
           T(type="transfer", amount_eur=D("13"), account="Test Main Bank", to_account="Test Second Desk"),     # work to work: not home yet
           T(type="transfer", amount_eur=D("6"), account="Test Savings", to_account="Test Card"))               # own money moved, not earned
    assert dashboard(conn, AMS, now, *MONTH, account="Test Savings").income_eur == D("52")
    assert dashboard(conn, AMS, now, *MONTH, account="Test Card").income_eur == D("41")
    assert dashboard(conn, AMS, now, *MONTH).income_eur == D("93")                                # 41 + 52


def test_own_money_coming_back_from_work_is_not_profit(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    back = T(type="transfer", amount_eur=D("88"), account="Test Main Bank", to_account="Test Card", tags=["own-money"])
    assert "Counts as: your own money" in preview(conn, now, back).transactions[0].summary
    assert "Counts as: profit" in preview(conn, now, back.model_copy(update={"tags": []})).transactions[0].summary
    tid = record(conn, now, T(type="transfer", amount_eur=D("88"), account="Test Card", to_account="Test Main Bank"), back).transaction_ids[1]
    received = lambda: dashboard(conn, AMS, now, *MONTH, account="Test Card").income_eur  # noqa: E731
    assert received() == D("0")
    tx.update_transaction(conn, tid, AMS, now, tags=[])                          # marked by mistake: now it is profit
    assert received() == D("88")


def test_borrowing_from_the_work_account_and_paying_it_back_is_no_income_and_no_spending(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    loan = T(type="transfer", amount_eur=D("61"), account="Test Main Bank", to_account="Test Card", category="Test Loans Zeta")
    assert "Counts as: a loan" in preview(conn, now, loan).transactions[0].summary
    out, _ = record(conn, now, loan, T(type="transfer", amount_eur=D("61"), account="Test Card", to_account="Test Main Bank",
                                       category="Test Loans Zeta")).transaction_ids
    d = dashboard(conn, AMS, now, *MONTH, account="Test Card")
    assert (d.received_eur, d.borrowed_eur, d.spending_eur, d.hero.balance_eur) == (D("0"), D("61"), D("0"), D("150"))
    tx.update_transaction(conn, out, AMS, now, category="")                      # it was profit after all
    assert dashboard(conn, AMS, now, *MONTH, account="Test Card").income_eur == D("61")


def test_received_and_borrowed_tell_a_returned_loan_from_a_new_one(world):
    conn, now = world
    loans = dict(category="Test Loans Zeta", account="Test Card")
    card = lambda: dashboard(conn, AMS, now, *MONTH, account="Test Card")  # noqa: E731
    record(conn, now, T(amount_eur=D("35"), merchant="Sam", **loans), T(type="income", amount_eur=D("12"), account="Test Card"))
    record(conn, now, T(type="income", amount_eur=D("35"), merchant=" sam ", **loans))           # Sam gives it back
    assert (card().received_eur, card().borrowed_eur, card().income_eur) == (D("47"), D("0"), D("12"))
    record(conn, now, T(amount_eur=D("10"), merchant="Sam", **loans), T(type="income", amount_eur=D("64"), merchant="Sam", **loans))
    assert (card().received_eur, card().borrowed_eur) == (D("57"), D("54"))                       # 10 was Sam's debt, 54 is new
    record(conn, now, T(amount_eur=D("54"), merchant="Sam", **loans), T(type="income", amount_eur=D("8"), merchant="Kim", **loans))
    assert (card().received_eur, card().borrowed_eur) == (D("57"), D("62"))                       # paid back; Kim's 8 is borrowed
    assert sum(d.income_eur for d in card().days) == D("57") and sum(d.income_eur for d in card().series) == D("12")
    everything = dashboard(conn, AMS, now, *MONTH)
    assert (everything.received_eur, everything.borrowed_eur) == (D("57"), D("62"))


def test_a_dollar_payout_is_the_same_amount_everywhere(world):
    conn, now = world
    conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES ('2026-06-15', 'USD', 'EUR', 0.9, 'test') ON CONFLICT DO NOTHING")
    acc.add_account(conn, name="Test Dollar Desk", description=None, unit="USD", opening_amount_eur=D("900"), opening_units=None,
                    opening_date=None, opening_time=None, default_for=None, price_ref=None, tz=AMS, now=now, kind="work")
    pay = dict(type="transfer", currency="USD", account="Test Dollar Desk", to_account="Test Card")
    record(conn, now, T(amount=D("100"), to_amount=D("87"), **pay))                               # 90 at the rate, 87 arrived
    assert dashboard(conn, AMS, now, *MONTH).income_eur == dashboard(conn, AMS, now, *MONTH, account="Test Card").income_eur == D("87")
    record(conn, now, T(amount=D("50"), to_amount=D("44"), category="Test Loans Zeta", **pay))
    assert dashboard(conn, AMS, now, *MONTH, account="Test Card").borrowed_eur == D("44")


def test_rows_carry_their_sign_and_look(world):
    conn, now = world
    record(conn, now,
           T(amount_eur=D("5"), category="Test Groceries Alpha"),
           T(type="income", amount_eur=D("700")),
           T(type="refund", amount_eur=D("2"), category="Test Groceries Alpha"),
           T(amount_eur=D("30"), category="Test Loans Zeta"),
           T(type="transfer", amount_eur=D("100"), account="Test Main Bank", to_account="Test Card"))
    look = {(t.type, t.category): (t.sign, t.tone, t.counts) for t in dashboard(conn, AMS, now, *MONTH).transactions}
    assert look[("expense", "Test Groceries Alpha")] == ("−", "expense", True)
    assert look[("income", None)] == ("+", "income", True)
    assert look[("refund", "Test Groceries Alpha")] == ("+", "refund", True)
    assert look[("expense", "Test Loans Zeta")] == ("−", "neutral", False)
    assert look[("transfer", None)] == ("", "transfer", False)
    on_card = {t.type: t for t in dashboard(conn, AMS, now, *MONTH, account="Test Card").transactions}
    assert on_card["transfer"].sign == "+"                       # money arriving on the card
    on_bank = {t.type: t for t in dashboard(conn, AMS, now, *MONTH, account="Test Main Bank").transactions}
    assert on_bank["transfer"].sign == "−"


def test_negative_opening_keeps_its_minus(world):
    conn, now = world
    acc.add_account(conn, name="Test Overdraft", description=None, unit="EUR", opening_amount_eur=D("-80"),
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    d = dashboard(conn, AMS, now, *MONTH, account="Test Overdraft")
    assert d.hero.balance_eur == D("-80")
    row = next(t for t in d.transactions if t.type == "opening")
    assert (row.sign, row.amount_eur) == ("−", D("80"))


def test_coins_are_shown_apart_from_the_euro_total(world):
    conn, now = world
    _coin_account(conn, now)
    d = dashboard(conn, AMS, now, *MONTH)
    assert d.hero.balance_eur == D("750") and d.hero.accounts_count == 2
    assert [(c.account, c.units, c.unit) for c in d.hero.coins] == [("Test Coins", D("0.01"), "BTC")]


def test_comparison_uses_the_same_days_of_last_month(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("1"), category="Test Rent Omega", date="2026-04-20"),          # tracking began earlier
           T(amount_eur=D("40"), category="Test Groceries Alpha", date="2026-05-10"),
           T(amount_eur=D("99"), category="Test Groceries Alpha", date="2026-05-20"),    # after 15 May: not compared
           T(amount_eur=D("25"), category="Test Groceries Alpha"))
    d = dashboard(conn, AMS, now, *MONTH)
    assert (d.prev_from, d.prev_to) == (date(2026, 5, 1), date(2026, 5, 15))
    assert d.prev_spending_eur == D("40") and d.spending_eur == D("25")
    assert d.spending_groups[0].prev_amount_eur == D("40")


def test_previous_period_rules():
    assert previous_period(date(2026, 3, 1), date(2026, 3, 31)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert previous_period(date(2026, 3, 1), date(2026, 3, 30)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert previous_period(date(2026, 1, 1), date(2026, 1, 19)) == (date(2025, 12, 1), date(2025, 12, 19))
    assert previous_period(date(2026, 6, 10), date(2026, 6, 16)) == (date(2026, 6, 3), date(2026, 6, 9))
    assert previous_period(date(2020, 1, 1), date(2026, 6, 15)) is None


def test_safe_to_spend_uses_the_spending_account(world):
    conn, now = world
    d = dashboard(conn, AMS, now, *MONTH)
    s = d.safe_to_spend
    assert s.account == "Test Card" and s.days_left == 16           # 15–30 June, today included
    assert s.per_day_eur == (D("150") / 16).quantize(D("0.01"))
    assert dashboard(conn, AMS, now, *MONTH, account="Test Main Bank").safe_to_spend is None


def test_quick_categories_start_with_the_most_used(world):
    conn, now = world
    record(conn, now, *[T(amount_eur=D("1"), category="Test Rent Omega") for _ in range(2)],
           T(amount_eur=D("1"), category="Test Groceries Alpha"))
    quick = dashboard(conn, AMS, now, *MONTH).quick_categories
    assert quick[:2] == ["Test Rent Omega", "Test Groceries Alpha"]
    assert "Test Loans Zeta" not in quick and len(quick) <= 8


def test_list_limit_and_has_more(world):
    conn, now = world
    record(conn, now, *[T(amount_eur=D(str(i + 1)), category="Test Groceries Alpha") for i in range(4)])
    d = dashboard(conn, AMS, now, *MONTH, limit=3)
    assert len(d.transactions) == 3 and d.has_more


def test_unknown_account_is_a_clear_error(world):
    conn, now = world
    with pytest.raises(UserError) as e:
        dashboard(conn, AMS, now, account="No Such Account")
    assert e.value.code == "unknown_account"


def test_long_periods_are_grouped_by_month(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("3"), category="Test Groceries Alpha", date="2026-01-05"),
           T(amount_eur=D("4"), category="Test Groceries Alpha"))
    d = dashboard(conn, AMS, now, "2000-01-01", "2026-06-15")
    assert d.bucket == "month" and all(p.day.day == 1 for p in d.series)
    assert d.prev_from is None                                      # nothing sensible to compare with


def test_voided_records_disappear(world):
    from app.services import transactions as tx

    conn, now = world
    saved = record(conn, now, T(amount_eur=D("9.99"), category="Test Groceries Alpha"))
    tx.void_transaction(conn, saved.transaction_ids[0], "entered twice")
    d = dashboard(conn, AMS, now, *MONTH)
    assert d.spending_eur == 0 and all(t.id != saved.transaction_ids[0] for t in d.transactions)


def test_search_and_category_narrow_only_the_list(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("3"), category="Test Groceries Alpha", merchant="Oat Corner", context="50% off"),
           T(amount_eur=D("7"), category="Test Rent Omega"))
    found = dashboard(conn, AMS, now, *MONTH, text="oat corner")
    assert [t.merchant for t in found.transactions] == ["Oat Corner"] and found.spending_eur == D("10")
    assert [t.merchant for t in dashboard(conn, AMS, now, *MONTH, text="50%").transactions] == ["Oat Corner"]
    only_literal = dashboard(conn, AMS, now, *MONTH, text="%").transactions          # % is a literal, not "anything"
    assert [t.merchant for t in only_literal] == ["Oat Corner"]
    assert {t.category for t in dashboard(conn, AMS, now, *MONTH, category="Test Rent Omega").transactions} == {
        "Test Rent Omega"}


def test_no_comparison_with_a_stretch_before_tracking_began(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("40"), category="Test Groceries Alpha", date="2026-05-10"),
           T(amount_eur=D("25"), category="Test Groceries Alpha"))
    d = dashboard(conn, AMS, now, *MONTH)          # 1–15 May would start before the first record (10 May)
    assert d.prev_from is None and d.prev_spending_eur is None
    assert d.spending_groups[0].prev_amount_eur is None


# --- groups, daily plan, icons (migration 003) ----------------------------------------------

def test_accounts_can_sit_in_groups(world):
    conn, _ = world      # _ is the fixed clock
    acc.update_account(conn, "Test Card", group="Spending ")
    acc.update_account(conn, "Test Main Bank", group="Spending", sort_order=2)
    groups = {a.name: (a.group_name, a.sort_order) for a in acc.list_accounts(conn)}
    assert groups["Test Card"] == ("Spending", 0) and groups["Test Main Bank"] == ("Spending", 2)
    folder = dashboard(conn, AMS, _, *MONTH).account_groups[0]
    assert (folder.name, folder.total_eur, folder.accounts) == ("Spending", D("750"), ["Test Card", "Test Main Bank"])
    acc.update_account(conn, "Test Card", group="")                 # out of the group again
    assert {a.name: a.group_name for a in acc.list_accounts(conn)}["Test Card"] is None


def test_own_daily_plan_wins_and_days_above_it_are_marked(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("12"), category="Test Groceries Alpha"),
           T(amount_eur=D("500"), category="Test Rent Omega", account="Test Card"))   # rent is not "a day above plan"
    acc.update_account(conn, "Test Card", daily_plan_eur=D("10"))
    s = dashboard(conn, AMS, now, *MONTH).safe_to_spend
    assert (s.per_day_eur, s.is_custom, s.spent_today_eur, s.left_today_eur) == (D("10"), True, D("12"), D("0"))
    today = next(x for x in dashboard(conn, AMS, now, *MONTH).days if x.day == date(2026, 6, 15))
    assert (today.daily_eur, today.above_plan_by_eur) == (D("12"), D("2"))
    acc.update_account(conn, "Test Card", daily_plan_eur=D("0"))      # 0 = back to the calculated plan
    s = dashboard(conn, AMS, now, *MONTH).safe_to_spend
    assert not s.is_custom and s.per_day_eur == s.calculated_per_day_eur


def test_daily_plan_must_be_a_money_amount(world):
    conn, _ = world
    with pytest.raises(UserError):
        acc.update_account(conn, "Test Card", daily_plan_eur=D("-5"))
    with pytest.raises(UserError):
        acc.update_account(conn, "Test Card", daily_plan_eur=D("1.234"))


def test_categories_carry_an_icon(world):
    from app.services import categories as cats

    conn, now = world
    assert cats.add_category(conn, "Test Tram Beta", icon="🚋").category.icon == "🚋"
    assert cats.update_category(conn, "Test Groceries Alpha", icon="logo:ah").category.icon == "logo:ah"
    assert cats.update_category(conn, "Test Groceries Alpha", icon="").category.icon is None
    icons = {c.name: c.icon for c in dashboard(conn, AMS, now, *MONTH).categories}
    assert icons["Test Tram Beta"] == "🚋"
    with pytest.raises(UserError):
        cats.update_category(conn, "Test Tram Beta", icon="x" * 30)


def test_account_kind_picks_the_screens_and_can_change(world):
    conn, now = world
    kinds = {a.name: a.kind for a in acc.list_accounts(conn)}
    assert kinds == {"Test Card": "spending", "Test Main Bank": "other"}   # the daily card starts as spending
    acc.update_account(conn, "Test Main Bank", kind="Work")                 # any letter case
    assert {a.name: a.kind for a in acc.list_accounts(conn)}["Test Main Bank"] == "work"
    acc.add_account(conn, name="Test Savings", description=None, unit="EUR", opening_amount_eur=D("10"),
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now, kind="savings")
    assert {a.name: a.kind for a in acc.list_accounts(conn)}["Test Savings"] == "savings"
    logged = conn.execute("SELECT new_values->>'kind' FROM change_log WHERE entity = 'account' "
                          "AND new_values ? 'kind'").fetchall()
    assert logged == [("work",)]                                         # the change is in the change log


def test_account_kind_must_be_known(world):
    conn, _ = world
    with pytest.raises(UserError):
        acc.update_account(conn, "Test Card", kind="piggy bank")


def test_coins_count_at_their_live_price_when_known(world, monkeypatch):
    from app.services import coins
    conn, now = world
    _coin_account(conn, now)
    monkeypatch.setattr(coins, "_get_json", lambda url: {"bitcoin": {"eur": 80000}})
    d = dashboard(conn, AMS, now, *MONTH)
    assert (d.hero.balance_eur, d.hero.coins_value_eur, d.hero.coins) == (D("1550.00"), D("800.00"), [])
