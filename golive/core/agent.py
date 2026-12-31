"""Agent CLI. A link stores identity and a sync point, never project contents."""
from __future__ import annotations

import contextlib
import difflib
import io
import json
import os
from pathlib import Path
import tempfile

from golive.backends.factory import get_registry, get_storage
from golive.config import get_config
from golive.core import publication as pub, site_access


def register(sub):
    for command, help_text in (
        ("link", "Associate a project with an existing site"),
        ("checkout", "Save published HTML as index.html in a project"),
        ("diff", "Compare a local HTML file with the linked artifact"),
        ("status", "Look up a publication operation"),
    ):
        parser = sub.add_parser(command, help=help_text)
        if command == "status":
            ids = parser.add_mutually_exclusive_group(required=True)
            ids.add_argument("ref", nargs="?", metavar="OPERATION_ID")
            ids.add_argument("--request-id", help="Caller ID supplied before publishing")
        else:
            parser.add_argument("ref", metavar="HTML" if command == "diff" else "SITE")
            parser.add_argument("--project", default=".")
        parser.add_argument("--json", action="store_true")
        parser.set_defaults(func=run)


def read_link(args):
    path = Path(args.project) / ".golive.json"
    try:
        link = json.loads(path.read_text(encoding="utf-8"))
        if not all(isinstance(link[k], str) and link[k] for k in ("site_id", "baseline")):
            raise ValueError
        return link
    except FileNotFoundError:
        raise pub.Blocked("link_missing", next_step="Run golive link SITE first.") from None
    except (OSError, TypeError, KeyError, ValueError):
        raise pub.Blocked("invalid_link") from None


def sync(args, row):
    directory = Path(args.project)
    directory.mkdir(parents=True, exist_ok=True)
    data = {k: row[k] for k in ("site_id", "baseline", "artifact_sha256")}
    with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w") as f:
        json.dump(data, f)
    try:
        os.replace(f.name, directory / ".golive.json")
    finally:
        Path(f.name).unlink(missing_ok=True)


def resolve_link(args):
    if args.linked:
        if args.update or args.expect:
            raise pub.Blocked("conflicting_target")
        link = read_link(args)
        args.update, args.expect = link["site_id"], link["baseline"]
    if args.expect is not None and (not args.update or not args.expect):
        raise pub.Blocked("invalid_baseline")


def inspect(args):
    from golive.cli import _load_source_html
    comparing = args.command == "diff"
    link = read_link(args) if comparing else None
    storage = get_storage()
    site = get_registry().get(link["site_id"]) if link else get_registry().resolve(args.ref)
    if not site:
        raise pub.Blocked("site_not_found")
    sid = site["site_id"]
    with storage._write_lock(sid), site_access.guard():
        html = storage.read(sid)
        policy = site_access.policies().get(sid)
        row = pub.describe(site, html, policy)
        row.update(baseline=pub.check(site, html, policy), operation=args.command,
                   status="ready", code="ok", ok=True)
    if comparing:
        local = _load_source_html(args.ref, allow_upload=False)
        row.update(changed=local != html, local_sha256=pub.digest(local),
                   remote_changed=link["baseline"] != row["baseline"])
        if not args.json:
            print("\n".join(difflib.unified_diff(html.splitlines(), local.splitlines(),
                                                 "published.html", "local.html", lineterm="")))
        return row
    if args.command == "checkout":
        folder = Path(args.project)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with (folder / "index.html").open("x", encoding="utf-8") as stream:
                stream.write(html)
        except FileExistsError:
            raise pub.Blocked("output_exists", next_step="Choose a fresh --project directory.") from None
    sync(args, row)
    return row


def write(args, registry, storage, site, html, creating=False):
    """Re-read the exact target, generation and policy inside the content lock."""
    sid = site["site_id"]
    enrolled = creating and "registration" in args.operation
    with storage._write_lock(sid), site_access.guard(exclusive=enrolled):
        if enrolled:
            from golive.core.private_registration import verify
            fresh, policy = verify(args.operation, registry, storage, site_access.policies())
        else:
            fresh = registry.get(sid)
            policy = site_access.policies().get(sid)
        if not fresh:
            raise pub.Blocked("site_not_found")
        if not creating:
            pub.check(fresh, storage.read(sid), policy, args.expect)
        elif storage.exists(sid) or (policy or {}).get("visibility", "public") != (args.access or "public"):
            raise pub.Blocked("baseline_conflict")
        args.receipt = pub.commit(storage, fresh, html, policy, args.operation, storage.source_type,
                                  creating=creating, port=args.port)


def publish(args):
    from golive.cli import _publish_site
    if args.update:
        registry, storage = get_registry(), get_storage()
        site = registry.get(args.update) if args.linked else registry.resolve(args.update)
        if not site:
            raise pub.Blocked("site_not_found")
        if ((args.slug and args.slug.lower() != site.get("slug")) or args.name
                or (args.enable_editor and not site.get("editable"))):
            raise pub.Blocked("metadata_change", next_step="Change site settings separately before linking.")
        args.update = site["site_id"]
        pub.checkpoint(args.operation, "access", site_id=args.update, slug=site.get("slug"),
                       baseline=args.expect)
        with storage._write_lock(args.update), site_access.guard():
            policy = site_access.policies().get(args.update)
            args.expect = pub.check(site, storage.read(args.update), policy, args.expect)
        pub.checkpoint(args.operation, "prepare", baseline=args.expect)
    elif "registration" not in args.operation:
        pub.checkpoint(args.operation, "access", slug=args.slug)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if _publish_site(args):
            raise pub.Blocked(getattr(args, "reason", "publish_blocked"))
    if args.linked:
        try:
            sync(args, args.receipt)
        except OSError:
            args.receipt["next_step"] = "Published. Run golive link to refresh the project reference."
    return args.receipt


def emit(args, result):
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return int(not result["ok"])


def run(args):
    from golive.core import publish_requests
    key = getattr(args, "request_id", None)
    if key is not None:
        try:
            op_id = publish_requests.operation_id(key)
        except pub.Blocked as exc:
            return emit(args, pub.failure({"operation": args.command}, exc.code, **exc.details))
        if args.command == "status":
            args.ref = op_id
        elif not args.dry_run:
            with publish_requests.guard(op_id):
                return _run(args)
    return _run(args)


def _run(args):
    from golive.core import publish_requests
    if args.command == "publish" and args.dry_run:
        from golive.core.preflight import preflight
        try:
            resolve_link(args)
        except pub.Blocked as exc:
            return emit(args, pub.failure({"operation": "preflight"}, exc.code, **exc.details))
        return preflight(args)
    item = {"operation": args.command}
    try:
        if args.command == "status":
            result = (publish_requests.status(args.ref) if args.ref.startswith("req-")
                      else pub.status(args.ref))
        elif args.command == "publish":
            resolve_link(args)
            if args.request_id:
                operation, replay = publish_requests.claim(args)
                if replay is not None:
                    return emit(args, replay)
                args.operation = item = operation
            else:
                args.operation = item = pub.begin("publish", stage="resolve")
            site_access.require_local(get_config())
            if args.access in ("restricted", "authenticated"):
                site_access.validate_config(get_config())
                if args.data_model:
                    site_access.require_proxy(get_config())
            try:
                result = publish(args)
            except (Exception, SystemExit, KeyboardInterrupt):
                if "registration" not in item:
                    raise
                # Do not finalize a reserved request on a transient failure.
                from golive.core import private_registration
                result = (pub.uncertain(item) if item["stage"] == "write"
                          else private_registration.uncertain(item))
        else:
            site_access.require_local(get_config())
            result = inspect(args)
    except (site_access.AccessUnavailable, site_access.SetupError, site_access.ModelConflict) as exc:
        if item.get("stage") == "write":
            result = pub.uncertain(item)
        else:
            failed = pub.failed if "operation_id" in item else pub.failure
            result = failed(item, **site_access.diagnostic(exc))
    except (pub.Blocked, SystemExit, ValueError, FileNotFoundError) as exc:
        failed = pub.failed if "operation_id" in item else pub.failure
        if isinstance(exc, pub.Blocked):
            result = failed(item, exc.code, **exc.details)
        elif item.get("stage") == "write":
            result = pub.uncertain(item)
        else:
            result = failed(item, "invalid_source_or_settings")
    except (Exception, KeyboardInterrupt):
        if "operation_id" in item:
            result = pub.uncertain(item)
        else:
            result = pub.failure(item, "operation_failed")
    return emit(args, result)
