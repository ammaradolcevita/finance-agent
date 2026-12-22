"""Step 5 on the practice branch: run_query safety and the accounts_overview money roadmap.
run_query uses its own read-only connection, so its tests use data-independent queries.
All names are made up. Skipped unless run with: uv run --env-file .env pytest"""

from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.errors import UserError
from app.models import TransactionIn as T
from app.services import accounts as acc
from app.services.overview import accounts_overview
from app.services.query import run_query
from tests.helpers import AMS, record


# --- run_query ----------------------------------------------------------------------------

def test_reading_a_view_works_and_money_comes_back_as_exact_strings(reader_conn):
    out = run_query(reader_conn, "SELECT 2.40::numeric(12,2) AS amount, count(*) AS n FROM v_spending")
    assert [c.name for c in out.columns] == ["amount", "n"]
    assert out.rows[0][0] == "2.40"


@pytest.mark.parametrize("sql", [
    "INSERT INTO categories (name) VALUES ('x')",
    "DELETE FROM transactions",
    "UPDATE categories SET name = 'x'",
    "DROP TABLE drafts",
])
def test_anything_but_select_is_refused(reader_conn, sql):
    with pytest.raises(UserError) as e:
        run_query(reader_conn, sql)
    assert e.value.code == "not_a_select"


def test_a_write_hidden_inside_with_is_blocked_by_the_database(reader_conn):
    with pytest.raises(UserError) as e:
        run_query(reader_conn, "WITH gone AS (DELETE FROM transactions RETURNING id) SELECT count(*) FROM gone")
    assert e.value.code in ("not_allowed", "read_only")


def test_two_statements_are_refused_by_the_database(reader_conn):
    with pytest.raises(UserError) as e:
        run_query(reader_conn, "SELECT 1; DELETE FROM transactions")
    assert e.value.code == "sql_error"


def test_breaking_out_of_the_row_limit_wrapper_is_still_one_statement_only(reader_conn):
    with pytest.raises(UserError) as e:
        run_query(reader_conn, "SELECT 1) AS x; DELETE FROM transactions; SELECT * FROM (SELECT 1")
    assert e.value.code == "sql_error" and "multiple commands" in e.value.message


def test_raw_tables_and_drafts_are_not_readable(reader_conn):
    for table in ("transactions", "drafts", "accounts"):
        with pytest.raises(UserError) as e:
            run_query(reader_conn, f"SELECT count(*) FROM {table}")
        assert e.value.code == "not_allowed"


def test_slow_queries_are_stopped(reader_conn):
    with pytest.raises(UserError) as e:
        run_query(reader_conn, "SELECT pg_sleep(5)")
    assert e.value.code == "timeout"


def test_big_answers_are_cut_at_500_rows(reader_conn):
    out = run_query(reader_conn, "SELECT g FROM generate_series(1, 1000) AS g")
    assert out.row_count == 500 and out.truncated


def test_percent_signs_in_text_work(reader_conn):
    out = run_query(reader_conn, "SELECT 'milk 1%' LIKE '%1\\%' ESCAPE '\\' AS ok")
    assert out.rows == [[True]]


# --- accounts_overview -----------------------------------------------------------------------

def test_money_roadmap_follows_the_money_and_checks_itself(world):
    conn, now = world
    record(conn, now, T(type="income", amount_eur=D("1000"), context="salary"))                 # into Main Bank
    record(conn, now, T(type="transfer", amount_eur=D("500"), account="Test Main Bank", to_account="Test Card"))
    record(conn, now, T(amount_eur=D("450"), category="Test Rent Omega", account="Test Main Bank"))
    record(conn, now, T(amount_eur=D("12.50"), category="Test Groceries Alpha"))              # from Test Card
    record(conn, now, T(type="income", amount_eur=D("300"), category="Test Loans Zeta"))      # borrowed

    period_start = (now - timedelta(hours=2)).date().isoformat()       # includes the openings an hour ago
    out = accounts_overview(conn, AMS, now, date_from=period_start)
    by_name = {a.account: a for a in out.accounts}
    main, card = by_name["Test Main Bank"], by_name["Test Card"]

    assert main.end_eur == D("600") + 1000 - 500 - 450 + 300
    assert card.end_eur == D("150") + 500 - D("12.50")
    assert {(f.kind, f.name) for f in main.money_out} >= {("transfer", "Test Card"), ("expense", "Test Rent Omega")}
    assert ("transfer", "Test Main Bank") in {(f.kind, f.name) for f in card.money_in}
    assert out.income_eur == D("1000")                 # borrowed 300 is not income
    assert out.spending_eur == D("462.50")             # 450 rent + 12.50 groceries; the transfer is not spending
    assert not out.warnings and len(out.checks) == 3
    assert card.history is None and out.history_spending_eur == 0 and not out.history_flows
    assert any(f.source == "Test Main Bank" and f.target == "Test Card" and f.amount_eur == D("500")
               for f in out.flows)


def test_a_month_before_the_opening_shows_history_and_no_balance(world):
    """It used to show 0 in / 0 out next to the real total, and still say that the checks had passed."""
    conn, now = world                                         # both accounts open on 15 June 2026
    record(conn, now, T(amount_eur=D("20"), category="Test Groceries Alpha", date="2026-05-10"))
    record(conn, now, T(type="refund", amount_eur=D("5"), category="Test Groceries Alpha", date="2026-05-12"))
    record(conn, now, T(type="income", amount_eur=D("30"), category="Test Loans Zeta", account="Test Card",
                        date="2026-05-13"))                   # borrowed: money in, but not income
    out = accounts_overview(conn, AMS, now, date_from="2026-05-01", date_to="2026-05-31", account="Test Card")
    card = out.accounts[0]

    assert card.start_eur is None and card.end_eur is None    # unknown, not 0
    assert card.tracked_from.isoformat() == "2026-06-15"
    assert not card.money_in and not card.money_out
    assert card.history.total_out_eur == D("20") and card.history.total_in_eur == D("35")
    assert out.spending_eur == out.history_spending_eur == D("15")
    assert out.income_eur == out.history_income_eur == 0
    assert not out.flows and any(f.target == "Test Groceries Alpha" for f in out.history_flows)
    assert out.checks == ["the accounts' income and spending add up to the totals"]     # no balance was checked
    assert not out.warnings and len(out.notes) == 1


def test_the_opening_month_keeps_history_and_tracked_money_apart(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("8"), category="Test Groceries Alpha", date="2026-06-10"))    # history
    record(conn, now, T(amount_eur=D("3"), category="Test Groceries Alpha"))                       # tracked
    out = accounts_overview(conn, AMS, now, date_from="2026-06-01", account="Test Card")
    card = out.accounts[0]

    assert card.start_eur is None and card.end_eur == D("147")          # opening 150 − 3; the 8 changes nothing
    assert card.total_in_eur == D("150") and card.total_out_eur == D("3")
    assert card.history.total_out_eur == D("8") and card.history.total_in_eur == 0
    assert out.spending_eur == D("11") and out.history_spending_eur == D("8")
    assert not out.warnings and len(out.checks) == 3


def test_after_the_opening_the_start_balance_is_known(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("8"), category="Test Groceries Alpha", date="2026-05-10"))    # history
    later = now + timedelta(days=3)
    record(conn, later, T(amount_eur=D("4"), category="Test Groceries Alpha"))
    out = accounts_overview(conn, AMS, later, date_from="2026-06-16", account="Test Card")
    card = out.accounts[0]
    assert card.start_eur == D("150") and card.end_eur == D("146")
    assert card.history is None and not out.notes and not out.warnings


def test_one_account_only(world):
    conn, now = world
    record(conn, now, T(amount_eur=D("3"), category="Test Groceries Alpha"))
    out = accounts_overview(conn, AMS, now, account="Test Card")
    assert [a.account for a in out.accounts] == ["Test Card"]


def test_bad_period_is_refused(world):
    conn, now = world
    with pytest.raises(UserError):
        accounts_overview(conn, AMS, now, date_from="2026-12-10", date_to="2026-12-01")


def test_revaluation_shows_as_market_gain(world):
    conn, now = world
    acc.add_account(conn, name="Test Broker", description=None, unit="EUR", opening_amount_eur=D("5000"),
                    opening_units=None, opening_date=None, opening_time=None, default_for=None, price_ref=None,
                    tz=AMS, now=now - timedelta(hours=1))
    record(conn, now, T(type="revaluation", account="Test Broker", new_value_eur=D("5300")))
    out = accounts_overview(conn, AMS, now, account="Test Broker")
    broker = out.accounts[0]
    assert ("revaluation", "market") in {(f.kind, f.name) for f in broker.money_in}
    assert broker.end_eur == D("5300") and not out.warnings


# --- the schema card Claude reads must match the real views ---------------------------------

def _card_views() -> dict[str, list[str]]:
    """{'v_spending': ['id', 'occurred_at', ...], ...} read from SCHEMA_CARD's '- name(col, col, ...)' lines."""
    import re

    from app.services.query import SCHEMA_CARD
    found = {}
    for m in re.finditer(r"^- (\w+)\(([^)]*)\)", SCHEMA_CARD, re.M | re.S):
        found[m.group(1)] = [c.strip() for c in m.group(2).replace("\n", " ").split(",")]
    return found


def test_schema_card_lists_every_readable_view_with_its_real_columns(db_conn):
    """If a migration changes a view and the card is not updated, Claude would guess columns: this fails first."""
    from app.admin import READER_VIEWS
    card = _card_views()
    assert set(READER_VIEWS) | {"change_log"} == set(card), "the card and READER_VIEWS list different views"
    for view, columns in card.items():
        real = [r[0] for r in db_conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s "
            "ORDER BY ordinal_position", (view,)).fetchall()]
        assert columns == real, f"{view}: card says {columns}, the database has {real}"


def test_order_and_duplicate_column_names_survive_the_row_limit(reader_conn):
    out = run_query(reader_conn, "SELECT g AS n, g * 2 AS n FROM generate_series(1, 600) g ORDER BY g DESC")
    assert out.truncated and out.row_count == 500
    assert out.rows[0] == [600, 1200] and [c.name for c in out.columns] == ["n", "n"]


def test_every_session_uses_the_app_time_zone(db_conn):
    assert db_conn.execute("SHOW timezone").fetchone()[0] == "Europe/Amsterdam"
