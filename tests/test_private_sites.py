"""Exercise the actual origin routing, OIDC callback and SQL data proxy."""
from __future__ import annotations

import json
import os
import threading
import uuid
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

from golive import cli, config
from golive.backends.factory import get_registry, get_storage, get_template_store
from golive.backends.registry.group_store import get_group_store
from golive.core import paths, site_access
from golive.server.app import make_server
from tests.fake_idp import FakeIdP
from tests.test_sso_e2e import free_port

OWNER = "owner@example.org"
USER = "member@example.org"


@pytest.fixture
def team(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setenv("GOLIVE_HOME", str(tmp_path))
    monkeypatch.delenv("GOLIVE_STATE_DIR", raising=False)
    paths.reset_cache()
    idp = FakeIdP(free_port()).start()
    cfg = config.Config()
    cfg.auth.provider = "oidc"
    cfg.auth.oidc_client_id = idp.client_id
    cfg.auth.oidc_issuer = idp.issuer
    cfg.auth.oidc_redirect_uri = "https://admin.example.org/auth/callback"
    cfg.server.public_base = "https://pages.example.org"
    cfg.server.private_base = "https://team.example.org"
    cfg.server.admin_base = "https://admin.example.org"
    monkeypatch.setenv("GOLIVE_OIDC_CLIENT_SECRET", idp.client_secret)
    monkeypatch.setattr(config, "_current", cfg)
    src = tmp_path / "test.html"
    src.write_text("<html><head><title>Example</title></head><body>team"
                   "<script>TemplateAPI.listAll()</script></body></html>")
    live = SimpleNamespace(cfg=cfg, idp=idp, src=src, registry=get_registry(),
                           storage=get_storage(), server=None)

    def restart():
        if live.server:
            live.server.shutdown()
            live.server.server_close()
        live.server = make_server("127.0.0.1", 0)
        live.url = "http://127.0.0.1:" + str(live.server.server_port)
        threading.Thread(target=live.server.serve_forever, daemon=True).start()

    def call(path, cookie="", method="GET", host="team", origin=None, **kw):
        headers = {"Host": host + ".example.org", "X-Forwarded-Proto": "https",
                   "Prefer": "count=exact,return=representation", "Cookie": cookie}
        if method != "GET":
            headers["Origin"] = origin or "https://" + headers["Host"]
        return requests.request(method, live.url + path, headers=headers, timeout=6,
                                allow_redirects=False, **kw)

    def login(email):
        idp.user["email"] = email
        first = call("/ledger")
        assert first.status_code == 302
        r = requests.get(first.headers["Location"], timeout=5, allow_redirects=False)
        redirect = urlsplit(r.headers["Location"])
        assert redirect.hostname == "team.example.org"
        result = call(redirect.path + "?" + redirect.query)
        assert result.status_code == 302 and result.headers["Location"] == "/ledger"
        return result.headers["Set-Cookie"].split(";")[0]

    live.restart, live.call, live.login = restart, call, login
    try:
        yield live
    finally:
        if live.server:
            live.server.shutdown()
            live.server.server_close()
        idp.stop()
        paths.reset_cache()


def create(team, model, slug="ledger"):
    assert cli.main(["publish", str(team.src), "--slug", slug, "--owner", OWNER,
                     "--access", "restricted", "--data-model", model]) == 0
    return team.registry.resolve(slug)


def grant(team, site, groups=None, members=None, visibility="restricted", **fields):
    return site_access.change(site, {"visibility": visibility, "groups": groups or {},
                                    "members": members or {}, "previous": site_access.policies().get(site["site_id"]),
                                    **fields}, team.registry, team.storage, OWNER)


@pytest.mark.parametrize("backend", ["sqlite", "postgres", "mysql"])
def test_private_data_matrix(team, backend, monkeypatch):
    if backend != "sqlite" and not os.environ.get(
            {"mysql": "GOLIVE_MYSQL_DSN", "postgres": "GOLIVE_PG_DSN"}[backend]):
        pytest.skip("isolated SQL service unavailable")
    # main() reloads the config. Use the same fixture for CLI and HTTP.
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    team.cfg.data.backend = backend
    team.cfg.data.templates_table = "team_" + uuid.uuid4().hex[:12]
    site = create(team, "ledger_records")
    create(team, "other_records", "other")
    sid = site["site_id"]
    group = get_group_store()
    gid = group.change("create", OWNER, value="Reviewers")["group_id"]
    group.change("member.add", OWNER, group_id=gid, value=USER)
    grant(team, site, {gid: "submit"})
    team.restart()
    call = team.call
    api = "/api/data/" + sid + "/" + team.cfg.data.templates_table
    public = "/api/data/" + team.cfg.data.templates_table
    assert call(api).status_code == 401
    assert call("/ledger", host="pages").status_code == 404
    assert "ledger" not in call("/", host="pages").text
    outsider = team.login("outside@example.org")
    assert call("/s/" + sid, outsider).status_code == 403
    member = team.login(USER)
    assert api.rsplit("/", 1)[0] in call("/ledger", member).text
    assert call("/ledger", member).headers["Cache-Control"] == "private, no-store"
    assert call(api, member).status_code == 403
    row = {"model_code": "ledger_records", "name": "one", "content": {"note": "登记"}}
    assert call(api, member, "POST", json=[row, dict(row, model_code="other_records")]).status_code == 403
    assert call(api, member, "POST", origin="https://pages.example.org", json=row).status_code == 403
    assert call(public, method="POST", host="pages", json=row).status_code == 403
    response = call(api, member, "POST", json=row)
    assert response.status_code == 201, response.text
    marker = team.storage.site_path(sid).with_name(".publishing")
    marker.write_text("incomplete")
    try:
        assert call(api, member, "POST", json=dict(row, name="pending")).status_code == 403
        assert call(api, team.login(OWNER)).status_code == 403
    finally:
        marker.unlink()
    key = response.json()[0]["id"]
    store = get_template_store()
    assert store.get(key)["model_code"] == "ledger_records"
    assert call(public, host="pages").json() == []
    assert call(public, host="pages").headers["Content-Range"].endswith("/0")
    assert call(public + "?id=eq." + key, method="DELETE", host="pages").json() == []
    assert store.get(key)
    grant(team, site, {gid: "view"})
    assert len(call(api, member).json()) == 1
    assert call(api, member, "POST", json=row).status_code == 403
    grant(team, site, {gid: "view"}, {USER: "edit"})
    detail = api + "?id=eq." + key
    assert call(detail, member, "PATCH", json={"content": {"edited": True}}).status_code == 200
    assert call(detail, member, "PATCH", json={"model_code": "other_records"}).status_code == 403
    assert call(detail, member, "DELETE").status_code == 403
    grant(team, site, {gid: "manage"})
    team.restart()
    assert call(detail, member).json()[0]["content"] == {"edited": True}
    group.change("member.remove", OWNER, group_id=gid, value=USER)
    assert call(detail, member).status_code == 403
    assert call("/ledger", member).status_code == 403
    owner = team.login(OWNER)
    assert call(detail, owner, "DELETE").status_code == 200
    assert store.get(key) is None
    grant(team, site, visibility="authenticated")
    assert call("/ledger", member).status_code == 200
    call("/auth/logout", member)
    assert call(api, member).status_code == 401
    with pytest.raises(ValueError, match="Confirm"):
        grant(team, site, visibility="public")
    grant(team, site, visibility="public", confirm_public=sid)
    assert call("/ledger", host="pages").status_code == 200


def test_private_compatibility(team, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    args = ["publish", str(team.src), "--data-model", "shared"]
    assert cli.main(args + ["--slug", "ledger"]) == 0
    assert cli.main(args + ["--slug", "sibling"]) == 0
    site = team.registry.resolve("ledger")
    with pytest.raises(ValueError, match="shared model"):
        grant(team, site, members={USER: "view"})
    assert cli.main(["publish", str(team.src), "--update", "ledger", "--data-model", "own"]) == 0
    grant(team, site, members={USER: "view"})
    with pytest.raises(ValueError, match="model compatibility"):
        team.storage.rollback(site["site_id"])
    team.src.write_text('<img src="https://cdn.example.org/private.png">')
    assert cli.main(["publish", str(team.src), "--update", "ledger"]) == 1
    assert cli.main(["publish", str(team.src), "--slug", "ref", "--access", "restricted",
                     "--owner", OWNER, "--dry-run", "--json"]) == 1
    assert team.registry.resolve("ref") is None
    team.restart()
    (tmp_path / "site-access" / "policies.db").unlink()
    assert team.call("/ledger").status_code == 503
    assert team.call("/api/data/golive_templates", host="pages").status_code == 503



def test_archive_keeps_bindings_and_requires_groups(team, monkeypatch, tmp_path):
    from golive.core.portability import export_archive, import_archive
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    site = create(team, "protected_notes")
    group = get_group_store()
    gid = group.change("create", OWNER, value="Archive group")["group_id"]
    policy = grant(team, site, {gid: "view"})
    get_template_store().create("protected_notes", "record", content={"important": True})
    archive = str(tmp_path / "private.tar.gz")
    export_archive(archive)
    target = tmp_path / "restored"
    monkeypatch.setenv("GOLIVE_HOME", str(target))
    paths.reset_cache()
    with pytest.raises(ValueError, match="original group state"):
        import_archive(archive, yes=True)
    assert not get_registry().resolve("ledger")
    assert not get_template_store().count("protected_notes")
    # Restore the original group control state separately.
    import shutil
    control = tmp_path / "control"
    control.mkdir()
    shutil.copyfile(tmp_path / "registry.db", control / "management.db")
    monkeypatch.setenv("GOLIVE_STATE_DIR", str(control))
    result = import_archive(archive, yes=True)
    assert result["html_files_written"] == 1, result
    assert site_access.policies()[site["site_id"]] == policy
    assert get_template_store().count("protected_notes") == 1


def test_configuration_and_manifest_boundaries(team, monkeypatch):
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    team.cfg.server.private_base = team.cfg.server.admin_base
    with pytest.raises(ValueError, match="distinct HTTPS"):
        site_access.validate_config(team.cfg)
    team.cfg.server.private_base = "https://team.example.org"
    team.cfg.data.backend = "supabase"
    with pytest.raises(ValueError, match="proxy"):
        site_access.check_private_html(team.src.read_text(), team.cfg)
    team.cfg.auth.provider = "none"
    with pytest.raises(ValueError, match="verified OIDC"):
        site_access.validate_config(team.cfg)


@pytest.mark.parametrize("backend", ["sqlite", "postgres", "mysql"])
def test_private_preflight_checks_existing_pages_and_rows(team, backend, monkeypatch, capsys):
    """A new private site must not take over a shared model or existing rows."""
    if backend != "sqlite" and not os.environ.get(
            {"mysql": "GOLIVE_MYSQL_DSN", "postgres": "GOLIVE_PG_DSN"}[backend]):
        pytest.skip("isolated SQL service unavailable")
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    team.cfg.data.backend = backend
    team.cfg.data.templates_table = "preflight_" + uuid.uuid4().hex[:12]
    args = ["publish", str(team.src), "--slug", "new-site", "--owner", OWNER,
            "--access", "restricted", "--json"]

    def check(model, code):
        def files():
            return {p: p.read_bytes() for p in paths.peek_home().rglob("*") if p.is_file()}

        before = files()
        capsys.readouterr()
        rc = cli.main(args + ["--data-model", model, "--dry-run"])
        result = json.loads(capsys.readouterr().out)
        assert result["code"] == code
        assert (rc == 0) == (code == "ok")
        assert files() == before

    check("unused", "ok")
    assert cli.main(["publish", str(team.src), "--slug", "public-site",
                     "--data-model", "shared,other"]) == 0
    check("free,other", "model_conflict")
    store = get_template_store()
    store.create("historical", "existing row")
    check("historical", "model_conflict")
    check("unused", "ok")
    assert store.count("historical") == 1
    assert not team.registry.resolve("new-site")
    assert cli.main(args + ["--data-model", "shared"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "model_conflict"


def test_private_preflight_does_not_inherit_models_for_static_replacements(team, monkeypatch, capsys):
    monkeypatch.setattr(config, "load_config", lambda **kw: team.cfg)
    create(team, "bound")
    team.src.write_text("<p>Plain HTML without a data layer</p>")
    capsys.readouterr()
    args = ["publish", str(team.src), "--update", "ledger", "--json"]
    assert cli.main(args + ["--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "model_conflict"
    assert cli.main(args + ["--dry-run", "--data-model", "bound"]) == 0
