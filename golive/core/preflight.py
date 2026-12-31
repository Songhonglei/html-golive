"""Check a proposed publication without creating a site, tables or external resources."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from golive.backends.factory import data_backend_ready, sql_connect, sql_dsn_env
from golive.config import get_config
from golive.core import site_access
from golive.core.paths import peek_home
from golive.core.slug_checker import check_format, check_reserved
from golive.security.ai_review import strict_mode_gate
from golive.security.scanner import scan_html, warning_summary


@contextlib.contextmanager
def _probe(cfg, backend, checks):
    """Track transport and query failures without returning driver diagnostics."""
    if checks is not None and not os.environ.get(sql_dsn_env(cfg, backend), "").strip():
        checks["connection"] = "not_configured"
        raise RuntimeError("Missing database configuration")
    try:
        with sql_connect(cfg, backend) as db:
            yield db
    except Exception:
        if checks is not None:
            checks["connection"] = "failed"
        raise
    if checks is not None:
        checks["connection"] = "passed"


def lookup(ref, cfg, by_slug=False, checks=None):
    if not ref:
        return None
    where = "slug=?" if by_slug else "(site_id=? OR slug=?)"
    values = (ref.lower(),) if by_slug else (ref, ref.lower())
    if cfg.registry.backend in ("", "sqlite"):
        path = peek_home() / "registry.db"
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as c:
            c.row_factory = sqlite3.Row
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='sites'").fetchone():
                return None
            row = c.execute("SELECT * FROM sites WHERE " + where, values).fetchone()
            return dict(row) if row else None
    if cfg.registry.backend in ("postgres", "mysql"):
        with _probe(cfg, cfg.registry.backend, checks) as c:
            row = c.execute("SELECT * FROM sites WHERE " + where.replace("?", "%s"), values).fetchone()
            return dict(row) if row else None
    from golive.backends.factory import get_registry
    registry = get_registry(cfg)
    return registry.get_by_slug(ref) if by_slug else registry.resolve(ref)


def _existing_pages(cfg, checks):
    """Use the registry, including old pages without a model manifest. No DDL."""
    backend = cfg.registry.backend
    if backend in ("", "sqlite"):
        path = peek_home() / "registry.db"
        if not path.exists():
            return
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sites'").fetchone():
                return
            ids = [row[0] for row in db.execute("SELECT site_id FROM sites")]
    elif backend in ("postgres", "mysql"):
        with _probe(cfg, backend, checks) as db:
            ids = [row["site_id"] for row in db.execute("SELECT site_id FROM sites").fetchall()]
    else:
        from golive.backends.factory import get_registry
        from golive.backends.registry import paginated_registry_list
        ids = [row["site_id"] for row in paginated_registry_list(get_registry(cfg))]
    for sid in ids:
        page = peek_home() / "sites" / sid / "index.html"
        if page.with_name(".publishing").exists():
            raise RuntimeError("Incomplete publication")
        yield page.read_text(encoding="utf-8")


def _has_rows(cfg, models, checks, *, require_table=False):
    """Do not construct a TemplateStore here: its initializer creates tables."""
    table = cfg.data.templates_table or "golive_templates"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError("Invalid template table")
    backend = cfg.data.backend
    if backend in ("", "sqlite"):
        path = Path(cfg.data.sqlite_path).absolute() if cfg.data.sqlite_path else peek_home() / "data.db"
        if not path.exists():
            if require_table:
                raise RuntimeError("Missing data store")
            return False
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE", (table,)).fetchone():
                if require_table:
                    raise RuntimeError("Missing data store")
                return False
            return any(db.execute(f"SELECT 1 FROM {table} WHERE model_code=? LIMIT 1",
                                  (model,)).fetchone() for model in models)
    if backend not in ("postgres", "mysql"):
        raise ValueError("Private data requires server-side storage")
    with _probe(cfg, backend, checks) as db:
        exists = ("SELECT 1 WHERE to_regclass(%s) IS NOT NULL" if backend == "postgres" else
                  "SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s")
        if not db.execute(exists, (table,)).fetchone():
            if require_table:
                raise RuntimeError("Missing data store")
            return False
        return any(db.execute(f"SELECT 1 FROM {table} WHERE model_code=%s LIMIT 1",
                              (model,)).fetchone() for model in models)


def inspect_source(args, report):
    from golive.cli import _load_source_html
    from golive.core.publish_utils import check_html_size
    from golive.inject import template_api
    cfg = get_config()
    checks = report["checks"]
    target = lookup(args.update, cfg, checks=checks)
    if args.update and not target:
        return "site_not_found"
    target = target or {}
    slug = (args.slug or target.get("slug") or "").lower()
    report.update(site_id=target.get("site_id"), slug=slug)
    current = site_access.policies()
    policy = current.get(target.get("site_id"))
    scope = policy["visibility"] if policy else (args.access or "public")
    report.update(data_backend=cfg.data.backend, access_scope=scope, environment="production",
                  action="update" if args.update else "create")
    if args.update and cfg.storage.backend == "local":
        from golive.core import publication as pub
        path = peek_home() / "sites" / target["site_id"] / "index.html"
        if not path.is_file() or path.with_name(".publishing").exists():
            return "content_unavailable"
        live = path.read_text(encoding="utf-8")
        report.update(artifact_sha256=pub.digest(live), baseline=pub.check(target, live, policy))
        if getattr(args, "expect", None) and args.expect != report["baseline"]:
            return "baseline_conflict"
    if args.update and args.access:
        return "use_access_command"
    if scope != "public":
        if not target and not args.owner:
            return "owner_required"
        site_access.validate_config(cfg)
        if args.data_model:
            site_access.require_proxy(cfg)
    if slug and (not check_format(slug)[0] or check_reserved(slug)[0]):
        return "invalid_slug"
    html = _load_source_html(args.source, args.entry, allow_upload=False)
    if scope != "public":
        site_access.check_private_html(html, cfg)
    if slug:
        occupied = lookup(slug, cfg, by_slug=True, checks=checks)
        if occupied and occupied["site_id"] != target.get("site_id"):
            return "slug_taken"
    if args.style:
        from golive.core.css_style_enhancer import STYLE_MAP, inject_css, load_css
        if args.style not in STYLE_MAP:
            return "invalid_style"
        html = inject_css(html, load_css(args.style), args.style)
    html = check_html_size(html, compress=args.compress)
    report["checks"]["package"] = "passed"
    if not strict_mode_gate(cfg)[0]:
        return "missing_ai_config"
    result = scan_html(html)
    report["checks"]["scan"] = "blocked" if result.blocked else "passed"
    report.update(warning_summary(result))
    if result.blocked:
        return "scan_blocked"
    model = args.data_model or template_api.extract_model_code_from_html(html)
    uses_api = template_api.detect_usage(html)
    if not model and uses_api and args.update and cfg.storage.backend == "local":
        model = template_api.extract_model_code_from_html(live)
    if model or uses_api:
        if not data_backend_ready(cfg)[0]:
            return "data_unavailable"
        report["models"] = list(dict.fromkeys(x.strip() for x in (model or "default").split(",") if x.strip()))
        if not report["models"]:
            return "invalid_model"
        if cfg.data.backend in ("postgres", "mysql"):
            with _probe(cfg, cfg.data.backend, checks) as conn:
                conn.execute("SELECT 1").fetchone()
    if policy and set(report.get("models", [])) != set(policy["models"]):
        return "model_conflict"
    if not policy and set(report.get("models", [])) & site_access.protected_models(current):
        return "model_conflict"
    if not target and scope != "public" and report.get("models"):
        try:
            site_access.check_other_pages(report["models"], _existing_pages(cfg, checks))
            if _has_rows(cfg, report["models"], checks):
                return "model_conflict"
        except site_access.ModelConflict:
            return "model_conflict"
    return "ok"


def preflight(args):
    report = {"operation": "preflight", "checks": {"write": "not_tested", "ai": "not_called",
              "connection": "not_tested", "scan": "not_tested", "package": "not_tested"}}
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = inspect_source(args, report)
    except (site_access.AccessUnavailable, site_access.SetupError) as exc:
        report.update(site_access.diagnostic(exc))
        code = report["code"]
    except (ValueError, SystemExit, OSError):
        code = "backend_unavailable" if report["checks"]["connection"] == "failed" else "invalid_source_or_settings"
    except Exception:
        code = "backend_unavailable"
    if code == "model_conflict":
        report.update(site_access.diagnostic(site_access.ModelConflict()))
    report.update(ok=code == "ok", code=code, status="ready" if code == "ok" else "blocked")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print("Preflight:", report["status"], code, file=sys.stdout)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(code != "ok")
