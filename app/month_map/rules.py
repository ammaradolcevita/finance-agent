"""The rules of the month map. Pure maths, no database.

1. An expense takes coins from its own day, then from the earliest days that kept some. Not enough: a hole, which the next
   coins that aren't spent fill first.
2. When the balance changes for another reason (money in, rent, a transfer), the money that is not lying on the map is
   shared over the days left. The coins already kept stay where they are; open holes close, their money is counted again.
3. Planned payments are not part of the maths: they are only marked on their day.

The buffer just counts the coins lying on past days. Always: coins kept + coins for the days ahead - holes = the balance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

ZERO = Decimal("0")
TINY = Decimal("0.005")          # less than half a cent is only rounding


@dataclass
class DayInput:
    spent: Decimal = ZERO        # expenses - refunds
    other: Decimal = ZERO        # every other change of the balance: + in, - out


@dataclass
class Fill:
    from_day: int
    to_day: int
    amount: Decimal


@dataclass
class Month:
    per_day: Decimal
    balance: Decimal
    plan: dict[int, Decimal]     # how high each day's tower was, or will be
    kept: dict[int, Decimal]     # coins lying on the day (today: still to spend)
    holes: dict[int, Decimal]
    fills: list[Fill] = field(default_factory=list)
    buffer: Decimal = ZERO
    today_left: Decimal = ZERO


def build(money: Decimal, first: int, today: int, last: int, days: dict[int, DayInput], over: bool = False) -> Month:
    """money = the balance at the start of day `first`. over = the month is finished (today = its last day)."""
    if not first <= today <= last:
        raise ValueError("today must be inside the month")
    balance = money
    per_day = max(ZERO, money / (last - first + 1))
    plan: dict[int, Decimal] = {}
    kept: dict[int, Decimal] = {}
    holes: dict[int, Decimal] = {}
    fills: dict[tuple[int, int], Decimal] = {}

    def take(before: int, need: Decimal, to: int | None) -> Decimal:
        """Takes coins from the earliest days; returns what could not be found."""
        for d in range(first, before):
            part = min(kept[d], need)
            if part > 0:
                kept[d] -= part
                need -= part
                if to is not None:
                    fills[d, to] = fills.get((d, to), ZERO) + part
        return need

    for d in range(first, today + 1):
        now = days.get(d, DayInput())
        if now.other:
            balance += now.other
            holes.clear()
            free = balance - sum(kept.values(), ZERO)
            if free < 0:
                take(d, -free, None)
                free = ZERO
            per_day = free / (last - d + 1)
        plan[d] = per_day
        balance -= now.spent
        kept[d] = max(ZERO, per_day - now.spent)
        if now.spent > per_day:
            missing = take(d, now.spent - per_day, d)
            if missing >= TINY:
                holes[d] = missing
        if d < today or over:                       # the day is over: what it left fills older holes first
            for h in sorted(holes):
                part = min(holes[h], kept[d]) if h != d else ZERO
                if part > 0:
                    holes[h] -= part
                    kept[d] -= part
                    fills[d, h] = fills.get((d, h), ZERO) + part
                    if holes[h] < TINY:
                        del holes[h]
    for d in range(today + 1, last + 1):
        plan[d] = per_day
    return Month(per_day=per_day, balance=balance, plan=plan, kept=kept, holes=holes,
                 fills=[Fill(a, b, v) for (a, b), v in sorted(fills.items(), key=lambda f: (f[0][1], f[0][0]))],
                 buffer=sum((v for d, v in kept.items() if d < today or over), ZERO),
                 today_left=ZERO if over else kept[today])
