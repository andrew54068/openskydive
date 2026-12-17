"""Environment sanitization, executable trust verification, and subscription quota governance."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

STRIPPED_API_KEYS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "AI_GATEWAY_API_KEY",
    "CODEX_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENSKY_CUSTOM_API_KEY",
)

TRUSTED_BIN_DIRS: tuple[Path, ...] = (
    Path.home() / ".local" / "bin",
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path("/usr/bin"),
    Path("/bin"),
)


class UntrustedExecutableError(PermissionError):
    """Raised when a target binary fails ownership or permission checks."""


FORBIDDEN_ENV_EXACT: frozenset[str] = frozenset(
    {
        *STRIPPED_API_KEYS,
        "OPENAI_BASE_URL",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
    }
)

WORKER_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "LANG",
        "TERM",
        "PATH",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "all_proxy",
        "__CF_USER_TEXT_ENCODING",
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
        "PYTHONPATH",
        "PYTHONDONTWRITEBYTECODE",
        "OPENSKYDIVE_CONFIG",
        "OPENSKYDIVE_FIXTURE_MODE",
        "OPENSKYDIVE_MOCK_FLAGS",
        "SYSTEMROOT",
        "WINDIR",
    }
)


def _is_forbidden_secret_var(name: str) -> bool:
    up = name.upper()
    return (
        name in FORBIDDEN_ENV_EXACT
        or up in FORBIDDEN_ENV_EXACT
        or up.endswith("_API_KEY")
        or up.endswith("_TOKEN")
        or up.endswith("_SECRET")
    )


def detect_paid_api_keys(env: dict[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    return [k for k in STRIPPED_API_KEYS if source.get(k)]


def paid_api_env_present(env: dict[str, str] | None = None) -> bool:
    return bool(detect_paid_api_keys(env))


def sanitized_worker_env(
    base_env: dict[str, str] | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a strict allowlist subprocess environment with zero API keys, tokens, or secrets."""
    raw_src = os.environ if base_env is None else base_env
    src: dict[str, str] = {
        k: v
        for k, v in raw_src.items()
        if (k in WORKER_ENV_ALLOWLIST or k.startswith("LC_")) and not _is_forbidden_secret_var(k)
    }
    if extra:
        for k, v in extra.items():
            if _is_forbidden_secret_var(k):
                raise ValueError(f"Refusing to inject stripped paid API key or secret variable {k!r}")
            src[k] = v
    # Sanitize PATH so relative entries like '.' or empty segments are removed
    raw_path = raw_src.get("PATH", "") if "PATH" not in (extra or {}) else src.get("PATH", "")
    safe_parts = [p for p in raw_path.split(os.pathsep) if p.startswith("/")]
    if not safe_parts:
        safe_parts = [str(d) for d in TRUSTED_BIN_DIRS]
    src["PATH"] = os.pathsep.join(safe_parts)
    return src


def ensure_isolated_workdir(path: str | Path = "/tmp/openskydive-workdir") -> Path:
    """Create and return an isolated `0700` empty scratch directory for subscription worker processes."""
    workdir = Path(path)
    workdir.mkdir(parents=True, exist_ok=True)
    os.chmod(workdir, 0o700)
    return workdir


def verify_trusted_executable(
    path: str | Path,
    *,
    require_executable_bit: bool = True,
    trusted_dirs: tuple[Path, ...] = TRUSTED_BIN_DIRS,
) -> Path:
    """Resolve and verify that `path` is owned by root or current uid and is not world-writable."""
    raw = str(path).strip()
    if not raw:
        raise UntrustedExecutableError("Empty executable path")

    candidate: Path | None = None
    p = Path(raw)
    if "/" in raw:
        if not p.is_absolute():
            raise UntrustedExecutableError(f"Relative executable path is forbidden: {raw!r}")
        candidate = p
    else:
        for d in trusted_dirs:
            probe = d / raw
            if probe.exists():
                candidate = probe
                break
        if candidate is None:
            raise UntrustedExecutableError(
                f"Executable {raw!r} not found in trusted directories {[str(d) for d in trusted_dirs]}"
            )

    if not candidate.exists():
        raise UntrustedExecutableError(f"Executable does not exist: {candidate}")

    resolved = candidate.resolve(strict=True)
    st = os.stat(resolved)
    if not stat.S_ISREG(st.st_mode):
        raise UntrustedExecutableError(f"Not a regular file: {resolved}")

    allowed_uids = {0, os.getuid()}
    if st.st_uid not in allowed_uids:
        raise UntrustedExecutableError(
            f"Untrusted file owner uid={st.st_uid} on {resolved} (expected 0 or {os.getuid()})"
        )
    if st.st_mode & stat.S_IWOTH:
        raise UntrustedExecutableError(f"Executable is world-writable: {resolved}")
    if require_executable_bit and not os.access(resolved, os.X_OK):
        raise UntrustedExecutableError(f"File is not executable: {resolved}")

    parent = resolved.parent
    pst = os.stat(parent)
    if pst.st_uid not in allowed_uids:
        raise UntrustedExecutableError(
            f"Untrusted parent directory owner uid={pst.st_uid} on {parent}"
        )
    # Reject world-writable parent directories unless protected by the sticky bit (e.g. /tmp in isolated tests)
    if (pst.st_mode & stat.S_IWOTH) and not (pst.st_mode & stat.S_ISVTX):
        raise UntrustedExecutableError(f"Parent directory is world-writable without sticky bit: {parent}")

    return resolved


@dataclass(frozen=True)
class QuotaSnapshot:
    claude_gpt_5h_remaining_pct: float | None
    gemini_5h_remaining_pct: float | None
    raw_source: str = ""

    def claude_burst_allowed(self, min_remaining_pct: float = 10.0) -> bool:
        if self.claude_gpt_5h_remaining_pct is None:
            return True
        return self.claude_gpt_5h_remaining_pct >= min_remaining_pct


def parse_agy_usage(output: str) -> QuotaSnapshot:
    """Parse `agy usage` CLI text or JSON output for 5-hour remaining model pool quotas."""
    text = (output or "").strip()
    if not text:
        return QuotaSnapshot(None, None, "")

    # Support JSON output if `agy usage --json` is passed
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            pools = obj.get("pools") or obj
            c_rem = None
            g_rem = None
            if isinstance(pools, dict):
                for k, v in pools.items():
                    kl = k.lower()
                    val = v.get("remaining_5h_pct", v.get("remaining_pct")) if isinstance(v, dict) else v
                    if isinstance(val, (int, float)):
                        if "claude" in kl:
                            c_rem = float(val)
                        elif "gemini" in kl:
                            g_rem = float(val)
            return QuotaSnapshot(c_rem, g_rem, text)
        except json.JSONDecodeError:
            pass

    def _extract_pool_pct(header_pattern: str, other_pattern: str) -> float | None:
        lines = text.splitlines()
        five_h_re = re.compile(r"\b(?:5|five)\s*[- ]?\s*h(?:our)?s?\b", re.IGNORECASE)
        # First pass: direct single-line tabular format (`Claude and GPT models\tFive Hour Limit Remaining\t13%`)
        for line in lines:
            if re.search(header_pattern, line, re.IGNORECASE) and five_h_re.search(line):
                m_used = re.search(r"(\d+(?:\.\d+)?)\s*%\s*used\b", line, re.IGNORECASE)
                if m_used:
                    return max(0.0, round(100.0 - float(m_used.group(1)), 2))
                m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", line)
                if m_pct:
                    return float(m_pct.group(1))
        # Second pass: multi-line section format
        for idx, line in enumerate(lines):
            if re.search(header_pattern, line, re.IGNORECASE):
                window = [line]
                for nxt in lines[idx + 1 : idx + 6]:
                    if re.search(other_pattern, nxt, re.IGNORECASE):
                        break
                    window.append(nxt)
                blob = " | ".join(window)
                five_h = next((w for w in window if five_h_re.search(w)), blob)
                m_rem = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:remaining|left)\b", five_h, re.IGNORECASE)
                if m_rem:
                    return float(m_rem.group(1))
                m_rem_rev = re.search(r"(?:remaining|left)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%", five_h, re.IGNORECASE)
                if m_rem_rev:
                    return float(m_rem_rev.group(1))
                m_used = re.search(r"(\d+(?:\.\d+)?)\s*%\s*used\b", five_h, re.IGNORECASE)
                if m_used:
                    return max(0.0, round(100.0 - float(m_used.group(1)), 2))
                m_any = re.search(r"(\d+(?:\.\d+)?)\s*%", five_h)
                if m_any:
                    return float(m_any.group(1))
        return None

    claude_re = r"Claude\s+(?:and|&)\s+GPT\s+models"
    gemini_re = r"Gemini\s+Models"
    claude_pct = _extract_pool_pct(claude_re, gemini_re)
    gemini_pct = _extract_pool_pct(gemini_re, claude_re)
    return QuotaSnapshot(
        claude_gpt_5h_remaining_pct=claude_pct,
        gemini_5h_remaining_pct=gemini_pct,
        raw_source=text,
    )


class QuotaGovernor:
    """Paces cross-family `agy` Claude 5.5 arbiter/race bursts when 5h quota drops below 10%."""

    def __init__(
        self,
        min_claude_5h_pct: float = 10.0,
        cache_ttl_s: float = 60.0,
        usage_fetcher: Callable[[], str] | None = None,
    ) -> None:
        self.min_claude_5h_pct = float(min_claude_5h_pct)
        self.cache_ttl_s = float(cache_ttl_s)
        self._usage_fetcher = usage_fetcher
        self._snapshot: QuotaSnapshot | None = None
        self._fetched_at: float = 0.0

    def update_from_usage_text(self, usage_output: str) -> QuotaSnapshot:
        self._snapshot = parse_agy_usage(usage_output)
        self._fetched_at = time.monotonic()
        return self._snapshot

    def snapshot(self) -> QuotaSnapshot:
        now = time.monotonic()
        if (
            self._snapshot is None or (now - self._fetched_at) > self.cache_ttl_s
        ) and self._usage_fetcher is not None:
            try:
                raw = self._usage_fetcher()
                self._snapshot = parse_agy_usage(raw)
            except Exception:
                if self._snapshot is None:
                    self._snapshot = QuotaSnapshot(None, None, "")
            self._fetched_at = now
        return self._snapshot or QuotaSnapshot(None, None, "")

    def allow_agy_claude(self) -> bool:
        return self.snapshot().claude_burst_allowed(self.min_claude_5h_pct)

    def select_lane(
        self,
        preferred_lane: str,
        gemini_fallback: str = "agy:gemini-4-carbon-low",
    ) -> str:
        low = preferred_lane.lower()
        if low.startswith("agy:") and "claude" in low and not self.allow_agy_claude():
            return gemini_fallback
        return preferred_lane
