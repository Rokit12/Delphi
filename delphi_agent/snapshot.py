"""Snapshot a source so the judge can read it even when the live page can't be fetched.

Guide (evidence.md): "Attach the document when the judge may not be able to open the link: pages built with
JavaScript, sites that block bots, logins, very large pages, PDFs and spreadsheets. A copy of an online record
counts only together with a link to the original." And: "Put the key lines first; only the first part of a long
source is read." Limits: PDF <= 20 pages, 10 MB in total; types PDF, TXT, CSV, images, DOC(X).
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import requests

MAX_BYTES = 9 * 1024 * 1024
MAX_PDF_PAGES = 20
MAX_TEXT = 200_000


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag in ("td", "th"):
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self.skip:
            self.out.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    p = _Text()
    p.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.out))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return p.title.strip(), text


def pdf_pages(data: bytes) -> int | None:
    try:
        import io

        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:  # noqa: BLE001
        return None


def take(url: str, folder: Path, user_agent: str, key_lines: list[str] | None = None,
         session: requests.Session | None = None) -> Path | None:
    """Download `url` and save an attachable copy. Returns None when it can't be attached within the limits."""
    s = session or requests.Session()
    r = s.get(url, headers={"User-Agent": user_agent, "Accept": "*/*"}, timeout=45)
    r.raise_for_status()
    data = r.content[: MAX_BYTES + 1]
    if len(data) > MAX_BYTES:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    stem = "source_" + hashlib.sha1(url.encode()).hexdigest()[:10]
    ctype = r.headers.get("Content-Type", "").lower()

    if data[:5] == b"%PDF-" or "pdf" in ctype:
        pages = pdf_pages(data)
        if pages is not None and pages > MAX_PDF_PAGES:
            return None
        path = folder / f"{stem}.pdf"
        path.write_bytes(data)
        return path
    if "csv" in ctype:
        path = folder / f"{stem}.csv"
        path.write_bytes(data)
        return path

    text = data.decode(r.encoding or "utf-8", errors="replace")
    title, body = html_to_text(text) if ("html" in ctype or "<html" in text[:2000].lower()) else ("", text)
    header = [f"Copy of: {url}", f"Title: {title}" if title else "", f"Retrieved: {stamp:%Y-%m-%d %H:%M} UTC",
              "Original record linked in the submission. Key lines first, full page text below.", ""]
    if key_lines:
        hits = [ln.strip() for ln in body.splitlines() if any(k.lower() in ln.lower() for k in key_lines if k)]
        if hits:
            header += ["KEY LINES:", *hits[:40], "", "FULL TEXT:"]
    path = folder / f"{stem}.txt"
    path.write_text("\n".join(h for h in header if h is not None) + "\n" + body[:MAX_TEXT], encoding="utf-8")
    return path
