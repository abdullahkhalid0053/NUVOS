"""Natural neural text-to-speech using edge-tts and pygame.mixer."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import queue
import re
import threading
import time
from typing import Any

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import edge_tts
import numpy as np
import pygame
import sounddevice as sd

from config.settings import NuvosSettings
from core.events import AgentState, EventBus

logger = logging.getLogger("nuvos.tts")

_URL_RE = re.compile(r"https?://\S+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_URDU_CHAR_RE = re.compile(r"[\u0679\u0688\u0691\u06BA\u06D2\u06C1\u06BE\u067E\u0686\u0698\u06AF\u06A9\u06CC]")
_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
_DEVANAGARI_CHAR_RE = re.compile(r"[\u0900-\u097F]")


def select_voice_for_text(
    text: str,
    default_voice: str = "en-US-AndrewMultilingualNeural",
) -> str:
    """Pick the best natural neural voice based on script (Urdu/Arabic/Hindi/Multilingual)."""
    sample = text or ""
    if _URDU_CHAR_RE.search(sample):
        return "ur-PK-AsadNeural"
    if _ARABIC_CHAR_RE.search(sample):
        return "ar-SA-HamedNeural"
    if _DEVANAGARI_CHAR_RE.search(sample):
        return "hi-IN-MadhurNeural"
    return default_voice or "en-US-AndrewMultilingualNeural"


def clean_text_for_speech(text: str) -> str:
    """Strip markdown and URLs so spoken responses sound natural."""
    cleaned = _CODE_BLOCK_RE.sub(" code block omitted ", text or "")
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = re.sub(r"[`*_#>~|]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


class NeuralTTS:
    """Synthesizes speech with edge-tts and streams playback with instant stop/barge-in."""

    def __init__(self, settings: NuvosSettings, events: EventBus) -> None:
        self.settings = settings
        self.events = events
        self._mixer_lock = threading.Lock()
        self._mixer_ready = False
        self._stop_event = threading.Event()
        self._speaking = False

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def _ensure_mixer(self) -> None:
        with self._mixer_lock:
            if not self._mixer_ready:
                pygame.mixer.init(frequency=24000)
                self._mixer_ready = True

    def stop(self) -> None:
        """Immediately halt active TTS playback."""
        self._stop_event.set()
        self._speaking = False
        try:
            if self._mixer_ready and pygame.mixer.get_init():
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
        except Exception as exc:
            logger.debug("Mixer stop cleanup: %s", exc)
        self.events.emit_audio_level(0.0)

    async def _synthesize_with_voice(self, spoken: str, voice: str) -> bytes:
        communicate = edge_tts.Communicate(spoken, voice=voice)
        buf = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.write(chunk["data"])
        return buf.getvalue()

    async def synthesize_bytes(self, text: str) -> bytes:
        """Generate MP3 audio bytes using edge-tts with script-aware natural voice routing."""
        spoken = clean_text_for_speech(text)
        if not spoken:
            return b""
        voice = select_voice_for_text(spoken, self.settings.tts_voice)
        try:
            audio = await self._synthesize_with_voice(spoken, voice)
            if audio:
                return audio
        except Exception as exc:
            if voice == self.settings.tts_voice:
                raise
            logger.debug("Voice %s failed (%s); falling back to %s.", voice, exc, self.settings.tts_voice)
        return await self._synthesize_with_voice(spoken, self.settings.tts_voice)

    def _barge_in_monitor(self, done_event: threading.Event) -> None:
        """Listen gently for user speech while NUVOS is talking and stop playback on barge-in."""
        consecutive_loud = 0

        def _cb(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            nonlocal consecutive_loud
            if done_event.is_set() or self._stop_event.is_set():
                return
            rms = float(np.sqrt(np.mean(np.square(indata[:, 0])))) if indata.size else 0.0
            if rms > 0.16:
                consecutive_loud += 1
                if consecutive_loud >= 6:
                    logger.info("Voice barge-in detected (rms=%.3f); stopping TTS.", rms)
                    self.stop()
            else:
                consecutive_loud = 0

        try:
            with sd.InputStream(
                samplerate=16000,
                channels=1,
                dtype="float32",
                blocksize=1024,
                callback=_cb,
            ):
                while not done_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.05)
        except Exception as exc:
            logger.debug("Barge-in monitor unavailable: %s", exc)

    def _play_mp3_bytes(
        self,
        audio_bytes: bytes,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if not audio_bytes:
            return
        self._ensure_mixer()
        self._stop_event.clear()
        self._speaking = True
        done_event = threading.Event()
        barge_thread: threading.Thread | None = None

        try:
            pygame.mixer.music.load(io.BytesIO(audio_bytes), "mp3")
            pygame.mixer.music.play()

            if self.settings.barge_in_enabled:
                barge_thread = threading.Thread(
                    target=self._barge_in_monitor,
                    args=(done_event,),
                    name="nuvos-barge-in",
                    daemon=True,
                )
                barge_thread.start()

            while pygame.mixer.music.get_busy():
                if self._stop_event.is_set() or (
                    cancel_event is not None and cancel_event.is_set()
                ):
                    pygame.mixer.music.stop()
                    break
                # Subtle pulse animation while speaking
                self.events.emit_audio_level(0.38)
                time.sleep(0.06)
        except Exception as exc:
            logger.error("TTS playback error: %s", exc)
        finally:
            done_event.set()
            self._speaking = False
            self.events.emit_audio_level(0.0)
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.unload()
            except Exception:
                pass
            if barge_thread is not None:
                barge_thread.join(timeout=0.3)

    def speak_blocking(
        self,
        text: str,
        cancel_event: threading.Event | None = None,
        emit_state: bool = True,
    ) -> None:
        """Synthesize and play text synchronously (call from worker thread, not Qt thread)."""
        spoken = clean_text_for_speech(text)
        if not spoken:
            return
        if cancel_event is not None and cancel_event.is_set():
            return
        if emit_state:
            self.events.set_state(AgentState.SPEAKING, detail="Speaking...", response=text)

        try:
            audio_bytes = asyncio.run(self.synthesize_bytes(spoken))
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                audio_bytes = loop.run_until_complete(self.synthesize_bytes(spoken))
            finally:
                loop.close()
        except Exception as exc:
            logger.error("edge-tts synthesis failed: %s", exc)
            return

        if cancel_event is not None and cancel_event.is_set():
            return
        self._play_mp3_bytes(audio_bytes, cancel_event=cancel_event)

    async def speak_async(
        self,
        text: str,
        cancel_event: threading.Event | None = None,
        emit_state: bool = True,
    ) -> None:
        """Async-friendly wrapper for synthesizing and playing speech."""
        spoken = clean_text_for_speech(text)
        if not spoken:
            return
        if cancel_event is not None and cancel_event.is_set():
            return
        if emit_state:
            self.events.set_state(AgentState.SPEAKING, detail="Speaking...", response=text)
        audio_bytes = await self.synthesize_bytes(spoken)
        if cancel_event is not None and cancel_event.is_set():
            return
        await asyncio.to_thread(self._play_mp3_bytes, audio_bytes, cancel_event)

    def create_stream_speaker(
        self, cancel_event: threading.Event | None = None
    ) -> SentenceStreamSpeaker:
        """Return a sentence-chunked streaming speaker for low-latency TTS."""
        return SentenceStreamSpeaker(self, cancel_event=cancel_event)


class SentenceStreamSpeaker:
    """Streams TTS sentence-by-sentence while LLM tokens arrive, prefetching audio."""

    _BOUNDARY_RE = re.compile(r"([.!?]\s+|\n+)")

    def __init__(
        self,
        tts: NeuralTTS,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._tts = tts
        self._cancel_event = cancel_event
        self._lock = threading.Lock()
        self._buffer = ""
        self._sentence_q: queue.Queue[str | None] = queue.Queue()
        self._audio_q: queue.Queue[bytes | None] = queue.Queue(maxsize=3)
        self._aborted = threading.Event()
        self._started = False
        self._finished = False
        self._synth_thread: threading.Thread | None = None
        self._play_thread: threading.Thread | None = None
        self.has_streamed = False

    def _is_cancelled(self) -> bool:
        return self._aborted.is_set() or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )

    def _ensure_started(self) -> None:
        if self._started or self._is_cancelled():
            return
        self._started = True
        self._tts._stop_event.clear()
        self._synth_thread = threading.Thread(
            target=self._synth_worker, name="nuvos-tts-synth", daemon=True
        )
        self._play_thread = threading.Thread(
            target=self._play_worker, name="nuvos-tts-play", daemon=True
        )
        self._synth_thread.start()
        self._play_thread.start()

    @staticmethod
    def _drain_queue(q: queue.Queue[Any]) -> None:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

    def _put_audio_cancel_safe(self, payload: bytes | None) -> bool:
        while not self._is_cancelled():
            try:
                self._audio_q.put(payload, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _synth_worker(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            while not self._is_cancelled():
                try:
                    sentence = self._sentence_q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if sentence is None:
                    self._put_audio_cancel_safe(None)
                    return
                spoken = clean_text_for_speech(sentence)
                if not spoken:
                    continue
                try:
                    audio = loop.run_until_complete(self._tts.synthesize_bytes(spoken))
                except Exception as exc:
                    logger.debug("Stream TTS chunk synthesis error: %s", exc)
                    continue
                if audio and not self._put_audio_cancel_safe(audio):
                    return
        finally:
            loop.close()

    def _play_worker(self) -> None:
        try:
            while not self._is_cancelled():
                try:
                    audio = self._audio_q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if audio is None:
                    return
                self._tts.events.set_state(AgentState.SPEAKING, detail="Speaking...")
                self._tts._play_mp3_bytes(audio, cancel_event=self._cancel_event)
                if self._tts._stop_event.is_set() or self._is_cancelled():
                    self._aborted.set()
                    return
        finally:
            self._drain_queue(self._audio_q)

    def push_text(self, delta: str) -> None:
        """Accept incremental LLM text and enqueue completed sentences cleanly."""
        if not delta or self._is_cancelled() or self._finished:
            return
        to_enqueue: list[str] = []
        with self._lock:
            self._buffer += delta
            while True:
                m = self._BOUNDARY_RE.search(self._buffer)
                if not m or m.end() < 18:
                    break
                chunk = self._buffer[: m.end()].strip()
                self._buffer = self._buffer[m.end() :]
                if chunk:
                    to_enqueue.append(chunk)
        for sentence in to_enqueue:
            self.has_streamed = True
            self._ensure_started()
            self._sentence_q.put(sentence)

    def finish(self) -> None:
        """Flush remaining text and wait until queued sentences finish playing."""
        if self._finished:
            return
        self._finished = True
        if self._is_cancelled():
            self.abort()
            return

        leftover = ""
        with self._lock:
            leftover = self._buffer.strip()
            self._buffer = ""

        if leftover:
            self.has_streamed = True
            self._ensure_started()
            self._sentence_q.put(leftover)

        if self._started:
            self._sentence_q.put(None)
            for th in (self._synth_thread, self._play_thread):
                while th is not None and th.is_alive():
                    if self._is_cancelled():
                        self.abort()
                        return
                    th.join(timeout=0.1)

    def abort(self) -> None:
        """Stop playback immediately and cancel pending sentence synthesis."""
        self._aborted.set()
        self._finished = True
        with self._lock:
            self._buffer = ""
        self._tts.stop()
        self._drain_queue(self._sentence_q)
        self._drain_queue(self._audio_q)
        try:
            self._sentence_q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self._audio_q.put_nowait(None)
        except queue.Full:
            pass
