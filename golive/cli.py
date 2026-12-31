#!/usr/bin/env python3
"""golive — self-hosted one-command HTML deployment CLI.

Subcommands:
  init      One command: data dir → skill → data layer → demos → serve
  context   Which GOLIVE_HOME / config / registry am I actually using?
  publish   Publish a file / directory / zip archive
  list      List published sites
  demo      Install / remove the two bundled example sites
  rollback  Roll a site back to a previous snapshot
  serve     Start the built-in HTTP server
  clone     Clone a public web page and publish it
  preview   Live-preview a local HTML file (with CSS style panel)
  doctor    Environment health check
  styles    List built-in CSS styles
"""


from __future__ import annotations
import argparse
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from golive import __version__
from golive.backends.registry.sqlite_store import SqliteRegistry
from golive.backends.storage.local import LocalStorage
from golive.core import publish_utils
from golive.core.paths import (get_data_db, get_home, get_registry_db,
                               get_sites_dir)
from golive.core.slug_checker import validate_slug
from golive.i18n import t
from golive.security.scanner import run_scan, warning_summary

DEFAULT_SERVE_PORT = 8787


def _site_url(site: dict, port: int = DEFAULT_SERVE_PORT) -> str:
    base = f"http://localhost:{port}"
    if site.get("slug"):
        return f"{base}/{site['slug']}"
    return f"{base}/s/{site['site_id']}"


# ═════════════════════════════════ publish ══════════════════════════════════

def _load_source_html(source: str, entry: str = "", allow_upload=True) -> str:
    """Resolve <file|dir|zip> into a single HTML string."""
    p = Path(source).expanduser().resolve()
    if not p.exists():
        print(t("publish.path_not_found", path=p), file=sys.stderr)
        sys.exit(1)

    if p.is_dir():
        print(t("publish.dir_mode", path=p), file=sys.stderr)
        return publish_utils.bundle_project(p, entry_html=entry or None, allow_upload=allow_upload)

    suffix = p.suffix.lower()
    if suffix in (".zip",) or p.name.lower().endswith(".tar.gz") or suffix == ".tgz":
        print(t("publish.zip_mode", name=p.name), file=sys.stderr)
        tmp_dir = Path(tempfile.mkdtemp(prefix="golive_zip_"))
        try:
            if suffix == ".zip":
                with zipfile.ZipFile(p) as zf:
                    zf.extractall(tmp_dir)
            else:
                import tarfile
                with tarfile.open(p) as tf:
                    try:
                        tf.extractall(tmp_dir, filter="data")  # Py>=3.12 / backports
                    except TypeError:  # older Python: manual traversal guard
                        base = tmp_dir.resolve()
                        for m in tf.getmembers():
                            target = (base / m.name).resolve()
                            if not str(target).startswith(str(base)):
                                print(t("publish.zip_illegal_member", name=m.name),
                                      file=sys.stderr)
                                sys.exit(1)
                        tf.extractall(tmp_dir)
            # single top-level dir? descend
            children = [c for c in tmp_dir.iterdir() if not c.name.startswith("__MACOSX")]
            root = children[0] if len(children) == 1 and children[0].is_dir() else tmp_dir
            return publish_utils.bundle_project(root, entry_html=entry or None, allow_upload=allow_upload)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if suffix in (".html", ".htm"):
        return p.read_text(encoding="utf-8")

    print(t("publish.unsupported_type", suffix=p.suffix),
          file=sys.stderr)
    sys.exit(1)


def _live_model_code(args) -> str:
    """The data model the published page is currently using, if any.

    Only consulted on ``--update``: a fresh publish has no live page to
    inherit from. Returns "" on any problem — inheriting is a convenience,
    and a storage hiccup must not stop the publish.
    """
    ref = getattr(args, "update", "") or ""
    if not ref:
        return ""
    try:
        from golive.backends.factory import get_registry, get_storage
        from golive.inject import template_api
        site = get_registry().resolve(ref)
        if not site:
            return ""
        live = get_storage().read(site["site_id"])
        if not live:
            return ""
        return template_api.extract_model_code_from_html(live) or ""
    except Exception:
        return ""


def _record_scan(html: str, scan, site_id: str = "") -> None:
    """File one scan in the history. Never let bookkeeping break a publish."""
    try:
        import hashlib

        from golive import __version__
        from golive.backends.registry.scans_store import get_scans_store
        from golive.security.scanner import ruleset_hash
        details = getattr(scan, "matched_details", []) or []
        verdict = ("block" if scan is None or getattr(scan, "blocked", False)
                   else ("warn" if details else "pass"))
        get_scans_store().record(
            site_id=site_id,
            content_sha256=hashlib.sha256(html.encode("utf-8")).hexdigest(),
            ruleset_hash=ruleset_hash(),
            scanner_version=__version__,
            verdict=verdict,
            categories=[d.get("type", "") for d in details if d.get("type")],
            findings=details,
        )
    except Exception:  # noqa: BLE001 — history is a record, not a gate
        pass


def cmd_publish(args) -> int:
    if (getattr(args, "request_id", None) is not None or getattr(args, "json", False) or getattr(args, "linked", False)
            or getattr(args, "expect", None) is not None or getattr(args, "dry_run", False)):
        from golive.core.agent import run
        return run(args)
    try:
        return _publish_site(args)
    except ValueError as error:
        from golive.core.cli_output import redact_failure
        print(redact_failure(str(error)), file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("Publication failed. Check site state and security rules.", file=sys.stderr)
        return 1


def _publish_site(args) -> int:
    from golive.backends.factory import get_registry, get_storage
    registry = get_registry()
    storage = get_storage()

    from golive.core import site_access
    from golive.config import get_config
    previous = registry.resolve(args.update) if args.update else None
    current = site_access.policies()
    policy = current.get(previous["site_id"]) if previous else None
    access = getattr(args, "access", None)
    if args.update and access:
        print("Use golive access to change an existing site's access.", file=sys.stderr)
        return 1
    private = policy is not None or access in ("authenticated", "restricted")
    if private:
        site_access.validate_config(get_config())
        if args.data_model:
            site_access.require_proxy(get_config())
        if not args.update and not args.owner:
            print("Set --owner for a new private site.", file=sys.stderr)
            return 1
    html = getattr(args, "request_html", None)
    if html is None:
        html = _load_source_html(args.source, args.entry, allow_upload=not private)
    if private:
        site_access.check_private_html(html, get_config())
    if isinstance(storage, LocalStorage):
        storage.source_type = _source_type_of(args.source)

    # CSS style
    if args.style:
        from golive.core.css_style_enhancer import STYLE_MAP, inject_css, load_css
        if args.style not in STYLE_MAP:
            print(t("publish.unknown_style", style=args.style, styles=", ".join(STYLE_MAP)),
                  file=sys.stderr)
            return 1
        html = inject_css(html, load_css(args.style), args.style)
        print(t("publish.style_injected", style=args.style, label=STYLE_MAP[args.style]))

    # size gate / compression
    html = publish_utils.check_html_size(html, compress=args.compress)
    publish_utils.check_title_missing(html)

    # security scan — credential findings are never skippable
    if getattr(args, "skip_scan", False):
        print(t("scanner.deprecated_skip_scan"), file=sys.stderr)
    ok, _scan = run_scan(
        html,
        skip_scan=getattr(args, "skip_scan", False),
        skip_content=getattr(args, "skip_content_scan", False),
    )
    if getattr(args, "operation", None):
        args.operation.update(warning_summary(_scan))
    if not ok:
        # Record the refusal too. "This page was checked and rejected" and
        # "this page was never checked" are different facts, and only one of
        # them means someone should go look at the page.
        args.reason = "scan_blocked"
        _record_scan(html, _scan,
                     site_id=(getattr(args, "update", "") or ""))
        return 1

    # data-layer injection (window.TemplateAPI / window.SupabaseAPI)
    html = _apply_data_layers(html, args)

    enable_editor = bool(getattr(args, "enable_editor", False))

    # Resolve the target before injecting the watermark: on --update its
    # policy is one of the inputs to that decision, and the policy is keyed
    # by site_id. A failed lookup should also cost nothing, which is another
    # reason to do it before any injection work.
    existing = None
    if args.update:
        existing = registry.resolve(args.update)
        if existing is None:
            print(t("publish.site_not_found", ref=args.update), file=sys.stderr)
            return 1

    # watermark — explicit flag, then site policy, then yaml
    html = _apply_watermark(
        html, args,
        policy=_site_policy(existing["site_id"]) if existing else None)

    # update or create
    if args.update:
        site = existing
        new_slug = None
        if args.slug and args.slug.lower() != (site.get("slug") or ""):
            okv, msg = validate_slug(args.slug, site["site_id"], registry)
            if not okv:
                print(f"❌ {msg}", file=sys.stderr)
                return 1
            new_slug = args.slug
        if enable_editor or site.get("editable"):
            html = _apply_editor_layer(html, site, registry,
                                       enable_now=enable_editor)
        if getattr(args, "operation", None):
            from golive.core.agent import write
            write(args, registry, storage, site, html)
        else:
            storage.publish(html, site["site_id"])
        site = registry.update(site["site_id"],
                               name=args.name or None, slug=new_slug)
        print(t("publish.updated", name=site['name'] or site['site_id']))
    else:
        keyed_private = private and getattr(args, "request_id", None)
        reserved = args.operation.get("site_id", "") if keyed_private else ""
        if args.slug:
            okv, msg = validate_slug(args.slug, reserved, registry)
            if not okv:
                print(f"❌ {msg}", file=sys.stderr)
                return 1
        name = args.name or _title_of(html) or Path(args.source).stem
        if keyed_private:
            from golive.core.private_registration import register
            site = register(args, registry, storage, name, html)
        else:
            if getattr(args, "request_id", None):
                from golive.core.publication import checkpoint
                checkpoint(args.operation, "register")
            site = registry.create(name=name, slug=args.slug, owner=args.owner)
        if enable_editor:
            html = _apply_editor_layer(html, site, registry, enable_now=True)
        try:
            if private and not keyed_private:
                site_access.initial_policy(site, html, access, args.data_role, registry, storage)
            if getattr(args, "operation", None):
                from golive.core.agent import write
                write(args, registry, storage, site, html, creating=True)
            else:
                storage.publish(html, site["site_id"], backup_previous=False)
        except Exception:
            if not keyed_private and isinstance(storage, LocalStorage) and not storage.exists(site["site_id"]):
                registry.delete(site["site_id"])
                if private:
                    site_access.cancel_new_site(site["site_id"])
            raise
        print(t("publish.published", name=site['name']))

    # The site_id only exists once the site does, so the scan that cleared
    # this publish is filed here rather than next to the scan itself.
    _record_scan(html, _scan, site_id=site["site_id"])
    if not isinstance(storage, LocalStorage):
        _record_manifest(html, site["site_id"], args)
    _remember_watermark_choice(site["site_id"], args)

    print(f"   site_id: {site['site_id']}")
    if site.get("slug"):
        print(f"   slug:    {site['slug']}")
    # Show every address the page can be reached at, so the user knows
    # which one is safe to send to a colleague.
    from golive.core.urls import share_urls
    from golive.config import get_config
    _path = f"/{site['slug']}" if site.get("slug") else f"/s/{site['site_id']}"
    from golive.core.context import resolve_server_port
    port = resolve_server_port(get_config(), args.port)[0]
    _urls = share_urls(_path, port, get_config())
    if private:
        print("Private site:", get_config().server.private_base + _path)
    elif _urls["public"]:
        print(t("publish.url.public", url=_urls["public"]))
    else:
        print(t("publish.url.local", url=_urls["local"]))
        if _urls["lan"]:
            print(t("publish.url.lan", url=_urls["lan"]))
            if _urls["needs_host_flag"]:
                print(t("publish.needs_host"))
    print(t("publish.serve_hint", port=port))
    return 0


def _apply_data_layers(html: str, args) -> str:
    """Detect TemplateAPI/SupabaseAPI usage and inject the JS data layer.

    Configured data backend  -> real injection (page runs unchanged).
    ``data.backend: none``   -> stub injection with a clear console error
                                (publish is never blocked) + CLI warning.
    """
    from golive.config import get_config
    from golive.inject import supabase_api, template_api

    cfg = get_config()
    data_model = getattr(args, "data_model", "") or ""

    uses_tpl = template_api.detect_usage(html) or bool(data_model)
    uses_sb = supabase_api.detect_usage(html)
    if not uses_tpl and not uses_sb:
        return html

    from golive.backends.factory import data_backend_ready, \
        is_server_proxied_data
    backend_ready, backend_label = data_backend_ready(cfg)

    if uses_tpl:
        # On --update the source file is whatever the user hands us, and it
        # normally has no data layer in it — so extracting from it alone
        # silently reset a site's model to "default" and pointed the page at
        # an empty table. Fall back to what the live page is already using.
        model_code = (data_model
                      or template_api.extract_model_code_from_html(html)
                      or _live_model_code(args)
                      or "default")
        html = template_api.inject_into_html(html, model_code, cfg=cfg)
        if backend_ready:
            print(t("publish.tpl_injected", model=model_code, backend=backend_label))
            if is_server_proxied_data(cfg):
                # Same wire shape for every server-proxied backend, but the
                # rows land somewhere different — say where, or people go
                # looking for their data in the wrong database.
                if cfg.data.backend == "mysql":
                    print(t("publish.tpl_mysql_hint", env=cfg.registry.mysql_dsn_env))
                elif cfg.data.backend == "postgres":
                    print(t("publish.tpl_postgres_hint",
                            env=cfg.registry.postgres_dsn_env
                            or "GOLIVE_PG_DSN"))
                else:
                    print(t("publish.tpl_sqlite_hint"))
        elif cfg.data.backend == "supabase":
            print(t("publish.tpl_supabase_unconfigured"), file=sys.stderr)
        else:
            print(t("publish.tpl_backend_none"), file=sys.stderr)

    if uses_sb:
        html = supabase_api.inject_into_html(html, cfg=cfg)
        if cfg.supabase.configured:
            print(t("publish.sb_injected"))
            if not cfg.supabase.service_key:
                pass  # anon key in page is expected; RLS warning in docs
        else:
            print(t("publish.sb_unconfigured"), file=sys.stderr)

    return html


def _title_of(html: str) -> str:
    import re
    m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.IGNORECASE)
    return m.group(1).strip()[:60] if m else ""


def _source_type_of(source: str) -> str:
    """Classify a publish source into one of the manifest's source types."""
    from pathlib import Path as _P

    if not source:
        return "unknown"
    if str(source).lower().startswith(("http://", "https://")):
        return "clone"
    p = _P(source)
    if p.is_dir():
        return "dir"
    if p.suffix.lower() == ".zip":
        return "zip"
    if p.exists():
        return "file"
    return "unknown"


def _record_manifest(html: str, site_id: str, args,
                     source_type: str = "") -> None:
    """Record what this publish produced. Never blocks a publish.

    The manifest answers questions the sites table cannot: which layers a
    page carries, which data model it points at, what it was published from,
    and whether the file on disk is still the file we wrote. Failing to write
    it should not undo a publish that already succeeded, so every error here
    is swallowed — visible under GOLIVE_DEBUG.
    """
    if not site_id:
        return
    try:
        import hashlib

        from golive.backends.registry.sqlite_manifest import get_manifests
        from golive.inject import layers_present, template_api

        models = template_api.model_codes(html)
        get_manifests().put_manifest(
            site_id,
            content_sha256=hashlib.sha256(
                html.encode("utf-8", "replace")).hexdigest(),
            source_type=(source_type
                         or _source_type_of(getattr(args, "source", ""))),
            injections=layers_present(html),
            data_models=models,
            published_with=__version__,
        )
    except Exception as e:              # noqa: BLE001 - see docstring
        import os as _os
        if _os.environ.get("GOLIVE_DEBUG"):
            print(f"   manifest write failed: {e}", file=sys.stderr)


def _remember_watermark_choice(site_id: str, args) -> None:
    """Persist an explicit watermark decision into the site policy.

    Without this the policy tier would only ever help people who set a policy
    by hand, and the bug it exists to fix starts earlier than that: a page
    first published with ``--watermark`` lost the watermark on the next
    republish. The flag described one publish; nothing carried the intent
    forward. So an explicit flag now also states the intent.

    Only explicit flags are recorded. ``watermark.enabled`` in yaml already
    applies to every publish and does not need storing per site, and copying
    it in would turn a config default into per-site state that outlives
    changing the config back.
    """
    if not site_id:
        return
    flag = getattr(args, "watermark", None)
    refused = bool(getattr(args, "no_watermark", False))
    if flag is None and not refused:
        return
    try:
        from golive.backends.registry.sqlite_manifest import get_manifests

        config = {}
        if isinstance(flag, str) and flag:
            config = {"text": flag}
        get_manifests().set_policy(
            site_id,
            watermark_enabled=(not refused),
            watermark_config=config if not refused else {},
            updated_by="cli")
    except Exception as e:              # noqa: BLE001 - never blocks publish
        import os as _os
        if _os.environ.get("GOLIVE_DEBUG"):
            print(f"   policy write failed: {e}", file=sys.stderr)


def _site_policy(site_id: str):
    """The stored policy for a site, or None if it cannot be read.

    Returning None rather than raising keeps a publish working when the
    policy table is unreachable. A policy adds intent to a publish; it is not
    a precondition for one, and refusing to publish because a side table is
    unavailable would be the wrong trade.
    """
    if not site_id:
        return None
    try:
        from golive.backends.registry.sqlite_manifest import get_manifests
        return get_manifests().get_policy(site_id)
    except Exception as e:              # noqa: BLE001 - see docstring
        import os as _os
        if _os.environ.get("GOLIVE_DEBUG"):
            print(f"   policy lookup failed: {e}", file=sys.stderr)
        return None


def _apply_watermark(html: str, args, policy=None) -> str:
    """Inject the watermark layer when requested (M3).

    Trigger, in order of precedence:

    1. ``--no-watermark`` — an explicit refusal wins over everything below.
    2. ``--watermark [text]`` — an explicit request.
    3. The site policy, when republishing a site whose policy asks for one.
    4. yaml ``watermark.enabled``.

    ``GOLIVE_WATERMARK_OFF=1`` still wins over all of it (debug kill switch).

    The policy tier is what 0.9.0 adds. Before it, republishing a watermarked
    page without repeating ``--watermark`` silently dropped the watermark:
    the flag described one publish, and nothing remembered the intent across
    publishes. A page marked as internal stopped saying so, without any
    message saying it had stopped.
    """
    from golive.config import get_config
    from golive.inject import watermark as wm

    cfg = get_config()
    flag = getattr(args, "watermark", None)          # None = flag absent
    if getattr(args, "no_watermark", False):
        # Say so when this overrides a stored policy — otherwise the flag
        # looks like it did nothing on a page that had no watermark anyway.
        if policy and policy.get("watermark_enabled"):
            print(t("publish.wm_policy_overridden"))
        return wm.remove_from_html(html)

    from_policy = bool(policy and policy.get("watermark_enabled"))
    wants = (flag is not None) or from_policy or cfg.watermark.enabled
    if not wants:
        return html
    if wm.is_disabled():
        print(t("publish.wm_disabled"), file=sys.stderr)
        return wm.remove_from_html(html)

    policy_text = ""
    if from_policy:
        policy_text = (policy.get("watermark_config") or {}).get("text", "")
    text = ((flag if isinstance(flag, str) and flag else "")
            or policy_text or cfg.watermark.text)
    auth_me = "/auth/me" if cfg.auth.provider == "oidc" else ""
    html = wm.inject_into_html(html, text=text, slug=getattr(args, "slug", ""),
                               auth_me_url=auth_me, cfg=cfg)
    source = (t("publish.wm_source_oidc") if auth_me else
              (t("publish.wm_source_static", text=text) if text else t("publish.wm_source_meta")))
    print(t("publish.wm_injected", source=source))
    if from_policy and flag is None:
        # The user did not ask for this on the command line, so name where it
        # came from and how to opt out of it for one publish.
        print(t("publish.wm_from_policy"))
    return html


def _apply_editor_layer(html: str, site: dict, registry,
                        enable_now: bool = False) -> str:
    """Inject the online editor JS + flip the registry editable flag."""
    from golive.config import get_config
    from golive.inject import editor as editor_inject
    from golive.server.editor_api import resolve_editor_token

    cfg = get_config()
    if enable_now and not site.get("editable"):
        registry.set_editable(site["site_id"], True)
        site = dict(site, editable=True)

    token = resolve_editor_token(cfg)
    if enable_now:
        if not token:
            print(t("publish.editor_no_token"), file=sys.stderr)
        elif not (site.get("owner") or site.get("maintainers")):
            print(t("publish.editor_no_owner"), file=sys.stderr)

    html = editor_inject.inject_into_html(
        html, slug=site.get("slug") or site["site_id"],
        site_name=site.get("name", ""))
    print(t("publish.editor_injected"))
    return html


# ═════════════════════════════════ list ═════════════════════════════════════

def cmd_access(args) -> int:
    """Local operator entry point; an omitted visibility is read-only."""
    import json
    from golive.backends.factory import get_registry, get_storage
    from golive.core import site_access
    from golive.server.admin_api import _site_records
    registry = get_registry()
    site = registry.resolve(args.site)
    if not site:
        print("Unknown site", file=sys.stderr)
        return 1
    sid = site["site_id"]
    try:
        if not args.visibility:
            from golive.config import get_config
            local = LocalStorage() if get_config().storage.backend == "local" else None
            pending, policies = site_access.directory_state(local, [sid])
            current = policies.get(sid)
            if sid in pending:
                print(json.dumps({"site_id": sid, "publication_pending": True,
                                  "access": current or {"visibility": "pending"}}))
                return 0
            old = _site_records(sid).get("policy") or {}
            print(json.dumps({"site_id": sid, "access": current or {"visibility": "public"},
                              "pending_legacy_scope": old.get("visibility") if not current and
                              old.get("visibility") in ("restricted", "authenticated") else None}))
            return 0
        current = site_access.policies().get(sid)
        data = {"visibility": args.visibility, "previous": current, "role": args.data_role,
                "confirm_public": args.confirm_public}
        for field in ("members", "groups"):
            entries = {}
            for pair in getattr(args, field):
                name, role = pair.rsplit("=", 1)
                entries[name] = role
            data[field] = entries
        result = site_access.change(site, data, registry, get_storage(), "local CLI")
        print(json.dumps({"site_id": sid, "access": result}))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print("Access update failed:", str(exc), file=sys.stderr)
        return 1


def cmd_list(args) -> int:
    from golive.backends.factory import get_registry
    from golive.backends.registry import paginated_registry_list
    # Every site, not just the first page: list_all() caps at 200 and gives no
    # hint that it truncated, so a bare call quietly hides the rest.
    sites = paginated_registry_list(get_registry())
    if not sites:
        print(t("list.empty"))
        return 0
    print(t("list.count", count=len(sites)))
    for s in sites:
        slug = f"/{s['slug']}" if s.get("slug") else f"/s/{s['site_id']}"
        print(f"  {s['site_id']}  {slug:<20}  {s['name']}")
        print(t("list.updated_at", updated_at=s['updated_at'])
              + (t("list.owner", owner=s['owner']) if s.get("owner") else ""))
    return 0


# ═════════════════════════════════ rollback ═════════════════════════════════

def cmd_rollback(args) -> int:
    from golive.backends.factory import get_registry, get_storage
    registry = get_registry()
    storage = get_storage()
    site = registry.resolve(args.site)
    if site is None:
        print(t("publish.site_not_found", ref=args.site), file=sys.stderr)
        return 1

    snaps = storage.list_snapshots(site["site_id"])
    if not snaps:
        print(t("rollback.no_snapshots", name=site['name']), file=sys.stderr)
        return 1

    print(t("rollback.snapshot_count", name=site['name'], count=len(snaps)))
    for i, s in enumerate(snaps, 1):
        print(f"  [{i}] {s['ts']}  ({s['size'] // 1024} KB)")

    if args.dry_run:
        print(t("rollback.dry_run"))
        return 0

    target = snaps[0]
    if args.snapshot:
        matched = [s for s in snaps if s["ts"] == args.snapshot]
        if not matched:
            print(t("rollback.snapshot_not_found", ts=args.snapshot), file=sys.stderr)
            return 1
        target = matched[0]

    if not args.yes:
        try:
            ans = input(t("rollback.confirm", ts=target['ts'])).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(t("rollback.cancelled"))
            return 130
        if ans not in ("y", "yes"):
            print(t("rollback.cancelled"))
            return 0

    try:
        storage.rollback(site["site_id"], target["ts"])
    except (ValueError, OSError, RuntimeError):
        print("Rollback blocked. Check site permissions, model bindings and the selected snapshot.",
              file=sys.stderr)
        return 1
    if not isinstance(storage, LocalStorage):
        _record_manifest(storage.read(site["site_id"]), site["site_id"], args, "rollback")
    registry.touch(site["site_id"])
    print(t("rollback.done", ts=target['ts']))
    return 0


# ═════════════════════════════════ maintainer ═══════════════════════════════

def cmd_maintainer(args) -> int:
    """golive maintainer <add|remove|list> <site> [email] — editor ACL."""
    from golive.backends.factory import get_registry
    registry = get_registry()
    site = registry.resolve(args.site)
    if site is None:
        print(t("publish.site_not_found", ref=args.site), file=sys.stderr)
        return 1

    if args.maintainer_action == "list":
        owner = site.get("owner") or t("maintainer.list_owner_unset")
        maintainers = site.get("maintainers") or []
        print(t("maintainer.list_header", name=site['name'] or site['site_id']))
        print(t("maintainer.list_owner", owner=owner))
        print(t("maintainer.list_maintainers", maintainers=", ".join(maintainers) or t("maintainer.list_none")))
        editable = t("maintainer.list_editable_yes") if site.get("editable") else t("maintainer.list_editable_no")
        print(f"  editable:    {editable}")
        return 0

    email = (args.email or "").strip().lower()
    if not email or "@" not in email:
        print(t("maintainer.bad_email", action=args.maintainer_action,
                site=args.site), file=sys.stderr)
        return 1

    if args.maintainer_action == "add":
        maintainers = registry.add_maintainer(site["site_id"], email)
        print(t("maintainer.added", email=email))
    else:
        maintainers = registry.remove_maintainer(site["site_id"], email)
        print(t("maintainer.removed", email=email))
    print(t("maintainer.current_list", maintainers=", ".join(maintainers) or t("maintainer.list_none")))
    return 0


# ═════════════════════════════════ serve ════════════════════════════════════

def cmd_serve(args) -> int:
    """golive serve [start|status|stop|restart|logs] — HTTP server.

    No sub-action = foreground server (unchanged since v0.1). The
    sub-actions added in v0.7.1 manage a detached background process.
    """
    action = (getattr(args, "serve_action", "") or "").strip()
    if action:
        return _serve_manage(action, args)

    from golive.server.app import serve
    host = args.host
    if host is None:  # --host not given: golive.yaml server.host, else loopback
        try:
            from golive.config import get_config
            host = get_config().server.host or "127.0.0.1"
        except Exception:
            host = "127.0.0.1"
    from golive.config import get_config
    serve(host=host, port=args.port or get_config().server.port or DEFAULT_SERVE_PORT)
    return 0


def _serve_default_host(args) -> str:
    host = getattr(args, "host", None)
    if host:
        return host
    try:
        from golive.config import get_config
        return get_config().server.host or "127.0.0.1"
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def _serve_manage(action: str, args) -> int:
    """Background lifecycle sub-actions for `golive serve`."""
    from golive.core import service

    cfg_path = getattr(args, "config", "") or ""
    port_given = getattr(args, "port", None)
    from golive.config import get_config
    port = port_given or get_config().server.port or service.DEFAULT_PORT

    if action == "start":
        res = service.start(host=_serve_default_host(args), port=port,
                            config_path=cfg_path)
        if res["state"] == "started":
            print(t("serve.start.started", pid=res['pid']))
            print(t("serve.start.url", port=res['port']))
            print(t("serve.start.admin", port=res['port']))
            print(t("serve.start.log", log=res['log']))
            print(t("serve.start.stop"))
            return 0
        if res["state"] == "already-running":
            pid_str = f"(pid {res['pid']})" if res.get("pid") else ""
            print(t("serve.already_running", port=res['port'], pid=pid_str))
            print(t("serve.already_running_hint"))
            return 0
        print(t("serve.start_failed", message=res['message']), file=sys.stderr)
        return 1

    if action == "status":
        st = service.status(port=port_given,
                            host=getattr(args, "host", None))
        if not st["running"]:
            print(t("serve.status.not_running"))
            if st["stale_pidfile"]:
                print(t("serve.status.stale_pidfile", pidfile=st['pidfile']))
            if st["port_owner"] == "other":
                print(t("serve.status.port_taken", port=st['port']))
            print(t("serve.status.start_hint"))
            return 1
        pid = f"pid {st['pid']}" if st["pid"] else t("serve.status.pid_unknown")
        ver = st["version"] or t("serve.status.version_unknown")
        print(t("serve.status.running", version=ver, pid=pid, port=st['port']))
        if not st["managed"]:
            print(t("serve.status.foreign"))
        if st["started_at"]:
            print(t("serve.status.started_at", started_at=st['started_at']))
        if not st["version_match"]:
            print(t("serve.status.version_mismatch", cli_version=st['cli_version'], version=st['version']))
        print(t("serve.status.url", port=st['port']))
        print(t("serve.status.log", log=st['log']))
        return 0

    if action == "stop":
        res = service.stop()
        icon = "✅" if res["ok"] else "⚠️ "
        print(t("serve.stop.ok", icon=icon, message=res['message']))
        return 0 if res["ok"] else 1

    if action == "restart":
        from golive.backends.registry.settings_store import get_database_overrides
        overrides = get_database_overrides()
        host = getattr(args, "host", None) or overrides.get("server.host")
        restart_port = port_given or overrides.get("server.port")
        res = service.restart(host=host,
                              port=restart_port,
                              config_path=cfg_path)
        if res.get("stop", {}).get("message"):
            print(f"   {res['stop']['message']}")
        if res["state"] in ("started", "already-running"):
            pid_str = f"(pid {res['pid']})" if res.get("pid") else ""
            print(t("serve.restart.done", port=res['port'], pid=pid_str))
            return 0
        print(t("serve.restart.failed", message=res['message']), file=sys.stderr)
        return 1

    if action == "logs":
        n = getattr(args, "lines", 50)
        if getattr(args, "follow", False):
            return service.follow(n)
        rows = service.tail(n)
        if not rows:
            print(t("serve.logs.empty", log_path=service.log_path()))
            print(t("serve.logs.hint"))
            return 0
        for line in rows:
            print(line)
        return 0

    print(t("serve.unknown_action", action=action), file=sys.stderr)
    return 1


def cmd_admin(args) -> int:
    """golive admin open — print the admin portal URL."""
    from golive.config import get_config
    base = ""
    try:
        base = get_config().server.public_base
    except Exception:
        pass
    url = f"{base}/admin" if base else f"http://localhost:{args.port}/admin"
    print(t("admin.portal", url=url))
    print(t("admin.serve_hint", port=args.port))
    return 0


# ═════════════════════════════════ clone ════════════════════════════════════

def cmd_clone(args) -> int:
    from golive.core.clone_site import run_clone, save_to_local

    result = run_clone(
        args.url,
        use_headless=args.headless,
        analyze_only=args.analyze_only,
        backend_origin=args.backend_origin,
        skip_backend_rewrite=args.skip_backend_rewrite,
    )
    if args.analyze_only:
        print(t("clone.analyze_only"))
        return 0

    if result["source_zip"]:
        print(t("clone.zip_downloaded", source_zip=result['source_zip']))
        print(t("clone.zip_publish_hint", source_zip=result['source_zip'], name=args.name or result['name']))
        return 0

    html = result["html"]
    name = args.name or result["name"]

    if args.save_only or result["sensitive_findings"]:
        out = save_to_local(html, args.url)
        print(t("clone.saved", out=out))
        if result["sensitive_findings"]:
            print(t("clone.placeholders"))
        print(t("clone.publish_hint", out=out, name=name))
        return 0

    # direct publish through the same pipeline
    ns = argparse.Namespace(
        source="", entry="", name=name, slug=args.slug, style="",
        compress=True, skip_scan=False, update="", owner="",
        port=DEFAULT_SERVE_PORT,
    )
    # write html to temp file and reuse cmd_publish
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False,
                                     encoding="utf-8") as tmp:
        tmp.write(html)
        ns.source = tmp.name
    try:
        return cmd_publish(ns)
    finally:
        Path(ns.source).unlink(missing_ok=True)


# ═════════════════════════════════ preview ══════════════════════════════════

def cmd_preview(args) -> int:
    import pathlib

    from golive.core.preview_server import start_preview
    html_path = pathlib.Path(args.file).resolve() if args.file else None
    project_dir = pathlib.Path(args.dir).resolve() if args.dir else None
    if not any([html_path, project_dir, args.site]):
        print(t("preview.no_target"), file=sys.stderr)
        return 1
    start_preview(
        html_path=html_path,
        site_ref=args.site,
        project_dir=project_dir,
        entry_html=args.entry or None,
        initial_style=args.css_style,
        port=args.port,
        host=args.host,
        open_browser=not args.no_open,
    )
    return 0


# ═════════════════════════════════ styles ═══════════════════════════════════

def cmd_styles(args) -> int:
    from golive.core.css_style_enhancer import list_styles
    list_styles()
    return 0


# ═════════════════════════════════ doctor ═══════════════════════════════════

def _fmt_bytes(n: int) -> str:
    """Human-readable size (doctor output only)."""
    step = 1024.0
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < step or unit == "GB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= step
    return f"{val:.1f} GB"


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for p in path.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return total


def _doctor_home_info() -> dict:
    """GOLIVE_HOME + where it came from + writability."""
    import os as _os
    info = {"path": "", "source": "default (~/.golive)", "writable": False,
            "error": ""}
    if _os.environ.get("GOLIVE_HOME", "").strip():
        info["source"] = "$GOLIVE_HOME"
    try:
        home = get_home()
        info["path"] = str(home)
        probe = home / ".doctor_probe"
        probe.write_text("ok")
        probe.unlink()
        info["writable"] = True
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    return info


def _doctor_storage_info(cfg) -> dict:
    """Storage backend type, location and size."""
    backend = (cfg.storage.backend if cfg else "") or "local"
    out = {"backend": backend, "location": "", "sites": None,
           "size_bytes": None, "detail": "", "error": ""}
    try:
        if backend in ("", "local"):
            sites_dir = get_sites_dir()
            out["backend"] = "local"
            out["location"] = str(sites_dir)
            count = sum(1 for p in sites_dir.iterdir() if p.is_dir())
            size = _dir_size(sites_dir)
            out["sites"] = count
            out["size_bytes"] = size
            out["detail"] = t("doctor.storage.site_count_size", count=count, size=_fmt_bytes(size))
        elif backend == "s3":
            out["location"] = (getattr(cfg.storage, "s3_bucket", "")
                               or t("doctor.storage.bucket_unset"))
            out["detail"] = getattr(cfg.storage, "s3_endpoint", "") or ""
        elif backend == "supabase":
            out["location"] = (getattr(cfg.storage, "supabase_bucket", "")
                               or "golive-sites")
            out["detail"] = getattr(cfg.supabase, "url", "") or ""
        elif backend == 'webdav':
            from golive.backends.factory import get_storage
            storage = get_storage(cfg)  # validate without performing network I/O
            from urllib.parse import urlsplit
            target = urlsplit(storage.url)
            out['location'] = target.hostname or ''
            out['detail'] = 'WebDAV configuration valid; connection not probed'
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _doctor_registry_info(cfg) -> dict:
    """Registry backend type, location, site count and orphan check."""
    backend = (cfg.registry.backend if cfg else "") or "sqlite"
    out = {"backend": backend, "location": "", "sites": None,
           "missing_content": [], "detail": "", "error": ""}
    try:
        if backend in ("", "sqlite"):
            out["backend"] = "sqlite"
            out["location"] = str(get_registry_db())
            reg = SqliteRegistry()
        elif backend in ("postgres", "mysql"):
            # Postgres creates a plain `sites` table; golive_sites is the
            # Supabase name and reporting it here misleads operators.
            # Set location before connecting so a connection error still
            # tells the operator which table/env var was being used.
            from golive.backends.factory import sql_dsn_env
            dsn_env = sql_dsn_env(cfg, backend)
            out["location"] = f"sites (via ${dsn_env})"
            from golive.backends.factory import get_registry
            reg = get_registry(cfg)
        else:
            from golive.backends.factory import get_registry
            reg = get_registry(cfg)
            out["location"] = (getattr(cfg.registry, "supabase_table", "")
                               or "golive_sites")
        from golive.backends.registry import paginated_registry_list
        sites = paginated_registry_list(reg)
        out["sites"] = len(sites)
        out["detail"] = t("doctor.registry.site_count", count=len(sites))
        if (cfg.storage.backend if cfg else "local") in ("", "local"):
            storage = LocalStorage()
            out["missing_content"] = [s["site_id"] for s in sites
                                      if not storage.exists(s["site_id"])]
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _doctor_data_info(cfg) -> dict:
    """Data-layer backend type, location, table/row counts."""
    backend = (cfg.data.backend if cfg else "") or "sqlite"
    out = {"backend": backend, "location": "", "tables": None, "rows": None,
           "detail": "", "error": ""}
    try:
        if backend == "none":
            out["detail"] = t("doctor.data.disabled")
            return out
        if backend in ("", "sqlite"):
            import sqlite3
            out["backend"] = "sqlite"
            db = Path(getattr(cfg.data, "sqlite_path", "") or get_data_db())
            out["location"] = str(db)
            if not db.exists():
                out["tables"], out["rows"] = 0, 0
                out["detail"] = t("doctor.data.not_created")
                return out
            with sqlite3.connect(str(db), timeout=5) as conn:
                names = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'")]
                rows = 0
                for name in names:
                    try:
                        rows += conn.execute(
                            f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                    except Exception:  # noqa: BLE001
                        continue
            out["tables"], out["rows"] = len(names), rows
            out["detail"] = t("doctor.data.tables_rows",
                              tables=len(names), rows=rows,
                              size=_fmt_bytes(db.stat().st_size))
        elif backend in ("postgres", "mysql"):
            from golive.backends.factory import get_template_store, sql_dsn_env
            import os
            dsn_env = sql_dsn_env(cfg, backend)
            out["location"] = f"{cfg.data.templates_table} (via ${dsn_env})"
            if not os.environ.get(dsn_env, "").strip():
                out["error"] = f"${dsn_env} is not set"
                return out
            store = get_template_store(cfg)
            with store._conn() as conn:
                version = conn.execute("SELECT VERSION() AS version").fetchone()["version"]
                row = conn.execute(f"SELECT COUNT(*) AS n FROM {store.table}").fetchone()
            out["tables"], out["rows"] = 1, row["n"]
            label = "PostgreSQL" if backend == "postgres" else "MySQL"
            out["detail"] = f"connected, {label} {version}, {row['n']} rows"
        elif backend == "supabase":
            out["location"] = (getattr(cfg.data, "templates_table", "")
                               or "golive_templates")
            configured = bool(getattr(cfg.supabase, "configured", False))
            out["detail"] = ("configured" if configured
                             else t("doctor.data.supabase_unconfigured"))
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _doctor_service_info(port: int) -> dict:
    """Version/pid of the golive server currently answering on ``port``."""
    from golive.core import service
    out = {"running": False, "pid": None, "port": port, "version": "",
           "home": "", "data_backend": "", "version_match": True,
           "port_owner": "free", "stale_pidfile": False, "managed": False,
           "started_at": ""}
    try:
        st = service.status(port=port)
    except Exception:  # noqa: BLE001 — doctor must never crash
        return out
    out.update({
        "running": st["running"], "pid": st["pid"], "port": st["port"],
        "version": st["version"], "version_match": st["version_match"],
        "port_owner": st["port_owner"], "stale_pidfile": st["stale_pidfile"],
        "managed": st["managed"], "started_at": st["started_at"],
        "service_record": st.get("service_record"), "backend_match": st.get("backend_match"),
    })
    health = st.get("health") or {}
    out["home"] = str(health.get("home") or "")
    out["data_backend"] = str(health.get("data_backend") or "")
    return out


def _doctor_skill_info() -> dict:
    """Installed agent-skill locations and whether they match this golive."""
    out = {"packaged_version": "", "installs": [], "in_sync": None,
           "error": ""}
    try:
        from golive.core import skill_installer as si
        st = si.status()
        out["packaged_version"] = st.get("packaged_skill_version", "") or ""
        out["installs"] = [{"path": i["path"], "version": i["version"]}
                           for i in st.get("installs", [])]
        out["in_sync"] = st.get("in_sync")
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _doctor_deps_info() -> list:
    specs = (("bs4", t("doctor.dep.bs4"), True),
             ("requests", t("doctor.dep.requests"), True),
             ("yaml", t("doctor.dep.yaml"), True),
             ("PIL", t("doctor.dep.pil"), False))
    out = []
    for mod, hint, required in specs:
        try:
            __import__(mod)
            ok = True
        except ImportError:
            ok = False
        out.append({"module": mod, "available": ok, "required": required,
                    "hint": hint})
    return out


def _doctor_collect(port: int) -> dict:
    """Gather the whole report (shared by the text and --json renderers)."""
    import golive

    try:
        from golive.config import get_config
        cfg = get_config()
    except Exception:  # noqa: BLE001
        cfg = None

    admin_url = ""
    try:
        base = cfg.server.public_base if cfg else ""
    except Exception:  # noqa: BLE001
        base = ""
    admin_url = f"{base}/admin" if base else f"http://localhost:{port}/admin"

    from golive.core.environment import collect_environment
    return {
        "environment": collect_environment(cfg) if cfg else {},
        "cli_version": golive.__version__,
        "home": _doctor_home_info(),
        "service": _doctor_service_info(port),
        "storage": _doctor_storage_info(cfg),
        "registry": _doctor_registry_info(cfg),
        "data": _doctor_data_info(cfg),
        "skill": _doctor_skill_info(),
        "scans": _doctor_scans_info(cfg),
        "deps": _doctor_deps_info(),
        "admin_url": admin_url,
    }


def _doctor_scans_info(cfg) -> dict:
    """How many sites have a scan on record, and how many do not.

    The useful fact is the gap: a site with no scan record was published by
    an older version or restored around the scanner, and nobody has checked
    what is on it.
    """
    info = {"total": 0, "sites_with_scan": 0, "sites_without_scan": 0,
            "keep": getattr(cfg.security, "scan_keep", 0), "error": ""}
    try:
        from golive.backends.factory import get_registry
        from golive.backends.registry import paginated_registry_list
        from golive.backends.registry.scans_store import get_scans_store
        store = get_scans_store()
        info["total"] = store.count()
        sites = paginated_registry_list(get_registry())
        for site in sites:
            if store.latest_for_site(site.get("site_id", "")):
                info["sites_with_scan"] += 1
            else:
                info["sites_without_scan"] += 1
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    return info


def _doctor_problems(rep: dict) -> list:
    """Blocking issues only — warnings are printed but do not fail doctor."""
    problems = []
    if not rep["home"]["writable"]:
        problems.append(t("doctor.problem_home_not_writable", error=rep['home']['error']))
    if rep["registry"]["error"]:
        problems.append(t("doctor.problem_registry", error=rep['registry']['error']))
    if rep["storage"]["error"]:
        problems.append(t("doctor.problem_storage", error=rep['storage']['error']))
    if rep["data"]["error"]:
        problems.append(t("doctor.problem_data", error=rep['data']['error']))
    for dep in rep["deps"]:
        if dep["required"] and not dep["available"]:
            problems.append(t("doctor.problem_dep", module=dep['module'], hint=dep['hint']))
    return problems


def _disp_width(text: str) -> int:
    """Display width: East-Asian wide glyphs and emoji count as two cells."""
    import unicodedata
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _disp_width(text))


def _doctor_render(rep: dict, port: int) -> None:
    """One screen: version, service, three backends, skill, portal."""
    label_w, value_w = 16, 46

    def row(label: str, value: str, note: str = "") -> None:
        if note:
            print(f"{_pad(label, label_w)} {_pad(value, value_w)}  "
                  f"{note}".rstrip())
        else:
            print(f"{_pad(label, label_w)} {value}".rstrip())

    def paren(detail: str) -> str:
        """Wrap a detail string in brackets without doubling them up."""
        if not detail:
            return ""
        if detail[0] in "(⚠❌✅":
            return detail
        return f"({detail})"

    print(t("doctor.title"))
    row("golive", rep["cli_version"], t("doctor.cli_version"))

    svc = rep["service"]
    if svc["running"]:
        ver = svc["version"] or t("doctor.service_unknown_version")
        pid = f"pid {svc['pid']}" if svc["pid"] else "pid ?"
        if not svc["version"]:
            note = t("doctor.service_no_version_note")
        elif svc["version_match"]:
            note = t("doctor.service_version_ok")
        else:
            note = t("doctor.service_version_mismatch")
        row("running service", f"{ver}  {pid}  port {svc['port']}", note)
        if not svc["version_match"]:
            print(t("doctor.service_version_mismatch_detail",
                    pad=" " * label_w, cli_version=rep['cli_version'], version=svc['version']))
        elif not svc["version"]:
            print(t("doctor.service_no_version_detail", pad=" " * label_w))
    elif svc["port_owner"] == "other":
        row("running service", t("doctor.service_not_running"),
            t("doctor.service_port_taken", port=svc['port']))
    else:
        row("running service", t("doctor.service_not_running"),
            t("doctor.service_start_hint", port=svc['port']))
    if svc["stale_pidfile"]:
        print(t("doctor.service_stale_pidfile", pad=" " * label_w))
        if svc.get("service_record"):
            row("service record", "ignored: " + svc["service_record"]["reason"])
    if svc.get("backend_match") is False:
        row("server backend", svc["data_backend"], "differs from CLI configuration — restart the server")

    home = rep["home"]
    row("GOLIVE_HOME", home["path"] or t("doctor.home_unavailable"),
        f"(from {home['source']})" if home["writable"]
        else t("doctor.home_not_writable", error=home['error']))

    st = rep["storage"]
    row("storage", f"{st['backend']} → {st['location'] or t('doctor.unknown')}",
        paren(st["detail"]) or (t("doctor.storage_error", error=st['error']) if st["error"] else ""))

    rg = rep["registry"]
    row("registry", f"{rg['backend']} → {rg['location'] or t('doctor.unknown')}",
        paren(rg["detail"]) or (t("doctor.registry_error", error=rg['error']) if rg["error"] else ""))
    if rg["missing_content"]:
        miss = rg["missing_content"]
        print(t("doctor.missing_content",
                pad=" " * label_w, count=len(miss),
                first=", ".join(miss[:3]),
                more=" ..." if len(miss) > 3 else ""))

    dt = rep["data"]
    row("data backend", f"{dt['backend']} → {dt['location'] or t('doctor.no_data_location')}",
        paren(dt["detail"]) or (t("doctor.data_error", error=dt['error']) if dt["error"] else ""))

    sk = rep["skill"]
    if sk["error"]:
        row("skill", t("doctor.skill_check_failed", error=""),
            t("doctor.skill_check_failed", error=sk['error']))
    elif not sk["installs"]:
        row("skill", t("doctor.skill_not_installed"), t("doctor.skill_install_hint"))
    else:
        for item in sk["installs"]:
            ver = item["version"] or t("doctor.skill_no_version")
            mark = t("doctor.skill_mismatch") if item["version"] != sk["packaged_version"] else \
                t("doctor.service_version_ok")
            row("skill", f"{item['path']}  {ver}", mark)

    sc = rep.get("scans") or {}
    if sc.get("error"):
        row("scan history", t("doctor.scans_error", error=sc["error"]))
    else:
        keep = sc.get("keep", 0)
        row("scan history",
            t("doctor.scans_summary",
              total=sc.get("total", 0),
              checked=sc.get("sites_with_scan", 0),
              keep=(keep if keep > 0 else t("doctor.scans_keep_all"))),
            t("doctor.scans_unchecked", n=sc["sites_without_scan"])
            if sc.get("sites_without_scan") else "")

    row("admin portal", rep["admin_url"])
    environment = rep.get("environment") or {}
    if environment:
        row("Python SSL", environment["ssl"]["implementation"])
        row("proxy", ", ".join(environment["proxy"]["environment_variables"]) or "no shell proxy variables", "remote TLS not tested")
        for warning in environment.get("warnings", []):
            print("  ⚠️ " + warning)
        if environment.get("mysql"):
            row("MySQL preflight", environment["mysql"]["hint"])


    missing_deps = [d for d in rep["deps"] if not d["available"]]
    if missing_deps:
        print()
        for dep in missing_deps:
            level = "❌" if dep["required"] else "⚠️ "
            print(t("doctor.deps_missing", level=level, module=dep['module'], hint=dep['hint']))


def _doctor_target_port(args) -> int:
    """Which port doctor should look at.

    An explicit ``--port`` always wins. Otherwise prefer the port the
    managed server actually recorded in its pidfile: a user who ran
    ``golive serve start --port 9000`` should not be told "not running"
    just because doctor guessed the default.
    """
    from golive.config import get_config
    from golive.core.context import resolve_server_port
    return resolve_server_port(get_config(), getattr(args, "port", None))[0]


def _doctor_site_info(ref: str) -> dict:
    """Compare what a site's manifest claims against the page on disk.

    Reports only. A mismatch has several possible causes — the file was edited
    outside golive, a publish was interrupted, the manifest predates a
    feature — and picking one to "fix" automatically would mean overwriting
    either the page or the record of it. Which is the wrong one to lose
    depends on why they differ, so that call stays with the user.
    """
    import hashlib

    # Through the factory, not SqliteRegistry directly: this has to report on
    # whichever registry and storage the install actually uses.
    from golive.backends.factory import get_registry, get_storage

    info = {"ref": ref, "found": False, "site_id": "", "slug": "",
            "manifest": None, "policy": None, "checks": [], "problems": []}

    registry = get_registry()
    site = registry.resolve(ref)
    if site is None:
        info["problems"].append(t("doctor.site.not_found", ref=ref))
        return info

    info.update(found=True, site_id=site["site_id"],
                slug=site.get("slug") or "")

    html = ""
    try:
        html = get_storage().read(site["site_id"]) or ""
    except Exception as e:              # noqa: BLE001
        info["problems"].append(t("doctor.site.unreadable", error=str(e)))
    info["bytes"] = len(html.encode("utf-8", "replace"))

    if not html:
        return info

    from golive.inject import layers_present

    present = layers_present(html)
    info["layers"] = present

    try:
        from golive.backends.registry.sqlite_manifest import get_manifests
        store = get_manifests()
        manifest = store.get_manifest(site["site_id"])
        info["policy"] = store.get_policy(site["site_id"])
    except Exception as e:              # noqa: BLE001
        info["problems"].append(t("doctor.site.no_manifest_store",
                                  error=str(e)))
        return info

    info["manifest"] = manifest
    if manifest is None:
        # Not a fault: sites published before manifests existed have none,
        # and one appears on the next publish.
        info["checks"].append(t("doctor.site.manifest_missing"))
    else:
        live = hashlib.sha256(html.encode("utf-8", "replace")).hexdigest()
        if live == manifest["content_sha256"]:
            info["checks"].append(t("doctor.site.hash_match"))
        else:
            info["problems"].append(t(
                "doctor.site.hash_mismatch",
                stored=manifest["content_sha256"][:12], live=live[:12]))

        claimed = list(manifest.get("injections") or [])
        missing = [k for k in claimed if k not in present]
        extra = [k for k in present if k not in claimed]
        if missing:
            info["problems"].append(t("doctor.site.layers_missing",
                                      layers=", ".join(missing)))
        if extra:
            info["problems"].append(t("doctor.site.layers_extra",
                                      layers=", ".join(extra)))
        if not missing and not extra:
            info["checks"].append(t("doctor.site.layers_match",
                                    layers=", ".join(claimed) or "none"))

    policy = info["policy"] or {}
    if policy.get("watermark_enabled") and "watermark" not in present:
        # The case that made policies worth storing: the page stopped saying
        # it was internal and nothing reported that it had.
        info["problems"].append(t("doctor.site.policy_watermark_absent"))
    elif policy.get("watermark_enabled"):
        info["checks"].append(t("doctor.site.policy_watermark_ok"))

    return info


def _doctor_render_site(info: dict) -> None:
    print(t("doctor.site.header", ref=info["ref"]))
    if not info["found"]:
        return
    print(f"   site_id: {info['site_id']}")
    if info.get("slug"):
        print(f"   slug:    {info['slug']}")
    print(t("doctor.site.size", bytes=info.get("bytes", 0)))
    manifest = info.get("manifest")
    if manifest:
        print(t("doctor.site.published",
                at=manifest["published_at"],
                version=manifest["published_with"] or "?",
                source=manifest["source_type"]))
        if manifest.get("data_models"):
            print(t("doctor.site.data_models",
                    models=", ".join(manifest["data_models"])))
    for line in info["checks"]:
        print(f"   ✅ {line}")


def cmd_doctor(args) -> int:
    # `--site ''` used to fall through to the whole-install check, because an
    # empty string is falsy — so a script whose variable interpolation failed
    # got a healthy exit 0 for a site that was never looked at. Distinguish
    # "not asked for" (None) from "asked for, with nothing" (empty).
    if getattr(args, "site", None) is not None and not str(args.site).strip():
        if getattr(args, "json", False):
            from golive.core.cli_output import emit_error
            emit_error("doctor", "doctor", "invalid_arguments", t("doctor.site.empty_ref"))
        else:
            print(t("doctor.site.empty_ref"), file=sys.stderr)
        return 2
    if getattr(args, "site", ""):
        info = _doctor_site_info(args.site)
        if getattr(args, "json", False):
            import json as _json
            info["ok"] = not info["problems"]
            print(_json.dumps(info, ensure_ascii=False, indent=2,
                              default=str))
            return 1 if info["problems"] else 0
        _doctor_render_site(info)
        print()
        if info["problems"]:
            print(t("doctor.problems_found", count=len(info["problems"])))
            for prob in info["problems"]:
                print(f"  ❌ {prob}")
            # Reports only — say so, so nobody waits for it to repair things.
            print(t("doctor.site.reports_only"))
            return 1
        print(t("doctor.site.healthy"))
        return 0

    port = _doctor_target_port(args)
    rep = _doctor_collect(port)
    from golive.core.state import inventory
    rep['local_state'] = inventory()
    problems = _doctor_problems(rep)
    rep["problems"] = problems
    rep["ok"] = not problems

    if getattr(args, "json", False):
        import json as _json
        print(_json.dumps(rep, ensure_ascii=False, indent=2, default=str))
        return 1 if problems else 0

    _doctor_render(rep, port)
    print()
    if problems:
        print(t("doctor.problems_found", count=len(problems)))
        for prob in problems:
            print(f"  ❌ {prob}")
        return 1
    print(t("doctor.healthy"))
    return 0


# ═════════════════════════════════ db / data ════════════════════════════════

def cmd_db(args) -> int:
    """golive db init — create local tables / print remote table schemas."""
    from golive.backends.data.supabase import CREATE_TABLE_SQL as TPL_SQL
    from golive.backends.data.supabase import DEFAULT_TABLE as TPL_TABLE
    from golive.backends.registry.supabase_store import CREATE_TABLE_SQL as REG_SQL
    from golive.backends.registry.supabase_store import DEFAULT_TABLE as REG_TABLE
    from golive.config import get_config

    cfg = get_config()
    reg_table = cfg.registry.supabase_table or REG_TABLE
    tpl_table = cfg.data.templates_table or TPL_TABLE

    # Rendering DDL must also work before credentials/drivers are installed.
    if args.print_sql and any(b in ("postgres", "mysql")
                              for b in (cfg.registry.backend, cfg.data.backend)):
        import importlib
        for layer, backend in (("registry", cfg.registry.backend), ("data", cfg.data.backend)):
            if backend not in ("postgres", "mysql", "supabase"):
                continue
            module = ("supabase" if layer == "data" else "supabase_store") if backend == "supabase" else backend + "_store"
            schema = importlib.import_module(f"golive.backends.{layer}.{module}").CREATE_TABLE_SQL
            table = tpl_table if layer == "data" else reg_table
            if layer == "data" and backend == "mysql":
                import re
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", table):
                    raise ValueError("Invalid MySQL table name")
            print(schema.format(table=table))
        return 0

    # Postgres backends create tables on first use (like SQLite) but need
    # psycopg installed and GOLIVE_PG_DSN set.
    if "mysql" in (cfg.registry.backend, cfg.data.backend):
        from golive.backends.factory import get_registry, get_template_store
        try:
            if cfg.registry.backend == "mysql":
                get_registry(cfg)
                print("MySQL registry table ready")
            if cfg.data.backend == "mysql":
                get_template_store(cfg)
                print("MySQL data table ready")
        except (ImportError, RuntimeError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if not args.print_sql and "postgres" not in (cfg.registry.backend, cfg.data.backend):
            return 0
    pg_registry = cfg.registry.backend == "postgres"
    pg_data = cfg.data.backend == "postgres"
    if pg_registry or pg_data:
        dsn_env = cfg.registry.postgres_dsn_env or "GOLIVE_PG_DSN"
        import os as _os
        if not _os.environ.get(dsn_env, "").strip():
            print(f"⚠️  ${dsn_env} is not set — cannot connect to Postgres.",
                  file=sys.stderr)
            print("   Set it to a libpq connection string, e.g.:",
                  file=sys.stderr)
            print(f"   export {dsn_env}='host=localhost dbname=golive user=postgres'",
                  file=sys.stderr)
            return 1
        try:
            import psycopg  # noqa: F401
        except ImportError:
            print("⚠️  psycopg is required for the postgres backend.",
                  file=sys.stderr)
            print("   pip install 'html-golive[postgres]'", file=sys.stderr)
            return 1
        if pg_registry:
            from golive.backends.factory import get_registry
            get_registry()
            print(f"✅ Postgres registry table ready (DSN via ${dsn_env})")
        if pg_data:
            from golive.backends.factory import get_template_store
            store = get_template_store()
            if store is not None:
                print(f"✅ Postgres data table ready: {store.table} (DSN via ${dsn_env})")
        if not args.print_sql:
            return 0

    # Local backends create their own tables on first use — report and exit
    # unless the user explicitly asked for the remote SQL.
    local_registry = cfg.registry.backend in ("", "sqlite")
    local_data = cfg.data.backend in ("", "sqlite")
    if (local_registry or local_data) and not args.print_sql:
        from golive.core.paths import get_home
        if local_registry:
            from golive.backends.factory import get_registry
            get_registry()
            print(t("db.registry_ready", path=get_home() / 'registry.db'))
        if local_data:
            from golive.backends.data.sqlite_store import TemplateStore
            store = TemplateStore()
            print(t("db.data_ready", path=store.db_path, table=store.table))
        if local_registry and local_data:
            print(t("db.local_auto"))
            return 0

    sql = ("-- golive registry table\n" + REG_SQL.format(table=reg_table)
           + "\n-- golive data-layer (TemplateAPI) table\n"
           + TPL_SQL.format(table=tpl_table))

    if args.print_sql or not cfg.supabase.configured:
        print(sql)
        if not cfg.supabase.configured:
            print(t("db.supabase_unconfigured"), file=sys.stderr)
        return 0

    # supabase configured & no --print-sql: PostgREST cannot run DDL —
    # point the user at the SQL editor rather than pretending we can.
    print(sql)
    print(t("db.postgrest_no_ddl"), file=sys.stderr)
    return 0


def cmd_data(args) -> int:
    """Template rows; JSON mutations use one stable result envelope."""
    import json
    from golive.backends.factory import get_template_store

    want_json = getattr(args, "json", False)

    def emit(ok, code, row=None, error=None, uncertain=False):
        result = {"ok": ok, "operation": args.action, "code": code,
                  "id": row.get("id") if row else (args.id or None), "record": row}
        if uncertain:
            result["write_state"] = "unknown"
        if error:
            result["error"] = error
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))

    def fail(code, message, uncertain=False):
        if want_json:
            emit(False, code, error=message, uncertain=uncertain)
        else:
            print(message, file=sys.stderr)
        return 1

    def load_content(raw):
        if not raw:
            return None
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        from golive.core.cli_output import decode_json
        return decode_json(raw)

    try:
        if args.action in ("get", "update", "delete", "sort") and not args.id:
            return fail("invalid_arguments", "--id is required")
        if args.action in ("create", "upsert") and not args.name:
            return fail("invalid_arguments", "--name is required")
        if args.action == "sort" and getattr(args, "sort_index", None) is None:
            return fail("invalid_arguments", "--sort-index is required")
        page_no = getattr(args, "page_no", 1)
        page_size = getattr(args, "page_size", None)
        page_size = page_size if page_size is not None else getattr(args, "limit", 20)
        if page_no < 1 or page_size < 1:
            return fail("invalid_arguments", "--page-no and --page-size/--limit must be positive")
        try:
            content = load_content(args.content) if args.action in ("create", "update", "upsert") else None
        except (ValueError, OSError):
            return fail("invalid_input", "Invalid JSON or input file; no data write was attempted.")
        store = get_template_store()
        if store is None:
            return fail("backend_disabled", t("data.disabled"))
        if args.action == "list":
            data = store.list(args.model_code, name_prefix=args.name,
                              page_no=page_no, page_size=page_size)
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
            return 0
        if args.action == "get":
            row = store.get(args.id)
            if row is None:
                return fail("not_found", t("data.template_not_found", id=args.id))
            print(json.dumps(row, ensure_ascii=False, indent=2, default=str))
            return 0
        if args.action == "create":
            row = store.create(args.model_code, args.name,
                               content=content, description=args.desc)
            message = t("data.created", id=row["id"])
        elif args.action == "upsert":
            row = store.upsert(args.model_code, args.name, content=content)
            message = t("data.upserted", id=row["id"])
        elif args.action in ("update", "sort"):
            patch = {}
            if args.action == "sort":
                patch["sort_index"] = args.sort_index
            else:
                if args.name:
                    patch["name"] = args.name
                if args.content:
                    patch["content"] = content
                if args.desc:
                    patch["desc"] = args.desc
            row = store.update(args.id, patch)
            message = t("data.updated", id=row["id"])
        elif args.action == "delete":
            if not store.delete(args.id):
                return fail("not_found", t("data.not_found"))
            row = {"id": args.id}
            message = t("data.deleted")
        else:
            return fail("invalid_arguments", t("data.unknown_action", action=args.action))
        if want_json:
            emit(True, "ok", row=row)
        else:
            print(message)
        return 0
    except KeyError:
        return fail("not_found", t("data.template_not_found", id=args.id))
    except Exception as error:  # Never expose driver messages or connection credentials.
        from golive.core.cli_output import failure_code
        code = failure_code(error)
        uncertain = args.action not in ("list", "get") and code in ("backend_timeout", "backend_unavailable", "backend_error")
        return fail(code, "Data operation failed; check backend configuration, connectivity and constraints.", uncertain=uncertain)


# ═════════════════════════════════ skill ════════════════════════════════════

def cmd_skill(args) -> int:
    """golive skill <install|status|path> — the bundled agent skill."""
    from golive.core import skill_installer as si

    action = args.skill_action
    try:
        if action == "path":
            path = si.packaged_skill_dir()
            print(path)
            if not (path / "SKILL.md").is_file():
                print(t("skill.no_skill_md"), file=sys.stderr)
                return 1
            return 0

        if action == "status":
            return _skill_status(si, args.target)

        # install
        if getattr(args, "list_targets", False):
            return _skill_list_targets(si)

        res = si.install(target=args.target or None,
                         from_github=args.from_github,
                         force=args.force)
        ver_str = f" v{res['version']}" if res['version'] else ""
        print(t("skill.installed", name=res['name'], version=ver_str))
        origin = t("skill.source", origin='GitHub' if res['origin'] == 'github' else 'bundled', source=res['source'])
        print(f"   {origin.lstrip()}")
        print(t("skill.installed_to", path=res['installed_to']))
        more = " ..." if len(res['files']) > 4 else ""
        print(t("skill.file_count", count=len(res['files']),
                first=", ".join(res['files'][:4]), more=more))
        if res["backup"]:
            print(t("skill.backup", backup=res['backup']))
        print(t("skill.next_step"))
        return 0
    except si.NoAgentDetected as e:
        # Not an error: the user simply has no AI agent installed. Say so
        # plainly, on stdout, and exit 0 — a red ✗ here reads as breakage.
        print(t("skill.not_applicable", detail=e))
        return 0
    except si.SkillInstallError as e:
        print(t("skill.install_error", error=e), file=sys.stderr)
        return 1


def _skill_list_targets(si) -> int:
    """`golive skill install --list-targets` — look, don't touch."""
    cands = si.detect_targets()
    viable = [c for c in cands if c.exists or c.agent_present]
    print(t("skill.targets_header"))
    if viable:
        for i, c in enumerate(viable, 1):
            print(f"  [{i}] {c.describe()}")
    else:
        print(t("skill.no_agents"))
    others = [c for c in cands if c not in viable]
    if others:
        print(t("skill.other_candidates"))
        for c in others:
            print(f"      {c.path}  [{c.agent}]")
    print(t("skill.install_first"))
    return 0


def _skill_status(si, target=None) -> int:
    """Compare only the requested install root, or all detected locations."""
    st = si.status(target=target)
    print(t("skill.status_golive_version", version=st['golive_version']))
    print(t("skill.status_packaged_version",
            version=st['packaged_skill_version'] or t("skill.status_packaged_unknown")))
    print(t("skill.status_packaged_path", path=st['packaged_skill_path']))
    if not st["installs"]:
        if target:
            print(t("skill.status_target_missing", path=si.resolve_target(target) / si.SKILL_NAME))
            return 1
        print(t("skill.status_not_found", count=len(st['candidates'])))
        return 0
    print(t("skill.status_found_in", count=st['install_count']))
    for item in st["installs"]:
        mark = t("skill.status_version_ok_mark") if item["version"] == \
            st["packaged_skill_version"] else t("skill.status_version_mismatch_mark")
        ver = item["version"] or t("skill.status_version_unknown")
        agent = item.get("agent", "")
        print(f"  {mark} {ver}  {item['path']}"
              f"{'  [' + agent + ']' if agent else ''}")
        if item["error"]:
            print(t("skill.status_error", error=item['error']))
    if st["install_count"] > 1:
        print(t("skill.status_multi_hint"))
    if st["stale"]:
        hint = t("skill.status_stale")
        if target:
            import shlex
            hint += " --target " + shlex.quote(str(si.resolve_target(target)))
        print(hint)
        return 0
    print(t("skill.status_latest"))
    return 0


# ═════════════════════════════════ context ══════════════════════════════════

def cmd_context(args) -> int:
    """golive context — which GOLIVE_HOME / config / data am I using?"""
    import json as _json

    from golive.core import context as ctx
    info = ctx.collect(port=args.port)
    if args.json:
        print(_json.dumps(info, ensure_ascii=False, indent=2, default=str))
        return 0
    print(ctx.render(info))
    return 0


# ═════════════════════════════════ init ═════════════════════════════════════

def cmd_init(args) -> int:
    """golive init — one command from pip install to three working URLs."""
    from golive.core.init_wizard import InitOptions, run

    code, _steps = run(InitOptions(
        home=args.home,
        port=args.port,
        host=args.host or "127.0.0.1",
        skip_skill=args.skip_skill,
        no_serve=args.no_serve,
        background=getattr(args, "background", False),
        skill_target=args.skill_target,
    ))
    return code


# ═════════════════════════════════ demo ═════════════════════════════════════

def cmd_demo(args) -> int:
    """golive demo <install|remove|status> — the two bundled examples."""
    from golive.core import demo

    try:
        if args.demo_action == "status":
            st = demo.status()
            print(t("demo.status_header", published=st['published'], total=st['total']))
            for d in st["demos"]:
                mark = "✅" if d["published"] else "  "
                print(f"  {mark} /{d['slug']:<12} {d['description']}")
            if st["published"] < st["total"]:
                print(t("demo.publish_hint"))
            return 0

        if args.demo_action == "install":
            res = demo.install()
            for d in res["demos"]:
                verb = t("demo.install_created") if d["action"] == "created" else t("demo.install_updated")
                print(t("demo.install_created" if d["action"] == "created" else "demo.install_updated",
                        slug=d['slug'], description=d['description']))
            u = demo.urls(port=args.port)
            print(t("demo.static_url", url=u['demo-static']))
            print(t("demo.crud_url", url=u['demo-crud']))
            print(t("demo.serve_hint", port=args.port))
            return 0

        # remove
        res = demo.remove(drop_data=not args.keep_data)
        if res["removed"]:
            print(t("demo.removed", sites=", ".join(res['removed'])))
        if res["missing"]:
            print(t("demo.missing", sites=", ".join(res['missing'])))
        if res["rows_deleted"]:
            print(t("demo.rows_deleted", count=res['rows_deleted']))
        return 0
    except demo.DemoError as e:
        print(t("demo.error", error=e), file=sys.stderr)
        return 1


# ═════════════════════════════════ verify ═══════════════════════════════════

def _verify_http(port: int, method: str, path: str, body=None,
                 headers=None, timeout: float = 8.0):
    """Call the running server over a real socket and return (status, payload).

    Deliberately *not* a direct ``data_api.handle()`` call. The 0.7.6 outage
    was a routing guard that rejected Postgres with a 404 *before* reaching
    that handler, so an in-process call would have reported success while
    real pages were broken. This is the layer the browser actually talks to.
    """
    import urllib.error
    import urllib.request
    url = f"http://127.0.0.1:{port}{path}"
    data = body if isinstance(body, bytes) else (
        body.encode("utf-8") if body else None)
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    if not raw:
        return status, None
    try:
        import json as _j
        return status, _j.loads(raw)
    except Exception:  # noqa: BLE001 — non-JSON body is still diagnostic
        return status, raw


def _run_verify(args):
    """golive verify — end-to-end self-check.

    Really runs the full chain: start a temporary server, /health, publish
    a test page, inspect the injected TemplateAPI, write/read/delete data,
    then clean up.  --keep preserves the test site; --json gives CI output.
    """
    import json as _json
    import socket
    import threading
    import time
    import urllib.request

    from golive.config import get_config
    from golive import __version__ as cli_version
    from golive.backends.factory import (data_backend_ready,
                                         is_server_proxied_data)
    from golive.server.app import make_server, _health_payload

    def _result(steps, want_json, exit_code=0, success_msg=None, keep=False, port=None, site_id=None):
        # Keep the same steps object so finally/cleanup can affect the outcome
        # before anything is printed or an exit code is chosen.
        return dict(steps=steps, exit_code=exit_code, success_msg=success_msg,
                    keep=keep, port=port, site_id=site_id)

    cfg = get_config()
    keep = getattr(args, "keep", False)
    want_json = getattr(args, "json", False)

    steps = []  # [{step, ok, detail}] for --json

    def _record(step, ok, detail):
        steps.append({"step": step, "ok": ok, "detail": detail})

    # ── pick a free port (not 8787) ──
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    port = _free_port()
    srv = None
    test_site_id = None
    test_row_id = None
    store = None
    remote_verify_client = None

    # Determine backend shape up front for messaging
    ready, backend_label = data_backend_ready(cfg)
    proxied = is_server_proxied_data(cfg)

    if cfg.data.backend == "mysql":
        from golive.backends.factory import get_template_store
        try:
            get_template_store(cfg)
        except Exception as exc:
            _record("preflight", False, str(exc))
            return _result(steps, want_json, exit_code=1)

    # ── postgres preflight (before starting a server) ──
    if cfg.data.backend == "postgres":
        import os as _os
        dsn_env = cfg.registry.postgres_dsn_env or "GOLIVE_PG_DSN"
        if not _os.environ.get(dsn_env, "").strip():
            msg = t("verify.postgres_no_dsn")
            _record("preflight", False, msg)
            return _result(steps, want_json, exit_code=1)
        try:
            import psycopg  # noqa: F401
        except ImportError:
            msg = t("verify.postgres_no_driver")
            _record("preflight", False, msg)
            return _result(steps, want_json, exit_code=1)

    # ── data.backend: none ──
    if cfg.data.backend == "none":
        # We can still start a server and publish, just no data path.
        pass

    # ── supabase: pages call Supabase directly, no local /api/data ──
    if cfg.data.backend == "supabase" and not ready:
        # Supabase configured but not ready (missing url/key)
        msg = t("verify.supabase_skip")
        _record("supabase", False, msg)
        return _result(steps, want_json, exit_code=1)

    try:
        # 1. Start a temporary server
        try:
            srv = make_server("127.0.0.1", port)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            time.sleep(0.5)  # let it bind
            _record("server", True, t("verify.server_started", port=port))
        except Exception as e:
            _record("server", False, t("verify.server_failed", error=e))
            return _result(steps, want_json, exit_code=1)

        # 2. /health real request
        try:
            url = f"http://127.0.0.1:{port}/health"
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5) as resp:
                health = _json.loads(resp.read().decode("utf-8"))
            srv_version = health.get("version", "")
            if srv_version and srv_version != cli_version:
                _record("health", False,
                        t("verify.health_mismatch",
                          cli_version=cli_version,
                          server_version=srv_version))
                return _result(steps, want_json, exit_code=1)
            _record("health", True,
                    t("verify.health_ok", version=srv_version or cli_version))
        except Exception as e:
            _record("health", False, t("verify.health_failed", error=e))
            return _result(steps, want_json, exit_code=1)

        # 3. Publish a test page with TemplateAPI injection
        test_html = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<title>golive-verify</title></head>"
            "<body><h1>verify test page</h1></body></html>"
        )
        try:
            from golive.core import publish_utils
            from golive.backends.factory import get_registry, get_storage
            reg = get_registry(cfg)
            sto = get_storage(cfg)

            model_code = "verify_test"
            # Inject TemplateAPI into the test page
            from golive.inject import template_api
            html_with_injection = template_api.inject_into_html(
                test_html, model_code, cfg=cfg)

            site = reg.create(
                name="golive-verify-test",
                owner="verify",
            )
            test_site_id = site["site_id"]
            sto.publish(html_with_injection, test_site_id)
            _record("publish", True,
                    t("verify.publish_ok", site_id=test_site_id))
        except Exception as e:
            _record("publish", False, t("verify.publish_failed", error=e))
            return _result(steps, want_json, exit_code=1)

        # 4. Inspect injection: check mode, baseUrl, no leaked secrets
        try:
            from golive.inject import template_api as _ta
            js = _ta.generate_js_from_config("verify_test", cfg=cfg)

            # Check mode
            if cfg.data.backend == "supabase":
                expected_mode = "supabase"
            elif proxied:
                expected_mode = "local"
            else:
                expected_mode = "local"

            # Extract mode from generated JS
            import re as _re
            mode_match = _re.search(r"mode\s*:\s*\"(\w+)\"", js)
            actual_mode = mode_match.group(1) if mode_match else ""

            if actual_mode and actual_mode != expected_mode:
                _record("inject", False,
                        t("verify.inject_bad_mode",
                          mode=actual_mode, expected=expected_mode,
                          backend=cfg.data.backend))
                return _result(steps, want_json, exit_code=1)

            # Check for leaked secrets
            for secret in ("GOLIVE_MYSQL_DSN", "mysql://", "GOLIVE_PG_DSN", "postgresql://", "postgres://",
                           "GOLIVE_SUPABASE_ANON_KEY", "service_role"):
                if secret in js and cfg.data.backend != "supabase":
                    _record("inject", False,
                            t("verify.inject_leaked", secret=secret))
                    return _result(steps, want_json, exit_code=1)

            # For supabase, the anon key is expected in the page —
            # only flag it as a leak for server-proxied backends
            base_url_match = _re.search(r'baseUrl\s*:\s*"([^"]+)"', js)
            base_url_val = base_url_match.group(1) if base_url_match else ""

            _record("inject", True,
                    t("verify.inject_ok", mode=actual_mode,
                      base_url=base_url_val))
        except Exception as e:
            _record("inject", False,
                    t("verify.publish_failed", error=f"injection check: {e}"))
            return _result(steps, want_json, exit_code=1)

        # 5. Data round-trip: write → read → delete
        if cfg.data.backend == "none":
            # No data layer — skip this step, it's not a failure
            _record("data", True, "(data.backend: none — skipped)")
        elif cfg.data.backend == "supabase":
            # Use exactly the public key shipped to the browser, never the
            # service key: a service-role write would not test the RLS path.
            from golive.backends.postgrest import PostgrestClient
            remote_verify_client = PostgrestClient(cfg.supabase.url, cfg.supabase.anon_key)
            table = cfg.data.templates_table or "golive_templates"
            try:
                import uuid as _uuid
                content = {"verify": True, "text": "中文 · 🧪", "ts": time.time_ns() // 1_000_000}
                rows = remote_verify_client.insert(table, {
                    "model_code": "verify_test", "name": "verify-" + _uuid.uuid4().hex,
                    "user_id": cfg.data.user_id or "", "content": content})
                if not rows or not rows[0].get("id"):
                    raise RuntimeError("INSERT returned no row; check grants and RLS policies")
                test_row_id = rows[0]["id"]
                filters = {"id": "eq." + str(test_row_id)}
                rows, _ = remote_verify_client.select(table, filters)
                if not rows or rows[0].get("content") != content:
                    raise RuntimeError("Public-key read did not return the inserted content")
                changed = {**content, "updated": True}
                rows = remote_verify_client.update(table, filters, {"content": changed})
                if not rows or rows[0].get("content") != changed:
                    raise RuntimeError("Public-key UPDATE did not persist the changed content")
                deleted = remote_verify_client.delete(table, filters)
                rows, _ = remote_verify_client.select(table, filters)
                if deleted != 1 or rows:
                    raise RuntimeError("Public-key DELETE did not remove the test row")
                test_row_id = None
                _record("data", True, "Supabase public-key create/read/update/delete passed (grants + RLS path).")
            except Exception as exc:
                _record("data", False, str(exc))
                return _result(steps, want_json, exit_code=1)
        elif proxied:
            # sqlite / postgres: real write → read → delete via /api/data
            table = cfg.data.templates_table or "golive_templates"
            # Integer milliseconds survive MySQL binary JSON without float rounding.
            test_content = {"verify": True, "ts": time.time_ns() // 1_000_000}

            try:
                # Write — over a real socket, exactly like a published page
                row = {"model_code": "verify_test", "name": "verify-row",
                       "content": test_content}
                st, payload = _verify_http(
                    port, "POST", f"/api/data/{table}",
                    body=_json.dumps([row]),
                    headers={"Prefer": "return=representation"})
                if st not in (200, 201):
                    detail = payload.get("message", "") if isinstance(payload, dict) else str(payload)
                    _record("data", False,
                            t("verify.data_write_failed",
                              table=table, status=st, detail=detail))
                    return _result(steps, want_json, exit_code=1)
                created = payload[0] if isinstance(payload, list) and payload else payload
                test_row_id = created.get("id")
            except Exception as e:
                _record("data", False,
                        t("verify.data_write_failed",
                          table=table, status="exc", detail=str(e)))
                return _result(steps, want_json, exit_code=1)

            try:
                # Read back
                st, payload = _verify_http(
                    port, "GET",
                    f"/api/data/{table}?id=eq.{test_row_id}")
                if st != 200:
                    detail = payload.get("message", "") if isinstance(payload, dict) else str(payload)
                    _record("data", False,
                            t("verify.data_read_failed",
                              table=table, status=st, detail=detail))
                    return _result(steps, want_json, exit_code=1)
                rows = payload if isinstance(payload, list) else []
                if not rows:
                    _record("data", False,
                            t("verify.data_mismatch",
                              wrote=str(test_content), read="[]"))
                    return _result(steps, want_json, exit_code=1)
                read_content = rows[0].get("content")
                # content may come back as dict or string
                if isinstance(read_content, str):
                    import json as _j
                    try:
                        read_content = _j.loads(read_content)
                    except Exception:
                        pass
                if read_content != test_content:
                    _record("data", False,
                            t("verify.data_mismatch",
                              wrote=str(test_content),
                              read=str(read_content)))
                    return _result(steps, want_json, exit_code=1)
            except Exception as e:
                _record("data", False,
                        t("verify.data_read_failed",
                          table=table, status="exc", detail=str(e)))
                return _result(steps, want_json, exit_code=1)

            try:
                # Delete
                st, _payload = _verify_http(
                    port, "DELETE",
                    f"/api/data/{table}?id=eq.{test_row_id}")
                if st not in (200, 204):
                    _record("data", False,
                            t("verify.data_delete_failed",
                              table=table, status=st, detail=""))
                    return _result(steps, want_json, exit_code=1)
                test_row_id = None  # mark as cleaned
                _record("data", True, t("verify.data_ok"))
            except Exception as e:
                _record("data", False,
                        t("verify.data_delete_failed",
                          table=table, status="exc", detail=str(e)))
                return _result(steps, want_json, exit_code=1)
        else:
            _record("data", True, "(skipped — unknown backend shape)")

        # All steps passed — determine the success message
        if cfg.data.backend == "none":
            success_msg = t("verify.success_nodata")
        elif cfg.data.backend == "supabase":
            success_msg = t("verify.success_supabase")
        else:
            success_msg = t("verify.success", backend=backend_label)

        _record("result", True, success_msg)
        return _result(steps, want_json, exit_code=0,
                              success_msg=success_msg, keep=keep,
                              port=port, site_id=test_site_id)

    finally:
        # 6. Cleanup — always runs, even on failure
        cleanup_errors = []
        if not keep:
            # Delete test data row if still present
            if test_row_id is not None and proxied:
                try:
                    table = cfg.data.templates_table or "golive_templates"
                    _verify_http(port, "DELETE",
                                 f"/api/data/{table}?id=eq.{test_row_id}")
                except Exception as e:
                    cleanup_errors.append(f"data row: {e}")
            if test_row_id is not None and remote_verify_client is not None:
                try:
                    removed = remote_verify_client.delete(cfg.data.templates_table, {"id": "eq." + str(test_row_id)})
                    if removed != 1:
                        cleanup_errors.append(f"Remove test row {test_row_id} from {cfg.data.templates_table}: public-key cleanup was not confirmed")
                except Exception:
                    cleanup_errors.append("Supabase test row cleanup failed; remove the verify_test row manually")
            # Delete test site
            if test_site_id is not None:
                try:
                    from golive.backends.factory import get_registry, get_storage
                    reg = get_registry(cfg)
                    sto = get_storage(cfg)
                    sto.delete(test_site_id)
                    reg.delete(test_site_id)
                except Exception as e:
                    cleanup_errors.append(f"site: {e}")
        # Stop server
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception as e:
                cleanup_errors.append(f"server: {e}")

        if cleanup_errors:
            # Don't override a failure result; just note it
            if not any(not s["ok"] for s in steps):
                _record("cleanup", False,
                        t("verify.cleanup_partial",
                          error="; ".join(cleanup_errors)))
            # else: already failing, cleanup note is secondary


def cmd_verify(args) -> int:
    if getattr(args, "full", False):
        from golive.core.full_verify import run
        return run(args)
    if getattr(args, "report_dir", "") or getattr(args, "browser_channel", "chromium") != "chromium":
        message = "--report-dir and --browser-channel require --full"
        if getattr(args, "json", False):
            import json
            print(json.dumps({"ok": False, "code": "invalid_arguments", "error": message}))
        else:
            print(message, file=sys.stderr)
        return 2
    result = _run_verify(args)
    failed = result["exit_code"] != 0 or any(not step["ok"] for step in result["steps"])
    return _verify_finish(result["steps"], getattr(args, "json", False),
                          exit_code=1 if failed else 0,
                          success_msg=None if failed else result["success_msg"],
                          keep=result["keep"], port=result["port"], site_id=result["site_id"])


def _verify_finish(steps, want_json, exit_code=0, success_msg=None,
                   keep=False, port=None, site_id=None):
    """Print verify results (human or JSON) and return exit code."""
    if want_json:
        import json as _json
        result = {
            "ok": exit_code == 0,
            "mode": "basic",
            "coverage": {"browser": "not_run", "restart_persistence": "not_run",
                         "sorting_pagination_upsert": "not_run", "sql_evidence": "not_run"},
            "steps": steps,
        }
        if success_msg:
            result["summary"] = success_msg
        if keep and site_id and port:
            result["keep_url"] = f"http://localhost:{port}/s/{site_id}"
        print(_json.dumps(result, ensure_ascii=False, indent=2))
        return exit_code

    # Human output
    for s in steps:
        icon = "✅" if s["ok"] else "❌"
        print(f"  {icon} {s['step']}: {s['detail']}")
    print()
    if exit_code == 0:
        if success_msg:
            print(success_msg)
        if keep and site_id and port:
            print(t("verify.keep_hint", port=port, site_id=site_id))
    else:
        # find first failing step
        failed = next((s for s in steps if not s["ok"]), None)
        if failed:
            print(t("verify.failure", message=failed["detail"]))
    print(t("verify.static_hint"))
    print(t("verify.basic_scope"))
    return exit_code


# ═════════════════════════════════ export ════════════════════════════════════

def cmd_export(args) -> int:
    """golive export — produce a tar.gz archive of the entire instance."""
    from golive.core.portability import export_archive

    try:
        path = export_archive(
            output_path=args.output or None,
            sites_only=args.sites_only,
            data_only=args.data_only,
            site_filter=args.site or "",
        )
    except RuntimeError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1

    print(f"✅ Exported to: {path}")
    return 0


# ═════════════════════════════════ import ════════════════════════════════════

def cmd_import(args) -> int:
    """golive import — restore an archive."""
    import json as _json
    from golive.core.portability import import_archive

    if getattr(args, "json", False) and not args.yes and not args.dry_run:
        print(_json.dumps({"ok": False, "operation": "import", "code": "confirmation_required",
                           "error": "Use --yes to restore, or --dry-run for an archive-only preview."}))
        return 2

    try:
        result = import_archive(
            args.archive,
            dry_run=args.dry_run,
            on_conflict=args.on_conflict,
            yes=args.yes,
        )
    except Exception as error:
        from golive.core.portability import ArchiveValidationError
        from golive.core.site_access import MissingAccessGroup
        invalid = isinstance(error, ArchiveValidationError)
        code = "invalid_archive" if invalid else "backend_error"
        message = ("Archive/file is invalid or unavailable; no restore success was confirmed."
                   if invalid else "Restore failed; check target configuration and connectivity.")
        if isinstance(error, MissingAccessGroup):
            code = "missing_access_group"
            message = ("Group IDs in this archive are unavailable. Restore the original group "
                       "control state and verify memberships before importing again.")
        if getattr(args, "json", False):
            print(_json.dumps({"ok": False, "operation": "import", "code": code,
                               "error": message}))
        else:
            print(f"❌ {message}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        cancelled = bool(result.get("cancelled"))
        ok = bool(result.get("ok")) and not cancelled
        code = "cancelled" if cancelled else "ok" if ok else "partial_failure" if result.get("partial") else "restore_failed"
        print(_json.dumps({**result, "ok": ok, "operation": "import", "code": code},
                          ensure_ascii=False, indent=2))
        return 130 if cancelled else 0 if ok else 1

    if result.get("cancelled"):
        return 130

    if result.get("dry_run"):
        s = result["summary"]
        print(f"\n  Dry run — no changes made.")
        print(f"  Sites to import:      {s['sites_to_import']}")
        print(f"  Data rows to import:  {s['data_rows_to_import']}")
        print(f"  HTML files to write:  {s['html_files_to_write']}")
        print(f"  Slug conflicts:       {s['conflict_count']}")
        if not s.get("target_inspected", True):
            print("  Target not inspected; archive-only preview, conflicts unknown.")
        if s["conflicts"]:
            print(f"  Conflicting slugs:")
            for c in s["conflicts"]:
                print(f"    /{c['slug']}  (existing: {c['existing_site_id'][:12]}…)")
        return 0

    print(f"\n  Sites imported:       {result['sites_imported']}")
    print(f"  Sites skipped:        {result['sites_skipped']}")
    print(f"  Sites overwritten:    {result['sites_overwritten']}")
    print(f"  Sites renamed:        {result['sites_renamed']}")
    print(f"  Data rows imported:   {result['data_rows_imported']}")
    print(f"  Data rows skipped:    {result['data_rows_skipped']}")
    print(f"  Data identity kept:   {result.get('data_identity_preserved', False)}")
    print(f"  Data exact restore:   {result.get('data_exact_restore', False)}")
    if not result.get("data_identity_preserved", True):
        print("  Record IDs differ or could not be restored; references were not rewritten.")
    print(f"  HTML files written:   {result['html_files_written']}")
    if result.get("html_files_skipped"):
        print(f"  HTML files kept:      {result['html_files_skipped']}"
              f"  (skipped sites keep their live HTML)")
    blocked = result.get("html_files_blocked") or []
    if blocked:
        # Not an error: the restore worked, these pages were held back. Say
        # which ones and why, since the operator has to act on each.
        print(f"\n  🚫 {len(blocked)} page(s) held back — credential found "
              f"in the archived HTML:")
        for item in blocked:
            where = f"/{item['slug']}" if item.get("slug") else item["site_id"]
            names = ", ".join(
                f"{f['name']}: {f['keyword']}" for f in item["findings"][:2])
            print(f"    {where}  ({names})")
        print("    These pages were not written. Remove the secret from the "
              "archive, or publish them individually after editing.")
    if result["errors"]:
        print(f"\n  ⚠️  {len(result['errors'])} error(s):")
        for e in result["errors"]:
            print(f"    {e}")
    # Non-zero when anything was held back, so a scripted restore does not
    # report success while some pages are missing.
    return 1 if (result["errors"] or blocked) else 0


# ═════════════════════════════════ migrate ══════════════════════════════════

def cmd_migrate(args) -> int:
    """golive migrate <data|registry> --to <backend> — cross-backend migration."""
    from golive.core.portability import migrate_backend
    import json

    try:
        result = migrate_backend(
            layer=args.layer,
            target=args.to,
            dry_run=args.dry_run,
        )
    except Exception:
        message = "Migration failed; check source/target configuration and connectivity."
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "operation": "migrate", "code": "backend_error", "error": message}))
        else:
            print(f"❌ {message}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps({"operation": "migrate", "code": "ok" if result.get("ok") else "migration_failed", **result},
                         ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1

    if not result.get("ok"):
        print(f"❌ {result.get('error', 'migration failed')}", file=sys.stderr)
        if result.get("hint"):
            print(f"\n{result['hint']}")
        return 1

    if result.get("dry_run"):
        print(f"\n  Dry run — no changes made.")
        print(f"  Source backend:    {result['source_backend']}")
        print(f"  Target backend:    {result['target_backend']}")
        print(f"  Source rows:       {result['source_count']}")
        _existing = result.get("target_existing")
        print(f"  Target existing:   "
              f"{'unknown (target not inspected)' if _existing is None else _existing}")
        print(f"  Would migrate:     {result['would_migrate']}")
        if result.get("warning"):
            print(f"  ⚠️  {result['warning']}")
        if result.get("preview_note"):
            print(f"  {result['preview_note']}")
        return 0

    print(f"\n  Migration complete.")
    print(f"  Source backend:    {result['source_backend']}")
    print(f"  Target backend:    {result['target_backend']}")
    print(f"  Rows migrated:     {result['migrated']}")
    print(f"  Rows skipped:      {result.get('skipped', 0)}")
    print(f"  Target after:      {result['target_count_after']}")
    print(f"  Count verified:    {'✅' if result.get('count_ok') else '❌'}")

    if result.get("errors"):
        print(f"\n  ⚠️  {len(result['errors'])} error(s):")
        for e in result["errors"]:
            print(f"    {e}")

    if result.get("next_steps"):
        print(f"\n{result['next_steps']}")

    return 1 if result.get("errors") or not result.get("count_ok") else 0


# ═════════════════════════════════ main ═════════════════════════════════════

def main(argv=None) -> int:
    from golive.core import cli_output
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = cli_output.wants_json(argv)

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            if json_mode:
                raise cli_output.JSONArgumentError()
            super().error(message)

    parser = Parser(
        prog="golive",
        description="🚀 golive — self-hosted one-command HTML deployment",
    )
    parser.add_argument("--version", action="version",
                        version=f"golive {__version__}")
    parser.add_argument("--config", default="", metavar="PATH",
                        help=t("arg.config"))
    sub = parser.add_subparsers(dest="command")

    from golive.core import agent
    agent.register(sub)
    from golive.core import candidate_cli
    candidate_cli.register(sub)

    # publish
    p = sub.add_parser("publish", help=t("arg.publish.help"))
    p.add_argument("source", help=t("arg.publish.source"))
    from golive.core.site_access import SCOPES, ROLES
    p.add_argument("--access", choices=SCOPES, help="Access for a new site")
    p.add_argument("--data-role", choices=ROLES, default="view", help="Signed-in data role")
    p.add_argument("--dry-run", action="store_true", help="Check publication without writing or calling AI")
    p.add_argument("--json", action="store_true", help="Return one preflight or publication receipt")
    p.add_argument("--request-id", help="Stable caller ID for lookup and safe retries of the same publication")
    p.add_argument("--linked", action="store_true", help="Update the project site at its last synced version")
    p.add_argument("--project", default=".", help="Project directory containing .golive.json")
    p.add_argument("--expect", help="Require the baseline from preflight when updating")
    p.add_argument("--name", default="", help=t("arg.publish.name"))
    p.add_argument("--slug", default="", help=t("arg.publish.slug"))
    p.add_argument("--style", default="", help=t("arg.publish.style"))
    p.add_argument("--entry", default="", help=t("arg.publish.entry"))
    p.add_argument("--update", default="", help=t("arg.publish.update"))
    p.add_argument("--owner", default="", help=t("arg.publish.owner"))
    p.add_argument("--compress", action="store_true", help=t("arg.publish.compress"))
    p.add_argument("--skip-content-scan", action="store_true",
                   help=t("arg.publish.skip_content_scan"))
    # Deprecated in v0.8.2: used to skip the whole scan, including credential
    # findings. Now equivalent to --skip-content-scan, with a warning.
    p.add_argument("--skip-scan", action="store_true", help=t("arg.publish.skip_scan"))
    p.add_argument("--data-model", default="",
                   help=t("arg.publish.data_model"))
    p.add_argument("--enable-editor", action="store_true",
                   help=t("arg.publish.enable_editor"))
    p.add_argument("--watermark", nargs="?", const="", default=None,
                   metavar="TEXT",
                   help=t("arg.publish.watermark"))
    # Needed once a site policy can ask for a watermark: without this there
    # would be no way to publish one page without it short of editing the
    # policy, and an explicit flag should always beat stored intent.
    p.add_argument("--no-watermark", action="store_true",
                   help=t("arg.publish.no_watermark"))
    p.add_argument("--port", type=int, default=None,
                   help=t("arg.publish.port"))
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("access", help="Inspect or replace a site access policy")
    p.add_argument("site")
    p.add_argument("--visibility", choices=SCOPES)
    p.add_argument("--data-role", choices=ROLES, default="view")
    p.add_argument("--member", dest="members", action="append", default=[], metavar="EMAIL=ROLE")
    p.add_argument("--group", dest="groups", action="append", default=[], metavar="GROUP_ID=ROLE")
    p.add_argument("--confirm-public", metavar="SITE_ID")
    p.set_defaults(func=cmd_access)

    # list
    p = sub.add_parser("list", help=t("arg.list.help"))
    p.set_defaults(func=cmd_list)

    # rollback
    p = sub.add_parser("rollback", help=t("arg.rollback.help"))
    p.add_argument("site", help=t("arg.rollback.site"))
    p.add_argument("--snapshot", default="", help=t("arg.rollback.snapshot"))
    p.add_argument("--dry-run", action="store_true", help=t("arg.rollback.dry_run"))
    p.add_argument("--yes", action="store_true", help=t("arg.rollback.yes"))
    p.set_defaults(func=cmd_rollback)

    # maintainer
    p = sub.add_parser("maintainer", help=t("arg.maintainer.help"))
    p.add_argument("maintainer_action", choices=["add", "remove", "list"])
    p.add_argument("site", help=t("arg.rollback.site"))
    p.add_argument("email", nargs="?", default="", help=t("arg.maintainer.email"))
    p.set_defaults(func=cmd_maintainer)

    # serve
    p = sub.add_parser("serve", help=t("arg.serve.help"))
    p.add_argument("serve_action", nargs="?", default="",
                   choices=["", "start", "status", "stop", "restart", "logs"],
                   help=t("arg.serve.action"))
    p.add_argument("--port", type=int, default=None,
                   help=t("arg.serve.port", default_port=DEFAULT_SERVE_PORT))
    p.add_argument("--host", default=None,
                   help=t("arg.serve.host"))
    p.add_argument("-n", "--lines", type=int, default=50,
                   help=t("arg.serve.lines"))
    p.add_argument("-f", "--follow", action="store_true",
                   help=t("arg.serve.follow"))
    p.set_defaults(func=cmd_serve)

    # admin
    p = sub.add_parser("admin", help=t("arg.admin.help"))
    p.add_argument("admin_action", choices=["open"], help=t("arg.admin.action"))
    p.add_argument("--port", type=int, default=DEFAULT_SERVE_PORT)
    p.set_defaults(func=cmd_admin)

    # clone
    p = sub.add_parser("clone", help=t("arg.clone.help"))
    p.add_argument("url", help=t("arg.clone.url"))
    p.add_argument("--name", default="", help=t("arg.clone.name"))
    p.add_argument("--slug", default="", help=t("arg.clone.slug"))
    p.add_argument("--headless", action="store_true", help=t("arg.clone.headless"))
    p.add_argument("--analyze-only", action="store_true", help=t("arg.clone.analyze_only"))
    p.add_argument("--save-only", action="store_true", help=t("arg.clone.save_only"))
    p.add_argument("--backend-origin", default="", help=t("arg.clone.backend_origin"))
    p.add_argument("--skip-backend-rewrite", action="store_true")
    p.set_defaults(func=cmd_clone)

    # preview
    p = sub.add_parser("preview", help=t("arg.preview.help"))
    p.add_argument("file", nargs="?", default="", help=t("arg.preview.file"))
    p.add_argument("--dir", default="", help=t("arg.preview.dir"))
    p.add_argument("--entry", default="", help=t("arg.preview.entry"))
    p.add_argument("--site", default="", help=t("arg.preview.site"))
    p.add_argument("--css-style", default=None, help=t("arg.preview.css_style"))
    p.add_argument("--port", type=int, default=18765)
    p.add_argument("--host", default="127.0.0.1",
                   help=t("arg.preview.host"))
    p.add_argument("--no-open", action="store_true", help=t("arg.preview.no_open"))
    p.set_defaults(func=cmd_preview)

    # styles
    p = sub.add_parser("styles", help=t("arg.styles.help"))
    p.set_defaults(func=cmd_styles)

    # migrate-check
    p = sub.add_parser("migrate-check",
                       help=t("arg.migrate_check.help"))
    p.add_argument("file", help=t("arg.migrate_check.file"))
    p.set_defaults(func=lambda a: __import__(
        "golive.core.migrate_check", fromlist=["run"]).run(a.file))

    # db
    p = sub.add_parser("db", help=t("arg.db.help"))
    p.add_argument("db_action", choices=["init"], help=t("arg.db.action"))
    p.add_argument("--print-sql", action="store_true",
                   help=t("arg.db.print_sql"))
    p.set_defaults(func=cmd_db)

    # data
    p = sub.add_parser("data", help=t("arg.data.help"))
    p.add_argument("action",
                   choices=["list", "get", "create", "update", "delete",
                            "upsert", "sort"])
    p.add_argument("--model-code", default="default",
                   help=t("arg.data.model_code"))
    p.add_argument("--id", default="", help=t("arg.data.id"))
    p.add_argument("--name", default="", help=t("arg.data.name"))
    p.add_argument("--content", default="",
                   help=t("arg.data.content"))
    p.add_argument("--desc", default="", help=t("arg.data.desc"))
    p.add_argument("--limit", type=int, default=20, help=t("arg.data.limit"))
    p.add_argument("--page-no", type=int, default=1, help=t("arg.data.page_no"))
    p.add_argument("--page-size", type=int, default=None, help=t("arg.data.page_size"))
    p.add_argument("--sort-index", type=int, default=None, help=t("arg.data.sort_index"))
    p.add_argument("--json", action="store_true", help=t("arg.data.json"))
    p.set_defaults(func=cmd_data)

    # doctor
    p = sub.add_parser("doctor", help=t("arg.doctor.help"))
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--json", action="store_true",
                   help=t("arg.doctor.json"))
    # default None, not "": the handler must tell "flag absent" from
    # "flag given with an empty value", and only reject the second.
    p.add_argument("--site", default=None, metavar="REF",
                   help=t("arg.doctor.site"))
    p.set_defaults(func=cmd_doctor)

    # skill
    p = sub.add_parser("skill", help=t("arg.skill.help"))
    p.add_argument("skill_action", choices=["install", "status", "path"],
                   help=t("arg.skill.action"))
    p.add_argument("--target", default="",
                   help=t("arg.skill.target"))
    p.add_argument("--list-targets", action="store_true",
                   help=t("arg.skill.list_targets"))
    p.add_argument("--from-github", action="store_true",
                   help=t("arg.skill.from_github"))
    p.add_argument("--force", action="store_true",
                   help=t("arg.skill.force"))
    p.set_defaults(func=cmd_skill)

    # init
    p = sub.add_parser("init",
                       help=t("arg.init.help"))
    p.add_argument("--home", default="", metavar="DIR",
                   help=t("arg.init.home"))
    p.add_argument("--port", type=int, default=DEFAULT_SERVE_PORT)
    p.add_argument("--host", default="127.0.0.1",
                   help=t("arg.init.host"))
    p.add_argument("--skip-skill", action="store_true",
                   help=t("arg.init.skip_skill"))
    p.add_argument("--skill-target", default="", metavar="DIR",
                   help=t("arg.init.skill_target"))
    p.add_argument("--no-serve", action="store_true",
                   help=t("arg.init.no_serve"))
    p.add_argument("--background", action="store_true",
                   help=t("arg.init.background"))
    p.set_defaults(func=cmd_init)

    # context
    p = sub.add_parser("context",
                       help=t("arg.context.help"))
    p.add_argument("--port", type=int, default=None,
                   help=t("arg.context.port"))
    p.add_argument("--json", action="store_true", help=t("arg.context.json"))
    p.set_defaults(func=cmd_context)

    # demo
    p = sub.add_parser("demo", help=t("arg.demo.help"))
    p.add_argument("demo_action", choices=["install", "remove", "status"],
                   help=t("arg.demo.action"))
    p.add_argument("--port", type=int, default=DEFAULT_SERVE_PORT,
                   help=t("arg.demo.port"))
    p.add_argument("--keep-data", action="store_true",
                   help=t("arg.demo.keep_data"))
    p.set_defaults(func=cmd_demo)

    # verify
    p = sub.add_parser("verify", help=t("arg.verify.help"))
    p.add_argument("--keep", action="store_true",
                   help=t("arg.verify.keep"))
    p.add_argument("--json", action="store_true",
                   help=t("arg.verify.json"))
    p.add_argument("--full", action="store_true", help=t("arg.verify.full"))
    p.add_argument("--report-dir", default="", help=t("arg.verify.report_dir"))
    p.add_argument("--browser-channel", choices=("chromium", "chrome", "msedge"), default="chromium",
                   help=t("arg.verify.browser_channel"))
    p.set_defaults(func=cmd_verify)

    # export
    p = sub.add_parser("export",
                       help="Export the full golive state to a tar.gz archive")
    p.add_argument("-o", "--output", default="",
                   help="Output path (default: golive-export-<ts>.tar.gz)")
    p.add_argument("--sites-only", action="store_true",
                   help="Export only site metadata and HTML, not data rows")
    p.add_argument("--data-only", action="store_true",
                   help="Export only data rows, not sites")
    p.add_argument("--site", default="",
                   help="Export only a single site (by slug or site_id)")
    p.set_defaults(func=cmd_export)

    # import
    p = sub.add_parser("import",
                       help="Restore a golive archive")
    p.add_argument("archive", help="Path to the tar.gz archive")
    p.add_argument("--dry-run", action="store_true",
                   help="Report what would happen without writing anything")
    p.add_argument("--on-conflict", default="skip",
                   choices=["skip", "overwrite", "rename"],
                   help="Handle site/data conflicts; overwrite refuses different data IDs; rename clones (default: skip)")
    p.add_argument("--yes", action="store_true",
                   help="Skip the confirmation prompt")
    p.add_argument("--json", action="store_true",
                   help="Return structured restore results, identity mappings and error codes")
    p.set_defaults(func=cmd_import)

    # migrate
    p = sub.add_parser("migrate",
                       help="Migrate data or registry between backends")
    p.add_argument("layer", choices=["data", "registry"],
                   help="Which layer to migrate")
    p.add_argument("--to", required=True,
                   choices=["sqlite", "postgres", "mysql", "supabase"],
                   help="Target backend")
    p.add_argument("--dry-run", action="store_true",
                   help="Report what would happen without writing anything")
    p.add_argument("--json", action="store_true",
                   help="Return structured migration counts and error codes")
    p.set_defaults(func=cmd_migrate)

    try:
        args = parser.parse_args(argv)
    except cli_output.JSONArgumentError:
        command, action = cli_output.operation(argv, sub.choices)
        cli_output.emit_error(command, action, "invalid_arguments", "Invalid or missing arguments; use --help.")
        return 2

    # Make `golive init --home <DIR>` stick: export the recorded home into
    # the environment *before* the config loader looks for golive.yaml, so
    # the CLI and the server can never end up on different data dirs.
    from golive.core.paths import bootstrap_home_env
    from golive.config import ConfigError, load_config, set_config
    try:
        bootstrap_home_env()
        set_config(load_config(cli_path=args.config or None))
    except ConfigError:
        if json_mode:
            cli_output.emit_error(args.command, getattr(args, "action", args.command), "invalid_config", "Invalid configuration; check file syntax and values.")
        else:
            print(t("arg.config.error", msg="Invalid configuration; check file syntax and values."), file=sys.stderr)
        return 1
    except Exception:
        if json_mode:
            cli_output.emit_error(args.command, getattr(args, "action", args.command), "startup_error", "Cannot initialize CLI context; check paths and permissions.")
        else:
            print("Cannot initialize CLI context; check paths and permissions.", file=sys.stderr)
        return 1

    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    if json_mode:
        return cli_output.run_json(args.func, args)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
