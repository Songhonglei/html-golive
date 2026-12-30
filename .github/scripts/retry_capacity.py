"""Retry only an unassigned hosted macOS job. Never execute or inspect PR code."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

MAC_JOB = "test (macos-latest, 3.11)"


def api(path, method="GET"):
    response = subprocess.check_output(
        ["gh", "api", "--method", method, "repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path])
    return json.loads(response) if response else {}


def retry(run, repo, request=api):
    if (run["path"] != ".github/workflows/ci.yml" or run["conclusion"] != "failure"
            or run["run_attempt"] > 2 or run["head_repository"]["full_name"] != repo):
        return "ineligible"
    endpoint = "actions/runs/" + str(run["id"])
    latest = request(endpoint)
    if latest["run_attempt"] != run["run_attempt"] or latest["conclusion"] != "failure":
        return "superseded"
    jobs = request(endpoint + "/jobs?filter=latest&per_page=100")
    if len(jobs["jobs"]) != jobs["total_count"]:
        return "incomplete job list"
    failed = [j for j in jobs["jobs"] if j["conclusion"] not in ("success", "skipped")]
    if len(failed) != 1:
        return "other failures"
    job = failed[0]
    if (job["name"] != MAC_JOB or job["conclusion"] not in ("cancelled", "failure")
            or job.get("runner_name") or job.get("steps")):
        return "not an unassigned macOS job"
    notes = request("check-runs/" + str(job["id"]) + "/annotations")
    messages = " ".join(n["message"].lower() for n in notes)
    if "not acquired by runner" not in messages or "capacity constraints" not in messages:
        return "no capacity evidence"
    if run["event"] == "push" and run["head_branch"] == "main":
        sha = request("commits/main")["sha"]
    elif run["event"] == "pull_request" and len(run["pull_requests"]) == 1:
        pr = request("pulls/" + str(run["pull_requests"][0]["number"]))
        if pr["state"] != "open":
            return "closed PR"
        sha = pr["head"]["sha"]
    else:
        return "unsupported source"
    if sha != run["head_sha"]:
        return "stale commit"
    request("actions/jobs/" + str(job["id"]) + "/rerun", "POST")
    return "retry " + str(run["run_attempt"]) + " of 2"


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    print(retry(event["workflow_run"], os.environ["GITHUB_REPOSITORY"]))
