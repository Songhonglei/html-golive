"""Failure injection for the live fixture, without any external credentials."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from golive import config
from golive.server import app
from tests import test_supabase_live as live


@pytest.mark.parametrize("fault", [
    "ddl", "bucket_conflict", "bucket_timeout", "schema", "server_start", "empty", "delete"
])
def test_partial_setup_cleanup(monkeypatch, tmp_path, fault):
    events = []
    suffix = "a" * 12
    table, registry, bucket = "live_data_" + suffix, "live_sites_" + suffix, "live-" + suffix
    monkeypatch.setattr(live, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=suffix)))
    settings = dict(URL="https://isolated.invalid", DB_DSN="unused", ANON_KEY="anon", SERVICE_KEY="service")

    def execute(sql):
        if sql.startswith("create table "):
            assert "if not exists" not in sql.splitlines()[0]
            if fault == "ddl" and sql.startswith("create table " + registry):
                raise RuntimeError("name collision")
        if sql.startswith("DROP TABLE"):
            assert sql == f"DROP TABLE IF EXISTS {table}, {registry}"
            events.append("drop")

    connect = MagicMock()
    connect.return_value.__enter__.return_value.execute.side_effect = execute
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=connect))

    def post(url, **kw):
        if url.endswith("/empty"):
            assert url.endswith("/bucket/" + bucket + "/empty")
            events.append("empty")
            return SimpleNamespace(status_code=503 if fault == "empty" else 200)
        assert url.endswith("/bucket") and kw["json"]["id"] == bucket
        events.append("create")
        if fault == "bucket_timeout":
            raise live.requests.Timeout()
        return SimpleNamespace(status_code=409 if fault == "bucket_conflict" else 200)

    def delete(url, **kw):
        assert url.endswith("/bucket/" + bucket)
        events.append("delete")
        return SimpleNamespace(status_code=500 if fault == "delete" else 200)

    def select(self, name):
        assert name == table
        if fault == "schema":
            raise live.PostgrestError("schema unavailable")

    monkeypatch.setattr(live.requests, "post", post)
    monkeypatch.setattr(live.requests, "delete", delete)
    monkeypatch.setattr(live.PostgrestClient, "select", select)
    monkeypatch.setattr(live, "time", SimpleNamespace(sleep=lambda _: None))
    server = MagicMock()
    server.server_address = ("127.0.0.1", 1)
    monkeypatch.setattr(app, "make_server", lambda *args: server)
    if fault == "server_start":
        thread = MagicMock()
        thread.start.side_effect = RuntimeError("thread unavailable")
        monkeypatch.setattr(live, "threading", SimpleNamespace(Thread=lambda **kw: thread))

    error, match = {
        "ddl": (RuntimeError, "name collision"),
        "bucket_conflict": (pytest.fail.Exception, "HTTP 409"),
        "bucket_timeout": (pytest.fail.Exception, "outcome unknown"),
        "schema": (live.PostgrestError, "schema unavailable"),
        "server_start": (RuntimeError, "thread unavailable"),
        "empty": (pytest.fail.Exception, "empty failed"),
        "delete": (pytest.fail.Exception, "delete failed"),
    }[fault]
    with pytest.raises(error, match=match):
        with live._instance(settings, tmp_path, monkeypatch):
            assert fault in ("empty", "delete")
    if fault == "ddl":
        assert events == []
        assert connect.return_value.__exit__.call_args.args[0] is RuntimeError
    elif fault.startswith("bucket_"):
        assert events == ["create", "drop"]
    else:
        assert events == ["create", "empty", "delete", "drop"]
    if fault in ("empty", "delete", "server_start"):
        server.server_close.assert_called_once()
    assert config._current is None
