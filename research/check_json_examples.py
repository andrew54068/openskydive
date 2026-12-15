#!/usr/bin/env python3
"""Parse every fenced ```json and ```jsonl block in the research docs.

```json  blocks must hold exactly one JSON value.
```jsonl blocks must hold one JSON object per non-empty line (NDJSON).

Usage: python3 research/check_json_examples.py [FILE.md ...]
With no arguments, checks every *.md file next to this script.
Exits 1 and prints file:line for each block that does not parse.
Standard library only (Python 3.11+).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def blocks(text: str):
    """Yield (lang, first_line_number, body_lines) for each fenced block."""
    lang = None
    start = 0
    body: list[str] = []
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if lang is None:
            if stripped.startswith("```"):
                lang = stripped[3:].strip().lower()
                start = n + 1
                body = []
        elif stripped == "```":
            yield lang, start, body
            lang = None
        else:
            body.append(line)
    if lang is not None:
        yield lang, start, body  # unterminated fence: still checked, then reported


def check(path: Path) -> tuple[int, list[str]]:
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    count = 0
    fences = text.count("```")
    if fences % 2:
        errors.append(f"{path}: odd number of ``` fences ({fences})")
    for lang, start, body in blocks(text):
        if lang == "json":
            count += 1
            try:
                json.loads("\n".join(body))
            except ValueError as exc:
                errors.append(f"{path}:{start}: json block does not parse: {exc}")
        elif lang == "jsonl":
            for offset, line in enumerate(body):
                if not line.strip():
                    continue
                count += 1
                try:
                    value = json.loads(line)
                except ValueError as exc:
                    errors.append(f"{path}:{start + offset}: jsonl line does not parse: {exc}")
                    continue
                if not isinstance(value, dict):
                    errors.append(f"{path}:{start + offset}: jsonl line is not an object")
    return count, errors


def main(argv: list[str]) -> int:
    here = Path(__file__).resolve().parent
    files = [Path(a) for a in argv] or sorted(here.glob("*.md"))
    total = 0
    problems: list[str] = []
    for f in files:
        n, errs = check(f)
        total += n
        problems += errs
        print(f"{f.name}: {n} JSON value(s) checked, {len(errs)} problem(s)")
    for p in problems:
        print(p, file=sys.stderr)
    print(f"total: {total} JSON value(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
