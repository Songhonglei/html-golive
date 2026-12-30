"""Exclusive preview origin; no falling back to production page or data routes."""
from __future__ import annotations

import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from golive.backends.data.sqlite_store import TemplateStore
from golive.backends.registry.group_store import get_group_store
from golive.config import get_config
from golive.core import candidates, publication as pub, site_access
from golive.server import authz, data_api


def admin(identity, site, method, rest, payload):
    if not authz.can_rollback(identity, site):
        return 403, {"error": "Site maintenance permission required"}
    if method == "GET" and len(rest) <= 1:
        action, cid = "candidate", rest[0] if rest else None
    elif method == "POST" and not rest:
        action, cid = "stage", None
    elif method == "POST" and len(rest) == 2 and rest[1] in ("promote", "discard"):
        cid, action = rest
        if action == "promote" and not authz.can_edit_meta(identity, site):
            return 403, {"error": "Owner or administrator required"}
    else:
        return 404, {"error": "Unknown preview action"}
    if payload is None:
        return 400, {"error": "Invalid request"}
    try:
        result = candidates.execute(action, site["site_id"], identity, cid=cid,
                                    source=payload.get("html"), group=payload.get("group", ""),
                                    expected=payload.get("baseline"),
                                    previous_id=(payload.get("previous") or "") if action == "stage" else cid)
        return (200 if result["ok"] else 503), result
    except pub.Blocked as exc:
        status = {"forbidden": 403, "candidate_not_found": 404, "baseline_conflict": 409,
                  "artifact_conflict": 409, "candidate_inactive": 409}.get(exc.code, 422)
        return status, {"code": exc.code, "error": exc.code, **exc.details}
    except (TypeError, ValueError, SystemExit):
        return 422, {"error": "Check HTML, file size and model settings"}
    except (OSError, sqlite3.Error, RuntimeError):
        return 503, {"error": "Check the candidate state before retrying"}


def serve(handler):
    parsed = urlsplit(handler.path)
    page = re.fullmatch(r"/p/([a-f0-9]{32})", parsed.path)
    data = re.fullmatch(r"/api/data/([a-f0-9]{32})/([a-zA-Z0-9_]+)", parsed.path)
    send = handler._send_json
    if (not page and not data) or (page and handler.command != "GET"):
        return send(404, {"error": "Unknown preview path"})
    cid = (page or data)[1]
    user = handler._session_user()
    if not user:
        if page:
            return handler._redirect(handler.oidc.begin_login(return_to=parsed.path),
                                     extra_headers={"Cache-Control": "private, no-store"})
        return send(401, {"error": "Sign in to continue"})
    body = b""
    if data and handler.command != "GET":
        body = handler._read_body(data_api.MAX_BODY_BYTES)
        if body is None:
            return send(413, {"error": "Body too large"})
    try:
        initial = candidates.find(cid=cid)
        if not initial:
            return send(404, {"error": "Unknown preview"})
        sid = initial["site_id"]
        with handler.storage._write_lock(sid), site_access.guard():
            row = candidates.find(sid, cid, with_html=True)
            site = handler.registry.get(sid)
            if not site or not row or row["status"] != "active" or not handler.storage.exists(sid):
                return send(404, {"error": "Preview expired"})
            identity = authz.resolve_identity(user, False)
            if not authz.can_rollback(identity, site) and not (
                    identity and row["group"] and row["group"] in get_group_store().memberships(identity.email)):
                return send(403, {"error": "Review permission required"})
            if not row["html"] or pub.digest(row["html"]) != row["artifact_sha256"]:
                return send(409, {"error": "Check the candidate artifact"})
            if row["models"] and get_config().data.backend != "sqlite":
                return send(503, {"error": "SQLite preview data required"})
            if page:
                from golive.server.app import PRIVATE_HEADERS
                content = row["html"].encode("utf-8")
            else:
                if not row["models"]:
                    return send(403, {"error": "Static preview"})
                path = candidates.test_path(cid)
                path.parent.mkdir(mode=0o700, exist_ok=True)
                response = data_api.handle(
                    handler.command, "/api/data/" + data[2], parse_qs(parsed.query), body,
                    dict(handler.headers), allowed_models=set(row["models"]),
                    store=TemplateStore(db_path=path, table=get_config().data.templates_table))
        if page:
            return handler._send(200, content, extra_headers=PRIVATE_HEADERS)
        status, result, headers = response
        if status >= 500:
            return send(503, {"error": "Preview data unavailable"})
        return send(status, result, extra_headers=headers)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        return send(503, {"error": "Preview unavailable"})
