"""OpenSkydive core runtime package."""

from __future__ import annotations

__version__ = "0.1.0"

from .config import Config, OpenSkydiveConfig, load_config, save_config
from .grammar import (
    GrammarError,
    IncrementalLineParser,
    ModeDecision,
    ModeViolationError,
    canonical,
    canonical_or_none,
    check_mode_permission,
    enforce_mode,
    format_action,
    normalize_chord,
    parse_action,
)
from .grounding import (
    DeltaResult,
    FrameDeltaGate,
    RGBAImage,
    compute_dhash,
    ground_scenario,
    hamming_distance,
    render_som_overlay,
)
from .reflex import evaluate_reflex
from .safety import SafetyGate, SafetyVerdict, evaluate_safety
from .telemetry import TelemetryLogger, TelemetryRecord, TrialTimer

__all__ = [
    "__version__",
    "Config",
    "OpenSkydiveConfig",
    "load_config",
    "save_config",
    "GrammarError",
    "IncrementalLineParser",
    "ModeDecision",
    "ModeViolationError",
    "canonical",
    "canonical_or_none",
    "check_mode_permission",
    "enforce_mode",
    "format_action",
    "normalize_chord",
    "parse_action",
    "DeltaResult",
    "FrameDeltaGate",
    "RGBAImage",
    "compute_dhash",
    "ground_scenario",
    "hamming_distance",
    "render_som_overlay",
    "evaluate_reflex",
    "SafetyGate",
    "SafetyVerdict",
    "evaluate_safety",
    "TelemetryLogger",
    "TelemetryRecord",
    "TrialTimer",
]
