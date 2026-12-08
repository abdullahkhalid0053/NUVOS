"""Main orchestration engine for NUVOS (Voice -> LLM -> SafetyGate -> Tools -> TTS)."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Any, Callable, Literal

from config.settings import NuvosSettings
from config.system_prompt import build_system_prompt
from core.clipboard_history import ClipboardHistoryMonitor
from core.events import ActivityEvent, AgentState, EventBus
from core.fast_path import match_fast_path
from core.llm_router import LLMRouter
from core.mcp_bridge import WindowsMCPBridge
from core.memory import MemoryStore
from core.safety import SafetyGate, SafetyTier
from core.scheduler import ReminderScheduler
from core.stt import LocalSTT
from core.tts import NeuralTTS, SentenceStreamSpeaker
from core.wake_word import WakeWordListener
from tools.macros import MacroEngine, build_macro_tools
from tools.memory_tools import build_memory_tools
from tools.phone_agent import PhoneBridgeManager, build_phone_tools
from tools.registry import ToolRegistry
from tools.clipboard_tools import build_clipboard_tools
from tools.diagnostics_tools import build_diagnostics_tools
from tools.scheduler_tools import build_scheduler_tools
from tools.system_controls import build_system_tools
from tools.vision_tools import build_vision_tools
from tools.web_actions import build_web_tools
from tools.whatsapp_tools import build_whatsapp_tools
from tools.workspace_tools import build_workspace_tools

logger = logging.getLogger("nuvos.orchestrator")


def _update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append specific key=value entries in a .env file without altering other lines."""
    if not updates:
        return
    lines = (
        env_path.read_text(encoding="utf-8").splitlines()
        if env_path.exists()
        else []
    )
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        k, _sep, _v = line.partition("=")
        k_clean = k.strip()
        if k_clean in remaining:
            new_lines.append(f"{k_clean}={remaining.pop(k_clean)}")
        else:
            new_lines.append(line)
    for k_clean, val in remaining.items():
        new_lines.append(f"{k_clean}={val}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _format_friendly_error(exc: Exception) -> str:
    """Convert raw API exceptions into concise, speakable status messages."""
    raw = str(exc or "").strip()
    low = raw.lower()
    if any(tok in low for tok in ("503", "unavailable", "high demand", "overloaded")):
        return "Gemini is temporarily overloaded right now. Please try again in a moment, or switch to Ollama."
    if any(tok in low for tok in ("429", "resource_exhausted", "quota")):
        return "Gemini quota limit was reached right now. Please try again shortly, or switch to Ollama."
    if "timeout" in low or "timed out" in low or isinstance(exc, TimeoutError):
        return "The AI model timed out. Please try again."
    first_line = raw.splitlines()[0] if raw else exc.__class__.__name__
    cleaned = re.sub(r"\s*\{.*$", "", first_line).strip(" .:")
    summary = (cleaned or first_line)[:140]
    return f"Sorry, I hit an error: {summary}"


class NuvosOrchestrator:
    """Coordinates voice capture, Windows-MCP, custom tools, safety gate, and TTS."""

    def __init__(self, settings: NuvosSettings, events: EventBus) -> None:
        self.settings = settings
        self.events = events

        self.memory = MemoryStore(settings.memory_db)
        self.mcp = WindowsMCPBridge(settings)
        self.router = LLMRouter(settings)
        self.safety = SafetyGate()
        self.stt = LocalSTT(settings, events)
        self.tts = NeuralTTS(settings, events)
        self.macros = MacroEngine(settings.macros_file)
        self.phone_bridge = PhoneBridgeManager(settings, self.memory)
        self.registry = ToolRegistry()
        self.scheduler = ReminderScheduler(
            memory=self.memory,
            events=self.events,
            tts=self.tts,
            is_busy_fn=self.is_busy,
        )
        self.clipboard_monitor = ClipboardHistoryMonitor(self.memory)

        self.wake_word = WakeWordListener(
            settings=settings,
            stt=self.stt,
            on_wake=self.handle_wake_trigger,
            is_busy_fn=self.is_busy,
        )

        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._run_event_loop,
            name="nuvos-async-loop",
            daemon=True,
        )
        self._cancel_event = threading.Event()
        self._busy_lock = threading.Lock()
        self._busy = False
        self._history: list[dict[str, Any]] = []
        self._started = False
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._on_wake_popup: Callable[[], None] | None = None

    def set_on_wake_popup(self, callback: Callable[[], None] | None) -> None:
        """Register a UI callback invoked to pop NUVOS to the foreground on wake."""
        self._on_wake_popup = callback

    def is_busy(self) -> bool:
        with self._busy_lock:
            return self._busy or self.stt.is_recording or self.tts.is_speaking

    def _set_busy(self, flag: bool) -> None:
        with self._busy_lock:
            self._busy = flag

    def _run_event_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(
        self,
        connect_mcp: bool = True,
        preload_stt: bool = True,
        wait_for_mcp: bool = True,
    ) -> None:
        """Start the background asyncio loop, register tools, and connect Windows-MCP."""
        if self._started:
            return
        self._loop_thread.start()
        self._register_custom_tools()

        if connect_mcp:
            fut = asyncio.run_coroutine_threadsafe(self._connect_mcp_safe(), self._loop)
            if wait_for_mcp:
                try:
                    fut.result(timeout=25.0)
                except Exception as exc:
                    logger.warning("Windows-MCP initial connection deferred: %s", exc)

        if preload_stt:
            self.stt.preload_async()

        if self.settings.wake_word_enabled:
            self.wake_word.start()

        self.scheduler.start()
        self.clipboard_monitor.start()
        self._started = True
        self.events.set_state(AgentState.IDLE, detail="NUVOS • Idle")

    def shutdown(self) -> None:
        """Cleanly stop wake word, audio, Windows-MCP, and asyncio loop."""
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        logger.info("Shutting down NUVOS orchestrator...")
        self.stop_all()
        self.scheduler.stop()
        self.clipboard_monitor.stop()
        self.wake_word.stop()
        self.phone_bridge.stop()
        if self._loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(self.mcp.disconnect(), self._loop)
                fut.result(timeout=5.0)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop_thread.join(timeout=2.0)

    def _register_custom_tools(self) -> None:
        self.registry.register_many(build_system_tools())
        self.registry.register_many(build_diagnostics_tools())
        self.registry.register_many(build_scheduler_tools(self.memory))
        self.registry.register_many(build_vision_tools(self.router))
        self.registry.register_many(build_workspace_tools(self.memory))
        self.registry.register_many(build_clipboard_tools(self.memory))
        self.registry.register_many(build_web_tools(mcp_bridge=self.mcp))
        self.registry.register_many(build_memory_tools(self.memory))
        self.registry.register_many(
            build_phone_tools(self.settings, self.memory, bridge_manager=self.phone_bridge)
        )
        self.registry.register_many(
            build_whatsapp_tools(
                self.settings,
                self.memory,
                mcp_bridge=self.mcp,
                phone_bridge=self.phone_bridge,
            )
        )
        self.registry.register_many(
            build_macro_tools(
                self.macros,
                safety=self.safety,
                tts=self.tts,
                stt=self.stt,
                events=self.events,
                confirm_timeout=self.settings.safety_confirm_timeout,
            )
        )

    async def _connect_mcp_safe(self) -> None:
        try:
            mcp_tools = await self.mcp.connect()
            self.registry.register_mcp_tools(mcp_tools, self.mcp)
            total = len(self.registry.tools)
            custom = max(0, total - len(mcp_tools))
            logger.info(
                "ToolRegistry ready: %d total tools (%d Windows-MCP).",
                total,
                len(mcp_tools),
            )
            self.events.emit_activity(
                ActivityEvent(
                    kind="system",
                    title="Windows-MCP Ready",
                    body=f"Connected to Windows-MCP ({len(mcp_tools)} OS tools + {custom} custom tools ready).",
                    status="ok",
                )
            )
        except Exception as exc:
            logger.error("Failed to connect to Windows-MCP: %s", exc)
            self.events.emit_activity(
                ActivityEvent(
                    kind="system",
                    title="Windows-MCP Offline",
                    body=f"Using local custom tools only ({exc}).",
                    status="error",
                )
            )

    def set_llm_provider(self, provider: Literal["gemini", "ollama"]) -> None:
        self.router.set_provider(provider)
        self.events.emit_log(f"Switched LLM provider to {provider}.")
        self.events.emit_activity(
            ActivityEvent(
                kind="system",
                title="Brain Switched",
                body=f"Active LLM provider set to {provider.title()}.",
                status="ok",
            )
        )

    def update_gemini_config(self, api_key: str = "", model: str = "") -> str:
        """Persist and apply a new Gemini API key and/or primary model without restart."""
        clean_key = (api_key or "").strip()
        clean_model = (model or "").strip()
        updates: dict[str, str] = {}
        if clean_key:
            updates["GEMINI_API_KEY"] = clean_key
        if clean_model:
            updates["GEMINI_MODEL"] = clean_model
        if updates:
            _update_env_file(self.settings.root_dir / ".env", updates)
            self.router.update_gemini_config(api_key=clean_key, model=clean_model)
            if self.router.provider != "gemini":
                self.router.set_provider("gemini")
        msg = f"Model: {self.router.active_gemini_model}" + (
            " (API key updated)" if clean_key else ""
        )
        if updates:
            self.events.emit_activity(
                ActivityEvent(
                    kind="system",
                    title="Gemini Settings Updated",
                    body=msg,
                    status="ok",
                )
            )
        return msg

    def toggle_wake_word(self) -> bool:
        return self.wake_word.toggle()

    def resolve_confirmation(self, approved: bool) -> None:
        """Resolve a pending UI/voice safety confirmation prompt."""
        self.safety.resolve_ui_confirmation(approved)
        if not approved:
            self.tts.stop()
            self.stt.stop_recording()

    def set_live_status(
        self,
        activity: str,
        duration_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Update owner's live status for phone calls and memory context."""
        status = self.memory.set_owner_status(
            activity=activity,
            duration_minutes=duration_minutes,
        )
        desc = (
            f"Status set to {status['activity']}"
            + (f" until {status['until_local']}" if status.get("until_local") else "")
            if status.get("busy")
            else "Status set to available"
        )
        self.events.emit_activity(
            ActivityEvent(
                kind="system",
                title="Live Status Updated",
                body=desc,
                status="ok",
            )
        )
        return status

    def get_dashboard_info(self) -> dict[str, Any]:
        """Return live telemetry snapshot for the Command Center UI."""
        mcp_count = len(self.mcp.tools) if self.mcp.is_connected else 0
        total_count = len(self.registry.tools)
        model_name = (
            self.settings.ollama_model
            if self.router.provider == "ollama"
            else self.router.active_gemini_model
        )
        return {
            "mcp_connected": self.mcp.is_connected,
            "mcp_tool_count": mcp_count,
            "total_tool_count": total_count,
            "provider": self.router.provider,
            "model": model_name,
            "owner_name": self.settings.owner_name,
            "owner_status": self.memory.get_owner_status(),
            "wake_enabled": self.wake_word.is_enabled,
        }

    def stop_all(self) -> None:
        """Immediately halt TTS playback, active recording, and any running tool loop."""
        self._cancel_event.set()
        self.safety.resolve_ui_confirmation(False)
        self.stt.stop_recording()
        self.tts.stop()
        self.events.set_state(AgentState.IDLE, detail="NUVOS • Idle")

    def toggle_listening(self) -> None:
        """Push-to-talk toggle bound to Ctrl+Space or HUD mic button."""
        if self.stt.is_recording:
            logger.info("Push-to-talk stopped recording; transcribing...")
            self.stt.stop_recording()
            return
        if self.tts.is_speaking:
            self.tts.stop()
            deadline = time.monotonic() + 0.5
            while self.is_busy() and time.monotonic() < deadline:
                time.sleep(0.02)
        if self.is_busy():
            logger.info("Agent currently busy; ignoring toggle.")
            return
        self.start_voice_turn()

    @staticmethod
    def _play_wake_chime() -> None:
        """Play a brief, gentle two-tone rising chime without blocking."""
        try:
            import numpy as np
            import sounddevice as sd

            sr = 16000
            t1 = np.linspace(0.0, 0.085, int(sr * 0.085), endpoint=False, dtype=np.float32)
            t2 = np.linspace(0.0, 0.11, int(sr * 0.11), endpoint=False, dtype=np.float32)
            env1 = np.sin(np.pi * t1 / 0.085)
            env2 = np.sin(np.pi * t2 / 0.11)
            tone1 = 0.16 * env1 * np.sin(2.0 * np.pi * 660.0 * t1)
            tone2 = 0.18 * env2 * np.sin(2.0 * np.pi * 880.0 * t2)
            chime = np.concatenate([tone1, tone2]).astype(np.float32)
            sd.play(chime, samplerate=sr, blocking=False)
        except Exception:
            pass

    def handle_wake_trigger(self, command_text: str = "") -> None:
        """Handle wake word detection: pop up UI, play chime, and run or listen."""
        if self.is_busy():
            return
        if self._on_wake_popup is not None:
            try:
                self._on_wake_popup()
            except Exception as exc:
                logger.debug("Wake popup callback error: %s", exc)
        self._play_wake_chime()
        cmd = (command_text or "").strip()
        if cmd:
            spoken_hint = "ur" if self.stt.last_detected_language in {"ur", "hi"} else ""
            logger.info("Executing one-breath wake command: %r", cmd)
            self.events.emit_activity(
                ActivityEvent(
                    kind="system",
                    title="Wake Word Detected",
                    body=f"Wake triggered -> {cmd}",
                    status="ok",
                )
            )
            self.handle_user_text(cmd, speak_reply=True, spoken_language_hint=spoken_hint)
            return
        self.events.emit_activity(
            ActivityEvent(
                kind="system",
                title="Wake Word Detected",
                body="Listening for your command...",
                status="ok",
            )
        )
        self.start_voice_turn()

    def start_voice_turn(self) -> None:
        """Start capturing a voice command in a worker thread."""
        if self.is_busy():
            return
        self._cancel_event.clear()
        threading.Thread(
            target=self._voice_turn_worker,
            name="nuvos-voice-turn",
            daemon=True,
        ).start()

    def _voice_turn_worker(self) -> None:
        self._set_busy(True)
        try:
            self.wake_word.wait_mic_released(timeout=0.35)
            transcript = self.stt.record_and_transcribe(
                max_seconds=20.0,
                silence_timeout=1.4,
                cancel_event=self._cancel_event,
            )
            if not transcript:
                if not self._cancel_event.is_set():
                    if self.stt.last_capture_issue == "muted":
                        self.events.emit_activity(
                            ActivityEvent(
                                kind="system",
                                title="Microphone Muted",
                                body=self.stt.last_capture_detail
                                or "Your Windows microphone is muted. Press your mic-mute key or unmute it in Windows Sound Settings.",
                                status="error",
                            )
                        )
                    else:
                        self.events.emit_activity(
                            ActivityEvent(
                                kind="system",
                                title="No speech detected",
                                body=self.stt.last_capture_detail
                                or "Nothing heard — check your Windows microphone input or speak slightly closer before stopping.",
                                status="ok",
                            )
                        )
                self.events.set_state(AgentState.IDLE)
                return
            if self._cancel_event.is_set():
                self.events.set_state(AgentState.IDLE)
                return
            spoken_hint = "ur" if self.stt.last_detected_language in {"ur", "hi"} else ""
            self._process_text_blocking(
                transcript,
                speak_reply=True,
                spoken_language_hint=spoken_hint,
            )
        finally:
            self._set_busy(False)
            if not self.tts.is_speaking:
                self.events.set_state(AgentState.IDLE)

    def handle_user_text(
        self,
        text: str,
        speak_reply: bool = True,
        spoken_language_hint: str = "",
    ) -> None:
        """Submit a text command asynchronously (from UI dialog or CLI)."""
        if not text.strip():
            return
        self._cancel_event.clear()
        threading.Thread(
            target=self._text_turn_worker,
            args=(text.strip(), speak_reply, spoken_language_hint),
            name="nuvos-text-turn",
            daemon=True,
        ).start()

    def _text_turn_worker(
        self,
        text: str,
        speak_reply: bool,
        spoken_language_hint: str = "",
    ) -> None:
        self._set_busy(True)
        try:
            self._process_text_blocking(
                text,
                speak_reply=speak_reply,
                spoken_language_hint=spoken_language_hint,
            )
        finally:
            self._set_busy(False)
            self.events.set_state(AgentState.IDLE)

    def process_text_sync(self, text: str, speak_reply: bool = False) -> str:
        """Run a text command synchronously and return the final assistant text."""
        self._cancel_event.clear()
        self._set_busy(True)
        try:
            return self._process_text_blocking(text, speak_reply=speak_reply)
        finally:
            self._set_busy(False)
            self.events.set_state(AgentState.IDLE)

    def _process_text_blocking(
        self,
        user_text: str,
        speak_reply: bool,
        spoken_language_hint: str = "",
    ) -> str:
        stream_speaker = (
            self.tts.create_stream_speaker(cancel_event=self._cancel_event)
            if speak_reply
            else None
        )
        fut = asyncio.run_coroutine_threadsafe(
            self._run_agent_loop(
                user_text,
                stream_speaker=stream_speaker,
                spoken_language_hint=spoken_language_hint,
            ),
            self._loop,
        )
        reply = fut.result(timeout=180.0)
        if stream_speaker is not None:
            if stream_speaker.has_streamed and not stream_speaker._aborted.is_set():
                stream_speaker.finish()
                return reply
            if stream_speaker.has_streamed:
                stream_speaker.abort()
        if speak_reply and reply and not self._cancel_event.is_set():
            self.tts.speak_blocking(reply, cancel_event=self._cancel_event)
        return reply

    def _record_turn(self, user_text: str, final_text: str) -> None:
        self._history.append({"role": "user", "content": user_text})
        self._history.append({"role": "assistant", "content": final_text})
        max_items = self.settings.history_turns * 2
        if len(self._history) > max_items:
            self._history = self._history[-max_items:]

    async def _execute_single_tool(
        self, tool_name: str, tool_args: dict[str, Any]
    ) -> str:
        """Run safety check + execute one registered tool with UI timeline events."""
        ev_id = uuid.uuid4().hex[:10]
        args_str = json.dumps(tool_args, ensure_ascii=False) if tool_args else "{}"
        if len(args_str) > 140:
            args_str = args_str[:137] + "..."

        decision = self.safety.classify(tool_name, tool_args)
        if decision.tier == SafetyTier.DESTRUCTIVE:
            approved = await asyncio.to_thread(
                self.safety.request_confirmation,
                decision,
                self.tts,
                self.stt,
                self.events,
                self.settings.safety_confirm_timeout,
                self._cancel_event,
            )
            if not approved:
                cancel_msg = (
                    f"Action '{tool_name}' was cancelled because the user "
                    "did not confirm within the safety window."
                )
                self.events.emit_activity(
                    ActivityEvent(
                        kind="tool_done",
                        title=tool_name,
                        body=cancel_msg,
                        status="cancelled",
                        event_id=ev_id,
                    )
                )
                return cancel_msg

        self.events.set_state(
            AgentState.EXECUTING,
            detail=f"Executing: {tool_name}",
            tool_name=tool_name,
        )
        self.events.emit_activity(
            ActivityEvent(
                kind="tool_start",
                title=tool_name,
                body=args_str,
                status="running",
                event_id=ev_id,
            )
        )
        output = await self.registry.execute(tool_name, tool_args)
        is_err = output.lower().startswith("error")
        preview = output.replace("\r", " ").replace("\n", " ").strip()
        if len(preview) > 220:
            preview = preview[:217] + "..."
        self.events.emit_activity(
            ActivityEvent(
                kind="tool_done",
                title=tool_name,
                body=preview,
                status="error" if is_err else "ok",
                event_id=ev_id,
            )
        )
        return output

    async def _run_agent_loop(
        self,
        user_text: str,
        stream_speaker: SentenceStreamSpeaker | None = None,
        spoken_language_hint: str = "",
    ) -> str:
        self.events.emit_activity(
            ActivityEvent(kind="user", title="You", body=user_text, status="ok")
        )

        # Zero-latency local fast-path for common greetings, time/date, hardware, macros, phone ring
        fp = (
            None
            if spoken_language_hint
            else match_fast_path(
                user_text=user_text,
                owner_name=self.settings.owner_name,
                registry=self.registry,
                macros=self.macros,
            )
        )
        if fp is not None:
            if fp.direct_reply:
                final_text = fp.direct_reply
            else:
                outputs: list[str] = []
                for t_name, t_args in fp.tool_calls:
                    if self._cancel_event.is_set():
                        final_text = "Cancelled."
                        break
                    outputs.append(await self._execute_single_tool(t_name, t_args))
                else:
                    final_text = " ".join(o.strip() for o in outputs if o and o.strip()) or "Done."

            self.events.emit_activity(
                ActivityEvent(
                    kind="assistant",
                    title="NUVOS",
                    body=final_text,
                    status="ok",
                )
            )
            self._record_turn(user_text, final_text)
            return final_text

        self.events.set_state(
            AgentState.THINKING,
            detail="Thinking...",
            transcript=user_text,
        )

        # Ensure MCP is connected if possible
        if not self.mcp.is_connected:
            await self._connect_mcp_safe()

        system_prompt = build_system_prompt(
            memory_summary=self.memory.get_context_summary(),
            macro_names=self.macros.list_macro_names(),
            spoken_language_hint=spoken_language_hint,
        )

        turn_messages: list[dict[str, Any]] = list(
            self._history[-(self.settings.history_turns * 2) :]
        )
        turn_messages.append({"role": "user", "content": user_text})

        tools_schema = self.registry.select_schemas_for_query(
            user_text, has_history=bool(self._history)
        )
        final_text = ""
        final_event_id = ""

        try:
            for step in range(self.settings.max_tool_steps):
                if self._cancel_event.is_set():
                    final_text = "Cancelled."
                    break

                self.events.set_state(
                    AgentState.THINKING,
                    detail="Thinking...",
                    transcript=user_text,
                )
                step_event_id = uuid.uuid4().hex[:10]
                streamed_buf: list[str] = []

                def _on_chunk(
                    chunk: str,
                    _buf: list[str] = streamed_buf,
                    _ev: str = step_event_id,
                ) -> None:
                    if self._cancel_event.is_set() or not chunk:
                        return
                    _buf.append(chunk)
                    self.events.emit_activity(
                        ActivityEvent(
                            kind="assistant",
                            title="NUVOS",
                            body="".join(_buf).strip(),
                            status="running",
                            event_id=_ev,
                        )
                    )
                    if stream_speaker is not None:
                        stream_speaker.push_text(chunk)

                response = await self.router.chat_turn(
                    system_prompt=system_prompt,
                    messages=turn_messages,
                    tools=tools_schema,
                    on_text_chunk=_on_chunk,
                )

                if not response.tool_calls:
                    final_text = response.text or "".join(streamed_buf).strip() or "Done."
                    if streamed_buf:
                        final_event_id = step_event_id
                    break

                if stream_speaker is not None and stream_speaker.has_streamed:
                    stream_speaker.abort()

                turn_messages.append(
                    {
                        "role": "assistant",
                        "content": response.text,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "name": tc.name,
                                "arguments": tc.arguments,
                            }
                            for tc in response.tool_calls
                        ],
                        "raw_content": response.raw_content,
                    }
                )

                results_payload: list[dict[str, Any]] = []
                for tc in response.tool_calls:
                    if self._cancel_event.is_set():
                        final_text = "Cancelled."
                        break
                    output = await self._execute_single_tool(tc.name, tc.arguments)
                    results_payload.append(
                        {"id": tc.id, "name": tc.name, "output": output}
                    )

                if self._cancel_event.is_set():
                    final_text = "Cancelled."
                    break

                turn_messages.append(
                    {"role": "tool_results", "results": results_payload}
                )
            else:
                final_text = "I completed the maximum number of steps for this request."
        except Exception as exc:
            logger.exception("Agent loop error")
            if stream_speaker is not None:
                stream_speaker.abort()
            err_msg = _format_friendly_error(exc)
            self.events.set_state(AgentState.ERROR, detail=err_msg[:80])
            self.events.emit_activity(
                ActivityEvent(
                    kind="assistant",
                    title="NUVOS",
                    body=err_msg,
                    status="error",
                )
            )
            return err_msg

        self.events.emit_activity(
            ActivityEvent(
                kind="assistant",
                title="NUVOS",
                body=final_text,
                status="ok",
                event_id=final_event_id,
            )
        )
        self._record_turn(user_text, final_text)
        return final_text
