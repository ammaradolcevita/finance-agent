"""The rules of the coin field, without a database. All numbers are made up: 600 for 30 days = 20 a day."""

import random
from decimal import Decimal as D

import pytest

from app.services.field_rules import AUTO, DayInput, build


def june(today, spent=None, money="600", own=None, **more):
    days = {d: DayInput(spent=D(v)) for d, v in (spent or {}).items()}
    for name, by_day in more.items():
        for d, v in by_day.items():
            setattr(days.setdefault(d, DayInput()), name, v if v == AUTO else D(v))
    return build(D(money), 1, today, 30, days, D(own) if own else None)


def fills(f):
    return [(x.from_day, x.to_day, x.amount) for x in f.fills]


def total(f):
    return sum(f.left.values()) + f.outside - f.hole


def test_first_day():
    f = june(1)
    assert (f.per_day, f.today_left, f.buffer, f.hole) == (20, 20, 0, 0)
    assert f.left[30] == 20 and total(f) == f.balance == 600


def test_what_is_not_spent_stays_on_its_day_and_the_plan_does_not_move():
    f = june(4, {2: 20, 4: 12})
    assert (f.left[1], f.left[2], f.left[3], f.left[4]) == (20, 0, 20, 8)
    assert (f.buffer, f.today_left, f.per_day) == (40, 8, 20)


def test_a_hole_is_filled_by_the_earliest_day():
    f = june(5, {2: 20, 4: 12, 5: 35})
    assert fills(f) == [(1, 5, 15)]
    assert (f.left[1], f.buffer, f.hole, f.today_left) == (5, 33, 0, 0)


def test_an_open_hole_is_filled_by_the_next_coins_not_spent():
    spent = {2: 20, 4: 12, 5: 35, 6: 60}
    f = june(6, spent)
    assert (f.hole, f.buffer) == (7, 0)
    f = june(7, spent)
    assert (f.hole, f.today_left) == (7, 20)              # today isn't over: its coins may still be spent
    f = june(8, spent)
    assert (f.hole, f.buffer) == (0, 13) and (7, 6, 7) in fills(f)


def test_a_big_expense_takes_today_and_then_the_buffer():
    f = june(8, {8: 100})                                 # 7 quiet days = 140
    assert (f.today_left, f.buffer, f.hole) == (0, 60, 0)


def test_income_raises_the_towers_from_that_day_on():
    f = june(11, money_in={11: 200})
    assert (f.plan[10], f.per_day, f.buffer) == (20, 30, 200)


def test_money_moved_to_savings_takes_kept_coins_first():
    f = june(6, money_out={6: 40})                        # 100 kept
    assert (f.buffer, f.per_day) == (60, 20)
    f = june(6, money_out={6: 150})                       # 50 more than kept: 25 days get 2 less
    assert (f.buffer, f.per_day) == (0, 18)
    assert total(f) == f.balance == 450


def test_own_plan_changes_only_new_days():
    f = june(11, plan={11: 15})
    assert (f.plan[10], f.plan[11], f.buffer) == (20, 15, 200)
    assert f.outside == 100 and total(f) == 600           # 20 days × 5 are outside the plan
    f = june(12, plan={11: 15, 12: AUTO})
    assert f.buffer == 215 and f.outside < D("0.01")      # back to the calculated plan; kept coins stay


def test_a_plan_higher_than_the_money_says_when_it_runs_out():
    f = june(1, own="40")
    assert (f.runs_out_on, f.left[15], f.left[16]) == (16, 40, 0)
    f = june(20, own="40")                                # nothing spent: still only 600 real coins
    assert (f.buffer, f.today_left, f.runs_out_on) == (600, 0, 20)


def test_more_refunds_than_spending_makes_the_tower_higher():
    assert june(2, {1: -10}).buffer == 30


def test_account_opened_in_the_middle_of_the_month():
    f = build(D("100"), 21, 21, 30, {})
    assert f.per_day == 10 and min(f.left) == 21
    with pytest.raises(ValueError):
        build(D("100"), 21, 20, 30, {})


def test_coins_always_equal_the_balance():
    """2,000 random months: every coin on the field is real money, and there is never a buffer next to a hole."""
    rnd = random.Random(1)
    for _ in range(2000):
        first, last = rnd.choice([1, 1, 12]), rnd.choice([28, 30, 31])
        today, days = rnd.randint(first, last), {}
        for d in range(first, today + 1):
            days[d] = DayInput(
                spent=D(rnd.randint(-500, 6000)) / 100 if rnd.random() < .6 else D(0),
                money_in=D(rnd.randint(1, 30000)) / 100 if rnd.random() < .06 else D(0),
                money_out=D(rnd.randint(1, 9000)) / 100 if rnd.random() < .06 else D(0),
                plan=rnd.choice([AUTO, D(5), D("33.33")]) if rnd.random() < .05 else None)
        f = build(D(rnd.randint(20000, 90000)) / 100, first, today, last, days, rnd.choice([None, None, D(15)]))
        assert min(f.left.values()) >= 0
        assert f.buffer < D("0.01") or f.hole < D("0.01")
        if f.balance > 0:
            assert abs(f.balance - total(f)) < D("0.05"), (f, days)
