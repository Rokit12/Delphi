"""Makes the same eight Evidence API calls as dashboard/src/conformance.ts, for the wire-format comparison.

usage: python -m delphi_agent.conformance_client <base_url> <market> <note> <idempotency_key> <csv_path> <link>...
"""
import os
import sys
from pathlib import Path

from .config import Config
from .evidence_api import EvidenceClient


def main() -> None:
    base, market, note, key, csv_path, *links = sys.argv[1:]
    os.environ["DELPHI_EVIDENCE_URL"] = base
    api = EvidenceClient(Config())
    api.limits()
    api.entry_state(market)
    api.list_submissions(market=market, limit=50)
    api.submit(market, note=note, links=links, idempotency_key=key)
    api.get_submission("s1")
    api.retry("s1")
    api.terms()
    api.accept_terms("v1")
    api.submit(market, note=note, links=links[:1], files=[Path(csv_path)], idempotency_key=key + "-f")


if __name__ == "__main__":
    main()
