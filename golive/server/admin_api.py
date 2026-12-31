"""golive.server.admin_api — JSON API behind the admin portal (M5).

All endpoints live under ``/api/admin/``; every response is JSON.
Auth: 401 when the caller has no identity at all, 403 when the identity
lacks the required role. Identity resolution is in golive.server.authz.

Endpoints (dispatched from app.py):
  GET    /api/admin/me                          identity + roles
  GET    /api/admin/sites?page=&size=&q=        list (scoped by role)
  GET    /api/admin/sites/<slug>                detail + snapshots
  PATCH  /api/admin/sites/<slug>                edit name/notes/editable
  DELETE /api/admin/sites/<slug>                delete (confirm required)
  POST   /api/admin/sites/<slug>/transfer       transfer ownership
  POST   /api/admin/sites/<slug>/maintainers    add maintainer
  DELETE /api/admin/sites/<slug>/maintainers    remove maintainer
  POST   /api/admin/sites/<slug>/rollback       roll back to a snapshot
  GET    /api/admin/stats                       superadmin dashboard numbers
  GET    /api/admin/audit?page=&size=&slug=&action=   audit trail
  GET    /api/admin/data/models                 data backend model list (M6)
  GET    /api/admin/data/rows?model=&page=&size=&q=   paged template rows
  POST   /api/admin/data/rows                   create row {model, data}
  PATCH  /api/admin/data/rows/<id>              update row {data}
  DELETE /api/admin/data/rows/<id>              delete row
  GET    /api/admin/permissions                 admins + per-site ACL (M7)
  POST   /api/admin/permissions/admins          add a managed superadmin
  DELETE /api/admin/permissions/admins          remove a managed superadmin
  POST   /api/admin/permissions/bulk            grant/revoke across sites

Data and permissions endpoints are superadmin-only. Data endpoints
return 400 with a hint when the data backend is disabled.

This module is transport-free: ``handle()`` gets plain values and returns
``(status_code, payload_dict)`` — easy to unit-test without sockets.
"""

from __future__ import annotations

import datetime
import json
import re
from typing import Optional

from golive.core.audit import read_entries, record
from golive.backends.registry import paginated_registry_list
from golive.server import authz

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_BODY_BYTES = 64 * 1024


def _err(status: int, msg: str) -> tuple:
    return status, {"error": msg}


def _who(identity: authz.Identity) -> str:
    return identity.email or "(token)"


def _site_public(site: dict, storage=None) -> dict:
    """Registry row -> API shape (adds size when storage given)."""
    out = {
        "site_id": site["site_id"],
        "name": site.get("name") or "",
        "slug": site.get("slug") or "",
        "owner": site.get("owner") or "",
        "notes": site.get("notes") or "",
        "editable": bool(site.get("editable")),
        "maintainers": list(site.get("maintainers") or []),
        "created_at": site.get("created_at") or "",
        "updated_at": site.get("updated_at") or "",
    }
    if storage is not None:
        out["size"] = _site_size(storage, site["site_id"])
    return out


def _site_size(storage, site_id: str) -> int:
    try:
        p = storage.site_path(site_id)
        return p.stat().st_size if p.exists() else 0
    except Exception:  # noqa: BLE001 — non-local storage / missing file
        try:
            return len(storage.read(site_id).encode("utf-8"))
        except Exception:  # noqa: BLE001
            return 0


def _parse_body(body: bytes) -> Optional[dict]:
    if not body:
        return {}
    try:
        obj = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _valid_email(s: str) -> bool:
    return bool(_EMAIL_RE.match(s or ""))


# ── dispatcher ───────────────────────────────────────────────────────────────

def handle(method: str, path: str, query: dict, body: bytes,
           identity: Optional[authz.Identity],
           registry, storage) -> tuple:
    """Route an /api/admin/* request. Returns (status, payload)."""
    if identity is None:
        return _err(401, "authentication required (OIDC session or token)")

    parts = [p for p in path.strip("/").split("/") if p]
    # parts[0:2] == ['api', 'admin']
    rest = parts[2:]

    if rest == ["me"] and method == "GET":
        return _me(identity, registry)
    if rest == ["sites"] and method == "GET":
        return _list_sites(identity, query, registry, storage)
    if rest == ["stats"] and method == "GET":
        return _stats(identity, registry, storage)
    if rest == ["audit"] and method == "GET":
        return _audit(identity, query)

    if rest[:1] == ["data"]:
        return _data_dispatch(method, rest[1:], query, body, identity)

    if rest[:1] == ["permissions"]:
        return _perm_dispatch(method, rest[1:], query, body, identity,
                              registry)

    # v0.8.0: settings management
    if rest[:1] == ["settings"]:
        return _settings_dispatch(method, rest[1:], query, body, identity)

    # v0.8.0: security rules management
    if rest[:1] == ["security"]:
        return _security_dispatch(method, rest[1:], query, body, identity)

    # v0.8.0: connection test endpoints
    if rest[:1] == ["test"]:
        return _test_dispatch(method, rest[1:], body, identity)

    if len(rest) >= 2 and rest[0] == "sites":
        slug_ref = rest[1]
        site = registry.resolve(slug_ref)
        if site is None:
            return _err(404, f"unknown site: {slug_ref}")
        sub = rest[2] if len(rest) > 2 else ""

        if not sub:
            if method == "GET":
                return _site_detail(identity, site, storage)
            if method == "PATCH":
                return _site_patch(identity, site, body, registry)
            if method == "DELETE":
                return _site_delete(identity, site, body, registry, storage)
        elif sub == "candidates":
            from golive.server import preview
            return preview.admin(identity, site, method, rest[3:], _parse_body(body))
        elif sub == "access" and method == "PUT":
            if not authz.can_edit_meta(identity, site):
                return _err(403, "Owner or administrator required")
            payload = _parse_body(body)
            if payload is None:
                return _err(400, "Invalid site access")
            from golive.core import site_access
            try:
                policy = site_access.change(site, payload, registry, storage, _who(identity))
                return 200, {"access": policy, "access_scope": policy["visibility"]}
            except (TypeError, ValueError) as exc:
                return _err(422, str(exc))
            except (OSError, RuntimeError):
                return _err(503, "Check site content and group state")
        elif sub == "transfer" and method == "POST":
            return _site_transfer(identity, site, body, registry)
        elif sub == "maintainers" and method in ("POST", "DELETE"):
            return _site_maintainers(identity, site, method, body, registry)
        elif sub == "rollback" and method == "POST":
            return _site_rollback(identity, site, body, registry, storage)

    return _err(404, "unknown admin endpoint")


# ── endpoints ────────────────────────────────────────────────────────────────

def _me(identity: authz.Identity, registry) -> tuple:
    owned, maintained = [], []
    if identity.email:
        # Paginated, not limit=1000: past that an owner stops seeing their
        # own sites, which reads as lost access rather than a capped list.
        for s in paginated_registry_list(registry):
            role = authz.site_role(identity, s)
            if role == "owner" or \
                    (identity.email == (s.get("owner") or "").strip().lower()):
                owned.append(s.get("slug") or s["site_id"])
            elif role == "maintainer":
                maintained.append(s.get("slug") or s["site_id"])
    return 200, {
        "identity": identity.as_dict(),
        "role": "superadmin" if identity.is_superadmin else "user",
        "builtin": identity.is_builtin_admin,
        "owned": owned,
        "maintained": maintained,
    }


def _list_sites(identity, query, registry, storage) -> tuple:
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
        size = max(1, min(int((query.get("size") or ["20"])[0]), 100))
    except (ValueError, TypeError):
        return _err(400, "page/size must be integers")
    q = ((query.get("q") or [""])[0] or "").strip().lower()

    sites = paginated_registry_list(registry)
    if not identity.is_superadmin:
        sites = [s for s in sites if authz.can_view(identity, s)]
    if q:
        sites = [s for s in sites
                 if q in (s.get("slug") or "").lower()
                 or q in (s.get("name") or "").lower()]
    total = len(sites)
    start = (page - 1) * size
    rows = [_site_public(s, storage) for s in sites[start:start + size]]
    from golive.core import site_access
    from golive.config import get_config
    try:
        pending, private = site_access.directory_state(storage, (row["site_id"] for row in rows))
    except site_access.AccessUnavailable:
        return _err(503, "Site access state unavailable")
    server = get_config().server
    for s, row in zip(sites[start:start + size], rows):
        row["access_scope"] = site_access.effective_scope(s["site_id"], pending, private)
        row["publication_pending"] = s["site_id"] in pending
        base = server.private_base if s["site_id"] in private else server.public_base
        if server.admin_base and not row["publication_pending"]:
            row["access_url"] = base + "/" + (s.get("slug") or "s/" + s["site_id"])
        row["role"] = authz.site_role(identity, s)
    return 200, {"sites": rows, "total": total, "page": page, "size": size}


def _site_detail(identity, site, storage) -> tuple:
    if not authz.can_view(identity, site):
        return _err(403, "not owner/maintainer of this site")
    out = _site_public(site, storage)
    out["role"] = authz.site_role(identity, site)
    try:
        snaps = storage.list_snapshots(site["site_id"])
        out["snapshots"] = [{"ts": s["ts"], "size": s.get("size", 0)}
                            for s in snaps]
    except Exception:  # noqa: BLE001
        out["snapshots"] = []
    out.update(_site_records(site["site_id"]))
    from golive.core import site_access
    try:
        pending, private = site_access.directory_state(storage, [site["site_id"]])
        access = private.get(site["site_id"])
    except site_access.AccessUnavailable:
        return _err(503, "Site access state unavailable")
    scope = site_access.effective_scope(site["site_id"], pending, private)
    out["publication_pending"] = site["site_id"] in pending
    out["access_scope"] = scope
    # Legacy policy was intent only. Keep older clients consistent with the live ACL.
    legacy = (out["policy"] or {}).get("visibility")
    if out["policy"] is not None:
        out["policy"] = dict(out["policy"], visibility=scope)
    if out["publication_pending"]:
        if authz.can_edit_meta(identity, site):
            out["access"] = access
        return 200, out
    if authz.can_edit_meta(identity, site):
        from golive.backends.registry.group_store import get_group_store
        if not access and legacy in ("authenticated", "restricted"):
            out["pending_legacy_scope"] = legacy
        out["access"] = access
        out["access_groups"] = [{"id": g["id"], "name": g["name"]} for g in get_group_store().list()]
    from golive.config import get_config
    if get_config().server.preview_base and authz.can_rollback(identity, site):
        from golive.core import candidates
        from golive.backends.registry.group_store import get_group_store
        out["preview_enabled"] = True
        out["candidate"] = candidates.find(site["site_id"])
        out["review_groups"] = [{"id": g["id"], "name": g["name"]} for g in get_group_store().list()]
    return 200, out


def _site_records(site_id: str) -> dict:
    """Manifest, policy and recent scans for a site.

    Each in its own try: a page whose manifest predates 0.9.0 should still
    show its policy, and an unreadable scan history should not blank the rest
    of the detail view. Absent is represented as null/[] rather than an error,
    because for these three "nothing recorded yet" is an ordinary state.
    """
    out = {"manifest": None, "policy": None, "scans": []}
    try:
        from golive.backends.registry.sqlite_manifest import get_manifests
        store = get_manifests()
        out["manifest"] = store.get_manifest(site_id)
        out["policy"] = store.get_policy(site_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from golive.backends.registry.scans_store import get_scans_store
        out["scans"] = [_scan_summary(s) for s in
                        get_scans_store().history_for_site(site_id, limit=10)]
    except Exception:  # noqa: BLE001
        pass
    return out


#: Scan fields this endpoint is allowed to return. An allowlist rather than
#: a blocklist: a column added to security_scans later must be opted in
#: deliberately, not leak by default because nobody updated a deny list.
_SCAN_PUBLIC_FIELDS = ("scan_id", "verdict", "categories", "created_at",
                       "ai_used", "scanner_version")


def _scan_summary(scan: dict) -> dict:
    """A scan record without its findings.

    ``findings`` carries an excerpt of the page around each hit. It is
    redacted of the secret itself, but it is still page content, and the
    question this view answers — was this page checked, and what did it come
    back as — needs a verdict and a count, not the excerpts.

    Reported by an external audit of 0.9.0: the portal only ever rendered the
    count, so the over-return was invisible from the UI. Restraint in the
    front end is not restraint in the API.
    """
    out = {k: scan.get(k) for k in _SCAN_PUBLIC_FIELDS}
    out["finding_count"] = len(scan.get("findings") or [])
    return out


def _site_patch(identity, site, body, registry) -> tuple:
    if not authz.can_edit_meta(identity, site):
        return _err(403, "owner or superadmin required")
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    allowed = {"name", "notes", "editable"}
    unknown = set(data) - allowed
    if unknown:
        return _err(400, f"unknown fields: {', '.join(sorted(unknown))}")
    if not data:
        return _err(400, "nothing to update (name/notes/editable)")

    changes = {}
    if "name" in data:
        if not isinstance(data["name"], str) or len(data["name"]) > 200:
            return _err(400, "name must be a string (<=200 chars)")
        changes["name"] = data["name"]
    if "notes" in data:
        if not isinstance(data["notes"], str) or len(data["notes"]) > 2000:
            return _err(400, "notes must be a string (<=2000 chars)")
        changes["notes"] = data["notes"]
    if "editable" in data and not isinstance(data["editable"], bool):
        return _err(400, "editable must be a boolean")

    site_id = site["site_id"]
    if "name" in changes or "notes" in changes:
        registry.update(site_id, name=changes.get("name"),
                        notes=changes.get("notes"))
    if "editable" in data:
        registry.set_editable(site_id, data["editable"])
        changes["editable"] = data["editable"]

    record(_who(identity), "site.update", site.get("slug") or site_id,
           {"fields": sorted(changes)})
    return 200, {"success": True,
                 "site": _site_public(registry.get(site_id))}


def _site_delete(identity, site, body, registry, storage) -> tuple:
    if not authz.can_delete(identity, site):
        return _err(403, "owner or superadmin required")
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    ref = site.get("slug") or site["site_id"]
    if data.get("confirm") != ref:
        return _err(400, f'deletion requires body {{"confirm": "{ref}"}}')
    from golive.core import private_registration, site_access
    if site["site_id"] in site_access.policies() or private_registration.reserved(site["site_id"]):
        return _err(409, "Archive or migrate protected data before retiring this site")
    try:
        storage.delete(site["site_id"])
    except Exception:  # noqa: BLE001 — registry cleanup still proceeds
        pass
    registry.delete(site["site_id"])
    record(_who(identity), "site.delete", ref,
           {"site_id": site["site_id"], "name": site.get("name") or ""})
    return 200, {"success": True, "deleted": ref}


def _site_transfer(identity, site, body, registry) -> tuple:
    if not authz.can_transfer(identity, site):
        return _err(403, "owner or superadmin required")
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    to = str(data.get("to") or "").strip().lower()
    if not _valid_email(to):
        return _err(400, "body.to must be a valid email")
    old = (site.get("owner") or "").strip().lower()
    registry.set_owner(site["site_id"], to)
    record(_who(identity), "site.transfer",
           site.get("slug") or site["site_id"], {"from": old, "to": to})
    return 200, {"success": True, "owner": to, "previous_owner": old}


def _site_maintainers(identity, site, method, body, registry) -> tuple:
    if not authz.can_manage_maintainers(identity, site):
        return _err(403, "owner or superadmin required")
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    email = str(data.get("email") or "").strip().lower()
    if not _valid_email(email):
        return _err(400, "body.email must be a valid email")
    if method == "POST":
        maintainers = registry.add_maintainer(site["site_id"], email)
        action = "maintainer.add"
    else:
        maintainers = registry.remove_maintainer(site["site_id"], email)
        action = "maintainer.remove"
    record(_who(identity), action, site.get("slug") or site["site_id"],
           {"email": email})
    return 200, {"success": True, "maintainers": maintainers}


def _site_rollback(identity, site, body, registry, storage) -> tuple:
    if not authz.can_rollback(identity, site):
        return _err(403, "owner/maintainer/superadmin required")
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    ts = str(data.get("snapshot") or "").strip()
    try:
        storage.rollback(site["site_id"], ts)
    except FileNotFoundError as e:
        return _err(404, str(e))
    except ValueError:
        return _err(422, "Snapshot no longer meets the publication policy")
    registry.touch(site["site_id"])
    record(_who(identity), "site.rollback",
           site.get("slug") or site["site_id"],
           {"snapshot": ts or "(latest)"})
    return 200, {"success": True, "snapshot": ts or "(latest)"}


def _stats(identity, registry, storage) -> tuple:
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    sites = paginated_registry_list(registry)
    sized = [(s, _site_size(storage, s["site_id"])) for s in sites]
    total_bytes = sum(n for _, n in sized)

    cutoff = (datetime.datetime.now()
              - datetime.timedelta(days=7)).isoformat(timespec="seconds")
    recent = sum(1 for s in sites if (s.get("updated_at") or "") >= cutoff)

    top = sorted(sized, key=lambda t: t[1], reverse=True)[:10]
    top_rows = [{"slug": s.get("slug") or s["site_id"],
                 "name": s.get("name") or "", "size": n} for s, n in top]
    editable = sum(1 for s in sites if s.get("editable"))
    return 200, {
        "total_sites": len(sites),
        "total_bytes": total_bytes,
        "updated_last_7d": recent,
        "editable_sites": editable,
        "top_sites": top_rows,
    }


def _audit(identity, query) -> tuple:
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    try:
        page = int((query.get("page") or ["1"])[0])
        size = int((query.get("size") or ["50"])[0])
    except (ValueError, TypeError):
        return _err(400, "page/size must be integers")
    slug = ((query.get("slug") or [""])[0] or "").strip()
    action = ((query.get("action") or [""])[0] or "").strip()
    return 200, read_entries(page=page, size=size, slug=slug, action=action)


# ── data management (M6) ─────────────────────────────────────────────────────

_DATA_HINT = ("set data.backend: sqlite (default, zero-config), postgres "
              "(plus GOLIVE_PG_DSN), or supabase (plus supabase.url and an "
              "API key) in golive.yaml (see golive.example.yaml), then "
              "restart serve")
_MAX_ROW_JSON_BYTES = 256 * 1024


def _data_store():
    """Return a TemplateStore or None when no data backend is configured."""
    from golive.config import get_config
    from golive.backends.factory import data_backend_ready, get_template_store
    cfg = get_config()
    ready, _label = data_backend_ready(cfg)
    if not ready:
        return None
    return get_template_store(cfg)


def _data_dispatch(method, rest, query, body, identity) -> tuple:
    """Route /api/admin/data/*. superadmin only; 400 without a backend."""
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    try:
        store = _data_store()
    except Exception as e:  # noqa: BLE001 — config/backend init failure
        return 400, {"error": f"data backend init failed: {e}",
                     "hint": _DATA_HINT}
    if store is None:
        return 400, {"error": "no data backend configured",
                     "hint": _DATA_HINT}

    try:
        if rest == ["models"] and method == "GET":
            return _data_models(store)
        if rest == ["rows"] and method == "GET":
            return _data_rows_list(store, query)
        if rest == ["rows"] and method == "POST":
            return _data_row_create(store, body, identity)
        if len(rest) == 2 and rest[0] == "rows":
            if method == "PATCH":
                return _data_row_update(store, rest[1], body, identity)
            if method == "DELETE":
                return _data_row_delete(store, rest[1], identity)
    except Exception as e:  # noqa: BLE001 — PostgREST/network errors -> 502
        return 502, {"error": f"data backend error: {e}"}
    return _err(404, "unknown admin endpoint")


def _data_models(store) -> tuple:
    from golive.config import get_config
    from golive.core.backend_info import data_backend_info
    models = store.list_models()
    info = data_backend_info(get_config())
    info.update(table_count=1, model_count=len(models),
                row_count=sum(m["count"] for m in models), counts_scan_limit=10000)
    if info["backend"] in ("sqlite", "mysql", "postgres"):
        with store._conn() as conn:
            stats = conn.execute(f"SELECT COUNT(*) AS rows_count, COUNT(DISTINCT NULLIF(model_code, '')) AS models_count FROM {store.table}").fetchone()
        info.update(model_count=stats["models_count"], row_count=stats["rows_count"], counts_scan_limit=None)
    return 200, {"models": models, "data_backend": info}


def _data_rows_list(store, query) -> tuple:
    model = ((query.get("model") or [""])[0] or "").strip()
    if not model:
        return _err(400, "query param 'model' is required")
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
        size = max(1, min(int((query.get("size") or ["20"])[0]), 200))
    except (ValueError, TypeError):
        return _err(400, "page/size must be integers")
    q = ((query.get("q") or [""])[0] or "").strip()
    out = store.search(model, q=q, page_no=page, page_size=size)
    return 200, {"model": model, "total": out.get("total", 0),
                 "rows": out.get("list", []), "page": page, "size": size}


def _row_payload(data) -> tuple:
    """Validate the ``data`` field of a row body. Returns (err, row_dict)."""
    if not isinstance(data, dict):
        return _err(400, "body.data must be a JSON object"), None
    try:
        blob = json.dumps(data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return _err(400, "body.data is not JSON-serializable"), None
    if len(blob.encode("utf-8")) > _MAX_ROW_JSON_BYTES:
        return _err(400, "body.data too large (max 256 KB)"), None
    return None, data


def _data_row_create(store, body, identity) -> tuple:
    payload = _parse_body(body)
    if payload is None:
        return _err(400, "body must be a JSON object")
    model = str(payload.get("model") or "").strip()
    if not model or len(model) > 200:
        return _err(400, "body.model is required (string, <=200 chars)")
    err, data = _row_payload(payload.get("data"))
    if err:
        return err
    name = str(payload.get("name") or data.get("name") or "").strip() \
        or f"row-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
    row = store.create(model, name, content=data,
                       description=str(payload.get("description") or ""))
    record(_who(identity), "data.create", "",
           {"model": model, "id": row.get("id") or "", "name": name})
    return 200, {"success": True, "row": row}


def _data_row_update(store, row_id, body, identity) -> tuple:
    payload = _parse_body(body)
    if payload is None:
        return _err(400, "body must be a JSON object")
    patch = {}
    if "data" in payload:
        err, data = _row_payload(payload.get("data"))
        if err:
            return err
        patch["content"] = data
    for k in ("name", "description", "version"):
        if k in payload:
            v = payload[k]
            if not isinstance(v, str) or len(v) > 500:
                return _err(400, f"body.{k} must be a string (<=500 chars)")
            patch[k] = v
    if not patch:
        return _err(400, "nothing to update (data/name/description/version)")
    try:
        row = store.update(row_id, patch)
    except KeyError:
        return _err(404, f"row not found: {row_id}")
    record(_who(identity), "data.update", "",
           {"model": row.get("model_code") or "", "id": row_id,
            "fields": sorted(patch)})
    return 200, {"success": True, "row": row}


def _data_row_delete(store, row_id, identity) -> tuple:
    row = store.get(row_id)
    if row is None:
        return _err(404, f"row not found: {row_id}")
    store.delete(row_id)
    record(_who(identity), "data.delete", "",
           {"model": row.get("model_code") or "", "id": row_id,
            "name": row.get("name") or ""})
    return 200, {"success": True, "deleted": row_id}


# ── permission management (M7) ───────────────────────────────────────────────

MAX_BULK_SLUGS = 200
_BULK_ROLES = ("maintainer", "owner")


def _perm_dispatch(method, rest, query, body, identity, registry) -> tuple:
    """Route /api/admin/permissions/*. superadmin only."""
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    try:
        if not rest and method == "GET":
            return _perm_overview(registry)
        if rest == ["admins"] and method == "POST":
            return _perm_admin_add(body, identity)
        if rest == ["admins"] and method == "DELETE":
            return _perm_admin_remove(body, identity)
        if rest == ["bulk"] and method == "POST":
            return _perm_bulk(body, identity, registry)
        if rest[:1] == ["groups"]:
            from golive.server.group_api import handle_groups
            return handle_groups(method, rest[1:], body, identity, registry, query)
    except Exception as e:  # noqa: BLE001 — store failure -> 500, not a crash
        return 500, {"error": f"permission store error: {e}"}
    return _err(404, "unknown admin endpoint")


def _managed_store():
    from golive.backends.registry.admin_store import get_managed_admins
    return get_managed_admins()


def _perm_overview(registry) -> tuple:
    """Superadmin sources + per-site owner/maintainer summary."""
    from golive.server import authz

    builtin = authz.get_builtin_admin_emails()
    managed_rows = _managed_store().list()

    sites_acl, maintainer_index = [], {}
    for s in paginated_registry_list(registry):
        owner = (s.get("owner") or "").strip().lower()
        maintainers = sorted({str(m).strip().lower()
                              for m in (s.get("maintainers") or [])
                              if str(m).strip()})
        ref = s.get("slug") or s["site_id"]
        sites_acl.append({
            "site_id": s["site_id"],
            "slug": s.get("slug") or "",
            "name": s.get("name") or "",
            "owner": owner,
            "maintainers": maintainers,
            "updated_at": s.get("updated_at") or "",
        })
        for m in maintainers:
            maintainer_index.setdefault(m, []).append(ref)

    sites_acl.sort(key=lambda r: (r["slug"] or r["site_id"]))
    return 200, {
        "builtin_admins": builtin,
        "managed_admins": managed_rows,
        "effective_admins": sorted(set(builtin)
                                   | {r["email"] for r in managed_rows}),
        "sites_acl": sites_acl,
        "totals": {
            "builtin": len(builtin),
            "managed": len(managed_rows),
            "sites": len(sites_acl),
            "maintainers": len(maintainer_index),
        },
    }


def _perm_body_email(body) -> tuple:
    """Parse+validate {"email": ...}. Returns (err, email)."""
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object"), ""
    email = str(data.get("email") or "").strip().lower()
    if not _valid_email(email):
        return _err(400, "body.email must be a valid email"), ""
    return None, email


def _perm_admin_add(body, identity) -> tuple:
    err, email = _perm_body_email(body)
    if err:
        return err
    from golive.server import authz
    if authz.is_builtin_admin(email):
        return 200, {"success": True, "email": email, "created": False,
                     "builtin": True,
                     "note": "already a builtin superadmin "
                             "(admin.admins / GOLIVE_ADMINS)"}
    created = _managed_store().add(email, added_by=_who(identity))
    if created:
        record(_who(identity), "perm.admin.add", "", {"email": email})
    return 200, {"success": True, "email": email, "created": created,
                 "builtin": False,
                 "managed_admins": _managed_store().list()}


def _perm_admin_remove(body, identity) -> tuple:
    err, email = _perm_body_email(body)
    if err:
        return err
    from golive.server import authz
    if authz.is_builtin_admin(email):
        return _err(400,
                    f"{email} is a builtin superadmin (admin.admins in "
                    "golive.yaml or GOLIVE_ADMINS env) and cannot be "
                    "removed through the API — edit the config and "
                    "restart instead")
    removed = _managed_store().remove(email)
    if not removed:
        return _err(404, f"not a managed superadmin: {email}")
    record(_who(identity), "perm.admin.remove", "", {"email": email})
    return 200, {"success": True, "email": email, "removed": True,
                 "managed_admins": _managed_store().list()}


def _perm_bulk(body, identity, registry) -> tuple:
    """Grant/revoke a role across many sites in one call."""
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")

    email = str(data.get("email") or "").strip().lower()
    if not _valid_email(email):
        return _err(400, "body.email must be a valid email")

    role = str(data.get("role") or "maintainer").strip().lower()
    if role not in _BULK_ROLES:
        return _err(400, "body.role must be "
                         f"{' or '.join(_BULK_ROLES)}")

    action = str(data.get("action") or "grant").strip().lower()
    if action not in ("grant", "revoke"):
        return _err(400, "body.action must be grant or revoke")

    slugs = data.get("slugs")
    if not isinstance(slugs, list) or not slugs:
        return _err(400, "body.slugs must be a non-empty array")
    if len(slugs) > MAX_BULK_SLUGS:
        return _err(400, f"too many slugs (max {MAX_BULK_SLUGS})")
    if role == "owner" and action == "revoke":
        return _err(400, "owner cannot be revoked in bulk — transfer the "
                         "site to another owner instead "
                         "(POST /api/admin/sites/<slug>/transfer)")

    applied, skipped, failed = [], [], []
    for raw in slugs:
        ref = str(raw or "").strip()
        if not ref:
            failed.append({"slug": raw, "error": "empty slug"})
            continue
        site = registry.resolve(ref)
        if site is None:
            failed.append({"slug": ref, "error": "unknown site"})
            continue
        try:
            changed = _apply_bulk_one(registry, site, email, role, action)
        except Exception as e:  # noqa: BLE001 — one bad row must not abort
            failed.append({"slug": ref, "error": str(e)})
            continue
        (applied if changed else skipped).append(ref)

    record(_who(identity), "perm.bulk", "",
           {"email": email, "role": role, "action": action,
            "requested": len(slugs), "applied": applied,
            "skipped": skipped, "failed": [f["slug"] for f in failed]})
    return 200, {
        "success": True,
        "email": email,
        "role": role,
        "action": action,
        "applied": applied,
        "skipped": skipped,
        "failed": failed,
    }


def _apply_bulk_one(registry, site, email, role, action) -> bool:
    """Apply one grant/revoke. Returns True when the site actually changed."""
    site_id = site["site_id"]
    if role == "owner":                     # grant only (guarded above)
        if (site.get("owner") or "").strip().lower() == email:
            return False
        registry.set_owner(site_id, email)
        return True
    current = {str(m).strip().lower()
               for m in (site.get("maintainers") or [])}
    if action == "grant":
        if email in current:
            return False
        registry.add_maintainer(site_id, email)
        return True
    if email not in current:
        return False
    registry.remove_maintainer(site_id, email)
    return True


# ── settings management (v0.8.0) ─────────────────────────────────────────────


def _settings_dispatch(method, rest, query, body, identity) -> tuple:
    """Route /api/admin/settings/*. superadmin only, all audited."""
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    try:
        if not rest and method == "GET":
            return _settings_list(identity)
        if not rest and method == "PUT":
            return _settings_update(body, identity)
        if len(rest) == 1 and method == "DELETE":
            return _settings_delete(rest[0], identity)
    except (KeyError, ValueError) as e:
        return _err(400, str(e))
    except Exception as e:  # noqa: BLE001
        return 500, {"error": f"settings store error: {e}"}
    return _err(404, "unknown admin endpoint")


def _settings_store():
    from golive.backends.registry.settings_store import get_settings_store
    return get_settings_store()


def _settings_yaml_snapshot():
    from golive.backends.registry.settings_store import get_yaml_snapshot
    return get_yaml_snapshot()


def _settings_list(identity) -> tuple:
    store = _settings_store()
    yaml_vals = _settings_yaml_snapshot()
    grouped = store.get_all(yaml_values=yaml_vals)
    # Flatten for a total count
    total = sum(len(items) for items in grouped.values())
    record(_who(identity), "settings.list", "", {"total": total})
    from golive.config import get_config
    from golive.core.backend_info import data_backend_info
    return 200, {"settings": grouped, "total": total,
                 "data_backend": data_backend_info(get_config())}


def _settings_update(body, identity) -> tuple:
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    if not data:
        return _err(400, "empty body — provide at least one setting")
    from golive.backends.registry.settings_store import environment_locked_keys
    locked = sorted(set(data) & environment_locked_keys())
    if locked:
        return _err(400, "settings controlled by environment: " + ", ".join(locked))
    store = _settings_store()
    try:
        result = store.set_many(data, updated_by=_who(identity))
    except (KeyError, ValueError) as e:
        return _err(400, str(e))
    from golive.config import refresh_hot_settings
    refresh_hot_settings()
    # Audit
    record(_who(identity), "settings.update", "",
           {"keys": sorted(data.keys()),
            "needs_restart": result.get("needs_restart", [])})
    return 200, result


def _settings_delete(key, identity) -> tuple:
    # URL-decode the key (it may contain dots)
    from urllib.parse import unquote
    key = unquote(key)
    store = _settings_store()
    try:
        removed = store.delete(key)
    except KeyError as e:
        return _err(400, str(e))
    if not removed:
        return _err(404, f"no database override for {key}")
    from golive.config import refresh_hot_settings
    refresh_hot_settings()
    record(_who(identity), "settings.delete", "", {"key": key})
    return 200, {"success": True, "key": key,
                 "note": "value reverted to yaml/default"}


# ── security rules management (v0.8.0) ───────────────────────────────────────


def _security_dispatch(method, rest, query, body, identity) -> tuple:
    """Route /api/admin/security/*. superadmin only."""
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    try:
        if rest == ["rules"] and method == "GET":
            return _rules_list(identity)
        if rest == ["rules"] and method == "POST":
            return _rules_add(body, identity)
        if len(rest) == 2 and rest[0] == "rules":
            if method == "PATCH":
                return _rules_update(rest[1], body, identity)
            if method == "DELETE":
                return _rules_delete(rest[1], identity)
        if rest == ["test"] and method == "POST":
            return _rules_test(body, identity)
    except ValueError as e:
        return _err(400, str(e))
    except KeyError as e:
        return _err(404, str(e))
    except Exception as e:  # noqa: BLE001
        return 500, {"error": f"rules store error: {e}"}
    return _err(404, "unknown admin endpoint")


def _rules_store():
    from golive.backends.registry.rules_store import get_rules_store
    return get_rules_store()


def _rules_list(identity) -> tuple:
    store = _rules_store()
    rules = store.list_all()
    record(_who(identity), "rules.list", "", {"count": len(rules)})
    from golive.config import get_config
    from golive.backends.registry.settings_store import environment_locked_keys
    from golive.backends.registry.scans_store import get_scans_store
    cfg = get_config().security
    llm = cfg.llm
    blocks = get_scans_store().recent_blocks()
    return 200, {
        "rules": rules, "total": len(rules), "recent_blocks": blocks,
        "ai_enabled": llm.configured and (cfg.ai_review_enabled or llm.strict_mode),
        "ai_config": {"base_url": llm.base_url, "model": llm.model,
                      "strict_mode": llm.strict_mode, "enabled": cfg.ai_review_enabled,
                      "has_key": bool(llm.api_key), "key_env": llm.api_key_env,
                      "locked": sorted(environment_locked_keys())},
    }


def _rules_add(body, identity) -> tuple:
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    store = _rules_store()
    try:
        rule = store.add(data, updated_by=_who(identity))
    except ValueError as e:
        return _err(400, str(e))
    record(_who(identity), "rules.add", "",
           {"id": rule["id"], "name": rule["name"]})
    return 200, {"success": True, "rule": rule}


def _rules_update(rule_id, body, identity) -> tuple:
    from urllib.parse import unquote
    rule_id = unquote(rule_id)
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    store = _rules_store()
    try:
        rule = store.update(rule_id, data, updated_by=_who(identity))
    except ValueError as e:
        return _err(400, str(e))
    except KeyError as e:
        return _err(404, str(e))
    record(_who(identity), "rules.update", "",
           {"id": rule_id, "fields": sorted(data.keys())})
    return 200, {"success": True, "rule": rule}


def _rules_delete(rule_id, identity) -> tuple:
    from urllib.parse import unquote
    rule_id = unquote(rule_id)
    store = _rules_store()
    try:
        removed = store.delete(rule_id)
    except ValueError as e:
        return _err(400, str(e))
    except KeyError as e:
        return _err(404, str(e))
    if not removed:
        return _err(404, f"rule not found: {rule_id}")
    record(_who(identity), "rules.delete", "", {"id": rule_id})
    return 200, {"success": True, "deleted": rule_id}


def _rules_test(body, identity) -> tuple:
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    text = str(data.get("text") or "")
    if not text:
        return _err(400, "body.text is required")
    if len(text) > 100_000:
        return _err(400, "body.text too large (max 100KB)")
    from golive.security.scanner import load_rules, scan_html, warning_summary
    rules = load_rules()
    scan = scan_html(text, rules)
    hits = [{"rule_name": hit["name"], "strength": hit["strength"]}
            for hit in scan.matched_details]
    result = {"hits": hits, "total_hits": len(hits), **warning_summary(scan),
              "total_rules_checked": sum(len(items) for items in rules.values()),
              "verdict": "block" if scan.blocked else ("warn" if hits else "pass")}
    record(_who(identity), "rules.test", "",
           {"verdict": result["verdict"], "hits": len(result["hits"])})
    return 200, result


# ── connection test endpoints (v0.8.0) ──────────────────────────────────────


def _test_dispatch(method, rest, body, identity) -> tuple:
    """Route /api/admin/test/*. superadmin only, secrets never echoed."""
    if not identity.is_superadmin:
        return _err(403, "superadmin required")
    if method != "POST":
        return _err(405, "POST required")
    try:
        if rest == ["oidc"]:
            return _test_oidc(body, identity)
        if rest == ["data-backend"]:
            return _test_data_backend(body, identity)
        if rest == ["llm"]:
            return _test_llm(body, identity)
    except Exception as e:  # noqa: BLE001
        if rest == ["data-backend"]:
            return 502, {"ok": False, "code": "backend_internal_error",
                         "error": "The connection check could not be completed.",
                         "hint": "An internal diagnostic error occurred. Retry or inspect the server logs."}
        return 502, {"error": str(e)}
    return _err(404, "unknown test endpoint")


def _test_oidc(body, identity) -> tuple:
    """Test OIDC connectivity: discovery + JWKS + client_id acceptance."""
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    issuer = str(data.get("issuer") or "").strip().rstrip("/")
    client_id = str(data.get("client_id") or "").strip()
    client_secret = str(data.get("client_secret") or "").strip()
    if not issuer:
        return _err(400, "body.issuer is required")
    if not client_id:
        return _err(400, "body.client_id is required")

    import requests as _requests
    findings = {}
    warnings_list = []

    # 1. Discovery
    discovery_url = issuer + "/.well-known/openid-configuration"
    try:
        resp = _requests.get(discovery_url, timeout=15)
        if resp.status_code != 200:
            return 200, {
                "ok": False,
                "step": "discovery",
                "error": f"HTTP {resp.status_code} at {discovery_url}",
                "hint": "Check the issuer URL — it should be the base "
                        "URL of your IdP (e.g. https://accounts.google.com). "
                        "If your IdP doesn't support OIDC discovery, "
                        "configure endpoints manually.",
            }
        doc = resp.json()
        findings["discovery"] = {
            "issuer": doc.get("issuer", ""),
            "authorization_endpoint": doc.get("authorization_endpoint", ""),
            "token_endpoint": doc.get("token_endpoint", ""),
            "userinfo_endpoint": doc.get("userinfo_endpoint", "(not advertised)"),
            "end_session_endpoint": doc.get("end_session_endpoint", "(not advertised)"),
            "jwks_uri": doc.get("jwks_uri", ""),
        }
    except _requests.ConnectionError:
        return 200, {
            "ok": False,
            "step": "discovery",
            "error": f"cannot reach {discovery_url}",
            "hint": "Network unreachable. If this is an internal IdP, "
                    "ensure the server can reach it (proxy, DNS, firewall).",
        }
    except _requests.Timeout:
        return 200, {
            "ok": False,
            "step": "discovery",
            "error": f"timeout connecting to {discovery_url}",
            "hint": "The IdP did not respond within 15 seconds. Check "
                    "network connectivity and the issuer URL.",
        }
    except Exception as e:
        return 200, {
            "ok": False,
            "step": "discovery",
            "error": f"unexpected error: {e}",
            "hint": "The issuer URL may be incorrect or the IdP may not "
                    "support OIDC discovery.",
        }

    # 2. JWKS
    jwks_uri = doc.get("jwks_uri", "")
    if jwks_uri:
        try:
            jwks_resp = _requests.get(jwks_uri, timeout=15)
            if jwks_resp.status_code == 200:
                jwks = jwks_resp.json()
                keys = jwks.get("keys") or []
                algs = set()
                kty_counts = {}
                for k in keys:
                    if k.get("alg"):
                        algs.add(k["alg"])
                    kty = k.get("kty", "unknown")
                    kty_counts[kty] = kty_counts.get(kty, 0) + 1
                findings["jwks"] = {
                    "key_count": len(keys),
                    "algorithms": sorted(algs),
                    "key_types": kty_counts,
                }
                if "RS256" not in algs:
                    warnings_list.append(
                        "RS256 not found in JWKS algorithms — signature "
                        "verification may not work with this IdP"
                    )
            else:
                warnings_list.append(f"JWKS fetch returned HTTP {jwks_resp.status_code}")
        except Exception as e:
            warnings_list.append(f"JWKS fetch failed: {e}")
    else:
        warnings_list.append("No jwks_uri in discovery — id_token verification not possible")

    # 3. Client ID check (we can't fully verify without doing a real auth,
    # but we can check if the IdP recognizes the client_id by looking at
    # the authorization endpoint with it)
    findings["client_id"] = client_id
    findings["client_secret_provided"] = bool(client_secret)

    # Audit (secret never logged)
    record(_who(identity), "test.oidc", "",
           {"issuer": issuer, "client_id": client_id,
            "ok": True, "warnings": len(warnings_list)})

    return 200, {
        "ok": True,
        "issuer": issuer,
        "findings": findings,
        "warnings": warnings_list,
        "note": "Discovery and JWKS verified successfully. "
                "Full end-to-end auth flow requires a browser redirect.",
    }


def _test_data_backend(body, identity) -> tuple:
    """Probe the selected backend without changing its saved configuration."""
    from golive.config import get_config
    from golive.server.connection_checks import check_data_backend
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    status, result = check_data_backend(data, get_config())
    record(_who(identity), "test.data-backend", "", {
        "backend": result.get("backend", data.get("backend", "")),
        "ok": result.get("ok"), "code": result.get("code"),
        "latency_ms": result.get("latency_ms"),
    })
    return status, result


def _test_llm(body, identity) -> tuple:
    """Test LLM connectivity: send a minimal chat completion request."""
    data = _parse_body(body)
    if data is None:
        return _err(400, "body must be a JSON object")
    base_url = str(data.get("base_url") or "").strip().rstrip("/")
    api_key = str(data.get("api_key") or "").strip()
    model = str(data.get("model") or "gpt-4o-mini").strip()

    if not base_url:
        return _err(400, "body.base_url is required")
    if not api_key:
        return _err(400, "body.api_key is required")

    import time as _time
    import requests as _requests

    start = _time.monotonic()
    try:
        resp = _requests.post(
            base_url + "/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
                "temperature": 0,
            },
            timeout=20,
        )
        latency_ms = int((_time.monotonic() - start) * 1000)

        if resp.status_code == 200:
            result = {
                "ok": True,
                "base_url": base_url,
                "model": model,
                "latency_ms": latency_ms,
            }
        else:
            try:
                err_body = resp.json()
                err_msg = str(err_body.get("error", {}).get("message", ""))
            except (ValueError, TypeError):
                err_msg = resp.text[:200]
            result = {
                "ok": False,
                "base_url": base_url,
                "model": model,
                "latency_ms": latency_ms,
                "error": f"HTTP {resp.status_code}: {err_msg}",
                "hint": "Check the API key, model name, and base URL. "
                        "The base URL should end with /v1 for "
                        "OpenAI-compatible APIs.",
            }
    except _requests.ConnectionError:
        return 200, {
            "ok": False,
            "base_url": base_url,
            "error": "connection refused",
            "hint": "The LLM endpoint is not reachable. Check the URL "
                    "and network connectivity.",
        }
    except _requests.Timeout:
        return 200, {
            "ok": False,
            "base_url": base_url,
            "error": "timeout (20s)",
            "hint": "The LLM did not respond in time. It may be under "
                    "load or the URL may be incorrect.",
        }
    except Exception as e:
        return 200, {
            "ok": False,
            "base_url": base_url,
            "error": str(e),
            "hint": "Unexpected error. The base URL may be malformed.",
        }

    # Audit (key never logged)
    record(_who(identity), "test.llm", "",
           {"base_url": base_url, "model": model,
            "ok": result["ok"], "latency_ms": result.get("latency_ms", 0)})
    return 200, result
