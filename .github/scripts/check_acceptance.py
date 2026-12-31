"""Require all expected cases, including SQL migration pairs and Docker checks."""
from __future__ import annotations

from collections import Counter
import sys
import xml.etree.ElementTree as ET

SUITES = {
    "supabase": {"test_supabase_live": 8, "test_sql_backend_migration": 6},
    "environment": {"test_sandbox_environment": 11, "test_proxy_tls_environment": 1},
}


def check(suite, path):
    cases = ET.parse(path).findall(".//testcase")
    ids = {(c.get("classname", "").split(".")[-1], c.get("name")) for c in cases}
    if len(ids) != len(cases) or Counter(module for module, _ in ids) != SUITES[suite]:
        raise ValueError(f"Missing, duplicate or unexpected tests in {suite}")
    if any(c.find(tag) is not None for c in cases for tag in ("skipped", "failure", "error")):
        raise ValueError(f"Skipped or unsuccessful tests in {suite}")
    if suite == "environment":
        live = Counter(module for module, name in ids if name.startswith("test_real_"))
        if live != {"test_sandbox_environment": 3, "test_proxy_tls_environment": 1}:
            raise ValueError("Expected three Docker tests and one proxy test")


if __name__ == "__main__":
    check(*sys.argv[1:])
