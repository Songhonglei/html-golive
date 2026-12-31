"""Recovery must never turn a first private publish into an update or a second site."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

import pytest

from tests.test_agent_publish import project, run
from tests.test_recheck import interrupt, TEAM


def first(project, window):
    Path("golive.yaml").write_text(TEAM)
    args = ["publish", "index.html", "--slug", "first-site", "--access", "restricted",
            "--owner", "owner@example.org", "--data-model", "unused", "--request-id", str(uuid.uuid4())]
    interrupt(window, args)
    home = project / "home"
    with sqlite3.connect(home / "registry.db") as db:
        (sid,), = db.execute("SELECT site_id FROM sites").fetchall()
    return args, home, home / "sites" / sid / "index.html"


def policy_state(home):
    with sqlite3.connect(home / "site-access/policies.db") as db:
        return (db.execute("SELECT * FROM access").fetchall(),
                db.execute("SELECT * FROM events").fetchall())


@pytest.mark.parametrize("window", ["transaction", "activation", "stdout"])
def test_first_private_receipt(project, window):
    args, home, page = first(project, window)
    sid = page.parent.name
    digest = hashlib.sha256(page.read_bytes()).hexdigest()
    grants = policy_state(home)
    marker = page.with_name(".publishing")
    assert marker.exists() == (window != "stdout")
    status = run("status", "--request-id", args[-1], ok=window != "transaction")
    if window == "transaction":
        assert status["write_state"] == "not_committed" and status["code"] == "interrupted_before_commit"
        assert marker.read_text() == status["operation_id"]
        assert run("link", sid, ok=False)["ok"] is False
        assert run(*args, "--no-watermark", ok=False)["code"] == "request_conflict"
        plain = subprocess.run([sys.executable, "-m", "golive.cli", "publish", "index.html",
                                "--update", sid, "--data-model", "unused"], capture_output=True, timeout=25)
        assert plain.returncode and marker.read_text() == status["operation_id"]
        interrupt("transaction", args)
        assert run("status", status["operation_id"], ok=False) == status
    result = run(*args)
    assert result == run(*args) == run("status", "--request-id", args[-1])
    assert result["operation_id"] == status["operation_id"] and result["site_id"] == sid
    assert result["access_url"] == "https://team.example.org/first-site"
    assert result["access_scope"] == "restricted" and not marker.exists()
    assert result["artifact_sha256"] == digest == hashlib.sha256(page.read_bytes()).hexdigest()
    assert policy_state(home) == grants
    assert not list((home / "backups" / sid).glob("*.html"))
    with sqlite3.connect(home / "registry.db") as db:
        assert db.execute("SELECT site_id,slug FROM sites").fetchall() == [(sid, "first-site")]
        assert db.execute("SELECT site_id,published_at,content_sha256 FROM site_manifests").fetchall() == [
            (sid, result["published_at"], digest)]
        assert db.execute("SELECT * FROM site_model_bindings").fetchall() == [(sid, "unused", digest)]
        (receipt,), = db.execute("SELECT result FROM publication_operations").fetchall()
        assert json.loads(receipt) == result


@pytest.mark.parametrize("damage", [
    "html", "marker", "owner", "policy", "records", "missing_db", "snapshot", "binding",
    "operation", "legacy", "config", "manifest", "activation_owner", "activation_digest",
])
def test_uncertain_creation_preserves_state(project, damage):
    window = "activation" if damage.startswith("activation_") else "transaction"
    args, home, page = first(project, window)
    sid = page.parent.name
    marker = page.with_name(".publishing")
    if damage == "html":
        page.write_text("Unexpected replacement")
    elif damage == "marker":
        marker.write_text("another-operation")
    elif damage == "records":
        run("data", "create", "--model-code", "unused", "--name", "preserve me")
    elif damage == "missing_db":
        (home / "data.db").rename(home / "original.db")
    elif damage == "snapshot":
        backups = home / "backups" / sid
        backups.mkdir(parents=True, exist_ok=True)
        (backups / "other.html").write_text("preserve this")
    elif damage == "config":
        Path("golive.yaml").write_text(TEAM.replace("login.example", "changed.example"))
    elif damage == "policy":
        with sqlite3.connect(home / "site-access/policies.db") as db:
            policy = json.loads(db.execute("SELECT policy FROM access").fetchone()[0])
            policy["members"]["other@example.org"] = "view"
            db.execute("UPDATE access SET policy=?", (json.dumps(policy),))
    else:
        with sqlite3.connect(home / "registry.db") as db:
            if damage in ("owner", "activation_owner"):
                db.execute("UPDATE sites SET owner='other@example.org'")
            elif damage == "binding":
                db.execute("INSERT INTO site_model_bindings VALUES (?, 'foreign', 'other')", (sid,))
            elif damage == "manifest":
                db.execute("INSERT INTO site_manifests(site_id,published_at) VALUES (?, 'other')", (sid,))
            elif damage == "activation_digest":
                db.execute("UPDATE site_manifests SET content_sha256='other'")
            elif damage == "operation":
                db.execute("INSERT INTO publication_operations VALUES ('other', ?)",
                           (json.dumps({"site_id": sid, "status": "pending"}),))
            elif damage == "legacy":
                row = json.loads(db.execute("SELECT result FROM publication_operations").fetchone()[0])
                del row["creation_proof"]
                db.execute("UPDATE publication_operations SET result=?", (json.dumps(row),))

    def state():
        return {p.relative_to(home): p.read_bytes() for p in home.rglob("*")
                if p.is_file() and (p.suffix in (".html", ".db", ".protected") or p == marker)}

    before = state()
    for result in [run("status", "--request-id", args[-1], ok=False), run(*args, ok=False)]:
        assert result["write_state"] == "unknown" and result["next_step"]
        assert "owner@example.org" not in json.dumps(result)
    assert state() == before and marker.exists()


def test_competing_keys_and_repeated_recovery(project):
    args, home, page = first(project, "transaction")
    grants = policy_state(home)
    jobs = [subprocess.Popen([sys.executable, "-m", "golive.cli", *args[:-1], key, "--json"],
                             stdout=subprocess.PIPE) for key in (args[-1], str(uuid.uuid4()), args[-1])]
    a, other, b = [json.loads(p.communicate(timeout=25)[0]) for p in jobs]
    assert a == b == run("status", "--request-id", args[-1])
    assert a["ok"] and a["site_id"] == page.parent.name
    assert not other["ok"] and other["write_state"] == "not_committed"
    assert grants == policy_state(home)
    with sqlite3.connect(home / "registry.db") as db:
        assert db.execute("SELECT site_id FROM sites").fetchall() == [(a["site_id"],)]
        assert db.execute("SELECT published_at FROM site_manifests").fetchall() == [(a["published_at"],)]
        assert sum(json.loads(r[0])["ok"] for r in db.execute("SELECT result FROM publication_operations")) == 1
    assert not list((home / "backups").glob("*/*.html"))


def test_retry_manifest_rollback_keeps_staged_files(project):
    args, home, page = first(project, "transaction")
    marker = page.with_name(".publishing")
    before = page.read_bytes(), marker.read_bytes(), policy_state(home)
    with sqlite3.connect(home / "registry.db") as db:
        db.execute("""CREATE TRIGGER refuse_receipt BEFORE UPDATE ON publication_operations
                      BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
    assert run(*args, ok=False)["write_state"] == "unknown"
    assert (page.read_bytes(), marker.read_bytes(), policy_state(home)) == before
    with sqlite3.connect(home / "registry.db") as db:
        assert not db.execute("SELECT 1 FROM site_manifests").fetchone()
        assert not db.execute("SELECT 1 FROM site_model_bindings").fetchone()
        db.execute("DROP TRIGGER refuse_receipt")
    assert run(*args) == run("status", "--request-id", args[-1])
    assert not marker.exists()


@pytest.mark.parametrize("window", [
    "before_register", "after_register", "after_acl", "before_write",
    "before_marker", "before_page", "after_page",
])
def test_repeat_early_interruption(project, window):
    Path("golive.yaml").write_text(TEAM)
    args = ["publish", "index.html", "--slug", "Early", "--access", "restricted", "--enable-editor",
            "--owner", "owner@example.org", "--data-model", "unused", "--request-id", str(uuid.uuid4())]
    home = project / "home"
    identity = None
    # Completed registration steps must not run a second time.
    again = {"after_register": "before_write", "after_acl": "before_write", "after_page": "transaction"}
    for step in (window, again.get(window, window)):
        interrupt(step, args)
        row = run("status", "--request-id", args[-1], ok=False)
        assert row["write_state"] == "not_committed" and row["code"] == "interrupted_before_commit"
        assert "owner@example.org" not in json.dumps(row)
        sid = row["site_id"]
        if identity is None:
            identity = sid, row["operation_id"]
        assert (sid, row["operation_id"]) == identity
        page = home / "sites" / sid / "index.html"
        assert page.exists() == (window == "after_page")
        assert page.with_name(".publishing").exists() == (window in ("before_page", "after_page"))
        if window not in ("before_register", "after_register"):
            assert len(policy_state(home)[1]) == 1
        if window != "before_register":
            assert run(*args[:-1], str(uuid.uuid4()), ok=False)["code"] == "publish_blocked"
            plain = subprocess.run([sys.executable, "-m", "golive.cli", "publish", "index.html",
                                    "--update", sid, "--data-model", "unused"], capture_output=True, timeout=25)
            assert plain.returncode
        assert run(*args, "--name", "changed", ok=False)["code"] == "request_conflict"
    result = run(*args)
    assert result == run("status", "--request-id", args[-1]) == run(*args)
    assert (result["site_id"], result["operation_id"]) == identity
    assert result["access_scope"] == "restricted" and not page.with_name(".publishing").exists()
    assert hashlib.sha256(page.read_bytes()).hexdigest() == result["artifact_sha256"]
    assert not list((home / "backups").glob("*/*.html"))
    assert len(policy_state(home)[1]) == 1
    with sqlite3.connect(home / "registry.db") as db:
        assert db.execute("SELECT site_id,slug,editable FROM sites").fetchall() == [(sid, "early", 1)]
        assert db.execute("SELECT site_id,published_at FROM site_manifests").fetchall() == [
            (sid, result["published_at"])]
        assert db.execute("SELECT * FROM site_model_bindings").fetchall() == [(sid, "unused", result["artifact_sha256"])]
        assert sum(json.loads(r[0])["ok"] for r in db.execute("SELECT result FROM publication_operations")) == 1


@pytest.mark.parametrize("change", ["transfer", "grants", "records", "evidence", "other", "missing_acl",
                                    "missing_site", "missing_db", "legacy", "unexpected_page"])
def test_registration_must_remain_owned_and_unused(project, change):
    args, home, page = first(project, "before_write")
    sid = page.parent.name
    assert not page.exists() and not page.with_name(".publishing").exists()
    if change == "records":
        run("data", "create", "--model-code", "unused", "--name", "not ours")
    elif change == "missing_db":
        (home / "data.db").rename(home / "save.db")
    elif change == "unexpected_page":
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("<p>other</p>")
    elif change in ("grants", "missing_acl"):
        with sqlite3.connect(home / "site-access/policies.db") as db:
            if change == "missing_acl":
                db.execute("DELETE FROM access")
                (home / "site-access" / (sid + ".protected")).unlink()
            else:
                grant = json.loads(db.execute("SELECT policy FROM access").fetchone()[0])
                grant["visibility"] = "authenticated"
                db.execute("UPDATE access SET policy=?", (json.dumps(grant),))
    else:
        with sqlite3.connect(home / "registry.db") as db:
            if change == "transfer":
                db.execute("UPDATE sites SET owner='other@example.org'")
            elif change == "missing_site":
                db.execute("DELETE FROM sites")
            elif change == "other":
                db.execute("INSERT INTO publication_operations VALUES ('another',?)",
                           (json.dumps({"site_id": sid, "status": "pending"}),))
            else:
                row = json.loads(db.execute("SELECT result FROM publication_operations").fetchone()[0])
                del row["registration_proof"]
                if change == "legacy":
                    del row["registration"], row["site_id"]
                    row["stage"] = "register"
                db.execute("UPDATE publication_operations SET result=?", (json.dumps(row),))

    def state():
        return {p.relative_to(home): p.read_bytes() for p in home.rglob("*")
                if p.is_file() and p.suffix in (".html", ".db", ".protected")}
    before = state()
    for r in [run("status", "--request-id", args[-1], ok=False), run(*args, ok=False)]:
        assert r["write_state"] == "unknown" and "golive access" in r["next_step"]
        assert ".publishing" not in r["next_step"]
    assert state() == before and not page.with_name(".publishing").exists()


def test_slug_taken_before_registration(project):
    Path("golive.yaml").write_text(TEAM)
    args = ["publish", "index.html", "--slug", "early", "--access", "restricted",
            "--owner", "owner@example.org", "--data-model", "unused", "--request-id", "original"]
    interrupt("before_register", args)
    winner = run(*args[:-1], "winner")
    assert run("status", "--request-id", "original", ok=False)["write_state"] == "unknown"
    assert run(*args, ok=False)["write_state"] == "unknown"
    assert run(*args[:-1], "winner") == winner
    assert len(policy_state(project / "home")[1]) == 1
