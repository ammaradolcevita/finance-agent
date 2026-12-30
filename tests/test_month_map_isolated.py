"""The month map is a lamp, not a wall: these tests keep it easy to remove.
PLUGS is the removal list: delete app/month_map/, tests/test_*month_map*.py and the lines that name it in these files."""

import re
from pathlib import Path

from app import server

REPO = Path(__file__).resolve().parent.parent
PLUGS = {"app/server.py", "app/guide.py", "app/ui/app.html", "scripts/ui_dev_host.py", "tests/test_get_context.py"}
MAY_USE = {"app.db", "app.errors", "app.services.accounts", "app.services.plans", "app.month_map"}
CLOSING_MAY_USE = {"app.models", "app.services.audit", "app.services.transactions"}      # only closing.py saves something


def test_the_rest_of_the_app_does_not_know_it():
    named = {str(p.relative_to(REPO)) for folder in ("app", "scripts", "tests", "migrations") for p in (REPO / folder).rglob("*")
             if p.suffix in {".py", ".html", ".js", ".sql"} and "month_map" not in str(p.relative_to(REPO))
             and re.search(r"month_map|MonthMap", p.read_text(encoding="utf-8"))}
    assert named == PLUGS
    assert len(re.findall("month_map", (REPO / "app/ui/app.html").read_text(encoding="utf-8"))) == 1      # one comment


def test_it_uses_only_a_few_parts_of_the_app_and_has_no_writing_sql():
    for p in (REPO / "app/month_map").glob("*.py"):
        code = p.read_text(encoding="utf-8")
        used = {m for a, b in re.findall(r"^from (app[\w.]*) import (\w+)", code, re.M) for m in [f"app.{b}" if a == "app" else a]}
        allowed = MAY_USE | (CLOSING_MAY_USE if p.name == "closing.py" else set())
        assert all(any(m == ok or m.startswith(ok + ".") for ok in allowed) for m in used), (p.name, used)
        assert not re.search(r"\b(INSERT|DELETE|CREATE|ALTER)\b|(?<!FOR )\bUPDATE\b", code), p.name       # FOR UPDATE = a lock


def test_the_page_works_with_and_without_it():
    plain = (REPO / "app/ui/app.html").read_text(encoding="utf-8")
    assert plain.count("/*MODULES_JS*/") == plain.count("/*MODULES_CSS*/") == 1
    assert "drawMonthMap" not in plain and "drawMonthMap" in server.APP_HTML
    assert "/*MODULES_JS*/" not in server.APP_HTML


def test_the_picture_is_apart_from_the_behaviour():
    ui = REPO / "app/month_map/ui"
    draw, behave = (ui / "draw.js").read_text(encoding="utf-8"), (ui / "map.js").read_text(encoding="utf-8")
    assert "callTool" not in draw and "S." not in draw                    # another design = only draw.js
    assert "esc(picked ? about(m, picked)" in behave                      # titles the user typed go through esc()
