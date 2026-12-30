"""Isolated preview, exact promotion and failure recovery on a real HTTP server."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3
from urllib.parse import urlsplit

import pytest
import requests

from golive import cli, config
from golive.backends.factory import get_template_store
from golive.backends.registry.group_store import get_group_store
from golive.core import paths, site_access
from tests.test_private_sites import team, create, OWNER, USER


@pytest.fixture
def preview(team, monkeypatch, capsys):
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    team.cfg.server.preview_base = "https://review.example.org"
    team.site = create(team, "notes")
    team.sid = team.site["site_id"]
    team.src.write_text(team.src.read_text().replace("team", "updated"))
    capsys.readouterr()

    def execute(*args, ok=True):
        capsys.readouterr()
        code = cli.main([*args, "--json"])
        result = json.loads(capsys.readouterr().out)
        assert result["ok"] is ok and bool(code) is not ok, result
        return result

    team.run = execute
    return team


def sign_in(live, email, host, path="/auth/login"):
    live.idp.user["email"] = email
    first = live.call(path, host=host)
    assert first.status_code == 302
    r = requests.get(first.headers["Location"], timeout=5, allow_redirects=False)
    redirect = urlsplit(r.headers["Location"])
    assert redirect.hostname == host + ".example.org"
    result = live.call(redirect.path + "?" + redirect.query, host=host)
    assert result.status_code == 302
    if path.startswith("/p/"):
        assert result.headers["Location"] == path
    return result.headers["Set-Cookie"].split(";")[0]


def test_preview_http_isolation_and_exact_promotion(preview):
    t = preview
    store = get_template_store()
    prod = store.create("notes", "production", {"v": "保留"})
    old = t.storage.read(t.sid)
    policy = site_access.policies()
    group = get_group_store()
    gid = group.change("create", OWNER, value="Reviewers")["group_id"]
    group.change("member.add", OWNER, group_id=gid, value=USER)
    t.registry.add_maintainer(t.sid, "maintainer@example.org")
    t.restart()
    admin = sign_in(t, "maintainer@example.org", "admin")
    endpoint = "/api/admin/sites/ledger/candidates"
    payload = {"html": t.src.read_text(), "group": gid}
    reply = t.call(endpoint, admin, "POST", host="admin", json=payload)
    assert reply.status_code == 200, reply.text
    candidate = reply.json()
    cid = candidate["candidate_id"]
    path = "/p/" + cid
    assert candidate["access_url"] == "https://review.example.org" + path
    assert t.call(endpoint + "/" + cid + "/promote", admin, "POST",
                  host="admin", json={}).status_code == 403
    assert t.storage.read(t.sid) == old
    assert t.call(path, host="pages").status_code == 404
    assert t.call("/ledger", host="review").status_code == 404
    stranger = sign_in(t, "outsider@example.org", "review", path)
    assert t.call(path, stranger, host="review").status_code == 403
    maint = sign_in(t, "maintainer@example.org", "review", path)
    assert t.call(path, maint, host="review").status_code == 200
    cookie = sign_in(t, USER, "review", path)
    assert t.call("/ledger", cookie).status_code == 302
    res = t.call(path, cookie, host="review")
    assert res.status_code == 200 and "updated" in res.text
    assert res.headers["Cache-Control"] == "private, no-store"
    assert hashlib.sha256(res.content).hexdigest() == candidate["artifact_sha256"]
    api = "/api/data/" + cid + "/golive_templates"
    assert t.call(api, host="review").status_code == 401
    assert t.call(api, cookie, host="review").json() == []
    row = {"model_code": "notes", "name": "test", "content": {"note": "隔离"}}
    assert t.call(api, cookie, "POST", host="review", origin=t.cfg.server.public_base,
                  json=row).status_code == 403
    created = t.call(api, cookie, "POST", host="review", json=row).json()[0]
    assert t.call(api + "?id=eq." + created["id"], cookie, "PATCH", host="review",
                  json={"name": "changed"}).status_code == 200
    assert store.count("notes") == 1 and store.get(created["id"]) is None
    t.restart()
    assert t.call(api, cookie, host="review").json()[0]["name"] == "changed"
    group.change("member.remove", OWNER, group_id=gid, value=USER)
    assert t.call(api, cookie, host="review").status_code == 403
    assert t.call(path, cookie, host="review").status_code == 403
    t.src.write_text("<p>never publish this file</p>")
    owner = sign_in(t, OWNER, "admin")
    promoted = t.call(endpoint + "/" + cid + "/promote", owner, "POST",
                      host="admin", json={}).json()
    assert promoted["status"] == "published"
    assert t.run("promote", "ledger", cid) == promoted
    assert t.run("status", promoted["operation_id"]) == promoted
    assert t.storage.site_path(t.sid).read_bytes() == res.content
    assert store.get(prod["id"]) == prod and store.count("notes") == 1
    assert t.registry.resolve("ledger")["site_id"] == t.sid and site_access.policies() == policy
    assert t.call(path, maint, host="review").status_code == 404
    # An old drawer must not silently switch from discarding an active
    # preview to purging a retired candidate's test evidence.
    from golive.core import candidates
    new = t.call(endpoint, admin, "POST", host="admin", json=payload).json()
    assert t.call(endpoint + "/" + cid + "/discard", admin, "POST",
                  host="admin", json={}).status_code == 409
    assert t.call(endpoint + "/" + cid + "/promote", owner, "POST",
                  host="admin", json={}).status_code == 409
    assert candidates.test_path(cid).exists()
    assert candidates.find(t.sid)["candidate_id"] == new["candidate_id"]
    assert t.run("discard", t.sid, cid)["status"] == "published"
    assert not candidates.test_path(cid).exists()
    assert cli.main(["rollback", "ledger", "--yes"]) == 0
    assert t.storage.read(t.sid) == old and store.get(prod["id"]) == prod


def test_stale_replaced_discarded_and_unsupported(preview):
    t = preview
    args = ("stage", "ledger", str(t.src))
    home = paths.peek_home()
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    check = t.run(*args, "--dry-run")
    assert check["environment"] == "preview" and check["checks"]["ai"] == "not_called"
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    a = t.run(*args, "--expect", check["baseline"])["candidate_id"]
    assert t.run(*args, "--expect", check["baseline"], ok=False)["code"] == "baseline_conflict"
    b = t.run(*args)["candidate_id"]
    assert t.run("candidate", "ledger", a)["status"] == "replaced"
    assert t.run("promote", "ledger", a, ok=False)["code"] == "candidate_inactive"
    assert t.run("promote", "ledger", "a" * 32, ok=False)["code"] == "candidate_not_found"
    assert t.run("discard", "ledger", b)["status"] == "discarded"
    c = t.run(*args)["candidate_id"]
    assert cli.main(["publish", str(t.src), "--update", "ledger"]) == 0
    old = t.storage.read(t.sid)
    assert t.run("promote", "ledger", c, ok=False)["code"] == "baseline_conflict"
    assert t.storage.read(t.sid) == old
    t.cfg.data.backend = "postgres"
    assert t.run(*args, ok=False)["code"] == "unsupported_preview_data"
    t.cfg.storage.backend = "s3"
    assert t.run(*args, ok=False)["code"] == "local_storage_required"
    assert t.storage.read(t.sid) == old


def test_parallel_promote_and_failure_reconciliation(preview, monkeypatch):
    from golive.core import candidates, publication
    from golive.server.authz import Identity
    t = preview
    cid = t.run("stage", "ledger", str(t.src))["candidate_id"]
    before = t.storage.read(t.sid)
    assert t.run("promote", "ledger", cid, "--dry-run")["status"] == "ready"
    assert t.storage.read(t.sid) == before
    original = publication.save

    def interrupted(db, item):
        if item["status"] == "published":
            raise OSError("transaction rejected")
        original(db, item)

    with monkeypatch.context() as patch:
        patch.setattr(publication, "save", interrupted)
        failed = t.run("promote", "ledger", cid, ok=False)
        assert failed["write_state"] == "not_committed"
        assert t.storage.read(t.sid) == before
        assert t.run("candidate", "ledger", cid)["status"] == "active"
        assert not t.storage.list_snapshots(t.sid)

    commit = publication.commit

    def lost(*args, **kwargs):
        commit(*args, **kwargs)
        raise TimeoutError("receipt lost")

    monkeypatch.setattr(publication, "commit", lost)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: candidates.execute(
            "promote", t.sid, Identity(OWNER), cid=cid), range(3)))
    assert results[0]["ok"] and results[0] == results[1] == results[2]
    assert t.run("status", results[0]["operation_id"]) == results[0]
    assert len(t.storage.list_snapshots(t.sid)) == 1


def test_tamper_rules_and_discard_data(preview):
    from golive.core import candidates
    from golive.server import admin_api, authz
    t = preview
    admin = authz.Identity("admin@example.org", is_superadmin=True)
    original = t.storage.read(t.sid)
    t.src.write_text("<html><body>REVIEW-SAMPLE-481</body></html>")
    cid = t.run("stage", t.sid, str(t.src))["candidate_id"]
    t.restart()
    cookie = sign_in(t, OWNER, "review", "/p/" + cid)
    api = "/api/data/" + cid + "/golive_templates"
    assert t.call(api, cookie, "POST", host="review", json={
        "name": "sample", "model_code": "notes"}).status_code == 201
    assert candidates.test_path(cid).is_file()
    status, response = admin_api.handle("POST", "/api/admin/security/rules", {}, json.dumps({
        "type": "keyword", "name": "sample", "strength": "strong",
        "keywords": ["REVIEW-SAMPLE-481"]}).encode(), admin, None, None)
    assert status == 200, response
    assert t.run("promote", "ledger", cid, ok=False)["code"] == "scan_blocked"
    assert t.run("stage", t.sid, str(t.src), ok=False)["code"] == "scan_blocked"
    assert t.run("candidate", "ledger")["candidate_id"] == cid
    with sqlite3.connect(paths.get_registry_db()) as db:
        db.execute("UPDATE preview_candidates SET html='damaged' WHERE id=?", (cid,))
    assert t.run("promote", "ledger", cid, ok=False)["code"] == "artifact_conflict"
    assert t.call("/p/" + cid, cookie, host="review").status_code == 409
    assert t.run("discard", "ledger", cid)["status"] == "discarded"
    assert not candidates.test_path(cid).exists()
    assert t.call(api, cookie, host="review").status_code == 404
    assert t.storage.read(t.sid) == original


def test_static_public(preview):
    t = preview
    t.src.write_text("<html><p>public</p></html>")
    sid = t.run("publish", str(t.src), "--slug", "public-report")["site_id"]
    t.src.write_text("<html><p>next</p></html>")
    c = t.run("stage", sid, str(t.src))
    assert c["data_backend"] == "none"
    t.restart()
    path = "/p/" + c["candidate_id"]
    assert "public" in t.call("/public-report", host="pages").text
    assert t.call(path, host="review").status_code == 302
    owner = sign_in(t, "owner@example.org", "review", path)
    assert t.call(path, owner, host="review").status_code == 403
    t.registry.add_maintainer(sid, OWNER)
    assert "next" in t.call(path, owner, host="review").text
    result = t.run("promote", sid, c["candidate_id"])
    assert result["artifact_sha256"] == c["artifact_sha256"]
    assert "next" in t.call("/public-report", host="pages").text


def test_restart_after_manifest_commit_before_activation(preview, monkeypatch):
    """A lost marker unlink must not be reported as a fully active page."""
    from pathlib import Path
    t = preview
    cid = t.run("stage", "ledger", str(t.src))["candidate_id"]
    marker = t.storage.site_path(t.sid).with_name(".publishing")
    unlink = Path.unlink

    def stop(path, *args, **kwargs):
        if path == marker:
            raise OSError("interrupted before activation")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", stop)
        pending = t.run("promote", "ledger", cid, ok=False)
        assert pending["write_state"] == "unknown" and marker.exists()
    t.restart()
    assert t.run("status", pending["operation_id"])["status"] == "published"
    assert not marker.exists()
    assert t.run("promote", "ledger", cid)["operation_id"] == pending["operation_id"]
    assert len(t.storage.list_snapshots(t.sid)) == 1
