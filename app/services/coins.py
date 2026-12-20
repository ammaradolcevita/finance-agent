"""Coin accounts at live prices: coins × price, now and over time.

Prices come from CoinGecko's free public API (no key, no personal data: we only send coin names like "bitcoin").
Answers are kept in memory for a short time, so opening the app doesn't call the price service every time.
If the service can't be reached, everything still works: the value just shows as unknown.
"""

import json
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import InvestmentOut, PricePoint

API = "https://api.coingecko.com/api/v3"
TIMEOUT_S = 5
NOW_TTL_S = 120
HISTORY_TTL_S = 3 * 3600
COIN_IDS = {   # common coins by code; any other coin works with its CoinGecko id as price_ref
    "BTC": "bitcoin", "ETH": "ethereum", "USDT": "tether", "BNB": "binancecoin", "SOL": "solana", "XRP": "ripple",
    "USDC": "usd-coin", "ADA": "cardano", "DOGE": "dogecoin", "TRX": "tron", "AVAX": "avalanche-2",
    "LINK": "chainlink", "DOT": "polkadot", "LTC": "litecoin", "BCH": "bitcoin-cash", "XLM": "stellar",
    "ATOM": "cosmos", "POL": "polygon-ecosystem-token", "MATIC": "matic-network", "UNI": "uniswap"}
ID_RE = re.compile(r"^[a-z0-9-]{2,60}$")
RANGES = {"1m": 30, "3m": 90, "1y": 365}
CENT = Decimal("0.01")
_cache: dict[str, tuple[float, object]] = {}


def _get_json(url: str) -> object:
    """The only place that goes to the internet (tests replace it)."""
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "finance-agent"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:   # noqa: S310 (fixed https host)
        return json.loads(r.read().decode())


def _cached(key: str, ttl: int, fetch):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    value = fetch()
    _cache[key] = (time.monotonic(), value)
    return value


def coin_id(unit: str, price_ref: str | None) -> str | None:
    cid = (price_ref or COIN_IDS.get(unit.upper()) or "").strip().lower()
    return cid if ID_RE.match(cid) else None


def prices_now(ids: list[str], currency: str = "EUR") -> dict[str, Decimal]:
    """{coin id: price in `currency` (EUR or USD)}. One call answers both currencies. Raises on network
    problems (callers decide what to show)."""
    ids = sorted({i for i in ids if ID_RE.match(i)})
    if not ids:
        return {}
    data = _cached("now:" + ",".join(ids), NOW_TTL_S,
                   lambda: _get_json(f"{API}/simple/price?ids={','.join(ids)}&vs_currencies=eur,usd"))
    c = currency.lower()
    return {i: Decimal(str(v[c])) for i, v in dict(data).items() if isinstance(v, dict) and c in v}


def price_history(cid: str, days: int, currency: str = "EUR") -> dict[date, Decimal]:
    """Daily closing prices in `currency` for the last `days` days (UTC days)."""
    c = currency.lower()
    data = _cached(f"hist:{cid}:{days}:{c}", HISTORY_TTL_S,
                   lambda: _get_json(f"{API}/coins/{cid}/market_chart?vs_currency={c}&days={days}&interval=daily"))
    out: dict[date, Decimal] = {}
    for ms, price in dict(data).get("prices", []):
        out[datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()] = Decimal(str(price))
    return out


def coin_values(accounts: list, currency: str = "EUR") -> dict[str, Decimal]:
    """{account name: value now in `currency`} for coin accounts; {} if prices can't be fetched."""
    coins = [(a, coin_id(a.unit, getattr(a, "price_ref", None))) for a in accounts if a.unit not in ("EUR", "USD")]
    coins = [(a, c) for a, c in coins if c]
    if not coins:
        return {}
    try:
        prices = prices_now([c for _, c in coins], currency)
    except Exception:          # network down, rate limit, bad answer: show balances without coin values
        return {}
    return {a.name: (Decimal(a.balance_units or 0) * prices[c]).quantize(CENT) for a, c in coins if c in prices}


def investment(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str, range_: str = "3m") -> InvestmentOut:
    row = conn.execute(
        "SELECT a.id, a.name, a.unit, a.price_ref, a.notes, b.balance_units, b.balance, b.ledger_start, a.currency "
        "FROM accounts a JOIN v_account_balances b ON b.account_id = a.id WHERE lower(a.name) = lower(%s)",
        (account.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{account}".')
    aid, name, unit, ref, notes, units, invested, start, currency = row      # invested: in the account's currency
    units, invested = Decimal(units or 0), Decimal(invested or 0)
    range_ = range_ if range_ in RANGES else "3m"
    out = InvestmentOut(account=name, unit=unit, units=units, invested_eur=invested, range=range_, notes=notes,
                        currency=currency)
    if unit in ("EUR", "USD"):
        out.price_note = "This is a euro account; coin prices are for coin accounts."
        return out
    cid = coin_id(unit, ref)
    if not cid:
        out.price_note = f"No price source known for {unit}. Set the coin's id (price_ref) with update_account."
        return out
    try:
        price = prices_now([cid], currency).get(cid)
        history = price_history(cid, RANGES[range_], currency)
    except Exception:
        out.price_note = "The price service can't be reached right now."
        return out
    if price is None:
        out.price_note = f"The price service doesn't know '{cid}'."
        return out
    out.price_eur = price
    out.value_eur = (units * price).quantize(CENT)
    out.gain_eur = out.value_eur - invested
    if invested > 0:
        out.gain_pct = (out.gain_eur / invested * 100).quantize(Decimal("0.1"))

    # Coins and euros put in at the end of each day (rows before the opening are already in the opening).
    today = now.astimezone(tz).date()
    first = today - timedelta(days=RANGES[range_])
    moves = conn.execute(
        "SELECT occurred_at::date, sum(units), sum(amount) FROM v_movements WHERE account_id = %s "
        "AND (%s::timestamptz IS NULL OR occurred_at >= %s) GROUP BY 1 ORDER BY 1", (aid, start, start)).fetchall()
    held, put_in, i = Decimal(0), Decimal(0), 0
    series = []
    day = first
    while day <= today:
        while i < len(moves) and moves[i][0] <= day:
            held += Decimal(moves[i][1] or 0)
            put_in += Decimal(moves[i][2] or 0)
            i += 1
        p = price if day == today else history.get(day)
        if p is not None and (held or series):
            series.append(PricePoint(day=day, value_eur=(held * p).quantize(CENT), invested_eur=put_in))
        day += timedelta(days=1)
    out.series = series
    return out
