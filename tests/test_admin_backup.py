"""Backups: the password never goes on the command line, versions are read right. No database needed."""

import pytest

from app import admin

# key=value form of a (made-up) connection string; the URL form would trip the privacy guard on purpose
FAKE_URL = "host=ep-example.eu-central-1.aws.neon.tech user=owner_user password=s3cret-pass dbname=neondb sslmode=require"


def test_pg_env_moves_the_password_into_the_environment():
    env = admin._pg_env(FAKE_URL)
    assert env["PGPASSWORD"] == "s3cret-pass"
    assert env["PGUSER"] == "owner_user"
    assert env["PGHOST"] == "ep-example.eu-central-1.aws.neon.tech"
    assert env["PGDATABASE"] == "neondb"
    assert env["PGSSLMODE"] == "require"


@pytest.mark.parametrize("line, major", [
    ("pg_dump (PostgreSQL) 18.1", 18),
    ("pg_dump (PostgreSQL) 18.1 (Homebrew)", 18),
    ("pg_restore (PostgreSQL) 17.6", 17),
])
def test_major_version(line, major):
    assert admin._major_version(line) == major


def test_backup_goes_outside_the_repo():
    assert admin.REPO not in admin.BACKUP_DIR.parents
    assert admin.BACKUP_DIR.parts[-3:] == ("private-data", "backups", "db")


def test_label_follows_the_env_file(monkeypatch):
    monkeypatch.setattr(admin, "ENV_FILE", admin.REPO / ".env.prod")
    assert admin.backup_label() == "production"
    monkeypatch.setattr(admin, "ENV_FILE", admin.REPO / ".env")
    assert admin.backup_label() == "practice"
