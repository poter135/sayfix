"""Tiny GitHub REST helper (stdlib only). Uses GITHUB_TOKEN from Actions."""
from __future__ import annotations

import json
import os
import urllib.request

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


def _req(method: str, path: str, body: dict | None = None) -> dict | list:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not set")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{API}{path}", data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "sayfix/0.1",
                 **({"Content-Type": "application/json"} if data else {})},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def get_issue(repo: str, number: int) -> dict:
    return _req("GET", f"/repos/{repo}/issues/{number}")


def update_issue(repo: str, number: int, **fields) -> dict:
    return _req("PATCH", f"/repos/{repo}/issues/{number}", fields)


def create_issue(repo: str, title: str, body: str, labels: list[str] | None = None) -> dict:
    return _req("POST", f"/repos/{repo}/issues", {"title": title, "body": body, "labels": labels or []})


def add_labels(repo: str, number: int, labels: list[str]) -> list:
    return _req("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": labels})


def comment(repo: str, number: int, body: str) -> dict:
    return _req("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
