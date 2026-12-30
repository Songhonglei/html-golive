"""Offline checks, with no API writes or GitHub secrets."""
from __future__ import annotations

import subprocess
import unittest

from retry_capacity import MAC_JOB, retry
from scope import full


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
