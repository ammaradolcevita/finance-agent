"""accounts_overview: "where did my money go?" — per account, for a period: start balance, money in by
source, money out by destination, end balance; plus flows for a chart and real income / spending totals.

Records dated before an account's opening balance are HISTORY (e.g. imported from an older app): they are real
purchases and income, so they are shown and counted in the totals, but in their own block, because the opening
balance already contains their effect. Before the opening a balance is unknown (None), never 0.

Everything is calculated here in code from the ledger (v_movements). Three self-checks guard the numbers:
1. For every account: start + in − out must equal its balance at the end date, computed by a separate query.
2. If the period ends today: the end must equal the current balance from v_account_balances (a third path).
3. The spending and income found on the accounts must add up to the totals from v_spending and v_income.
If a check fails, the answer says so instead of showing numbers that don't add up.
"""

from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import AccountPeriod, Flow, FlowLine, HistoryPeriod, OverviewOut
from app.services.accounts import balance_at

ZERO = Decimal("0")


def _period(date_from: str | None, date_to: str | None, today: date) -> tuple[date, date]:
    try:
        start = date.fromisoformat(date_from) if date_from else today.replace(day=1)
        end = date.fromisoformat(date_to) if date_to else today
    except ValueError as e:
        raise UserError("invalid_date", "Dates must be YYYY-MM-DD.") from e
    if start > end:
        raise UserError("invalid_period", "date_from is after date_to.")
    return start, min(end, today)


def _lines(amounts: dict[tuple, Decimal]) -> list[FlowLine]:
    """{(kind, name, parent): amount} → lines, biggest first."""
    return [FlowLine(kind=k[0], name=k[1], parent=k[2], amount_eur=v)
            for k, v in sorted(amounts.items(), key=lambda kv: -kv[1])]


def accounts_overview(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, date_from: str | None = None,
                      date_to: str | None = None, account: str | None = None) -> OverviewOut:
    today = now.astimezone(tz).date()
    start, end = _period(date_from, date_to, today)

    accounts = {r[0]: r[1:] for r in conn.execute(
        "SELECT id, name, unit, description, is_active FROM accounts").fetchall()}
    if not accounts:
        raise UserError("no_accounts", "No accounts exist yet. Do the day-one setup first (add_account).")
    categories = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
        "SELECT c.id, c.name, p.name, c.kind FROM categories c LEFT JOIN categories p ON p.id = c.parent_id").fetchall()}
    wanted = None
    if account:
        matches = [aid for aid, a in accounts.items() if a[0].casefold() == account.strip().casefold()]
        if not matches:
            raise UserError("unknown_account", f'No account called "{account}". Use the exact name.')
        wanted = matches[0]

    tracked_from = {r[0]: r[1] for r in conn.execute(
        "SELECT account_id, occurred_at::date FROM transactions WHERE type = 'opening' AND status = 'active'")}

    # Every ledger line from each account's opening up to the end of the period, plus the period's own history
    # lines (dated before the opening: already inside the stated opening balance, so kept apart).
    lines = conn.execute(
        "WITH starts AS (SELECT account_id, occurred_at AS ls FROM transactions "
        "                WHERE type = 'opening' AND status = 'active') "
        "SELECT m.account_id, m.day, m.type, m.amount, m.units, m.category_id, m.other_account_id, "   # own currency
        "       m.amount_eur, COALESCE(m.occurred_at < s.ls, FALSE) "
        "FROM v_movements m LEFT JOIN starts s ON s.account_id = m.account_id "
        "WHERE m.day <= %(end)s AND (s.ls IS NULL OR m.occurred_at >= s.ls OR m.day >= %(start)s)",
        {"start": start, "end": end}).fetchall()

    start_eur: dict[int, Decimal] = defaultdict(lambda: ZERO)
    start_units: dict[int, Decimal] = defaultdict(lambda: ZERO)
    end_units: dict[int, Decimal] = defaultdict(lambda: ZERO)
    # Keys are (account id, is it history?), so the two are never added together.
    all_in: dict[tuple[int, bool], dict[tuple, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    all_out: dict[tuple[int, bool], dict[tuple, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    all_flows: dict[bool, dict[tuple[str, str], Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    found = {"income": ZERO, "spending": ZERO}               # in euros, for self-check 3
    found_history = {"income": ZERO, "spending": ZERO}

    for account_id, day, type_, amount, units, category_id, other_id, euros, is_history in lines:
        amount = Decimal(amount)
        if not is_history:
            units = Decimal(units) if units is not None else ZERO
            end_units[account_id] += units
            if day < start:
                start_eur[account_id] += amount
                start_units[account_id] += units
                continue
        name = accounts[account_id][0]
        cat_name, cat_parent, cat_kind = categories.get(category_id, (None, None, None))
        money_in, money_out, flows = all_in[account_id, is_history], all_out[account_id, is_history], all_flows[is_history]
        if type_ in ("income", "expense", "refund") and cat_kind != "excluded" and wanted in (None, account_id):
            what, value = ("income", Decimal(euros)) if type_ == "income" else ("spending", -Decimal(euros))
            found[what] += value
            if is_history:
                found_history[what] += value
        if type_ == "transfer":
            other = accounts[other_id][0]
            if amount < 0:
                money_out[("transfer", other, None)] += -amount
                flows[(name, other)] += -amount          # counted once, on the sending side
            else:
                money_in[("transfer", other, None)] += amount
        elif type_ == "revaluation":
            side = money_in if amount > 0 else money_out
            side[("revaluation", "market", None)] += abs(amount)
            flows[("Market gain", name) if amount > 0 else (name, "Market loss")] += abs(amount)
        elif type_ == "opening":
            money_in[("opening", "opening balance", None)] += amount
            flows[("Opening balance", name)] += amount
        elif type_ in ("income", "refund"):
            label = cat_name or "other income"
            money_in[(type_, label, cat_parent)] += amount
            flows[(f"{'Income' if type_ == 'income' else 'Refund'}: {label}", name)] += amount
        else:  # expense
            label = cat_name or "uncategorized"
            money_out[("expense", label, cat_parent)] += -amount
            flows[(name, label)] += -amount

    result: list[AccountPeriod] = []
    warnings: list[str] = []
    checks: list[str] = []
    notes: list[str] = []
    any_tracked = False
    current = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT account_id, balance_eur, balance_units FROM v_account_balances").fetchall()}
    for account_id, (name, unit, description, is_active) in sorted(accounts.items(), key=lambda a: a[1][0].lower()):
        if wanted and account_id != wanted:
            continue
        ins, outs = _lines(all_in[account_id, False]), _lines(all_out[account_id, False])
        old_in, old_out = _lines(all_in[account_id, True]), _lines(all_out[account_id, True])
        history = HistoryPeriod(money_in=old_in, money_out=old_out,
                                total_in_eur=sum((f.amount_eur for f in old_in), ZERO),
                                total_out_eur=sum((f.amount_eur for f in old_out), ZERO)) if old_in or old_out else None
        if not is_active and not ins and not outs and not history and start_eur[account_id] == 0:
            continue                                     # archived and untouched: leave it out
        total_in = sum((f.amount_eur for f in ins), ZERO)
        total_out = sum((f.amount_eur for f in outs), ZERO)
        begin = start_eur[account_id]
        finish = begin + total_in - total_out
        opened = tracked_from.get(account_id)                # None = no opening balance: tracked from its first record
        start_known, end_known = opened is None or opened < start, opened is None or opened <= end
        any_tracked = any_tracked or end_known
        if history:
            notes.append(f"{name}: balances are tracked from {opened:%d %b %Y}. Its records before that are history: "
                         "real money in and out, listed under `history`, but not part of any balance.")
        independent, _ = balance_at(conn, account_id, datetime.combine(end, time.max, tzinfo=tz))
        if end_known and finish != independent:
            warnings.append(f"Self-check failed for {name}: start + in − out = {finish:.2f} €, but the balance "
                            f"on {end} is {independent:.2f} €. Don't trust these numbers.")
        if end == today and unit == "EUR" and current.get(account_id, (None,))[0] is not None \
                and Decimal(current[account_id][0]) != finish:
            warnings.append(f"Self-check failed for {name}: the overview ends at {finish:.2f} € but the current "
                            f"balance is {Decimal(current[account_id][0]):.2f} €. Don't trust these numbers.")
        coin = unit != "EUR"
        result.append(AccountPeriod(
            account=name, unit=unit, description=description, tracked_from=opened,
            start_eur=begin if start_known else None, money_in=ins, money_out=outs,
            total_in_eur=total_in, total_out_eur=total_out, end_eur=finish if end_known else None,
            start_units=start_units[account_id] if coin and start_known else None,
            end_units=end_units[account_id] if coin and end_known else None, history=history))

    if not warnings and any_tracked:                         # only claim what was really checked
        checks.append("start + in − out = end for every account with a tracked balance")
        if end == today:
            checks.append("end balances match the current balances")

    only = {"s": start, "e": end, "a": wanted}          # the chosen account only, if one was given
    income = conn.execute("SELECT COALESCE(sum(amount_eur), 0) FROM v_income WHERE day BETWEEN %(s)s AND %(e)s "
                          "AND (%(a)s::int IS NULL OR account_id = %(a)s)", only).fetchone()[0]
    spending = conn.execute("SELECT COALESCE(sum(amount_eur), 0) FROM v_spending WHERE day BETWEEN %(s)s AND %(e)s "
                            "AND (%(a)s::int IS NULL OR account_id = %(a)s)", only).fetchone()[0]
    if found["income"] == Decimal(income) and found["spending"] == Decimal(spending):
        checks.append("the accounts' income and spending add up to the totals")
    else:
        warnings.append("Self-check failed: the income and spending of the accounts don't add up to the totals. "
                        "Don't trust these numbers.")

    def flow_list(is_history: bool) -> list[Flow]:
        return [Flow(source=s, target=t, amount_eur=a)
                for (s, t), a in sorted(all_flows[is_history].items(), key=lambda kv: -kv[1])
                if a != 0 and (not wanted or accounts[wanted][0] in (s, t))]

    return OverviewOut(date_from=start, date_to=end, accounts=result, flows=flow_list(False),
                       history_flows=flow_list(True), income_eur=Decimal(income), spending_eur=Decimal(spending),
                       history_income_eur=found_history["income"], history_spending_eur=found_history["spending"],
                       checks=checks, notes=notes, warnings=warnings)
