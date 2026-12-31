"""Conditional local writes and durable receipts shared by agents and the server."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3
import uuid

from golive.config import get_config
from golive.core import site_access
from golive.core.paths import peek_home


class Blocked(ValueError):
    def __init__(self, code, **details):
        self.code = code
        self.details = details
        super().__init__(code)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def baseline(site, html, policy, version):
    """Include the publication generation, even for byte-identical republishes."""
    cfg = get_config()
    fields = [site["site_id"], site.get("slug"), site.get("owner"), bool(site.get("editable")),
              digest(html), version, policy, cfg.data.backend, cfg.data.api_base,
              site_access.origins(cfg)]
    return digest(json.dumps(fields, sort_keys=True))


def version(sid):
    path = peek_home() / "registry.db"
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='site_manifests'").fetchone():
            return None
        row = db.execute("SELECT published_at FROM site_manifests WHERE site_id=?", (sid,)).fetchone()
        return row[0] if row else None


def check(site, html, policy, expected=None):
    current = baseline(site, html, policy, version(site["site_id"]))
    if expected and expected != current:
        raise Blocked("baseline_conflict", current_baseline=current,
                      next_step="Run golive diff, reconcile changes and link again.")
    return current


def describe(site, html, policy, port=None):
    cfg = get_config()
    from golive.core.context import resolve_server_port
    local = f"http://localhost:{resolve_server_port(cfg, port)[0]}"
    base = (cfg.server.private_base if policy else cfg.server.public_base) or local
    slug = site.get("slug") or ""
    return dict(site_id=site["site_id"], slug=slug,
                access_url=base.rstrip("/") + "/" + (slug or "s/" + site["site_id"]),
                management_url=(cfg.server.admin_base or cfg.server.public_base or local).rstrip("/") + "/admin",
                environment="production", data_backend=cfg.data.backend,
                access_scope=policy["visibility"] if policy else "public",
                artifact_sha256=digest(html), artifact_kind="published_html")


@contextmanager
def journal():
    home = peek_home()
    home.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(home / "registry.db", timeout=10)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS publication_operations(
            id TEXT PRIMARY KEY, result TEXT NOT NULL)""")
        yield db


def lookup_operation(op_id):
    with journal() as db:
        row = db.execute("SELECT result FROM publication_operations WHERE id=?", (op_id,)).fetchone()
        if not row:
            raise Blocked("operation_not_found")
        return json.loads(row[0])


def begin(operation, *, operation_id=None, **fields):
    item = dict(ok=False, operation=operation, operation_id=operation_id or uuid.uuid4().hex,
                status="pending", write_state="unknown", code="reconcile", **fields)
    with journal() as db:
        db.execute("INSERT INTO publication_operations VALUES (?,?)",
                   (item["operation_id"], json.dumps(item)))
    return item


def save(db, item):
    db.execute("UPDATE publication_operations SET result=? WHERE id=?",
               (json.dumps(item), item["operation_id"]))


def checkpoint(item, stage, **fields):
    """Save the evidence needed to identify this write even across a restart."""
    item.update(stage=stage, **fields)
    with journal() as db:
        save(db, item)


def uncertain(item, *, queried=False):
    hint = "Do not republish. "
    if not queried:
        hint += "Query golive status " + item["operation_id"] + " --json. "
    hint += ("Run golive doctor --site SITE --json and compare the HTML, manifest and version "
             "with the last confirmed receipt. Preserve any .publishing marker. "
             "Restore a consistent backup if the state cannot be verified.")
    return dict(item, ok=False, status="pending", write_state="unknown", code="reconcile",
                next_step=hint)


def failure(item, code, **details):
    return dict(item, ok=False, status="blocked", write_state="not_committed", code=code, **details)


def failed(item, code, **details):
    """Never overwrite a committed receipt after a lost acknowledgement."""
    with journal() as db:
        db.execute("BEGIN IMMEDIATE")
        actual = json.loads(db.execute("SELECT result FROM publication_operations WHERE id=?",
                                       (item["operation_id"],)).fetchone()[0])
        if actual["status"] != "pending":
            return actual
        result = failure(item, code, **details)
        save(db, result)
        return result


def commit(storage, site, html, policy, item, source_type, creating=False,
           port=None, finish=None):
    """Caller holds site lock and access guard. Commit proof with the manifest."""
    sid = site["site_id"]
    site_access.check_write(sid, html, site_access.policies())
    from golive.backends.storage.local import ManifestRollback
    fields = describe(site, html, policy, port)
    before = None if creating else digest(storage.read(sid))
    checkpoint(item, "write", site_id=sid, slug=fields["slug"], previous_sha256=before,
               previous_version=version(sid), proposed_sha256=fields["artifact_sha256"])
    result = dict(item, **fields)
    result.update(ok=True, stage="committed", status="published", code="ok", write_state="committed",
                  checks={"scan": "passed", "publication": "committed"})

    def record(db, manifest):
        result["published_at"] = manifest["published_at"]
        result["baseline"] = baseline(site, html, policy, manifest["published_at"])
        if finish:
            finish(db, result)
        save(db, result)

    def remember_snapshot(snapshot):
        checkpoint(item, "write", rollback_snapshot=snapshot.stem)

    try:
        storage._commit(html, sid, not creating, source_type, record=record,
                        operation_id=item["operation_id"],
                        snapshot_ready=remember_snapshot if item.get("request_id") else None)
    except ManifestRollback as exc:
        # Still holding the writer lock. Verify both sides of the rollback.
        path = storage.site_path(sid)
        if (not path.with_name(".publishing").exists()
                and version(sid) == item["previous_version"]
                and (digest(storage.read(sid)) if path.exists() else None) == before):
            raise Blocked("manifest_failed", stage="manifest",
                          next_step="The previous page state was restored. Check registry.db "
                                    "and available disk space, then run preflight again.") from exc
        raise
    return result


def status(op_id):
    """Finish only a proven commit interrupted before removing its own marker."""
    result = lookup_operation(op_id)
    if result["status"] == "pending":
        return uncertain(result, queried=True)
    sid = result.get("site_id")
    if not sid or result["status"] != "published":
        return result
    from golive.backends.storage.local import LocalStorage
    storage = LocalStorage()
    path = peek_home() / "sites" / sid / "index.html"
    marker = path.with_name(".publishing")
    if not marker.exists():
        return result
    pending = dict(uncertain(result, queried=True), stage="activation")
    try:
        with storage._write_lock(sid), site_access.guard():
            if not marker.exists() or marker.read_text(encoding="ascii") != op_id:
                return result
            if get_config().storage.backend != "local":
                return pending
            html = path.read_bytes().decode("utf-8")
            if digest(html) != result["artifact_sha256"] or version(sid) != result.get("published_at"):
                return pending
            site_access.check_write(sid, html, site_access.policies())
            marker.unlink()
            return result
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return pending
