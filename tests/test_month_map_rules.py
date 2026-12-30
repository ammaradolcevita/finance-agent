"""The rules of the month map, without a database. All numbers are made up: 600 for 30 days = 20 a day."""

import random
from decimal import Decimal as D

import pytest

from app.month_map.rules import DayInput, build


def june(today, spent=None, money="600", over=False, **other):
    days = {d: DayInput(spent=D(v)) for d, v in (spent or {}).items()}
    for d, v in other.get("other", {}).items():
        days.setdefault(d, DayInput()).other = D(v)
    return build(D(money), 1, today, 30, days, over)


def fills(m):
    return [(f.from_day, f.to_day, f.amount) for f in m.fills]


def coins(m, today, last=30):
    return sum(m.kept.values()) + m.per_day * (last - today) - sum(m.holes.values())


def test_what_is_not_spent_stays_and_the_plan_does_not_move():
    m = june(4, {2: 20, 4: 12})
    assert (m.kept, m.buffer, m.today_left, m.per_day) == ({1: 20, 2: 0, 3: 20, 4: 8}, 40, 8, 20)


def test_a_hole_is_filled_by_the_earliest_day():
    m = june(5, {2: 20, 4: 12, 5: 35})
    assert fills(m) == [(1, 5, 15)] and (m.kept[1], m.buffer, m.holes) == (5, 33, {})


def test_an_open_hole_waits_for_the_next_coins_not_spent():
    spent = {2: 20, 4: 12, 5: 35, 6: 60}
    assert june(6, spent).holes == {6: 7} and june(6, spent).buffer == 0
    assert june(7, spent).holes == {6: 7}                       # today isn't over: its coins may still be spent
    m = june(8, spent)
    assert (m.holes, m.buffer) == ({}, 13) and (7, 6, 7) in fills(m)


def test_money_in_raises_the_days_left_and_leaves_the_buffer():
    m = june(11, other={11: 200})                                # 10 quiet days = 200 in the buffer, 800 on the account
    assert (m.buffer, m.per_day, m.plan[10]) == (200, 30, 20)


def test_money_in_closes_an_open_hole():
    m = june(11, {1: 220}, other={11: 100})
    assert m.holes == {} and m.per_day == (600 - 220 + 100 - m.buffer) / 20


def test_rent_or_a_transfer_lowers_the_days_left_and_leaves_the_buffer():
    m = june(11, other={11: -100})
    assert (m.buffer, m.per_day) == (200, 15)
    m = june(11, other={11: -500})                               # more than the days ahead hold: then the buffer pays
    assert (m.buffer, m.per_day) == (100, 0)


def test_late_money_is_not_special():
    assert june(26, {d: 20 for d in range(1, 26)}, other={26: 1500}).per_day == 320


def test_a_finished_month_counts_its_last_day_in_the_buffer():
    m = june(30, {d: 15 for d in range(1, 31)}, over=True)
    assert (m.buffer, m.today_left, m.balance) == (150, 0, 150)


def test_refunds_and_a_month_that_starts_at_zero():
    assert june(2, {1: -10}).buffer == 30
    m = june(5, money="0", other={5: 520})
    assert (m.plan[4], m.per_day) == (0, 20)


def test_the_account_was_opened_in_the_middle_of_the_month():
    assert build(D(100), 21, 21, 30, {}).per_day == 10
    with pytest.raises(ValueError):
        build(D(100), 21, 20, 30, {})


def test_coins_always_equal_the_balance():
    """3,000 random months: every coin on the map is real money, and there is never a buffer next to a hole."""
    rnd = random.Random(1)
    for _ in range(3000):
        first, last = rnd.choice([1, 1, 12]), rnd.choice([28, 30, 31])
        today, days, start = rnd.randint(first, last), {}, D(rnd.randint(0, 90000)) / 100
        balance = start
        for d in range(first, today + 1):
            other = D(rnd.randint(-20000, 30000)) / 100 if rnd.random() < .1 else D(0)
            other = max(other, -max(balance, D(0)))
            spent = D(rnd.randint(-500, 6000)) / 100 if rnd.random() < .6 else D(0)
            days[d] = DayInput(spent=spent, other=other)
            balance += other - spent
        m = build(start, first, today, last, days)
        assert abs(m.balance - balance) < D("0.01") and min(m.kept.values()) >= 0
        if min(D(0), balance) == 0:
            assert abs(coins(m, today, last) - balance) < D("0.05"), (m, days)
        past = sum(v for d, v in m.kept.items() if d < today)
        assert past < D("0.02") or sum(m.holes.values()) < D("0.02")


def test_the_rent_example_of_the_handbook():
    m = build(D(1500), 1, 1, 30, {1: DayInput(other=D(-900))})
    assert (m.per_day, m.holes, m.balance) == (20, {}, 600)
    assert build(D(1500), 1, 1, 30, {1: DayInput(spent=D(900))}).holes == {1: 850}      # as everyday spending: one huge hole
