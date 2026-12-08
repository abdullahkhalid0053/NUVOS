"""Global hotkeys (Ctrl+Space / Esc) and optional wake-word listener for 'NUVOS'."""

from __future__ import annotations

from collections import Counter
import inspect
import logging
import re
import threading
import time
from typing import Any, Callable

import numpy as np
import sounddevice as sd
from pynput import keyboard
from rapidfuzz import fuzz

from config.settings import NuvosSettings
from core.stt import LocalSTT, SAMPLE_RATE

logger = logging.getLogger("nuvos.wake_word")

_WAKE_VARIANTS = (
    "hey nuvos",
    "ok nuvos",
    "okay nuvos",
    "nuvos",
    "hey new vos",
    "new vos",
    "hey novos",
    "novos",
    "hey nuvo",
    "nuvo",
    "no vos",
    "nuvas",
    "nivos",
    "nuvoss",
    "new boss",
    "new voice",
    "نیووس",
    "نووس",
    "نوفوس",
    "नुवोस",
    "hey penguin",
    "yo penguin",
    "ok penguin",
    "okay penguin",
    "penguin",
    "penguins",
    "پینگوئن",
    "पेंगुइन",
)

_LEADING_FILLERS = {
    "hey",
    "yo",
    "ok",
    "okay",
    "oh",
    "oye",
    "oy",
    "hi",
    "hello",
    "um",
    "uh",
}


def _format_rest_command(tokens: list[str], end_tok_idx: int) -> str:
    rest_tokens = tokens[end_tok_idx + 1 :]
    cmd = " ".join(rest_tokens).lstrip(" ,.;:!?-").strip()
    return re.sub(r"\s+([.,!?;:])", r"\1", cmd)


def _has_leading_fillers_only(
    word_positions: list[tuple[int, str]], start: int
) -> bool:
    if start == 0:
        return True
    if start > 2:
        return False
    return all(w in _LEADING_FILLERS for _, w in word_positions[:start])


def extract_wake_command(transcript: str, phrase: str = "nuvos") -> tuple[bool, str]:
    """Check if *transcript* starts with the wake phrase and return ``(matched, remaining_command)``."""
    raw = (transcript or "").strip()
    if not raw:
        return (False, "")

    target = re.sub(r"[\W_]+", " ", (phrase or "nuvos").lower()).strip() or "nuvos"
    prefix_phrases = [
        f"hey {target}",
        f"ok {target}",
        f"okay {target}",
        target,
        *_WAKE_VARIANTS,
    ]
    # Try longest variants first so "hey nuvos" consumes "hey" cleanly.
    seen: set[str] = set()
    ordered_variants: list[str] = []
    for cand in sorted(prefix_phrases, key=len, reverse=True):
        if cand not in seen:
            seen.add(cand)
            ordered_variants.append(cand)

    # Match case-insensitively on Unicode word tokens while preserving original text.
    tokens = re.findall(r"[\w']+|[^\w\s]+", raw)
    word_positions = [
        (i, re.sub(r"[\W_]+", "", tok.lower()))
        for i, tok in enumerate(tokens)
        if re.sub(r"[\W_]+", "", tok)
    ]
    if not word_positions:
        return (False, "")

    # Reject Whisper repetition loops (e.g. "Hey NUVOS, Hey NUVOS, Hey NUVOS...")
    words_only = [w for _, w in word_positions]
    if len(words_only) >= 4 and max(Counter(words_only).values()) >= 3:
        return (False, "")

    for cand in ordered_variants:
        cand_words = cand.split()
        n = len(cand_words)
        for start in range(0, max(0, len(word_positions) - n + 1)):
            if not _has_leading_fillers_only(word_positions, start):
                break
            span = [w for _, w in word_positions[start : start + n]]
            if span == cand_words:
                end_tok_idx = word_positions[start + n - 1][0]
                return (True, _format_rest_command(tokens, end_tok_idx))

    # Fuzzy fallback for short single-token Whisper variations at utterance start
    target_tokens = target.split()
    if len(target_tokens) == 1:
        tgt_word = target_tokens[0]
        for wp_idx, (pos_idx, word) in enumerate(word_positions):
            if not _has_leading_fillers_only(word_positions, wp_idx):
                break
            if len(word) >= 4 and fuzz.ratio(tgt_word, word) >= 80:
                return (True, _format_rest_command(tokens, pos_idx))

    cleaned = " ".join(words_only)
    if len(word_positions) <= 2 and cleaned and fuzz.partial_ratio(target, cleaned) >= 84:
        return (True, "")
    return (False, "")


def matches_wake_phrase(transcript: str, phrase: str = "nuvos") -> bool:
    """Return True if transcript contains the wake phrase or a close phonetic variant."""
    matched, _ = extract_wake_command(transcript, phrase=phrase)
    return matched


class HotkeyManager:
    """Listens globally for Ctrl+Space (toggle listen) and Esc (instant interrupt)."""

    def __init__(
        self,
        on_toggle_listen: Callable[[], None],
        on_interrupt: Callable[[], None],
    ) -> None:
        self._on_toggle_listen = on_toggle_listen
        self._on_interrupt = on_interrupt
        self._listener: keyboard.Listener | None = None
        self._pressed: set[Any] = set()
        self._last_toggle_ts = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(
            on_press=self._handle_press,
            on_release=self._handle_release,
        )
        self._listener.daemon = True
        self._listener.start()
        logger.info("Global hotkeys active: Ctrl+Space (listen), Esc (interrupt).")

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def _is_ctrl_pressed(self) -> bool:
        return any(
            k in self._pressed
            for k in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r)
        )

    def _handle_press(self, key: Any) -> None:
        with self._lock:
            self._pressed.add(key)

            if key == keyboard.Key.esc:
                threading.Thread(
                    target=self._on_interrupt, name="nuvos-esc-interrupt", daemon=True
                ).start()
                return

            if key == keyboard.Key.space and self._is_ctrl_pressed():
                now = time.monotonic()
                if now - self._last_toggle_ts > 0.35:
                    self._last_toggle_ts = now
                    threading.Thread(
                        target=self._on_toggle_listen,
                        name="nuvos-ptt-toggle",
                        daemon=True,
                    ).start()

    def _handle_release(self, key: Any) -> None:
        with self._lock:
            self._pressed.discard(key)


class WakeWordListener:
    """Togglable background wake-word listener supporting openwakeword and Whisper VAD."""

    def __init__(
        self,
        settings: NuvosSettings,
        stt: LocalSTT,
        on_wake: Callable[..., None],
        is_busy_fn: Callable[[], bool],
    ) -> None:
        self.settings = settings
        self.stt = stt
        self.on_wake = on_wake
        self.is_busy_fn = is_busy_fn
        self._enabled = False
        self._stop_event = threading.Event()
        self._mic_free = threading.Event()
        self._mic_free.set()
        self._thread: threading.Thread | None = None
        self._oww_model: Any = None

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def wait_mic_released(self, timeout: float = 0.4) -> bool:
        """Wait briefly for the wake-word InputStream to close before STT capture opens."""
        return self._mic_free.wait(timeout=timeout)

    def start(self) -> None:
        if self._enabled:
            return
        self._enabled = True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="nuvos-wake-word",
            daemon=True,
        )
        self._thread.start()
        logger.info("Wake word listener enabled (phrase=%r).", self.settings.wake_word_phrase)

    def stop(self) -> None:
        self._enabled = False
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        logger.info("Wake word listener disabled.")

    def toggle(self) -> bool:
        if self._enabled:
            self.stop()
        else:
            self.start()
        return self._enabled

    def _try_init_openwakeword(self) -> bool:
        if self.settings.wake_word_engine == "whisper":
            return False
        if not self.settings.wake_word_model_path and self.settings.wake_word_engine == "auto":
            # No custom 'nuvos' ONNX file provided; use built-in Whisper wake-phrase detector
            return False
        try:
            from openwakeword.model import Model

            kwargs: dict[str, Any] = {"inference_framework": "onnx"}
            if self.settings.wake_word_model_path:
                kwargs["wakeword_models"] = [self.settings.wake_word_model_path]
            self._oww_model = Model(**kwargs)
            logger.info("openwakeword initialized using ONNX runtime.")
            return True
        except Exception as exc:
            logger.warning("openwakeword unavailable (%s); falling back to Whisper VAD.", exc)
            self._oww_model = None
            return False

    def _run_loop(self) -> None:
        if self._try_init_openwakeword():
            self._run_openwakeword_loop()
        else:
            self._run_whisper_vad_loop()

    def _dispatch_wake(self, command_text: str = "") -> None:
        """Invoke ``on_wake`` passing optional extracted command text if accepted."""
        try:
            sig = inspect.signature(self.on_wake)
            params = list(sig.parameters.values())
            accepts_arg = bool(params) and (
                params[0].kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
            )
        except (TypeError, ValueError):
            accepts_arg = True

        if accepts_arg:
            self.on_wake(command_text)
        else:
            self.on_wake()

    def _run_openwakeword_loop(self) -> None:
        chunk_samples = 1280
        try:
            while not self._stop_event.is_set():
                if self.is_busy_fn():
                    time.sleep(0.2)
                    continue
                triggered = False
                self._mic_free.clear()
                try:
                    with sd.InputStream(
                        samplerate=16000,
                        channels=1,
                        dtype="int16",
                        blocksize=chunk_samples,
                    ) as stream:
                        while not self._stop_event.is_set() and not self.is_busy_fn():
                            audio_chunk, _ = stream.read(chunk_samples)
                            preds = self._oww_model.predict(audio_chunk.flatten())
                            if any(float(score) >= 0.5 for score in preds.values()):
                                triggered = True
                                break
                finally:
                    self._mic_free.set()
                if triggered and not self._stop_event.is_set():
                    logger.info("Wake word triggered via openwakeword.")
                    self._dispatch_wake("")
                    time.sleep(0.6)
        except Exception as exc:
            logger.error("openwakeword loop error: %s", exc)

    def _open_wake_stream(self) -> tuple[sd.InputStream, int]:
        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=int(SAMPLE_RATE * 0.1),
            )
            return (stream, SAMPLE_RATE)
        except sd.PortAudioError:
            dev = sd.query_devices(kind="input")
            sr = max(8000, int(dev.get("default_samplerate") or 44100))
            stream = sd.InputStream(
                samplerate=sr,
                channels=1,
                dtype="float32",
                blocksize=max(256, int(sr * 0.1)),
            )
            return (stream, sr)

    def _run_whisper_vad_loop(self) -> None:
        """Adaptive-threshold wake-word loop supporting start-of-phrase wake words."""
        noise_floor = 0.003

        while not self._stop_event.is_set():
            if self.is_busy_fn():
                time.sleep(0.2)
                continue

            raw_clip: np.ndarray | None = None
            capture_sr = SAMPLE_RATE
            try:
                self._mic_free.clear()
                stream, sr = self._open_wake_stream()
                capture_sr = sr
                block = max(256, int(sr * 0.1))  # 100ms block
                ring: list[np.ndarray] = []
                max_ring_blocks = 4  # 0.4s pre-roll
                loud_streak = 0

                with stream:
                    while not self._stop_event.is_set() and not self.is_busy_fn():
                        data, _ = stream.read(block)
                        mono = data[:, 0].copy()
                        ring.append(mono)
                        if len(ring) > max_ring_blocks:
                            ring.pop(0)

                        rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
                        trigger = max(0.012, min(0.028, noise_floor * 3.5))
                        if rms < trigger:
                            loud_streak = 0
                            noise_floor = noise_floor * 0.95 + rms * 0.05
                            continue

                        loud_streak += 1
                        if loud_streak < 2:
                            continue

                        # Capture full phrase until 0.50s trailing silence (0.75s..3.2s)
                        captured = list(ring)
                        start_ts = time.monotonic()
                        last_speech_ts = start_ts
                        while not self._stop_event.is_set() and not self.is_busy_fn():
                            now = time.monotonic()
                            elapsed = now - start_ts
                            if elapsed >= 3.2:
                                break
                            if elapsed >= 0.75 and (now - last_speech_ts) >= 0.50:
                                break
                            more, _ = stream.read(block)
                            m_mono = more[:, 0].copy()
                            captured.append(m_mono)
                            m_rms = float(np.sqrt(np.mean(np.square(m_mono)))) if m_mono.size else 0.0
                            if m_rms >= trigger * 0.75:
                                last_speech_ts = time.monotonic()

                        ring.clear()
                        if not self._stop_event.is_set() and not self.is_busy_fn() and captured:
                            raw_clip = np.concatenate(captured).astype(np.float32)
                        break
            except Exception as exc:
                logger.error("Whisper wake-word loop error: %s", exc)
                time.sleep(1.0)
                continue
            finally:
                self._mic_free.set()

            if raw_clip is None or self._stop_event.is_set() or self.is_busy_fn():
                continue

            # Transcribe AFTER closing the InputStream so PortAudio never overflows
            clip = raw_clip
            if capture_sr != SAMPLE_RATE and clip.size > 1:
                target_len = max(1, int(round(clip.size * (SAMPLE_RATE / capture_sr))))
                x_old = np.linspace(0.0, 1.0, clip.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
                clip = np.interp(x_new, x_old, clip).astype(np.float32)

            clip_rms = float(np.sqrt(np.mean(np.square(clip)))) if clip.size else 0.0
            clip_peak = float(np.max(np.abs(clip))) if clip.size else 0.0
            if clip_rms < 0.010 or clip_peak < 0.05:
                continue

            clip_sec = clip.size / SAMPLE_RATE
            text = self.stt.transcribe_array(
                clip,
                beam_size=2,
                best_of=1,
                language_override="en",
                initial_prompt=None,
                use_vad=True,
                strict_speech=True,
            )
            if not text:
                continue
            logger.info(
                "Wake listener heard [%.2fs, rms=%.4f, %s]: %r",
                clip_sec,
                clip_rms,
                self.stt.last_detected_language or "auto",
                text,
            )
            matched, cmd = extract_wake_command(text, self.settings.wake_word_phrase)
            if matched and not self._stop_event.is_set():
                logger.info("Wake word detected (%r -> cmd=%r).", text, cmd)
                self._dispatch_wake(cmd)
                time.sleep(0.5)
