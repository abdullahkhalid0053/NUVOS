"""Full-duplex Twilio & Mobile WebSocket <-> Gemini Live (gemini-4-live) voice bridge."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import subprocess
import threading
import time
import uuid
import warnings
from dataclasses import dataclass, field
from typing import Any, Callable
from xml.sax.saxutils import escape as xml_escape

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop

from google import genai
from google.genai import types
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
import uvicorn

from config.settings import NuvosSettings, get_settings
from core.memory import MemoryStore
from server.mobile_call_ui import render_mobile_call_html
from server.phone_prompts import (
    CallMode,
    CallSessionContext,
    build_opening_trigger,
    build_phone_system_prompt,
)

logger = logging.getLogger("nuvos.phone_bridge")

WARM_LIVE_VOICES = {
    "Zephyr",
    "Puck",
    "Charon",
    "Kore",
    "Fenrir",
    "Leda",
    "Orus",
    "Aoede",
    "Callirrhoe",
    "Autonoe",
    "Enceladus",
    "Iapetus",
    "Umbriel",
    "Algieba",
    "Despina",
    "Erinome",
    "Algenib",
    "Rasalgethi",
    "Laomedeia",
    "Achernar",
    "Alnilam",
    "Schedar",
    "Gacrux",
    "Pulcherrima",
    "Achird",
    "Zubenelgenubi",
    "Vindemiatrix",
    "Sadachbia",
    "Sadaltager",
    "Sulafat",
}


class AudioTranscoder:
    """Stateful μ-law 8 kHz <-> PCM16 16 kHz / 24 kHz audio transcoder for Twilio & Gemini Live."""

    def __init__(self) -> None:
        self._in_ratecv_state: Any = None
        self._out_ratecv_state: Any = None

    def twilio_ulaw_to_gemini_pcm16k(self, ulaw_bytes: bytes) -> bytes:
        """Convert 8 kHz 8-bit μ-law from Twilio into 16 kHz 16-bit PCM for Gemini Live."""
        if not ulaw_bytes:
            return b""
        pcm8k = audioop.ulaw2lin(ulaw_bytes, 2)
        pcm16k, self._in_ratecv_state = audioop.ratecv(
            pcm8k, 2, 1, 8000, 16000, self._in_ratecv_state
        )
        return pcm16k

    def gemini_pcm24k_to_twilio_ulaw(self, pcm24k_bytes: bytes) -> bytes:
        """Convert 24 kHz 16-bit PCM from Gemini Live into 8 kHz 8-bit μ-law for Twilio."""
        if not pcm24k_bytes:
            return b""
        # Ensure even byte count for 16-bit samples
        if len(pcm24k_bytes) % 2 == 1:
            pcm24k_bytes = pcm24k_bytes[:-1]
        if not pcm24k_bytes:
            return b""
        pcm8k, self._out_ratecv_state = audioop.ratecv(
            pcm24k_bytes, 2, 1, 24000, 8000, self._out_ratecv_state
        )
        return audioop.lin2ulaw(pcm8k, 2)


@dataclass
class _StoredContext:
    ctx: CallSessionContext
    created_at: float


class CallContextStore:
    """Thread-safe ephemeral store passing call context from REST/tools to Twilio WS."""

    def __init__(self, ttl_seconds: float = 900.0) -> None:
        self._lock = threading.Lock()
        self._by_token: dict[str, _StoredContext] = {}
        self._ttl_seconds = ttl_seconds

    def put(self, ctx: CallSessionContext, token: str | None = None) -> str:
        tok = token or uuid.uuid4().hex
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._by_token[tok] = _StoredContext(ctx=ctx, created_at=now)
        return tok

    def get(self, token: str) -> CallSessionContext | None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            item = self._by_token.get(token)
            return item.ctx if item else None

    def _prune_locked(self, now: float) -> None:
        expired = [
            tok
            for tok, item in self._by_token.items()
            if (now - item.created_at) > self._ttl_seconds
        ]
        for tok in expired:
            self._by_token.pop(tok, None)


def _phone_tool_declarations() -> list[types.FunctionDeclaration]:
    """In-call Gemini Live tools for saving messages, urgent alerts, and checking live status."""
    return [
        types.FunctionDeclaration(
            name="save_caller_message",
            description=(
                "Save a concise note for the owner summarizing who called and what message they left."
            ),
            parameters={
                "type": "OBJECT",
                "properties": {
                    "caller_name": {
                        "type": "STRING",
                        "description": "Name of the person on the call.",
                    },
                    "summary": {
                        "type": "STRING",
                        "description": "Short natural summary of what they said or need.",
                    },
                    "details": {
                        "type": "STRING",
                        "description": "Optional extra details or callback time.",
                    },
                },
                "required": ["caller_name", "summary"],
            },
        ),
        types.FunctionDeclaration(
            name="flag_urgent_callback",
            description=(
                "Flag the call as urgent and notify the owner immediately so they call back ASAP."
            ),
            parameters={
                "type": "OBJECT",
                "properties": {
                    "caller_name": {
                        "type": "STRING",
                        "description": "Name of the caller requesting an urgent callback.",
                    },
                    "reason": {
                        "type": "STRING",
                        "description": "Why the call is urgent.",
                    },
                },
                "required": ["caller_name", "reason"],
            },
        ),
        types.FunctionDeclaration(
            name="get_owner_live_status",
            description="Check the owner's latest live status and availability in memory.",
            parameters={
                "type": "OBJECT",
                "properties": {},
            },
        ),
    ]


def _build_custom_vocabulary(
    ctx: CallSessionContext,
    extra_terms: list[str] | None = None,
) -> list[str]:
    """Build a deduplicated list of proper nouns (<= 100) to boost STT transcription accuracy."""
    raw_terms: list[str] = ["NUVOS", ctx.owner_name, ctx.contact_name]
    if extra_terms:
        raw_terms.extend(extra_terms)

    vocab: list[str] = []
    seen: set[str] = set()
    for term in raw_terms:
        cleaned = str(term or "").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        vocab.append(cleaned)
        if len(vocab) >= 100:
            break
    return vocab


def build_live_config(
    settings: NuvosSettings,
    ctx: CallSessionContext,
    *,
    resume_handle: str | None = None,
    custom_vocabulary: list[str] | None = None,
) -> types.LiveConnectConfig:
    """Build Gemini Live config with warm voice, sensitive VAD barge-in, and dynamic persona."""
    voice = settings.gemini_live_voice.strip()
    if voice not in WARM_LIVE_VOICES:
        voice = "Puck"

    model_name = settings.gemini_live_model.strip().lower()
    is_25_model = "2.5" in model_name
    is_4_model = "gemini-4" in model_name

    speech_kwargs: dict[str, Any] = {
        "voice_config": types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
        )
    }
    if not is_25_model and not is_4_model:
        speech_kwargs["language_code"] = "en-US"

    rt_kwargs: dict[str, Any] = {
        "automatic_activity_detection": types.AutomaticActivityDetection(
            disabled=False,
            start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
            end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
            prefix_padding_ms=max(20, int(settings.phone_vad_prefix_padding_ms)),
            silence_duration_ms=max(200, int(settings.phone_vad_silence_ms)),
        ),
        "activity_handling": types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
    }
    if is_4_model:
        rt_kwargs["turn_coverage"] = types.TurnCoverage.TURN_INCLUDES_AUDIO_ACTIVITY_AND_ALL_VIDEO

    vocab = _build_custom_vocabulary(ctx, custom_vocabulary)
    in_transcription_cfg = (
        types.AudioTranscriptionConfig(custom_vocabulary=vocab)
        if (is_4_model and vocab)
        else types.AudioTranscriptionConfig()
    )

    config_kwargs: dict[str, Any] = {
        "response_modalities": [types.Modality.AUDIO],
        "speech_config": types.SpeechConfig(**speech_kwargs),
        "temperature": 0.75,
        "realtime_input_config": types.RealtimeInputConfig(**rt_kwargs),
        "input_audio_transcription": in_transcription_cfg,
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "context_window_compression": types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
        "session_resumption": types.SessionResumptionConfig(handle=resume_handle),
        "system_instruction": build_phone_system_prompt(ctx),
        "tools": [types.Tool(function_declarations=_phone_tool_declarations())],
    }
    if is_4_model:
        config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="MINIMAL")
    if is_25_model:
        # enable_affective_dialog is supported on Gemini 2.5 Flash Live only
        config_kwargs["enable_affective_dialog"] = True

    return types.LiveConnectConfig(**config_kwargs)


def _build_function_response(
    fn_id: str | None,
    fn_name: str,
    result: dict[str, Any],
    model_name: str,
) -> types.FunctionResponse:
    """Construct a FunctionResponse with Gemini 4 non-blocking scheduling where supported."""
    kwargs: dict[str, Any] = {
        "id": fn_id,
        "name": fn_name,
        "response": result,
    }
    if "gemini-4" in model_name.lower():
        if fn_name == "save_caller_message":
            kwargs["scheduling"] = types.FunctionResponseScheduling.SILENT
        elif fn_name in {"flag_urgent_callback", "get_owner_live_status"}:
            kwargs["scheduling"] = types.FunctionResponseScheduling.WHEN_IDLE
    return types.FunctionResponse(**kwargs)


@dataclass
class _ActiveCallRecord:
    summary: str = ""
    urgent: bool = False
    transcript_lines: list[str] = field(default_factory=list)


def _send_local_urgent_toast(title: str, body: str) -> None:
    """Best-effort non-blocking desktop alert when an urgent call comes in."""
    if os.getenv("NUVOS_DISABLE_TOASTS", "").strip().lower() in {"1", "true", "yes"}:
        return
    safe_title = title.replace("'", "''")
    safe_body = body.replace("'", "''")
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$nodes = $tpl.GetElementsByTagName('text'); "
        f"$nodes.Item(0).AppendChild($tpl.CreateTextNode('{safe_title}')) | Out-Null; "
        f"$nodes.Item(1).AppendChild($tpl.CreateTextNode('{safe_body}')) | Out-Null; "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($tpl); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('NUVOS').Show($toast)"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def execute_phone_tool(
    name: str,
    args: dict[str, Any],
    memory: MemoryStore,
    ctx: CallSessionContext,
    record: _ActiveCallRecord,
) -> dict[str, Any]:
    """Execute an in-call tool requested by Gemini Live."""
    if name == "save_caller_message":
        caller = str(args.get("caller_name") or ctx.contact_name or "Caller").strip()
        summary = str(args.get("summary") or "").strip()
        details = str(args.get("details") or "").strip()
        full_note = f"From {caller}: {summary}" + (f" ({details})" if details else "")
        memory.add_note("phone_message", full_note)
        record.summary = full_note
        if not ctx.contact_name:
            ctx.contact_name = caller
        logger.info("Saved caller message: %s", full_note)
        return {"ok": True, "saved": full_note}

    if name == "flag_urgent_callback":
        caller = str(args.get("caller_name") or ctx.contact_name or "Caller").strip()
        reason = str(args.get("reason") or "Urgent callback requested").strip()
        note_text = f"URGENT from {caller} ({ctx.phone_number or 'unknown'}): {reason}"
        memory.add_note("urgent_callback", note_text)
        record.urgent = True
        record.summary = note_text
        if not ctx.contact_name:
            ctx.contact_name = caller
        _send_local_urgent_toast("NUVOS Urgent Call", note_text)
        logger.warning("Urgent callback flagged: %s", note_text)
        return {"ok": True, "flagged": True, "note": note_text}

    if name == "get_owner_live_status":
        status = memory.get_owner_status()
        return {"ok": True, "status": status}

    return {"ok": False, "error": f"Unknown tool: {name}"}


class _BaseGeminiLiveSession:
    """Shared Gemini Live session lifecycle, resumption, go_away reconnect, and tool handling."""

    def __init__(
        self,
        websocket: WebSocket,
        settings: NuvosSettings,
        memory: MemoryStore,
        context_store: CallContextStore,
        session_factory: Callable[[str, types.LiveConnectConfig], Any] | None = None,
    ) -> None:
        self.ws = websocket
        self.settings = settings
        self.memory = memory
        self.context_store = context_store
        self.session_factory = session_factory
        self.record = _ActiveCallRecord()
        self.ctx = CallSessionContext(owner_name=settings.owner_name)
        self._resume_handle: str | None = None
        self._cancelled_tool_ids: set[str] = set()
        self._go_away_requested = False
        self._live_cm: Any = None
        self._gemini_session: Any = None

    def _default_session_cm(self, model: str, config: types.LiveConnectConfig) -> Any:
        if not self.settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured for Gemini Live.")
        client = genai.Client(
            api_key=self.settings.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )
        return client.aio.live.connect(model=model, config=config)

    def _build_session_config(
        self, resume_handle: str | None = None
    ) -> types.LiveConnectConfig:
        try:
            contact_names = [
                str(c.get("display_name") or "")
                for c in self.memory.list_contacts()
            ]
        except Exception:
            contact_names = []
        return build_live_config(
            self.settings,
            self.ctx,
            resume_handle=resume_handle,
            custom_vocabulary=contact_names,
        )

    async def _open_live_session(self, resume_handle: str | None = None) -> Any:
        live_config = self._build_session_config(resume_handle=resume_handle)
        factory = self.session_factory or self._default_session_cm
        live_cm = factory(self.settings.gemini_live_model, live_config)
        gemini_session = await live_cm.__aenter__()
        self._live_cm = live_cm
        self._gemini_session = gemini_session
        return gemini_session

    async def _close_live_session(self) -> None:
        live_cm = self._live_cm
        self._live_cm = None
        self._gemini_session = None
        if live_cm is not None:
            try:
                await live_cm.__aexit__(None, None, None)
            except Exception:
                pass

    def _handle_control_messages(self, msg: Any) -> None:
        sru = getattr(msg, "session_resumption_update", None)
        if sru is not None and getattr(sru, "resumable", False):
            new_handle = getattr(sru, "new_handle", None)
            if new_handle:
                self._resume_handle = str(new_handle)

        go_away = getattr(msg, "go_away", None)
        if go_away is not None:
            time_left = getattr(go_away, "time_left", None)
            logger.warning(
                "Gemini Live go_away received (time_left=%s, resumable=%s).",
                time_left,
                bool(self._resume_handle),
            )
            self._go_away_requested = True

        tcc = getattr(msg, "tool_call_cancellation", None)
        if tcc is not None:
            ids = getattr(tcc, "ids", None) or []
            for tid in ids:
                if tid is not None:
                    self._cancelled_tool_ids.add(str(tid))
            if ids:
                logger.info("Gemini Live cancelled tool calls: %s", list(ids))

    async def _handle_tool_calls(self, msg: Any, gemini_session: Any) -> None:
        tool_call = getattr(msg, "tool_call", None)
        if not (tool_call and getattr(tool_call, "function_calls", None)):
            return
        responses: list[types.FunctionResponse] = []
        for fc in tool_call.function_calls:
            fn_name = str(getattr(fc, "name", "") or "")
            fn_args = dict(getattr(fc, "args", None) or {})
            fn_id = getattr(fc, "id", None)
            if fn_id is not None and str(fn_id) in self._cancelled_tool_ids:
                logger.info("Skipping cancelled tool call %s (%s).", fn_name, fn_id)
                continue
            result = execute_phone_tool(
                fn_name, fn_args, self.memory, self.ctx, self.record
            )
            responses.append(
                _build_function_response(
                    fn_id, fn_name, result, self.settings.gemini_live_model
                )
            )
        if responses:
            await gemini_session.send_tool_response(function_responses=responses)

    async def _maybe_reconnect_on_go_away(self, stop_event: asyncio.Event) -> bool:
        if not (self._go_away_requested and self._resume_handle and not stop_event.is_set()):
            return False
        self._go_away_requested = False
        resume_handle = self._resume_handle
        logger.info("Reconnecting Gemini Live session via resumption handle...")
        await self._close_live_session()
        try:
            await self._open_live_session(resume_handle=resume_handle)
            return True
        except Exception as exc:
            logger.error("Failed to resume Gemini Live session: %s", exc)
            return False


class TwilioGeminiBridgeSession(_BaseGeminiLiveSession):
    """Bridges one Twilio Media Stream WebSocket with one Gemini Live session."""

    def __init__(
        self,
        websocket: WebSocket,
        settings: NuvosSettings,
        memory: MemoryStore,
        context_store: CallContextStore,
        session_factory: Callable[[str, types.LiveConnectConfig], Any] | None = None,
    ) -> None:
        super().__init__(
            websocket=websocket,
            settings=settings,
            memory=memory,
            context_store=context_store,
            session_factory=session_factory,
        )
        self.transcoder = AudioTranscoder()
        self.stream_sid = ""

    def _resolve_context_from_start(self, start_obj: dict[str, Any]) -> CallSessionContext:
        custom = start_obj.get("customParameters") or {}
        token = str(custom.get("token") or "").strip()
        stored = self.context_store.get(token) if token else None

        if stored is not None:
            ctx = stored
        else:
            mode_raw = str(custom.get("mode") or CallMode.INBOUND_BUSY.value).strip()
            try:
                mode = CallMode(mode_raw)
            except ValueError:
                mode = CallMode.INBOUND_BUSY
            ctx = CallSessionContext(
                mode=mode,
                owner_name=self.settings.owner_name,
                contact_name=str(custom.get("contact_name") or "").strip(),
                phone_number=str(custom.get("from_number") or "").strip(),
                purpose=str(custom.get("purpose") or "").strip(),
                call_sid=str(start_obj.get("callSid") or custom.get("call_sid") or "").strip(),
            )

        if start_obj.get("callSid") and not ctx.call_sid:
            ctx.call_sid = str(start_obj["callSid"])

        # Always refresh live memory context at the moment the call connects
        ctx.live_context = self.memory.build_phone_context(
            owner_name=ctx.owner_name or self.settings.owner_name,
            phone_number=ctx.phone_number,
            contact_name=ctx.contact_name,
        )
        matched_contact = ctx.live_context.get("contact")
        if isinstance(matched_contact, dict) and not ctx.contact_name:
            ctx.contact_name = str(matched_contact.get("display_name") or "")
        return ctx

    async def run(self) -> None:
        await self.ws.accept()
        recv_task: asyncio.Task[None] | None = None
        stop_event = asyncio.Event()

        try:
            while not stop_event.is_set():
                raw_text = await self.ws.receive_text()
                event_msg = json.loads(raw_text)
                event_type = event_msg.get("event")

                if event_type == "connected":
                    continue

                if event_type == "start":
                    start_obj = event_msg.get("start") or {}
                    self.stream_sid = str(start_obj.get("streamSid") or "")
                    self.ctx = self._resolve_context_from_start(start_obj)
                    gemini_session = await self._open_live_session()

                    recv_task = asyncio.create_task(
                        self._gemini_to_twilio_loop(stop_event)
                    )

                    await gemini_session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=build_opening_trigger(self.ctx))],
                        ),
                        turn_complete=True,
                    )

                elif event_type == "media" and self._gemini_session is not None:
                    media = event_msg.get("media") or {}
                    payload = media.get("payload")
                    if payload:
                        ulaw_bytes = base64.b64decode(payload)
                        pcm16k = self.transcoder.twilio_ulaw_to_gemini_pcm16k(ulaw_bytes)
                        if pcm16k:
                            await self._gemini_session.send_realtime_input(
                                audio=types.Blob(
                                    data=pcm16k,
                                    mime_type="audio/pcm;rate=16000",
                                )
                            )

                elif event_type == "stop":
                    stop_event.set()
                    break

        except WebSocketDisconnect:
            logger.info("Twilio WebSocket disconnected (stream=%s).", self.stream_sid)
        except Exception as exc:
            logger.exception("Phone bridge WebSocket error: %s", exc)
        finally:
            stop_event.set()
            if recv_task is not None:
                recv_task.cancel()
                try:
                    await recv_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            await self._close_live_session()
            self._persist_call_log()

    async def _gemini_to_twilio_loop(self, stop_event: asyncio.Event) -> None:
        try:
            while not stop_event.is_set() and self._gemini_session is not None:
                gemini_session = self._gemini_session
                yielded_any = False
                async for msg in gemini_session.receive():
                    yielded_any = True
                    if stop_event.is_set():
                        break

                    self._handle_control_messages(msg)

                    sc = getattr(msg, "server_content", None)
                    if sc is not None:
                        interrupted = bool(getattr(sc, "interrupted", False))
                        if interrupted and self.stream_sid:
                            await self.ws.send_json(
                                {"event": "clear", "streamSid": self.stream_sid}
                            )

                        in_tr = getattr(sc, "input_transcription", None)
                        if in_tr and getattr(in_tr, "text", None):
                            self.record.transcript_lines.append(
                                f"Caller: {in_tr.text.strip()}"
                            )

                        if not interrupted:
                            out_tr = getattr(sc, "output_transcription", None)
                            if out_tr and getattr(out_tr, "text", None):
                                self.record.transcript_lines.append(
                                    f"NUVOS: {out_tr.text.strip()}"
                                )

                            model_turn = getattr(sc, "model_turn", None)
                            if model_turn and getattr(model_turn, "parts", None):
                                for part in model_turn.parts:
                                    inline = getattr(part, "inline_data", None)
                                    audio_data = getattr(inline, "data", None) if inline else None
                                    if audio_data and self.stream_sid:
                                        ulaw = self.transcoder.gemini_pcm24k_to_twilio_ulaw(
                                            audio_data
                                        )
                                        if ulaw:
                                            b64 = base64.b64encode(ulaw).decode("ascii")
                                            await self.ws.send_json(
                                                {
                                                    "event": "media",
                                                    "streamSid": self.stream_sid,
                                                    "media": {"payload": b64},
                                                }
                                            )

                    await self._handle_tool_calls(msg, gemini_session)

                if self._go_away_requested and await self._maybe_reconnect_on_go_away(stop_event):
                    continue
                if not yielded_any:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Gemini receive loop ended: %s", exc)

    def _persist_call_log(self) -> None:
        if not self.stream_sid and not self.ctx.call_sid and not self.record.transcript_lines:
            return
        direction = (
            "inbound" if self.ctx.mode == CallMode.INBOUND_BUSY else "outbound"
        )
        summary = self.record.summary or self.ctx.purpose or (
            f"{direction} call ({self.ctx.mode.value})"
        )
        transcript = "\n".join(self.record.transcript_lines)
        try:
            self.memory.log_call(
                call_sid=self.ctx.call_sid or self.stream_sid,
                direction=direction,
                contact_name=self.ctx.contact_name,
                phone_number=self.ctx.phone_number,
                summary=summary,
                urgent=self.record.urgent,
                transcript=transcript,
            )
        except Exception as exc:
            logger.error("Failed to persist call log: %s", exc)


class MobileGeminiBridgeSession(_BaseGeminiLiveSession):
    """Full-duplex WebSocket bridge for NUVOS's mobile /call UI <-> Gemini Live."""

    def __init__(
        self,
        websocket: WebSocket,
        settings: NuvosSettings,
        memory: MemoryStore,
        context_store: CallContextStore,
        session_factory: Callable[[str, types.LiveConnectConfig], Any] | None = None,
    ) -> None:
        super().__init__(
            websocket=websocket,
            settings=settings,
            memory=memory,
            context_store=context_store,
            session_factory=session_factory,
        )
        self.session_id = uuid.uuid4().hex[:12]
        self._started = False

    def _resolve_context(self, start_msg: dict[str, Any]) -> CallSessionContext:
        token = str(start_msg.get("token") or "").strip()
        stored = self.context_store.get(token) if token else None
        if stored is not None:
            ctx = stored
        else:
            mode_raw = str(start_msg.get("mode") or CallMode.OUTBOUND_OWNER.value).strip()
            try:
                mode = CallMode(mode_raw)
            except ValueError:
                mode = CallMode.OUTBOUND_OWNER
            ctx = CallSessionContext(
                mode=mode,
                owner_name=self.settings.owner_name,
                contact_name=str(start_msg.get("contact_name") or "").strip(),
                phone_number=self.settings.owner_phone_number,
                purpose=str(start_msg.get("purpose") or "").strip(),
                call_sid=f"mobile-{self.session_id}",
            )

        if not ctx.call_sid:
            ctx.call_sid = f"mobile-{self.session_id}"

        ctx.live_context = self.memory.build_phone_context(
            owner_name=ctx.owner_name or self.settings.owner_name,
            phone_number=ctx.phone_number,
            contact_name=ctx.contact_name,
        )
        return ctx

    async def run(self) -> None:
        await self.ws.accept()
        recv_task: asyncio.Task[None] | None = None
        stop_event = asyncio.Event()

        try:
            while not stop_event.is_set():
                msg = await self.ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break

                raw_bytes = msg.get("bytes")
                if raw_bytes and self._gemini_session is not None:
                    await self._gemini_session.send_realtime_input(
                        audio=types.Blob(
                            data=raw_bytes,
                            mime_type="audio/pcm;rate=16000",
                        )
                    )
                    continue

                raw_text = msg.get("text")
                if not raw_text:
                    continue
                payload = json.loads(raw_text)
                msg_type = payload.get("type")

                if msg_type == "start" and not self._started:
                    self._started = True
                    self.ctx = self._resolve_context(payload)
                    gemini_session = await self._open_live_session()

                    await self.ws.send_json(
                        {
                            "type": "ready",
                            "model": self.settings.gemini_live_model,
                            "voice": self.settings.gemini_live_voice,
                            "mode": self.ctx.mode.value,
                        }
                    )

                    recv_task = asyncio.create_task(
                        self._gemini_to_mobile_loop(stop_event)
                    )
                    await gemini_session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=build_opening_trigger(self.ctx))],
                        ),
                        turn_complete=True,
                    )
                elif msg_type == "stop":
                    stop_event.set()
                    break

        except WebSocketDisconnect:
            logger.info("Mobile call WebSocket disconnected (%s).", self.session_id)
        except Exception as exc:
            logger.exception("Mobile call WebSocket error: %s", exc)
            try:
                await self.ws.send_json({"type": "error", "message": str(exc)})
            except Exception:
                pass
        finally:
            stop_event.set()
            if recv_task is not None:
                recv_task.cancel()
                try:
                    await recv_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            await self._close_live_session()
            self._persist_call_log()

    async def _gemini_to_mobile_loop(self, stop_event: asyncio.Event) -> None:
        try:
            while not stop_event.is_set() and self._gemini_session is not None:
                gemini_session = self._gemini_session
                yielded_any = False
                async for msg in gemini_session.receive():
                    yielded_any = True
                    if stop_event.is_set():
                        break

                    self._handle_control_messages(msg)

                    sc = getattr(msg, "server_content", None)
                    if sc is not None:
                        interrupted = bool(getattr(sc, "interrupted", False))
                        if interrupted:
                            await self.ws.send_json({"type": "clear"})

                        in_tr = getattr(sc, "input_transcription", None)
                        if in_tr and getattr(in_tr, "text", None):
                            txt = in_tr.text.strip()
                            self.record.transcript_lines.append(f"Caller: {txt}")
                            await self.ws.send_json(
                                {"type": "transcript", "speaker": "caller", "text": txt}
                            )

                        if not interrupted:
                            out_tr = getattr(sc, "output_transcription", None)
                            if out_tr and getattr(out_tr, "text", None):
                                txt = out_tr.text.strip()
                                self.record.transcript_lines.append(f"NUVOS: {txt}")
                                await self.ws.send_json(
                                    {"type": "transcript", "speaker": "nuvos", "text": txt}
                                )

                            model_turn = getattr(sc, "model_turn", None)
                            if model_turn and getattr(model_turn, "parts", None):
                                for part in model_turn.parts:
                                    inline = getattr(part, "inline_data", None)
                                    audio_data = getattr(inline, "data", None) if inline else None
                                    if audio_data:
                                        await self.ws.send_bytes(audio_data)

                    await self._handle_tool_calls(msg, gemini_session)

                if self._go_away_requested and await self._maybe_reconnect_on_go_away(stop_event):
                    continue
                if not yielded_any:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Mobile Gemini receive loop ended: %s", exc)

    def _persist_call_log(self) -> None:
        if not self._started and not self.record.transcript_lines:
            return
        direction = (
            "mobile_inbound"
            if self.ctx.mode == CallMode.INBOUND_BUSY
            else "mobile_outbound"
        )
        summary = self.record.summary or self.ctx.purpose or f"{direction} ({self.ctx.mode.value})"
        transcript = "\n".join(self.record.transcript_lines)
        try:
            self.memory.log_call(
                call_sid=self.ctx.call_sid or f"mobile-{self.session_id}",
                direction=direction,
                contact_name=self.ctx.contact_name or self.ctx.owner_name,
                phone_number=self.ctx.phone_number,
                summary=summary,
                urgent=self.record.urgent,
                transcript=transcript,
            )
        except Exception as exc:
            logger.error("Failed to persist mobile call log: %s", exc)


def _derive_ws_url(request: Request, settings: NuvosSettings) -> str:
    if settings.twilio_public_url:
        base = settings.twilio_public_url.rstrip("/")
        if base.startswith("https://"):
            return "wss://" + base[len("https://") :] + "/ws/media-stream"
        if base.startswith("http://"):
            return "ws://" + base[len("http://") :] + "/ws/media-stream"
        return base + "/ws/media-stream"

    host = request.headers.get("host") or f"localhost:{settings.phone_bridge_port}"
    scheme = "wss" if request.url.scheme == "https" else "ws"
    return f"{scheme}://{host}/ws/media-stream"


def _build_stream_twiml(ws_url: str, parameters: dict[str, str]) -> str:
    param_xml = "\n".join(
        f'      <Parameter name="{xml_escape(k)}" value="{xml_escape(v)}" />'
        for k, v in parameters.items()
        if v
    )
    if param_xml:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<Response>\n"
            "  <Connect>\n"
            f'    <Stream url="{xml_escape(ws_url)}">\n'
            f"{param_xml}\n"
            "    </Stream>\n"
            "  </Connect>\n"
            "</Response>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        "  <Connect>\n"
        f'    <Stream url="{xml_escape(ws_url)}" />\n'
        "  </Connect>\n"
        "</Response>"
    )


def create_app(
    settings: NuvosSettings | None = None,
    memory: MemoryStore | None = None,
    context_store: CallContextStore | None = None,
    session_factory: Callable[[str, types.LiveConnectConfig], Any] | None = None,
) -> Starlette:
    """Create the Starlette ASGI app serving Twilio webhooks and Gemini Live media streams."""
    cfg = settings or get_settings()
    mem = memory or MemoryStore(cfg.memory_db)
    store = context_store or CallContextStore()
    active_calls = {"count": 0}

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "model": cfg.gemini_live_model,
                "voice": cfg.gemini_live_voice,
                "owner": cfg.owner_name,
                "owner_status": mem.get_owner_status(),
                "active_calls": active_calls["count"],
            }
        )

    async def twiml_inbound(request: Request) -> Response:
        form = await request.form()
        from_number = str(form.get("From") or "").strip()
        call_sid = str(form.get("CallSid") or "").strip()
        ws_url = _derive_ws_url(request, cfg)
        twiml = _build_stream_twiml(
            ws_url,
            {
                "mode": CallMode.INBOUND_BUSY.value,
                "from_number": from_number,
                "call_sid": call_sid,
            },
        )
        return Response(content=twiml, media_type="application/xml")

    async def twiml_outbound(request: Request) -> Response:
        token = str(request.query_params.get("token") or "").strip()
        ws_url = _derive_ws_url(request, cfg)
        twiml = _build_stream_twiml(ws_url, {"token": token})
        return Response(content=twiml, media_type="application/xml")

    async def register_call(request: Request) -> JSONResponse:
        data = await request.json()
        mode_str = str(data.get("mode") or CallMode.OUTBOUND_OTHER.value)
        try:
            mode = CallMode(mode_str)
        except ValueError:
            mode = CallMode.OUTBOUND_OTHER
        ctx = CallSessionContext(
            mode=mode,
            owner_name=str(data.get("owner_name") or cfg.owner_name),
            contact_name=str(data.get("contact_name") or ""),
            phone_number=str(data.get("phone_number") or ""),
            purpose=str(data.get("purpose") or ""),
        )
        token = store.put(ctx, token=data.get("token"))
        return JSONResponse({"token": token})

    async def media_stream_ws(websocket: WebSocket) -> None:
        active_calls["count"] += 1
        try:
            bridge = TwilioGeminiBridgeSession(
                websocket=websocket,
                settings=cfg,
                memory=mem,
                context_store=store,
                session_factory=session_factory,
            )
            await bridge.run()
        finally:
            active_calls["count"] = max(0, active_calls["count"] - 1)

    async def mobile_call_page(request: Request) -> HTMLResponse:
        token = str(request.query_params.get("token") or "").strip()
        stored = store.get(token) if token else None
        if stored is not None:
            html_doc = render_mobile_call_html(
                token=token,
                mode=stored.mode.value,
                owner_name=stored.owner_name or cfg.owner_name,
                contact_name=stored.contact_name,
                purpose=stored.purpose,
                voice=cfg.gemini_live_voice,
            )
        else:
            mode = str(request.query_params.get("mode") or CallMode.OUTBOUND_OWNER.value).strip()
            contact_name = str(request.query_params.get("contact_name") or "").strip()
            purpose = str(request.query_params.get("purpose") or "").strip()
            html_doc = render_mobile_call_html(
                token="",
                mode=mode,
                owner_name=cfg.owner_name,
                contact_name=contact_name,
                purpose=purpose,
                voice=cfg.gemini_live_voice,
            )
        return HTMLResponse(content=html_doc)

    async def mobile_call_ws(websocket: WebSocket) -> None:
        active_calls["count"] += 1
        try:
            bridge = MobileGeminiBridgeSession(
                websocket=websocket,
                settings=cfg,
                memory=mem,
                context_store=store,
                session_factory=session_factory,
            )
            await bridge.run()
        finally:
            active_calls["count"] = max(0, active_calls["count"] - 1)

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/call", mobile_call_page, methods=["GET"]),
            Route("/twiml/inbound", twiml_inbound, methods=["POST"]),
            Route("/twiml/outbound", twiml_outbound, methods=["POST"]),
            Route("/calls/register", register_call, methods=["POST"]),
            WebSocketRoute("/ws/media-stream", media_stream_ws),
            WebSocketRoute("/ws/mobile-call", mobile_call_ws),
        ]
    )
    app.state.settings = cfg
    app.state.memory = mem
    app.state.context_store = store
    return app


app = create_app()


if __name__ == "__main__":
    cfg = get_settings()
    uvicorn.run(app, host=cfg.phone_bridge_host, port=cfg.phone_bridge_port)
