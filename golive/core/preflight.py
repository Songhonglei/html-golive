"""Check a proposed publication without creating a site, tables or external resources."""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys

from golive.backends.factory import data_backend_ready, sql_connect
from golive.config import get_config
from golive.core.paths import peek_home
from golive.core.slug_checker import check_format, check_reserved
from golive.security.ai_review import strict_mode_gate
from golive.security.scanner import scan_html


def lookup(ref, cfg, by_slug=False):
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
        with sql_connect(cfg, cfg.registry.backend) as c:
            row = c.execute("SELECT * FROM sites WHERE " + where.replace("?", "%s"), values).fetchone()
            return dict(row) if row else None
    from golive.backends.factory import get_registry
    registry = get_registry(cfg)
    return registry.get_by_slug(ref) if by_slug else registry.resolve(ref)


def inspect_source(args, report):
    from golive.cli import _load_source_html
    from golive.core.publish_utils import check_html_size
    from golive.inject import template_api
    cfg = get_config()
    target = lookup(args.update, cfg)
    if args.update and not target:
        return "site_not_found"
    target = target or {}
    slug = (args.slug or target.get("slug") or "").lower()
    from golive.core import site_access
    current = site_access.policies()
    policy = current.get(target.get("site_id"))
    scope = policy["visibility"] if policy else (args.access or "public")
    report.update(site_id=target.get("site_id"), slug=slug, data_backend=cfg.data.backend,
                  access_scope=scope, environment="production",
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
        try:
            site_access.validate_config(cfg)
        except ValueError:
            return "private_setup_required"
    if slug:
        if not check_format(slug)[0] or check_reserved(slug)[0]:
            return "invalid_slug"
        occupied = lookup(slug, cfg, by_slug=True)
        if occupied and occupied["site_id"] != target.get("site_id"):
            return "slug_taken"
    html = _load_source_html(args.source, args.entry, allow_upload=False)
    if scope != "public":
        site_access.check_private_html(html, cfg)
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
    report["warnings"] = len(result.weak_hits)
    if result.blocked:
        return "scan_blocked"
    model = args.data_model or template_api.extract_model_code_from_html(html)
    if not model and args.update and cfg.storage.backend == "local":
        path = peek_home() / "sites" / target["site_id"] / "index.html"
        if path.is_file():
            model = template_api.extract_model_code_from_html(path.read_text(encoding="utf-8"))
    if model or template_api.detect_usage(html):
        if not data_backend_ready(cfg)[0]:
            return "data_unavailable"
        report["models"] = list(dict.fromkeys(x.strip() for x in (model or "default").split(",") if x.strip()))
        if not report["models"]:
            return "invalid_model"
        if cfg.data.backend in ("postgres", "mysql"):
            with sql_connect(cfg, cfg.data.backend) as conn:
                conn.execute("SELECT 1").fetchone()
            report["checks"]["connection"] = "passed"
    if policy and set(report.get("models", [])) != set(policy["models"]):
        return "model_conflict"
    if not policy and set(report.get("models", [])) & site_access.protected_models(current):
        return "model_conflict"
    return "ok"


def preflight(args):
    report = {"operation": "preflight", "checks": {"write": "not_tested", "ai": "not_called",
              "connection": "not_tested", "scan": "not_tested", "package": "not_tested"}}
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = inspect_source(args, report)
    except (ValueError, SystemExit, OSError):
        code = "invalid_source_or_settings"
    except Exception:
        code = "backend_unavailable"
    report.update(ok=code == "ok", code=code, status="ready" if code == "ok" else "blocked")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print("Preflight:", report["status"], code, file=sys.stdout)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(code != "ok")

