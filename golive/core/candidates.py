"""One immutable, access-controlled candidate per site on a local instance."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
import uuid

from golive.backends.factory import get_registry, get_storage
from golive.backends.registry import _records
from golive.config import get_config
from golive.core import publication as pub, site_access
from golive.core.paths import peek_home
from golive.inject import layers_present, template_api
from golive.server import authz


_SCHEMA = """
CREATE TABLE IF NOT EXISTS preview_candidates(
    id TEXT PRIMARY KEY, site_id TEXT NOT NULL, state TEXT NOT NULL,
    metadata TEXT NOT NULL, html TEXT, published_operation TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_preview
    ON preview_candidates(site_id) WHERE state='active';
"""


def supported():
    cfg = get_config()
    if cfg.storage.backend != "local":
        raise pub.Blocked("local_storage_required")
    if not cfg.server.preview_base:
        raise pub.Blocked("preview_setup_required")
    try:
        site_access.validate_config(cfg)
    except ValueError:
        raise pub.Blocked("preview_setup_required") from None


@contextmanager
def read_only(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        yield db


def find(sid=None, cid=None, with_html=False):
    """Lookup must also work before the first preview, without creating tables."""
    path = peek_home() / "registry.db"
    if not path.is_file():
        return None
    with read_only(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='preview_candidates'").fetchone():
            return None
        columns = "metadata,state,published_operation" + (",html" if with_html else "")
        where = "id=?" if cid else "site_id=? AND state='active'"
        row = db.execute(f"SELECT {columns} FROM preview_candidates WHERE {where}", (cid or sid,)).fetchone()
        if row:
            data = json.loads(row["metadata"])
            if (sid and data["site_id"] != sid) or (cid and data["candidate_id"] != cid):
                return None
            data["status"] = row["state"]
            if row["published_operation"]:
                data["published_operation"] = row["published_operation"]
            if with_html:
                data["html"] = row["html"]
            return data


def test_path(cid):
    if not re.fullmatch("[0-9a-f]{32}", cid):
        raise pub.Blocked("candidate_not_found")
    return peek_home() / "preview-data" / (cid + ".db")


def _check_group(gid):
    if not isinstance(gid, str):
        raise pub.Blocked("unknown_review_group")
    if not gid:
        return
    from golive.core.state import inventory
    path = Path(inventory()["management"])
    if path.is_file():
        with read_only(path) as db:
            if (db.execute("SELECT 1 FROM sqlite_master WHERE name='permission_groups'").fetchone()
                    and db.execute("SELECT 1 FROM permission_groups WHERE id=?", (gid,)).fetchone()):
                return
    raise pub.Blocked("unknown_review_group")


def _settings(sid):
    path = peek_home() / "registry.db"
    if path.exists():
        with read_only(path) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='site_policies'").fetchone():
                row = db.execute("SELECT * FROM site_policies WHERE site_id=?", (sid,)).fetchone()
                if row:
                    return _records.policy_from_db(dict(row), sid)
    return {}


def _baseline(site, live, policy):
    sid = site["site_id"]
    cfg = get_config()
    settings = [_settings(sid), vars(cfg.watermark), cfg.data.templates_table]
    return pub.digest(pub.check(site, live, policy) + json.dumps(settings, sort_keys=True))


def _scan(html, dry):
    from golive.security.ai_review import strict_mode_gate
    from golive.security.scanner import run_scan, scan_html
    if not strict_mode_gate(get_config())[0]:
        raise pub.Blocked("missing_ai_config")
    if dry:
        result = scan_html(html)
        passed = not result.blocked
    else:
        passed, result = run_scan(html)
    if not passed:
        raise pub.Blocked("scan_blocked")
    return result


def _validate(html, sid, current):
    cfg = get_config()
    models = template_api.model_codes(html)
    if models and cfg.data.backend != "sqlite":
        raise pub.Blocked("unsupported_preview_data")
    try:
        site_access.check_private_html(html, cfg)
        site_access.check_write(sid, html, current)
    except ValueError:
        raise pub.Blocked("incompatible_content",
                          next_step="Inline resources and keep the approved model bindings.") from None
    return models


def _package(site, source, live, current, model):
    from golive import cli
    from golive.core.publish_utils import check_html_size
    from golive.inject import editor
    sid = site["site_id"]
    if not isinstance(source, str) or not source.strip():
        raise pub.Blocked("empty_source")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    check_html_size(source)
    models = (model or template_api.extract_model_code_from_html(source)
              or template_api.extract_model_code_from_html(live))
    if models or template_api.detect_usage(source):
        if get_config().data.backend != "sqlite":
            raise pub.Blocked("unsupported_preview_data")
        source = template_api.inject_into_html(source, models or "default")
    source = cli._apply_watermark(source, SimpleNamespace(slug=site.get("slug")), _settings(sid))
    if site.get("editable"):
        source = editor.inject_into_html(source, slug=site.get("slug") or sid, site_name=site.get("name", ""))
    models = _validate(check_html_size(source), sid, current)
    if set(models) != set(template_api.model_codes(live)):
        raise pub.Blocked("model_conflict", next_step="Preserve existing model bindings.")
    return source, models


def _stage(site, live, source, actor, group, current, expected, model, dry):
    sid = site["site_id"]
    previous = find(sid)
    production = _baseline(site, live, current.get(sid))
    token = pub.digest(production + (previous["candidate_id"] if previous else ""))
    if expected is not None and expected != token:
        raise pub.Blocked("baseline_conflict", next_step="Refresh the site and preview before replacing it.")
    _check_group(group)
    html, models = _package(site, source, live, current, model)
    scan = _scan(html, dry)
    warnings = len(scan.weak_hits)
    row = pub.describe(site, html, current.get(sid))
    row.update(environment="preview", access_scope="restricted", baseline=token,
               production_baseline=production, production_url=row.pop("access_url"),
               group=group, models=models, injections=layers_present(html), warnings=warnings,
               data_backend="sqlite" if models else "none",
               checks={"package": "passed", "scan": "passed", "ai": "not_called" if dry else "policy",
                       "write": "not_tested" if dry else "committed"})
    if dry:
        # The generated layer can include a timestamp. Only a staged hash is authoritative.
        row.pop("artifact_sha256")
        return dict(row, ok=True, code="ok", status="ready", operation="preflight")
    cid = uuid.uuid4().hex
    row.update(candidate_id=cid, created_by=actor, created_at=datetime.now(timezone.utc).isoformat(),
               access_url=get_config().server.preview_base + "/p/" + cid,
               operation="stage", operation_id=uuid.uuid4().hex, status="active",
               ok=True, code="ok", write_state="committed")
    with pub.journal() as db:
        db.executescript(_SCHEMA)
        db.execute("UPDATE preview_candidates SET state='replaced' WHERE site_id=? AND state='active'", (sid,))
        db.execute("INSERT INTO preview_candidates VALUES(?,?,'active',?,?,NULL)",
                   (cid, sid, json.dumps(row), html))
        db.execute("INSERT INTO publication_operations VALUES (?,?)", (row["operation_id"], json.dumps(row)))
    return row


def _promote(site, live, row, current, storage, actor, dry):
    sid, cid = site["site_id"], row["candidate_id"]
    if row["status"] == "published":
        if dry:
            raise pub.Blocked("candidate_inactive")
        return pub.lookup_operation(row["published_operation"])
    if row["status"] != "active":
        raise pub.Blocked("candidate_inactive")
    html = row["html"]
    if not html or pub.digest(html) != row["artifact_sha256"]:
        raise pub.Blocked("artifact_conflict")
    policy = current.get(sid)
    if _baseline(site, live, policy) != row["production_baseline"]:
        raise pub.Blocked("baseline_conflict", next_step="Create and review a new preview.")
    if _validate(html, sid, current) != row["models"]:
        raise pub.Blocked("model_conflict")
    scan = _scan(html, dry)
    warnings = len(scan.weak_hits)
    if dry:
        return dict(pub.describe(site, html, policy), operation="preflight", candidate_id=cid,
                    ok=True, status="ready", code="ok", warnings=warnings,
                    checks={"scan": "passed", "ai": "not_called", "write": "not_tested"})
    item = pub.begin("promote", candidate_id=cid, site_id=sid, actor=actor, warnings=warnings)

    def finish(db, result):
        changed = db.execute("UPDATE preview_candidates SET state='published',published_operation=? "
                             "WHERE id=? AND state='active'", (result["operation_id"], cid))
        if get_config().registry.backend in ("", "sqlite"):
            db.execute("UPDATE sites SET updated_at=? WHERE site_id=?", (result["published_at"], sid))
        if changed.rowcount != 1:
            raise pub.Blocked("candidate_inactive")

    try:
        result = pub.commit(storage, site, html, policy, item, "file", finish=finish)
    except (Exception, KeyboardInterrupt):
        actual = pub.lookup_operation(item["operation_id"])
        if actual["ok"]:
            if storage.site_path(sid).with_name(".publishing").exists():
                return dict(item, next_step="Run golive status with this operation_id to verify activation.")
            return actual
        try:
            still_original = storage.read(sid) == live
        except OSError:
            return item
        if still_original:
            return pub.failed(item, "commit_failed", next_step="Check storage and retry this candidate.")
        return item
    from golive.cli import _record_scan
    from golive.core.audit import record
    _record_scan(html, scan, sid)
    record(actor, "preview.promote", slug=site.get("slug") or sid,
           detail={"candidate_id": cid, "operation_id": item["operation_id"]})
    return result


def _discard(row, actor):
    cid = row["candidate_id"]
    state = "discarded" if row["status"] == "active" else row["status"]
    result = dict(ok=True, code="ok", status=state, candidate_id=cid, site_id=row["site_id"],
                  operation="discard", operation_id=uuid.uuid4().hex, actor=actor)
    with pub.journal() as db:
        db.execute("UPDATE preview_candidates SET state=?,html=NULL WHERE id=?", (state, cid))
        db.execute("INSERT INTO publication_operations VALUES (?,?)", (result["operation_id"], json.dumps(result)))
    test_path(cid).unlink(missing_ok=True)
    return result


def execute(action, ref, identity, *, cid=None, source=None, group="", model="",
            expected=None, dry=False, previous_id=None):
    """Host operators explicitly pass a superadmin identity. HTTP uses the session only."""
    supported()
    if not identity:
        raise pub.Blocked("forbidden")
    from golive.core.preflight import lookup
    site = lookup(ref, get_config()) if dry else get_registry().resolve(ref)
    if not site:
        raise pub.Blocked("site_not_found")
    sid = site["site_id"]
    actor = identity.email or "(operator)"
    storage = get_storage()
    if dry:
        if not identity.is_superadmin:
            raise pub.Blocked("forbidden")
        path = peek_home() / "sites" / sid / "index.html"
        if path.with_name(".publishing").exists():
            raise pub.Blocked("content_unavailable")
        live = path.read_text(encoding="utf-8")
        if action == "stage":
            return _stage(site, live, source, actor, group, site_access.policies(), expected, model, True)
        if action != "promote":
            raise pub.Blocked("invalid_operation")
        row = find(sid, cid, True) if cid else None
        if not row:
            raise pub.Blocked("candidate_not_found")
        return _promote(site, live, row, site_access.policies(), storage, actor, True)
    with storage._write_lock(sid), site_access.guard():
        site = get_registry().get(sid)
        if not site:
            raise pub.Blocked("site_not_found")
        allowed = authz.can_edit_meta if action == "promote" else authz.can_rollback
        if not allowed(identity, site):
            raise pub.Blocked("forbidden")
        if action == "stage":
            if previous_id is not None and previous_id != (find(sid) or {}).get("candidate_id", ""):
                raise pub.Blocked("baseline_conflict")
            return _stage(site, storage.read(sid), source, actor, group, site_access.policies(),
                          expected, model, False)
        if action != "candidate" and not cid:
            raise pub.Blocked("candidate_not_found")
        row = find(sid, cid, action == "promote")
        if not row:
            raise pub.Blocked("candidate_not_found")
        if action == "candidate":
            return row
        # A drawer action targets the displayed active version. Archival
        # cleanup and historical receipt lookup are separate CLI operations.
        if previous_id is not None and row["status"] != "active":
            if action == "discard" or find(sid):
                raise pub.Blocked("candidate_inactive")
            if action == "promote" and row["status"] == "published":
                receipt = pub.lookup_operation(row["published_operation"])
                if pub.version(sid) != receipt.get("published_at"):
                    raise pub.Blocked("baseline_conflict")
        if action == "discard":
            return _discard(row, actor)
        if action == "promote":
            if row["status"] == "published" and storage.site_path(sid).with_name(".publishing").exists():
                return dict(ok=False, code="reconcile", operation="promote", candidate_id=cid, site_id=sid,
                            operation_id=row["published_operation"], status="pending", write_state="unknown")
            return _promote(site, storage.read(sid), row, site_access.policies(), storage, actor, False)
        raise pub.Blocked("invalid_operation")
