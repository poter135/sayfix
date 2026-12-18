"""Tiny .env support: keys you type once are kept in ./.env (mode 600, git-ignored) for the next run.

Real environment variables always win over the file.
"""
from __future__ import annotations

import os
import re

PATH = ".env"
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def read(path: str = PATH) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.lstrip().startswith("#"):
                    continue
                m = _LINE.match(line)
                if m:
                    out[m.group(1)] = _unquote(m.group(2))
    except FileNotFoundError:
        pass
    return out


def load(path: str = PATH) -> None:
    for k, v in read(path).items():
        if k not in os.environ:
            os.environ[k] = v


def save(name: str, value: str, path: str = PATH) -> None:
    """Set one key in the file, keeping the other lines. The file is created readable by you only."""
    lines: list[str] = []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        pass
    new = f'{name}="{value}"'
    for i, line in enumerate(lines):
        m = _LINE.match(line)
        if m and m.group(1) == name:
            lines[i] = new
            break
    else:
        lines.append(new)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)
