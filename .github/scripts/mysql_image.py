"""Collect MySQL image evidence from a fresh pull or a verified offline OCI layout."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


def checked_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", value):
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


def _verify(stream, digest, size):
    h = hashlib.sha256()
    count = 0
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        count += len(block)
        h.update(block)
    if "sha256:" + h.hexdigest() != checked_digest(digest) or count != size:
        raise ValueError(f"Image content does not match {digest}")


def _document(raw, expected):
    checked_digest(expected)
    if "sha256:" + hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"Manifest digest mismatch: {expected}")
    result = json.loads(raw)
    if result.get("schemaVersion") != 2:
        raise ValueError("Expected an OCI or Docker v2 manifest")
    return result


def offline_record(image, platform, expected, index_path, manifest_path, blobs):
    """Verify exact source bytes. This makes no assertion about a Docker daemon."""
    os_name, arch = platform.split("/")
    index = _document(index_path.read_bytes(), expected)
    if "manifests" not in index:
        raise ValueError("An offline source index is required")
    selected = platform_digest(index, expected, os_name, arch)
    raw = manifest_path.read_bytes()
    manifest = _document(raw, selected)
    entry = next(m for m in index["manifests"] if m["digest"] == selected)
    if entry["size"] != len(raw):
        raise ValueError("Platform manifest size mismatch")
    if not manifest["layers"]:
        raise ValueError("No image layers")
    config = manifest["config"]
    for descriptor in [config, *manifest["layers"]]:
        digest = checked_digest(descriptor["digest"])
        path = blobs / digest.split(":")[1]
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing or unsafe blob: {digest}")
        with path.open("rb") as stream:
            _verify(stream, digest, descriptor["size"])
            if descriptor is config:
                stream.seek(0)
                metadata = json.load(stream)
                if (metadata["os"], metadata["architecture"]) != (os_name, arch):
                    raise ValueError("Configuration platform mismatch")
    return {"image": image, "platform": platform, "provenance": "offline-oci",
            "repository_digest": expected, "platform_manifest": selected,
            "config": config["digest"], "verified_layer_digests": [l["digest"] for l in manifest["layers"]]}


def _remote(repository, digest):
    raw = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", repository + "@" + digest], timeout=30)
    # Some CLI versions append a newline. Only accept bytes matching the digest.
    if raw.endswith(b"\n") and "sha256:" + hashlib.sha256(raw[:-1]).hexdigest() == digest:
        raw = raw[:-1]
    return _document(raw, digest)


def record(image, pull_digest=None):
    local, = json.loads(subprocess.check_output(["docker", "image", "inspect", image], timeout=15))
    repository = image.rsplit(":", 1)[0]
    aliases = {repository}
    if "/" not in repository:
        aliases.update({"library/" + repository, "docker.io/library/" + repository})
    refs = {ref.partition("@")[2] for ref in local.get("RepoDigests") or []
            if ref.partition("@")[0] in aliases}
    # Imported local IDs sometimes appear in RepoDigests. Never select one
    # based on its position or infer a remote origin from the local ID.
    explicit = pull_digest is not None
    if not explicit:
        candidates = refs - {local["Id"]}
        if len(candidates) != 1:
            raise ValueError("No unique source digest. Supply the pull digest or use offline verification.")
        pull_digest, = candidates
    digest = checked_digest(pull_digest)
    os_name, arch = local["Os"], local["Architecture"]
    index = _remote(repository, digest)
    selected = platform_digest(index, digest, os_name, arch)
    manifest = index if selected == digest else _remote(repository, selected)
    config = checked_digest(manifest["config"]["digest"])
    if local["Id"] not in {digest, selected, config}:
        raise ValueError("The local image does not match the pull evidence")
    return {"image": image, "platform": f"{os_name}/{arch}", "provenance": "online-pull" if explicit else "online-local-reference",
            "repository_digest": digest, "platform_manifest": selected, "config": config,
            "local_image_id": local["Id"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("--pull-digest", help="Digest reported by this docker pull")
    parser.add_argument("--index", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--blobs", type=Path, help="Directory containing original blobs named by SHA-256")
    parser.add_argument("--expected-index", help="Independently trusted sha256:... digest")
    parser.add_argument("--platform", help="OS/architecture for offline verification")
    args = parser.parse_args()
    offline = (args.index, args.manifest, args.blobs, args.expected_index, args.platform)
    if any(offline) and (not all(offline) or args.pull_digest):
        parser.error("Offline mode requires --index --manifest --blobs --expected-index --platform only")
    try:
        if all(offline):
            result = offline_record(args.image, args.platform, args.expected_index,
                                    args.index, args.manifest, args.blobs)
        else:
            result = record(args.image, args.pull_digest)
    except subprocess.TimeoutExpired:
        parser.exit(1, "Image metadata request timed out. Remote existence is unknown. Use verified offline inputs.\n")
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Image evidence unavailable: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
