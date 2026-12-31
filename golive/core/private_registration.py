"""Crash-safe ownership of a first private publication, before a page exists.

The request lock precedes the site lock and the exclusive access guard. A
retry must match the original registration. A matching slug alone is never
authority to reuse, overwrite or delete an existing site.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import re
import sqlite3
import uuid

from golive.config import get_config
from golive.core import publication as pub, site_access
from golive.core.paths import peek_home
from golive.inject import template_api


def _hash(value):
    return pub.digest(json.dumps(value, sort_keys=True))


def uncertain(item):
    sid = item.get("site_id")
    target = sid if isinstance(sid, str) and re.fullmatch("[a-f0-9]{32}", sid) else "SITE"
    return dict(pub.uncertain(item, queried=True), next_step=(
        "Keep the registration and private grants. Check golive list and "
        f"golive access {target} against the original owner, slug and model records. "
        "Do not delete the site or retry with a new request ID."))


def reserved_ids():
    """Read pending first publications once per directory, including pre-ACL rows."""
    path = peek_home() / "registry.db"
    try:
        if not path.is_file():
            return set()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='publication_operations'").fetchone():
                return set()
            return {sid for sid, in db.execute(
                "SELECT json_extract(result,'$.site_id') FROM publication_operations "
                "WHERE json_extract(result,'$.status')='pending' "
                "AND json_extract(result,'$.stage') IN ('register','enrolled','staging','write') "
                "AND json_extract(result,'$.previous_sha256') IS NULL") if sid}
    except (OSError, sqlite3.Error) as exc:
        raise site_access.AccessUnavailable("Publication state unavailable") from exc


def reserved(sid):
    """Block other writers and deletion even before an ACL or marker exists."""
    return sid in reserved_ids()


def check_history(item):
    """No manifest, bindings, backup or competing write for this new ID."""
    sid = item["site_id"]
    if any((peek_home() / "backups" / sid).glob("*.html")):
        raise ValueError("Unexpected snapshot")
    with pub.journal() as db:
        if (db.execute("SELECT 1 FROM site_manifests WHERE site_id=?", (sid,)).fetchone()
                or db.execute("SELECT 1 FROM site_model_bindings WHERE site_id=?", (sid,)).fetchone()
                or db.execute("SELECT 1 FROM publication_operations WHERE id<>? "
                              "AND json_extract(result,'$.site_id')=? "
                              "AND json_extract(result,'$.status')!='blocked'",
                              (item["operation_id"], sid)).fetchone()):
            raise ValueError("Conflicting publication history")


def _check_grants(sid, policy, expected):
    path = peek_home() / "site-access/policies.db"
    events = []
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            events = db.execute("SELECT actor,policy FROM events WHERE site_id=?", (sid,)).fetchall()
    if not policy:
        if events:
            raise ValueError("Missing original grants")
    elif (not (peek_home() / ".protected").is_file() or _hash(policy) != expected
          or events != [("local CLI", json.dumps(policy, sort_keys=True))]):
        raise ValueError("Private grants changed")


def check_intent(item):
    site_access.validate_config(get_config())
    if (item["operation"] != "publish" or item["operation_id"] != "req-" + pub.digest(item["request_id"])
            or item["registration_proof"] != pub.registration_proof(item)):
        raise ValueError("Unverified registration")


def _check_models(sid, policy, registry, storage, current):
    from golive.core.preflight import _has_rows
    cfg = get_config()
    models = policy["models"]
    site_access.check_ownership(sid, models, registry, storage, current)
    if models:
        site_access.require_proxy(cfg)
        if _has_rows(cfg, models, None, require_table=True):
            raise site_access.ModelConflict("New private sites require unused models")


def verify(item, registry, storage, current):
    """Read-only recheck while both locks are held, including just before write."""
    check_intent(item)
    sid = item["site_id"]
    plan = item["registration"]
    path = storage.site_path(sid)
    marker = path.with_name(".publishing")
    if (path.is_symlink() or path.parent.is_symlink() or path.exists() or marker.is_symlink()
            or (marker.exists() and (item["stage"] != "staging"
                or marker.read_bytes() != item["operation_id"].encode("ascii")))):
        raise ValueError("Unexpected page or marker")
    check_history(item)
    site = registry.get(sid)
    policy = current.get(sid)
    if site and _hash(site) != plan["site"]:
        raise ValueError("Site changed")
    if item["slug"] and registry.get_by_slug(item["slug"]) != site:
        raise ValueError("Slug changed")
    if (not site and policy) or (item["stage"] != "register" and not (site and policy)):
        raise ValueError("Incomplete enrollment")
    _check_grants(sid, policy, plan["policy"])
    if policy:
        _check_models(sid, policy, registry, storage, current)
    return site, policy


def register(args, registry, storage, name, html):
    """Check the rendered intent and continue only the missing enrollment steps."""
    from golive.backends.registry.sqlite_manifest import get_manifests

    item = args.operation
    retry = "registration" in item
    sid = item["site_id"] if retry else uuid.uuid4().hex
    created = item["registration"]["created_at"] if retry else datetime.now().isoformat(timespec="microseconds")
    slug = (args.slug or "").strip().lower()
    site = dict(site_id=sid, slug=slug or None, name=name, owner=args.owner, notes="",
                editable=bool(args.enable_editor), maintainers=[], created_at=created, updated_at=created)
    policy = site_access.build_policy({"visibility": args.access, "role": args.data_role},
                                      template_api.model_codes(html))
    site_access.check_private_html(html, get_config())
    plan = dict(created_at=created, site=_hash(site), policy=_hash(policy))
    with storage._write_lock(sid), site_access.guard(exclusive=True):
        current = site_access.policies()
        if retry:
            existing, grants = verify(item, registry, storage, current)
            if plan != item["registration"]:
                raise ValueError("Registration intent changed")
        else:
            if slug and registry.get_by_slug(slug):
                raise pub.Blocked("publish_blocked")
            site_access.check_new_models(sid, policy, registry, storage, current)
            # Create the history tables before recording an empty initial state.
            get_manifests()
            item.update(site_id=sid, slug=slug, registration=plan)
            pub.checkpoint(item, "register", registration_proof=pub.registration_proof(item))
            existing, grants = None, None
        if not grants and retry:
            _check_models(sid, policy, registry, storage, current)
        if not existing:
            existing = registry.create(name=name, slug=slug, owner=args.owner, site_id=sid,
                                       created_at=created, editable=site["editable"])
        if existing != site:
            raise ValueError("Unexpected site identity")
        if not grants:
            site_access.save(sid, policy, "local CLI")
        if item["stage"] == "register":
            pub.checkpoint(item, "enrolled")
        return existing
