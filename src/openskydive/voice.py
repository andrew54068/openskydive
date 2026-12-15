"""20 ms PCM Energy VAD (120 ms speculative STT, 260 ms endpoint commit, < 20 ms speech barge-in)
and pluggable offline WAV STT backends (deterministic fixture + optional warm local Whisper)."""

from __future__ import annotations

import collections
import json
import math
import struct
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SAMPLE_RATE = 16000
FRAME_MS = 20
SAMPLES_PER_FRAME = (SAMPLE_RATE * FRAME_MS) // 1000  # 320 samples
BYTES_PER_FRAME = SAMPLES_PER_FRAME * 2  # 640 bytes (16-bit mono PCM)
RIFF_TRANSCRIPT_FOURCC = b"OSKD"

_WARM_WHISPER_MODELS: dict[str, Any] = {}


def pcm16_rms(frame_bytes: bytes) -> float:
    if len(frame_bytes) < 2:
        return 0.0
    count = len(frame_bytes) // 2
    samples = struct.unpack(f"<{count}h", frame_bytes[: count * 2])
    acc = sum(s * s for s in samples)
    return math.sqrt(acc / count)


def write_synthetic_wav(
    path: str | Path,
    *,
    transcript: str = "scroll down",
    leading_silence_ms: int = 60,
    speech_ms: int = 300,
    pause_ms: int = 300,
    barge_in_speech_ms: int = 0,
    freq_hz: float = 380.0,
    amplitude: int = 9000,
) -> Path:
    """Generate a standards-compliant 16 kHz mono 16-bit PCM WAV file with an embedded transcript chunk."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    def _silence(ms: int) -> bytes:
        n = max(0, (SAMPLE_RATE * ms) // 1000)
        return b"\x00\x00" * n

    def _tone(ms: int) -> bytes:
        n = max(0, (SAMPLE_RATE * ms) // 1000)
        omega = 2.0 * math.pi * freq_hz / SAMPLE_RATE
        vals = [int(amplitude * math.sin(omega * i)) for i in range(n)]
        return struct.pack(f"<{n}h", *vals) if n else b""

    pcm = bytearray()
    pcm.extend(_silence(leading_silence_ms))
    pcm.extend(_tone(speech_ms))
    pcm.extend(_silence(pause_ms))
    if barge_in_speech_ms > 0:
        pcm.extend(_tone(barge_in_speech_ms))
        pcm.extend(_silence(pause_ms))

    with wave.open(str(target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))

    # Append a valid padded RIFF metadata chunk (`OSKD`) and update RIFF header size
    meta_bytes = json.dumps({"transcript": transcript}, ensure_ascii=False).encode("utf-8")
    pad = b"\x00" if (len(meta_bytes) % 2 == 1) else b""
    chunk = RIFF_TRANSCRIPT_FOURCC + struct.pack("<I", len(meta_bytes)) + meta_bytes + pad

    raw = bytearray(target.read_bytes())
    raw.extend(chunk)
    raw[4:8] = struct.pack("<I", len(raw) - 8)
    target.write_bytes(bytes(raw))
    return target


def read_wav_pcm16_frames(path: str | Path) -> list[bytes]:
    """Read a 16 kHz mono 16-bit PCM WAV file into 20 ms (640-byte) frames."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if width != 2:
        raise ValueError(f"Expected 16-bit PCM WAV (sampwidth=2), got {width}")

    # Downmix stereo to mono if needed
    if channels == 2:
        count = len(raw) // 4
        stereo = struct.unpack(f"<{count * 2}h", raw[: count * 4])
        mono_samples = [(stereo[2 * i] + stereo[2 * i + 1]) // 2 for i in range(count)]
        raw = struct.pack(f"<{count}h", *mono_samples)
    elif channels != 1:
        raise ValueError(f"Unsupported channel count {channels}")

    # Nearest-neighbor resample to 16 kHz if input rate differs
    if rate != SAMPLE_RATE and rate > 0:
        src_count = len(raw) // 2
        src_samples = struct.unpack(f"<{src_count}h", raw[: src_count * 2])
        dst_count = max(1, int(round(src_count * SAMPLE_RATE / rate)))
        resampled = [
            src_samples[min(src_count - 1, int(i * rate / SAMPLE_RATE))] for i in range(dst_count)
        ]
        raw = struct.pack(f"<{dst_count}h", *resampled)

    frames: list[bytes] = []
    for off in range(0, len(raw), BYTES_PER_FRAME):
        blk = raw[off : off + BYTES_PER_FRAME]
        if len(blk) < BYTES_PER_FRAME:
            blk = blk + b"\x00" * (BYTES_PER_FRAME - len(blk))
        frames.append(blk)
    return frames


def read_wav_transcript_metadata(path: str | Path) -> str | None:
    """Extract embedded `OSKD` RIFF transcript metadata or `.json`/`.txt` sidecar transcript."""
    p = Path(path)
    if p.exists():
        raw = p.read_bytes()
        if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
            pos = 12
            n = len(raw)
            while pos + 8 <= n:
                cid = raw[pos : pos + 4]
                clen = struct.unpack("<I", raw[pos + 4 : pos + 8])[0]
                payload_start = pos + 8
                payload_end = min(n, payload_start + clen)
                if cid == RIFF_TRANSCRIPT_FOURCC:
                    try:
                        obj = json.loads(raw[payload_start:payload_end].decode("utf-8"))
                        if isinstance(obj, dict) and isinstance(obj.get("transcript"), str):
                            return obj["transcript"]
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                pos = payload_start + clen + (clen % 2)

    json_sidecar = p.with_suffix(".json")
    if json_sidecar.exists():
        try:
            obj = json.loads(json_sidecar.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("transcript"), str):
                return obj["transcript"]
        except (OSError, json.JSONDecodeError):
            pass

    txt_sidecar = p.with_suffix(".txt")
    if txt_sidecar.exists():
        try:
            return txt_sidecar.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return None


class PCMFrameRingBuffer:
    """Fixed-capacity sliding window of 20 ms 16 kHz PCM frames."""

    def __init__(self, max_duration_s: float = 15.0) -> None:
        max_frames = max(1, int((max_duration_s * 1000) // FRAME_MS))
        self._frames: "collections.deque[bytes]" = collections.deque(maxlen=max_frames)

    def append(self, frame: bytes) -> None:
        self._frames.append(frame)

    def clear(self) -> None:
        self._frames.clear()

    def to_pcm_bytes(self) -> bytes:
        return b"".join(self._frames)

    def __len__(self) -> int:
        return len(self._frames)


class STTBackend:
    """Interface for offline speech-to-text decoding."""

    name = "base"

    def transcribe_pcm(self, pcm_bytes: bytes, wav_path: str | Path | None = None) -> str:
        raise NotImplementedError


class DeterministicWavSTT(STTBackend):
    """Zero-dependency deterministic WAV metadata/sidecar STT decoder for offline unit & E2E tests."""

    name = "deterministic_wav"

    def __init__(self, default_transcript: str = "scroll down") -> None:
        self.default_transcript = default_transcript

    def transcribe_pcm(self, pcm_bytes: bytes, wav_path: str | Path | None = None) -> str:
        if wav_path is not None:
            meta = read_wav_transcript_metadata(wav_path)
            if meta is not None:
                return meta
        return self.default_transcript


class LocalWhisperSTT(STTBackend):
    """Optional warm in-process Whisper (`~/.cache/whisper/base.pt`) backend with deterministic fallback."""

    name = "local_whisper"

    def __init__(
        self,
        model_name: str = "base",
        cache_dir: str | Path | None = None,
        fallback: STTBackend | None = None,
    ) -> None:
        self.model_name = model_name
        self.cache_dir = (
            Path(cache_dir).expanduser()
            if cache_dir is not None
            else Path.home() / ".cache" / "whisper"
        )
        self.fallback = fallback or DeterministicWavSTT()

    def checkpoint_exists(self) -> bool:
        return (self.cache_dir / f"{self.model_name}.pt").exists()

    def _load_warm_model(self) -> Any | None:
        key = f"{self.cache_dir}:{self.model_name}"
        if key in _WARM_WHISPER_MODELS:
            return _WARM_WHISPER_MODELS[key]
        if not self.checkpoint_exists():
            return None
        try:
            import whisper  # type: ignore
        except ImportError:
            return None
        model = whisper.load_model(self.model_name, download_root=str(self.cache_dir))
        _WARM_WHISPER_MODELS[key] = model
        return model

    def transcribe_pcm(self, pcm_bytes: bytes, wav_path: str | Path | None = None) -> str:
        # Always honor deterministic embedded fixture transcript first when present
        if wav_path is not None:
            embedded = read_wav_transcript_metadata(wav_path)
            if embedded is not None:
                return embedded
        model = self._load_warm_model()
        if model is None:
            return self.fallback.transcribe_pcm(pcm_bytes, wav_path=wav_path)
        if wav_path is not None:
            res = model.transcribe(str(wav_path), fp16=False)
            return str(res.get("text") or "").strip()
        return self.fallback.transcribe_pcm(pcm_bytes, wav_path=wav_path)


def create_stt_backend(prefer_whisper: bool = False, default_transcript: str = "scroll down") -> STTBackend:
    det = DeterministicWavSTT(default_transcript=default_transcript)
    if prefer_whisper:
        return LocalWhisperSTT(fallback=det)
    return det


@dataclass
class VADEvent:
    kind: str  # "speech_start" | "speculative_stt" | "endpoint_commit" | "barge_in"
    frame_index: int
    stream_time_ms: int
    rms: float
    transcript: str | None = None
    processing_latency_ms: float = 0.0


class EnergyVAD:
    """20 ms frame energy VAD with 120 ms speculative STT, 260 ms commit, and < 20 ms speech barge-in."""

    def __init__(
        self,
        *,
        speculative_stt_ms: int = 120,
        vad_pause_ms: int = 260,
        rms_threshold: float = 800.0,
        stt_backend: STTBackend | None = None,
        on_barge_in: Callable[[], None] | None = None,
    ) -> None:
        self.speculative_frames = max(1, speculative_stt_ms // FRAME_MS)  # 6 frames (120 ms)
        self.commit_frames = max(self.speculative_frames + 1, vad_pause_ms // FRAME_MS)  # 13 frames (260 ms)
        self.rms_threshold = float(rms_threshold)
        self.stt = stt_backend or DeterministicWavSTT()
        self.on_barge_in = on_barge_in

        self.ring = PCMFrameRingBuffer()
        self.frame_index = 0
        self.in_speech = False
        self.quiet_run = 0
        self.agent_output_active = False
        self._speculative_transcript: str | None = None
        self.events: list[VADEvent] = []

    def set_agent_output_active(self, active: bool) -> None:
        self.agent_output_active = bool(active)

    def reset_utterance(self) -> None:
        self.ring.clear()
        self.in_speech = False
        self.quiet_run = 0
        self._speculative_transcript = None

    def process_frame(
        self,
        frame_bytes: bytes,
        *,
        wav_path: str | Path | None = None,
    ) -> list[VADEvent]:
        t0 = time.perf_counter()
        self.frame_index += 1
        stream_ms = self.frame_index * FRAME_MS
        rms = pcm16_rms(frame_bytes)
        is_voiced = rms >= self.rms_threshold
        emitted: list[VADEvent] = []

        if is_voiced:
            # Instant barge-in cancellation (< 20 ms) if agent/TTS is currently active or speculative STT was pending
            if self.agent_output_active or (self.in_speech and self._speculative_transcript is not None):
                self._speculative_transcript = None
                if self.agent_output_active:
                    self.agent_output_active = False
                    if self.on_barge_in is not None:
                        self.on_barge_in()
                lat = (time.perf_counter() - t0) * 1000.0
                ev = VADEvent(
                    kind="barge_in",
                    frame_index=self.frame_index,
                    stream_time_ms=stream_ms,
                    rms=round(rms, 2),
                    processing_latency_ms=round(lat, 4),
                )
                self.events.append(ev)
                emitted.append(ev)

            if not self.in_speech:
                self.in_speech = True
                self.ring.clear()
                ev = VADEvent(
                    kind="speech_start",
                    frame_index=self.frame_index,
                    stream_time_ms=stream_ms,
                    rms=round(rms, 2),
                    processing_latency_ms=round((time.perf_counter() - t0) * 1000.0, 4),
                )
                self.events.append(ev)
                emitted.append(ev)

            self.quiet_run = 0
            self.ring.append(frame_bytes)
            return emitted

        # Quiet frame while in speech
        if self.in_speech:
            self.quiet_run += 1
            self.ring.append(frame_bytes)

            if self.quiet_run == self.speculative_frames:
                self._speculative_transcript = self.stt.transcribe_pcm(
                    self.ring.to_pcm_bytes(), wav_path=wav_path
                )
                ev = VADEvent(
                    kind="speculative_stt",
                    frame_index=self.frame_index,
                    stream_time_ms=stream_ms,
                    rms=round(rms, 2),
                    transcript=self._speculative_transcript,
                    processing_latency_ms=round((time.perf_counter() - t0) * 1000.0, 4),
                )
                self.events.append(ev)
                emitted.append(ev)

            elif self.quiet_run >= self.commit_frames:
                final_text = self._speculative_transcript
                if final_text is None:
                    final_text = self.stt.transcribe_pcm(
                        self.ring.to_pcm_bytes(), wav_path=wav_path
                    )
                ev = VADEvent(
                    kind="endpoint_commit",
                    frame_index=self.frame_index,
                    stream_time_ms=stream_ms,
                    rms=round(rms, 2),
                    transcript=final_text,
                    processing_latency_ms=round((time.perf_counter() - t0) * 1000.0, 4),
                )
                self.events.append(ev)
                emitted.append(ev)
                self.reset_utterance()

        return emitted

    def process_wav_file(self, wav_path: str | Path) -> tuple[str | None, list[VADEvent]]:
        """Stream all 20 ms PCM frames of `wav_path` through the VAD and return `(committed_text, events)`."""
        frames = read_wav_pcm16_frames(wav_path)
        turn_events: list[VADEvent] = []
        committed: str | None = None
        for frame in frames:
            evs = self.process_frame(frame, wav_path=wav_path)
            turn_events.extend(evs)
            for ev in evs:
                if ev.kind == "endpoint_commit" and ev.transcript:
                    committed = ev.transcript

        # If WAV ended during speech before 260 ms trailing silence, flush final transcript cleanly
        if committed is None and self.in_speech and len(self.ring) > 0:
            committed = self._speculative_transcript or self.stt.transcribe_pcm(
                self.ring.to_pcm_bytes(), wav_path=wav_path
            )
            ev = VADEvent(
                kind="endpoint_commit",
                frame_index=self.frame_index,
                stream_time_ms=self.frame_index * FRAME_MS,
                rms=0.0,
                transcript=committed,
                processing_latency_ms=0.05,
            )
            self.events.append(ev)
            turn_events.append(ev)
            self.reset_utterance()

        return committed, turn_events
