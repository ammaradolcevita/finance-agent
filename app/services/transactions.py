"""Recording money safely: preview → draft → save; finding records; void and undo.

Rules in plain words:
- The preview never guesses. If something is missing or unclear, it returns questions and saves nothing.
- A draft is a frozen copy of what will be saved. Saving takes only the draft id, so nothing can change
  between what the user saw and what is stored.
- Saving is single-use and repeatable safely: a second save returns "already saved" with the same ids.
- Nothing is deleted here: a mistake is voided (and can be restored); every void and undo goes to the change log.
  Only records deleted with the app's own button are erased, 7 days later, by the database (see trash.py).
Services never commit: the tool layer runs one database transaction per tool call.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb

from app.errors import UserError
from app.models import (FindOut, ItemOut, ItemPreview, PreviewOut, SaveOut, TransactionIn, TransactionOut, TxPreview,
                        UpdateOut, VoidOut)
from app.services.accounts import OWN_MONEY_TAG, AccountRow, active_accounts, balance_at, opening_moment, transfer_meaning
from app.services import fx
from app.services.fx import CURRENCIES
from app.services.dates import check_when, in_words, resolve_when
from app.services.resolve import Candidate, resolve

DRAFT_LIFETIME = timedelta(minutes=30)
RECEIPT_TOLERANCE = Decimal("0.01")
MAX_FIND = 100
LABELS = {"expense": "Expense", "income": "Income", "refund": "Refund", "transfer": "Transfer",
          "opening": "Opening balance", "revaluation": "Revaluation"}


@dataclass(frozen=True)
class CategoryRow:
    id: int
    name: str
    kind: str
    parent_id: int | None
    aliases: tuple[str, ...]
    side: str = "expense"          # expense | income | both: which records may use it

    def candidate(self) -> Candidate:
        return Candidate(self.id, self.name, self.aliases)


def active_categories(conn: psycopg.Connection) -> list[CategoryRow]:
    rows = conn.execute(
        "SELECT id, name, kind, parent_id, aliases, side FROM categories WHERE is_active ORDER BY lower(name)").fetchall()
    return [CategoryRow(r[0], r[1], r[2], r[3], tuple(r[4] or ()), r[5]) for r in rows]


SIDE_OF_TYPE = {"expense": "expense", "refund": "expense", "income": "income"}   # transfers: any category


def side_problem(category: CategoryRow, type_: str, categories: list[CategoryRow]) -> str | None:
    """An income can't be filed under an expense category (Groceries) and the other way round."""
    need = SIDE_OF_TYPE.get(type_)
    if need is None or category.side in (need, "both") or category.kind == "excluded":
        return None                       # loans go both ways: lent / paid back = expense, borrowed / got back = income
    fitting = [c.name for c in categories if c.side in (need, "both")][:12]
    word = "income" if need == "income" else "expense"
    article = "a" if type_ == "refund" else "an"
    return (f'"{category.name}" is {"an income" if category.side == "income" else "an expense"} category, so it '
            f"can't be used for {article} {type_}. "
            f"Pick an {word} category"
            + (f": {', '.join(fitting)}" if fitting else "")
            + f" — or add one with add_category(side=\"{word}\").")


def _symbol(currency: str) -> str:
    return {"EUR": "€", "USD": "$"}.get(currency, currency)


def _check_cents(value: Decimal | None, what: str) -> None:
    if value is not None and value.as_tuple().exponent < -2:
        raise UserError("invalid_amount", f"{what} can have at most 2 decimals (cents).")


# --- preview --------------------------------------------------------------------------

class _Notes:
    """Collects questions (block saving) and warnings (shown to the user) for one preview."""

    def __init__(self, prefix: str):
        self.prefix = prefix
        self.questions: list[str] = []
        self.warnings: list[str] = []

    def ask(self, text: str) -> None:
        self.questions.append(self.prefix + text)

    def warn(self, text: str) -> None:
        self.warnings.append(self.prefix + text)


def _pick_account(text: str, accounts: list[AccountRow], label: str, notes: _Notes) -> AccountRow | None:
    m = resolve(text, [a.candidate() for a in accounts])
    if m.kind == "none":
        names = ", ".join(a.name for a in accounts) or "none yet"
        hint = f" Did you mean: {', '.join(m.suggestions)}?" if m.suggestions else ""
        notes.ask(f'Which {label}? "{text}" doesn\'t match an account.{hint} Existing accounts: {names}.')
        return None
    if m.kind == "fuzzy":
        notes.warn(f'Interpreted {label} "{text}" as "{m.candidate.name}".')
    return next(a for a in accounts if a.id == m.candidate.id)


def _pick_category(text: str, categories: list[CategoryRow], notes: _Notes) -> CategoryRow | None:
    m = resolve(text, [c.candidate() for c in categories])
    if m.kind == "none":
        hint = f" Did you mean: {', '.join(m.suggestions)}?" if m.suggestions else ""
        notes.ask(f'Unknown category "{text}".{hint} Pick an existing category, or propose a new one to the user.')
        return None
    if m.kind == "fuzzy":
        notes.warn(f'Interpreted category "{text}" as "{m.candidate.name}".')
    return next(c for c in categories if c.id == m.candidate.id)


def _later_revaluation_warning(conn: psycopg.Connection, account_ids: list[int], when: datetime) -> str | None:
    row = conn.execute(
        "SELECT a.name, t.occurred_at FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "WHERE t.type = 'revaluation' AND t.status = 'active' AND t.account_id = ANY(%s) AND t.occurred_at > %s "
        "ORDER BY t.occurred_at LIMIT 1",
        (account_ids, when)).fetchone()
    if not row:
        return None
    return (f"{row[0]} has a later revaluation ({row[1]:%d %b %Y}) that was based on the balance at that time; "
            "this change may make it no longer match the value the user stated. Offer to check it.")


def _normalize(conn: psycopg.Connection, t: TransactionIn, accounts: list[AccountRow],
               categories: list[CategoryRow], tz: ZoneInfo, now: datetime, notes: _Notes) -> dict | None:
    """Checks one transaction. Returns the frozen draft payload, or None if questions were asked."""
    asked_before = len(notes.questions)
    if t.to_account and t.type != "transfer":
        raise UserError("invalid_to_account", "to_account is only for transfers.")
    if t.category and t.type in ("opening", "revaluation"):
        raise UserError("invalid_category", f"A {t.type} has no category.")
    _check_cents(t.amount_eur, "The amount")
    _check_cents(t.amount, "The amount")
    _check_cents(t.new_value_eur, "The new value")

    # 1. Accounts (the default account is used when none is named).
    account = None
    if t.account:
        account = _pick_account(t.account, accounts, "account", notes)
    elif t.type in ("expense", "refund", "income"):
        flag = "is_default_income" if t.type == "income" else "is_default_expense"
        account = next((a for a in accounts if getattr(a, flag)), None)
        if account is None:
            names = ", ".join(a.name for a in accounts)
            notes.ask(f"Which account is this for? (No default account is set.) Existing accounts: {names}.")
    else:
        notes.ask(f"Which account is this {t.type} for?")
    to_account = None
    if t.type == "transfer":
        if not t.to_account:
            notes.ask("Which account does the money go to?")
        else:
            to_account = _pick_account(t.to_account, accounts, "receiving account", notes)
        if account and to_account and account.id == to_account.id:
            notes.ask("The transfer goes from and to the same account. Which two accounts?")

    # 2. Category (required for spending and refunds).
    category = None
    if t.category:
        category = _pick_category(t.category, categories, notes)
        problem = category and side_problem(category, t.type, categories)
        if problem:
            notes.ask(problem)
    elif t.type in ("expense", "refund"):
        notes.ask("Which category? Use one of the categories from get_context.")

    # 3. When (in the user's time zone; the future is not allowed).
    when, exact = resolve_when(t.date, t.time, tz, now)
    error, old_warning = check_when(when, now)
    if error:
        raise UserError("invalid_date", error)

    # 4. Amount (a revaluation is calculated from the value the user states).
    typed = t.amount if t.amount is not None else t.amount_eur
    typed_cur = (t.currency or (account.currency if account and t.amount is not None else "EUR")).upper()
    # Both given = the amount as the user said it AND what the bank really took or received in euros.
    bank_eur = t.amount_eur if t.amount is not None and t.type not in ("opening", "revaluation") else None
    if bank_eur is not None and typed_cur == "EUR" and bank_eur != t.amount:
        raise UserError("two_amounts", f"amount ({t.amount}) and amount_eur ({bank_eur}) are both in euros but differ. "
                                       "Give one, or set currency for the foreign amount.")
    if bank_eur is not None and bank_eur <= 0:
        raise UserError("invalid_amount", "Amounts are positive; the type gives the direction.")
    if account and t.type in ("opening", "revaluation"):
        typed_cur = account.currency               # an account's own balance is always in its own money
    amount, stated, balance_then = typed, None, None
    if t.type == "revaluation":
        if account and account.is_coin:
            raise UserError("invalid_type", "Coin accounts are valued as coins × price; no revaluation is needed.")
        if t.new_value_eur is None:
            word = "dollars" if account and account.currency == "USD" else "euros"
            notes.ask(f"What is the account worth now, in {word}?")
        elif account:
            balance_then, _ = balance_at(conn, account.id, when)         # on that day, not today
            amount = t.new_value_eur - balance_then
            if amount == 0:
                raise UserError("no_change", f"{account.name} is already at {balance_then:.2f} "
                                             f"{_symbol(account.currency)}; nothing to record.")
            stated = t.new_value_eur
    elif amount is None:
        notes.ask("How much was it?")
    elif t.type != "opening" and amount <= 0:
        raise UserError("invalid_amount",
                        "Amounts are positive; the type gives the direction (use a refund for money back).")

    if len(notes.questions) > asked_before:
        return None

    # 5. Coins and foreign money.
    units, unit = t.units, (t.unit.upper() if t.unit else None)
    coin_accounts = [a for a in (account, to_account) if a and a.is_coin]
    if coin_accounts:
        if t.type in ("expense", "income", "refund"):
            raise UserError("invalid_type", "Coin accounts only take transfers (buying or selling) and an opening.")
        coins = {a.unit for a in coin_accounts}
        if len(coins) > 1:
            raise UserError("invalid_transfer",
                            "Swapping one coin for another: record it as two transfers through a euro account.")
        coin = coins.pop()
        if unit and unit != coin:
            raise UserError("invalid_unit", f"This account counts {coin}, not {unit}.")
        if units is None:
            notes.ask(f"How many {coin}?")
            return None
        unit = coin
        if t.type == "transfer" and account.is_coin:
            _, held = balance_at(conn, account.id)
            if units > held:
                raise UserError("not_enough_coins", f"{account.name} holds {held} {coin}; it can't send {units}.")
    elif units is not None and (unit is None or unit == "EUR"):
        raise UserError("invalid_unit", "For a foreign amount give the currency code too, e.g. unit=USD.")
    elif unit and units is None:
        unit = None

    # 5b. Currencies: the amount in the account's own money, its euro value, and what arrives (transfers).
    day = when.astimezone(tz).date()
    acc_cur = account.currency
    if typed_cur not in ("EUR", "USD"):
        raise UserError("invalid_currency", "The currency must be EUR or USD.")
    if typed_cur == acc_cur:
        native = amount
    elif bank_eur is not None and acc_cur == "EUR":
        native = bank_eur                           # the bank's own euro amount beats the ECB rate
    else:
        native = fx.convert(conn, amount, day, typed_cur, acc_cur)
    if acc_cur == "EUR":
        euros = native
    elif bank_eur is not None:
        euros = bank_eur
    else:
        euros = amount if typed_cur == "EUR" else fx.convert(conn, native, day, acc_cur, "EUR")
    if typed_cur != acc_cur and not coin_accounts and units is None:
        units, unit = amount, typed_cur             # keep what was really paid, e.g. 12 USD on a euro card
    arrived = None
    if t.type == "transfer":
        to_cur = to_account.currency
        arrived = (t.to_amount if t.to_amount is not None else amount if to_cur == typed_cur
                   else native if to_cur == acc_cur else fx.convert(conn, native, day, acc_cur, to_cur))
        _check_cents(arrived, "The amount that arrived")

    # 6. Opening rules, dates before the opening, later revaluations.
    if t.type == "opening":
        if opening_moment(conn, account.id):
            raise UserError("opening_exists", f"{account.name} already has an opening balance. "
                                              "Fix it with update_transaction or void it first.")
    else:
        start = opening_moment(conn, account.id)
        if start and when < start:
            notes.warn(f"This is dated before {account.name}'s opening balance ({start:%d %b %Y}); "
                       "it counts in statistics but not in the balance.")
    later = _later_revaluation_warning(conn, [a.id for a in (account, to_account) if a], when)
    if later and t.type != "revaluation":
        notes.warn(later)
    if t.type == "income" and conn.execute(
            "SELECT 1 FROM transactions WHERE account_id = %s AND type = 'revaluation' AND status = 'active' "
            "LIMIT 1", (account.id,)).fetchone():
        notes.warn(f"{account.name} is valued by revaluations: report its new value instead of recording "
                   "profit as income, otherwise the profit counts twice.")

    # 7. Possible duplicate (same account, type, amount, category and local day).
    if t.type in ("expense", "income", "refund"):
        dup = conn.execute(
            "SELECT id FROM transactions WHERE status = 'active' AND account_id = %s AND type = %s "
            "AND amount_eur = %s AND category_id IS NOT DISTINCT FROM %s AND occurred_at::date = %s::date LIMIT 1",
            (account.id, t.type, euros, category.id if category else None, when)).fetchone()
        if dup:
            notes.warn(f"Possible duplicate of transaction #{dup[0]} (same amount, category and day).")
    if t.type == "expense" and PLANNED_TAG not in t.tags:
        planned = _planned_warning(conn, t, account.id, euros, category.id if category else None,
                                   when.astimezone(tz).date())
        if planned:
            notes.warn(planned)

    # 8. Products and the extra context of the purchase.
    items, items_check = _items(t, amount, typed_cur, notes)
    if typed_cur != acc_cur and amount:               # product prices are kept in the account's money, like the total
        for line in items:
            for key in ("price_eur", "discount_eur"):
                if line.get(key) is not None:
                    line[key] = str((Decimal(str(line[key])) * native / amount).quantize(Decimal("0.01"), ROUND_HALF_UP))
    context = _context(t, notes)
    if old_warning:
        notes.warn(old_warning)

    return {
        "type": t.type,
        "amount_eur": str(euros),
        "amount": str(native), "currency": acc_cur,
        "to_amount": str(arrived) if arrived is not None else None,
        "to_currency": to_account.currency if to_account else None,
        "occurred_at": when.isoformat(),
        "exact_time": exact,
        "account_id": account.id, "account_name": account.name,
        "to_account_id": to_account.id if to_account else None,
        "to_account_name": to_account.name if to_account else None,
        "category_id": category.id if category else None,
        "category_name": category.name if category else None,
        "merchant": t.merchant, "context": context,
        "tags": sorted({tag.strip().lower() for tag in t.tags if tag.strip()}),
        "counts_as": _counts_as(t, account, to_account, category),
        "units": str(units) if units is not None else None, "unit": unit,
        "stated_balance_eur": str(stated) if stated is not None else None,
        "balance_at_preview": str(balance_then) if balance_then is not None else None,
        "source": t.source,
        "items": items, "items_check": items_check,
    }


COUNTS_AS = {"loan": "a loan, not received money", "own": "your own money coming back, not profit",
             "profit": "profit taken home (if it is your own money coming back, say so)"}


def _counts_as(t: TransactionIn, account: AccountRow, to_account: AccountRow | None, category: CategoryRow | None) -> str | None:
    """Money leaving the work account: the preview says how it counts, so the user can correct it before saving."""
    if t.type != "transfer" or not to_account or account.kind != "work" or to_account.kind == "work":
        return None
    return COUNTS_AS[transfer_meaning(account.kind, to_account.kind, bool(category and category.kind == "excluded"),
                                      OWN_MONEY_TAG in {tag.strip().lower() for tag in t.tags})]


def _items(t: TransactionIn, amount: Decimal, currency: str, notes: "_Notes") -> tuple[list[dict], str | None]:
    """Product lines, ready to save, and a one-line check for the preview. Prices are NEVER invented:
    a line without a price stays without one. Only when a purchase has exactly one product is its price
    the purchase total (that is not a guess)."""
    if not t.items:
        return [], None
    if t.type not in ("expense", "refund"):
        raise UserError("items_not_allowed", "Products (items) belong to expenses and refunds only.")
    sym = {"EUR": "€", "USD": "$"}.get(currency, currency)
    origin = "receipt" if t.source == "receipt" else "chat"
    lines = [dict(i.model_dump(mode="json"), origin=origin) for i in t.items]
    if len(lines) == 1 and lines[0]["price_eur"] is None and not lines[0].get("discount_eur"):
        lines[0]["price_eur"] = str(amount)                   # one product = the whole purchase
    priced = [Decimal(i["price_eur"]) for i in lines if i["price_eur"] is not None]
    if len(priced) < len(lines):
        missing = len(lines) - len(priced)
        notes.warn(f"{missing} of {len(lines)} products have no price. If you haven't asked yet, ask the user "
                   "ONCE whether they know the prices or have a receipt; if not, saving without prices is fine "
                   "(prices are never guessed or split).")
        return lines, f"{len(priced)} of {len(lines)} prices known: the total can't be checked against the products"
    total = sum(priced, Decimal("0"))
    if abs(total - amount) > RECEIPT_TOLERANCE:
        notes.warn(f"The products add up to {total:.2f} {sym}, but the total is {amount:.2f} {sym} "
                   f"(difference {total - amount:+.2f} {sym}). Check the prices with the user.")
        return lines, f"✗ products add up to {total:.2f} {sym}, not {amount:.2f} {sym}"
    return lines, "✓ products add up to the total"


_AMOUNT_IN_TEXT = re.compile(r"\d+[.,]\d{2}\b")


PLANNED_TAG = "planned"     # marks an expense that recorded itself from a planned payment (autoplan.py)
NEAR_DAYS = 3


def _planned_warning(conn: psycopg.Connection, t: TransactionIn, account_id: int, euros: Decimal | None,
                     category_id: int | None, day: date) -> str | None:
    """Is this purchase a planned payment that already recorded itself, or one that soon will? It looks a few days
    around, by name, or by the same amount and category. Only a warning: the user knows best."""
    said = [x.casefold() for x in [t.merchant, *(i.name_clean or i.name_raw for i in t.items)] if x]

    def same(title: str | None, amount: Decimal, category: int | None) -> bool:
        name = (title or "").casefold()
        return (amount == euros and category == category_id) or (
            len(name) > 2 and any(name in s or (len(s) > 2 and s in name) for s in said))

    start, end = day - timedelta(days=NEAR_DAYS), day + timedelta(days=NEAR_DAYS)
    for tid, title, amount, category, on in conn.execute(
            "SELECT id, merchant, amount_eur, category_id, occurred_at::date FROM transactions WHERE status = 'active' "
            "AND type = 'expense' AND account_id = %s AND %s = ANY(tags) AND occurred_at::date BETWEEN %s AND %s "
            "ORDER BY id DESC", (account_id, PLANNED_TAG, start, end)):
        if same(title, amount, category):
            return (f'"{title}" was already recorded by itself from Plans: #{tid}, {amount:.2f} on {on:%d %b}. Ask the user: '
                    f"is this another purchase? If it is the same one, don't save this; fix #{tid} if the amount or day differs.")
    for pid, title, amount, category, due in conn.execute(
            "SELECT id, title, amount_eur, category_id, due_date FROM planned_payments WHERE status = 'active' "
            "AND account_id = %s AND due_date BETWEEN %s AND %s ORDER BY due_date", (account_id, start, end)):
        if same(title, amount, category):
            return (f'This looks like the planned payment "{title}" (plan {pid}, {amount:.2f} on {due:%d %b}). Ask the user; if it '
                    "is, after saving call mark_planned_payment_paid, otherwise it will be recorded again on its day.")
    return None


def _context(t: TransactionIn, notes: "_Notes") -> str | None:
    """Extra context the user gave about this one purchase (their words), or None."""
    text = " ".join((t.context or "").split()) or None
    if text and _AMOUNT_IN_TEXT.search(text):
        notes.warn("The context contains a price. Products and prices belong in items; context is only the "
                   "extra context (the user's words). Check the split with the user.")
    return text


def _summary(p: dict, tz: ZoneInfo) -> str:
    amount = Decimal(p.get("amount", p["amount_eur"]))
    sym = {"EUR": "€", "USD": "$"}.get(p.get("currency", "EUR"), p.get("currency", ""))
    head = f"{LABELS[p['type']]} {amount:+.2f} {sym}" if p["type"] == "revaluation" else f"{LABELS[p['type']]} {amount:.2f} {sym}"
    if p.get("to_amount") and p.get("to_currency") and p["to_currency"] != p.get("currency"):
        head += f" → {Decimal(p['to_amount']):.2f} {'€' if p['to_currency'] == 'EUR' else '$'}"
    elif p.get("currency", "EUR") != "EUR":
        head += f" (≈ {Decimal(p['amount_eur']):.2f} €)"
    if p["units"]:
        head += f" ({p['units']} {p['unit']})"
    parts = [head, p["account_name"] + (f" → {p['to_account_name']}" if p["to_account_name"] else "")]
    if p["category_name"]:
        parts.append(p["category_name"])
    parts.append(in_words(datetime.fromisoformat(p["occurred_at"]), tz, p["exact_time"]))
    if p["stated_balance_eur"]:
        parts.append(f"new value {Decimal(p['stated_balance_eur']):.2f} {sym} (was {Decimal(p['balance_at_preview']):.2f} {sym})")
    if p["merchant"]:
        parts.append(p["merchant"])
    if p["tags"]:
        parts.append(" ".join("#" + tag for tag in p["tags"]))
    lines = [" · ".join(parts)]
    # Products and the extra context on their own lines, so the user checks exactly what will be saved.
    if p.get("items"):
        lines.append(f"Products ({len(p['items'])}):")
        for i in p["items"]:
            qty = Decimal(str(i["quantity"]))
            amount_txt = "" if qty == 1 and not i.get("quantity_unit") else \
                f" × {qty.normalize():f}{' ' + i['quantity_unit'] if i.get('quantity_unit') else ''}"
            price = f"{Decimal(i['price_eur']):.2f} {sym}" if i["price_eur"] is not None else "price not known"
            if i.get("discount_eur") and Decimal(str(i["discount_eur"])) > 0:
                price += f" (saved {Decimal(str(i['discount_eur'])):.2f} {sym})"
            lines.append(f"  • {i.get('name_clean') or i['name_raw']}{amount_txt} — {price}")
        lines.append(f"  {p['items_check']}")
    if p.get("counts_as"):
        lines.append(f"Counts as: {p['counts_as']}")
    if p["type"] in ("expense", "refund", "income"):
        context = p.get("context")
        lines.append(f'Context (your words): "{context}"' if context else "Context: none")
    return "\n".join(lines)


def preview_transactions(conn: psycopg.Connection, transactions: list[TransactionIn], tz: ZoneInfo,
                         now: datetime, replaces_draft_id: str | None = None) -> PreviewOut:
    if not transactions:
        raise UserError("empty", "Give at least one transaction.")
    accounts = active_accounts(conn)
    if not accounts:
        raise UserError("no_accounts", "No accounts exist yet. Do the day-one setup first (add_account).")
    categories = active_categories(conn)

    payloads, questions, warnings = [], [], []
    for n, t in enumerate(transactions, start=1):
        notes = _Notes(f"#{n}: " if len(transactions) > 1 else "")
        try:
            payload = _normalize(conn, t, accounts, categories, tz, now, notes)
        except UserError as e:                        # say which record of a batch is wrong
            raise UserError(e.code, notes.prefix + e.message, e.suggestions) from e
        questions += notes.questions
        warnings += notes.warnings
        if payload:
            payloads.append(payload)

    if questions:
        return PreviewOut(status="needs_info", questions=questions, warnings=warnings,
                          next_step="Ask the user exactly these questions, then call preview_transactions again "
                                    "with the answers. Nothing was saved.")

    if replaces_draft_id:
        _valid_uuid(replaces_draft_id)
        conn.execute("UPDATE drafts SET cancelled_at = now() WHERE id = %s AND saved_at IS NULL",
                     (replaces_draft_id,))
    # A draft that can't be saved any more keeps no copy of what was typed. (35, not 30 minutes: never empty one
    # that is being saved in its last seconds.)
    conn.execute("UPDATE drafts SET payload = '{}' WHERE payload <> '{}' AND (saved_at IS NOT NULL "
                 "OR cancelled_at IS NOT NULL OR created_at < now() - interval '35 minutes')")
    draft_id = str(uuid.uuid4())
    conn.execute("INSERT INTO drafts (id, payload) VALUES (%s, %s)",
                 (draft_id, Jsonb({"transactions": payloads})))
    previews = [
        TxPreview(number=n, summary=_summary(p, tz), type=p["type"], amount_eur=Decimal(p["amount_eur"]),
                  account=p["account_name"], to_account=p["to_account_name"], category=p["category_name"],
                  occurred_at=datetime.fromisoformat(p["occurred_at"]), items_count=len(p["items"]),
                  items=[ItemPreview(name=i.get("name_clean") or i["name_raw"], quantity=Decimal(str(i["quantity"])),
                                     quantity_unit=i.get("quantity_unit"),
                                     price_eur=Decimal(i["price_eur"]) if i["price_eur"] is not None else None,
                                     discount_eur=Decimal(str(i["discount_eur"])) if i.get("discount_eur") else None)
                         for i in p["items"]],
                  items_check=p.get("items_check"), context=p.get("context"))
        for n, p in enumerate(payloads, start=1)
    ]
    return PreviewOut(status="ready", draft_id=draft_id, expires_at=now + DRAFT_LIFETIME,
                      transactions=previews, warnings=warnings,
                      next_step="Show the user every summary, line by line: the products with their prices "
                                "(or 'price not known'), the check, and the context ('none' if none), plus every "
                                "warning. Only if they clearly say yes, call save_draft with this draft_id. If they "
                                "correct something, preview again with replaces_draft_id.")


# --- save ----------------------------------------------------------------------------

def _valid_uuid(value: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError as e:
        raise UserError("draft_not_found", "That draft id doesn't exist. Preview again.") from e


def save_draft(conn: psycopg.Connection, draft_id: str) -> SaveOut:
    _valid_uuid(draft_id)
    # FOR UPDATE locks the draft row: two saves at the same moment wait for each other, so only one inserts.
    row = conn.execute(
        "SELECT payload, saved_ids, saved_at IS NOT NULL, cancelled_at IS NOT NULL,"
        "       created_at < now() - interval '30 minutes' "
        "FROM drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
    if not row:
        raise UserError("draft_not_found", "That draft id doesn't exist. Preview again.")
    payload, saved_ids, saved, cancelled, expired = row
    if saved:
        return SaveOut(status="already_saved", transaction_ids=list(saved_ids or []),
                       warnings=["This draft was already saved earlier; nothing was saved twice."])
    if cancelled:
        raise UserError("draft_replaced", "This draft was replaced by a newer preview. Save the newer one.")
    if expired:
        raise UserError("draft_expired", "This preview is older than 30 minutes. Preview again and ask the "
                                         "user to confirm.")

    items: list[dict] = payload["transactions"]
    account_ids = {p["account_id"] for p in items} | {p["to_account_id"] for p in items if p["to_account_id"]}
    category_ids = {p["category_id"] for p in items if p["category_id"]}
    active_acc = {r[0] for r in conn.execute(
        "SELECT id FROM accounts WHERE id = ANY(%s) AND is_active", (list(account_ids),))}
    active_cat = {r[0] for r in conn.execute(
        "SELECT id FROM categories WHERE id = ANY(%s) AND is_active", (list(category_ids),))}
    if account_ids - active_acc or category_ids - active_cat:
        raise UserError("stale_draft", "An account or category in this draft was archived meanwhile. Preview again.")

    ids: list[int] = []
    for p in items:
        if p["type"] == "revaluation":
            now_balance, _ = balance_at(conn, p["account_id"], datetime.fromisoformat(p["occurred_at"]))
            if now_balance != Decimal(p["balance_at_preview"]):
                raise UserError("balance_changed",
                                f"{p['account_name']}'s balance changed since the preview "
                                f"({Decimal(p['balance_at_preview']):.2f} → {now_balance:.2f} "
                                f"{_symbol(p.get('currency', 'EUR'))}). "
                                "Preview the revaluation again.")
        try:
            tid = conn.execute(
                "INSERT INTO transactions (occurred_at, type, amount_eur, amount, to_amount, account_id, to_account_id,"
                " category_id, merchant, context, tags, units, unit, stated_balance_eur, draft_id, source) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (p["occurred_at"], p["type"], p["amount_eur"], p.get("amount", p["amount_eur"]),
                 p.get("to_amount") if "to_amount" in p else (p["amount_eur"] if p["type"] == "transfer" else None),
                 p["account_id"], p["to_account_id"],
                 p["category_id"], p["merchant"], p.get("context"), p["tags"], p["units"], p["unit"],
                 p["stated_balance_eur"], draft_id, p["source"])).fetchone()[0]
        except errors.UniqueViolation as e:
            raise UserError("opening_exists", f"{p['account_name']} already has an opening balance.") from e
        for i in p["items"]:
            conn.execute(
                "INSERT INTO items (transaction_id, name_raw, name_clean, item_type, quantity, quantity_unit,"
                " price_eur, discount_eur, origin) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (tid, i["name_raw"], i["name_clean"], i["item_type"], i["quantity"], i["quantity_unit"],
                 i["price_eur"], i["discount_eur"] or 0, i.get("origin", "receipt")))
        ids.append(tid)

    # Saved: the copy goes, the ids stay (they stop a second save of the same draft).
    conn.execute("UPDATE drafts SET saved_at = now(), saved_ids = %s, payload = '{}' WHERE id = %s", (ids, draft_id))
    return SaveOut(status="saved", transaction_ids=ids)


# --- reading -----------------------------------------------------------------------

_SELECT = (
    "SELECT t.id, t.occurred_at, t.occurred_at::date, t.type, t.amount_eur, a.name, ta.name, c.name,"
    "       t.merchant, t.context, t.note, t.tags, t.units, t.unit, t.status, t.void_reason,"
    "       t.amount, a.currency, t.to_amount, ta.currency "
    "FROM transactions t JOIN accounts a ON a.id = t.account_id "
    "LEFT JOIN accounts ta ON ta.id = t.to_account_id LEFT JOIN categories c ON c.id = t.category_id "
)
_FIELDS = ["id", "occurred_at", "day", "type", "amount_eur", "account", "to_account", "category",
           "merchant", "context", "original_note", "tags", "units", "unit", "status", "void_reason",
           "amount", "currency", "to_amount", "to_currency"]


def load_transactions(conn: psycopg.Connection, ids: list[int]) -> list[TransactionOut]:
    if not ids:
        return []
    rows = conn.execute(_SELECT + "WHERE t.id = ANY(%s) ORDER BY t.occurred_at DESC, t.id DESC", (ids,)).fetchall()
    items: dict[int, list[ItemOut]] = {}
    for r in conn.execute(
            "SELECT transaction_id, name_raw, name_clean, item_type, quantity, quantity_unit, price_eur, "
            "discount_eur, origin FROM items WHERE transaction_id = ANY(%s) ORDER BY id", (ids,)):
        items.setdefault(r[0], []).append(ItemOut(name_raw=r[1], name_clean=r[2], item_type=r[3],
                                                  quantity=r[4], quantity_unit=r[5], price_eur=r[6],
                                                  discount_eur=r[7], origin=r[8]))
    result = []
    for r in rows:
        data: dict[str, Any] = dict(zip(_FIELDS, r))
        data["tags"] = list(data["tags"] or [])
        result.append(TransactionOut(**data, items=items.get(data["id"], [])))
    return result


def _exact(conn: psycopg.Connection, table: str, text: str) -> int:
    """For filters: an exact name or alias only (no guessing in searches)."""
    if table == "accounts":
        rows = conn.execute("SELECT id, name FROM accounts").fetchall()
        candidates = [Candidate(r[0], r[1]) for r in rows]
    else:
        rows = conn.execute("SELECT id, name, aliases FROM categories").fetchall()
        candidates = [Candidate(r[0], r[1], tuple(r[2] or ())) for r in rows]
    m = resolve(text, candidates, allow_fuzzy=False)
    if m.kind == "none":
        hint = f" Did you mean: {', '.join(m.suggestions)}?" if m.suggestions else ""
        raise UserError("unknown_name", f'No {table[:-1].replace("ie", "y")} called "{text}".{hint}')
    return m.candidate.id


def _parse_day(value: str, label: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise UserError("invalid_date", f"{label} must be YYYY-MM-DD.") from e


def find_transactions(conn: psycopg.Connection, *, text: str | None = None, date_from: str | None = None,
                      date_to: str | None = None, account: str | None = None, category: str | None = None,
                      type: str | None = None, include_void: bool = False, limit: int = 20) -> FindOut:
    clauses: list[str] = []
    params: list[Any] = []
    if not include_void:
        clauses.append("t.status = 'active'")
    if text:
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(t.merchant ILIKE %s OR t.context ILIKE %s OR t.note ILIKE %s OR EXISTS (SELECT 1 FROM "
                       "items i WHERE i.transaction_id = t.id AND (i.name_raw ILIKE %s OR i.name_clean ILIKE %s)))")
        params += [like] * 5
    if date_from:
        clauses.append("t.occurred_at::date >= %s")
        params.append(_parse_day(date_from, "date_from"))
    if date_to:
        clauses.append("t.occurred_at::date <= %s")
        params.append(_parse_day(date_to, "date_to"))
    if account:
        account_id = _exact(conn, "accounts", account)
        clauses.append("(t.account_id = %s OR t.to_account_id = %s)")
        params += [account_id, account_id]
    if category:
        category_id = _exact(conn, "categories", category)
        clauses.append("(t.category_id = %s OR t.category_id IN (SELECT id FROM categories WHERE parent_id = %s))")
        params += [category_id, category_id]
    if type:
        clauses.append("t.type = %s")
        params.append(type)
    limit = max(1, min(limit, MAX_FIND))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""   # fixed SQL pieces only; data goes in params
    ids = [r[0] for r in conn.execute(
        "SELECT t.id FROM transactions t" + where + " ORDER BY t.occurred_at DESC, t.id DESC LIMIT %s",
        (*params, limit + 1))]
    return FindOut(transactions=load_transactions(conn, ids[:limit]), truncated=len(ids) > limit)


# --- void and undo --------------------------------------------------------------------

def _log(conn: psycopg.Connection, transaction_id: int, action: str, old: dict, new: dict) -> None:
    conn.execute("INSERT INTO change_log (entity, entity_id, action, old_values, new_values) "
                 "VALUES ('transaction', %s, %s, %s, %s)", (transaction_id, action, Jsonb(old), Jsonb(new)))


def void_transaction(conn: psycopg.Connection, transaction_id: int, reason: str = "", undo: bool = False,
                     confirm_opening: bool = False, trash: bool = False) -> VoidOut:
    """trash=True only from the app's own Delete button: the record goes to Recently deleted and is erased after
    7 days (see trash.py). Without it the record is kept."""
    row = conn.execute(
        "SELECT status, type, account_id, to_account_id, amount_eur, category_id, occurred_at, void_reason "
        "FROM transactions WHERE id = %s FOR UPDATE", (transaction_id,)).fetchone()
    if not row:
        raise UserError("not_found", f"There is no transaction #{transaction_id}.")
    status, type_, account_id, to_account_id, amount, category_id, when, old_reason = row
    warnings: list[str] = []

    if not undo:
        if status == "void":
            raise UserError("already_void", f"Transaction #{transaction_id} is already voided.")
        if not reason.strip():
            raise UserError("missing_reason", "Give a short reason for voiding (e.g. 'entered twice').")
        if type_ == "opening" and not confirm_opening:
            raise UserError("confirm_opening",
                            "This is the account's opening balance: voiding it changes the balance by its whole "
                            "amount. Ask the user; only if they agree, call again with confirm_opening=true.")
        conn.execute("UPDATE transactions SET status = 'void', void_reason = %s, updated_at = now(), "
                     "trashed_at = CASE WHEN %s THEN now() END WHERE id = %s",
                     (reason.strip(), trash, transaction_id))
        _log(conn, transaction_id, "void", {"status": "active"}, {"status": "void", "void_reason": reason.strip()})
        result = "voided"
    else:
        if status == "active":
            raise UserError("not_void", f"Transaction #{transaction_id} is not voided.")
        dup = conn.execute(
            "SELECT id FROM transactions WHERE status = 'active' AND id <> %s AND account_id = %s AND type = %s "
            "AND amount_eur = %s AND category_id IS NOT DISTINCT FROM %s AND occurred_at::date = %s::date LIMIT 1",
            (transaction_id, account_id, type_, amount, category_id, when)).fetchone()
        if dup:
            warnings.append(f"Possible duplicate: #{dup[0]} looks the same (maybe it was entered again after the "
                            "void). Check with the user.")
        try:
            conn.execute("UPDATE transactions SET status = 'active', void_reason = NULL, updated_at = now() "
                         "WHERE id = %s", (transaction_id,))
        except errors.UniqueViolation as e:
            raise UserError("opening_exists", "That account already has another active opening balance.") from e
        _log(conn, transaction_id, "undo_void", {"status": "void", "void_reason": old_reason}, {"status": "active"})
        result = "restored"

    later = _later_revaluation_warning(conn, [a for a in (account_id, to_account_id) if a], when)
    if later:
        warnings.append(later)
    return VoidOut(status=result, transaction=load_transactions(conn, [transaction_id])[0], warnings=warnings)


# --- direct fixes (update) --------------------------------------------------------------

def _exact_active(conn: psycopg.Connection, table: str, text: str) -> tuple[int, str]:
    """Direct changes need an exact name or alias (no guessing): returns (id, name) or a helpful error."""
    if table == "accounts":
        rows = conn.execute("SELECT id, name FROM accounts WHERE is_active").fetchall()
        candidates = [Candidate(r[0], r[1]) for r in rows]
    else:
        rows = conn.execute("SELECT id, name, aliases FROM categories WHERE is_active").fetchall()
        candidates = [Candidate(r[0], r[1], tuple(r[2] or ())) for r in rows]
    m = resolve(text, candidates, allow_fuzzy=False)
    if m.kind == "none":
        hint = f" Did you mean: {', '.join(m.suggestions)}?" if m.suggestions else ""
        label = "account" if table == "accounts" else "category"
        raise UserError("unknown_name", f'No active {label} called "{text}".{hint} Use the exact name.')
    return m.candidate.id, m.candidate.name


def update_transaction(conn: psycopg.Connection, transaction_id: int, tz: ZoneInfo, now: datetime, *,
                       amount_eur: Decimal | None = None, category: str | None = None, account: str | None = None,
                       to_account: str | None = None, date: str | None = None, time: str | None = None,
                       merchant: str | None = None, context: str | None = None, tags: list[str] | None = None,
                       units: Decimal | None = None) -> UpdateOut:
    """Fix fields of an existing transaction. The old and new values go to the change log.
    Text fields: an empty string clears them. To change the type: void it and record it again."""
    row = conn.execute(
        "SELECT t.status, t.type, t.amount_eur, t.account_id, t.to_account_id, t.category_id, t.occurred_at,"
        "       t.merchant, t.context, t.tags, t.units, t.unit, a.unit, "
        "       (SELECT count(*) FROM items i WHERE i.transaction_id = t.id),"
        "       (SELECT sum(i.price_eur) FROM items i WHERE i.transaction_id = t.id "
        "        HAVING count(*) = count(i.price_eur)), t.amount, t.to_amount "
        "FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = %s FOR UPDATE OF t",
        (transaction_id,)).fetchone()
    if not row:
        raise UserError("not_found", f"There is no transaction #{transaction_id}.")
    (status, type_, old_amount, old_acc, old_to, old_cat, old_when, old_merchant, old_context, old_tags,
     old_units, old_unit, acc_unit, item_count, items_total, old_native, old_to_amount) = row
    if status == "void":
        raise UserError("is_void", "This transaction is voided. Restore it first (void_transaction with undo=true).")
    if type_ == "revaluation":
        raise UserError("not_editable", "A revaluation is calculated from a stated value: void it and record a "
                                        "new revaluation instead.")
    _check_cents(amount_eur, "The amount")

    changes: dict[str, tuple[Any, Any]] = {}   # field → (old, new), for the update and the change log
    warnings: list[str] = []

    if amount_eur is not None and amount_eur != old_native:       # amount_eur = in the account's currency
        if type_ != "opening" and amount_eur <= 0:
            raise UserError("invalid_amount", "Amounts are positive; the type gives the direction.")
        if item_count and items_total is not None and abs(Decimal(items_total) - amount_eur) > RECEIPT_TOLERANCE:
            warnings.append(f"This receipt's items add up to {Decimal(items_total):.2f} €, which no longer matches "
                            f"the new total {amount_eur:.2f} €.")

    if category is not None and not category.strip() and type_ == "transfer":       # a transfer needs none: "" takes it off
        if old_cat is not None:
            changes["category_id"] = (old_cat, None)
    elif category is not None:
        if type_ in ("opening",):
            raise UserError("invalid_category", "An opening balance has no category.")
        cat_id, _ = _exact_active(conn, "categories", category)
        cats = active_categories(conn)
        problem = side_problem(next(c for c in cats if c.id == cat_id), type_, cats)
        if problem:
            raise UserError("wrong_side", problem)
        if cat_id != old_cat:
            changes["category_id"] = (old_cat, cat_id)

    new_acc, new_to = old_acc, old_to
    if account is not None:
        if type_ == "opening":
            raise UserError("not_editable", "An opening balance belongs to its account; void it and add a new one.")
        new_acc, _ = _exact_active(conn, "accounts", account)
    if to_account is not None:
        if type_ != "transfer":
            raise UserError("invalid_to_account", "to_account is only for transfers.")
        new_to, _ = _exact_active(conn, "accounts", to_account)
    if new_acc != old_acc:
        changes["account_id"] = (old_acc, new_acc)
    if new_to != old_to:
        changes["to_account_id"] = (old_to, new_to)
    if type_ == "transfer" and new_acc == new_to:
        raise UserError("invalid_transfer", "A transfer must go to a different account.")
    unit_of = dict(conn.execute("SELECT id, unit FROM accounts WHERE id = ANY(%s)",
                                ([a for a in (new_acc, new_to) if a],)).fetchall())
    if type_ in ("expense", "income", "refund") and unit_of[new_acc] not in CURRENCIES:
        raise UserError("invalid_type", "Coin accounts only take transfers and an opening.")
    cur_of = dict(conn.execute("SELECT id, currency FROM accounts WHERE id = ANY(%s)",
                               ([a for a in (old_acc, new_acc, old_to, new_to) if a],)).fetchall())
    if cur_of[new_acc] != cur_of[old_acc] or (new_to and cur_of[new_to] != cur_of[old_to]):
        raise UserError("currency_change", "The new account has another currency: void this record and record it "
                                           "again on that account.")
    if amount_eur is not None and amount_eur != old_native:
        cur = cur_of[new_acc]
        changes["amount"] = (old_native, amount_eur)
        eur = amount_eur if cur == "EUR" else fx.convert(conn, amount_eur, old_when.astimezone(tz).date(), cur, "EUR")
        if eur != old_amount:
            changes["amount_eur"] = (old_amount, eur)
        if type_ == "transfer":
            to_cur = cur_of[new_to]
            arrived = amount_eur if to_cur == cur else fx.convert(conn, amount_eur, old_when.astimezone(tz).date(),
                                                                  cur, to_cur)
            changes["to_amount"] = (old_to_amount, arrived)

    if units is not None and units != old_units:
        if old_unit is None or old_unit == "EUR":
            raise UserError("invalid_units", "This transaction has no coin or foreign amount to change.")
        if type_ == "transfer" and unit_of[new_acc] not in CURRENCIES:       # coins leave this account
            _, held = balance_at(conn, new_acc)
            if units > held + (old_units if new_acc == old_acc else 0):
                raise UserError("not_enough_coins", "The account doesn't hold that many coins.")
        changes["units"] = (old_units, units)

    new_when = old_when
    if date is not None or time is not None:
        local = old_when.astimezone(tz)
        new_when, _ = resolve_when(date or local.date().isoformat(), time, tz, now)
        error, old_warning = check_when(new_when, now)
        if error:
            raise UserError("invalid_date", error)
        if old_warning:
            warnings.append(old_warning)
        if new_when != old_when:
            changes["occurred_at"] = (old_when, new_when)
    month_start = now.astimezone(tz).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if changes and min(old_when, new_when) < month_start:
        warnings.append("This changes an earlier month; totals of a month you may already have reviewed change too.")

    # The original note of older records is an archive: it is never changed here (decision D42).
    for field_name, new_value, old_value in (("merchant", merchant, old_merchant), ("context", context, old_context)):
        if new_value is not None:
            cleaned = " ".join(new_value.split()) or None
            if cleaned != old_value:
                changes[field_name] = (old_value, cleaned)
    if tags is not None:
        cleaned_tags = sorted({tag.strip().lower() for tag in tags if tag.strip()})
        if cleaned_tags != list(old_tags or []):
            changes["tags"] = (list(old_tags or []), cleaned_tags)

    if not changes:
        raise UserError("no_change", "Nothing to change: the values are the same as before.")

    # Fixed column names only (from our own list above); the values travel as parameters.
    sets = ", ".join(f"{column} = %s" for column in changes) + ", updated_at = now()"
    try:
        conn.execute("UPDATE transactions SET " + sets + " WHERE id = %s",
                     (*[new for _, new in changes.values()], transaction_id))
    except errors.CheckViolation as e:
        raise UserError("invalid_change", "That change breaks a rule of the ledger (e.g. a category is required "
                                          "for expenses).") from e
    _log(conn, transaction_id, "update",
         {k: _jsonable(old) for k, (old, _) in changes.items()},
         {k: _jsonable(new) for k, (_, new) in changes.items()})

    later = _later_revaluation_warning(conn, [a for a in {old_acc, new_acc, old_to, new_to} if a],
                                       min(old_when, new_when))
    if later:
        warnings.append(later)
    return UpdateOut(transaction=load_transactions(conn, [transaction_id])[0], changed=list(changes),
                     warnings=warnings)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value
