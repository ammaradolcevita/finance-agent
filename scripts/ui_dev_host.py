"""Try the in-chat app on your laptop, without Claude and without touching real data.

It plays the part of Claude (the "host"): it shows app/ui/app.html in a frame, answers the page's
postMessage requests, and runs the real MCP tools from app/server.py.

Safety, in plain words:
- It uses the PRACTICE database (APP_DATABASE_URL from .env) and refuses to start if that is the
  production database from .env.prod.
- Everything runs inside ONE database transaction that is never committed: made-up demo data is added
  at start, every save from the page goes into the same transaction, and all of it is rolled back when
  you stop the script (Ctrl+C). Nothing is ever kept.
- It listens on 127.0.0.1 only (your own laptop), so no one else can open it.

Run (from finance-agent/):  uv run --env-file .env python scripts/ui_dev_host.py
Then open http://127.0.0.1:8765
"""

import asyncio
import os
import random
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import psycopg

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app import db  # noqa: E402

PORT = int(os.environ.get("PORT", "8765"))   # another free port can be given when 8765 is busy
LOCAL_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# Only the tools the app page uses; anything else is refused (least privilege, even on the laptop).
PAGE_TOOLS = {"open_app", "app_dashboard", "app_transaction", "preview_transactions", "save_draft", "update_transaction",
              "void_transaction", "add_account", "update_account", "add_category", "update_category",
              "app_work", "app_investment", "app_savings", "app_search", "list_planned_payments", "save_planned_payment",
              "mark_planned_payment_paid", "list_goals", "save_goal", "mark_goal_day", "repeat_goals",
              "list_notes", "save_note", "app_delete", "app_trash", "month_map", "close_month"}


def _host(url: str | None) -> str | None:
    m = re.search(r"@([^/:?]+)", url or "")
    return m.group(1) if m else None


def open_practice_connection() -> psycopg.Connection:
    url = os.environ.get("APP_DATABASE_URL", "")
    env_prod = REPO / ".env.prod"
    if not url:
        raise SystemExit("APP_DATABASE_URL is not set. Run with: uv run --env-file .env python scripts/ui_dev_host.py")
    if not env_prod.exists():
        raise SystemExit("No .env.prod to compare with: refusing to guess which database this is.")
    m = re.search(r"^DATABASE_URL=(.*)$", env_prod.read_text(encoding="utf-8"), re.M)
    if m and _host(m.group(1)) == _host(url):
        raise SystemExit("APP_DATABASE_URL points to PRODUCTION. The dev host only runs on the practice branch.")
    conn = psycopg.connect(url, connect_timeout=10)
    # The database ends transactions that sit idle for minutes; this host keeps one open on purpose (so it can
    # roll everything back at the end), so it switches that timer off for its own connection only.
    conn.execute("SET idle_in_transaction_session_timeout = 0")   # also opens the outer transaction
    return conn


# --- made-up demo data (all of it is rolled back at the end) -------------------------------------------

CATEGORIES = [  # name, kind, parent
    ("Groceries", "regular", None), ("Albert Heijn", "regular", "Groceries"), ("Jumbo", "regular", "Groceries"),
    ("Supermarket", "regular", "Groceries"), ("Bakery", "regular", "Groceries"),
    ("Market", "regular", "Groceries"), ("Cafes & eating out", "regular", None), ("Transport", "regular", None),
    ("Subscriptions", "regular", None), ("Clothes", "regular", None), ("Home", "regular", None),
    ("Rent", "structural", None), ("Salary", "regular", None), ("Side income", "regular", None),
    ("Loans", "excluded", None), ("Client work", "regular", None),
]


SIDE = {"Salary": "income", "Side income": "income", "Loans": "both", "Client work": "both"}


def seed_demo(conn: psycopg.Connection, now: datetime) -> None:
    from app.models import ItemIn, TransactionIn as T
    from app.services import accounts as acc
    from app.services import transactions as tx
    from app.server import settings

    tz = settings().timezone
    conn.execute("UPDATE categories SET is_active = FALSE")     # hide whatever is there (rolled back later)
    ids: dict[str, int] = {}
    for name, kind, parent in CATEGORIES:
        row = conn.execute("SELECT id FROM categories WHERE lower(name) = lower(%s)", (name,)).fetchone()
        parent_id = ids.get(parent) if parent else None
        if row:
            conn.execute("UPDATE categories SET is_active = TRUE, kind = %s, parent_id = %s, aliases = '{}', side = %s "
                         "WHERE id = %s", (kind, parent_id, SIDE.get(name, "expense"), row[0]))
            ids[name] = row[0]
        else:
            ids[name] = conn.execute("INSERT INTO categories (name, kind, parent_id, side) VALUES (%s, %s, %s, %s) "
                                     "RETURNING id", (name, kind, parent_id, SIDE.get(name, "expense"))).fetchone()[0]

    start = (now - timedelta(days=75)).date()
    # demo exchange rates for every day (rolled back too), so the demo never waits for the rate service
    for i in range(80):
        day_ = start + timedelta(days=i - 2)
        for base, quote, r in (("USD", "EUR", "0.9200"), ("EUR", "USD", "1.0870")):
            conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (%s, %s, %s, %s, 'demo') "
                         "ON CONFLICT DO NOTHING", (day_, base, quote, r))
    common = dict(opening_time=None, price_ref=None, tz=tz, now=now)
    acc.add_account(conn, name="Main Bank", description="salary arrives here, rent is paid from here", unit="EUR",
                    opening_amount_eur=D("1850"), opening_units=None, opening_date=start.isoformat(),
                    default_for="income", **common)
    acc.add_account(conn, name="Daily Card", description="everyday spending", unit="EUR",
                    opening_amount_eur=D("240"), opening_units=None, opening_date=start.isoformat(),
                    default_for="expense", **common)
    acc.update_account(conn, "Daily Card", daily_plan_eur=D("30"))
    acc.add_account(conn, name="Savings Pot", description="money put aside", unit="EUR", opening_amount_eur=D("600"),
                    opening_units=None, opening_date=start.isoformat(), default_for=None, kind="savings", **common)
    acc.add_account(conn, name="Work", description="freelance work: client payments come in here",
                    unit="USD", opening_amount_eur=D("2000"), opening_units=None, opening_date=start.isoformat(),
                    default_for=None, kind="work", **common)
    acc.add_account(conn, name="Bitcoin", description="long-term coins", unit="BTC", opening_amount_eur=D("400"),
                    opening_units=D("0.006"), opening_date=start.isoformat(), default_for=None, **common)
    acc.add_account(conn, name="Ethereum", description="long-term coins", unit="ETH", opening_amount_eur=D("250"),
                    opening_units=D("0.08"), opening_date=start.isoformat(), default_for=None, **common)

    rnd = random.Random(7)
    items: list = []
    day = start + timedelta(days=1)
    while day <= now.date():
        d = None if day == now.date() else day.isoformat()   # today: "now", so nothing lands in the future
        if day.day == 1:
            items += [T(type="expense", amount_eur=D("950"), account="Main Bank", category="Rent", date=d, merchant="Landlord"),
                      T(type="transfer", amount_eur=D("600"), account="Main Bank", to_account="Daily Card", date=d,
                        context="allowance")]
        if day.day == 15:
            items.append(T(type="transfer", amount_eur=D("500"), account="Main Bank", to_account="Daily Card", date=d))
        if day.day in (9, 24):                                    # savings: money put aside from work
            items.append(T(type="transfer", amount=D("320") if day.day == 9 else D("540"), currency="USD", account="Work",
                           to_account="Savings Pot", date=d, context="put aside"))
        if day.day in (3, 28):                                    # savings: some goes back to the card, some is topped up
            items.append(T(type="transfer", amount_eur=D("140") if day.day == 28 else D("60"),
                           account="Savings Pot" if day.day == 28 else "Daily Card",
                           to_account="Daily Card" if day.day == 28 else "Savings Pot", date=d))
        if day.day == 25:
            items.append(T(type="income", amount_eur=D("2650"), category="Salary", date=d, merchant="Employer"))
        if day.day == 5:
            items += [T(amount_eur=D("12.99"), category="Subscriptions", date=d, merchant="Music service"),
                      T(amount_eur=D("9.99"), category="Subscriptions", date=d, merchant="Cloud storage")]
        if day.day == 6:                                          # a busy Saturday-style day (for "Show all")
            items += [T(amount_eur=D("4.20"), category="Bakery", merchant="Bread & Co", date=d, context="breakfast"),
                      T(amount_eur=D("23.80"), category="Market", merchant="Saturday market", date=d),
                      T(amount_eur=D("6.50"), category="Cafes & eating out", merchant="Blue Cup Cafe", date=d),
                      T(amount_eur=D("31.45"), category="Albert Heijn", merchant="Albert Heijn", date=d),
                      T(amount_eur=D("18.00"), category="Cafes & eating out", merchant="Noodle Bar", date=d),
                      T(amount_eur=D("3.10"), category="Transport", merchant="City transit", date=d)]
        if day.day == 20 and day.month % 2 == 0:
            items.append(T(type="income", amount_eur=D("180"), category="Side income", date=d, context="design job"))
        if day < now.date() and day.weekday() < 5 and rnd.random() < .45:           # client work: payments in, some costs out
            pnl = D(rnd.choice([-1, 1, 1]) * rnd.randint(500, 9000)) / 100
            items.append(T(type="income" if pnl > 0 else "expense", amount=abs(pnl), account="Work", date=d,
                           category="Client work", context="project"))
        for _ in range(rnd.choice([0, 1, 1, 2, 2, 3])):
            cat, merchant, lo, hi, note = rnd.choice([
                ("Albert Heijn", "Albert Heijn", 6, 48, None), ("Jumbo", "Jumbo", 4, 35, None),
                ("Supermarket", "Corner Market", 3, 22, None),
                ("Bakery", "Bread & Co", 2, 9, "croissants"), ("Market", "Saturday market", 5, 25, "vegetables"),
                ("Cafes & eating out", "Blue Cup Cafe", 3, 9, "coffee"),
                ("Cafes & eating out", "Noodle Bar", 11, 28, "dinner with friends"),
                ("Transport", "City transit", 2, 18, None), ("Home", "HomeStore", 4, 35, "kitchen things"),
                ("Clothes", "Style Shop", 19, 70, None)])
            amount = D(rnd.randint(lo * 100, hi * 100)) / 100
            items.append(T(amount_eur=amount, category=cat, merchant=merchant, date=d, context=note,
                           tags=["impulse"] if rnd.random() < .08 else []))
        day += timedelta(days=1)
    items.append(T(amount_eur=D("13.07"), category="Supermarket", merchant="FreshMart", date=(now.date() - timedelta(days=1)).isoformat(),
                   source="receipt", context="weekly shop",
                   items=[ItemIn(name_raw="SALMON FILLET", name_clean="Salmon", quantity=D("1"), price_eur=D("5.99")),
                          ItemIn(name_raw="MILK 1L", name_clean="Milk", quantity=D("2"), quantity_unit="pcs", price_eur=D("2.38")),
                          ItemIn(name_raw="APPLES", name_clean="Apples", quantity=D("0.85"), quantity_unit="kg", price_eur=D("2.20")),
                          ItemIn(name_raw="DARK CHOC", name_clean="Dark chocolate", quantity=D("1"), price_eur=D("2.50"))]))
    preview = tx.preview_transactions(conn, items, tz, now)
    assert preview.status == "ready", preview.questions
    tx.save_draft(conn, preview.draft_id)
    from app.services import goals as goals_service
    from app.services import plans as plans_service
    today = now.astimezone(tz).date()
    def due(days):
        return (today + timedelta(days=days)).isoformat()
    plans_service.save_plan(conn, today, title="Music service", amount_eur=D("12.99"), due_date=due(4), repeat="monthly",
                            account="Daily Card", category="Subscriptions")
    plans_service.save_plan(conn, today, title="Phone insurance", amount_eur=D("32"), due_date=due(9), repeat="yearly",
                            account="Daily Card", category="Home")
    plans_service.save_plan(conn, today, title="Coffee machine", amount_eur=D("89"), due_date=due(52),
                            account="Daily Card", category="Home", note="the one from the shop on the corner")
    g = goals_service.save_goal(conn, tz, now, account="Daily Card", type="avoid", title="No chips", emoji="🥔").goal
    for back in (1, 2, 3, 5, 6, 8):
        if (today - timedelta(days=back)).month == today.month:
            goals_service.mark_day(conn, tz, now, g.id, (today - timedelta(days=back)).isoformat(), True)
    goals_service.save_goal(conn, tz, now, account="Daily Card", type="limit", title="Eating out", emoji="🍜",
                            category="Cafes & eating out", target_eur=D("120"))
    goals_service.save_goal(conn, tz, now, account="Work", type="profit", title="Monthly profit", target_eur=D("500"))
    from app.services import notes as notes_service
    week = today - timedelta(days=today.weekday() + 7)
    notes_service.save_note(conn, account="Daily Card", title="A busy week", date_from=week.isoformat(),
                            date_to=(week + timedelta(days=6)).isoformat(),
                            body="## Why more than usual\n- friends visited, **two dinners out**\n- new kitchen things")
    notes_service.save_note(conn, account="Bitcoin", title="About", pinned=True,
                            body="# Why it is here\nA small long-term position (demo).")
    print(f"Demo data ready: 6 accounts, {len(CATEGORIES)} categories, {len(items)} records (all temporary).")


# --- the fake host ------------------------------------------------------------------------------------

HARNESS = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Finance Agent · dev host</title>
<style>
 body{margin:0;font-family:-apple-system,system-ui,sans-serif;background:#2a2a2e;color:#ddd;display:flex;gap:18px;padding:18px;min-height:100vh;box-sizing:border-box}
 body.light{background:#e9e7e1;color:#222}
 .col{display:flex;flex-direction:column;gap:10px} .bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;font-size:13px}
 button{font:inherit;padding:6px 10px;border-radius:8px;border:1px solid #666;background:transparent;color:inherit;cursor:pointer}
 .chat{background:#1d1d20;border-radius:14px;padding:14px;width:var(--w);transition:width .2s} body.light .chat{background:#fafaf8}
 .bubble{font-size:14px;opacity:.75;margin-bottom:10px} iframe{border:0;width:100%;height:300px;display:block;border-radius:18px}
 .chat.full{position:fixed;inset:0;width:auto;border-radius:0;z-index:5;overflow:auto} .chat.full iframe{min-height:100vh}
 #log{font:12px ui-monospace,monospace;white-space:pre-wrap;max-width:420px;opacity:.85}
</style></head><body>
<div class="col">
 <div class="bar"><b>Fake Claude host</b> (demo data, nothing is kept)
  <button onclick="setW(390)">Phone</button><button onclick="setW(760)">Wide</button>
  <button onclick="toggleTheme()">Light / dark</button><button onclick="location.reload()">Reload</button></div>
 <div class="chat" id="chat" style="--w:390px"><div class="bubble">You: open my money app</div>
  <iframe id="frame" sandbox="allow-scripts allow-forms"></iframe></div>
</div>
<div id="log"><b>Messages the app sent to "Claude":</b>\n</div>
<script>
const frame = document.getElementById('frame'), chat = document.getElementById('chat');
// ?drive=1 lets a test script reach inside the frame (same origin); normal mode is isolated like in Claude.
if (new URLSearchParams(location.search).has('drive')) frame.sandbox.add('allow-same-origin');
fetch('/app.html').then(r => r.text()).then(html => { frame.srcdoc = html; });   // like Claude: the page arrives as text
let theme = 'light', mode = 'inline';
document.body.classList.add('light');
const ctx = () => ({theme, displayMode: mode, availableDisplayModes: ['inline','fullscreen'], platform: 'web', locale: 'en-GB', timeZone: 'Europe/Amsterdam'});
const send = (m) => frame.contentWindow.postMessage({jsonrpc:'2.0', ...m}, '*');
const log = (t) => document.getElementById('log').append(t + '\\n');
function setW(w){ chat.style.setProperty('--w', w + 'px'); }
function toggleTheme(){ theme = theme === 'dark' ? 'light' : 'dark'; document.body.classList.toggle('light', theme==='light');
  send({method:'ui/notifications/host-context-changed', params:{theme}}); }
async function call(name, args){ const r = await fetch('/call', {method:'POST', headers:{'content-type':'application/json', 'x-dev-host': '1'},
  body: JSON.stringify({name, arguments: args || {}})}); return r.json(); }
window.addEventListener('message', async (e) => {
  if (e.source !== frame.contentWindow) return;
  const m = e.data; if (!m || m.jsonrpc !== '2.0') return;
  if (m.method === 'ui/initialize') send({id: m.id, result: {protocolVersion: '2026-01-26', hostInfo: {name: 'dev-host', version: '1'}, hostCapabilities: {serverTools: {}}, hostContext: ctx()}});
  else if (m.method === 'ui/notifications/initialized') {
    const args = {view: 'transactions'};
    send({method: 'ui/notifications/tool-input', params: {arguments: args}});
    send({method: 'ui/notifications/tool-result', params: await call('open_app', args)});
  }
  else if (m.method === 'tools/call') { log('tools/call ' + m.params.name); send({id: m.id, result: await call(m.params.name, m.params.arguments)}); }
  else if (m.method === 'ui/notifications/size-changed') frame.style.height = Math.max(200, m.params.height) + 'px';
  else if (m.method === 'ui/request-display-mode') { mode = m.params.mode; chat.classList.toggle('full', mode === 'fullscreen');
    send({id: m.id, result: {mode}}); send({method:'ui/notifications/host-context-changed', params:{displayMode: mode}}); }
  else if (m.method === 'ui/message') { log('ui/message → ' + JSON.stringify(m.params.content)); send({id: m.id, result: {}}); }
  else if (m.id !== undefined) send({id: m.id, result: {}});
});
</script></body></html>"""


def main() -> None:
    import uvicorn
    from mcp.server.mcpserver.exceptions import ToolError
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route

    conn = open_practice_connection()

    @contextmanager
    def shared_tx(role="app"):
        with conn.transaction():          # a savepoint inside the never-committed outer transaction
            yield conn

    db.tx = shared_tx                     # every tool now uses the shared, temporary transaction
    from app import server
    from app.services import autoplan

    autoplan.AUTO_SINCE = datetime(2000, 1, 1).date()     # demo: plans record themselves from any day
    server.settings()
    seed_demo(conn, server._now())
    lock = asyncio.Lock()

    def local_only(request: Request) -> bool:
        # Blocks "DNS rebinding": a web page on another site whose name secretly points to 127.0.0.1.
        return request.headers.get("host", "") in LOCAL_HOSTS

    async def index(request: Request) -> HTMLResponse:
        return HTMLResponse(HARNESS) if local_only(request) else HTMLResponse("forbidden", status_code=403)

    async def app_page(request: Request) -> HTMLResponse:
        return HTMLResponse(server.APP_HTML) if local_only(request) else HTMLResponse("forbidden", status_code=403)

    async def call(request: Request) -> JSONResponse:
        # Other websites open in the browser can't send this custom header without the browser asking first
        # (a "preflight"), and we never answer that, so only our own page can call tools.
        if (not local_only(request) or request.headers.get("x-dev-host") != "1"
                or not request.headers.get("content-type", "").startswith("application/json")):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        body = await request.json()
        if body.get("name") not in PAGE_TOOLS:
            return JSONResponse({"error": "tool not available in the dev host"}, status_code=403)
        async with lock:
            try:
                result = await server.mcp.call_tool(body["name"], body.get("arguments") or {})
                return JSONResponse(result.model_dump(by_alias=True, exclude_none=True, mode="json"))
            except ToolError as e:
                return JSONResponse({"isError": True, "content": [{"type": "text", "text": str(e)}]})

    web = Starlette(routes=[Route("/", index), Route("/app.html", app_page), Route("/call", call, methods=["POST"])])
    print(f"Open http://127.0.0.1:{PORT}  (Ctrl+C to stop; everything is rolled back)")
    try:
        uvicorn.run(web, host="127.0.0.1", port=PORT, log_level="warning")
    finally:
        conn.rollback()
        conn.close()
        print("Rolled back. Nothing was kept.")


if __name__ == "__main__":
    main()
