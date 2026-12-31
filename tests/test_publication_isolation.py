"""Regression checks for live enrollment pauses and unverified private pages."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from golive.backends.factory import get_template_store
from golive.core import site_access
from golive.inject import template_api
from tests.test_agent_publish import run
from tests.test_directory_visibility import setup_directory
from tests.test_private_sites import grant, team, OWNER, USER
from tests.test_recheck import interrupt


PAUSE = """
import os, sys
from pathlib import Path
from golive.backends.registry.sqlite_store import SqliteRegistry
from golive.cli import main
create = SqliteRegistry.create
def pause(self, *args, **kwargs):
    create(self, *args, **kwargs)
    Path("registered").touch()
    sys.stdin.buffer.read(1)
    os._exit(87)
SqliteRegistry.create = pause
sys.exit(main(sys.argv[1:]))
"""


def test_unrelated_public_page_works_during_registration(team, monkeypatch):
    args = setup_directory(team, monkeypatch)
    index = team.call("/", host="pages").content
    book = team.registry.resolve("handbook")
    child = subprocess.Popen([sys.executable, "-c", PAUSE, *args, "--json"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        end = time.monotonic() + 15
        while not Path("registered").exists():
            assert child.poll() is None and time.monotonic() < end
            time.sleep(.02)
        assert team.call("/", host="pages").content == index
        for path in ("/handbook", "/s/" + book["site_id"]):
            response = team.call(path, host="pages")
            assert response.status_code == 200 and "Read me" in response.text
        assert team.call("/private-ledger", host="pages").status_code == 404
        assert child.poll() is None
    finally:
        out, err = child.communicate(b"x", timeout=15)
    assert (child.returncode, out, err) == (87, b"", b"")
    assert run(*args) == run("status", "--request-id", args[-1])


def test_page_read_waits_for_actual_policy_change(team, monkeypatch):
    setup_directory(team, monkeypatch)
    book = team.registry.resolve("handbook")
    saving, attempted, release = threading.Event(), threading.Event(), threading.Event()
    save, page_guard = site_access._save_policy, site_access.page_guard

    def stop_before_commit(*args):
        saving.set()
        assert release.wait(10)
        save(*args)

    def observe_lock(exclusive=False):
        if not exclusive:
            attempted.set()
        return page_guard(exclusive)

    monkeypatch.setattr(site_access, "_save_policy", stop_before_commit)
    monkeypatch.setattr(site_access, "page_guard", observe_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(grant, team, book)
        try:
            assert saving.wait(5)
            read = pool.submit(team.call, "/handbook", host="pages")
            assert attempted.wait(5)
            assert not read.done()
        finally:
            release.set()
        assert write.result()["visibility"] == "restricted"
        assert read.result().status_code == 404
    assert "handbook" not in team.call("/", host="pages").text
    grant(team, book, visibility="public", confirm_public=book["site_id"])
    assert team.call("/handbook", host="pages").status_code == 200


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_unavailable_acl_closes_public_and_private_routes(team, monkeypatch, damage):
    args = setup_directory(team, monkeypatch)
    sid = run(*args)["site_id"]
    path = Path("site-access/policies.db")
    backup = path.rename(path.with_suffix(".backup"))
    if damage == "corrupt":
        path.write_bytes(b"invalid test policy")
    try:
        for host, route in [("pages", "/"), ("pages", "/handbook"), ("team", "/private-ledger"),
                            ("team", "/api/data/" + sid + "/golive_templates")]:
            response = team.call(route, host=host)
            assert response.status_code == 503
            assert "Read me" not in response.text and "Unreleased ledger" not in response.text
    finally:
        backup.replace(path)
    assert team.call("/handbook", host="pages").status_code == 200


@pytest.mark.parametrize("window", ["after_register", "before_write"])
@pytest.mark.parametrize("matching_model", [False, True])
def test_unexpected_file_never_enables_page_or_data(team, monkeypatch, window, matching_model):
    args = setup_directory(team, monkeypatch)
    # Sign in on a different live site. The pre-ACL site cannot start login.
    run("publish", str(team.src), "--slug", "ledger", "--owner", OWNER,
        "--access", "restricted", "--data-model", "login_only")
    owner, outsider = team.login(OWNER), team.login(USER)
    index = team.call("/", host="pages").content
    interrupt(window, args)
    site = team.registry.resolve("private-ledger")
    sid = site["site_id"]
    path = team.storage.site_path(sid)
    path.parent.mkdir(exist_ok=True)
    content = "<title>Unexpected</title><p>never serve</p>"
    if matching_model:
        content = template_api.inject_into_html(content, "expenses", cfg=team.cfg)
        assert template_api.model_codes(content) == ["expenses"]
    path.write_text(content)
    assert not path.with_name(".publishing").exists()
    assert not team.storage.active(sid)
    api = "/api/data/" + sid + "/golive_templates"
    store = get_template_store()
    existing = store.create("unrelated", "keep", content={"value": 1})
    detail = api + "?id=eq." + existing["id"]
    payload = {"name": "unexpected", "model_code": "expenses", "content": {"v": 1}}
    grants = site_access.policies()
    for who in (owner, outsider, ""):
        for method, url, data in (("GET", api, None), ("POST", api, payload),
                                  ("PATCH", detail, {"name": "changed"}), ("DELETE", detail, None)):
            r = team.call(url, who, method, json=data)
            assert r.status_code in (401, 403, 404)
        for route in ("/private-ledger", "/s/" + sid):
            r = team.call(route, who)
            assert r.status_code in (302, 403, 404) and "never serve" not in r.text
    assert team.call("/", host="pages").content == index
    assert team.call("/private-ledger", host="pages").status_code == 404
    with pytest.raises((FileNotFoundError, ValueError)):
        grant(team, site, visibility="public", confirm_public=sid)
    plain = subprocess.run([sys.executable, "-m", "golive.cli", "publish", str(team.src),
                            "--update", sid, "--data-model", "expenses"], capture_output=True, timeout=20)
    assert plain.returncode != 0
    for r in (run("status", "--request-id", args[-1], ok=False), run(*args, ok=False)):
        assert r["write_state"] == "unknown"
    assert path.read_text() == content and not path.with_name(".publishing").exists()
    assert site_access.policies() == grants
    assert store.get(existing["id"]) == existing and store.count("expenses") == 0
    with sqlite3.connect("registry.db") as db:
        assert not db.execute("SELECT 1 FROM site_manifests WHERE site_id=?", (sid,)).fetchone()
    # Only the test owns this injected file. Recovery must never move it itself.
    path.rename(path.with_suffix(".evidence"))
    assert run(*args)["site_id"] == sid
    assert team.call("/private-ledger", owner).status_code == 200
    assert team.call(api, outsider).status_code == 403
    created = team.call(api, owner, "POST", json=payload)
    assert created.status_code == 201 and store.count("expenses") == 1
    assert team.call(api, owner).json()[0]["name"] == "unexpected"
    detail = api + "?id=eq." + created.json()[0]["id"]
    assert team.call(detail, owner, "PATCH", json={"name": "legitimate"}).status_code == 200
    assert team.call(api, owner).json()[0]["name"] == "legitimate"
    assert team.call(detail, owner, "DELETE").status_code == 200 and store.count("expenses") == 0
    assert store.get(existing["id"]) == existing
