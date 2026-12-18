"""Append-only run log used for the cost / accuracy numbers."""
from __future__ import annotations

import json
import os
import time

PATH = os.environ.get("SAYFIX_METRICS", ".sayfix/metrics.jsonl")


def record(stage: str, **data) -> dict:
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "stage": stage, **data}
    os.makedirs(os.path.dirname(PATH) or ".", exist_ok=True)
    with open(PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row
