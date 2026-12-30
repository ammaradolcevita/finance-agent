"""Closing a month: the question waits for the answer, 0 is an answer. Practice branch, rolled back, made-up data.
June: "Test Card" opened on the 15th with 150 euros."""

from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.month_map import closing, service
from app.services import accounts as acc
from app.services import transactions as tx
from tests.helpers import AMS, balance, record

G = "Test Groceries Alpha"


@pytest.fixture
def july(world):
    """2 July, with a savings account; 30 spent in June."""
    conn, now = world
    acc.update_account(conn, "Test Main Bank", kind="savings")
    record(conn, now, T(amount_eur=D("30"), category=G))
    return conn, now + timedelta(days=17)


def test_it_asks_only_when_the_month_is_over_and_waits(july):
    conn, now = july
    assert closing.waiting(conn, AMS, now - timedelta(days=2)) is None            # 30 June: not over yet
    for days in (-1, 0, 20):                                                     # 1, 2 and 22 July: still waiting
        c = closing.waiting(conn, AMS, now + timedelta(days=days))
        assert (c.month.isoformat(), c.left, c.savings) == ("2026-06-01", D("120.00"), ["Test Main Bank"])


def test_an_amount_is_a_transfer_on_the_last_day(july):
    conn, now = july
    record(conn, now, T(amount_eur=D("10"), category=G))                         # July's spending before the answer
    closing.close(conn, AMS, now, "2026-06", D("25"))
    assert (balance(conn, "Test Card"), balance(conn, "Test Main Bank")) == (D("85"), D("625"))
    june, this = service.load(conn, AMS, now, "2026-06"), service.load(conn, AMS, now)
    assert (june.harvested, june.left) == (D("25.00"), D("120.00"))
    assert (this.started_with, this.left) == (D("95.00"), D("85.00"))             # July begins after the transfer
    assert closing.waiting(conn, AMS, now) is None


def test_zero_is_an_answer(july):
    conn, now = july
    count = lambda: conn.execute("SELECT count(*) FROM transactions").fetchone()[0]  # noqa: E731
    before = count()
    assert closing.close(conn, AMS, now, "2026-06", D("0")).transaction_id is None
    assert count() == before and closing.waiting(conn, AMS, now) is None
    assert service.load(conn, AMS, now).started_with == D("120.00")


def test_it_is_saved_only_once_and_never_more_than_was_left(july):
    conn, now = july
    for month, amount, code in (("2026-06", "120.01", "too_much"), ("2026-06", "-1", "invalid_amount"), ("2026-05", "0", "nothing_to_close"),
                                ("2026-07", "0", "nothing_to_close")):
        with pytest.raises(UserError) as e:
            closing.close(conn, AMS, now, month, D(amount))
        assert e.value.code == code
    closing.close(conn, AMS, now, "2026-06", D("120"))
    with pytest.raises(UserError):
        closing.close(conn, AMS, now, "2026-06", D("0"))
    assert balance(conn, "Test Main Bank") == D("720")


def test_nothing_left_or_no_savings_account_is_no_question(world):
    conn, now = world
    july = now + timedelta(days=17)
    assert closing.waiting(conn, AMS, july) is None                              # no savings account
    acc.update_account(conn, "Test Main Bank", kind="savings")
    assert closing.waiting(conn, AMS, july) is not None
    record(conn, now, T(amount_eur=D("150"), category=G))
    assert closing.waiting(conn, AMS, july) is None                              # nothing left


def _savings(conn, name, opened):
    acc.add_account(conn, name=name, description=None, unit="EUR", opening_amount_eur=D("500"), opening_units=None, opening_date=None,
                    opening_time=None, default_for=None, price_ref=None, tz=AMS, now=opened, kind="savings")


def test_only_savings_accounts_that_existed_then_are_offered(july):
    conn, now = july
    _savings(conn, "Test New Pot", now)                                            # opened in July: a June transfer would get lost
    assert closing.waiting(conn, AMS, now).savings == ["Test Main Bank"]
    _savings(conn, "Test Old Pot", now - timedelta(days=5))                        # 27 June
    with pytest.raises(UserError) as e:
        closing.close(conn, AMS, now, "2026-06", D("5"))
    assert e.value.code == "which_savings"
    with pytest.raises(UserError) as e:
        closing.close(conn, AMS, now, "2026-06", D("5"), "Test New Pot")
    assert e.value.code == "unknown_savings"
    closing.close(conn, AMS, now, "2026-06", D("5"), "Test Old Pot")
    assert (balance(conn, "Test Old Pot"), balance(conn, "Test Card")) == (D("505"), D("115"))


def test_a_late_answer_cannot_move_more_than_there_is_now(july):
    conn, now = july
    record(conn, now, T(amount_eur=D("90"), category=G))                           # 120 was left, 30 is there now
    with pytest.raises(UserError) as e:
        closing.close(conn, AMS, now, "2026-06", D("31"))
    assert e.value.code == "too_much"
    closing.close(conn, AMS, now, "2026-06", D("30"))
    assert balance(conn, "Test Card") == D("0")


def test_deleting_the_transfer_brings_the_question_back(july):
    conn, now = july
    tid = closing.close(conn, AMS, now, "2026-06", D("25")).transaction_id
    assert closing.waiting(conn, AMS, now) is None
    tx.void_transaction(conn, tid, "deleted in the app", trash=True)
    assert closing.waiting(conn, AMS, now).left == D("120.00")


def test_december_is_closed_in_january(july):
    conn, now = july
    january = now.replace(year=2027, month=1, day=3)
    assert closing.waiting(conn, AMS, january).month.isoformat() == "2026-12-01"
    closing.close(conn, AMS, january, "2026-12", D("20"))
    assert service.load(conn, AMS, january).started_with == D("100.00")
