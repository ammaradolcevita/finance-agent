"""Planned payments record themselves: when the day has come, the plan becomes an ordinary expense.

- The server has no clock of its own (it sleeps when nobody uses it), so this runs when the app or a chat starts.
  The expense always gets the planned day, however late it is recorded.
- It goes through the usual preview + save, so all checks apply; then the plan moves on (once: done, monthly: next month).
- Never skipped as a "duplicate": two equal purchases on one day are normal. When the user adds the same amount,
  category and day by hand, the usual warning asks them.
- Plans without a category, and plans due before AUTO_SINCE (when this started), are left for the user to decide.
"""

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import TransactionIn
from app.services.plans import AUTO_SINCE, mark_paid
from app.services.transactions import PLANNED_TAG, preview_transactions, save_draft

log = logging.getLogger("finance_agent")
MAX_PER_PLAN = 24            # a safety limit: two years of a monthly plan at once


def record_due(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, since: date | None = None) -> list[int]:
    """Records every plan whose day has come. Returns the ids of the new expenses."""
    local = now.astimezone(tz)
    today = local.date()
    new_ids: list[int] = []
    # FOR UPDATE: if the app and a chat start at the same moment, the second waits and then finds nothing to do.
    due_plans = conn.execute(
        "SELECT pp.id, pp.title, pp.amount_eur, a.name, c.name, pp.note FROM planned_payments pp "
        "JOIN accounts a ON a.id = pp.account_id AND a.is_active JOIN categories c ON c.id = pp.category_id AND c.is_active "
        "WHERE pp.status = 'active' AND pp.due_date BETWEEN %s AND %s ORDER BY pp.due_date, pp.id FOR UPDATE OF pp",
        (since or AUTO_SINCE, today)).fetchall()
    for plan_id, title, amount, account, category, note in due_plans:
        for _ in range(MAX_PER_PLAN):                       # a monthly plan may have missed several months
            due, status = conn.execute("SELECT due_date, status FROM planned_payments WHERE id = %s", (plan_id,)).fetchone()
            if status != "active" or due > today:
                break
            try:
                with conn.transaction():                    # the expense and the plan's next date: both or neither
                    preview = preview_transactions(conn, [TransactionIn(
                        amount_eur=amount, account=account, category=category, merchant=title, tags=[PLANNED_TAG],
                        context=note[:2000] if note else None, date=due.isoformat(),
                        time=local.strftime("%H:%M") if due == today else None)], tz, now)
                    if preview.status != "ready":
                        raise UserError("not_ready", "The plan needs an answer from the user.")
                    transaction_id = save_draft(conn, preview.draft_id).transaction_ids[0]
                    mark_paid(conn, due, plan_id, transaction_id)
            except UserError as e:
                log.warning("plan %s not recorded: %s", plan_id, e.code)     # it stays on the list as overdue
                break
            new_ids.append(transaction_id)
    return new_ids
