"""v1 Line-Streaming Action Grammar parser, canonicalizer, incremental parser, and mode filter."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

MODIFIERS = ["cmd", "ctrl", "alt", "shift", "fn"]
MODIFIER_ALIASES = {
    "command": "cmd",
    "⌘": "cmd",
    "super": "cmd",
    "meta": "cmd",
    "control": "ctrl",
    "⌃": "ctrl",
    "ctl": "ctrl",
    "option": "alt",
    "opt": "alt",
    "⌥": "alt",
    "⇧": "shift",
}
NAMED_KEYS = {
    "enter",
    "esc",
    "tab",
    "space",
    "delete",
    "forwarddelete",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    "minus",
    "equal",
    "leftbracket",
    "rightbracket",
    "comma",
    "period",
    "slash",
    "backslash",
    "semicolon",
    "quote",
    "grave",
} | {f"f{i}" for i in range(1, 21)}

KEY_ALIASES = {
    "return": "enter",
    "escape": "esc",
    "backspace": "delete",
    "del": "delete",
    "pgdn": "pagedown",
    "pgup": "pageup",
    "page_down": "pagedown",
    "page_up": "pageup",
    "-": "minus",
    "=": "equal",
    "+": "equal",
    "[": "leftbracket",
    "]": "rightbracket",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "\\": "backslash",
    ";": "semicolon",
    "'": "quote",
    "`": "grave",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "spacebar": "space",
}

VERBS = {
    "point",
    "highlight",
    "click",
    "type",
    "press",
    "scroll",
    "open",
    "wait",
    "say",
    "confirm",
    "done",
}
NON_ACTUATING_VERBS = frozenset({"point", "highlight", "say", "wait", "done"})
ACTUATING_VERBS = frozenset({"click", "type", "press", "scroll", "open"})
VALID_MODES = frozenset({"dry_run", "guide", "background", "drive"})

SCROLL_DIRS = {"up", "down", "left", "right"}
CLICK_BUTTONS = {"left", "right", "double"}
ID_RE = re.compile(r"^#[A-Za-z0-9_.:-]+$")
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
INT_RE = re.compile(r"^\d+$")


class GrammarError(ValueError):
    """Raised when an action line violates the OpenSkydive v1 grammar."""


class ModeViolationError(PermissionError):
    """Raised when an action is forbidden in the active execution mode."""


def fmt_num(x: float) -> str:
    val = round(float(x), 1)
    if val == 0:
        val = 0.0
    return str(int(val)) if val == int(val) else f"{val:.1f}"


def _tokenize(line: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t":
            i += 1
            continue
        if c == '"':
            j = i + 1
            while j < n:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == '"':
                    break
                j += 1
            if j >= n:
                raise GrammarError("unterminated string")
            try:
                toks.append(("str", json.loads(line[i : j + 1])))
            except json.JSONDecodeError as exc:
                raise GrammarError(f"bad string escape: {exc}") from None
            i = j + 1
            continue
        j = i
        while j < n and line[j] not in ' \t"':
            j += 1
        toks.append(("word", line[i:j]))
        i = j
    return toks


def _num(tok: tuple[str, str]) -> float:
    if tok[0] != "word" or not NUM_RE.match(tok[1]):
        raise GrammarError(f"expected number, got {tok[1]!r}")
    return float(tok[1])


def _parse_target(
    toks: list[tuple[str, str]], i: int, allow_rect: bool = False
) -> tuple[dict[str, Any], int]:
    if i >= len(toks):
        raise GrammarError("missing target")
    kind, val = toks[i]
    if kind == "word" and val.startswith("#"):
        if not ID_RE.match(val):
            raise GrammarError(f"bad element id {val!r}")
        return {"kind": "id", "id": val[1:]}, i + 1
    if i + 1 >= len(toks):
        raise GrammarError("point target needs x y")
    x, y = _num(toks[i]), _num(toks[i + 1])
    if (
        allow_rect
        and i + 3 < len(toks)
        and toks[i + 2][0] == "word"
        and NUM_RE.match(toks[i + 2][1])
        and toks[i + 3][0] == "word"
        and NUM_RE.match(toks[i + 3][1])
    ):
        w, h = _num(toks[i + 2]), _num(toks[i + 3])
        if w <= 0 or h <= 0:
            raise GrammarError("rect needs positive w h")
        return {"kind": "rect", "x": x, "y": y, "w": w, "h": h}, i + 4
    return {"kind": "point", "x": x, "y": y}, i + 2


def _target_str(target: dict[str, Any]) -> str:
    kind = target["kind"]
    if kind == "id":
        return "#" + target["id"]
    if kind == "point":
        return f"{fmt_num(target['x'])} {fmt_num(target['y'])}"
    if kind == "rect":
        return " ".join(fmt_num(target[k]) for k in ("x", "y", "w", "h"))
    raise GrammarError(f"unknown target kind {kind!r}")


def normalize_chord(chord: str) -> str:
    stripped = chord.strip().lower()
    parts = [p for p in stripped.split("+")]
    if stripped.endswith("++"):
        parts = parts[:-2] + ["+"]
    if not parts or any(p == "" for p in parts):
        raise GrammarError(f"bad chord {chord!r}")
    mods, key = parts[:-1], parts[-1]
    mods = [MODIFIER_ALIASES.get(m, m) for m in mods]
    for m in mods:
        if m not in MODIFIERS:
            raise GrammarError(f"unknown modifier {m!r} in {chord!r}")
    if len(set(mods)) != len(mods):
        raise GrammarError(f"duplicate modifier in {chord!r}")
    key = KEY_ALIASES.get(key, key)
    if not (key in NAMED_KEYS or re.fullmatch(r"[a-z0-9]", key)):
        raise GrammarError(f"unknown key {key!r} in {chord!r}")
    mods.sort(key=MODIFIERS.index)
    return "+".join(mods + [key])


def parse_action(line: str) -> dict[str, Any]:
    """Parse one action grammar line into an AST dictionary. Raises GrammarError."""
    if not isinstance(line, str) or not line.strip():
        raise GrammarError("empty action")
    if "\n" in line or "\r" in line:
        raise GrammarError("action must be a single line")
    if line.lstrip().startswith("confirm"):
        m = re.match(r'^\s*confirm\s+("(?:[^"\\]|\\.)*")\s*::\s*(.+)$', line)
        if not m:
            raise GrammarError('confirm needs: confirm "reason" :: <command>')
        try:
            reason = json.loads(m.group(1))
        except json.JSONDecodeError as exc:
            raise GrammarError(f"bad confirm reason string: {exc}") from None
        inner = parse_action(m.group(2))
        if inner["verb"] == "confirm":
            raise GrammarError("nested confirm")
        return {"verb": "confirm", "reason": reason, "inner": inner}

    toks = _tokenize(line)
    if not toks or toks[0][0] != "word":
        raise GrammarError("action must begin with a verb")
    verb_raw = toks[0][1].lower() if toks[0][1].lower() in VERBS and toks[0][1] == toks[0][1].lower() else toks[0][1]
    if verb_raw not in VERBS:
        raise GrammarError(f"unknown verb {toks[0][1]!r}")
    verb, rest = verb_raw, toks[1:]
    ast: dict[str, Any] = {"verb": verb}

    def take_str(idx: int, required: bool = True) -> tuple[str | None, int]:
        if idx < len(rest) and rest[idx][0] == "str":
            return rest[idx][1], idx + 1
        if required:
            raise GrammarError(f"{verb} needs a quoted string")
        return None, idx

    i = 0
    if verb in ("point", "highlight"):
        ast["target"], i = _parse_target(rest, 0, allow_rect=(verb == "highlight"))
        ast["label"], i = take_str(i, required=False)
    elif verb == "click":
        ast["target"], i = _parse_target(rest, 0)
        ast["button"] = "left"
        if i < len(rest) and rest[i][0] == "word" and rest[i][1] in CLICK_BUTTONS:
            ast["button"] = rest[i][1]
            i += 1
    elif verb in ("type", "open", "say", "done"):
        ast["text"], i = take_str(0)
        if verb == "open" and not str(ast["text"]).strip():
            raise GrammarError("open needs an app name")
    elif verb == "press":
        if not rest or rest[0][0] != "word":
            raise GrammarError("press needs a chord")
        ast["chord"] = normalize_chord(rest[0][1])
        i = 1
    elif verb == "scroll":
        if not rest or rest[0][0] != "word" or rest[0][1] not in SCROLL_DIRS:
            raise GrammarError("scroll needs up|down|left|right")
        ast["dir"] = rest[0][1]
        i = 1
        ast["px"] = None
        if i < len(rest) and rest[i][0] == "word" and INT_RE.match(rest[i][1]):
            ast["px"] = int(rest[i][1])
            if ast["px"] <= 0:
                raise GrammarError("scroll px must be positive")
            i += 1
        ast["at"] = None
        if i < len(rest) and rest[i] == ("word", "at"):
            ast["at"], i = _parse_target(rest, i + 1)
    elif verb == "wait":
        if not rest or rest[0][0] != "word" or not INT_RE.match(rest[0][1]):
            raise GrammarError("wait needs integer ms")
        ast["ms"] = int(rest[0][1])
        i = 1

    if i != len(rest):
        raise GrammarError(f"trailing tokens: {rest[i:]}")
    return ast


def format_action(ast: dict[str, Any]) -> str:
    verb = ast["verb"]
    if verb == "confirm":
        return f"confirm {json.dumps(ast['reason'], ensure_ascii=False)} :: {format_action(ast['inner'])}"
    if verb in ("point", "highlight"):
        out = f"{verb} {_target_str(ast['target'])}"
        if ast.get("label") is not None:
            out += " " + json.dumps(ast["label"], ensure_ascii=False)
        return out
    if verb == "click":
        out = f"click {_target_str(ast['target'])}"
        return out if ast.get("button", "left") == "left" else f"{out} {ast['button']}"
    if verb in ("type", "open", "say", "done"):
        return f"{verb} {json.dumps(ast['text'], ensure_ascii=False)}"
    if verb == "press":
        return f"press {normalize_chord(ast['chord'])}"
    if verb == "scroll":
        out = f"scroll {ast['dir']}"
        if ast.get("px") is not None:
            out += f" {int(ast['px'])}"
        if ast.get("at") is not None:
            out += f" at {_target_str(ast['at'])}"
        return out
    if verb == "wait":
        return f"wait {int(ast['ms'])}"
    raise GrammarError(f"cannot format {verb!r}")


def canonical(line: str) -> str:
    return format_action(parse_action(line))


def canonical_or_none(line: Any) -> str | None:
    try:
        return canonical(line)
    except (GrammarError, TypeError, AttributeError, IndexError, KeyError):
        return None


class IncrementalLineParser:
    """Streams partial text deltas and yields complete, canonical valid grammar lines."""

    def __init__(self) -> None:
        self._buffer = ""
        self.emitted: list[str] = []
        self.rejected: list[tuple[str, str]] = []

    @property
    def pending(self) -> str:
        return self._buffer

    def _consume_line(self, raw_line: str) -> str | None:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("```"):
            return None
        # Strip inline `#` comment only when outside quotes if model appends trailing notes
        try:
            canon = canonical(stripped)
            self.emitted.append(canon)
            return canon
        except GrammarError as exc:
            self.rejected.append((stripped, str(exc)))
            return None

    def feed(self, chunk: str) -> list[str]:
        if not chunk:
            return []
        self._buffer += chunk
        ready: list[str] = []
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            line = line.rstrip("\r")
            parsed = self._consume_line(line)
            if parsed is not None:
                ready.append(parsed)
        return ready

    def flush(self) -> list[str]:
        if not self._buffer:
            return []
        tail = self._buffer.rstrip("\r")
        self._buffer = ""
        parsed = self._consume_line(tail)
        return [parsed] if parsed is not None else []

    def reset(self) -> None:
        self._buffer = ""


@dataclass(frozen=True)
class ModeDecision:
    allowed: bool
    actuate: bool
    record_planned: bool
    mode: str
    verb: str
    canonical_action: str
    reason: str


def check_mode_permission(
    action: str | dict[str, Any],
    mode: str,
    drive_enabled: bool = True,
) -> ModeDecision:
    """Evaluate an action against OpenSkydive's 4 execution modes (`dry_run`, `guide`, `background`, `drive`)."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unknown mode {mode!r}; expected one of {sorted(VALID_MODES)}")
    ast = parse_action(action) if isinstance(action, str) else action
    canon = format_action(ast)
    core = ast["inner"] if ast["verb"] == "confirm" else ast
    core_verb = core["verb"]

    if mode == "dry_run":
        return ModeDecision(
            allowed=True,
            actuate=False,
            record_planned=True,
            mode=mode,
            verb=core_verb,
            canonical_action=canon,
            reason="dry_run_planned_only",
        )

    if mode == "guide":
        if ast["verb"] != "confirm" and core_verb in NON_ACTUATING_VERBS:
            return ModeDecision(
                allowed=True,
                actuate=False,
                record_planned=True,
                mode=mode,
                verb=core_verb,
                canonical_action=canon,
                reason="guide_non_actuating",
            )
        return ModeDecision(
            allowed=False,
            actuate=False,
            record_planned=False,
            mode=mode,
            verb=core_verb,
            canonical_action=canon,
            reason=f"guide_mode_refuses_{core_verb}",
        )

    if mode == "drive" and not drive_enabled:
        if ast["verb"] != "confirm" and core_verb in NON_ACTUATING_VERBS:
            return ModeDecision(
                allowed=True,
                actuate=False,
                record_planned=True,
                mode=mode,
                verb=core_verb,
                canonical_action=canon,
                reason="drive_disabled_non_actuating",
            )
        return ModeDecision(
            allowed=False,
            actuate=False,
            record_planned=False,
            mode=mode,
            verb=core_verb,
            canonical_action=canon,
            reason="drive_mode_not_enabled",
        )

    # background or enabled drive
    is_actuating = core_verb in ACTUATING_VERBS
    return ModeDecision(
        allowed=True,
        actuate=is_actuating,
        record_planned=True,
        mode=mode,
        verb=core_verb,
        canonical_action=canon,
        reason=f"{mode}_allowed",
    )


def enforce_mode(
    action: str | dict[str, Any],
    mode: str,
    drive_enabled: bool = True,
) -> ModeDecision:
    decision = check_mode_permission(action, mode=mode, drive_enabled=drive_enabled)
    if not decision.allowed:
        raise ModeViolationError(
            f"Action {decision.canonical_action!r} refused in mode {mode!r}: {decision.reason}"
        )
    return decision
