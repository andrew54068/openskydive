"""Regression tests for benchmarks/run_phase2_arenas.py subprocess plumbing (no live agy calls).

A fake `agy` on PATH writes a large stderr burst before each stdout reply. With an unread
stderr PIPE the child blocks once the pipe buffer (~64 KB) fills and `ask()` / `_rpc()` hang
forever in `stdout.readline()` (issue #6).
"""

from __future__ import annotations

import os
import pathlib
import stat
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_phase2_arenas as arenas  # noqa: E402

FAKE_AGY = """#!/usr/bin/env python3
import json, os, sys
n = int(os.environ.get("FAKE_AGY_STDERR_BYTES", "0"))
acp = len(sys.argv) > 1 and sys.argv[1] == "acp"
for line in sys.stdin:
    msg = json.loads(line)
    if n:
        sys.stderr.write("w" * n)
        sys.stderr.flush()
    if acp:
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": 1}}
    else:
        out = {"event": "result", "result": {"response": "click #1"}}
    sys.stdout.write(json.dumps(out) + "\\n")
    sys.stdout.flush()
"""

STDERR_BURST = 200_000  # well past the ~64 KB pipe buffer on Linux and macOS
TIMEOUT_S = 10.0


def _call_with_timeout(fn):
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # surfaced in the main thread
            box["error"] = exc

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(TIMEOUT_S)
    return th.is_alive(), box


class ChattyStderrTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        bin_dir = pathlib.Path(self._tmp.name)
        fake = bin_dir / "agy"
        fake.write_text(FAKE_AGY)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        arenas.TMP_DIR.mkdir(parents=True, exist_ok=True)
        self.env = arenas.clean_env()
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env.get('PATH', '')}"
        self.env["FAKE_AGY_STDERR_BYTES"] = str(STDERR_BURST)
        self.procs = []

    def tearDown(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()
        self._tmp.cleanup()

    def test_stream_json_ask_survives_large_stderr(self) -> None:
        client = arenas.WarmAgyStreamClient("fake-model", self.env)
        self.procs.append(client.proc)
        for _ in range(3):
            hung, box = _call_with_timeout(lambda: client.ask("click #1"))
            self.assertFalse(hung, "ask() hung: agy stderr pipe filled and was never drained")
            self.assertNotIn("error", box)
            self.assertEqual(box["value"][0], "click #1")

    def test_acp_rpc_survives_large_stderr(self) -> None:
        hung, box = _call_with_timeout(lambda: arenas.WarmAgyACPClient(self.env))
        if "value" in box:
            self.procs.append(box["value"].proc)
        self.assertFalse(hung, "ACP initialize hung: agy stderr pipe filled and was never drained")
        self.assertNotIn("error", box)
        client = box["value"]
        for _ in range(3):
            hung, box = _call_with_timeout(lambda: client._rpc("ping", {}))
            self.assertFalse(hung, "_rpc() hung: agy stderr pipe filled and was never drained")
            self.assertNotIn("error", box)
            self.assertEqual(box["value"][0].get("result"), {"protocolVersion": 1})


if __name__ == "__main__":
    unittest.main()
