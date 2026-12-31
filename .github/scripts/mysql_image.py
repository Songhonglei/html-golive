"""Record the pulled MySQL image's platform manifest without resolving the tag again."""
from __future__ import annotations

import json
import re
import subprocess
import sys


def checked_digest(value):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        raise ValueError("Expected a SHA-256 image digest")
    return value


def platform_digest(document, digest, os_name, arch):
    if "manifests" not in document:
        if not ("config" in document and "layers" in document):
            raise ValueError("Unknown image manifest format")
        return checked_digest(digest)
    matches = [item for item in document["manifests"]
               if item.get("platform", {}).get("os") == os_name
               and item["platform"].get("architecture") == arch]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {os_name}/{arch} platform manifest")
    return checked_digest(matches[0]["digest"])


def record(image):
    local, = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))
    ref = local["RepoDigests"][0]
    digest = checked_digest(ref.split("@")[1])
    manifest = json.loads(subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", ref], timeout=60))
    os_name, arch = local["Os"], local["Architecture"]
    return {"image": image, "platform": f"{os_name}/{arch}", "repository_digest": digest,
            "platform_manifest": platform_digest(manifest, digest, os_name, arch),
            "local_image_id": local["Id"]}


if __name__ == "__main__":
    print(json.dumps(record(sys.argv[1]), indent=2))
