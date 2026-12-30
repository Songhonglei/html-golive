"""Select CI from the complete PR or push diff. Ambiguous changes get full CI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


def documentation(name):
    return (name in {"README.md", "README.zh-CN.md", "CHANGELOG.md", "CONTRIBUTING.md"}
            or (name.startswith("docs/") and Path(name).suffix.lower() in {
                ".md", ".html", ".png", ".webp", ".jpg", ".svg", ".css", ".js",
                ".woff2", ".cast", ".txt"}))


def full(event, payload, diff=subprocess.check_output):
    try:
        if event == "pull_request":
            pr = payload["pull_request"]
            revision = pr["base"]["sha"] + "..." + pr["head"]["sha"]
        elif event == "push":
            revision = payload["before"] + ".." + payload["after"]
        else:
            return True
        names = diff(["git", "diff", "--no-renames", "--name-only", "-z", revision, "--"])
        paths = names.decode().rstrip("\0").split("\0")
        return not all(map(documentation, paths))
    except (KeyError, UnicodeError, subprocess.CalledProcessError, OSError):
        return True


if __name__ == "__main__":
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    print("full=" + str(full(os.environ["GITHUB_EVENT_NAME"], payload)).lower())
