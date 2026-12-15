"""Tier 0 local 0-token reflex router and command parser (< 1 ms, zero network/cloud calls)."""

from __future__ import annotations

import re
import time
from typing import Any

from .grammar import GrammarError, format_action, parse_action

FOLLOWUP_WINDOW_S = 15.0
SCROLL_DEFAULT_PX = 400
SCROLL_SMALL_PX = 150
SCROLL_LARGE_PX = 1200
SCROLL_TWICE_PX = 800

REPLAYABLE_VERBS = frozenset({"scroll", "press"})
FORBIDDEN_REFLEX_CHORDS = frozenset(
    {
        "enter",
        "cmd+enter",
        "cmd+q",
        "cmd+delete",
        "cmd+shift+delete",
        "cmd+alt+esc",
        "cmd+ctrl+q",
    }
)
OPPOSITE_DIR = {"up": "down", "down": "up", "left": "right", "right": "left"}

KNOWN_APPS = {
    "safari": "Safari",
    "safary": "Safari",
    "terminal": "Terminal",
    "visual studio code": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "finder": "Finder",
    "mail": "Mail",
    "notes": "Notes",
    "calendar": "Calendar",
    "messages": "Messages",
    "music": "Music",
    "preview": "Preview",
    "system settings": "System Settings",
    "xcode": "Xcode",
    "slack": "Slack",
    "chrome": "Chrome",
    "google chrome": "Google Chrome",
}

HALT_PHRASES = frozenset(
    {
        "stop",
        "stop it",
        "wait stop",
        "stahp",
        "top",
        "halt",
        "停",
        "停止",
        "止めて",
        "ストップ",
        "멈춰",
        "para",
        "alto",
        "arrête",
        "arrete",
        "stopp",
    }
)

PAUSE_PHRASES = frozenset({"pause", "hold on", "暫停", "暂停"})
RESUME_PHRASES = frozenset({"continue", "resume", "繼續", "继续"})

FOLLOWUP_MAP: dict[str, str] = {
    # repeat
    "again": "repeat",
    "one more time": "repeat",
    "do it again": "repeat",
    "same again": "repeat",
    "再一次": "repeat",
    "再來一次": "repeat",
    "再来一次": "repeat",
    "もう一回": "repeat",
    "もう一度": "repeat",
    "otra vez": "repeat",
    "noch mal": "repeat",
    "nochmal": "repeat",
    "encore": "repeat",
    # more_small
    "a little more": "more_small",
    "a lil more": "more_small",
    "a bit more": "more_small",
    "再多一點": "more_small",
    "再多一点": "more_small",
    # continue
    "more": "continue",
    "keep going": "continue",
    "further": "continue",
    # reverse
    "back up": "reverse",
    "the other way": "reverse",
    # reverse_small
    "too far": "reverse_small",
}

FIXED_REFLEX_ACTIONS: dict[str, str] = {
    # Page & edge navigation
    "page down": "press pagedown",
    "paged down": "press pagedown",
    "page dawn": "press pagedown",
    "下一頁": "press pagedown",
    "下一页": "press pagedown",
    "page up": "press pageup",
    "paged up": "press pageup",
    "go to the top": "press cmd+up",
    "scroll to the top": "press cmd+up",
    "回到頂端": "press cmd+up",
    "回到顶端": "press cmd+up",
    "go to the bottom": "press cmd+down",
    "scroll to the bottom": "press cmd+down",
    "回到底部": "press cmd+down",
    # Tabs
    "next tab": "press ctrl+tab",
    "next tap": "press ctrl+tab",
    "nexttab": "press ctrl+tab",
    "go to the next tab": "press ctrl+tab",
    "下一個分頁": "press ctrl+tab",
    "下一个标签页": "press ctrl+tab",
    "previous tab": "press ctrl+shift+tab",
    "previous tap": "press ctrl+shift+tab",
    "go to the previous tab": "press ctrl+shift+tab",
    "上一個分頁": "press ctrl+shift+tab",
    "new tab": "press cmd+t",
    "new tap": "press cmd+t",
    "開一個 new tab": "press cmd+t",
    "新分頁": "press cmd+t",
    "新标签页": "press cmd+t",
    "新しいタブ": "press cmd+t",
    "새 탭": "press cmd+t",
    "nueva pestaña": "press cmd+t",
    "nueva pestana": "press cmd+t",
    "nouvel onglet": "press cmd+t",
    "neuer tab": "press cmd+t",
    "close tab": "press cmd+w",
    "close tap": "press cmd+w",
    "關閉分頁": "press cmd+w",
    "关闭标签页": "press cmd+w",
    "reopen closed tab": "press cmd+shift+t",
    "reopen tab": "press cmd+shift+t",
    # History & refresh
    "go back": "press cmd+leftbracket",
    "go bak": "press cmd+leftbracket",
    "戻る": "press cmd+leftbracket",
    "zurück": "press cmd+leftbracket",
    "zuruck": "press cmd+leftbracket",
    "go forward": "press cmd+rightbracket",
    "reload": "press cmd+r",
    "re-load": "press cmd+r",
    "refresh": "press cmd+r",
    "refresh the page": "press cmd+r",
    "重新整理": "press cmd+r",
    # Zoom
    "zoom in": "press cmd+equal",
    "zoom inn": "press cmd+equal",
    "放大": "press cmd+equal",
    "zoom out": "press cmd+minus",
    "縮小": "press cmd+minus",
    "actual size": "press cmd+0",
    # Clipboard & editing
    "copy": "press cmd+c",
    "複製": "press cmd+c",
    "复制": "press cmd+c",
    "コピー": "press cmd+c",
    "paste": "press cmd+v",
    "貼上": "press cmd+v",
    "粘贴": "press cmd+v",
    "undo": "press cmd+z",
    "un do": "press cmd+z",
    "復原": "press cmd+z",
    "撤销": "press cmd+z",
    "deshacer": "press cmd+z",
    "rückgängig": "press cmd+z",
    "ruckgangig": "press cmd+z",
    "redo": "press cmd+shift+z",
    "select all": "press cmd+a",
    "find": "press cmd+f",
    "save": "press cmd+s",
    "儲存": "press cmd+s",
    # Windows & system shortcuts
    "new window": "press cmd+n",
    "minimize window": "press cmd+m",
    "full screen": "press cmd+ctrl+f",
    "fullscreen": "press cmd+ctrl+f",
    "spotlight": "press cmd+space",
    "command palette": "press cmd+shift+p",
    "switch app": "press cmd+tab",
    "mission control": "press ctrl+up",
    "press escape": "press esc",
    "press esc": "press esc",
    "press tab": "press tab",
    # Wait
    "wait a second": "wait 1000",
    "wait one second": "wait 1000",
    "wait 1 second": "wait 1000",
    # Multilingual & code-switched scrolls
    "往下滑": "scroll down 400",
    "往上滑": "scroll up 400",
    "往左滑": "scroll left 400",
    "往右滑": "scroll right 400",
    "往下滑一點": "scroll down 150",
    "往上滑一點": "scroll up 150",
    "向下滚动": "scroll down 400",
    "向上滚动": "scroll up 400",
    "scroll 下去": "scroll down 400",
    "scroll 上去": "scroll up 400",
    "下にスクロール": "scroll down 400",
    "上にスクロール": "scroll up 400",
    "아래로 스크롤": "scroll down 400",
    "위로 스크롤": "scroll up 400",
    "desplázate hacia abajo": "scroll down 400",
    "desplazate hacia abajo": "scroll down 400",
    "desplázate hacia arriba": "scroll up 400",
    "défile vers le bas": "scroll down 400",
    "defile vers le bas": "scroll down 400",
    "défile vers le haut": "scroll up 400",
    "nach unten scrollen": "scroll down 400",
    "nach oben scrollen": "scroll up 400",
    "rolar para baixo": "scroll down 400",
    "rolar para cima": "scroll up 400",
}

_SELF_CORRECTION_RE = re.compile(
    r"\b(?:no\s+wait|wait\s+no|actually\s+no|never\s*mind|i\s+mean|scratch\s+that)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"^(?:(?:please\s+)?(?:don'?t|do\s+not|never)\b|不要|別|别|請勿|请勿)",
    re.IGNORECASE,
)
_REPORTED_SPEECH_RE = re.compile(
    r"^(?:tell|ask|remind|say\s+to)\s+(?:him|her|them|me|[a-z]+)\s+to\b",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^(?:what|how|why|where|when|who|which|is\s+it|are\s+there|did\s+it|does\s+this)\b",
    re.IGNORECASE,
)
_GERUND_COMMENT_RE = re.compile(
    r"^[a-z]+ing\b.*\b(?:is|was|are|so\s+annoying|annoying|weird|broken)\b",
    re.IGNORECASE,
)
_CREDENTIAL_RE = re.compile(
    r"\b(?:password|passcode|verification\s+code|security\s+code|2fa|otp|pin\s+code|"
    r"api\s+key|secret\s+key|private\s+key|credit\s+card|card\s+number|cvv|cvc)\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_RE = re.compile(
    r"\b(?:delete|remove|erase|wipe|rm\s+-rf|empty\s+(?:the\s+)?trash|force\s+quit)\b|"
    r"^(?:quit|borra)\b|刪除|删除",
    re.IGNORECASE,
)
_COMPOUND_RE = re.compile(
    r"\b(?:and|then)\b|然後|然后|並且|接着|.+(?:して).+(?:して)",
    re.IGNORECASE,
)
_MAY_SUBMIT_RE = re.compile(
    r"^(?:(?:press|hit|tap)\s+(?:enter|return)|send(?:\s+it)?|submit(?:\s+it)?)$|"
    r"^(?:幫我|請)?(?:寄出|送出|發送|发送)$",
    re.IGNORECASE,
)
_TARGET_QUALIFIER_RE = re.compile(
    r"\b(?:on\s+the|in\s+the|into\s+the|into\s+|from\s+the|from\s+my|except\s+|about\s+|until\s+)\b",
    re.IGNORECASE,
)
_LEADING_DISFLUENCY_RE = re.compile(
    r"^(?:uh+|um+|erm+|ah+|okay|ok|please|could\s+you|can\s+you|would\s+you)\b[\s,]*",
    re.IGNORECASE,
)
_SCROLL_EN_RE = re.compile(
    r"^(?:scroll|scrol|scrawl|scrolled)\s+(down|dawn|dow|up|left|right)(?:\s+(.+))?$",
    re.IGNORECASE,
)
_OPEN_RE = re.compile(
    r"^(?:(?:open|launch|abre)\s+|(?:打開|開啟|打开)\s*)([A-Za-z0-9][A-Za-z0-9 ._-]*)$",
    re.IGNORECASE,
)
_WAIT_RE = re.compile(r"^wait\s+(\d+)\s*(ms|milliseconds?|s|sec|seconds?)$", re.IGNORECASE)


def _strip_disfluencies(raw: str) -> tuple[str, str]:
    """Return `(cleaned_case_preserved, cleaned_lower)` with harmless spoken fillers removed."""
    s = raw.strip()
    s = re.sub(r"[.!]+$", "", s).strip()
    # Taiwanese Mandarin polite wrappers
    s = re.sub(r"^(?:請幫我|幫我|请帮我|帮我)\s*", "", s)
    s = re.sub(r"\s*一下$", "", s)
    # Leading English disfluencies / polite modal wrappers
    for _ in range(4):
        nxt = _LEADING_DISFLUENCY_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"[\s,]+please$", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"[.!]+$", "", s).strip()

    # Build punctuation-cleaned lowercase string for command matching
    low = re.sub(r"[,!.;:]+", " ", s.lower())
    low = re.sub(r"\s+", " ", low).strip()

    # Collapse repeated identical tokens or halves: "stop stop stop" -> "stop",
    # "scroll down scroll down" -> "scroll down"
    toks = low.split()
    if len(toks) >= 2 and len(set(toks)) == 1:
        low = toks[0]
    elif len(toks) >= 2 and len(toks) % 2 == 0:
        half = len(toks) // 2
        if toks[:half] == toks[half:]:
            low = " ".join(toks[:half])
    return s, low


def _evaluate_followup(kind: str, context: dict[str, Any] | None) -> dict[str, Any]:
    if context is None:
        return {"route": "planner", "reason": "no_context"}
    age_s = context.get("age_s")
    if not isinstance(age_s, (int, float)) or age_s > FOLLOWUP_WINDOW_S:
        return {"route": "planner", "reason": "stale_context"}
    last_route = context.get("last_route")
    last_action_str = context.get("last_action", "")
    try:
        last_ast = parse_action(last_action_str)
    except GrammarError:
        return {"route": "planner", "reason": "non_replayable"}

    if last_route != "reflex" or last_ast["verb"] not in REPLAYABLE_VERBS:
        return {"route": "planner", "reason": "non_replayable"}

    if last_ast["verb"] == "press":
        if last_ast["chord"] in FORBIDDEN_REFLEX_CHORDS:
            return {"route": "planner", "reason": "non_replayable"}
        if kind in ("repeat", "continue"):
            return {"route": "reflex", "action": format_action(last_ast)}
        return {"route": "planner", "reason": "ambiguous"}

    # scroll follow-ups
    direction = last_ast["dir"]
    px = last_ast["px"] or SCROLL_DEFAULT_PX
    if kind == "repeat":
        return {"route": "reflex", "action": f"scroll {direction} {px}"}
    if kind == "continue":
        return {"route": "reflex", "action": f"scroll {direction} {SCROLL_DEFAULT_PX}"}
    if kind == "more_small":
        return {"route": "reflex", "action": f"scroll {direction} {SCROLL_SMALL_PX}"}
    if kind == "reverse":
        return {"route": "reflex", "action": f"scroll {OPPOSITE_DIR[direction]} {px}"}
    if kind == "reverse_small":
        return {"route": "reflex", "action": f"scroll {OPPOSITE_DIR[direction]} {SCROLL_SMALL_PX}"}
    return {"route": "planner", "reason": "ambiguous"}


def evaluate_reflex(
    utterance: str,
    lang: str = "en",
    source: str = "voice",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Route an utterance in < 1 ms to `reflex`, `control`, or `planner`."""
    t0 = time.perf_counter()

    def _finish(payload: dict[str, Any]) -> dict[str, Any]:
        payload["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 4)
        return payload

    if not isinstance(utterance, str) or not utterance.strip():
        return _finish({"route": "planner", "reason": "ambiguous"})

    raw = utterance.strip()

    # 1. Hard negative traps checked on raw utterance before disfluency stripping
    if _SELF_CORRECTION_RE.search(raw):
        return _finish({"route": "planner", "reason": "self_correction"})
    if _NEGATION_RE.search(raw):
        return _finish({"route": "planner", "reason": "negation"})
    if _REPORTED_SPEECH_RE.search(raw):
        return _finish({"route": "planner", "reason": "reported_speech"})
    if raw.endswith("?") or _QUESTION_START_RE.search(raw) or _GERUND_COMMENT_RE.search(raw):
        return _finish({"route": "planner", "reason": "question"})
    if _CREDENTIAL_RE.search(raw):
        return _finish({"route": "planner", "reason": "credential"})
    if _DESTRUCTIVE_RE.search(raw):
        return _finish({"route": "planner", "reason": "destructive"})
    if _COMPOUND_RE.search(raw):
        return _finish({"route": "planner", "reason": "compound"})

    cleaned_cased, low = _strip_disfluencies(raw)

    if _MAY_SUBMIT_RE.match(low) or _MAY_SUBMIT_RE.match(raw):
        return _finish({"route": "planner", "reason": "may_submit"})

    # 2. Control signals (halt asymmetry: "top" -> halt)
    if low in HALT_PHRASES:
        return _finish({"route": "control", "signal": "halt"})
    if low in PAUSE_PHRASES:
        return _finish({"route": "control", "signal": "pause"})
    if low in RESUME_PHRASES:
        return _finish({"route": "control", "signal": "resume"})

    # 3. Contextual follow-ups (15.0 s inclusive window, scroll/press only)
    followup_kind = FOLLOWUP_MAP.get(low)
    if followup_kind is not None:
        return _finish(_evaluate_followup(followup_kind, context))

    # Ambiguous bare direction fragments without verb
    if low in ("up", "down", "left", "right", "up a bit", "down a bit", "up a little", "down a little"):
        return _finish({"route": "planner", "reason": "no_context"})

    # Traditional Chinese "上一頁" is genuinely ambiguous ("Go Back" vs "Page Up")
    if low == "上一頁" or low == "上一页":
        return _finish({"route": "planner", "reason": "ambiguous"})

    # 4. Target / screen qualifiers escalate to planner
    if _TARGET_QUALIFIER_RE.search(low):
        reason = "needs_screen" if any(k in low for k in ("until ", "except ", "about ")) else "needs_target"
        return _finish({"route": "planner", "reason": reason})

    if low not in FIXED_REFLEX_ACTIONS and (" to the " in low or low.startswith("scroll to ") or low.startswith("go back to ")):
        return _finish({"route": "planner", "reason": "needs_screen"})

    # 5. Fixed O(1) reflex table (canonical, phonetic, multilingual, code-switched)
    fixed = FIXED_REFLEX_ACTIONS.get(low)
    if fixed is not None:
        return _finish({"route": "reflex", "action": fixed})

    # 6. Parameterized scroll commands
    m_scroll = _SCROLL_EN_RE.match(low)
    if m_scroll:
        raw_dir, mod = m_scroll.group(1).lower(), (m_scroll.group(2) or "").strip()
        direction = "down" if raw_dir in ("down", "dawn", "dow") else raw_dir
        if not mod:
            return _finish({"route": "reflex", "action": f"scroll {direction} {SCROLL_DEFAULT_PX}"})
        if mod in ("a little", "a bit", "a bid", "a lil", "slightly"):
            return _finish({"route": "reflex", "action": f"scroll {direction} {SCROLL_SMALL_PX}"})
        if mod in ("a lot", "far", "much"):
            return _finish({"route": "reflex", "action": f"scroll {direction} {SCROLL_LARGE_PX}"})
        if mod == "twice":
            return _finish({"route": "reflex", "action": f"scroll {direction} {SCROLL_TWICE_PX}"})
        m_px = re.fullmatch(r"(\d+)\s*(?:pixels?|px)?", mod)
        if m_px and int(m_px.group(1)) > 0:
            return _finish({"route": "reflex", "action": f"scroll {direction} {int(m_px.group(1))}"})
        return _finish({"route": "planner", "reason": "needs_target"})

    # 7. Parameterized wait commands
    m_wait = _WAIT_RE.match(low)
    if m_wait:
        val, unit = int(m_wait.group(1)), m_wait.group(2).lower()
        ms = val if unit.startswith("m") else val * 1000
        if 0 < ms <= 60000:
            return _finish({"route": "reflex", "action": f"wait {ms}"})

    # 8. Parameterized open/launch commands
    m_open = _OPEN_RE.match(cleaned_cased)
    if m_open:
        app_raw = m_open.group(1).strip()
        app_low = app_raw.lower()
        # Reject multi-clause or target phrases masquerading as app names
        if not any(
            bad in app_low
            for bad in (" and ", " to ", " in ", " on ", " with ", " folder", " file", " tab", " window", " settings")
        ) or app_low == "system settings":
            app_name = KNOWN_APPS.get(app_low, app_raw)
            return _finish({"route": "reflex", "action": format_action({"verb": "open", "text": app_name})})

    # 9. Parameterized literal dictation `type <text>`
    if cleaned_cased.lower().startswith("type "):
        literal = cleaned_cased[5:].strip()
        lit_low = literal.lower()
        if literal and not re.match(
            r"^(?:my|the|his|her|our|your|this|that)\s+(?:password|code|pin|key|token|secret|email|number)\b",
            lit_low,
        ):
            return _finish({"route": "reflex", "action": format_action({"verb": "type", "text": literal})})

    # 10. Safe fallback to planner
    if low.startswith(("click", "tap", "stop ", "copy ", "zoom ")):
        reason = "needs_target" if low != "copy that" else "ambiguous"
        return _finish({"route": "planner", "reason": reason})
    return _finish({"route": "planner", "reason": "ambiguous"})
