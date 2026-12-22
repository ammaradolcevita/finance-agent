"""Coin accounts at live prices: coins × price, now and over time.

Prices come from CoinGecko's free public API (no key, no personal data: we only send coin names like "bitcoin").
If CoinGecko doesn't answer (it limits busy cloud servers), today's price and the daily history come from
Coinbase's public prices instead (also no key, only the coin code). Answers are kept in memory for a short time, so opening
the app doesn't call the price services every time. If nothing can be reached, everything still works: the value
just shows as unknown. Failures are logged with the reason only (never amounts or account names).
"""

import json
import logging
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import InvestmentOut, PricePoint
from app.services.notes import about_note

API = "https://api.coingecko.com/api/v3"
TIMEOUT_S = 5
NOW_TTL_S = 120
HISTORY_TTL_S = 3 * 3600
COIN_IDS = {   # common coins by code; any other coin works with its CoinGecko id as price_ref
    "BTC": "bitcoin", "ETH": "ethereum", "USDT": "tether", "BNB": "binancecoin", "SOL": "solana", "XRP": "ripple",
    "USDC": "usd-coin", "ADA": "cardano", "DOGE": "dogecoin", "TRX": "tron", "AVAX": "avalanche-2",
    "LINK": "chainlink", "DOT": "polkadot", "LTC": "litecoin", "BCH": "bitcoin-cash", "XLM": "stellar",
    "ATOM": "cosmos", "POL": "polygon-ecosystem-token", "MATIC": "matic-network", "UNI": "uniswap"}
SYMBOL_OF = {cid: code for code, cid in COIN_IDS.items()}   # for the backup price service, which uses codes
FALLBACK_SPOT = "https://api.coinbase.com/v2/prices/{symbol}-{currency}/spot"
FALLBACK_CANDLES = "https://api.exchange.coinbase.com/products/{product}/candles?granularity=86400&start={start}&end={end}"
ID_RE = re.compile(r"^[a-z0-9-]{2,60}$")
log = logging.getLogger("finance_agent")


def _why(e: Exception) -> str:
    """A short, data-free reason for the log: 'HTTP 429', 'TimeoutError'…"""
    code = getattr(e, "code", None)
    return f"HTTP {code}" if isinstance(code, int) else type(e).__name__


RANGES = {"1m": 30, "3m": 90, "1y": 365}
MAX_HISTORY_DAYS = 365          # the free CoinGecko API gives at most one year of daily prices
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
    c = currency.lower()
    try:
        data = _cached("now:" + ",".join(ids), NOW_TTL_S,
                       lambda: _get_json(f"{API}/simple/price?ids={','.join(ids)}&vs_currencies=eur,usd"))
        return {i: Decimal(str(v[c])) for i, v in dict(data).items() if isinstance(v, dict) and c in v}
    except Exception as e:
        log.warning("coin prices: CoinGecko failed (%s); trying the backup service", _why(e))
        backup = {i: p for i in ids if (p := _backup_spot(i, currency)) is not None}
        if not backup:
            raise
        return backup


def _backup_spot(cid: str, currency: str) -> Decimal | None:
    """Today's price from Coinbase's public spot price (no key). None if the coin or service isn't available."""
    symbol = SYMBOL_OF.get(cid)
    if not symbol or currency.upper() not in ("EUR", "USD"):
        return None
    try:
        data = _cached(f"spot:{symbol}:{currency.upper()}", NOW_TTL_S, lambda: _get_json(
            FALLBACK_SPOT.format(symbol=symbol, currency=currency.upper())))
        return Decimal(str(dict(data)["data"]["amount"]))
    except Exception as e:
        log.warning("coin prices: backup service failed too (%s)", _why(e))
        return None


def price_history(cid: str, days: int, currency: str = "EUR") -> dict[date, Decimal]:
    """Daily closing prices in `currency` for the last `days` days (UTC days). Backup service if CoinGecko fails."""
    c = currency.lower()
    try:
        data = _cached(f"hist:{cid}:{days}:{c}", HISTORY_TTL_S,
                       lambda: _get_json(f"{API}/coins/{cid}/market_chart?vs_currency={c}&days={days}&interval=daily"))
        out: dict[date, Decimal] = {}
        for ms, price in dict(data).get("prices", []):
            out[datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()] = Decimal(str(price))
        return out
    except Exception as e:
        log.warning("coin prices: CoinGecko history failed (%s); trying the backup service", _why(e))
        backup = _backup_history(cid, days, currency)
        if not backup:
            raise
        return backup


def _backup_history(cid: str, days: int, currency: str) -> dict[date, Decimal]:
    """Daily closing prices from Coinbase's public candles (no key), at most 300 days per request."""
    symbol = SYMBOL_OF.get(cid)
    if not symbol or currency.upper() not in ("EUR", "USD"):
        return {}
    out: dict[date, Decimal] = {}
    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    first = end - timedelta(days=days + 1)
    try:
        while end > first:
            start = max(first, end - timedelta(days=299))
            url = FALLBACK_CANDLES.format(product=f"{symbol}-{currency.upper()}", start=f"{start:%Y-%m-%dT%H:%M:%SZ}",
                                          end=f"{end:%Y-%m-%dT%H:%M:%SZ}")
            rows = _cached("candles:" + url, HISTORY_TTL_S, lambda: _get_json(url))
            for row in list(rows):                 # [time, low, high, open, close, volume]
                out[datetime.fromtimestamp(row[0], tz=timezone.utc).date()] = Decimal(str(row[4]))
            end = start
    except Exception as e:
        log.warning("coin prices: backup history failed too (%s)", _why(e))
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


def chart_period(range_: str, date_from: str | None, date_to: str | None, today: date,
                 first_move: date) -> tuple[date, date]:
    """The days the chart covers: 1m / 3m / 1y back from today, "all" = from the first purchase, or "custom"
    (date_from–date_to, YYYY-MM-DD; the end never goes past today)."""
    if range_ == "all":
        return min(first_move, today), today
    if range_ == "custom":
        try:
            first = date.fromisoformat(date_from) if date_from else first_move
            last = min(date.fromisoformat(date_to), today) if date_to else today
        except ValueError as e:
            raise UserError("invalid_date", "Dates must be YYYY-MM-DD.") from e
        if first > last:
            raise UserError("invalid_period", "The start date is after the end date.")
        return first, last
    return today - timedelta(days=RANGES.get(range_, 90)), today


def investment(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str, range_: str = "all",
               date_from: str | None = None, date_to: str | None = None) -> InvestmentOut:
    row = conn.execute(
        "SELECT a.id, a.name, a.unit, a.price_ref, b.balance_units, b.balance, b.ledger_start, a.currency "
        "FROM accounts a JOIN v_account_balances b ON b.account_id = a.id WHERE lower(a.name) = lower(%s)",
        (account.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{account}".')
    aid, name, unit, ref, units, invested, start, currency = row      # invested: in the account's currency
    about = about_note(conn, aid)                                      # the one "About" text: the pinned note
    notes = about[1] if about else None
    units, invested = Decimal(units or 0), Decimal(invested or 0)
    range_ = range_ if range_ in (*RANGES, "all", "custom") else "all"
    out = InvestmentOut(account=name, unit=unit, units=units, invested_eur=invested, range=range_, about=notes,
                        currency=currency)
    # Every purchase and sale of this account, from the very first (not limited to the period picked elsewhere).
    from app.services.dashboard import _rows                     # here, not at the top: dashboard imports coins
    out.trades, _ = _rows(conn, date(2000, 1, 1), now.astimezone(tz).date(), aid, 500)
    if unit in ("EUR", "USD"):
        out.price_note = "This is a money account; coin prices are for coin accounts."
        return out
    cid = coin_id(unit, ref)
    if not cid:
        out.price_note = f"No price source known for {unit}. Set the coin's id (price_ref) with update_account."
        return out
    try:
        price = prices_now([cid], currency).get(cid)
    except Exception:
        out.price_note = "The price service can't be reached right now. Coins and purchases are shown below."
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
    moves = conn.execute(
        "SELECT occurred_at::date, sum(units), sum(amount) FROM v_movements WHERE account_id = %s "
        "AND (%s::timestamptz IS NULL OR occurred_at >= %s) GROUP BY 1 ORDER BY 1", (aid, start, start)).fetchall()
    first, last = chart_period(range_, date_from, date_to, today, moves[0][0] if moves else today)
    out.chart_from, out.chart_to = first, last
    days_back = (today - first).days + 1
    if days_back > MAX_HISTORY_DAYS:
        out.price_note = f"The free price service only has the last {MAX_HISTORY_DAYS} days; older days aren't drawn."
    try:
        history = price_history(cid, min(days_back, MAX_HISTORY_DAYS), currency)
    except Exception as e:
        log.warning("coin prices: history failed (%s)", _why(e))
        history = {}
        out.price_note = "Today's value is shown; the price history can't be loaded right now, so the chart is short."
    held, put_in, i = Decimal(0), Decimal(0), 0
    series = []
    day = first
    while day <= last:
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
