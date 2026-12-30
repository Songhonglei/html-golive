"""Verify local links, landing page assets and navigation on GitHub Pages."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.links = set(), []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key == "id":
                self.ids.add(value)
            elif key in ("src", "href") and value:
                self.links.append(value)


def check(file, links, ids=None):
    for ref in links:
        url = urlsplit(ref)
        if url.scheme or url.netloc:
            continue
        if url.path:
            target = file.parent / unquote(url.path)
            if not target.exists() or (target.is_file() and not target.stat().st_size):
                raise ValueError(f"{file}: missing or empty {ref}")
        elif ids is not None and url.fragment and url.fragment not in ids:
            raise ValueError(f"{file}: missing fragment {ref}")


for file in Path("docs").glob("index*.html"):
    page = Page()
    text = file.read_text(encoding="utf-8")
    page.feed(text)
    check(file, page.links + re.findall(r"""url\(['"]?([^'")]+)""", text), page.ids)
for file in [*Path(".").glob("*.md"), *Path("docs").rglob("*.md")]:
    text = re.sub(r"(?ms)^\x60{3}.*?^\x60{3}", "", file.read_text(encoding="utf-8"))
    check(file, re.findall(r"\[[^\]\n]+\]\(([^)\s]+)\)", text))
