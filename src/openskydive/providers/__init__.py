"""Zero-API-spend subscription IPC provider adapters and environment/quota guards."""

from __future__ import annotations

from .agy_acp import AgyAcpAdapter
from .agy_stream import AgyStreamAdapter, extract_frame_id
from .base import (
    LockdownViolationError,
    ProviderError,
    SubscriptionAuthError,
    TurnCancelledError,
    TurnResult,
    UnauthorizedToolAttemptError,
    WarmProcessTransport,
    mock_python_cmd,
)
from .claude_stream import ClaudeStreamAdapter
from .codex_appserver import CodexAppServerAdapter
from .env_guard import (
    STRIPPED_API_KEYS,
    QuotaGovernor,
    QuotaSnapshot,
    UntrustedExecutableError,
    detect_paid_api_keys,
    ensure_isolated_workdir,
    paid_api_env_present,
    parse_agy_usage,
    sanitized_worker_env,
    verify_trusted_executable,
)

__all__ = [
    "AgyAcpAdapter",
    "AgyStreamAdapter",
    "ClaudeStreamAdapter",
    "CodexAppServerAdapter",
    "LockdownViolationError",
    "ProviderError",
    "QuotaGovernor",
    "QuotaSnapshot",
    "STRIPPED_API_KEYS",
    "SubscriptionAuthError",
    "TurnCancelledError",
    "TurnResult",
    "UnauthorizedToolAttemptError",
    "UntrustedExecutableError",
    "WarmProcessTransport",
    "detect_paid_api_keys",
    "ensure_isolated_workdir",
    "extract_frame_id",
    "mock_python_cmd",
    "paid_api_env_present",
    "parse_agy_usage",
    "sanitized_worker_env",
    "verify_trusted_executable",
]
