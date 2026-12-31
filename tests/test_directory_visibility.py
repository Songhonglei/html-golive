"""Registration is not permission to advertise a site."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from golive.core import private_registration, site_access
from golive.server import admin_api, authz
from tests.test_agent_publish import run
from tests.test_private_sites import OWNER, team
from tests.test_recheck import TEAM, interrupt


def setup_directory(team, monkeypatch):
    home = team.src.parent
    monkeypatch.chdir(home)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.delenv("GOLIVE_CONFIG", raising=False)
    Path("golive.yaml").write_text(TEAM.replace("https://login.example.org", team.cfg.auth.oidc_issuer))
    Path("public.html").write_text("<title>Open handbook</title><p>Read me</p>")
    run("publish", "public.html", "--slug", "handbook", "--owner", OWNER)
    team.restart()
    return ["publish", str(team.src), "--slug", "private-ledger", "--name", "Unreleased ledger",
            "--access", "restricted", "--owner", OWNER, "--data-model", "expenses",
            "--request-id", "directory-test"]


def admin(team, suffix=""):
    code, row = admin_api.handle("GET", "/api/admin/sites" + suffix, {}, b"",
                                 authz.Identity(OWNER), team.registry, team.storage)
    assert code == 200
    return row


@pytest.mark.parametrize("window", ["before_register", "after_register", "before_write", "transaction", "activation"])
def test_directory_before_and_after_private_activation(team, monkeypatch, window):
    args = setup_directory(team, monkeypatch)
    public = team.call("/", host="pages")
    assert public.status_code == 200 and 'href="/handbook"' in public.text
    assert "Open handbook" in public.text and "1 site(s)" in public.text
    interrupt(window, args)
    site = team.registry.resolve("private-ledger")
    listing = team.call("/", host="pages")
    assert listing.content == public.content
    assert "no-store" in listing.headers["Cache-Control"]
    assert team.call("/handbook", host="pages").status_code == 200
    assert team.call("/private-ledger", host="pages").status_code == 404
    sites = team.call("/api/sites", host="admin").json()
    assert sites["total"] == 1 and sites["sites"][0]["slug"] == "handbook"
    if window == "before_register":
        assert site is None
    else:
        sid = site["site_id"]
        assert all(value not in listing.text for value in (site["name"], site["slug"], site["updated_at"], sid))
        assert team.call("/s/" + sid, host="pages").status_code == 404
        rows = {s["slug"]: s for s in admin(team)["sites"]}
        assert rows["handbook"]["access_scope"] == "public"
        assert rows["handbook"]["access_url"] == "https://pages.example.org/handbook"
        detail = admin(team, "/private-ledger")
        scope = "pending" if window == "after_register" else "restricted"
        for row in (rows["private-ledger"], detail):
            assert row["publication_pending"] and row["access_scope"] == scope
            assert "access_url" not in row
        assert detail["policy"]["visibility"] == scope
        access = json.loads(subprocess.check_output(
            [sys.executable, "-m", "golive.cli", "access", sid], timeout=20))
        assert access["publication_pending"] and access["access"]["visibility"] == scope
    status = run("status", "--request-id", args[-1], ok=window == "activation")
    result = run(*args)
    assert status["site_id"] == result["site_id"] and result == run(*args)
    assert team.call("/", host="pages").content == public.content
    detail = admin(team, "/private-ledger")
    assert not detail["publication_pending"] and detail["access_scope"] == "restricted"
    assert detail["access"]["models"] == ["expenses"]
    with sqlite3.connect("site-access/policies.db") as db:
        assert db.execute("SELECT count(*) FROM events").fetchone() == (1,)


def test_reserved_site_with_unexpected_html_stays_private(team, monkeypatch):
    args = setup_directory(team, monkeypatch)
    interrupt("after_register", args)
    site = team.registry.resolve("private-ledger")
    path = team.storage.site_path(site["site_id"])
    path.parent.mkdir(exist_ok=True)
    path.write_text("unexpected file")
    assert "private-ledger" not in team.call("/", host="pages").text
    assert team.call("/private-ledger", host="pages").status_code == 404
    assert run(*args, ok=False)["write_state"] == "unknown"
    assert path.read_text() == "unexpected file"


def test_index_filters_inactive_rows_without_requiring_a_manifest(team, monkeypatch):
    site = team.registry.create("Legacy public", "legacy")
    sid = site["site_id"]
    team.registry.create("Incomplete", "empty")
    team.storage.publish("public page", sid)
    team.restart()
    original = private_registration.reserved_ids
    calls = []

    def lookup():
        calls.append(1)
        return original()

    monkeypatch.setattr(private_registration, "reserved_ids", lookup)
    index = team.call("/", host="pages").text
    assert "Legacy public" in index and "Incomplete" not in index
    assert len(calls) == 1
    team.storage.site_path(sid).with_name(".publishing").touch()
    assert "Legacy public" not in team.call("/", host="pages").text


def test_unreadable_publication_journal_hides_directory(team, monkeypatch):
    setup_directory(team, monkeypatch)

    def unavailable():
        raise site_access.AccessUnavailable()

    monkeypatch.setattr(private_registration, "reserved_ids", unavailable)
    for path in ("/", "/handbook"):
        response = team.call(path, host="pages")
        assert response.status_code == 503 and "Open handbook" not in response.text
