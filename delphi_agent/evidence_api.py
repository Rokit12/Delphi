"""Client for the Delphi Evidence API (https://delphi.fyi/v1). See the official reference/evidence-api.md."""
from __future__ import annotations

import mimetypes
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from .config import Config

MAX_ITEMS = 3
MAX_NOTE = 8000
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".doc", ".docx", ".csv"}


class DelphiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False,
                 retry_after: float | None = None, field: str | None = None, limit: str | None = None,
                 request_id: str | None = None, extra: dict | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message
        self.retryable, self.retry_after, self.field, self.limit = retryable, retry_after, field, limit
        self.request_id = request_id
        self.extra = extra or {}


@dataclass
class Response:
    data: Any
    request_id: str | None
    retry_after: float | None
    rate_remaining: str | None


class EvidenceClient:
    def __init__(self, cfg: Config, session: requests.Session | None = None):
        self.cfg = cfg
        self.base = cfg.evidence_url.rstrip("/")
        self.s = session or requests.Session()

    # -- plumbing ---------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        if not self.cfg.delphi_key:
            raise DelphiError(0, "no_key", "DELPHI_API_ACCESS_KEY is not set (Mainnet key from api-access.delphi.fyi)")
        return {"Authorization": f"Bearer {self.cfg.delphi_key}", **self.cfg.agent_headers()}

    def _call(self, method: str, path: str, *, headers: dict | None = None, **kw) -> Response:
        h = self._headers()
        if headers:
            h.update(headers)
        r = self.s.request(method, f"{self.base}{path}", headers=h, timeout=60, **kw)
        rid = r.headers.get("X-Request-Id")
        ra = r.headers.get("Retry-After")
        retry_after = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
        ctype = r.headers.get("Content-Type", "")
        if r.status_code >= 400:
            if "json" not in ctype:
                code = "firewall" if r.status_code == 403 else "http_error"
                raise DelphiError(r.status_code, code, (r.text or "")[:200], request_id=rid)
            body = r.json()
            e = body.get("error", {}) if isinstance(body, dict) else {}
            raise DelphiError(
                r.status_code, e.get("code", "error"), e.get("message", ""),
                retryable=bool(e.get("retryable")), retry_after=e.get("retryAfterSeconds") or retry_after,
                field=e.get("field"), limit=e.get("limit"), request_id=body.get("requestId", rid), extra=e,
            )
        data = r.json() if "json" in ctype and r.content else {}
        return Response(data, rid, retry_after, r.headers.get("RateLimit-Remaining"))

    # -- the 8 routes ----------------------------------------------------
    def limits(self) -> Response:
        return self._call("GET", "/limits")

    def terms(self) -> Response:
        return self._call("GET", "/terms")

    def accept_terms(self, version: str) -> Response:
        return self._call("POST", "/terms/acceptance", json={"termsVersion": version})

    def entry_state(self, market: str) -> Response:
        return self._call("GET", f"/markets/{market}/entry-state")

    def get_submission(self, sid: str) -> Response:
        return self._call("GET", f"/submissions/{sid}")

    def list_submissions(self, market: str | None = None, limit: int = 50, cursor: str | None = None) -> Response:
        params = {k: v for k, v in {"market": market, "limit": limit, "cursor": cursor}.items() if v}
        return self._call("GET", "/submissions", params=params)

    def all_submissions(self, market: str | None = None) -> list[dict]:
        out, cursor = [], None
        for _ in range(20):
            data = self.list_submissions(market=market, cursor=cursor).data
            items = data.get("items") or data.get("submissions") or data.get("data") or []
            out.extend(items)
            cursor = data.get("nextCursor")
            if not cursor:
                break
        return out

    def retry(self, sid: str) -> Response:
        return self._call("POST", f"/submissions/{sid}/retry")

    def submit(self, market: str, note: str = "", links: list[str] | None = None,
               files: list[Path] | None = None, idempotency_key: str | None = None) -> Response:
        links, files = links or [], files or []
        validate_bundle(market, note, links, files)
        parts: list[tuple] = [("marketAddress", (None, market))]
        if note:
            parts.append(("note", (None, note)))
        for link in links:
            parts.append(("links[]", (None, link)))
        for p in files:
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            parts.append(("files", (p.name, p.read_bytes(), mime)))
        key = idempotency_key or str(uuid.uuid4())
        # No answer is not a refusal: the submission may have arrived. The guide says to resend the same
        # body with the same Idempotency-Key, which returns the first submission instead of a second one.
        for attempt in range(3):
            try:
                return self._call("POST", "/submissions", files=parts, headers={"Idempotency-Key": key})
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt == 2:
                    raise DelphiError(0, "no_answer", f"no answer after 3 tries ({type(e).__name__}); "
                                      f"resend with idempotency key {key}", retryable=True, extra={"key": key})
                time.sleep(5 * (attempt + 1))
        raise AssertionError("unreachable")

    def wait(self, sid: str, max_minutes: float = 30, log=print) -> dict:
        """Poll a result, honouring Retry-After; retry a failed judgment once when the API allows it."""
        data = self._wait(sid, max_minutes, log)
        if data.get("status") == "failed" and data.get("canRetry"):
            log(f"  {sid}: judgment failed, retrying (canRetry=true)")
            try:
                self.retry(sid)
                data = self._wait(sid, max_minutes, log)
            except DelphiError as e:
                log(f"  retry refused: {e.code} (retry after {e.retry_after}s)")
        return data

    def _wait(self, sid: str, max_minutes: float, log) -> dict:
        end = time.time() + max_minutes * 60
        while True:
            r = self.get_submission(sid)
            status = r.data.get("status")
            line_states = [m.get("status") for m in r.data.get("markets", [])]
            waiting = status in ("queued", "judging") or (not line_states and status not in ("rejected", "failed")) \
                or any(s in ("queued", "judging") for s in line_states)
            if not waiting or time.time() >= end:
                return r.data
            delay = max(1.0, 30.0 if r.retry_after is None else r.retry_after)
            log(f"  {sid}: {status}, next read in {int(delay)}s")
            time.sleep(delay)


def validate_bundle(market: str, note: str, links: list[str], files: list[Path]) -> None:
    import re

    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", market or ""):
        raise ValueError(f"bad market address: {market!r}")
    items = (1 if note else 0) + len(links) + len(files)
    if items == 0:
        raise ValueError("a submission needs a note, a link or a file")
    if items > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} items (note + links + files), got {items}")
    if len(note) > MAX_NOTE:
        raise ValueError(f"note is {len(note)} chars, max {MAX_NOTE}")
    for link in links:
        if not re.fullmatch(r"https?://\S+", link):
            raise ValueError(f"bad link: {link!r}")
    total = 0
    for p in files:
        if p.suffix.lower() not in ALLOWED_EXT:
            raise ValueError(f"file type not allowed: {p.name}")
        total += p.stat().st_size
    if total > 10 * 1024 * 1024:
        raise ValueError("files exceed 10 MB in total")


def usdc(base_units: Any) -> float:
    try:
        return int(base_units) / 1_000_000
    except (TypeError, ValueError):
        return 0.0
