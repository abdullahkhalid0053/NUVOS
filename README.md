# NUVOS — Voice-Controlled Windows AI Agent

NUVOS is a multilingual, voice-controlled Windows 11 desktop, WhatsApp, and phone AI agent powered by [CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP) (`21` OS automation tools + `50` custom tools = **`71` unified tools**), Gemini (`gemini-3.5-flash` + automatic multi-model fallback) or local `Ollama` (`qwen2.5:7b`), local `faster-whisper` multilingual STT (`base`), natural neural `edge-tts` voices (`en-US-AndrewMultilingualNeural`, `ur-PK-AsadNeural`, `hi-IN-MadhurNeural`, `ar-SA-HamedNeural`), and a modern dark glassmorphic PyQt6 Command Center UI.

## Key Highlights

- **Multimodal Live Screen Vision (`tools/vision_tools.py`):** Ask *"What is on my screen?"* or capture screenshots to `Pictures/NUVOS Screenshots`—captures the active Windows display cleanly and analyzes errors, code, UI, or images via Gemini vision.
- **Persistent Reminders, Timers & Pomodoro (`core/scheduler.py`):** SQLite-backed alarms, relative countdowns (*"in 15 minutes"*), clock reminders (*"5:30 pm"*), and 25-minute Pomodoro focus sessions with voice chime + toast alerts.
- **System Health & Network Diagnostics (`tools/diagnostics_tools.py`):** Live CPU/RAM/disk/battery/uptime checks, top memory/CPU process monitoring, and DNS + TCP latency diagnostics.
- **Persistent Clipboard History (`core/clipboard_history.py`):** Automatically tracks unique copied snippets in SQLite so you can list, keyword-search, and restore previous clipboard entries by voice.
- **Command Center Pro UI (`ui/command_center.py`):** Live CPU/RAM telemetry chip, Full Screen mode (`⛶` / `F11`), `Ctrl+F` feed filter, one-click **Analyze Screen** & **Pomodoro 25m** triggers, Markdown transcript export, in-app **Gemini API Key & Model** switcher, and hide-to-tray single-instance IPC (`restart_nuvos.bat`).
- **Zero-Latency Fast-Path & Smart Tool Pruning:** Instant local responses for common triggers plus query-scoped tool selection (`core/fast_path.py`, `tools/registry.py`).
- **Multilingual Voice & Spoken Urdu Routing:** Auto-detects spoken languages via `faster-whisper` (`base`) and replies natively in the same language (including Urdu script spoken via `ur-PK-AsadNeural`), with Urdu/Roman-Urdu safety confirmations.
- **Always-On Background Wake Words (`NUVOS` / `Penguin`):** Silero VAD + speech-confidence filtering (`strict_speech`) catches start-of-phrase wake triggers cleanly and pops NUVOS up in Full Screen.
- **WhatsApp Desktop & Full-Duplex Phone Engine:** Open chats, message, read recent messages, or place WhatsApp calls (`tools/whatsapp_tools.py`), plus full-duplex `gemini-4-live` mobile calling over `ntfy` + Cloudflare Quick Tunnel (`server/twilio_bridge.py`).

## Project Structure

```text
nuvos/
├── assets/
│   └── nuvos.ico               # Desktop / Start Menu app icon
├── config/
│   ├── macros.json             # Multi-step voice workflow macros
│   ├── settings.py             # Typed .env configuration loader
│   └── system_prompt.py        # Concise multilingual persona + spoken-Urdu hint
├── core/
│   ├── clipboard_history.py    # Background Windows clipboard monitor backed by SQLite
│   ├── com_audio.py            # Persistent STA COM thread for Windows CoreAudio
│   ├── events.py               # AgentState, ActivityEvent & thread-safe EventBus
│   ├── fast_path.py            # Zero-LLM local fast-path router
│   ├── llm_router.py           # Gemini streaming/vision + multi-model fallback + Ollama
│   ├── logging_setup.py        # Rotating file & console logging
│   ├── mcp_bridge.py           # Async Windows-MCP client (stdio / streamable-http)
│   ├── memory.py               # SQLite prefs, contacts, calls, reminders & clipboard history
│   ├── orchestrator.py         # Voice -> LLM -> SafetyGate -> Tools -> TTS loop
│   ├── safety.py               # Two-tier Safe vs Destructive voice/UI confirmation gate
│   ├── scheduler.py            # Background reminder & Pomodoro timer daemon
│   ├── stt.py                  # Local faster-whisper + Silero VAD + CoreAudio unmute
│   ├── tts.py                  # edge-tts + SentenceStreamSpeaker + barge-in monitor
│   └── wake_word.py            # Global hotkeys (Ctrl+Space / Esc) & strict NUVOS/Penguin listener
├── server/
│   ├── mobile_call_ui.py       # Mobile Web Audio PCM live call UI (/call)
│   ├── phone_prompts.py        # Natural human phone persona & dynamic context injection
│   └── twilio_bridge.py        # Starlette ASGI bridge (Mobile /ws/mobile-call + Twilio)
├── tools/
│   ├── clipboard_tools.py      # Clipboard history list, search, and restore tools
│   ├── diagnostics_tools.py    # System health, top processes, and network latency checks
│   ├── install_shortcut.py     # Generates assets/nuvos.ico & Start Menu / Startup shortcuts
│   ├── macros.py               # Macro engine & tools
│   ├── memory_tools.py         # Persistent memory, live status & contact tools
│   ├── phone_agent.py          # Mobile ring (ntfy + cloudflared) & Twilio phone tools
│   ├── registry.py             # Unified custom + Windows-MCP tool registry & pruning
│   ├── scheduler_tools.py      # Reminder, timer, and Pomodoro session tools
│   ├── system_controls.py      # Brightness, volume, mute, Wi-Fi/Bluetooth, battery, power
│   ├── vision_tools.py         # Live screen vision analysis & PNG screenshot capture
│   ├── web_actions.py          # YouTube play, Google search, open URL, webpage summarize
│   ├── whatsapp_tools.py       # WhatsApp Desktop open, message, call & read recent
│   └── workspace_tools.py      # Clipboard read/write/summarize, fuzzy search, folder cleanup
├── ui/
│   ├── command_center.py       # Command Center, Full Screen, Ctrl+F search, export & Orb
│   └── hud.py                  # Bottom-center Mini Pill HUD + System Tray
├── tests/
│   ├── verify_advanced_features.py # Vision, scheduler, diagnostics, clipboard & UI suite
│   ├── verify_nuvos.py         # 11-subsystem NUVOS verification suite (71 tools)
│   └── verify_phone_engine.py  # 8-check phone & mobile live call verification suite
├── .env.example
├── main.py
├── pyproject.toml
├── requirements.txt
├── restart_nuvos.bat           # Clean single-instance relauncher
├── run_nuvos.bat               # Silent desktop launcher (pythonw.exe)
└── run_phone_bridge.bat        # Standalone phone bridge launcher
```

## Setup from GitHub

1. **Install Python dependencies** (Python 3.12 recommended):
   ```powershell
   uv sync --python 3.12
   # or: pip install -r requirements.txt
   ```
2. **Create `.env` from template** and add your `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey):
   ```powershell
   Copy-Item .env.example .env
   ```
3. **Install Windows-MCP** into `vendor/Windows-MCP` (`vendor/` is gitignored):
   ```powershell
   git clone https://github.com/CursorTouch/Windows-MCP vendor/Windows-MCP
   cd vendor/Windows-MCP
   uv sync
   cd ..\..
   ```
4. *(Optional)* Download `cloudflared.exe` to `vendor/cloudflared.exe` if you want zero-Twilio mobile call ringing via `ntfy`.
5. *(Optional)* Install desktop Start Menu & Windows Startup shortcuts:
   ```powershell
   .venv\Scripts\python.exe tools\install_shortcut.py
   ```

## Running & Controls

- **Launch silently:** double-click `run_nuvos.bat` or `restart_nuvos.bat` (or press **Windows** -> `NUVOS`).
  - Background tray mode: `.venv\Scripts\pythonw.exe main.py --background`
  - Mini Pill HUD only: `.venv\Scripts\pythonw.exe main.py --pill-only`
  - Headless text CLI: `.venv\Scripts\python.exe main.py --text-cli`
- **Full Screen & Search:** Click **`⛶`** in the title bar, press **`F11`**, or double-click the top bar for Full Screen; press **`Ctrl + F`** to filter the live transcript & tool cards, or click **Export Chat** to save a Markdown log.
- **`Ctrl + Space`:** Toggle Push-to-Talk voice capture.
- **`Esc` / `STOP`:** Interrupt speech, capture, or running tools immediately.
- **Wake Words (`NUVOS` / `Penguin`):** Toggle in the sidebar; pops NUVOS to Full Screen when addressed at the start of a phrase.
- **Switch Brain & API Key:** Click **Brain: Gemini** to toggle between Gemini and local Ollama (`qwen2.5:7b`), or **Gemini API Key & Model** to update your key/model live.
- **Two-Tier Safety Gate:** Safe actions run immediately; destructive actions (deleting files, killing processes, registry edits, mutating PowerShell, shutdown/sleep, organizing folders, outgoing calls/messages) pause for spoken **`"Confirm"` / `"Yes"` / `"Haan"` / `"ہاں"`** or clicking **Confirm**.
