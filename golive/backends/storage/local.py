"""golive.backends.storage.local — local-filesystem site storage.

Layout:
  $GOLIVE_HOME/sites/<site_id>/index.html      current published HTML
  $GOLIVE_HOME/backups/<site_id>/<ts>.html     rollback snapshots (max 10)
"""


from __future__ import annotations
import datetime
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from golive.core.paths import get_backups_dir, get_sites_dir

BACKUP_MAX_KEEP = 10


class ManifestRollback(OSError):
    """The receipt transaction failed and the original page was restored."""


class LocalStorage:
    """StorageBackend reference implementation (local fs)."""

    # ── read ────────────────────────────────────────────────────────────────

    source_type = "unknown"

    def site_path(self, site_id: str) -> Path:
        return get_sites_dir() / site_id / "index.html"

    def exists(self, site_id: str) -> bool:
        return self.site_path(site_id).exists()

    def has_unmarked_page(self, site_id: str) -> bool:
        """File check only. Directory listings check reservations in bulk."""
        path = self.site_path(site_id)
        return path.is_file() and not path.with_name(".publishing").exists()

    def active(self, site_id: str) -> bool:
        """An unexpected file cannot activate a reserved first publication."""
        from golive.core.private_registration import reserved
        return self.has_unmarked_page(site_id) and not reserved(site_id)

    def read(self, site_id: str) -> str:
        if not self.active(site_id):
            raise FileNotFoundError(f"site content unavailable: {site_id}")
        return self.site_path(site_id).read_text(encoding="utf-8")

    # ── write ───────────────────────────────────────────────────────────────

    @contextmanager
    def _write_lock(self, site_id):
        # Keep lock inodes outside the deletable site directory. flock also
        # serializes separate CLI/server processes sharing this HOME.
        import fcntl
        import hashlib
        locks = get_sites_dir().parent / "content-locks"
        locks.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(site_id.encode()).hexdigest()
        with open(locks / key, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def publish_if_revision(self, html, site_id, expected_revision):
        from golive.core.content_revision import ContentConflict, content_revision
        with self._write_lock(site_id):
            try:
                current = content_revision(self.read(site_id))
            except FileNotFoundError:
                current = None
            if current is None or expected_revision != current:
                raise ContentConflict(current)
            return self._publish(html, site_id, True, source_type="editor")

    def publish(self, html: str, site_id: str, backup_previous: bool = True) -> Path:
        """Write site HTML; snapshot the previous version first."""
        with self._write_lock(site_id):
            return self._publish(html, site_id, backup_previous)

    def _publish(self, html, site_id, backup_previous, source_type=None):
        from golive.core import site_access
        with site_access.guard():
            site_access.check_write(site_id, html, site_access.policies())
            return self._commit(html, site_id, backup_previous, source_type)

    def _commit(self, html, site_id, backup_previous, source_type, *, record=None, operation_id="",
                snapshot_ready=None, resume=False, staged=None):
        p = self.site_path(site_id)
        marker = p.with_name(".publishing")
        if not resume and marker.exists():
            if (not staged or p.exists() or not operation_id
                    or marker.read_bytes() != operation_id.encode("ascii")):
                raise ValueError("Incomplete publication. Reconcile the original operation first.")
        if not staged and not resume and backup_previous:
            from golive.core.private_registration import reserved
            if reserved(site_id):
                raise ValueError("Private registration pending. Use the original request ID.")
        # The raw storage API is also used for file repair and drift diagnostics.
        if not source_type and self.source_type == "unknown":
            return self._replace(html, site_id, backup_previous)
        from golive import __version__
        from golive.backends.registry._records import content_sha256
        from golive.backends.registry.sqlite_manifest import get_manifests
        from golive.inject import layers_present, template_api
        from golive.security.scanner import scan_html
        if scan_html(html).blocked:
            raise ValueError("Security scan blocked the final HTML")
        models = template_api.model_codes(html)
        store = get_manifests()

        def commit_manifest():
            store.put_manifest(site_id, content_sha256(html), source_type or self.source_type,
                               layers_present(html), models, __version__,
                               **({"record": record} if record is not None else {}),
                               **({"initial": True} if resume or staged else {}))

        if resume:
            # The original process already staged these bytes. A transaction
            # failure must leave both files untouched for the next attempt.
            if (backup_previous or not operation_id or not record
                    or marker.read_bytes() != operation_id.encode("ascii")
                    or p.read_bytes() != html.encode("utf-8")):
                raise ValueError("Invalid staged publication")
            commit_manifest()
            marker.unlink()
            return p
        previous = p.read_text(encoding="utf-8") if p.exists() else None
        p.parent.mkdir(parents=True, exist_ok=True)
        # Name the operation before swapping bytes. Only that operation can
        # finish an interrupted activation, after checking its commit proof.
        if not marker.exists():
            marker.touch(mode=0o600)
            marker.write_text(operation_id, encoding="ascii")
        snapshot = None
        try:
            if backup_previous and previous is not None:
                snapshot = self._snapshot(site_id, previous, prune=False)
                if snapshot_ready is not None:
                    snapshot_ready(snapshot)
            self._replace(html, site_id, False)
            if staged:
                staged()
            try:
                commit_manifest()
            except Exception as exc:
                if staged:
                    # The private enrollment remains reserved for the same request.
                    raise
                if operation_id:
                    # The receipt and manifest share a transaction. A lost reply
                    # after commit must never roll back the already committed bytes.
                    from golive.core.publication import lookup_operation
                    if lookup_operation(operation_id)["status"] != "pending":
                        raise
                if previous is None:
                    p.unlink(missing_ok=True)
                else:
                    self._replace(previous, site_id, False)
                if operation_id:
                    raise ManifestRollback("Could not record the publication") from exc
                raise
        except Exception:
            if not p.exists() or p.read_text(encoding="utf-8") == previous:
                marker.unlink(missing_ok=True)
                if snapshot is not None:
                    snapshot.unlink(missing_ok=True)
            raise
        marker.unlink()
        if snapshot is not None:
            self._prune(site_id)
        return p

    def _replace(self, html, site_id, backup_previous):
        p = self.site_path(site_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        if backup_previous and p.exists():
            self._snapshot(site_id, p.read_text(encoding="utf-8"))
        fd, temp = tempfile.mkstemp(dir=p.parent, prefix=".content-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(html)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, p)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return p

    def delete(self, site_id: str) -> None:
        import shutil
        with self._write_lock(site_id):
            d = get_sites_dir() / site_id
            if d.exists():
                shutil.rmtree(d)

    # ── snapshots / rollback ────────────────────────────────────────────────

    def _backup_dir(self, site_id: str) -> Path:
        d = get_backups_dir() / site_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _snapshot(self, site_id: str, html: str, *, prune=True) -> Path:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        snap = self._backup_dir(site_id) / f"{ts}.html"
        snap.write_text(html, encoding="utf-8")
        if prune:
            self._prune(site_id)
        return snap

    def _prune(self, site_id: str) -> None:
        snaps = sorted(self._backup_dir(site_id).glob("*.html"))
        while len(snaps) > BACKUP_MAX_KEEP:
            oldest = snaps.pop(0)
            try:
                oldest.unlink()
            except OSError:
                pass

    def list_snapshots(self, site_id: str) -> list:
        """Return snapshots newest-first: [{path, ts, size}]."""
        out = []
        for p in sorted(self._backup_dir(site_id).glob("*.html"), reverse=True):
            out.append({
                "path": p,
                "ts": p.stem,
                "size": p.stat().st_size,
            })
        return out

    def rollback(self, site_id: str, snapshot_ts: str = "") -> Path:
        """Restore a snapshot (latest when ts empty). Current HTML is
        snapshotted first so a rollback is itself reversible."""
        with self._write_lock(site_id):
            return self._rollback_locked(site_id, snapshot_ts)

    def _rollback_locked(self, site_id, snapshot_ts):
        snaps = self.list_snapshots(site_id)
        if not snaps:
            raise FileNotFoundError(f"no snapshots for site {site_id}")
        target = None
        if snapshot_ts:
            for s in snaps:
                if s["ts"] == snapshot_ts:
                    target = s
                    break
            if target is None:
                raise FileNotFoundError(f"snapshot {snapshot_ts} not found")
        else:
            target = snaps[0]

        html = target["path"].read_text(encoding="utf-8")
        self._publish(html, site_id, True, source_type="rollback")
        return self.site_path(site_id)
