"""The local CLI operates as a trusted instance administrator."""
from __future__ import annotations

import contextlib
import io

from golive.core import agent, candidates, publication as pub
from golive.server.authz import Identity


def register(sub):
    for name, summary in (
        ("stage", "Create an isolated test version of an existing site"),
        ("candidate", "Inspect the current or a historical preview"),
        ("promote", "Publish the exact reviewed artifact by candidate ID"),
        ("discard", "Retire a preview and delete its test data"),
    ):
        p = sub.add_parser(name, help=summary)
        p.add_argument("site")
        p.add_argument("--json", action="store_true")
        if name == "stage":
            p.add_argument("source")
            p.add_argument("--group", default="", help="Review group ID (test data only)")
            p.add_argument("--data-model", default="")
            p.add_argument("--entry", default="")
            p.add_argument("--expect", help="Require the stage preflight baseline")
        elif name == "candidate":
            p.add_argument("candidate_id", nargs="?")
        else:
            p.add_argument("candidate_id")
        if name in ("stage", "promote"):
            p.add_argument("--dry-run", action="store_true")
        p.set_defaults(func=run)


def run(args):
    from golive.cli import _load_source_html
    dry = getattr(args, "dry_run", False)
    cid = getattr(args, "candidate_id", None)
    item = {"operation": "preflight" if dry else args.command, "candidate_id": cid}
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            candidates.supported()
            kwargs = {}
            if args.command == "stage":
                kwargs.update(source=_load_source_html(args.source, args.entry, allow_upload=False),
                              model=args.data_model, group=args.group, expected=args.expect)
            result = candidates.execute(args.command, args.site, Identity(is_superadmin=True),
                                        cid=cid, dry=dry, **kwargs)
    except pub.Blocked as exc:
        result = pub.failure(item, exc.code, **exc.details)
    except (SystemExit, ValueError, FileNotFoundError):
        result = pub.failure(item, "invalid_source_or_settings")
    except Exception:
        result = dict(item, ok=False, status="pending", code="check_candidate",
                      write_state="unknown", next_step="Inspect golive candidate SITE before retrying.")
    return agent.emit(args, result)
