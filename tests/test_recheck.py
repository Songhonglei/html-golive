"""Independent CLI processes for receipt recovery and private setup diagnostics."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from tests.test_agent_publish import project, run
from tests.test_private_sites import team


# Inject only in a disposable child. No product flags for simulating crashes.
CRASH = """
import os, sys
from pathlib import Path
from golive import cli
from golive.core import agent
from golive.backends.registry.sqlite_manifest import SqliteManifests
window = sys.argv[1]
def stop(*args, **kwargs):
    os._exit(87)
if window in ('before_register', 'after_register'):
    from golive.backends.registry.sqlite_store import SqliteRegistry
    create = SqliteRegistry.create
    def interrupted(*args, **kwargs):
        if window == 'after_register':
            create(*args, **kwargs)
        stop()
    SqliteRegistry.create = interrupted
elif window == 'after_acl':
    from golive.core import site_access
    save = site_access.save
    def interrupted(*args, **kwargs):
        save(*args, **kwargs)
        stop()
    site_access.save = interrupted
elif window == 'before_write':
    agent.write = stop
elif window in ('before_marker', 'before_page', 'after_page'):
    from golive.backends.storage.local import LocalStorage
    replace = LocalStorage._replace
    def interrupted(*args, **kwargs):
        if window == 'after_page':
            replace(*args, **kwargs)
        stop()
    if window == 'before_marker':
        LocalStorage._commit = stop
    else:
        LocalStorage._replace = interrupted
elif window == 'transaction':
    SqliteManifests.put_manifest = stop
elif window == 'activation':
    unlink = Path.unlink
    def interrupted(path, *args, **kwargs):
        if path.name == '.publishing':
            stop()
        return unlink(path, *args, **kwargs)
    Path.unlink = interrupted
elif window == 'stdout':
    agent.emit = stop
sys.exit(cli.main(sys.argv[2:]))
"""


def interrupt(window, args):
    proc = subprocess.run([sys.executable, "-c", CRASH, window, *args, "--json"],
                          capture_output=True, timeout=25)
    assert (proc.returncode, proc.stdout, proc.stderr) == (87, b"", b"")


@pytest.mark.parametrize("window", ["transaction", "activation", "stdout"])
def test_receipt_after_silent_exit(project, window):
    previous = run("publish", "index.html", "--slug", "report", "--data-model", "notes")
    sid = previous["site_id"]
    home = project / "home"
    record = run("data", "create", "--model-code", "notes", "--name", "original")
    page = home / "sites" / sid / "index.html"
    Path("index.html").write_text("<p>second</p>")
    args = ["publish", "index.html", "--update", "report", "--request-id", window,
            "--data-model", "notes"]
    interrupt(window, args)
    status = run("status", "--request-id", window, ok=window != "transaction")
    assert status["request_id"] == window
    if window == "transaction":
        assert status["write_state"] == "not_committed"
        assert hashlib.sha256(page.read_bytes()).hexdigest() == previous["artifact_sha256"]
    else:
        assert status["write_state"] == "committed"
    result = run(*args)
    assert result["operation_id"] == status["operation_id"]
    assert result == run(*args) == run("status", "--request-id", window)
    assert result == run("status", result["operation_id"])
    assert result["access_url"].endswith("/report")
    assert result["artifact_sha256"] == hashlib.sha256(page.read_bytes()).hexdigest()
    assert "second" in page.read_text() and not page.with_name(".publishing").exists()
    assert len(list((home / "backups" / sid).glob("*.html"))) == 1
    with sqlite3.connect(home / "registry.db") as db:
        assert db.execute("SELECT count(*) FROM publication_operations").fetchone()[0] == 2
        assert db.execute("SELECT published_at FROM site_manifests WHERE site_id=?",
                          (sid,)).fetchone()[0] == result["published_at"]
    with sqlite3.connect(home / "data.db") as db:
        assert db.execute("SELECT id,name FROM golive_templates").fetchall() == [(record["id"], "original")]


def test_key_reuse_concurrency_and_conflicts(project):
    args = ["publish", "index.html", "--slug", "report", "--request-id", "create-1"]
    assert run(*args, "--dry-run")["ok"] and not (project/"home").exists()
    jobs = [subprocess.Popen([sys.executable, "-m", "golive.cli", *args, "--json"],
                             stdout=subprocess.PIPE) for _ in range(3)]
    results = [json.loads(p.communicate(timeout=30)[0]) for p in jobs]
    assert results[0]["ok"] and results.count(results[0]) == 3
    assert run(*args, "--style", "minimal", ok=False)["code"] == "request_conflict"
    Path("index.html").write_text("<p>different</p>")
    assert run(*args, ok=False)["code"] == "request_conflict"
    assert run("status", "--request-id", "create-1") == results[0]
    assert run("status", "--request-id", "../invalid", ok=False)["code"] == "invalid_request_id"


def test_linked_request_survives_sync_and_later_publications(project):
    run("publish", "index.html", "--slug", "report")
    run("link", "report")
    args = ["publish", "index.html", "--linked", "--request-id", "linked-1"]
    first = run(*args)
    assert run(*args) == first
    second = run(*args[:-1], "linked-2")
    assert first["baseline"] != second["baseline"]
    assert run(*args) == first
    assert json.loads(Path(".golive.json").read_text())["baseline"] == second["baseline"]
    assert run(*args[:2], "--slug", "other", "--request-id", "linked-1",
               ok=False)["code"] == "request_conflict"


def test_no_activation_when_proof_does_not_match(project):
    sid = run("publish", "index.html", "--slug", "report")["site_id"]
    Path("index.html").write_text("<p>second</p>")
    args = ["publish", "index.html", "--update", sid, "--request-id", "lost"]
    interrupt("activation", args)
    page = project/"home/sites"/sid/"index.html"
    page.write_text("unverified")
    for row in [run("status", "--request-id", "lost", ok=False), run(*args, ok=False)]:
        assert row["write_state"] == "unknown" and page.with_name(".publishing").exists()
    assert len(list((project/"home/backups"/sid).glob("*.html"))) == 1


def test_missing_rollback_proof_keeps_marker(project):
    sid = run("publish", "index.html", "--slug", "report")["site_id"]
    Path("index.html").write_text("<p>second</p>")
    args = ["publish", "index.html", "--update", sid, "--request-id", "incomplete"]
    interrupt("transaction", args)
    snapshot, = (project/"home/backups"/sid).glob("*.html")
    snapshot.write_text("not the original")
    for result in [run("status", "--request-id", "incomplete", ok=False), run(*args, ok=False)]:
        assert result["write_state"] == "unknown"
    assert (project/"home/sites"/sid/".publishing").exists()


TEAM = """server:
  public_base: https://pages.example.org
  private_base: https://team.example.org
  admin_base: https://admin.example.org
auth:
  provider: oidc
  oidc:
    issuer: https://login.example.org
    client_id: test
    redirect_uri: https://admin.example.org/auth/callback
"""


@pytest.mark.parametrize("case,code", [
    ("oidc", "verified_oidc_required"), ("supabase", "data_proxy_required"),
    ("s3", "local_storage_required"), ("model", "model_conflict"), ("policy", "access_unavailable"),
])
def test_private_setup_consistency(project, case, code):
    cfg = Path("golive.yaml")
    cfg.write_text(TEAM)
    if case == "oidc":
        cfg.write_text(TEAM.replace("provider: oidc", "provider: none"))
    if case == "s3":
        cfg.write_text(TEAM+"storage:\n  backend: s3\n")
    if case == "supabase":
        cfg.write_text(TEAM+"data:\n  backend: supabase\n")
    if case == "model":
        run("publish", "index.html", "--slug", "other", "--data-model", "shared")
    home = project / "home"
    home.mkdir(exist_ok=True)
    if case == "policy":
        (home/".protected").touch()
    args = ["publish", "index.html", "--slug", "ledger", "--access", "restricted",
            "--owner", "owner@example.org", "--data-model", "shared"]
    pre = run(*args, "--dry-run", ok=False)
    failed = run(*args, ok=False)
    for result in (pre, failed, run("status", failed["operation_id"], ok=False)):
        assert result["code"] == code and result["stage"] and result["next_step"]
        assert "owner@example.org" not in json.dumps(result)
    assert pre["next_step"] == failed["next_step"] and pre["stage"] == failed["stage"]
    with sqlite3.connect(home/"registry.db") as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='sites'").fetchone():
            assert not db.execute("SELECT 1 FROM sites WHERE slug='ledger'").fetchone()
    cfg.write_text(TEAM)
    (home/".protected").unlink(missing_ok=True)
    args[-1] = "unused"
    assert run(*args)["access_scope"] == "restricted"


@pytest.mark.parametrize("role", ["owner", "viewer"])
@pytest.mark.parametrize("lang", ["zh-CN", "en-US"])
def test_site_widths(team, monkeypatch, role, lang):
    channel = os.environ.get("GOLIVE_TEST_BROWSER_CHANNEL")
    if not channel:
        pytest.skip("enable Chrome or Chromium for responsive site checks")
    import ssl
    import threading
    from playwright.sync_api import expect, sync_playwright
    from golive import config
    from golive.backends.registry.group_store import get_group_store
    from golive.server.app import make_server
    from tests.test_private_sites import create, OWNER, USER
    from tests.test_sso_e2e import free_port

    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    port = free_port()
    for field, name in [("public_base", "pages"), ("private_base", "team"), ("admin_base", "admin")]:
        setattr(team.cfg.server, field, f"https://{name}.localhost:{port}")
    team.cfg.auth.oidc_redirect_uri = team.cfg.server.admin_base + "/auth/callback"
    site = create(team, "notes")
    team.registry.update(site["site_id"], name="季度费用台账（核对）QuarterlyExpenses" * 5)
    group = get_group_store()
    gid = group.change("create", OWNER, value="Readers")["group_id"]
    group.change("grant", OWNER, group_id=gid, site_id=site["site_id"], role="viewer")
    group.change("member.add", OWNER, group_id=gid, value=USER)
    team.idp.user["email"] = OWNER if role == "owner" else USER
    cert, key = team.src.parent/"cert.pem", team.src.parent/"key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(key),
                    "-out", str(cert), "-days", "1", "-nodes", "-subj", "/CN=localhost"],
                   check=True, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    team.server = make_server("127.0.0.1", port)
    team.server.socket = context.wrap_socket(team.server.socket, server_side=True)
    threading.Thread(target=team.server.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel, headless=True)
        page = browser.new_page(ignore_https_errors=True, locale=lang)
        page.set_default_timeout(5000)
        page.goto(team.cfg.server.admin_base + "/admin", wait_until="networkidle")
        rows = page.locator("#site-rows")
        table = page.locator("#view-sites .table-scroll")
        button = rows.locator("button")
        widths = (768, 375, 760, 761, 820, 1024, 1200)

        def check_width(width, state):
            page.set_viewport_size({"width": width, "height": 880})
            table.evaluate("e => {e.scrollLeft=0}")
            sizes = table.evaluate("e=>[e.clientWidth,e.scrollWidth,e.scrollLeft]")
            print("layout", role, lang, state, width, *sizes)
            assert sizes[0] == sizes[1] and sizes[2] == 0

        for width in widths:
            check_width(width, "list")
            expect(rows.locator(".scope")).to_be_visible()
            expect(button).to_be_in_viewport(ratio=1)
            if width == 768:
                button.focus()
                page.keyboard.press("Enter")
            else:
                button.click()
            expect(page.locator("#drawer.open")).to_be_visible()
            page.locator("#drawer-close").click()
        page.locator("#site-q").fill("none-matching")
        page.locator("#site-search").click()
        expect(rows.locator(".empty")).to_be_visible()
        for width in widths:
            check_width(width, "empty")
        page.route("**/api/admin/sites?*", lambda r: r.fulfill(status=503, json={}))
        with page.expect_response(lambda r: r.status == 503):
            page.locator("#site-clear").click()
        expect(rows.locator(".empty")).to_contain_text(
            "站点加载失败" if lang == "zh-CN" else "Could not load sites")
        for width in widths:
            check_width(width, "error")
        browser.close()
