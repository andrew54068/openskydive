"""Configuration loader and saver for OpenSkydive.

Respects `OPENSKYDIVE_CONFIG` for isolated test runs and defaults to
`~/.config/openskydive/config.json`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_MODES = ("dry_run", "guide", "background", "drive")
VALID_SYNERGY_MODES = ("tiered_arbiter", "speculative_race")

DEFAULT_FALLBACK_LANES = [
    "agy:gemini-4-carbon-low",
    "claude:sonnet",
    "codex:default",
]

DEFAULT_PRIVACY_EXCLUDED_BUNDLES = [
    "com.1password.1password",
    "com.agilebits.onepassword7",
    "com.apple.keychainaccess",
    "com.apple.Passwords",
    "com.bitwarden.desktop",
    "com.lastpass.LastPass",
]


def default_config_path() -> Path:
    override = os.environ.get("OPENSKYDIVE_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "openskydive" / "config.json"


@dataclass
class OpenSkydiveConfig:
    mode: str = "background"
    drive_enabled: bool = False
    synergy_mode: str = "speculative_race"
    primary_lane: str = "agy:gemini-4-hydrogen-low"
    arbiter_lane: str = "agy:claude-sonnet-5-5-low"
    fallback_lanes: list[str] = field(default_factory=lambda: list(DEFAULT_FALLBACK_LANES))
    local_tts: bool = False
    tts_voice: str = "Samantha"
    vad_pause_ms: int = 240
    speculative_stt_ms: int = 100
    privacy_excluded_bundles: list[str] = field(
        default_factory=lambda: list(DEFAULT_PRIVACY_EXCLUDED_BUNDLES)
    )
    confirm_high_risk: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if self.mode not in VALID_MODES:
            raise ValueError(f"Invalid mode {self.mode!r}; expected one of {VALID_MODES}")
        if self.synergy_mode not in VALID_SYNERGY_MODES:
            raise ValueError(
                f"Invalid synergy_mode {self.synergy_mode!r}; expected one of {VALID_SYNERGY_MODES}"
            )
        if not isinstance(self.drive_enabled, bool):
            raise ValueError("drive_enabled must be a bool")
        if not isinstance(self.local_tts, bool):
            raise ValueError("local_tts must be a bool")
        if not isinstance(self.confirm_high_risk, bool):
            raise ValueError("confirm_high_risk must be a bool")
        if not isinstance(self.vad_pause_ms, int) or self.vad_pause_ms <= 0:
            raise ValueError("vad_pause_ms must be a positive integer")
        if not isinstance(self.speculative_stt_ms, int) or self.speculative_stt_ms <= 0:
            raise ValueError("speculative_stt_ms must be a positive integer")
        if not isinstance(self.fallback_lanes, list) or not all(
            isinstance(x, str) for x in self.fallback_lanes
        ):
            raise ValueError("fallback_lanes must be a list of strings")
        if not isinstance(self.privacy_excluded_bundles, list) or not all(
            isinstance(x, str) for x in self.privacy_excluded_bundles
        ):
            raise ValueError("privacy_excluded_bundles must be a list of strings")

    @property
    def effective_mode(self) -> str:
        """If `mode == 'drive'` while `drive_enabled` is False, clamp to `'background'`."""
        if self.mode == "drive" and not self.drive_enabled:
            return "background"
        return self.mode

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "OpenSkydiveConfig":
        if not isinstance(raw, dict):
            raise ValueError("Config payload must be a JSON object")
        known = {f.name for f in dataclasses.fields(cls)}
        filtered = {k: v for k, v in raw.items() if k in known}
        if filtered.get("synergy_mode") == "duet_race":
            filtered["synergy_mode"] = "speculative_race"
        elif filtered.get("synergy_mode") in ("arbiter", "hydrogen_claude_arbiter"):
            filtered["synergy_mode"] = "tiered_arbiter"
        if "fallback_lanes" in filtered and isinstance(filtered["fallback_lanes"], tuple):
            filtered["fallback_lanes"] = list(filtered["fallback_lanes"])
        if "privacy_excluded_bundles" in filtered and isinstance(
            filtered["privacy_excluded_bundles"], tuple
        ):
            filtered["privacy_excluded_bundles"] = list(filtered["privacy_excluded_bundles"])
        return cls(**filtered)

    def save(self, path: str | Path | None = None) -> Path:
        return save_config(self, path=path)


Config = OpenSkydiveConfig


def load_config(path: str | Path | None = None) -> OpenSkydiveConfig:
    target = Path(path).expanduser() if path is not None else default_config_path()
    if not target.exists():
        return OpenSkydiveConfig()
    data = json.loads(target.read_text(encoding="utf-8"))
    return OpenSkydiveConfig.from_dict(data)


def save_config(config: OpenSkydiveConfig, path: str | Path | None = None) -> Path:
    config.validate()
    target = Path(path).expanduser() if path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(target.parent))
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target
