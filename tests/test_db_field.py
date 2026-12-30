"""The coin field from real records, on the practice branch (rolled back). All data is made up.
The world: "Test Card" opened on 15 June 2026 with 150 euros, so the field has 16 days (15-30 June)."""

from datetime import timedelta
from decimal import Decimal as D

from app.models import TransactionIn as T
from app.services import field, plans
from tests.helpers import AMS, balance, record

G = "Test Groceries Alpha"


def _field(conn, now):
    account_id = conn.execute("SELECT id FROM accounts WHERE name = 'Test Card'").fetchone()[0]
    return field.load(conn, AMS, now, account_id)


def test_the_field_starts_on_the_opening_day(world):
    conn, now = world
    f = _field(conn, now)
    assert (f.first_day, f.today, f.last_day, len(f.days)) == (15, 15, 30, 16)
    assert (f.per_day, f.today_left, f.buffer) == (D("9.38"), D("9.38"), D("0.00"))          # 150 / 16


def test_every_category_counts_the_same_except_loans(world):
    conn, now = world
    later = now + timedelta(days=4)                                                # 19 June: 4 quiet days before
    record(conn, later, T(amount_eur=D("20"), category="Test Rent Omega"), T(amount_eur=D("5"), category=G))
    f = _field(conn, later)
    today = next(d for d in f.days if d.day == 19)
    assert today.spent == D("25.00") and today.hole == 0                         # rent-like and everyday: the same
    assert f.buffer == D("21.88") and f.fills[0].from_day == 15                    # 5 towers of 9.375 - 25
    record(conn, later, T(amount_eur=D("10"), category="Test Loans Zeta"))
    f = _field(conn, later)
    assert next(d for d in f.days if d.day == 19).spent == D("25.00")            # a loan isn't spending
    assert f.buffer == D("11.88") and f.per_day == D("9.38")                       # but the coins did leave


def test_a_transfer_to_another_account_is_not_spending(world):
    conn, now = world
    later = now + timedelta(days=2)
    record(conn, later, T(type="transfer", amount_eur=D("10"), account="Test Card", to_account="Test Main Bank"))
    f = _field(conn, later)
    assert f.buffer == D("8.75") and all(d.spent == 0 for d in f.days)             # 2 x 9.375 - 10


def test_coins_equal_the_balance(world):
    conn, now = world
    later = now + timedelta(days=5)
    record(conn, now, T(amount_eur=D("33.10"), category=G))
    record(conn, later, T(amount_eur=D("4.45"), category=G),
           T(type="income", amount_eur=D("60"), category="Test Salary Sigma", account="Test Card"))
    f = _field(conn, later)
    assert abs(sum(d.left for d in f.days) + f.outside_plan - f.hole - balance(conn, "Test Card")) < D("0.20")


def test_own_plan_and_its_history(world):
    conn, now = world
    # The change log uses the real clock and the tests a pretend one, so the change is written here with its day.
    conn.execute("UPDATE accounts SET daily_plan_eur = 5 WHERE name = 'Test Card'")
    conn.execute("INSERT INTO change_log (changed_at, entity, entity_id, action, old_values, new_values) "
                 "SELECT %s, 'account', id, 'update', '{\"daily_plan_eur\": null}', '{\"daily_plan_eur\": \"5\"}' "
                 "FROM accounts WHERE name = 'Test Card'", (now + timedelta(days=2),))
    f = _field(conn, now + timedelta(days=4))                                      # 19 June, changed on the 17th
    assert [d.plan for d in f.days[:3]] == [D("9.38"), D("9.38"), D("5.00")]       # past days keep the old plan
    assert f.per_day == D("5.00") and f.buffer == D("28.75")                       # 2 x 9.375 + 2 x 5


def test_planned_payments_are_only_flags(world):
    conn, now = world
    before = _field(conn, now)
    plans.save_plan(conn, now.date(), title="Made-up lenses", amount_eur=D("25"), account="Test Card",
                    due_date="2026-06-20", repeat="once", category=G)
    f = _field(conn, now)
    assert [(x.day, x.title, x.amount) for x in f.flags] == [(20, "Made-up lenses", D("25.00"))]
    assert (f.per_day, f.buffer, f.days) == (before.per_day, before.buffer, before.days)
