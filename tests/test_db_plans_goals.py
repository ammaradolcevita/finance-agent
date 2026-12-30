"""Planned payments, goals, the work account, expense vs income categories and coin values, on the practice
branch (every test rolled back). All names are made up. Fixed clock: Monday 15 June 2026, 15:00 Amsterdam."""

from datetime import date
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services import categories as cats
from app.services import coins
from app.services import goals
from app.services import notes as notes_service
from app.services import plans
from app.services.dashboard import dashboard
from tests.helpers import AMS, preview, record

TODAY = date(2026, 6, 15)


def test_income_cant_use_an_expense_category_and_back(world):
    conn, now = world
    p = preview(conn, now, T(type="income", amount_eur=D("100"), category="Test Groceries Alpha"))
    assert p.status == "needs_info" and "income category" in p.questions[0] and "Test Salary Sigma" in p.questions[0]
    p = preview(conn, now, T(amount_eur=D("5"), category="Test Salary Sigma"))
    assert p.status == "needs_info"
    record(conn, now, T(type="income", amount_eur=D("100"), category="Test Salary Sigma"),
           T(type="income", amount_eur=D("20"), category="Test Loans Zeta"))          # loans: both sides


def test_new_subcategory_takes_its_parents_side(world):
    conn, _ = world
    assert cats.add_category(conn, "Test Bonus", parent="Test Salary Sigma").category.side == "income"
    assert cats.add_category(conn, "Test Fees", side="both").category.side == "both"
    with pytest.raises(UserError):
        cats.add_category(conn, "Test Odd", side="sideways")


def test_monthly_plan_moves_on_when_paid_and_totals_count_it_twice(world):
    conn, now = world
    p = plans.save_plan(conn, TODAY, title="Test Music", amount_eur=D("10"), due_date="2026-06-30",
                        repeat="monthly", category="Test Groceries Alpha").plan
    plans.save_plan(conn, TODAY, title="Test Coffee machine", amount_eur=D("89"), due_date="2026-08-03", category="Test Groceries Alpha")
    out = plans.list_plans(conn, TODAY)
    assert (out.this_month_left_eur, out.next_month_eur) == (D("10"), D("10"))      # August is not "next month"
    assert [x.days_left for x in out.plans] == [15, 49]
    tx_id = record(conn, now, T(amount_eur=D("10"), category="Test Groceries Alpha")).transaction_ids[0]
    moved = plans.mark_paid(conn, TODAY, p.id, tx_id).plan
    assert moved.due_date == date(2026, 7, 30) and moved.last_paid_on == TODAY


def test_the_31st_stays_the_31st(world):
    assert plans.add_months(date(2026, 1, 31), 1, 31) == date(2026, 2, 28)
    assert plans.add_months(date(2026, 2, 28), 1, 31) == date(2026, 3, 31)


def test_one_off_plan_is_done_and_removed_plans_disappear(world):
    conn, _ = world
    a = plans.save_plan(conn, TODAY, title="Test Shoes", amount_eur=D("60"), due_date="2026-06-20", category="Test Groceries Alpha").plan
    b = plans.save_plan(conn, TODAY, title="Test Gym", amount_eur=D("30"), due_date="2026-06-25", category="Test Groceries Alpha").plan
    plans.mark_paid(conn, TODAY, a.id)
    plans.save_plan(conn, TODAY, plan_id=b.id, remove=True)
    assert plans.list_plans(conn, TODAY).plans == []


def test_safe_to_spend_keeps_planned_money_aside(world):
    conn, now = world
    before = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15").safe_to_spend
    plans.save_plan(conn, TODAY, title="Test Insurance", amount_eur=D("32"), due_date="2026-06-28", category="Test Groceries Alpha")
    after = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15").safe_to_spend
    assert after.planned_left_eur == D("32")
    assert after.per_day_eur == ((D("150") - D("32")) / 16).quantize(D("0.01"))
    assert after.per_day_eur < before.per_day_eur


def test_avoid_goal_counts_ticked_days_and_the_streak(world):
    conn, now = world
    g = goals.save_goal(conn, AMS, now, account="Test Card", type="avoid", title="No chips", emoji="🥔").goal
    for day in ("2026-06-12", "2026-06-13", "2026-06-14"):
        goals.mark_day(conn, AMS, now, g.id, day, True)
    g = goals.mark_day(conn, AMS, now, g.id, "2026-06-10", True).goal
    assert (g.streak, g.best_streak, len(g.held_days)) == (3, 3, 4)           # today is still open
    g = goals.mark_day(conn, AMS, now, g.id, "2026-06-15", True).goal
    assert g.streak == 4
    assert goals.mark_day(conn, AMS, now, g.id, "2026-06-15", False).goal.streak == 3     # untick
    with pytest.raises(UserError):
        goals.mark_day(conn, AMS, now, g.id, "2026-06-16", True)                         # the future


def test_limit_and_no_spend_goals_count_themselves(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("12"), category="Test Groceries Alpha", date="2026-06-03"))
    lim = goals.save_goal(conn, AMS, now, account="Test Card", type="limit", target_eur=D("40"),
                          category="Test Groceries Alpha").goal
    assert (lim.progress_eur, lim.pct, lim.done) == (D("12"), 30, True)
    assert lim.per_day_left_eur == (D("28") / 16).quantize(D("0.01"))
    ns = goals.save_goal(conn, AMS, now, account="Test Card", type="no_spend", target_days=10).goal
    assert ns.days_counted == 13 and ns.done                       # 1–14 June, one day with spending
    with pytest.raises(UserError):
        goals.save_goal(conn, AMS, now, account="Test Card", type="limit")


def test_profit_goal_in_percent_of_the_start_balance(world):
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="work")
    record(conn, now, T(type="income", amount_eur=D("50"), account="Test Main Bank", category="Test Salary Sigma"),
           T(amount_eur=D("20"), account="Test Main Bank", category="Test Groceries Alpha"))
    g = goals.save_goal(conn, AMS, now, account="Test Main Bank", target_pct=D("10")).goal
    assert g.type == "profit" and g.progress_eur == D("30")
    w = goals.work(conn, AMS, now, "Test Main Bank", date(2026, 6, 1), TODAY)
    assert (w.result_eur, w.profit_days, w.loss_days) == (D("30"), 1, 0)
    assert w.months[-1].month == date(2026, 6, 1) and w.goal.id == g.id
    # the work account's profit and loss don't count as everyday spending or income in "All accounts"
    d = dashboard(conn, AMS, now, "2026-06-01", "2026-06-15")
    assert (d.spending_eur, d.income_eur) == (D("0"), D("0"))


def test_last_months_goals_can_be_repeated(world):
    conn, now = world
    goals.save_goal(conn, AMS, now, account="Test Card", type="avoid", title="No taxi", month="2026-05")
    out = goals.copy_goals(conn, AMS, now, "Test Card")
    assert [g.title for g in out.goals] == ["No taxi"] and out.history[0].month == date(2026, 5, 1)


def test_investment_value_over_time_with_a_fake_price_service(world, monkeypatch):
    conn, now = world
    acc.add_account(conn, name="Test Coin A", description=None, unit="BTC", currency="EUR", opening_amount_eur=D("300"),
                    opening_units=D("4"), opening_date="2026-06-01", opening_time=None, default_for=None,
                    price_ref=None, tz=AMS, now=now)
    day_ms = lambda d: int(__import__("datetime").datetime(2026, 6, d, tzinfo=__import__("datetime").timezone.utc).timestamp() * 1000)  # noqa: E731

    def fake(url):
        if "simple/price" in url:
            return {"bitcoin": {"eur": 90}}
        return {"prices": [[day_ms(d), 70 + d] for d in range(1, 15)]}
    monkeypatch.setattr(coins, "_get_json", fake)
    inv = coins.investment(conn, AMS, now, "Test Coin A", "1m")
    assert (inv.units, inv.value_eur, inv.invested_eur, inv.gain_eur) == (D("4"), D("360.00"), D("300"), D("60.00"))
    assert inv.series[0].day == date(2026, 6, 1) and inv.series[0].value_eur == D("284.00")    # 4 × 71
    assert inv.series[-1].value_eur == D("360.00")
    assert {a.name: a.kind for a in acc.list_accounts(conn)}["Test Coin A"] == "investment"
    acc.update_account(conn, "Test Coin A", notes="# Why\nLong term.")
    assert coins.investment(conn, AMS, now, "Test Coin A").about == "# Why\nLong term."
    # one "About" text only: the coin screen and the notes list show the same, even after a second edit
    acc.update_account(conn, "Test Coin A", notes="Changed my mind.")
    about = [n for n in notes_service.list_notes(conn, "Test Coin A").notes if n.title == "About"]
    assert len(about) == 1 and about[0].pinned and about[0].body == "Changed my mind."
    assert coins.investment(conn, AMS, now, "Test Coin A").about == "Changed my mind."
    acc.update_account(conn, "Test Coin A", notes="")                       # empty text removes it
    assert coins.investment(conn, AMS, now, "Test Coin A").about is None


def test_no_price_service_no_crash(world):
    conn, now = world
    acc.add_account(conn, name="Test Coin B", description=None, unit="ETH", currency="EUR", opening_amount_eur=D("10"),
                    opening_units=D("2"), opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    inv = coins.investment(conn, AMS, now, "Test Coin B")
    assert inv.value_eur is None and "can't be reached" in inv.price_note


def _coin_with_old_buys(conn, now):
    """A coin account (no opening) with buys in two different months: March and June 2026."""
    acc.add_account(conn, name="Test Coin C", description=None, unit="ETH", currency="EUR", opening_amount_eur=None,
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    record(conn, now, T(type="transfer", amount=D("200"), account="Test Card", to_account="Test Coin C",
                        units=D("5"), unit="ETH", date="2026-03-10", context="first buy"),
           T(type="transfer", amount=D("100"), account="Test Card", to_account="Test Coin C",
             units=D("2.5"), unit="ETH", date="2026-06-12"))


def test_coin_account_lists_every_buy_whatever_the_period(world):
    conn, now = world
    _coin_with_old_buys(conn, now)
    inv = coins.investment(conn, AMS, now, "Test Coin C")
    assert [(t.day, t.units, t.amount_eur, t.sign) for t in inv.trades] == [
        (date(2026, 6, 12), D("2.5"), D("100.00"), "+"), (date(2026, 3, 10), D("5"), D("200.00"), "+")]
    assert inv.units == D("7.5") and inv.invested_eur == D("300.00")
    assert "can't be reached" in inv.price_note            # offline: no price, but the buys are still there


def test_backup_price_service_when_coingecko_fails(world, monkeypatch):
    conn, now = world
    _coin_with_old_buys(conn, now)
    import datetime as dt

    def fake(url):
        if "coingecko" in url:
            raise OSError("rate limited")
        if "/spot" in url:
            assert url == "https://api.coinbase.com/v2/prices/ETH-EUR/spot"
            return {"data": {"amount": "40.00", "base": "ETH", "currency": "EUR"}}
        assert "products/ETH-EUR/candles?granularity=86400" in url
        days = [dt.date(2026, 3, 1) + dt.timedelta(days=i) for i in range(106)]       # 1 Mar - 14 Jun, newest first
        return [[int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp()), 1, 2, 3, 30, 9]
                for d in reversed(days)]
    monkeypatch.setattr(coins, "_get_json", fake)
    inv = coins.investment(conn, AMS, now, "Test Coin C")
    assert (inv.price_eur, inv.value_eur, inv.gain_eur) == (D("40.00"), D("300.00"), D("0.00"))
    assert inv.price_note is None and len(inv.trades) == 2           # value AND chart from the backup service
    assert inv.series[0].day == date(2026, 3, 10) and inv.series[0].value_eur == D("150.00")   # 5 coins x 30
    assert inv.series[-1].value_eur == D("300.00")                                                # today: 7.5 x 40


def test_chart_short_but_value_shown_when_both_histories_fail(world, monkeypatch):
    conn, now = world
    _coin_with_old_buys(conn, now)

    def fake(url):
        if "/spot" in url:
            return {"data": {"amount": "40.00"}}
        raise OSError("down")
    monkeypatch.setattr(coins, "_get_json", fake)
    inv = coins.investment(conn, AMS, now, "Test Coin C")
    assert inv.value_eur == D("300.00") and "history" in inv.price_note


def _fake_prices(monkeypatch, price=40):
    """Price today and a daily history for every day of 2026 (made-up numbers)."""
    import datetime as dt

    def fake(url):
        if "simple/price" in url:
            return {cid: {"eur": price, "usd": price} for cid in ("ethereum", "solana")}
        days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(166)]
        return {"prices": [[int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp() * 1000), 30]
                           for d in days]}
    monkeypatch.setattr(coins, "_get_json", fake)


def test_chart_all_time_starts_at_the_first_buy_and_custom_dates_work(world, monkeypatch):
    conn, now = world
    _coin_with_old_buys(conn, now)
    _fake_prices(monkeypatch)
    inv = coins.investment(conn, AMS, now, "Test Coin C")                       # default: all time
    assert (inv.range, inv.chart_from, inv.chart_to) == ("all", date(2026, 3, 10), TODAY)
    assert inv.series[0].day == date(2026, 3, 10) and inv.series[0].invested_eur == D("200")
    inv = coins.investment(conn, AMS, now, "Test Coin C", "custom", "2026-04-01", "2026-05-31")
    assert (inv.series[0].day, inv.series[-1].day) == (date(2026, 4, 1), date(2026, 5, 31))
    assert inv.value_eur == D("300.00")                     # the value is always today's, whatever the chart shows
    inv = coins.investment(conn, AMS, now, "Test Coin C", "custom", "2026-06-01", "2030-01-01")
    assert inv.chart_to == TODAY                             # never past today
    with pytest.raises(UserError):
        coins.investment(conn, AMS, now, "Test Coin C", "custom", "2026-06-10", "2026-06-01")
    with pytest.raises(UserError):
        coins.investment(conn, AMS, now, "Test Coin C", "custom", "10-06-2026", None)


def test_any_new_coin_gets_the_same_screen(world, monkeypatch):
    conn, now = world
    acc.add_account(conn, name="Test Coin D", description=None, unit="SOL", currency="EUR", opening_amount_eur=None,
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now)
    record(conn, now, T(type="transfer", amount=D("90"), account="Test Card", to_account="Test Coin D",
                        units=D("20"), unit="SOL", date="2026-05-02"))
    _fake_prices(monkeypatch, price=5)
    inv = coins.investment(conn, AMS, now, "Test Coin D")
    assert (inv.units, inv.value_eur, inv.gain_eur, inv.chart_from) == (D("20"), D("100.00"), D("10.00"), date(2026, 5, 2))
    assert [(t.units, t.amount_eur) for t in inv.trades] == [(D("20"), D("90.00"))]
    assert {a.name: a.kind for a in acc.list_accounts(conn)}["Test Coin D"] == "investment"


def test_plan_and_goal_changes_leave_a_trace_in_the_change_log(world):
    conn, now = world

    def actions(entity, entity_id):
        return [r[0] for r in conn.execute("SELECT action FROM change_log WHERE entity = %s AND entity_id = %s "
                                           "ORDER BY id", (entity, entity_id)).fetchall()]

    p = plans.save_plan(conn, TODAY, title="Test Phone", amount_eur=D("20"), due_date="2026-06-28", repeat="monthly", category="Test Groceries Alpha").plan
    plans.save_plan(conn, TODAY, plan_id=p.id, amount_eur=D("25"))
    plans.mark_paid(conn, TODAY, p.id)
    plans.save_plan(conn, TODAY, plan_id=p.id, remove=True)
    assert actions("plan", p.id) == ["create", "update", "paid", "remove"]
    old, new = conn.execute("SELECT old_values, new_values FROM change_log WHERE entity = 'plan' AND entity_id = %s "
                            "AND action = 'update'", (p.id,)).fetchone()
    assert old == {"amount_eur": "20.00"} and new == {"amount_eur": "25"}      # only what changed

    g = goals.save_goal(conn, AMS, now, account="Test Card", type="avoid", title="No sweets").goal
    goals.save_goal(conn, AMS, now, goal_id=g.id, title="No sweets at all")
    goals.mark_day(conn, AMS, now, g.id, None, True)
    goals.save_goal(conn, AMS, now, goal_id=g.id, remove=True)
    assert actions("goal", g.id) == ["create", "update", "tick", "remove"]
