"""Verification suite for NUVOS's conversational phone-call voice engine."""

from __future__ import annotations

import asyncio
import base64
import os
import socket
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ["NUVOS_DISABLE_TOASTS"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from google.genai import types
import httpx
from starlette.testclient import TestClient

from config.settings import NuvosSettings
from core.memory import MemoryStore, parse_status_phrase
from core.safety import SafetyGate, SafetyTier
from server.phone_prompts import (
    BANNED_ROBOTIC_PHRASES,
    CallMode,
    CallSessionContext,
    build_opening_trigger,
    build_phone_system_prompt,
)
from server.twilio_bridge import (
    AudioTranscoder,
    CallContextStore,
    build_live_config,
    create_app,
)
from tools.memory_tools import build_memory_tools
from tools.phone_agent import PhoneBridgeManager, build_phone_tools


class _MockGeminiLiveSession:
    """In-memory mock of google-genai AsyncSession for testing Twilio media streams."""

    def __init__(self, captured: dict[str, Any]) -> None:
        self.captured = captured
        self._queue: asyncio.Queue[Any | None] = asyncio.Queue()
        self._tool_response_event = asyncio.Event()

    async def send_client_content(self, *, turns: Any = None, turn_complete: bool = True) -> None:
        self.captured["opening_turns"].append(turns)
        # 1) Emit synthesized 24 kHz PCM audio chunk from Gemini
        pcm24k = (b"\x10\x02" * 480)  # 20ms at 24 kHz, 16-bit
        await self._queue.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=SimpleNamespace(text="Hey Hassan, what's up?"),
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(data=pcm24k)
                            )
                        ]
                    ),
                ),
                tool_call=None,
            )
        )

    async def send_realtime_input(self, *, audio: Any = None, **kwargs: Any) -> None:
        if audio is not None:
            self.captured["audio_in"].append((audio.data, audio.mime_type))
            # On first inbound caller audio chunk: simulate barge-in interruption + urgent tool call
            if len(self.captured["audio_in"]) == 1:
                await self._queue.put(
                    SimpleNamespace(
                        server_content=SimpleNamespace(
                            interrupted=True,
                            input_transcription=SimpleNamespace(
                                text="Wait, tell Abdullah it's urgent about the project."
                            ),
                            output_transcription=None,
                            model_turn=None,
                        ),
                        tool_call=None,
                    )
                )
                await self._queue.put(
                    SimpleNamespace(
                        server_content=None,
                        tool_call=SimpleNamespace(
                            function_calls=[
                                SimpleNamespace(
                                    id="fc-1",
                                    name="flag_urgent_callback",
                                    args={
                                        "caller_name": "Hassan",
                                        "reason": "Urgent project deadline",
                                    },
                                )
                            ]
                        ),
                    )
                )

    async def send_tool_response(self, *, function_responses: Any) -> None:
        self.captured["tool_responses"].extend(function_responses)
        await self._queue.put(None)

    async def receive(self):
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


class _MockSessionCM:
    def __init__(self, session: _MockGeminiLiveSession) -> None:
        self._session = session

    async def __aenter__(self) -> _MockGeminiLiveSession:
        return self._session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def main() -> None:
    print("=== 1. Live Status Phrase Parsing & MemoryStore ===")
    assert parse_status_phrase("going to class") == ("in class", True, None)
    assert parse_status_phrase("going to sleep") == ("sleeping", True, None)
    assert parse_status_phrase("busy for 2 hours") == ("busy", True, 120)
    assert parse_status_phrase("I'm free now") == ("available", False, None)

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "phone_test.db"
        mem = MemoryStore(db_path)

        status = mem.set_owner_status("going to class", duration_minutes=90, note="Compiler lecture")
        assert status["busy"] is True and status["activity"] == "in class"
        assert status["remaining_minutes"] is not None

        mem.set_contact("Hassan", "+15559876543", relationship="project partner", notes="Working on C++ engine")
        by_phone = mem.get_contact_by_phone("555-987-6543")
        by_name = mem.get_contact_by_name("hassan")
        assert by_phone is not None and by_phone["display_name"] == "Hassan"
        assert by_name is not None and by_name["phone"] == "+15559876543"

        mem.add_note("build", "C++ build finished cleanly")
        live_ctx = mem.build_phone_context(owner_name="Abdullah", phone_number="+15559876543")
        assert live_ctx["owner_status"]["activity"] == "in class"
        assert live_ctx["contact"]["display_name"] == "Hassan"
        assert len(live_ctx["recent_notes"]) >= 1

        # Verify status tool UX
        mem_tools = {t.name: t for t in build_memory_tools(mem)}
        status_reply = mem_tools["set_my_status"].handler("I'm going to sleep")
        assert "sleeping" in status_reply
        free_reply = mem_tools["set_my_status"].handler("I'm free now")
        assert "available" in free_reply
        mem.set_owner_status("in class", duration_minutes=120, note="Algorithms class")
        print("OK: Status phrase parsing, contacts, and live context verified.")

        print("\n=== 2. Natural Phone Persona Prompts (All 3 Modes) ===")
        live_ctx = mem.build_phone_context(owner_name="Abdullah", phone_number="+15559876543")
        for mode, purpose in (
            (CallMode.OUTBOUND_OWNER, "Your C++ build finished cleanly"),
            (CallMode.INBOUND_BUSY, ""),
            (CallMode.OUTBOUND_OTHER, "He's stuck in traffic, 10 minutes out"),
        ):
            ctx = CallSessionContext(
                mode=mode,
                owner_name="Abdullah",
                contact_name="Hassan",
                phone_number="+15559876543",
                purpose=purpose,
                live_context=live_ctx,
            )
            prompt = build_phone_system_prompt(ctx)
            opener = build_opening_trigger(ctx)
            assert "1 to 2 casual sentences max" in prompt
            assert "contractions" in prompt.lower()
            assert "Explicitly banned phrases" in prompt
            for banned in BANNED_ROBOTIC_PHRASES:
                assert banned in prompt  # appears strictly in the banned list
            assert "Hassan" in prompt
            assert "in class" in prompt
            assert opener
        print("OK: All 3 call mode prompts enforce short, human, non-robotic rules + live context.")

        print("\n=== 3. Gemini Live Config (gemini-3.8-live / gemini-4-live / 2.5, Warm Voices, Sensitive VAD) ===")
        for voice in ("Puck", "Charon", "Fenrir"):
            for live_model, expected_affective in (
                ("gemini-3.8-live", None),
                ("gemini-4-live", None),
                ("gemini-2.5-flash-native-audio-preview-12-2025", True),
            ):
                settings = NuvosSettings(
                    memory_db=db_path,
                    gemini_live_model=live_model,
                    gemini_live_voice=voice,
                )
                live_cfg = build_live_config(
                    settings,
                    CallSessionContext(mode=CallMode.INBOUND_BUSY, live_context=live_ctx),
                )
                assert isinstance(live_cfg, types.LiveConnectConfig)
                assert live_cfg.response_modalities == [types.Modality.AUDIO]
                assert live_cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == voice
                aad = live_cfg.realtime_input_config.automatic_activity_detection
                assert aad.start_of_speech_sensitivity == types.StartSensitivity.START_SENSITIVITY_HIGH
                assert aad.end_of_speech_sensitivity == types.EndSensitivity.END_SENSITIVITY_HIGH
                assert (
                    live_cfg.realtime_input_config.activity_handling
                    == types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS
                )
                assert live_cfg.enable_affective_dialog is expected_affective
                assert live_cfg.context_window_compression is not None
                assert live_cfg.context_window_compression.sliding_window is not None
                assert live_cfg.session_resumption is not None
                if live_model == "gemini-4-live":
                    assert live_cfg.thinking_config is not None
                    assert str(live_cfg.thinking_config.thinking_level).endswith("MINIMAL")
                    assert (
                        live_cfg.realtime_input_config.turn_coverage
                        == types.TurnCoverage.TURN_INCLUDES_AUDIO_ACTIVITY_AND_ALL_VIDEO
                    )
                    vocab = live_cfg.input_audio_transcription.custom_vocabulary or []
                    assert "NUVOS" in vocab and "Abdullah" in vocab
        print("OK: LiveConnectConfig verified for 3.8, 4, and 2.5 across Puck, Charon, Fenrir + sensitive VAD.")

        print("\n=== 4. AudioTranscoder (ulaw 8k <-> PCM 16k / 24k) ===")
        transcoder = AudioTranscoder()
        sample_ulaw = b"\xff\xfe\x7f\x00" * 40  # 160 bytes = 20ms at 8 kHz
        pcm16k = transcoder.twilio_ulaw_to_gemini_pcm16k(sample_ulaw)
        assert len(pcm16k) > len(sample_ulaw)
        pcm24k = b"\x00\x04" * 480
        ulaw_out = transcoder.gemini_pcm24k_to_twilio_ulaw(pcm24k)
        assert len(ulaw_out) > 0
        print(f"OK: Transcoded 160B ulaw -> {len(pcm16k)}B PCM16k; 960B PCM24k -> {len(ulaw_out)}B ulaw.")

        print("\n=== 5. Starlette Bridge & Full-Duplex WebSocket Barge-In Test ===")
        captured: dict[str, Any] = {"opening_turns": [], "audio_in": [], "tool_responses": []}
        mock_models: list[str] = []

        def _mock_factory(model: str, cfg: types.LiveConnectConfig) -> _MockSessionCM:
            mock_models.append(model)
            return _MockSessionCM(_MockGeminiLiveSession(captured))

        settings = NuvosSettings(
            memory_db=db_path,
            gemini_api_key="test-key",
            gemini_live_model="gemini-4-live",
            gemini_live_voice="Puck",
            twilio_public_url="https://nuvos-test.ngrok.app",
        )
        store = CallContextStore()
        app = create_app(
            settings=settings,
            memory=mem,
            context_store=store,
            session_factory=_mock_factory,
        )
        with TestClient(app) as client:
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["model"] == "gemini-4-live"

            inbound = client.post(
                "/twiml/inbound",
                data={"From": "+15559876543", "CallSid": "CA123456"},
            )
            assert inbound.status_code == 200
            root_xml = ET.fromstring(inbound.text)
            stream_el = root_xml.find("./Connect/Stream")
            assert stream_el is not None
            assert stream_el.attrib["url"] == "wss://nuvos-test.ngrok.app/ws/media-stream"

            outbound = client.post("/twiml/outbound?token=tok123")
            assert outbound.status_code == 200
            assert "tok123" in outbound.text

            with client.websocket_connect("/ws/media-stream") as ws:
                ws.send_json({"event": "connected", "protocol": "Call"})
                ws.send_json(
                    {
                        "event": "start",
                        "start": {
                            "streamSid": "MZ999",
                            "callSid": "CA123456",
                            "customParameters": {
                                "mode": "inbound_busy",
                                "from_number": "+15559876543",
                            },
                        },
                    }
                )
                first_out = ws.receive_json()
                assert first_out["event"] == "media"
                assert first_out["streamSid"] == "MZ999"

                # Send inbound caller audio -> triggers barge-in clear + urgent tool call
                ws.send_json(
                    {
                        "event": "media",
                        "media": {
                            "payload": base64.b64encode(sample_ulaw).decode("ascii")
                        },
                    }
                )
                clear_evt = ws.receive_json()
                assert clear_evt == {"event": "clear", "streamSid": "MZ999"}
                ws.send_json({"event": "stop"})

        assert mock_models == ["gemini-4-live"]
        assert len(captured["opening_turns"]) == 1
        assert captured["audio_in"][0][1] == "audio/pcm;rate=16000"
        assert len(captured["tool_responses"]) == 1
        assert captured["tool_responses"][0].name == "flag_urgent_callback"
        assert captured["tool_responses"][0].scheduling == types.FunctionResponseScheduling.WHEN_IDLE

        recent_calls = mem.get_recent_calls(limit=5)
        assert len(recent_calls) == 1
        assert recent_calls[0]["contact_name"] == "Hassan"
        assert recent_calls[0]["urgent"] == 1
        assert "Hassan" in recent_calls[0]["transcript"]
        print("OK: Twilio WebSocket, barge-in clear, urgent tool call, and SQLite call log verified.")

        print("\n=== 6. SafetyGate & Phone Tools ===")
        gate = SafetyGate()
        assert gate.classify("call_owner", {"message": "Build done"}).tier == SafetyTier.DESTRUCTIVE
        assert gate.classify("call_person", {"recipient": "Hassan", "message": "10 min late"}).tier == SafetyTier.DESTRUCTIVE
        assert gate.classify("set_my_status", {"activity": "going to class"}).tier == SafetyTier.SAFE
        assert gate.classify("get_recent_calls", {}).tier == SafetyTier.SAFE

        phone_tools = {t.name: t for t in build_phone_tools(settings, mem)}
        preview = phone_tools["preview_call_persona"].handler(
            mode="inbound_busy", contact_name="Hassan"
        )
        assert "gemini-4-live" in preview and "in class" in preview and "Hassan" in preview
        assert "get_mobile_call_link" in phone_tools
        print("OK: SafetyGate and phone_agent tools verified.")

        print("\n=== 7. Zero-Twilio Mobile Call Screen (/call & /ws/mobile-call) ===")
        mob_captured: dict[str, Any] = {"opening_turns": [], "audio_in": [], "tool_responses": []}

        def _mob_factory(model: str, cfg: types.LiveConnectConfig) -> _MockSessionCM:
            return _MockSessionCM(_MockGeminiLiveSession(mob_captured))

        mob_app = create_app(
            settings=settings,
            memory=mem,
            context_store=store,
            session_factory=_mob_factory,
        )
        with TestClient(mob_app) as client:
            page = client.get("/call")
            assert page.status_code == 200
            assert "NUVOS" in page.text and "/ws/mobile-call" in page.text and "resampleTo16kInt16" in page.text

            with client.websocket_connect("/ws/mobile-call") as ws:
                ws.send_json({"type": "start", "mode": "inbound_busy", "contact_name": "Hassan"})
                ready = ws.receive_json()
                assert ready["type"] == "ready" and ready["voice"] == "Puck"

                tr_out = ws.receive_json()
                assert tr_out["type"] == "transcript" and tr_out["speaker"] == "nuvos"

                pcm24k_out = ws.receive_bytes()
                assert len(pcm24k_out) > 0

                # Send binary 16 kHz PCM from phone mic -> triggers barge-in clear + urgent tool
                pcm16k_in = b"\x05\x01" * 320
                ws.send_bytes(pcm16k_in)

                clear_evt = ws.receive_json()
                assert clear_evt == {"type": "clear"}
                tr_in = ws.receive_json()
                assert tr_in["type"] == "transcript" and tr_in["speaker"] == "caller"
                ws.send_json({"type": "stop"})

        assert mob_captured["audio_in"][0] == (pcm16k_in, "audio/pcm;rate=16000")
        assert len(mob_captured["tool_responses"]) == 1
        assert mob_captured["tool_responses"][0].name == "flag_urgent_callback"
        assert mob_captured["tool_responses"][0].scheduling == types.FunctionResponseScheduling.WHEN_IDLE
        all_calls = mem.get_recent_calls(limit=5)
        assert any(c["direction"] == "mobile_inbound" for c in all_calls)
        print("OK: Mobile /call UI, binary 16k/24k PCM, barge-in clear, transcripts, and call log verified.")

        print("\n=== 8. pythonw.exe (sys.stdout=None, sys.stderr=None) PhoneBridgeManager Test ===")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]

        manager = PhoneBridgeManager(settings, mem)
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None  # type: ignore[assignment]
            sys.stderr = None  # type: ignore[assignment]
            start_msg = manager.ensure_running(port=free_port)
            health_resp = httpx.get(f"http://127.0.0.1:{free_port}/health", timeout=5.0)
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err
            manager.stop()

        assert "Started NUVOS phone bridge" in start_msg
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"
        print(f"OK: PhoneBridgeManager started cleanly on port {free_port} with sys.stdout=None.")

    print("\nALL 8 PHONE ENGINE CHECKS PASSED.")


if __name__ == "__main__":
    main()
