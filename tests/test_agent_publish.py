"""Agent workflows use real, independent CLI processes against one HOME."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLIVE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.delenv("GOLIVE_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    Path("index.html").write_text("<p>first</p>")
    return tmp_path


def run(*args, ok=True):
    proc = subprocess.run([sys.executable, "-m", "golive.cli", *args, "--json"],
                          capture_output=True, text=True, timeout=20)
    result = json.loads(proc.stdout)
    assert result["ok"] is ok and bool(proc.returncode) is not ok, (result, proc.stderr)
    return result


def test_link_checkout_diff_and_concurrent_agents(project):
    created = run("publish", "index.html", "--slug", "report")
    sid = created["site_id"]
    assert created["access_url"].endswith("/report") and created["management_url"].endswith("/admin")
    assert run("status", created["operation_id"]) == created
    run("link", "report", "--project", "a")
    out = run("checkout", sid, "--project", "b")
    assert out["artifact_kind"] == "published_html"
    assert Path("b/index.html").read_bytes() == (project / "home/sites" / sid / "index.html").read_bytes()
    assert run("checkout", sid, "--project", "b", ok=False)["code"] == "output_exists"
    assert run("diff", "b/index.html", "--project", "b")["changed"] is False
    Path("index.html").write_text("<p>agent A</p>")
    assert run("diff", "index.html", "--project", "a")["changed"]
    published = run("publish", "index.html", "--linked", "--project", "a")
    assert published["site_id"] == sid
    assert published["artifact_sha256"] == hashlib.sha256(Path("index.html").read_bytes()).hexdigest()
    assert run("diff", "b/index.html", "--project", "b")["remote_changed"]
    stale = run("publish", "b/index.html", "--linked", "--project", "b", ok=False)
    assert stale["code"] == "baseline_conflict" and stale["next_step"]
    assert run("status", stale["operation_id"], ok=False)["code"] == stale["code"]
    assert run("publish", "index.html", "--linked", "--project", "a")["site_id"] == sid
    assert len(list((project / "home/sites").iterdir())) == 1
    assert set(json.loads(Path("a/.golive.json").read_text())) == {"site_id", "baseline", "artifact_sha256"}


def test_preflight_guards_policy_and_version(project):
    sid = run("publish", "index.html", "--slug", "report")["site_id"]
    plan = run("publish", "index.html", "--update", "report", "--dry-run")
    run("publish", "index.html", "--update", sid, "--expect", plan["baseline"])
    # Even publishing the same bytes advances the version.
    assert run("publish", "index.html", "--update", sid, "--expect", plan["baseline"],
               ok=False)["code"] == "baseline_conflict"
    assert run("publish", "index.html", "--linked", ok=False)["code"] == "link_missing"
    assert run("status", "missing", ok=False)["code"] == "operation_not_found"
    assert run("publish", "missing.html", ok=False)["status"] == "blocked"


def test_two_processes_one_generation(project):
    created = run("publish", "index.html", "--slug", "report")
    processes = []
    for n in (1, 2):
        name = f"change-{n}.html"
        Path(name).write_text(f"<p>change {n}</p>")
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "golive.cli", "publish", name, "--update", "report",
             "--expect", created["baseline"], "--json"], stdout=subprocess.PIPE))
    receipts = [json.loads(p.communicate(timeout=20)[0]) for p in processes]
    assert sorted(r["code"] for r in receipts) == ["baseline_conflict", "ok"]
    assert len(list((project / "home/backups" / created["site_id"]).glob("*.html"))) == 1


def test_policy_drift_and_lost_receipt(project, monkeypatch, capsys):
    from golive import cli
    from golive.core import paths, site_access
    from golive.core import publication as pub
    paths.reset_cache()
    try:
        old = run("publish", "index.html", "--slug", "report")
        sid = old["site_id"]
        with site_access.guard(exclusive=True):
            site_access.save(sid, site_access.build_policy({"visibility": "restricted"}, []), "fixture")
        stale = run("publish", "index.html", "--update", sid, "--expect", old["baseline"], ok=False)
        assert stale["code"] == "baseline_conflict"

        original = pub.commit

        def lose_ack(*args, **kwargs):
            original(*args, **kwargs)
            raise TimeoutError()

        monkeypatch.setattr(pub, "commit", lose_ack)
        assert cli.main(["publish", "index.html", "--slug", "other", "--json"]) == 1
        lost = json.loads(capsys.readouterr().out)
        assert lost["write_state"] == "unknown"
        assert run("status", lost["operation_id"])["slug"] == "other"
    finally:
        paths.reset_cache()
