"""The two plugs of the module: its tool and its part of the page. server.py uses only these."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from app import db
from app.month_map import service
from app.month_map.models import MonthMapOut

UI = Path(__file__).parent / "ui"


def into_page(html: str) -> str:
    """Puts the module's style and script into the page (it can't load files from anywhere)."""
    read = lambda name: (UI / name).read_text(encoding="utf-8")  # noqa: E731
    return html.replace("/*MODULES_CSS*/", read("map.css")).replace("/*MODULES_JS*/", read("draw.js") + read("map.js"))


def register(mcp: Any, logged_tool: Callable, settings: Callable, now: Callable[[], datetime], before: Callable[[], None]) -> None:
    @mcp.tool(annotations=ToolAnnotations(title="Month map", read_only_hint=True))
    @logged_tool
    def month_map(month: str | None = None) -> MonthMapOut:
        """The map of one month (YYYY-MM, default this month) of the everyday account, as the user sees it in the app. The
        balance at the start of the month / its days = money for each day. What a day doesn't spend stays as the buffer; a
        day that spends more is covered by the earliest days that kept money, else it is a hole that the next quiet days
        fill. When the balance changes for another reason (income, rent, a transfer), the money outside the buffer is
        shared again over the days left. Use it for "how much can I spend today", "how is my month going", "what is my buffer"."""
        before()
        with db.tx() as conn:
            return service.load(conn, settings().timezone, now(), month)
