"""Local speech-to-text engine using faster-whisper, sounddevice, and CoreAudio mic checks."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

import numpy as np
import sounddevice as sd

from config.settings import NuvosSettings
from core.com_audio import get_default_mic_status, unmute_default_mic
from core.events import AgentState, EventBus

logger = logging.getLogger("nuvos.stt")

SAMPLE_RATE = 16000
BLOCK_SIZE = 1024

_SILENCE_HALLUCINATIONS = {
    "you",
    "thank you",
    "thank you.",
    "thanks for watching",
    "thanks for watching.",
    "bye",
    "bye.",
    "...",
}


class LocalSTT:
    """16 kHz microphone capture with RMS VAD endpointing and faster-whisper transcription."""

    def __init__(self, settings: NuvosSettings, events: EventBus) -> None:
        self.settings = settings
        self.events = events
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()
        self._manual_stop_event = threading.Event()
        self._is_recording = False
        self.last_capture_issue: str = ""
        self.last_capture_detail: str = ""
        self.last_detected_language: str = ""

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def ensure_model(self) -> Any:
        """Lazily load the faster-whisper model once."""
        with self._model_lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                cpu_threads = min(8, os.cpu_count() or 4)
                logger.info(
                    "Loading faster-whisper model=%s device=%s compute_type=%s cpu_threads=%d",
                    self.settings.stt_model,
                    self.settings.stt_device,
                    self.settings.stt_compute_type,
                    cpu_threads,
                )
                self._model = WhisperModel(
                    self.settings.stt_model,
                    device=self.settings.stt_device,
                    compute_type=self.settings.stt_compute_type,
                    cpu_threads=cpu_threads,
                )
                logger.info("faster-whisper model loaded.")
            return self._model

    def preload_async(self) -> None:
        """Start loading the Whisper model in a background daemon thread."""
        threading.Thread(
            target=self._safe_preload,
            name="nuvos-stt-preload",
            daemon=True,
        ).start()

    def _safe_preload(self) -> None:
        try:
            self.ensure_model()
        except Exception as exc:
            logger.warning("STT preload failed (will retry on first use): %s", exc)

    def stop_recording(self) -> None:
        """Signal an active push-to-talk capture loop to finish and transcribe."""
        self._manual_stop_event.set()

    @staticmethod
    def list_input_devices() -> list[dict[str, Any]]:
        """Return available audio input devices."""
        devices = sd.query_devices()
        return [
            {"index": idx, "name": d["name"], "channels": d["max_input_channels"]}
            for idx, d in enumerate(devices)
            if d.get("max_input_channels", 0) > 0
        ]

    @staticmethod
    def get_default_mic_status() -> dict[str, Any]:
        """Return mute and volume state of the default Windows capture device."""
        return get_default_mic_status()

    @staticmethod
    def unmute_default_mic() -> bool:
        """Unmute the default Windows capture device and return whether it is now unmuted."""
        return unmute_default_mic()

    @staticmethod
    def _normalize_audio(audio: np.ndarray) -> tuple[np.ndarray, float, float]:
        """Compute RMS/peak and gently boost quiet mic recordings without amplifying silence."""
        f32 = audio.astype(np.float32, copy=False)
        if f32.size == 0:
            return (f32, 0.0, 0.0)
        rms = float(np.sqrt(np.mean(np.square(f32))))
        peak = float(np.max(np.abs(f32)))
        if 0.002 <= peak < 0.25:
            gain = min(15.0, 0.5 / peak)
            f32 = np.clip(f32 * gain, -1.0, 1.0).astype(np.float32)
        return (f32, rms, peak)

    def transcribe_array(
        self,
        audio: np.ndarray,
        beam_size: int = 2,
        best_of: int = 1,
        language_override: str | None = None,
        initial_prompt: str | None = None,
        use_vad: bool = True,
        strict_speech: bool = False,
    ) -> str:
        """Transcribe a float32 mono 16 kHz numpy array (auto-detecting language for multilingual models)."""
        if audio.size < int(SAMPLE_RATE * 0.25):
            return ""
        norm_audio, _rms, peak = self._normalize_audio(audio)
        model = self.ensure_model()
        lang: str | None = (
            language_override
            if language_override is not None
            else ("en" if self.settings.stt_model.strip().lower().endswith(".en") else None)
        )
        detected_lang = lang or ""
        vad_kwargs: dict[str, Any] = {}
        if use_vad:
            vad_kwargs["vad_parameters"] = (
                {
                    "min_silence_duration_ms": 500,
                    "speech_pad_ms": 350,
                    "threshold": 0.35,
                }
                if strict_speech
                else {
                    "min_silence_duration_ms": 600,
                    "speech_pad_ms": 400,
                    "threshold": 0.28,
                }
            )
        strict_kwargs: dict[str, Any] = {}
        if strict_speech:
            strict_kwargs = {
                "no_speech_threshold": 0.60,
                "compression_ratio_threshold": 2.0,
            }
        with self._transcribe_lock:
            segments, info = model.transcribe(
                norm_audio,
                language=lang,
                vad_filter=use_vad,
                initial_prompt=initial_prompt,
                beam_size=beam_size,
                best_of=best_of,
                condition_on_previous_text=False,
                **vad_kwargs,
                **strict_kwargs,
            )
            detected_lang = str(getattr(info, "language", "") or detected_lang)
            kept_texts: list[str] = []
            for seg in segments:
                if strict_speech and (
                    getattr(seg, "no_speech_prob", 0.0) > 0.60
                    or getattr(seg, "avg_logprob", 0.0) < -1.30
                ):
                    continue
                if seg.text and seg.text.strip():
                    kept_texts.append(seg.text.strip())
            text = " ".join(kept_texts).strip()
            if (
                not strict_speech
                and use_vad
                and not text
                and peak >= 0.004
                and audio.size >= int(SAMPLE_RATE * 0.3)
            ):
                segments, info2 = model.transcribe(
                    norm_audio,
                    language=lang,
                    vad_filter=False,
                    initial_prompt=initial_prompt,
                    beam_size=beam_size,
                    best_of=best_of,
                    condition_on_previous_text=False,
                )
                detected_lang = str(getattr(info2, "language", "") or detected_lang)
                retry_text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
                if retry_text and (
                    peak >= 0.006 or retry_text.lower() not in _SILENCE_HALLUCINATIONS
                ):
                    text = retry_text
        self.last_detected_language = detected_lang
        return text

    def _capture_with_stream(
        self,
        samplerate: int,
        max_seconds: float,
        silence_timeout: float,
        cancel_event: threading.Event | None,
        speech_threshold: float,
    ) -> tuple[list[np.ndarray], bool]:
        chunks: list[np.ndarray] = []
        speech_started = False
        last_speech_ts = time.monotonic()
        start_ts = last_speech_ts
        blocksize = max(256, int(round(BLOCK_SIZE * (samplerate / SAMPLE_RATE))))

        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            nonlocal speech_started, last_speech_ts
            if status:
                logger.debug("Audio input status: %s", status)
            mono = indata[:, 0].copy()
            chunks.append(mono)
            rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
            self.events.emit_audio_level(min(1.0, rms * 14.0))
            if rms >= speech_threshold:
                speech_started = True
                last_speech_ts = time.monotonic()

        with sd.InputStream(
            samplerate=samplerate,
            channels=1,
            dtype="float32",
            blocksize=blocksize,
            callback=_callback,
        ):
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return ([], False)
                if self._manual_stop_event.is_set():
                    break
                now = time.monotonic()
                if now - start_ts >= max_seconds:
                    break
                if speech_started and (now - last_speech_ts) >= silence_timeout:
                    break
                time.sleep(0.05)

        return (chunks, speech_started)

    def record_and_transcribe(
        self,
        max_seconds: float = 20.0,
        silence_timeout: float = 1.4,
        cancel_event: threading.Event | None = None,
        emit_listening_state: bool = True,
        speech_threshold: float = 0.004,
    ) -> str:
        """Capture mic audio until trailing silence, manual stop, timeout, or cancel."""
        self.last_capture_issue = ""
        self.last_capture_detail = ""
        mic_status = self.get_default_mic_status()
        if mic_status.get("muted") is True:
            logger.warning("Default Windows microphone is muted; attempting auto-unmute...")
            if not self.unmute_default_mic():
                self.last_capture_issue = "muted"
                self.last_capture_detail = (
                    "Your Windows microphone is muted. Press your laptop's mic-mute key "
                    "or unmute it in Windows Sound Settings."
                )
                return ""
            logger.info("Auto-unmuted Windows default microphone for voice input.")

        self._manual_stop_event.clear()
        self._is_recording = True

        if emit_listening_state:
            self.events.set_state(AgentState.LISTENING, detail="Listening...")

        capture_rate = SAMPLE_RATE
        chunks: list[np.ndarray] = []
        speech_started = False
        try:
            try:
                chunks, speech_started = self._capture_with_stream(
                    SAMPLE_RATE, max_seconds, silence_timeout, cancel_event, speech_threshold
                )
            except sd.PortAudioError:
                dev = sd.query_devices(kind="input")
                capture_rate = max(8000, int(dev.get("default_samplerate") or 44100))
                logger.info("16 kHz input unsupported; falling back to %d Hz.", capture_rate)
                chunks, speech_started = self._capture_with_stream(
                    capture_rate, max_seconds, silence_timeout, cancel_event, speech_threshold
                )
        except Exception as exc:
            logger.error("Microphone capture failed: %s", exc)
            self.last_capture_issue = "error"
            self.last_capture_detail = f"Microphone capture error: {exc}"
            return ""
        finally:
            self._is_recording = False
            self.events.emit_audio_level(0.0)

        if cancel_event is not None and cancel_event.is_set():
            return ""
        if not chunks:
            return ""

        audio = np.concatenate(chunks).astype(np.float32)
        if capture_rate != SAMPLE_RATE and audio.size > 1:
            target_len = max(1, int(round(audio.size * (SAMPLE_RATE / capture_rate))))
            x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)

        rms = float(np.sqrt(np.mean(np.square(audio)))) if audio.size else 0.0
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        logger.info(
            "STT captured %.2fs (rms=%.5f, peak=%.5f, speech_started=%s)",
            audio.size / SAMPLE_RATE,
            rms,
            peak,
            speech_started,
        )

        if peak < 0.0002:
            if self.get_default_mic_status().get("muted") is True:
                self.last_capture_issue = "muted"
                self.last_capture_detail = (
                    "Your Windows microphone is muted. Press your laptop's mic-mute key "
                    "or unmute it in Windows Sound Settings."
                )
            else:
                self.last_capture_issue = "silent"
                self.last_capture_detail = (
                    "Microphone captured silence (peak near zero). Check your Windows Sound "
                    "input device or mic mute key."
                )
            return ""

        manual_stop = self._manual_stop_event.is_set()
        if not speech_started and not (manual_stop and audio.size >= int(SAMPLE_RATE * 0.25)):
            return ""
        if audio.size < int(SAMPLE_RATE * 0.25):
            return ""

        if emit_listening_state:
            self.events.set_state(AgentState.THINKING, detail="Transcribing...")

        try:
            transcript = self.transcribe_array(audio)
            logger.info(
                "STT transcript [%s]: %r",
                self.last_detected_language or "auto",
                transcript,
            )
            return transcript
        except Exception as exc:
            logger.error("Transcription failed: %s", exc)
            return ""
