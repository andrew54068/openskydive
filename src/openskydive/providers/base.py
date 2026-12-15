"""Shared base transport, error hierarchy, and turn result types for warm subscription IPC workers."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .env_guard import ensure_isolated_workdir, sanitized_worker_env, verify_trusted_executable


class ProviderError(RuntimeError):
    """Base error for OpenSkydive subscription IPC providers."""


class SubscriptionAuthError(ProviderError):
    """Raised when a CLI session lacks subscription login or reports paid API-key auth."""


class LockdownViolationError(ProviderError):
    """Raised when built-in tools, MCP tools, or sandbox lockdown fail closed."""


class UnauthorizedToolAttemptError(LockdownViolationError):
    """Raised when a model attempts an unauthorized tool call or shell execution."""


class TurnCancelledError(ProviderError):
    """Raised when a turn is cancelled mid-flight via barge-in, takeover, or preemption."""


@dataclass
class TurnResult:
    provider: str
    model: str
    lines: list[str]
    raw_text: str = ""
    cancelled: bool = False
    superseded: bool = False
    frame_id: str | None = None
    superseded_by_frame_id: str | None = None
    stop_reason: str | None = None
    ttfa_ms: float = 0.0
    total_ms: float = 0.0
    permission_denials: list[dict[str, Any]] = field(default_factory=list)
    malformed_lines: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


def is_mock_command(command: list[str]) -> bool:
    return any("mock_" in Path(part).name or part.endswith(".py") for part in command)


def validate_command_executables(command: list[str]) -> list[str]:
    """Verify binary trust before launching a subprocess."""
    if not command:
        raise ValueError("Empty command argv")
    out = list(command)
    exe = out[0]
    # Standard python interpreter running a mock script in isolated mode
    if Path(exe).name.startswith("python"):
        resolved_py = verify_trusted_executable(exe)
        out[0] = str(resolved_py)
        for idx, arg in enumerate(out[1:], start=1):
            if arg.endswith(".py"):
                script_path = Path(arg).resolve(strict=True)
                verify_trusted_executable(script_path, require_executable_bit=False)
                out[idx] = str(script_path)
                break
        return out

    resolved_bin = verify_trusted_executable(exe)
    out[0] = str(resolved_bin)
    return out


class WarmProcessTransport:
    """Persistent line-oriented JSON/NDJSON stdio transport with thread-safe writes and clean teardown."""

    def __init__(
        self,
        argv: list[str],
        *,
        extra_env: dict[str, str] | None = None,
        workdir: str | Path = "/tmp/openskydive-workdir",
        verify_trust: bool = True,
    ) -> None:
        checked_argv = validate_command_executables(argv) if verify_trust else list(argv)
        self.argv = checked_argv
        self.env = sanitized_worker_env(extra=extra_env)
        self.workdir = ensure_isolated_workdir(workdir)
        self._write_lock = threading.Lock()
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self.malformed_lines: list[str] = []
        self._stderr_lines: list[str] = []

        self.proc = subprocess.Popen(
            self.argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=self.env,
            cwd=str(self.workdir),
        )
        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for raw in self.proc.stdout:
                self._queue.put(raw.rstrip("\r\n"))
        except ValueError:
            pass
        finally:
            self._queue.put(None)

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        try:
            for raw in self.proc.stderr:
                if len(self._stderr_lines) < 200:
                    self._stderr_lines.append(raw.rstrip("\r\n"))
        except ValueError:
            pass

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def stderr_text(self) -> str:
        return "\n".join(self._stderr_lines)

    def send_json(self, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        self.send_raw(raw)

    def send_raw(self, line: str) -> None:
        with self._write_lock:
            if self.proc.stdin is None or self.proc.stdin.closed:
                raise ProviderError("Worker stdin is closed")
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except BrokenPipeError as exc:
                raise ProviderError(
                    f"Worker pipe broken (exit={self.proc.poll()}): {self.stderr_text()}"
                ) from exc

    def next_json(self, timeout: float = 15.0) -> dict[str, Any] | None:
        """Return next JSON dictionary from stdout, skipping malformed lines, or None on EOF."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for worker response after {timeout}s; stderr: {self.stderr_text()}"
                )
            try:
                raw = self._queue.get(timeout=min(0.05, remaining))
            except queue.Empty:
                continue
            if raw is None:
                self._queue.put(None)
                return None
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                self.malformed_lines.append(raw)
                continue
            if not isinstance(parsed, dict):
                self.malformed_lines.append(raw)
                continue
            return parsed

    def close(self, timeout: float = 3.0) -> int:
        with self._write_lock:
            if self.proc.stdin and not self.proc.stdin.closed:
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass
        try:
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                rc = self.proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                rc = self.proc.wait()
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass
        return rc

    def __enter__(self) -> "WarmProcessTransport":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def mock_python_cmd(script_path: str | Path) -> list[str]:
    return [sys.executable, "-I", str(Path(script_path).resolve())]
