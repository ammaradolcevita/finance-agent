"""The rules of the coin field: one month, one tower of coins per day. Pure maths, no database.

- Every day gets a tower as high as the daily plan. Spending takes coins from that day's own tower.
- Spent less: the rest stays on the day. All coins kept on past days together are the buffer.
- Spent more: a hole. Coins kept on the EARLIEST days fill it. If nothing is kept, the hole stays open and the
  next coins that aren't spent go into it first.
- The plan is worked out once (money ÷ days) and then stays: spending never changes it. Only other money does:
  income raises the towers from that day on; money moved away (to savings, a loan) takes kept coins first and
  lowers the towers only if they are not enough. The user's own plan changes only when the user changes it.
- Planned payments are only flags on the field; they are not part of this maths.

So at any moment: kept coins + towers still to come + money outside the plan − open holes = the balance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

ZERO = Decimal("0")
TINY = Decimal("0.005")          # less than half a cent is only rounding
AUTO = "auto"                    # DayInput.plan: go back to the calculated plan


@dataclass
class DayInput:
    spent: Decimal = ZERO        # expenses − refunds
    money_in: Decimal = ZERO     # income, transfers in, returned loans
    money_out: Decimal = ZERO    # transfers out and loans given: not spending
    plan: Decimal | str | None = None   # the user changed the daily plan on this day: an amount, or AUTO


@dataclass
class Fill:
    from_day: int
    to_day: int
    amount: Decimal


@dataclass
class Field:
    per_day: Decimal             # the plan now
    balance: Decimal
    plan: dict[int, Decimal]     # the height each tower had, or will have
    spent: dict[int, Decimal]
    left: dict[int, Decimal]     # coins on the day: kept (past), still to spend (today), waiting (future)
    holes: dict[int, Decimal]
    fills: list[Fill] = field(default_factory=list)
    buffer: Decimal = ZERO       # kept on past days
    today_left: Decimal = ZERO
    hole: Decimal = ZERO         # all open holes together
    outside: Decimal = ZERO      # money the user's own plan doesn't use
    runs_out_on: int | None = None      # the plan is higher than the money: the first day without a full tower


def build(money: Decimal, first: int, today: int, last: int, days: dict[int, DayInput],
          own_plan: Decimal | None = None) -> Field:
    """money = the balance at the start of day `first` (the 1st, or the day the account was opened)."""
    if not first <= today <= last:
        raise ValueError("today must be inside the field")
    auto = own_plan is None
    per_day = max(ZERO, money / (last - first + 1)) if auto else own_plan
    balance = money
    plan: dict[int, Decimal] = {}
    spent: dict[int, Decimal] = {}
    kept: dict[int, Decimal] = {}
    holes: dict[int, Decimal] = {}
    fills: dict[tuple[int, int], Decimal] = {}

    def take_kept(before: int, need: Decimal, to: int | None) -> Decimal:
        """Takes coins from the earliest days; returns what could not be found."""
        for d in range(first, before):
            if need < TINY:
                break
            part = min(kept[d], need)
            if part > 0:
                kept[d] -= part
                need -= part
                if to is not None:
                    fills[d, to] = fills.get((d, to), ZERO) + part
        return need

    for d in range(first, today + 1):
        now = days.get(d, DayInput())
        days_left = last - d + 1
        balance += now.money_in - now.money_out
        if auto:
            per_day += now.money_in / days_left
        if now.money_out:
            rest = take_kept(d, now.money_out, None)
            if auto:
                per_day = max(ZERO, per_day - rest / days_left)
        if now.plan == AUTO:
            auto = True
            per_day = max(ZERO, (balance - sum(kept.values(), ZERO) + sum(holes.values(), ZERO)) / days_left)
        elif now.plan is not None:
            auto, per_day = False, Decimal(now.plan)

        # A tower is never higher than the money that is really there (the user's own plan may ask for more).
        tower = min(per_day, max(ZERO, balance - sum(kept.values(), ZERO) + sum(holes.values(), ZERO)))
        plan[d], spent[d] = tower, now.spent
        balance -= now.spent
        kept[d] = max(ZERO, tower - now.spent)
        if now.spent > tower:
            missing = take_kept(d, now.spent - tower, d)
            if missing >= TINY:
                holes[d] = missing
        if d < today:                               # the day is over: what it left fills older holes first
            for h in sorted(holes):
                part = min(holes[h], kept[d]) if h != d else ZERO
                if part > 0:
                    holes[h] -= part
                    kept[d] -= part
                    fills[d, h] = fills.get((d, h), ZERO) + part
            holes = {h: v for h, v in holes.items() if v >= TINY}

    hole = sum(holes.values(), ZERO)
    left = dict(kept)
    money_ahead = balance - sum(kept.values(), ZERO) + hole
    runs_out_on = today if plan[today] < per_day - TINY else None
    for d in range(today + 1, last + 1):
        plan[d], spent[d] = per_day, ZERO
        left[d] = max(ZERO, min(per_day, money_ahead))
        money_ahead -= left[d]
        if runs_out_on is None and left[d] < per_day - TINY:
            runs_out_on = d
    return Field(per_day=per_day, balance=balance, plan=plan, spent=spent, left=left, holes=holes,
                 fills=[Fill(a, b, v) for (a, b), v in sorted(fills.items(), key=lambda f: (f[0][1], f[0][0]))],
                 buffer=sum((v for d, v in kept.items() if d < today), ZERO), today_left=kept[today], hole=hole,
                 outside=max(ZERO, money_ahead), runs_out_on=runs_out_on)
