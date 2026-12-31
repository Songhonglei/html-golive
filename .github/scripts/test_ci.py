"""Offline checks, with no API writes or GitHub secrets."""
from __future__ import annotations

from io import StringIO
from pathlib import Path
import hashlib
import tempfile
import json
import subprocess
import unittest
from unittest.mock import patch

from check_acceptance import check as check_acceptance
from mysql_image import offline_record, platform_digest, record
from retry_capacity import MAC_JOB, retry
from scope import full


class Acceptance(unittest.TestCase):
    def test_manifest_is_platform_specific(self):
        root = "sha256:" + "1"*64
        amd = "sha256:" + "2"*64
        arm = "sha256:" + "3"*64
        index = {"manifests": [
            {"platform": {"os": "linux", "architecture": "arm64"}, "digest": arm},
            {"platform": {"os": "linux", "architecture": "amd64"}, "digest": amd},
            {"platform": {"os": "unknown", "architecture": "unknown"}, "digest": root},
        ]}
        self.assertEqual(platform_digest(index, root, "linux", "amd64"), amd)
        self.assertEqual(platform_digest({"config": {}, "layers": []}, amd, "linux", "amd64"), amd)
        with self.assertRaises(ValueError):
            platform_digest(index, root, "windows", "amd64")
        index["manifests"].append(index["manifests"][1])
        with self.assertRaises(ValueError):
            platform_digest(index, root, "linux", "amd64")

    def test_image_lookup_uses_immutable_reference(self):
        config = "sha256:" + "2"*64
        raw = json.dumps({"schemaVersion": 2, "config": {"digest": config}, "layers": []}).encode()
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        ref = "mysql@" + digest
        info = {"Os": "linux", "Architecture": "amd64", "Id": config,
                "RepoDigests": ["mirror/mysql@" + config, ref], "Config": {"Env": ["private"]}}
        for refs in (info["RepoDigests"], info["RepoDigests"][::-1]):
            with patch("mysql_image.subprocess.check_output", side_effect=[
                    json.dumps([dict(info, RepoDigests=refs)]), raw + b"\n"]) as inspect:
                result = record("mysql:8.4.13")
            self.assertEqual(inspect.call_args.args[0][-1], ref)
            self.assertEqual(result["platform"], "linux/amd64")
            self.assertNotIn("Config", result)

    def test_ambiguous_refs_need_a_pull_receipt(self):
        raw = b'{"schemaVersion":2,"config":{"digest":"sha256:' + b"1"*64 + b'"},"layers":[]}'
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        info = {"Os": "linux", "Architecture": "amd64", "Id": "sha256:" + "1"*64,
                "RepoDigests": ["mysql@sha256:" + "3"*64, "mysql@" + digest]}
        with patch("mysql_image.subprocess.check_output", return_value=json.dumps([info])) as inspect:
            with self.assertRaises(ValueError):
                record("mysql:8.4.13")
            self.assertEqual(inspect.call_count, 1)
        for local_id in (info["Id"], "sha256:" + "4"*64):
            with patch("mysql_image.subprocess.check_output", side_effect=[
                    json.dumps([dict(info, Id=local_id)]), raw]):
                if local_id == info["Id"]:
                    self.assertEqual(record("mysql:8.4.13", digest)["repository_digest"], digest)
                else:
                    with self.assertRaises(ValueError):
                        record("mysql:8.4.13", digest)

    def test_offline_verifies_index_platform_config_and_every_layer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def store(raw):
                digest = hashlib.sha256(raw).hexdigest()
                (root / digest).write_bytes(raw)
                return {"digest": "sha256:" + digest, "size": len(raw)}

            def blob(descriptor):
                return root / descriptor["digest"].split(":")[1]

            config = store(b'{"os":"linux","architecture":"amd64"}')
            layers = [store(b"layer-1"), store(b"layer-2")]
            manifest = store(json.dumps(dict(schemaVersion=2, config=config, layers=layers)).encode())
            entry = dict(manifest, platform={"os": "linux", "architecture": "amd64"})
            index = store(json.dumps(dict(schemaVersion=2, manifests=[entry])).encode())
            args = ("mysql:8.4.13", "linux/amd64", index["digest"], blob(index), blob(manifest), root)
            with patch("mysql_image.subprocess.check_output", side_effect=AssertionError):
                result = offline_record(*args)
                self.assertEqual(result["verified_layer_digests"], [d["digest"] for d in layers])
                for item in [index, manifest, config, *layers]:
                    path = blob(item)
                    original = path.read_bytes()
                    path.write_bytes(b"!" + original[1:])
                    with self.assertRaises(ValueError):
                        offline_record(*args)
                    path.write_bytes(original)
                blob(layers[-1]).unlink()
                with self.assertRaises(ValueError):
                    offline_record(*args)

    def test_no_incomplete_junit_acceptance(self):
        for suite, modules in [("environment", [("sandbox_environment", 11), ("proxy_tls_environment", 1)]),
                               ("supabase", [("supabase_live", 8), ("sql_backend_migration", 6)])]:
            def xml(cases):
                return StringIO("<testsuite>" + "".join(cases) + "</testsuite>")

            cases = []
            for module, count in modules:
                for i in range(count):
                    prefix = "real_" if suite == "environment" and i < 3 else ""
                    cases.append(f'<testcase classname="tests.test_{module}" name="test_{prefix}{i}"/>')
            check_acceptance(suite, xml(cases))
            for bad in (cases[:-1], cases[1:] + [cases[1]],
                        cases[:-1] + [cases[-1].replace("/>", "><skipped/></testcase>")]):
                with self.assertRaises(ValueError):
                    check_acceptance(suite, xml(bad))


class Workflows(unittest.TestCase):
    def test_scope(self):
        for event, payload, expected in [
            ("pull_request", {"pull_request": {"base": {"sha": "a"}, "head": {"sha": "b"}}}, "a...b"),
            ("push", {"before": "a", "after": "b"}, "a..b"),
        ]:
            for names, run_all in [
                (["README.md", "docs/index.zh.html", "docs/assets/preview.png"], False),
                (["golive/cli.py"], True), (["scripts/install.sh"], True),
                (["golive/resources/skill/SKILL.md"], True), (["pyproject.toml"], True),
                ([".github/workflows/ci.yml"], True), (["golive.example.yaml"], True),
                (["docs/manual.md", "golive/server/app.py"], True), ([], True),
            ]:
                with self.subTest(event=event, files=names):
                    def diff(args):
                        self.assertEqual(args[-2], expected)
                        self.assertIn("--no-renames", args)
                        return b"\0".join(n.encode() for n in names) + b"\0"
                    self.assertEqual(full(event, payload, diff), run_all)
            def missing(_):
                raise subprocess.CalledProcessError(1, "git")
            self.assertTrue(full(event, payload, missing))

    def setUp(self):
        self.run_info = dict(id=1, path=".github/workflows/ci.yml", event="push",
                             head_repository={"full_name": "org/repo"}, head_branch="main",
                             run_attempt=1, head_sha="new", conclusion="failure")
        self.job = dict(id=2, name=MAC_JOB, conclusion="cancelled", steps=[], runner_name="")
        self.notes = [{"message": "The job was not acquired by Runner of type hosted"},
                      {"message": "Due to capacity constraints, jobs targeting macOS arm64 ..."}]
        self.writes = []
        self.current = "new"

    def fake(self, path, method="GET"):
        if method == "POST":
            self.writes.append(path)
            return {}
        return {"commits/main": {"sha": self.current}, "actions/runs/1": self.run_info,
                "actions/runs/1/jobs?filter=latest&per_page=100": {"total_count": 1, "jobs": [self.job]},
                "check-runs/2/annotations": self.notes,
                "pulls/3": {"state": "open", "head": {"sha": self.current}}}[path]

    def check(self):
        return retry(self.run_info, "org/repo", self.fake)

    def test_bounded_retry(self):
        self.check()
        self.run_info.update(event="pull_request", pull_requests=[{"number": 3}], run_attempt=2)
        self.check()
        self.run_info["run_attempt"] = 3
        self.check()
        self.assertEqual(self.writes, ["actions/jobs/2/rerun"] * 2)

    def test_no_retry(self):
        self.current = "old"
        self.check()
        self.current = "new"
        self.job.update(steps=[{"name": "Run tests"}], conclusion="failure")
        self.check()
        self.job.update(steps=[], runner_name="hosted")
        self.check()
        self.job.update(runner_name="")
        self.notes.pop()
        self.check()
        self.run_info.update(conclusion="cancelled")
        self.check()
        self.assertFalse(self.writes)


if __name__ == "__main__":
    unittest.main()
