"""0.10.0 external acceptance regressions, run from source and the wheel."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import threading
import urllib.request

import pytest

from tests.test_agent_publish import project, run
from tests.test_private_sites import team, create, grant, OWNER, USER


def command(*args):
    return subprocess.run([sys.executable, "-m", "golive.cli", *args], timeout=25,
                          text=True, capture_output=True)


def test_effective_access_and_readonly_detail(team, monkeypatch):
    from golive import config
    from golive.backends.registry.group_store import get_group_store
    from golive.backends.registry.sqlite_manifest import get_manifests
    from golive.server import admin_api, authz
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    site = create(team, "notes")
    sid = site["site_id"]
    group = get_group_store()
    gid = group.change("create", OWNER, value="Readers")["group_id"]
    group.change("grant", OWNER, group_id=gid, site_id=sid, role="viewer")
    group.change("member.add", OWNER, group_id=gid, value=USER)

    def get(email, suffix):
        return admin_api.handle("GET", "/api/admin/sites" + suffix, {}, b"",
                                authz.Identity(email), team.registry, team.storage)

    get_manifests().set_policy(sid, visibility="authenticated")
    for scope in ["restricted", "authenticated", "public"]:
        grant(team, site, visibility=scope, members={"private@example.org": "view"}, confirm_public=sid)
        for email in [USER, OWNER]:
            code, row = get(email, "/ledger")
            assert code == 200 and row["access_scope"] == row["policy"]["visibility"] == scope
            assert get(email, "")[1]["sites"][0]["access_scope"] == scope
            if email == USER:
                assert "access" not in row and "access_groups" not in row
                assert "private@example.org" not in json.dumps(row)
    grant(team, site)
    (team.src.parent / "site-access/policies.db").unlink()
    for suffix in ["", "/ledger"]:
        assert get(USER, suffix)[0] == 503


def test_receipt_port_order(project):
    from tests.test_sso_e2e import free_port
    home = project / "home"
    home.mkdir()
    cfg = home / "golive.yaml"
    port = free_port()
    cfg.write_text("server:\n  port: 24815\n")
    assert "localhost:24815/" in command("publish", "index.html", "--slug", "plain").stdout
    assert run("publish", "index.html", "--slug", "report")["access_url"].endswith(":24815/report")
    assert command("serve", "start", "--host", "127.0.0.1", "--port", str(port)).returncode == 0
    try:
        assert f"localhost:{port}/plain" in command("publish", "index.html", "--update", "plain").stdout
        linked = run("link", "report")
        updated = run("publish", "index.html", "--linked")
        for row in [linked, updated, run("diff", "index.html"), run("status", updated["operation_id"])]:
            assert row["access_url"] == f"http://localhost:{port}/report"
            assert row["management_url"] == f"http://localhost:{port}/admin"
        with urllib.request.urlopen(updated["access_url"], timeout=4) as r:
            assert b"first" in r.read()
        with urllib.request.urlopen(updated["management_url"], timeout=4) as r:
            assert r.status == 200
        assert run("publish", "index.html", "--update", "report", "--port", "24816")[
            "access_url"].endswith(":24816/report")
    finally:
        assert command("serve", "stop").returncode == 0


def test_policy_failure_before_write(project):
    sid = run("publish", "index.html", "--slug", "report")["site_id"]
    (project / "home/.protected").touch()
    args = ["publish", "index.html", "--update", "report"]
    pre = run(*args, "--dry-run", ok=False)
    fail = run(*args, ok=False)
    assert pre["code"] == fail["code"] == "access_unavailable"
    assert fail["write_state"] == "not_committed" and fail["site_id"] == sid
    assert fail["stage"] == "access" and "restore" in fail["next_step"].lower()
    (project / "home/.protected").unlink()
    assert run("status", fail["operation_id"], ok=False) == fail


def test_manifest_failure_has_proof(project):
    first = run("publish", "index.html", "--slug", "report")
    reg = project / "home/registry.db"
    with sqlite3.connect(reg) as conn:
        conn.execute("CREATE TRIGGER reject BEFORE INSERT ON site_manifests "
                     "BEGIN SELECT RAISE(ABORT,'private diagnostic'); END")
    Path("index.html").write_text("<p>second</p>")
    fail = run("publish", "index.html", "--update", "report", ok=False)
    assert fail["code"] == "manifest_failed" and fail["stage"] == "manifest"
    assert fail["write_state"] == "not_committed" and fail["baseline"] == first["baseline"]
    assert "private diagnostic" not in json.dumps(fail)
    with sqlite3.connect(reg) as conn:
        conn.execute("DROP TRIGGER reject")
    assert run("status", fail["operation_id"], ok=False) == fail
    assert (project / "home/sites" / first["site_id"] / "index.html").read_text() == "<p>first</p>"


@pytest.mark.parametrize("backend,env", [("postgres", "GOLIVE_PG_DSN"), ("mysql", "GOLIVE_MYSQL_DSN")])
def test_connection_probe_failure(project, monkeypatch, backend, env):
    pytest.importorskip("psycopg" if backend == "postgres" else "pymysql")
    Path("golive.yaml").write_text("data:\n  backend: " + backend + "\n")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        port = listener.getsockname()[1]
        seen = threading.Event()

        def accept():
            with listener.accept()[0]:
                seen.set()

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        monkeypatch.setenv(env, f"{backend}://fixture:fixture-secret@127.0.0.1:{port}/fixture")
        result = run("publish", "index.html", "--data-model", "notes", "--dry-run", ok=False)
        thread.join(6)
    assert seen.is_set() and "fixture-secret" not in json.dumps(result)
    assert result["checks"]["connection"] == "failed"
    assert result["checks"]["write"] == "not_tested"


def test_explicit_skill_status(project):
    assert command("skill", "install", "--target", ".codex/skills").returncode == 0
    old = project / "other/html-golive"
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("---\nname: html-golive\nversion: 0.9.8\n---\n")
    result = command("skill", "status", "--target", str(old.parent))
    assert "0.9.8" in result.stdout and str(old) in result.stdout
    assert str(project / ".codex/skills") not in result.stdout
    assert "--target " + str(old.parent) in result.stdout
    missing = command("skill", "status", "--target", "absent")
    assert str(project / ".codex/skills") not in missing.stdout and not Path("absent").exists()


def test_scan_summary_in_all_channels(project, monkeypatch):
    from golive import config
    from golive.core import paths
    from golive.backends.factory import get_registry, get_storage
    from golive.server import admin_api, authz, editor_api
    from golive.core.content_revision import content_revision
    monkeypatch.setattr(config, "_current", config.Config())
    paths.reset_cache()
    try:
        html = "<p>手机号</p>"
        Path("index.html").write_text(html)
        pre = run("publish", "index.html", "--dry-run")
        item = run("publish", "index.html", "--slug", "form")
        test = admin_api.handle("POST", "/api/admin/security/test", {}, json.dumps(
            {"text": html}).encode(), authz.Identity("boss@example.org", is_superadmin=True),
            None, None)[1]
        reg, store = get_registry(), get_storage()
        site = reg.get(item["site_id"])
        rc, saved = editor_api.save_content(site, html, "owner@example.org", reg, store,
                                           expected_revision=content_revision(store.read(site["site_id"])))
        assert rc == 200
        for row in [pre, test, item, run("status", item["operation_id"]), saved]:
            assert row["warnings"] == 1 and row["warning_categories"] == ["personal_info"]
            assert "手机号" not in json.dumps(row["warning_categories"], ensure_ascii=False)
    finally:
        paths.reset_cache()


def test_failed_restore_keeps_uncertain_write_closed(project, capsys, monkeypatch):
    from golive import cli
    from golive.backends.storage.local import LocalStorage
    from golive.core import paths
    from golive.backends.registry.sqlite_manifest import get_manifests

    first = run("publish", "index.html", "--slug", "report")
    page = project / "home/sites" / first["site_id"] / "index.html"
    paths.reset_cache()
    try:
        replace = LocalStorage._replace

        def no_restore(self, html, sid, backup):
            if html == "<p>first</p>":
                raise OSError("restore unavailable")
            return replace(self, html, sid, backup)

        def fail(*args, **kwargs):
            raise OSError("manifest unavailable")

        monkeypatch.setattr(LocalStorage, "_replace", no_restore)
        monkeypatch.setattr(get_manifests(), "put_manifest", fail)
        Path("index.html").write_text("<p>second</p>")
        assert cli.main(["publish", "index.html", "--update", "report", "--json"]) == 1
        lost = json.loads(capsys.readouterr().out)
        pending = run("status", lost["operation_id"], ok=False)
        assert lost["write_state"] == pending["write_state"] == "unknown"
        assert pending["previous_sha256"] == first["artifact_sha256"]
        assert pending["proposed_sha256"] != pending["previous_sha256"]
        assert "backup" in pending["next_step"] and page.with_name(".publishing").exists()
        assert "golive status" not in pending["next_step"]
        with pytest.raises(FileNotFoundError):
            LocalStorage().read(first["site_id"])
    finally:
        paths.reset_cache()


def test_import_reports_unresolved_groups(team, monkeypatch, capsys, tmp_path):
    from golive import cli, config
    from golive.core import paths
    from golive.core.portability import export_archive
    from golive.backends.registry.group_store import get_group_store
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    site = create(team, "group_test")
    gid = get_group_store().change("create", OWNER, value="Readers")["group_id"]
    grant(team, site, groups={gid: "view"})
    archive = str(tmp_path / "backup.tgz")
    export_archive(archive)
    monkeypatch.setenv("GOLIVE_HOME", str(tmp_path / "restored"))
    paths.reset_cache()
    capsys.readouterr()
    assert cli.main(["import", archive, "--yes", "--json"]) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["code"] == "missing_access_group" and "group" in error["error"]
    assert gid not in str(error)


def test_no_dsn_is_not_a_failed_connection(project, monkeypatch):
    monkeypatch.delenv("GOLIVE_PG_DSN", raising=False)
    Path("golive.yaml").write_text("data:\n  backend: postgres\n")
    fail = run("publish", "index.html", "--data-model", "notes", "--dry-run", ok=False)
    assert fail["checks"]["connection"] == "not_configured"


def test_mobile_sites_and_saved_warning(project, monkeypatch):
    channel = os.environ.get("GOLIVE_TEST_BROWSER_CHANNEL")
    if not channel:
        pytest.skip("set GOLIVE_TEST_BROWSER_CHANNEL for browser checks")
    from playwright.sync_api import expect, sync_playwright
    import secrets
    from golive import config
    from golive.core import paths
    from golive.server.app import make_server
    paths.reset_cache()
    cfg = config.Config()
    cfg.editor.token = secrets.token_urlsafe()
    monkeypatch.setattr(config, "_current", cfg)
    Path("index.html").write_text('<html lang="zh"><body><p>手机号</p></body></html>')
    assert command("publish", "index.html", "--name", "费用登记" * 10, "--slug", "form",
                   "--enable-editor").returncode == 0
    server = make_server("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:" + str(server.server_port)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=channel, headless=True)
            page = browser.new_page(viewport={"width": 375, "height": 812}, locale="zh-CN")
            page.set_default_timeout(5000)
            page.goto(url + "/admin")
            rows = page.locator("#site-rows")
            table = page.locator("#view-sites .table-scroll")
            fits = "e => e.scrollWidth <= e.clientWidth"
            expect(rows.locator(".scope")).to_have_text("公开")
            assert table.evaluate(fits)
            expect(rows.locator("button")).to_be_in_viewport()
            rows.locator("strong").click()
            expect(page.locator("#d-manifest")).to_contain_text("公开")
            page.locator("#drawer-close").click()
            page.locator("#site-q").fill("missing")
            page.locator("#site-search").click()
            expect(rows.locator(".empty")).to_be_visible()
            assert table.evaluate(fits)
            page.route("**/api/admin/sites?*", lambda r: r.fulfill(status=503, json={}))
            with page.expect_response(lambda r: r.status == 503):
                page.locator("#site-clear").click()
            expect(rows.locator(".empty")).to_be_visible()
            assert table.evaluate(fits)
            page.evaluate("v=>sessionStorage.setItem('__golive_editor_token__',v)", cfg.editor.token)
            page.goto(url + "/form?edit=1")
            with page.expect_response(lambda r: r.request.method == "PUT") as reply:
                page.locator("#__golive_editor_save__").click()
            assert reply.value.status == 200 and reply.value.json()["warnings"] == 1
            expect(page.locator("#__golive_editor_status__")).to_contain_text("1 条扫描提醒")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        paths.reset_cache()
