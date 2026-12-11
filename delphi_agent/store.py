"""Local log of drafts and submissions (JSON lines), so the agent never repeats itself."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "drafts").mkdir(exist_ok=True)
        self.log = self.dir / "log.jsonl"

    def append(self, kind: str, **fields: Any) -> None:
        row = {"at": datetime.now(timezone.utc).isoformat(), "kind": kind, **fields}
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rows(self) -> list[dict]:
        if not self.log.exists():
            return []
        out = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def submitted(self, market: str) -> list[dict]:
        return [r for r in self.rows() if r.get("kind") == "submitted" and r.get("market", "").lower() == market.lower()]

    def directions(self, market: str) -> set[str]:
        return {r.get("direction") for r in self.submitted(market) if r.get("direction") in ("yes", "no")}

    def save_draft(self, market: str, draft: dict) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        path = self.dir / "drafts" / f"{stamp}_{market[:10]}.json"
        path.write_text(json.dumps({"market": market, **draft}, indent=2, ensure_ascii=False), encoding="utf-8")
        return path
