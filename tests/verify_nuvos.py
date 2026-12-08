"""Comprehensive subsystem verification suite for NUVOS."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from config.settings import get_settings
from config.system_prompt import build_system_prompt
from core.events import ActivityEvent, AgentState, EventBus
from core.fast_path import match_fast_path
from core.llm_router import LLMRouter
from core.mcp_bridge import WindowsMCPBridge
from core.memory import MemoryStore
from core.safety import SafetyGate, SafetyTier, is_affirmative_reply
from core.stt import LocalSTT
from core.tts import NeuralTTS, select_voice_for_text
from core.wake_word import extract_wake_command, matches_wake_phrase
from tools.clipboard_tools import build_clipboard_tools
from tools.diagnostics_tools import build_diagnostics_tools
from tools.macros import MacroEngine, build_macro_tools
from tools.memory_tools import build_memory_tools
from tools.phone_agent import build_phone_tools
from tools.registry import ToolRegistry
from tools.scheduler_tools import build_scheduler_tools
from tools.system_controls import (
    build_system_tools,
    get_battery_status,
    get_brightness,
    get_volume,
)
from tools.vision_tools import build_vision_tools
from tools.web_actions import (
    build_web_tools,
    extract_clean_text_from_html,
    extract_youtube_video_id,
)
from tools.whatsapp_tools import (
    build_whatsapp_tools,
    build_whatsapp_uri,
    find_whatsapp_element,
    normalize_whatsapp_digits,
)
from tools.workspace_tools import (
    build_workspace_tools,
    organize_folder,
    read_clipboard,
    search_files,
)


async def verify_async() -> None:
    print("=== 1. Config & System Prompt ===")
    settings = get_settings()
    prompt = build_system_prompt(memory_summary="- projects: C:\\scratch", macro_names=["coding_mode"])
    assert "NUVOS" in prompt and "coding_mode" in prompt and "EXACT same language" in prompt
    print(f"OK: provider={settings.llm_provider}, transport={settings.windows_mcp_transport}")

    print("\n=== 2. Live Windows-MCP (stdio) ===")
    bridge = WindowsMCPBridge(settings)
    mcp_tools = await bridge.connect()
    try:
        print(f"OK: Connected to Windows-MCP, loaded {len(mcp_tools)} tools.")
        assert len(mcp_tools) >= 15, f"Expected >= 15 tools, got {len(mcp_tools)}"
        tool_names = [t.name for t in mcp_tools]
        print("Tools:", ", ".join(tool_names))

        target_tool = (
            "win_DisplayInventory"
            if bridge.has_tool("win_DisplayInventory")
            else "win_ControlStatus"
        )
        live_out = await bridge.call_tool(target_tool, {})
        print(f"OK: Live call {target_tool} -> {live_out[:240].replace(chr(10), ' ')}")
        assert live_out and not live_out.lower().startswith("error:")

        print("\n=== 3. ToolRegistry & LLM Schema Conversion (Gemini + Ollama) ===")
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_mem = MemoryStore(Path(tmpdir) / "test_mem.db")
            registry = ToolRegistry()
            registry.register_many(build_system_tools())
            registry.register_many(build_diagnostics_tools())
            registry.register_many(build_scheduler_tools(temp_mem))
            registry.register_many(build_vision_tools(LLMRouter(settings)))
            registry.register_many(build_workspace_tools(temp_mem))
            registry.register_many(build_clipboard_tools(temp_mem))
            registry.register_many(build_web_tools(mcp_bridge=bridge))
            registry.register_many(build_memory_tools(temp_mem))
            registry.register_many(build_phone_tools(settings, temp_mem))
            registry.register_many(build_whatsapp_tools(settings, temp_mem))
            macro_engine_tmp = MacroEngine(settings.macros_file)
            registry.register_many(build_macro_tools(macro_engine_tmp))
            registry.register_mcp_tools(mcp_tools, bridge)

            schemas = registry.export_schemas()
            gemini_decls = LLMRouter.build_gemini_declarations(schemas)
            ollama_tools = LLMRouter.build_ollama_tools(schemas)
            assert len(gemini_decls) == len(schemas) == len(ollama_tools)

            # Verify fast-path local routing
            fp_name = match_fast_path("What is your name?", "Abdullah", registry, macro_engine_tmp)
            assert fp_name is not None and "NUVOS" in fp_name.direct_reply
            fp_time = match_fast_path("What time is it?", "Abdullah", registry, macro_engine_tmp)
            assert fp_time is not None and fp_time.direct_reply.startswith("It's ")
            fp_batt = match_fast_path("check battery", "Abdullah", registry, macro_engine_tmp)
            assert fp_batt is not None and fp_batt.tool_calls == [("get_battery_status", {})]
            fp_vol = match_fast_path("set volume to 50", "Abdullah", registry, macro_engine_tmp)
            assert fp_vol is not None and fp_vol.tool_calls == [("set_volume", {"level": 50})]
            fp_macro = match_fast_path("start coding mode", "Abdullah", registry, macro_engine_tmp)
            assert fp_macro is not None and fp_macro.tool_calls == [("run_macro", {"name": "coding_mode"})]
            fp_call_me = match_fast_path("call me", "Abdullah", registry, macro_engine_tmp)
            assert fp_call_me is not None and fp_call_me.tool_calls == [("whatsapp_call", {"recipient": "me"})]
            fp_wa_call = match_fast_path("call me on whatsapp", "Abdullah", registry, macro_engine_tmp)
            assert fp_wa_call is not None and fp_wa_call.tool_calls == [("whatsapp_call", {"recipient": "me"})]
            assert match_fast_path("summarize this PDF and email Hassan", "Abdullah", registry, macro_engine_tmp) is None

            # Verify WhatsApp helpers & mocked WhatsApp call flows
            assert normalize_whatsapp_digits("03001234567") == "923001234567"
            assert normalize_whatsapp_digits("+92 300-1234567") == "923001234567"
            assert build_whatsapp_uri("923001234567", "Hello NUVOS") == "whatsapp://send?phone=923001234567&text=Hello%20NUVOS"
            sample_snap = (
                'window "WhatsApp"\n'
                '├── (1460,95) button "Video call"  [action: click]\n'
                '├── (1420,95) button "Voice call"  [action: click]\n'
                '└── (1850,980) button "Send"  [action: click]'
            )
            assert find_whatsapp_element(sample_snap, ("voice call", "audio call", "call")) == (1420, 95)

            temp_mem.set_contact("Hassan", "+923001234567")
            launched_uris: list[str | None] = []
            mcp_calls: list[tuple[str, dict]] = []

            class _MockMCP:
                is_connected = True

                def __init__(self, snap_text: str) -> None:
                    self._snap = snap_text

                async def call_tool(self, name: str, args: dict) -> str:
                    mcp_calls.append((name, args))
                    if name == "win_Snapshot":
                        return self._snap
                    return "OK"

            class _MockPhoneBridge:
                def __init__(self) -> None:
                    self.calls: list[str] = []

                async def ring_owner_mobile(self, message: str = "", send_push: bool = True) -> str:
                    self.calls.append(message)
                    return "Live mobile call ready at https://mock-test.trycloudflare.com/call?token=abc"

            from config.settings import NuvosSettings

            mock_wa_settings = NuvosSettings(
                gemini_api_key="test-key",
                owner_name="Abdullah",
                owner_phone_number="+923001234567",
            )
            wa_tools_contact = {
                t.name: t
                for t in build_whatsapp_tools(
                    mock_wa_settings,
                    temp_mem,
                    mcp_bridge=_MockMCP(sample_snap),
                    phone_bridge=_MockPhoneBridge(),
                    uri_launcher=launched_uris.append,
                )
            }
            call_other_res = await wa_tools_contact["whatsapp_call"].handler(recipient="Hassan")
            assert "Calling Hassan on WhatsApp" in call_other_res
            assert ("win_Click", {"loc": [1420, 95], "button": "left", "clicks": 1}) in mcp_calls

            mock_phone = _MockPhoneBridge()
            wa_tools_self = {
                t.name: t
                for t in build_whatsapp_tools(
                    mock_wa_settings,
                    temp_mem,
                    mcp_bridge=_MockMCP('window "WhatsApp"\n└── (1850,980) button "Send"  [action: click]'),
                    phone_bridge=mock_phone,
                    uri_launcher=launched_uris.append,
                )
            }
            call_self_res = await wa_tools_self["whatsapp_call"].handler(recipient="me")
            assert len(mock_phone.calls) == 1
            assert "https://mock-test.trycloudflare.com/call?token=abc" in call_self_res
            assert any(u and "mock-test.trycloudflare.com" in u for u in launched_uris)

            # Verify smart tool pruning
            assert registry.select_schemas_for_query("tell me a joke") == []
            batt_names = {t["name"] for t in registry.select_schemas_for_query("check battery")}
            assert "get_battery_status" in batt_names
            assert not any(n.startswith("win_") for n in batt_names)
            click_names = {t["name"] for t in registry.select_schemas_for_query("click the start button")}
            assert any(n.startswith("win_") for n in click_names)

            print(
                f"OK: Validated {len(schemas)} unified tools + fast-path + smart tool pruning."
            )
    finally:
        await bridge.disconnect()
        assert not bridge.is_connected

    print("\n=== 4. SafetyGate Classification ===")
    gate = SafetyGate()
    assert gate.classify("set_volume", {"level": 50}).tier == SafetyTier.SAFE
    assert gate.classify("win_Snapshot", {}).tier == SafetyTier.SAFE
    assert gate.classify("win_PowerShell", {"command": "Get-Date"}).tier == SafetyTier.SAFE
    assert gate.classify("win_FileSystem", {"mode": "delete", "path": "C:\\tmp\\x.txt"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("win_Process", {"mode": "kill", "name": "notepad.exe"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("win_Registry", {"mode": "set", "path": "HKCU:\\Test"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("win_PowerShell", {"command": "Remove-Item C:\\tmp\\a.txt"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("system_power", {"action": "shutdown"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("organize_folder", {"folder": "Downloads", "dry_run": True}).tier == SafetyTier.SAFE
    assert gate.classify("organize_folder", {"folder": "Downloads", "dry_run": False}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("whatsapp_call", {"recipient": "me"}).tier == SafetyTier.SAFE
    assert gate.classify("whatsapp_call", {"recipient": "Hassan"}).tier == SafetyTier.DESTRUCTIVE
    assert gate.classify("whatsapp_send_message", {"recipient": "Hassan", "message": "hi"}).tier == SafetyTier.DESTRUCTIVE
    assert is_affirmative_reply("yes please confirm")
    assert is_affirmative_reply("ہاں کر دو")
    assert is_affirmative_reply("haan karo")
    assert not is_affirmative_reply("نہیں رکو")
    assert not is_affirmative_reply("no cancel that")
    print("OK: SafetyGate SAFE/DESTRUCTIVE rules verified.")

    print("\n=== 5. MemoryStore CRUD ===")
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = MemoryStore(Path(tmpdir) / "mem.db")
        mem.set_preference("voice_speed", "normal")
        mem.set_path("notes", r"C:\Users\Admin\Documents\Notes", "Study notes")
        mem.set_app_alias("editor", "code")
        note_id = mem.add_note("todo", "Test NUVOS voice macros")
        assert note_id > 0
        assert mem.get_preference("voice_speed") == "normal"
        assert mem.get_path("notes") == r"C:\Users\Admin\Documents\Notes"
        assert mem.get_app_alias("editor") == "code"
        summary = mem.get_context_summary()
        assert "notes" in summary and "editor" in summary
    print("OK: MemoryStore CRUD and context summary verified.")

    print("\n=== 6. SystemControls (Read-Only) ===")
    batt = get_battery_status()
    vol = get_volume()
    bright = get_brightness()
    print(f"OK: Battery={batt} | Volume={vol} | Brightness={bright}")

    print("\n=== 7. WorkspaceTools ===")
    clip = read_clipboard()
    assert isinstance(clip, str)
    with tempfile.TemporaryDirectory() as tmpdir:
        tdir = Path(tmpdir)
        (tdir / "report_2026.pdf").write_text("pdf", encoding="utf-8")
        (tdir / "photo.png").write_text("png", encoding="utf-8")
        search_res = search_files("report", folders=[str(tdir)])
        assert "report_2026.pdf" in search_res
        dry_res = organize_folder(str(tdir), dry_run=True)
        assert "Dry run" in dry_res and "Documents: 1" in dry_res and "Images: 1" in dry_res
    print("OK: Clipboard, fuzzy search_files, and organize_folder dry-run verified.")

    print("\n=== 8. WebActions ===")
    yt_html = '{"videoId":"dQw4w9WgXcQ","title":"Test"}'
    assert extract_youtube_video_id(yt_html) == "dQw4w9WgXcQ"
    clean_text = extract_clean_text_from_html(
        "<html><head><title>NUVOS</title></head><body><script>bad()</script><p>Hello World</p></body></html>"
    )
    assert "NUVOS" in clean_text and "Hello World" in clean_text and "bad()" not in clean_text
    print("OK: WebActions HTML & YouTube extractors verified.")

    print("\n=== 9. Macros ===")
    macro_engine = MacroEngine(settings.macros_file)
    names = macro_engine.list_macro_names()
    assert "coding_mode" in names and "study_mode" in names
    assert macro_engine.find_macro("start coding mode")["name"] == "coding_mode"
    assert macro_engine.find_macro("study mode")["name"] == "study_mode"
    print(f"OK: Loaded macros={names}")

    print("\n=== 10. TTS, STT & WakeWord ===")
    events = EventBus()
    tts = NeuralTTS(settings, events)
    assert select_voice_for_text("Hello Abdullah") == "en-US-AndrewMultilingualNeural"
    assert select_voice_for_text("Meri battery check karo") == "en-US-AndrewMultilingualNeural"
    assert select_voice_for_text("آپ کی بیٹری پچاس فیصد ہے۔") == "ur-PK-AsadNeural"
    assert select_voice_for_text("आपकी बैटरी पचास प्रतिशत है।") == "hi-IN-MadhurNeural"
    assert select_voice_for_text("مرحبا كيف حالك") == "ar-SA-HamedNeural"
    mp3_bytes = await tts.synthesize_bytes("NUVOS systems online.")
    assert len(mp3_bytes) > 500, f"Unexpectedly small TTS audio: {len(mp3_bytes)} bytes"
    ur_mp3 = await tts.synthesize_bytes("آپ کی بیٹری پچاس فیصد ہے۔")
    assert len(ur_mp3) > 500, f"Unexpectedly small Urdu TTS audio: {len(ur_mp3)} bytes"

    import faster_whisper  # noqa: F401
    import numpy as np
    from types import SimpleNamespace
    from config.settings import NuvosSettings

    stt = LocalSTT(settings, events)
    devices = stt.list_input_devices()
    # Verify quiet speech normalization boosts ~0.015 peak without amplifying digital silence
    t_axis = np.linspace(0.0, 0.5, 8000, endpoint=False, dtype=np.float32)
    quiet_wave = 0.015 * np.sin(2.0 * np.pi * 440.0 * t_axis).astype(np.float32)
    boosted_wave, _rms_q, peak_q = LocalSTT._normalize_audio(quiet_wave)
    assert abs(peak_q - 0.015) < 1e-4
    assert float(np.max(np.abs(boosted_wave))) > 0.20
    silence_wave = np.full(8000, 0.00003, dtype=np.float32)
    kept_silence, _rms_s, _peak_s = LocalSTT._normalize_audio(silence_wave)
    assert float(np.max(np.abs(kept_silence))) < 0.0001

    # Verify LLMRouter automatic Gemini fallback + cooldown on 503 UNAVAILABLE
    class _MockModels:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def generate_content(self, *, model: str, contents: object, config: object) -> object:
            self.calls.append(model)
            if len(self.calls) == 1:
                raise RuntimeError("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'high demand'}}")
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text="Fallback OK", function_call=None)]))]
            )

    mock_models = _MockModels()
    mock_router = LLMRouter(
        NuvosSettings(
            gemini_api_key="test-key",
            gemini_model="gemini-4-hydrogen",
            gemini_fallback_models=("gemini-3.5-flash",),
        )
    )
    mock_router._gemini_client = SimpleNamespace(aio=SimpleNamespace(models=mock_models))  # type: ignore[assignment]
    fb_resp = await mock_router.chat_turn("sys", [{"role": "user", "content": "hi"}], [])
    assert fb_resp.text == "Fallback OK"
    assert mock_models.calls == ["gemini-4-hydrogen", "gemini-3.5-flash"]
    assert mock_router.active_gemini_model == "gemini-3.5-flash"
    assert "gemini-4-hydrogen" in mock_router._model_cooldown_until
    mock_router.update_gemini_config(api_key="new-key", model="gemini-4-neon")
    assert mock_router.settings.gemini_api_key == "new-key"
    assert mock_router.active_gemini_model == "gemini-4-neon"
    assert len(mock_router._model_cooldown_until) == 0

    assert matches_wake_phrase("Hey NUVOS open VS Code")
    assert not matches_wake_phrase("hello world open notepad")
    assert extract_wake_command("NUVOS open YouTube") == (True, "open YouTube")
    assert extract_wake_command("Hey NUVOS, check my battery") == (True, "check my battery")
    assert extract_wake_command("New vos what time is it") == (True, "what time is it")
    assert extract_wake_command("NUVOS") == (True, "")
    assert extract_wake_command("NUVOS بیٹری کتنی ہے") == (True, "بیٹری کتنی ہے")
    assert extract_wake_command("Penguin!") == (True, "")
    assert extract_wake_command("Hey penguin open Chrome") == (True, "open Chrome")
    assert extract_wake_command("Penguin check my battery") == (True, "check my battery")
    assert extract_wake_command("I saw a penguin at the zoo") == (False, "")
    assert extract_wake_command("Very good, NUVOS.") == (False, "")
    assert extract_wake_command("Hey NUVOS, Hey NUVOS, Hey NUVOS, Hey NUVOS.") == (False, "")
    assert extract_wake_command("Check the weather today") == (False, "")
    assert extract_wake_command("hello world open notepad") == (False, "")

    # Stress-test CoreAudio COM + GC + real-speech Whisper across multiple threads
    # (verifies no 0xc0000005 _ctypes.pyd crash after STT capture)
    import gc
    import io
    import threading
    import av

    speech_mp3 = await tts.synthesize_bytes("Check my battery level please.")
    container = av.open(io.BytesIO(speech_mp3))
    resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
    speech_chunks = [
        r.to_ndarray().reshape(-1)
        for frame in container.decode(audio=0)
        for r in resampler.resample(frame)
    ]
    real_speech_pcm = np.concatenate(speech_chunks).astype(np.float32)

    stress_results: list[str] = []

    def _com_whisper_worker() -> None:
        _ = LocalSTT.get_default_mic_status()
        _ = get_volume()
        gc.collect()
        stress_results.append(stt.transcribe_array(real_speech_pcm))
        gc.collect()

    stt.ensure_model()

    for _ in range(3):
        wt = threading.Thread(target=_com_whisper_worker)
        wt.start()
        wt.join(timeout=30.0)
        assert not wt.is_alive()
    assert len(stress_results) == 3 and all("battery" in t.lower() for t in stress_results), stress_results

    print(
        f"OK: edge-tts synthesized {len(mp3_bytes)} bytes, faster-whisper imported, "
        f"{len(devices)} audio input device(s) detected, STT gain normalization, "
        f"COM+Whisper 3-thread GC stress test, Gemini 503 fallback, and wake extraction verified."
    )

    print("\n=== 11. PyQt6 Command Center & Floating HUD (Offscreen) ===")
    from PyQt6.QtWidgets import QApplication
    from ui.command_center import NuvosCommandCenter
    from ui.hud import NuvosHUD

    app = QApplication.instance() or QApplication(sys.argv)
    center = NuvosCommandCenter(
        events=events,
        on_mic_click=lambda: None,
        on_stop_click=lambda: None,
        on_submit_text=lambda t: None,
        on_toggle_wake=lambda: False,
        on_switch_llm=lambda p: None,
        on_set_status=lambda a, m: {"activity": a, "busy": a != "I'm free now"},
        on_resolve_confirm=lambda ok: None,
        on_switch_to_pill=lambda: None,
        get_dashboard_info=lambda: {
            "mcp_connected": True,
            "mcp_tool_count": 21,
            "total_tool_count": 54,
            "provider": "gemini",
            "model": settings.gemini_model,
            "owner_status": {"activity": "available", "busy": False},
        },
        owner_name=settings.owner_name,
    )
    center.show()
    app.processEvents()

    events.emit_activity(ActivityEvent(kind="user", title="You", body="Start coding mode", status="ok"))
    events.emit_activity(ActivityEvent(kind="tool_start", title="run_macro", body='{"name": "coding_mode"}', status="running", event_id="ev1"))
    events.emit_activity(ActivityEvent(kind="tool_done", title="run_macro", body="Launched VS Code, Windows Terminal, opened GitHub.", status="ok", event_id="ev1"))
    events.emit_activity(ActivityEvent(kind="assistant", title="NUVOS", body="Coding mode is ready—VS Code, terminal, and GitHub are open.", status="ok"))
    events.emit_activity(ActivityEvent(kind="assistant", title="NUVOS", body="Stream chunk 1", status="running", event_id="stream1"))
    events.emit_activity(ActivityEvent(kind="assistant", title="NUVOS", body="Stream chunk 1 and chunk 2", status="ok", event_id="stream1"))
    app.processEvents()
    assert center.hero_frame.isVisible() is False
    assert "ev1" in center._tool_cards
    assert center._assistant_bubbles["stream1"].text() == "Stream chunk 1 and chunk 2"

    hud = NuvosHUD(
        events=events,
        on_mic_click=lambda: None,
        on_stop_click=lambda: None,
        on_toggle_wake=lambda: False,
        on_switch_llm=lambda p: None,
        on_submit_text=lambda t: None,
        on_quit=app.quit,
        on_open_center=center.show,
        is_center_visible=center.isVisible,
    )
    hud.show()
    for state in (
        AgentState.IDLE,
        AgentState.LISTENING,
        AgentState.THINKING,
        AgentState.EXECUTING,
        AgentState.SPEAKING,
        AgentState.CONFIRMING,
    ):
        events.set_state(state, detail=state.value, tool_name="win_Snapshot")
        app.processEvents()
        center.repaint()
        hud.repaint()
    assert center.confirm_bar.isVisible() is True

    center.enter_fullscreen()
    assert center._is_fullscreen is True
    assert center.btn_fullscreen.text() == "❐"
    assert center.toggle_fullscreen() is False
    assert center._is_fullscreen is False
    assert center.btn_fullscreen.text() == "⛶"
    assert center.toggle_fullscreen() is True
    assert center._is_fullscreen is True
    assert center.toggle_fullscreen() is False

    # Verify closing Command Center hides to tray and active state auto-shows HUD
    center.close()
    app.processEvents()
    assert center.isVisible() is False
    events.set_state(AgentState.IDLE)
    app.processEvents()
    hud.hide()
    app.processEvents()
    events.set_state(AgentState.LISTENING, detail="Listening...")
    app.processEvents()
    assert hud.isVisible() is True

    center.allow_close()
    hud.close()
    center.close()
    print("OK: NuvosCommandCenter + NuvosHUD instantiated, hide-to-tray & auto-HUD verified across all 6 states.")

    print("\nALL 11 NUVOS SUBSYSTEM CHECKS PASSED.")


if __name__ == "__main__":
    asyncio.run(verify_async())
