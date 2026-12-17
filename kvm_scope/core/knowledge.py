"""Short how-to pages for tools and commands, looked up on demand.

One Markdown file per tool. An agent searches (titles and one-line summaries
only) and then opens the one page it needs, so the number of pages does not
cost anything per session.

Pages come from two places: `knowledge/` next to this package, which is part of
the repository, and `knowledge/` in the data folder for pages that must not be
published (company tools). Ids of the second kind start with "local/".

A page starts with `key: value` lines up to a line with only `---`:
  title, env, keywords, summary, risk (read / change / destroy), source, verified
"""

from __future__ import annotations

import re
from pathlib import Path

from .errors import ToolError

BUILTIN = Path(__file__).resolve().parents[2] / "knowledge"
LOCAL_PREFIX = "local/"
FIELDS = ("title", "env", "keywords", "summary", "risk", "source", "verified")
RISKS = ("read", "change", "destroy")
MAX_PAGE_BYTES = 64 * 1024
MAX_HITS = 8


def parse(text):
    """(header dict, body). A page without a header is all body."""
    head, mark, body = text.replace("\r\n", "\n").partition("\n---\n")
    fields = {}
    for row in head.split("\n") if mark else ():
        key, colon, value = row.partition(":")
        if colon and key.strip().lower() in FIELDS:
            fields[key.strip().lower()] = value.strip()
    return (fields, body.strip()) if fields else ({}, text.strip())


def terms(query):
    """Words of a query; a run of Chinese also counts as its two-letter pieces."""
    out = []
    for word in re.findall(r"[0-9a-z][0-9a-z_.\-]*|[\u4e00-\u9fff]+", query.lower()):
        if "\u4e00" <= word[0] <= "\u9fff" and len(word) > 2:
            out += [word[i:i + 2] for i in range(len(word) - 1)]
        else:
            out.append(word)
    return list(dict.fromkeys(out))


def score(page, words):
    keys = [k.strip().lower() for k in page["keywords"].split(",") if k.strip()]
    title, summary, body = page["title"].lower(), page["summary"].lower(), page["body"].lower()
    total = 0
    for word in words:
        if word in keys or word == page["id"].rsplit("/", 1)[-1].lower():
            total += 10
        elif word in title or any(word in key for key in keys):
            total += 5
        elif word in summary:
            total += 3
        elif word in body:
            total += 1
    return total


class Knowledge:
    def __init__(self, root, builtin=BUILTIN):
        self._sources = ((Path(builtin), ""), (Path(root) / "knowledge", LOCAL_PREFIX))

    def _pages(self):
        for folder, prefix in self._sources:
            if not folder.is_dir():
                continue
            for path in sorted(folder.rglob("*.md")):
                if path.name.startswith("_"):          # _template.md and the like
                    continue
                try:
                    if path.stat().st_size > MAX_PAGE_BYTES:
                        continue
                    text = path.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeDecodeError):
                    continue                            # one bad page must not hide the others
                fields, body = parse(text)
                page = {key: fields.get(key, "") for key in FIELDS}
                page["title"] = page["title"] or path.stem
                page["id"] = prefix + path.relative_to(folder).with_suffix("").as_posix()
                page["body"] = body
                yield page

    def search(self, query="", env=""):
        """Best matches as {id, title, env, summary, risk}; every id when nothing matches."""
        pages = [p for p in self._pages() if not env or env.lower() in p["env"].lower()]
        words = terms(query)
        ranked = sorted(((score(p, words), p) for p in pages), key=lambda n: (-n[0], n[1]["id"]))
        hits = [{k: p[k] for k in ("id", "title", "env", "summary", "risk")}
                for points, p in ranked if points][:MAX_HITS]
        return {"hits": hits} if hits else {"hits": [], "all_ids": [p["id"] for p in pages]}

    def read(self, page_id):
        for page in self._pages():        # looked up, never turned into a path
            if page["id"] == page_id:
                return page
        raise ToolError("PAGE_NOT_FOUND", f"知識庫沒有這一篇：{page_id}", 404)
