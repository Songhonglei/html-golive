"""Access policy for a single trusted publishing instance."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
import sqlite3
from urllib.parse import urlsplit

from golive.config import get_config
from golive.core.paths import peek_home
from golive.inject import SUPABASE_SCRIPT_ID, template_api, supabase_api

ROLES = {"view": {"GET"}, "submit": {"POST"}, "edit": {"GET", "POST", "PATCH"},
         "manage": {"GET", "POST", "PATCH", "DELETE"}}
SCOPES = ("public", "authenticated", "restricted")


class SetupError(ValueError):
    """Publish diagnostics are fixed strings, never raw configuration values."""

    def __init__(self, code, stage, hint):
        super().__init__(hint)
        self.code = code
        self.stage = stage
        self.next_step = hint


class ModelConflict(ValueError):
    """The proposed bindings cannot be activated under the site policy."""


class MissingAccessGroup(ValueError):
    """The imported group grants cannot be resolved on this instance."""


ACCESS_RECOVERY = ("Restore site-access/policies.db and the matching protection markers "
                   "from the same backup. Verify the site grants with golive access SITE "
                   "before attempting another publication.")


class AccessUnavailable(RuntimeError):
    """A missing control store cannot grant public access."""


def diagnostic(error):
    if isinstance(error, AccessUnavailable):
        return dict(code="access_unavailable", stage="access", next_step=ACCESS_RECOVERY)
    if isinstance(error, ModelConflict):
        return dict(code="model_conflict", stage="bindings",
                    next_step="Keep the site's existing model bindings. For a new private site, "
                              "choose unused models or migrate the shared data first.")
    return dict(code=error.code, stage=error.stage, next_step=error.next_step)


def origins(cfg):
    result = {"public": cfg.server.public_base, "private": cfg.server.private_base,
              "admin": cfg.server.admin_base}
    if cfg.server.preview_base:
        result["preview"] = cfg.server.preview_base
    return result


def require_local(cfg):
    if cfg.storage.backend != "local":
        raise SetupError("local_storage_required", "storage",
                         "Set storage.backend to local and migrate the HTML before retrying.")


def require_proxy(cfg):
    from golive.backends.factory import is_server_proxied_data
    if not is_server_proxied_data(cfg) or cfg.data.api_base not in ("", "/api/data"):
        raise SetupError("data_proxy_required", "data",
                         "Use the built-in SQLite, PostgreSQL or MySQL proxy. Set data.backend "
                         "to sqlite, postgres or mysql and data.api_base to /api/data.")


def validate_config(cfg):
    require_local(cfg)
    if (cfg.auth.provider != "oidc" or not cfg.auth.oidc_verify_signature
            or not cfg.auth.oidc_issuer or not cfg.auth.oidc_client_id):
        raise SetupError("verified_oidc_required", "identity",
                         "Configure verified OIDC with auth.provider=oidc, auth.oidc.issuer, "
                         "client_id and verify_signature=true.")
    hosts = set()
    for url in origins(cfg).values():
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.path or parts.query or parts.fragment or parts.hostname in hosts):
            raise SetupError("private_origins_required", "origins",
                             "Set distinct HTTPS hosts for public_base, private_base, admin_base "
                             "and any preview_base.")
        hosts.add(parts.hostname)
    if cfg.auth.oidc_redirect_uri != cfg.server.admin_base + "/auth/callback":
        raise SetupError("oidc_callback_required", "identity",
                         "Set auth.oidc.redirect_uri to admin_base/auth/callback and register "
                         "the callbacks for each protected host.")


class _Resources(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag in ("base", "iframe", "object", "embed"):
            raise ValueError("Private pages require self-contained content")
        for key, value in attrs:
            if key in ("src", "srcset", "poster", "background", "action", "formaction",
                       "href", "xlink:href", "ping") and value:
                if not value.strip().lower().startswith(("data:", "#")):
                    raise ValueError("Inline private images, attachments and external resources")


def check_private_html(html, cfg):
    validate_config(cfg)
    if supabase_api.detect_usage(html) or SUPABASE_SCRIPT_ID in html:
        raise SetupError("data_proxy_required", "data",
                         "Direct data access is unsupported on private sites. Migrate to "
                         "TemplateAPI and the built-in SQLite, PostgreSQL or MySQL proxy.")
    if template_api.model_codes(html) or template_api.detect_usage(html):
        require_proxy(cfg)
    parser = _Resources()
    parser.feed(html)
    parser.close()
    if re.search(r"""(?i)@import\s|url\(\s*['"]?https?://""", html):
        raise ValueError("Inline stylesheet resources before private publication")


def _validate(policy):
    if not isinstance(policy, dict) or policy.get("visibility") not in SCOPES:
        raise ValueError("Choose public, authenticated or restricted")
    if policy.get("role") not in ROLES:
        raise ValueError("Invalid authenticated role")
    for key in ("groups", "members"):
        mapping = policy.get(key)
        if not isinstance(mapping, dict) or any(
                not isinstance(name, str) or not name or role not in ROLES
                for name, role in mapping.items()):
            raise ValueError("Invalid role assignment")
    if any(not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) for email in policy["members"]):
        raise ValueError("Invalid member email")
    if not isinstance(policy.get("models"), list) or any(
            not isinstance(name, str) or not name for name in policy["models"]):
        raise ValueError("Invalid model bindings")


def build_policy(data, models):
    members = data.get("members", {})
    if not isinstance(members, dict) or not all(isinstance(k, str) for k in members):
        raise ValueError("Invalid member list")
    policy = {"visibility": data.get("visibility"), "role": data.get("role", "view"),
              "groups": data.get("groups", {}), "models": models,
              "members": {name.strip().lower(): role for name, role in members.items()}}
    _validate(policy)
    if policy["groups"]:
        from golive.backends.registry.group_store import get_group_store
        known = {g["id"] for g in get_group_store().list()}
        if not set(policy["groups"]) <= known:
            raise MissingAccessGroup("Unknown team group. Restore the original group state first.")
    return policy


def guard(exclusive=False):
    """Serialize model ownership checks, publication, data operations and ACL writes."""
    return _guard(".site-access.lock", exclusive)


def page_guard(exclusive=False):
    """Readers need a stable ACL, not the entire enrollment transaction.

    Writers acquire guard() first and this lock only while saving grants
    and protection markers. Page readers never acquire the model lock.
    """
    return _guard(".page-access.lock", exclusive)


@contextmanager
def _guard(name, exclusive):
    import fcntl
    peek_home().mkdir(parents=True, exist_ok=True)
    with (peek_home() / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def directory_state(storage=None, site_ids=()):
    """Read after listing sites. A reservation precedes its row, and its ACL
    precedes commit. Reading reservations first prevents a concurrent commit
    from slipping between a stale ACL read and a fresh reservation read.
    """
    from golive.core.private_registration import reserved_ids
    from golive.backends.storage.local import LocalStorage
    pending = reserved_ids()
    # The receipt can already be committed while activation is unfinished.
    if isinstance(storage, LocalStorage):
        pending.update(sid for sid in site_ids if storage.site_path(sid).with_name(".publishing").exists())
    return pending, policies()


def effective_scope(site_id, pending, current):
    if site_id in current:
        return current[site_id]["visibility"]
    return "pending" if site_id in pending else "public"


def policies():
    path = peek_home() / "site-access"
    db = path / "policies.db"
    try:
        if not path.exists():
            if (peek_home() / ".protected").exists():
                raise AccessUnavailable("Restore the access backup before serving")
            return {}
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            result = {sid: json.loads(payload) for sid, payload in
                      conn.execute("SELECT site_id, policy FROM access")}
        if set(result) != {p.stem for p in path.glob("*.protected")}:
            raise AccessUnavailable("Inconsistent protection markers")
        for policy in result.values():
            _validate(policy)
            if policy["visibility"] == "public":
                raise AccessUnavailable("Invalid protection marker")
        return result
    except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
        raise AccessUnavailable("Site access state unavailable") from exc


def save(site_id, policy, actor):
    """Call under exclusive guard. Incomplete transitions leave access closed."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", site_id):
        raise ValueError("Invalid site ID")
    _validate(policy)
    with page_guard(exclusive=True):
        _save_policy(site_id, policy, actor)


def _save_policy(site_id, policy, actor):
    path = peek_home() / "site-access"
    path.mkdir(mode=0o700, exist_ok=True)
    (peek_home() / ".protected").touch(mode=0o600)
    marker = path / (site_id + ".protected")
    public = policy["visibility"] == "public"
    if not public:
        marker.touch(mode=0o600)
    with closing(sqlite3.connect(path / "policies.db")) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS access(site_id TEXT PRIMARY KEY, policy TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS events(at TEXT, actor TEXT, site_id TEXT, policy TEXT)")
        payload = json.dumps(policy, sort_keys=True)
        if public:
            conn.execute("DELETE FROM access WHERE site_id=?", (site_id,))
        else:
            conn.execute("INSERT OR REPLACE INTO access VALUES(?,?)", (site_id, payload))
        conn.execute("INSERT INTO events VALUES(?,?,?,?)",
                     (datetime.now(timezone.utc).isoformat(), actor, site_id, payload))
    if public:
        marker.unlink(missing_ok=True)


def protected_models(current):
    return {code for policy in current.values() for code in policy["models"]}


def check_write(site_id, html, current):
    models = template_api.model_codes(html)
    policy = current.get(site_id)
    if policy:
        check_private_html(html, get_config())
        if set(policy["models"]) != set(models):
            raise ModelConflict("Check model compatibility before replacing this page")
    elif set(models) & protected_models(current):
        raise ModelConflict("A model belongs to a private site")


def check_ownership(site_id, models, registry, storage, current):
    from golive.backends.registry import paginated_registry_list
    reserved = protected_models({key: value for key, value in current.items() if key != site_id})
    if reserved.intersection(models):
        raise ModelConflict("Model already protected by another site")
    if not models:
        return
    check_other_pages(models, (storage.read(other["site_id"]) for other in
                               paginated_registry_list(registry) if other["site_id"] != site_id))


def check_other_pages(models, pages):
    proposed = set(models)
    for page in pages:
        if proposed.intersection(template_api.model_codes(page)):
            raise ModelConflict("Migrate the shared model to a dedicated model first")


def change(site, data, registry, storage, actor):
    sid = site["site_id"]
    with guard(exclusive=True):
        current = policies()
        fresh = registry.get(sid)
        if not fresh or fresh.get("owner") != site.get("owner"):
            raise ValueError("Site owner changed. Reload before saving.")
        html = storage.read(sid)
        models = template_api.model_codes(html)
        policy = build_policy(data, models)
        if data.get("previous") != current.get(sid):
            raise ValueError("Site access changed. Reload before saving.")
        if policy["visibility"] == "public":
            if sid in current and set(models) != set(current[sid]["models"]):
                raise ValueError("Content bindings changed. Restore matching content first.")
            if sid in current and data.get("confirm_public") != sid:
                raise ValueError("Confirm the site and its data before making it public")
        else:
            check_private_html(html, get_config())
            check_ownership(sid, models, registry, storage, current)
        save(sid, policy, actor)
        return policy


def permissions(site, policy, user):
    if not user or not user.get("email", "").strip():
        return set()
    from golive.server import authz
    email = user["email"].strip().lower()
    if email == (site.get("owner") or "").strip().lower() or email in authz.get_admin_emails():
        return ROLES["manage"]
    allowed = set()
    if policy["visibility"] == "authenticated":
        allowed.update(ROLES[policy["role"]])
    if email in policy["members"]:
        allowed.update(ROLES[policy["members"][email]])
    if policy["groups"]:
        from golive.backends.registry.group_store import get_group_store
        try:
            for group_id in get_group_store().memberships(email):
                role = policy["groups"].get(group_id)
                if role:
                    allowed.update(ROLES[role])
        except (sqlite3.Error, OSError) as exc:
            raise AccessUnavailable("Team directory unavailable") from exc
    return allowed


# Only server code can construct this filter key. Client keys are always strings.
MODEL_SCOPE = object()


def apply_scope(filters, method, body, allowed, protected):
    """Validate all destinations before dispatch, and constrain selection in SQL."""
    if allowed is None and not protected:
        return
    if method in ("POST", "PATCH"):
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            raise ValueError("Invalid JSON body") from None
        for row in payload if isinstance(payload, list) else [payload]:
            if not isinstance(row, dict):
                raise ValueError("Expected a data row")
            if method == "PATCH" and "model_code" not in row and "modelCode" not in row:
                continue
            for key in ("model_code", "modelCode"):
                if key not in row and (key != "model_code" or method == "PATCH"):
                    continue
                model = row.get(key, "")
                if not isinstance(model, str) or (
                        model in protected if allowed is None else model not in allowed):
                    raise PermissionError("Model outside site permissions")
    if method in ("PATCH", "DELETE") and not filters:
        raise ValueError("A data filter is required")
    if allowed is not None:
        if not allowed:
            raise PermissionError("This site has no data bindings")
        filters[MODEL_SCOPE] = ("include", sorted(allowed))
    else:
        filters[MODEL_SCOPE] = ("exclude", sorted(protected))


def initial_policy(site, html, visibility, role, registry, storage):
    sid = site["site_id"]
    policy = build_policy({"visibility": visibility, "role": role}, template_api.model_codes(html))
    check_private_html(html, get_config())
    with guard(exclusive=True):
        current = policies()
        check_new_models(sid, policy, registry, storage, current)
        save(sid, policy, "local CLI")


def check_new_models(sid, policy, registry, storage, current):
    check_ownership(sid, policy["models"], registry, storage, current)
    if policy["models"]:
        from golive.backends.factory import get_template_store
        store = get_template_store()
        if any(store.count(code) for code in policy["models"]):
            raise ModelConflict("New private sites require unused models")


def cancel_new_site(site_id):
    """Undo only an unsuccessful initial enrolment, before any page was served."""
    with guard(exclusive=True):
        current = policies().get(site_id)
        if current:
            save(site_id, dict(current, visibility="public"), "cancelled publication")
