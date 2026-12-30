"""The in-chat app (MCP Apps): the tools point at the page, the page is served correctly and is self-contained.
Pure tests: no database."""

import asyncio
import re
from pathlib import Path
from datetime import date

import pytest

from app import server
from app.errors import UserError
from app.services.dashboard import period


def _tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_open_app_points_claude_at_the_page():
    meta = _tools()["open_app"].meta
    assert meta["ui"]["resourceUri"] == server.APP_URI
    assert "visibility" not in meta["ui"]          # Claude may call it


@pytest.mark.parametrize("name", ["app_dashboard", "app_transaction", "app_delete", "app_trash"])
def test_page_tools_are_for_the_page_only(name):
    ui = _tools()[name].meta["ui"]
    assert ui["resourceUri"] == server.APP_URI and ui["visibility"] == ["app"]


def test_page_is_served_as_an_mcp_app():
    contents = asyncio.run(server.mcp.read_resource(server.APP_URI))
    assert contents[0].mime_type == "text/html;profile=mcp-app"
    assert "<script>" in contents[0].content


def test_page_loads_nothing_from_the_internet():
    html = server.APP_HTML
    assert not re.search(r"""(src|href)\s*=\s*["']?https?://""", html), "external file in the page"
    assert "fetch(" not in html and "XMLHttpRequest" not in html, "the page must only talk through Claude"


def test_page_escapes_what_it_shows():
    # Every piece of user text (notes, merchants, names) goes through esc() before it becomes HTML.
    assert "const esc = " in server.APP_HTML
    for field in ("t.context", "t.original_note", "t.items_text", "t.merchant", "i.name_raw"):
        assert "${" + field + "}" not in server.APP_HTML, field
    assert "note:" not in server.APP_HTML.split("function openForm")[1].split("function renderForm")[0]  # old field gone


def test_page_saves_only_through_preview_and_a_save_tap():
    html = server.APP_HTML
    assert 'callTool("preview_transactions"' in html and 'callTool("save_draft"' in html
    assert html.index('callTool("preview_transactions"') < html.index('callTool("save_draft"')


def test_delete_in_the_app_goes_to_recently_deleted():
    html = server.APP_HTML
    assert 'callTool("app_delete", args)' in html
    delete = html.split("function bindDetail(s)")[1].split("/* account form")[0]
    assert delete.index("if (!s.confirmDelete) return") < delete.index('q("#d-yes").onclick') < delete.index('callTool("app_delete"')      # it always asks first
    menu = html.split("function renderAccounts()")[1].split("/* group form")[0]
    assert 'id="open-trash"' in menu and "openTrash(S.screen)" in menu
    screen = html.split("/* recently deleted")[1].split("/* group form")[0]
    assert "days_left" in screen and "undo: true" in screen
    assert "${v.title}" not in screen and "${v.sub}" not in screen      # user text always goes through esc()


def test_a_plan_is_filled_in_like_an_expense():
    html = server.APP_HTML
    form = html.split("function renderPlanForm(s)")[1].split("function bindPlanForm")[0]
    for here in ("pl-account", "pl-date", "pl-cat-open", "pl-title", "pl-note", "data-rep"):
        assert here in form, here
    save = html.split("function bindPlanForm(s)")[1].split("function renderPlanPay")[0]
    assert save.index("Pick a category") < save.index('callTool("save_planned_payment", args)')
    assert "${v.title}" not in form and "${v.note}" not in form           # typed text always goes through esc()


def test_the_page_and_the_server_use_the_same_own_money_tag():
    from app.services.accounts import OWN_MONEY_TAG
    html = server.APP_HTML
    assert f'const OWN_MONEY = "{OWN_MONEY_TAG}"' in html
    assert "meanings(v)" in html.split("function renderForm(s)")[1].split("function readForm")[0]


def test_home_is_short_in_the_chat():
    html = server.APP_HTML
    home = html.split("function renderHome(d)")[1].split("function renderInsights")[0]
    assert "foldRows(all)" in home and 'id="unfold"' in home and 'on("#unfold"' in html
    assert 'displayMode === "fullscreen"' in html.split("function foldRows(list)")[1].split("function renderHome")[0]


def test_period_defaults_to_this_month_and_stops_today():
    today = date(2026, 12, 19)
    assert period(None, None, today) == (date(2026, 12, 1), today)
    assert period("2026-11-01", "2027-01-31", today) == (date(2026, 11, 1), today)
    with pytest.raises(UserError):
        period("2026-12-10", "2026-12-01", today)
    with pytest.raises(UserError):
        period("1 Dec", None, today)


def test_shop_logos_are_built_into_the_page():
    # The frame can't load files, so the logos travel inside the page as data: URLs (small ones).
    html = server.APP_HTML
    assert "/*LOGOS*/{}" not in html
    for name in ("ah", "jumbo"):
        assert f'"{name}": "data:image/png;base64,' in html
    for f in (server.UI_DIR / "logos").glob("*.png"):
        assert f.stat().st_size < 20_000, f"{f.name} is too big for an icon"


def test_logo_rule_matches_category_or_place():
    assert "const LOGO_RULES" in server.APP_HTML and "logoFor(name, place)" in server.APP_HTML


def test_open_app_tells_claude_where_the_app_starts(monkeypatch):
    from app import server
    from app.config import load_settings

    monkeypatch.setattr(server, "_settings", load_settings({"MCP_TOKEN": "a" * 43}))
    out = server.open_app()
    assert out.view == "overview" and '"All accounts"' in out.message
    assert "don't see what the user does" in out.message
    assert "main everyday account, its report" in server.open_app(view="report").message
    html = (Path(server.__file__).parent / "ui" / "app.html").read_text(encoding="utf-8")
    assert 'const openMain = view === "transactions" || view === "report"' in html     # only these open the main account


def test_add_form_is_short_and_sends_products():
    html = server.APP_HTML
    form = html.split("function renderForm(s)")[1].split("function readForm")[0]
    for gone in ("f-merchant", "f-tags", "f-time", "f-more"):
        assert gone not in form, gone
    for here in ("f-account", "f-date", "f-cat-open", "f-products", "f-context"):
        assert here in form, here
    save = html.split("async function saveNew(s)")[1].split("async function commit")[0]
    assert "parseProducts(v.products)" in save and "name_raw: p.name" in save
    assert "${v.products}" not in html and "${v.context}" not in html      # typed text always goes through esc()


def test_search_filter_shows_the_type_first_then_its_categories():
    html = server.APP_HTML
    screen = html.split("function renderWhatPick(s)")[1].split("/* ask Claude")[0]
    assert "data-wp-type" in screen and "fits(c, sideOf(t))" in screen     # only categories of the chosen type
    assert '<select id="s-cat"' not in html and 'optgroup label="Type"' not in html      # the old mixed menu is gone
    search = html.split("async function runSearch()")[1].split("function bindSearch")[0]
    assert "args.category = s.category" in search and "args.type = s.type" in search     # both are sent together


def test_categories_open_from_the_accounts_menu():
    html = server.APP_HTML
    menu = html.split("function renderAccounts()")[1].split("/* group form")[0]
    assert 'id="open-cats"' in menu and "openCats(S.screen)" in menu
    screen = html.split("function renderCats(s)")[1].split("const ICON_SET")[0]
    for here in ("cat-new", "data-cat-into", "data-cat-edit", "data-cat-side"):
        assert here in screen, here
    assert "${c.name}" not in screen      # names always go through esc()
