"""Replay-safe local publish requests. Acquire request lock before site and ACL locks."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3

from golive.backends.storage.local import LocalStorage
from golive.config import get_config
from golive.core import publication as pub, site_access
from golive.core.paths import peek_home


def operation_id(key):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", key):
        raise pub.Blocked("invalid_request_id", next_step="Use a UUID or a short non-secret request ID.")
    return "req-" + pub.digest(key)


@contextlib.contextmanager
def guard(op_id):
    # A process exit releases flock, including an exit without any CLI output.
    import fcntl
    root = peek_home() / "request-locks"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / pub.digest(op_id)[:2]).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def fingerprint(args):
    """Bind user-supplied intent, not timestamps or the auto-advanced link version."""
    source = Path(args.source).expanduser()
    if source.is_file() and source.suffix.lower() in (".html", ".htm"):
        # Use the same bytes for the key and the actual publication.
        raw = source.read_bytes()
        source_hash = hashlib.sha256(raw).hexdigest()
        args.request_html = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    elif source.is_dir():
        from golive.cli import _load_source_html
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            source_hash = pub.digest(_load_source_html(args.source, args.entry, allow_upload=False))
    else:
        with source.open("rb") as stream:
            h = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(block)
            source_hash = h.hexdigest()
    options = {k: getattr(args, k) for k in (
        "update", "slug", "name", "owner", "access", "data_role", "data_model", "entry",
        "style", "compress", "enable_editor", "watermark", "no_watermark", "linked",
        "skip_scan", "skip_content_scan", "port")}
    if not args.linked:
        options["expect"] = args.expect
    return pub.digest(json.dumps([str(source.resolve()), source_hash, options], sort_keys=True))


def _uncommitted(item):
    return pub.failure(item, "interrupted_before_commit",
                       next_step="Retry the same command with the same --request-id.")


def _resolve_pending(item):
    # A caller already holds the request lock. No writer for this key is active.
    if item["stage"] in ("resolve", "access", "prepare"):
        return _uncommitted(item)
    sid = item.get("site_id")
    if (not sid or item["stage"] != "write" or not item.get("previous_sha256")
            or get_config().storage.backend != "local"):
        return pub.uncertain(item, queried=True)
    storage = LocalStorage()
    pending = pub.uncertain(item, queried=True)
    try:
        with storage._write_lock(sid), site_access.guard():
            path = storage.site_path(sid)
            marker = path.with_name(".publishing")
            if pub.version(sid) != item["previous_version"]:
                return pending
            live = hashlib.sha256(path.read_bytes()).hexdigest()
            if not marker.exists():
                return _uncommitted(item) if live == item["previous_sha256"] else pending
            if marker.read_text(encoding="ascii") != item["operation_id"]:
                return pending
            ts = item.get("rollback_snapshot")
            if not ts or not re.fullmatch(r"[0-9_]+", ts):
                return pending
            original = peek_home() / "backups" / sid / (ts + ".html")
            data = original.read_bytes()
            if (hashlib.sha256(data).hexdigest() != item["previous_sha256"]
                    or live not in (item["previous_sha256"], item["proposed_sha256"])):
                return pending
            # The manifest and receipt transaction did not commit. Restore only
            # the verified preimage, never activate uncommitted proposed bytes.
            html = data.decode("utf-8")
            policies = site_access.policies()
            site_access.check_write(sid, html, policies)
            from golive.backends.factory import get_registry
            site = get_registry().get(sid)
            if not site or pub.check(site, html, policies.get(sid)) != item["baseline"]:
                return pending
            storage._replace(html, sid, False)
            marker.unlink()
            original.unlink()
            return _uncommitted(item)
    except (ValueError, OSError, RuntimeError, sqlite3.Error):
        return pending


def status(op_id):
    with guard(op_id):
        row = pub.status(op_id)
        return _resolve_pending(row) if row["status"] == "pending" and row["stage"] != "activation" else row


def claim(args):
    """Return a stored receipt or an operation to run while holding guard()."""
    key = args.request_id
    op_id = operation_id(key)
    signature = fingerprint(args)
    try:
        item = pub.lookup_operation(op_id)
    except pub.Blocked as error:
        if error.code != "operation_not_found":
            raise
        return pub.begin("publish", operation_id=op_id, request_id=key,
                         request_hash=signature, stage="resolve"), None
    if item["request_hash"] != signature:
        raise pub.Blocked("request_conflict", next_step="Use the original inputs or choose a new request ID.")
    if item["status"] != "pending":
        return None, pub.status(op_id)
    state = _resolve_pending(item)
    if state["write_state"] != "not_committed":
        return None, state
    if item.get("site_id"):
        args.update = item["site_id"]
    if item.get("baseline"):
        args.expect = item["baseline"]
    return item, None
