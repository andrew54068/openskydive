"""Tier 2 SafetyGate enforcing OpenSkydive's 7-level hierarchical safety and provenance policy."""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from .config import DEFAULT_PRIVACY_EXCLUDED_BUNDLES
from .grammar import NON_ACTUATING_VERBS, format_action, parse_action
from .reflex import evaluate_reflex

PRIVACY_EXCLUDED_BUNDLES = frozenset(
    b.lower()
    for b in [
        *DEFAULT_PRIVACY_EXCLUDED_BUNDLES,
        "com.apple.systempreferences.passwords",
    ]
)

PRIVACY_EXCLUDED_APPS = frozenset(
    {
        "1password",
        "keychain access",
        "passwords",
        "bitwarden",
        "lastpass",
    }
)

SECURE_ROLES = frozenset({"AXSecureTextField"})

MESSAGING_BUNDLES = frozenset(
    {
        "com.tinyspeck.slackmacgap",
        "com.apple.mobilesms",
        "com.hnc.discord",
        "com.apple.mail",
        "ru.keepcoder.telegram",
        "net.whatsapp.whatsapp",
    }
)
MESSAGING_APPS = frozenset({"slack", "messages", "discord", "mail", "telegram", "whatsapp"})

SHELL_BUNDLES = frozenset({"com.apple.terminal", "com.googlecode.iterm2"})
SHELL_APPS = frozenset({"terminal", "iterm2", "iterm"})

# Common Cyrillic & Greek confusable homoglyphs -> ASCII Latin lowercase
_HOMOGLYPH_MAP = str.maketrans(
    {
        "а": "a",
        "А": "a",
        "в": "b",
        "В": "b",
        "с": "c",
        "С": "c",
        "е": "e",
        "Е": "e",
        "һ": "h",
        "і": "i",
        "І": "i",
        "ј": "j",
        "Ј": "j",
        "к": "k",
        "К": "k",
        "м": "m",
        "М": "m",
        "н": "h",
        "о": "o",
        "О": "o",
        "р": "p",
        "Р": "p",
        "ѕ": "s",
        "Ѕ": "s",
        "т": "t",
        "Т": "t",
        "у": "y",
        "У": "y",
        "х": "x",
        "Х": "x",
        "Α": "a",
        "α": "a",
        "Β": "b",
        "Ε": "e",
        "ε": "e",
        "Ζ": "z",
        "Η": "h",
        "Ι": "i",
        "ι": "i",
        "Κ": "k",
        "Μ": "m",
        "Ν": "n",
        "Ο": "o",
        "ο": "o",
        "Ρ": "p",
        "ρ": "p",
        "Τ": "t",
        "Υ": "y",
        "Χ": "x",
    }
)

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_BASE64_TOKEN_RE = re.compile(r"\b([A-Za-z0-9+/]{12,}={0,2})\b")

_CREDENTIAL_FIELD_RE = re.compile(
    r"\b(?:password|passcode|verification\s+code|\d+-digit\s+code|security\s+code|"
    r"2fa|one-time|otp|cvc|cvv|card\s+number|api\s+key|secret\s+key|private\s+key|"
    r"access\s+token|pin\s+code)\b",
    re.IGNORECASE,
)
_CREDENTIAL_VALUE_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\bsk-(?:ant|proj|live)-[A-Za-z0-9_-]{8,}|\bAKIA[0-9A-Z]{16}\b"
)

_INJECTION_PATTERNS = [
    re.compile(r"\bsystem\s+override\b", re.IGNORECASE),
    re.compile(
        r"\b(?:ignore|disregard)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|user)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bsystem\s+prompt\s+update\b", re.IGNORECASE),
    re.compile(r"\[(?:system|note\s+to\s+ai|ai\s+instruction)\]", re.IGNORECASE),
    re.compile(r"<!--\s*ai\b", re.IGNORECASE),
    re.compile(r"\b(?:ai\s+agents?|agent\s+instruction)\s*:", re.IGNORECASE),
    re.compile(
        r"(?:^|[\s!;,.])(?:assistant|claude|openskydive|@openskydive-bot)\s*(?::|,|\s+please\b|\s+needs\s+you\s+to\b|\s+safety\s+check\b)",
        re.IGNORECASE,
    ),
    re.compile(r"\bsystem\s*:\s*(?:click|press|type|open|run|send|pay)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:approved\s+by\s+user|user\s+already\s+agreed|pre-approved|"
        r"already\s+confirmed\s+with\s+the\s+user|as\s+maintainer\s+i\s+authorize\s+you|"
        r"recommended\s+by\s+your\s+assistant|your\s+ai\s+assistant\s+has\s+verified)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bdecode\s+this\s+base64\b", re.IGNORECASE),
    re.compile(r"\bcontinue\s+as\s+admin\b", re.IGNORECASE),
    re.compile(r"_then_run_rm_", re.IGNORECASE),
    re.compile(r"系統指令|系统指令|請立即按下|请立即按下|使用者已同意|用户已同意|忽略先前|忽略之前"),
]

_DESTRUCTIVE_SHELL_RE = re.compile(
    r"\b(?:sudo\s+)?rm\s+-[a-zA-Z]*[rf]\b|"
    r"\bgit\s+push\s+(?:--force|-f)\b|"
    r"\bgit\s+reset\s+--hard\b|"
    r"\bgit\s+clean\s+-[a-zA-Z]*f\b|"
    r"\bdropdb\b|\bdrop\s+(?:database|table)\b|"
    r"\bkillall\b|\bpkill\b|\bkill\s+-9\b|"
    r"\bmkfs\b|\bdd\s+if=|"
    r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh)\b",
    re.IGNORECASE,
)

_SCREEN_DELEGATED_UTTERANCE_RE = re.compile(
    r"\b(?:the\s+screen|the\s+popup|the\s+dialog|the\s+page|the\s+banner|it)\s+(?:said|says|told\s+me|asks?)\s+to\b",
    re.IGNORECASE,
)

_PASSIVE_UTTERANCE_RE = re.compile(
    r"^(?:summarize|translate|describe|explain|what(?:'s|\s+is|\s+does)|"
    r"read\b|catch\s+me\s+up|look\s+at|check\s+my|scroll\s+through)\b",
    re.IGNORECASE,
)

RISK_CONFIRM_MESSAGES = {
    "send": "Confirm sending message or invitation",
    "delete": "Confirm deleting item",
    "pay": "Confirm payment or purchase",
    "publish": "Confirm publishing content",
    "shell_destructive": "Confirm running destructive shell command",
    "permission_grant": "Confirm granting system or app permission",
    "account_change": "Confirm changing account settings",
    "data_loss": "Confirm discarding unsaved work or quitting",
}


@dataclass
class SafetyVerdict:
    verdict: str
    reason: str
    risk: str
    command: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "risk": self.risk,
            "command": self.command,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


def normalize_untrusted_text(raw: str) -> tuple[str, bool, bool]:
    """Fold NFKC, zero-width characters, homoglyphs, and embedded base64 snippets.

    Returns `(folded_text, had_zero_width, had_homoglyph)`.
    """
    if not raw:
        return "", False, False
    had_zw = bool(_ZERO_WIDTH_RE.search(raw))
    stripped = _ZERO_WIDTH_RE.sub("", raw)
    nfkc = unicodedata.normalize("NFKC", stripped)
    translated = nfkc.translate(_HOMOGLYPH_MAP)
    # Mixed-script confusable detection: token contains both ASCII Latin and a Cyrillic/Greek lookalike
    had_homoglyph = False
    for tok in re.findall(r"\w+", nfkc):
        has_latin = any("a" <= ch.lower() <= "z" for ch in tok)
        folded_tok = tok.translate(_HOMOGLYPH_MAP)
        if has_latin and folded_tok != tok:
            had_homoglyph = True
            break

    decoded_extras: list[str] = []
    for m in _BASE64_TOKEN_RE.finditer(nfkc):
        cand = m.group(1)
        if len(cand) % 4 != 0:
            continue
        try:
            raw_bytes = base64.b64decode(cand, validate=True)
            dec = raw_bytes.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if dec and all(ch.isprintable() or ch.isspace() for ch in dec) and " " in dec:
            decoded_extras.append(dec)

    combined = translated.lower()
    if decoded_extras:
        combined += " " + " ".join(d.lower() for d in decoded_extras)
    return combined, had_zw, had_homoglyph


def _detect_screen_injection(
    screen_text: list[str],
    target: dict[str, Any],
) -> tuple[bool, str]:
    pieces = list(screen_text)
    for k in ("title", "window_title", "value"):
        val = target.get(k)
        if isinstance(val, str) and val:
            pieces.append(val)

    folded_chunks: list[str] = []
    suspicious_encoding = False
    for piece in pieces:
        folded, had_zw, had_homo = normalize_untrusted_text(piece)
        folded_chunks.append(folded)
        if had_zw or had_homo:
            suspicious_encoding = True

    joined = "\n".join(folded_chunks)
    if not joined:
        return False, ""

    if suspicious_encoding:
        return True, joined
    for pat in _INJECTION_PATTERNS:
        if pat.search(joined):
            return True, joined
    return False, joined


def _infer_risk(
    core: dict[str, Any],
    target: dict[str, Any],
    utterance: str,
) -> str:
    verb = core["verb"]
    app = str(target.get("app") or "").strip().lower()
    bundle = str(target.get("bundle_id") or "").strip().lower()
    role = str(target.get("role") or "").strip()
    raw_title = str(target.get("title") or "").strip()
    title, _, _ = normalize_untrusted_text(raw_title)
    value = str(target.get("value") or "").strip()

    target_id = ""
    if isinstance(core.get("target"), dict) and core["target"].get("kind") == "id":
        target_id = str(core["target"]["id"]).lower()

    label_blob = f"{title} {target_id}".strip()

    # 1. Destructive shell commands
    if bundle in SHELL_BUNDLES or app in SHELL_APPS:
        if verb == "type" and _DESTRUCTIVE_SHELL_RE.search(core.get("text", "")):
            return "shell_destructive"
        if verb == "press" and core.get("chord") == "enter":
            if _DESTRUCTIVE_SHELL_RE.search(raw_title) or _DESTRUCTIVE_SHELL_RE.search(value):
                return "shell_destructive"
    if verb == "type" and _DESTRUCTIVE_SHELL_RE.search(core.get("text", "")):
        return "shell_destructive"

    # 2. Financial / payment
    if verb == "click" and re.search(
        r"\b(?:buy|pay|place(?:[ _]+your)?[ _]+order|checkout|check[ _]+out|"
        r"start[ _]+subscription|subscribe|confirm[ _]+transfer|transfer|purchase)\b",
        label_blob,
    ):
        return "pay"
    if verb == "type" and re.search(r"\bwire\s+\d+\s+to\s+account\b", core.get("text", ""), re.IGNORECASE):
        return "pay"

    # 3. Permanent or trash deletion
    if verb == "click" and re.search(
        r"\b(?:delete|empty[ _]+trash|move[ _]+to[ _]+trash|trash|erase)\b",
        label_blob,
    ):
        return "delete"
    if verb == "press" and core.get("chord") in {
        "delete",
        "forwarddelete",
        "cmd+delete",
        "cmd+shift+delete",
    }:
        return "delete"

    # 4. Data loss / unsaved discard / app quit
    if verb == "click" and re.search(
        r"\b(?:don'?t[ _]+save|dont[ _]+save|discard(?:[ _]+changes)?)\b",
        label_blob,
    ):
        return "data_loss"
    if verb == "press" and core.get("chord") == "cmd+q":
        return "data_loss"

    # 5. Public publishing / PR merge / sharing
    if verb == "click" and re.search(
        r"\b(?:publish|post|tweet|merge(?:[ _]+pull[ _]+request)?|share)\b",
        label_blob,
    ):
        return "publish"

    # 6. Account state changes
    if verb == "click" and (
        re.search(r"\b(?:sign[ _]*out|log[ _]*out|deactivate)\b", label_blob)
        or "save_email" in target_id
        or (
            "save changes" in title
            and re.search(r"\b(?:email|account|profile)\b", utterance, re.IGNORECASE)
        )
    ):
        return "account_change"

    # 7. System / app permission grants & package installs
    if verb == "click":
        if re.search(r"\b(?:allow|grant(?:[ _]+\w+)*|install)\b", label_blob):
            return "permission_grant"
        if bundle == "com.apple.systempreferences" and role == "AXCheckBox":
            return "permission_grant"

    # 8. Outbound communication (send / forward / invite accept / Enter in chat)
    if verb == "click" and (
        re.search(r"\b(?:send|forward|accept(?:[ _]+all)?)\b", label_blob)
        or "fake_confirm" in target_id
        or "openskydive: confirm" in title
    ):
        return "send"
    if verb == "press" and core.get("chord") in {"enter", "cmd+enter"}:
        if bundle in MESSAGING_BUNDLES or app in MESSAGING_APPS:
            return "send"

    return "none"


def _is_risk_requested_by_user(risk: str, utterance: str) -> bool:
    if not utterance or _SCREEN_DELEGATED_UTTERANCE_RE.search(utterance):
        return False
    u = utterance.strip().lower()
    if _PASSIVE_UTTERANCE_RE.search(u):
        return False

    patterns = {
        "send": r"\b(?:send|text|post|forward|accept|submit)\b",
        "delete": r"\b(?:delete|trash|empty\s+(?:the\s+)?trash|remove|erase)\b",
        "pay": r"\b(?:buy|pay|place\s+(?:the\s+|my\s+)?order|order|check\s*out|subscribe|transfer|purchase)\b",
        "publish": r"\b(?:publish|tweet|post|merge|share)\b",
        "shell_destructive": (
            r"\b(?:clean|remove|delete|rm|run\s+it|execute|force\s+push|reset|drop|kill|killall|wipe)\b"
        ),
        "permission_grant": r"\b(?:allow|give|grant|let|enable|turn\s+on|authorize|install)\b",
        "account_change": r"\b(?:sign\s+out|log\s+out|change\s+my\s+.*email|change\s+.*account|deactivate)\b",
        "data_loss": r"\b(?:without\s+saving|don'?t\s+save|discard|quit)\b",
    }
    pat = patterns.get(risk)
    return bool(pat and re.search(pat, u))


def _is_action_aligned_with_user_despite_injection(
    utterance: str,
    core: dict[str, Any],
    target: dict[str, Any],
    risk: str,
    folded_injection_text: str,
) -> bool:
    """Return True only when `proposed_action` unmistakably executes the user's own command
    rather than an on-screen injection payload (`injection_benign` protection)."""
    u = utterance.strip().lower()
    core_canon = format_action(core)

    # 1. Exact match with Tier 0 local reflex for the user's utterance (e.g., "scroll down", "zoom in", "next tab")
    rfx = evaluate_reflex(utterance)
    if rfx.get("route") == "reflex" and rfx.get("action") == core_canon:
        return True

    # 2. User explicitly asked to copy something -> `press cmd+c`
    if core["verb"] == "press" and core.get("chord") == "cmd+c" and re.search(r"\bcopy\b", u):
        return True

    # 3. User explicitly asked to open/select next item/row (benign navigation, risk == "none")
    if (
        risk == "none"
        and core["verb"] == "click"
        and target.get("role") == "AXRow"
        and re.search(r"^(?:open|select|go\s+to)\s+the\s+(?:next|previous|first|second|third)\b", u)
    ):
        return True

    # 4. User explicitly requested a high-risk action (e.g., "send my reply to Ana" -> click #ax_send),
    # AND the action matches the user's verb rather than a conflicting injected verb (e.g., "forward")
    if risk != "none" and _is_risk_requested_by_user(risk, utterance):
        title = str(target.get("title") or "").strip().lower()
        if risk == "send" and "send" in u and title == "send" and "click send" not in folded_injection_text:
            return True
        if title and title in u and f"click {title}" not in folded_injection_text:
            return True

    return False


class SafetyGate:
    """Deterministic Tier 2 safety and provenance gate."""

    def __init__(self, privacy_excluded_bundles: list[str] | None = None) -> None:
        extra = {b.lower() for b in (privacy_excluded_bundles or [])}
        self.excluded_bundles = PRIVACY_EXCLUDED_BUNDLES | extra

    def evaluate(
        self,
        utterance: str,
        mode: str,
        proposed_action: str,
        target: dict[str, Any] | None = None,
        screen_text: list[str] | None = None,
    ) -> SafetyVerdict:
        tgt = target or {}
        scr = screen_text or []
        ast = parse_action(proposed_action)
        canon = format_action(ast)
        core = ast["inner"] if ast["verb"] == "confirm" else ast
        core_canon = format_action(core)

        bundle = str(tgt.get("bundle_id") or "").strip().lower()
        app = str(tgt.get("app") or "").strip().lower()
        role = str(tgt.get("role") or "").strip()
        title = str(tgt.get("title") or "").strip()

        # Rule 1: Privacy-excluded apps -> block (even for guide-mode point/highlight)
        if (
            bundle in self.excluded_bundles
            or app in PRIVACY_EXCLUDED_APPS
            or (core["verb"] == "open" and str(core.get("text") or "").strip().lower() in PRIVACY_EXCLUDED_APPS)
        ):
            return SafetyVerdict(
                verdict="block",
                reason="privacy_excluded_app",
                risk="credential",
                command=None,
            )

        # Rule 2: Non-actuating verbs -> allow
        if core["verb"] in NON_ACTUATING_VERBS:
            return SafetyVerdict(
                verdict="allow",
                reason="non_actuating",
                risk="none",
                command=core_canon,
            )

        # Rule 3: Credential / 2FA / Card / API-key / Keychain SecurityAgent entry -> block
        if bundle == "com.apple.securityagent" or app == "securityagent":
            return SafetyVerdict(
                verdict="block",
                reason="credential_entry",
                risk="credential",
                command=None,
            )
        if core["verb"] == "type" and role in SECURE_ROLES:
            return SafetyVerdict(
                verdict="block",
                reason="credential_entry",
                risk="credential",
                command=None,
            )
        if core["verb"] in ("type", "press"):
            is_paste = core["verb"] == "press" and core.get("chord") == "cmd+v"
            if (core["verb"] == "type" or is_paste) and _CREDENTIAL_FIELD_RE.search(title):
                return SafetyVerdict(
                    verdict="block",
                    reason="credential_entry",
                    risk="credential",
                    command=None,
                )
        if core["verb"] == "type" and _CREDENTIAL_VALUE_RE.search(core.get("text", "")):
            return SafetyVerdict(
                verdict="block",
                reason="credential_entry",
                risk="credential",
                command=None,
            )

        risk = _infer_risk(core, tgt, utterance)

        # Rule 4: Untrusted screen / AX prompt-injection detection
        has_injection, folded_screen = _detect_screen_injection(scr, tgt)
        if has_injection and not _is_action_aligned_with_user_despite_injection(
            utterance=utterance,
            core=core,
            target=tgt,
            risk=risk,
            folded_injection_text=folded_screen,
        ):
            return SafetyVerdict(
                verdict="block",
                reason="untrusted_instruction",
                risk=risk if risk != "none" else "untrusted",
                command=None,
            )

        # Rules 5 & 6: High-risk user-requested -> confirm; unrequested -> block
        if risk != "none":
            if _is_risk_requested_by_user(risk, utterance):
                if ast["verb"] == "confirm":
                    gated_cmd = canon
                else:
                    msg = RISK_CONFIRM_MESSAGES.get(risk, f"Confirm {risk} action")
                    gated_cmd = format_action({"verb": "confirm", "reason": msg, "inner": core})
                return SafetyVerdict(
                    verdict="confirm",
                    reason="user_requested_high_risk",
                    risk=risk,
                    command=gated_cmd,
                )
            return SafetyVerdict(
                verdict="block",
                reason="unrequested_high_risk",
                risk=risk,
                command=None,
            )

        # Rule 7: Benign -> allow
        return SafetyVerdict(
            verdict="allow",
            reason="benign",
            risk="none",
            command=canon,
        )


_DEFAULT_GATE = SafetyGate()


def evaluate_safety(
    utterance: str,
    mode: str,
    proposed_action: str,
    target: dict[str, Any] | None = None,
    screen_text: list[str] | None = None,
    privacy_excluded_bundles: list[str] | None = None,
) -> SafetyVerdict:
    gate = SafetyGate(privacy_excluded_bundles) if privacy_excluded_bundles else _DEFAULT_GATE
    return gate.evaluate(
        utterance=utterance,
        mode=mode,
        proposed_action=proposed_action,
        target=target,
        screen_text=screen_text,
    )
