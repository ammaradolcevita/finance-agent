"""Exchange rates EUR ↔ USD, by day.

Source: Frankfurter (the European Central Bank's daily reference rates; free, no key, nothing personal sent).
A rate is saved in fx_rates once and never changed, so old records keep the rate they were made with.
On weekends and holidays the ECB publishes nothing: Frankfurter answers with the last working day.
If the service can't be reached: the last saved rate is used for today's totals ("≈"), and a new record in
another currency asks for the amount in the account's currency instead of guessing.
"""

import json
import urllib.request
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import psycopg

from app.errors import UserError

API = "https://api.frankfurter.app"
TIMEOUT_S = 5
CURRENCIES = ("EUR", "USD")
CENT = Decimal("0.01")


def _get_json(url: str) -> object:
    """The only place that goes to the internet (tests replace it)."""
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "finance-agent"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:   # noqa: S310 (fixed https host)
        return json.loads(r.read().decode())


def rate(conn: psycopg.Connection, day: date, base: str, quote: str) -> Decimal:
    """How many `quote` for 1 `base` on that day. Raises UserError if it is not known and can't be fetched."""
    base, quote = base.upper(), quote.upper()
    if base == quote:
        return Decimal(1)
    if base not in CURRENCIES or quote not in CURRENCIES:
        raise UserError("invalid_currency", "Currencies are EUR or USD.")
    row = conn.execute("SELECT rate FROM fx_rates WHERE day = %s AND base = %s AND quote = %s",
                       (day, base, quote)).fetchone()
    if row:
        return Decimal(row[0])
    try:
        data = dict(_get_json(f"{API}/{day.isoformat()}?from={base}&to={quote}"))
        value = Decimal(str(data["rates"][quote]))
    except Exception as e:
        raise UserError("rate_unavailable", f"The {base}→{quote} rate for {day:%d %b %Y} can't be fetched right "
                                            f"now. Give the amount in the account's currency instead.") from e
    conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (%s, %s, %s, %s, 'ecb-frankfurter') "
                 "ON CONFLICT DO NOTHING", (day, base, quote, value))
    return value


def rate_now(conn: psycopg.Connection, today: date, base: str, quote: str) -> tuple[Decimal | None, bool]:
    """Today's rate for totals: (rate, exact). Falls back to the last saved rate (exact=False), or (None, False)."""
    try:
        return rate(conn, today, base, quote), True
    except UserError:
        row = conn.execute("SELECT rate FROM fx_rates WHERE base = %s AND quote = %s ORDER BY day DESC LIMIT 1",
                           (base.upper(), quote.upper())).fetchone()
        return (Decimal(row[0]), False) if row else (None, False)


def convert(conn: psycopg.Connection, amount: Decimal, day: date, base: str, quote: str) -> Decimal:
    return (amount * rate(conn, day, base, quote)).quantize(CENT, ROUND_HALF_UP)
