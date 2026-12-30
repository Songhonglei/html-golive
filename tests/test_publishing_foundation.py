"""M1: end-to-end CLI, managed scan overrides, and recovery from bookkeeping failures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


@pytest.fixture
def instance(tmp_path, monkeypatch):
    from golive.core import paths
    from golive import config
    home = tmp_path / "instance"
    monkeypatch.setenv("GOLIVE_HOME", str(home))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.delenv("GOLIVE_CONFIG", raising=False)
    monkeypatch.setattr(config, "_current", config.Config())
    paths.reset_cache()
    yield home
    paths.reset_cache()


def cli(home, *args):
    return subprocess.run([sys.executable, "-m", "golive.cli", *args], cwd=home.parent,
                          capture_output=True, text=True, timeout=30)


def test_multi_model_rollback_and_recovery(instance, monkeypatch):
    from golive.backends.registry.sqlite_manifest import get_manifests
    from golive.backends.storage.local import LocalStorage
    from golive.backends.registry._records import content_sha256
    src = instance.parent / "sample.html"
    src.write_text("<html><body><script>TemplateAPI.listAll()</script></body></html>")
    for flag, model in [("--slug", "one,two,one"), ("--update", "three")]:
        assert cli(instance, "publish", str(src), flag, "example", "--data-model", model).returncode == 0
    assert cli(instance, "rollback", "example", "--yes").returncode == 0
    manifests = get_manifests()
    manifest = manifests.list_manifests()[0]
    sid = manifest["site_id"]
    assert manifest["data_models"] == ["one", "two"]
    with sqlite3.connect(instance / "registry.db") as db:
        assert db.execute("SELECT model_code FROM site_model_bindings ORDER BY model_code").fetchall() == [
            ("one",), ("two",)]
    storage = LocalStorage()
    storage.source_type = "file"
    previous = storage.read(sid)
    assert content_sha256(previous) == manifest["content_sha256"]

    def fail(*args):
        raise OSError("simulated metadata failure")
    monkeypatch.setattr(manifests, "put_manifest", fail)
    with pytest.raises(OSError):
        storage.publish("<p>change</p>", sid)
    assert storage.read(sid) == previous


def test_readonly_preflight(instance, monkeypatch):
    root = instance.parent / "web"
    root.mkdir()
    (root / "index.html").write_text('<html><img src="sample.png"></html>')
    (root / "sample.png").write_bytes(b"image")
    monkeypatch.setenv("GOLIVE_UPLOADER_CMD", "touch " + str(instance.parent / "uploaded"))
    check = cli(instance, "publish", str(root), "--slug", "demo", "--dry-run", "--json")
    assert json.loads(check.stdout)["status"] == "ready"
    assert not instance.exists() and not (instance.parent / "uploaded").exists()
    assert cli(instance, "publish", str(root / "index.html"), "--slug", "demo").returncode == 0
    before = {p: p.read_bytes() for p in instance.rglob("*") if p.is_file()}
    conflict = cli(instance, "publish", str(root), "--slug", "demo", "--dry-run", "--json")
    assert conflict.returncode and json.loads(conflict.stdout)["code"] == "slug_taken"
    assert before == {p: p.read_bytes() for p in instance.rglob("*") if p.is_file()}


def test_rule_parity(instance, monkeypatch):
    from golive.security.scanner import scan_html
    from golive.server import admin_api, authz
    admin = authz.Identity("admin@example.org", is_superadmin=True)

    def api(method, path, **payload):
        status, result = admin_api.handle(method, "/api/admin/security/" + path, {},
                                          json.dumps(payload).encode(), admin, None, None)
        assert status == 200, result
        return result

    sample = "PAPER-BIRCH-062"
    assert not scan_html(sample).blocked
    rule = api("POST", "rules", type="keyword", name="sample", strength="strong", keywords=[sample])["rule"]
    assert api("POST", "test", text=sample)["verdict"] == "block"
    assert scan_html(sample).blocked
    assert "api_key" not in api("GET", "rules")["ai_config"]
    api("PATCH", "rules/" + rule["id"], enabled=False)
    assert not scan_html(sample).blocked
    api("DELETE", "rules/" + rule["id"])
    rules = instance.parent / "rule.yaml"
    rules.write_text('keyword_rules:\n  - name: sample\n    strength: strong\n    keywords: ["PAPER-BIRCH-062"]\n')
    (instance / "golive.yaml").write_text("security:\n  extra_rules: [" + str(rules) + "]\n")
    src = instance.parent / "example.html"
    src.write_text("<p>" + sample + "</p>")
    result = cli(instance, "publish", str(src), "--slug", "example")
    assert result.returncode == 1 and "sample" in result.stderr
    assert json.loads(cli(instance, "publish", str(src), "--dry-run", "--json").stdout)["code"] == "scan_blocked"

