"""What the month map answers."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class MapPlan(BaseModel):
    day: int
    title: str
    amount: Decimal


class MapIn(BaseModel):
    title: str = Field(description="Where it came from; a transfer from the work account is named as profit")
    amount: Decimal


class MapDay(BaseModel):
    day: int
    plan: Decimal = Field(description="The money for this day")
    spent: Decimal = Field(description="Purchases - refunds; below 0 = more came back than was spent")
    refunds: Decimal = Field(Decimal("0"), description="What came back that day (already taken off `spent`)")
    left: Decimal = Field(description="Not spent and still lying on this day (today: still to spend)")
    hole: Decimal = Field(description="Spent above the plan and not covered by other days yet")
    other: Decimal = Field(description="Money that came in (+) or went out (-) without being daily spending: income, rent, transfers")
    came_in: list[MapIn] = Field(default_factory=list, description="The money that came in, one by one (it is part of `other`)")
    balance: Decimal | None = Field(None, description="What the account held at the start of this day, before its records (days ahead: none)")


class MapFill(BaseModel):
    from_day: int
    to_day: int
    amount: Decimal


class Closing(BaseModel):
    month: date
    left: Decimal = Field(description="What the account held when the month ended")
    savings: list[str] = Field(description="The savings accounts it can go to")


class MonthClosedOut(BaseModel):
    month: date
    to_savings: Decimal
    transaction_id: int | None = Field(None, description="The transfer; none for 0")


class MonthMapOut(BaseModel):
    available: bool = Field(description="False: there is no map for this month (the balance wasn't known yet, or it is in the future)")
    account: str | None = None
    month: date | None = None
    first_day: int = Field(1, description="1, or the day the account was opened in this month")
    today: int = Field(0, description="The last day that counts: today, or the month's last day when it is finished")
    last_day: int = 0
    finished: bool = False
    started_with: Decimal = Decimal("0")
    per_day: Decimal = Field(Decimal("0"), description="Money for each day left: what is not in the buffer / days left")
    today_left: Decimal = Decimal("0")
    buffer: Decimal = Field(Decimal("0"), description="Not spent on past days. Not savings yet: it covers bigger days until the month ends")
    hole: Decimal = Decimal("0")
    left: Decimal = Field(Decimal("0"), description="What the account holds (finished month: what was left at its end)")
    harvested: Decimal = Field(Decimal("0"), description="Moved to savings on the month's last day")
    days: list[MapDay] = Field(default_factory=list)
    fills: list[MapFill] = Field(default_factory=list, description="Which day's money covered which day's hole")
    closing: Closing | None = Field(None, description="Last month is over and waits for the user's answer: how much goes to savings")
    planned: list[MapPlan] = Field(default_factory=list, description="Planned payments still to come this month: only a reminder")
