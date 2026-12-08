"""Mobile-first Web Audio API live phone call screen for NUVOS (/call)."""

from __future__ import annotations

import html
import json


def render_mobile_call_html(
    token: str = "",
    mode: str = "outbound_owner",
    owner_name: str = "Abdullah",
    contact_name: str = "",
    purpose: str = "",
    voice: str = "Puck",
) -> str:
    """Render standalone mobile call UI connecting via WebSocket to /ws/mobile-call."""
    cfg_json = json.dumps(
        {
            "token": token,
            "mode": mode,
            "ownerName": owner_name,
            "contactName": contact_name,
            "purpose": purpose,
            "voice": voice,
        }
    )
    safe_owner = html.escape(owner_name or "Abdullah")
    safe_contact = html.escape(contact_name or "NUVOS")
    safe_purpose = html.escape(purpose or "Live voice call with NUVOS")
    has_token = "true" if token else "false"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no" />
  <title>NUVOS Call</title>
  <style>
    :root {{
      --bg: #050814;
      --card: rgba(15, 23, 42, 0.85);
      --border: rgba(56, 189, 248, 0.28);
      --cyan: #22d3ee;
      --indigo: #818cf8;
      --green: #10b981;
      --red: #ef4444;
      --text: #f8fafc;
      --muted: #94a3b8;
    }}
    * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
    body {{
      margin: 0;
      min-height: 100dvh;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at 50% 18%, rgba(34,211,238,0.16), transparent 55%),
                  radial-gradient(circle at 80% 80%, rgba(129,140,248,0.14), transparent 55%),
                  var(--bg);
      color: var(--text);
      display: flex;
      justify-content: center;
      padding: 18px 14px 26px;
    }}
    .phone-shell {{
      width: 100%;
      max-width: 430px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 14px;
    }}
    .top-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 4px 4px;
    }}
    .brand {{
      font-weight: 800;
      letter-spacing: 2.5px;
      font-size: 13px;
      color: var(--cyan);
    }}
    .timer-pill {{
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
      background: var(--card);
      border: 1px solid var(--border);
      padding: 4px 10px;
      border-radius: 999px;
    }}
    .caller-stage {{
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
      gap: 10px;
      margin-top: 4px;
    }}
    .orb-wrap {{
      position: relative;
      width: 136px;
      height: 136px;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .orb-ring {{
      position: absolute;
      inset: 0;
      border-radius: 50%;
      border: 2px solid rgba(34, 211, 238, 0.45);
      box-shadow: 0 0 36px rgba(34, 211, 238, 0.35);
      animation: pulse 2.2s ease-in-out infinite;
    }}
    .orb-ring.live {{
      border-color: rgba(52, 211, 153, 0.75);
      box-shadow: 0 0 42px rgba(52, 211, 153, 0.45);
    }}
    .orb-core {{
      width: 92px;
      height: 92px;
      border-radius: 50%;
      background: radial-gradient(circle at 32% 30%, #bae6fd, #22d3ee 42%, #0f172a 95%);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 34px;
      font-weight: 800;
      color: #f8fafc;
      box-shadow: inset 0 0 18px rgba(255,255,255,0.25);
    }}
    @keyframes pulse {{
      0%, 100% {{ transform: scale(0.96); opacity: 0.7; }}
      50% {{ transform: scale(1.06); opacity: 1; }}
    }}
    .caller-title {{
      font-size: 22px;
      font-weight: 700;
      margin: 0;
    }}
    .status-sub {{
      font-size: 13px;
      color: var(--muted);
      margin: 0;
      max-width: 92%;
    }}
    .mode-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .mode-row {{
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 6px;
    }}
    .mode-btn {{
      background: rgba(30, 41, 59, 0.85);
      color: var(--muted);
      border: 1px solid rgba(71, 85, 105, 0.6);
      border-radius: 10px;
      padding: 8px 6px;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }}
    .mode-btn.active {{
      color: #ecfeff;
      background: rgba(14, 116, 144, 0.55);
      border-color: var(--cyan);
    }}
    .captions {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 12px;
      height: 185px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
      font-size: 13px;
      line-height: 1.4;
    }}
    .cap-line {{
      padding: 7px 10px;
      border-radius: 10px;
      max-width: 90%;
    }}
    .cap-nuvos {{
      align-self: flex-start;
      background: rgba(30, 41, 59, 0.9);
      border: 1px solid rgba(129, 140, 248, 0.35);
    }}
    .cap-caller {{
      align-self: flex-end;
      background: rgba(14, 116, 144, 0.55);
      border: 1px solid rgba(34, 211, 238, 0.45);
    }}
    .controls {{
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .btn-row {{
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 10px;
    }}
    button.ctrl {{
      border: none;
      border-radius: 999px;
      padding: 15px 12px;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      color: #fff;
    }}
    button.answer {{
      background: linear-gradient(135deg, #10b981, #059669);
      box-shadow: 0 8px 24px rgba(16, 185, 129, 0.35);
      width: 100%;
      font-size: 16px;
    }}
    button.mute {{
      background: rgba(30, 41, 59, 0.95);
      border: 1px solid rgba(100, 116, 139, 0.55);
    }}
    button.mute.on {{
      background: rgba(245, 158, 11, 0.25);
      border-color: #f59e0b;
      color: #fde68a;
    }}
    button.interrupt {{
      background: rgba(30, 41, 59, 0.95);
      border: 1px solid rgba(56, 189, 248, 0.55);
      color: #bae6fd;
    }}
    button.hangup {{
      background: linear-gradient(135deg, #ef4444, #dc2626);
    }}
    .hidden {{ display: none !important; }}
  </style>
</head>
<body>
  <main class="phone-shell">
    <div class="top-bar">
      <span class="brand">NUVOS • LIVE VOICE</span>
      <span class="timer-pill" id="timerPill">Ready</span>
    </div>

    <section class="caller-stage">
      <div class="orb-wrap">
        <div class="orb-ring" id="orbRing"></div>
        <div class="orb-core" id="orbCore">N</div>
      </div>
      <h1 class="caller-title" id="callerTitle">{safe_contact if contact_name else f"NUVOS for {safe_owner}"}</h1>
      <p class="status-sub" id="statusText">{safe_purpose}</p>
    </section>

    <section class="mode-card" id="modeCard">
      <div style="font-size:11px;font-weight:700;color:#94a3b8;letter-spacing:0.8px;">CALL MODE</div>
      <div class="mode-row">
        <button class="mode-btn" data-mode="outbound_owner">For {safe_owner}</button>
        <button class="mode-btn" data-mode="inbound_busy">Busy Mode</button>
        <button class="mode-btn" data-mode="outbound_other">On Behalf</button>
      </div>
    </section>

    <section class="captions" id="captions">
      <div class="cap-line cap-nuvos">Tap Answer / Start Call to talk live with NUVOS. You can interrupt anytime.</div>
    </section>

    <section class="controls">
      <button class="ctrl answer" id="startBtn">Answer / Start Call</button>
      <div class="btn-row hidden" id="inCallRow">
        <button class="ctrl mute" id="muteBtn">Mute</button>
        <button class="ctrl interrupt" id="interruptBtn">Interrupt</button>
        <button class="ctrl hangup" id="hangupBtn">Hang Up</button>
      </div>
    </section>
  </main>

  <script>
    const INITIAL_CFG = {cfg_json};
    const HAS_TOKEN = {has_token};
    let selectedMode = INITIAL_CFG.mode || "outbound_owner";

    const modeCard = document.getElementById("modeCard");
    if (HAS_TOKEN) modeCard.classList.add("hidden");

    const modeBtns = document.querySelectorAll(".mode-btn");
    function syncModeButtons() {{
      modeBtns.forEach(b => b.classList.toggle("active", b.dataset.mode === selectedMode));
    }}
    modeBtns.forEach(b => b.addEventListener("click", () => {{
      selectedMode = b.dataset.mode;
      syncModeButtons();
    }}));
    syncModeButtons();

    const startBtn = document.getElementById("startBtn");
    const inCallRow = document.getElementById("inCallRow");
    const muteBtn = document.getElementById("muteBtn");
    const interruptBtn = document.getElementById("interruptBtn");
    const hangupBtn = document.getElementById("hangupBtn");
    const statusText = document.getElementById("statusText");
    const timerPill = document.getElementById("timerPill");
    const orbRing = document.getElementById("orbRing");
    const captions = document.getElementById("captions");

    let ws = null;
    let audioCtx = null;
    let micStream = null;
    let processorNode = null;
    let isMuted = false;
    let nextPlayTime = 0;
    let activeSources = [];
    let callTimer = null;
    let startEpoch = 0;

    function addCaption(speaker, text) {{
      if (!text || !text.trim()) return;
      const div = document.createElement("div");
      div.className = "cap-line " + (speaker === "caller" ? "cap-caller" : "cap-nuvos");
      div.textContent = (speaker === "caller" ? "You: " : "NUVOS: ") + text.trim();
      captions.appendChild(div);
      captions.scrollTop = captions.scrollHeight;
    }}

    function clearPlayback() {{
      for (const src of activeSources) {{
        try {{ src.stop(); }} catch (_) {{}}
      }}
      activeSources = [];
      if (audioCtx) nextPlayTime = audioCtx.currentTime + 0.02;
    }}

    function resampleTo16kInt16(float32Input, inputRate) {{
      const targetRate = 16000;
      const ratio = inputRate / targetRate;
      const outLen = Math.max(1, Math.floor(float32Input.length / ratio));
      const pcm16 = new Int16Array(outLen);
      for (let i = 0; i < outLen; i++) {{
        const pos = i * ratio;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = float32Input[idx] || 0;
        const s1 = float32Input[Math.min(idx + 1, float32Input.length - 1)] || s0;
        const sample = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
        pcm16[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      }}
      return pcm16.buffer;
    }}

    function playPcm24kChunk(arrayBuffer) {{
      if (!audioCtx) return;
      const view = new Int16Array(arrayBuffer);
      if (!view.length) return;
      const floatBuf = audioCtx.createBuffer(1, view.length, 24000);
      const ch = floatBuf.getChannelData(0);
      for (let i = 0; i < view.length; i++) {{
        ch[i] = view[i] / 32768.0;
      }}
      const src = audioCtx.createBufferSource();
      src.buffer = floatBuf;
      src.connect(audioCtx.destination);
      const now = audioCtx.currentTime;
      if (nextPlayTime < now + 0.02) nextPlayTime = now + 0.03;
      src.start(nextPlayTime);
      nextPlayTime += floatBuf.duration;
      activeSources.push(src);
      src.onended = () => {{
        activeSources = activeSources.filter(s => s !== src);
      }};
    }}

    function updateTimer() {{
      const sec = Math.floor((Date.now() - startEpoch) / 1000);
      const mm = String(Math.floor(sec / 60)).padStart(2, "0");
      const ss = String(sec % 60).padStart(2, "0");
      timerPill.textContent = mm + ":" + ss;
    }}

    async function startCall() {{
      startBtn.disabled = true;
      statusText.textContent = "Connecting microphone & Gemini Live...";

      try {{
        const AudioContextCls = window.AudioContext || window.webkitAudioContext;
        audioCtx = new AudioContextCls();
        if (audioCtx.state === "suspended") await audioCtx.resume();

        micStream = await navigator.mediaDevices.getUserMedia({{
          audio: {{
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          }},
        }});

        const proto = location.protocol === "https:" ? "wss:" : "ws:";
        ws = new WebSocket(`${{proto}}//${{location.host}}/ws/mobile-call`);
        ws.binaryType = "arraybuffer";

        ws.onopen = () => {{
          ws.send(JSON.stringify({{
            type: "start",
            token: INITIAL_CFG.token || "",
            mode: selectedMode,
            contact_name: INITIAL_CFG.contactName || "",
            purpose: INITIAL_CFG.purpose || "",
          }}));

          const source = audioCtx.createMediaStreamSource(micStream);
          processorNode = audioCtx.createScriptProcessor(2048, 1, 1);
          processorNode.onaudioprocess = (ev) => {{
            if (!ws || ws.readyState !== WebSocket.OPEN || isMuted) return;
            const input = ev.inputBuffer.getChannelData(0);
            const pcmBuf = resampleTo16kInt16(input, audioCtx.sampleRate);
            ws.send(pcmBuf);
          }};
          source.connect(processorNode);
          processorNode.connect(audioCtx.destination);

          startBtn.classList.add("hidden");
          inCallRow.classList.remove("hidden");
          orbRing.classList.add("live");
          startEpoch = Date.now();
          callTimer = setInterval(updateTimer, 1000);
        }};

        ws.onmessage = (ev) => {{
          if (typeof ev.data === "string") {{
            const msg = JSON.parse(ev.data);
            if (msg.type === "ready") {{
              statusText.textContent = `Connected (${{msg.voice || "Puck"}} • Live Audio)`;
            }} else if (msg.type === "clear") {{
              clearPlayback();
            }} else if (msg.type === "transcript") {{
              addCaption(msg.speaker, msg.text);
            }} else if (msg.type === "error") {{
              statusText.textContent = msg.message || "Call error";
            }}
          }} else if (ev.data instanceof ArrayBuffer) {{
            playPcm24kChunk(ev.data);
          }}
        }};

        ws.onclose = () => endCall(false);
        ws.onerror = () => {{
          statusText.textContent = "Connection error.";
          endCall(false);
        }};
      }} catch (err) {{
        statusText.textContent = "Mic or connection blocked: " + err.message;
        startBtn.disabled = false;
      }}
    }}

    function endCall(sendStop = true) {{
      clearPlayback();
      if (callTimer) {{ clearInterval(callTimer); callTimer = null; }}
      if (processorNode) {{ try {{ processorNode.disconnect(); }} catch (_) {{}} processorNode = null; }}
      if (micStream) {{ micStream.getTracks().forEach(t => t.stop()); micStream = null; }}
      if (ws) {{
        if (sendStop && ws.readyState === WebSocket.OPEN) {{
          try {{ ws.send(JSON.stringify({{ type: "stop" }})); }} catch (_) {{}}
        }}
        try {{ ws.close(); }} catch (_) {{}}
        ws = null;
      }}
      orbRing.classList.remove("live");
      inCallRow.classList.add("hidden");
      startBtn.classList.remove("hidden");
      startBtn.disabled = false;
      timerPill.textContent = "Ended";
      statusText.textContent = "Call ended. Tap to call again.";
    }}

    startBtn.addEventListener("click", startCall);
    hangupBtn.addEventListener("click", () => endCall(true));
    muteBtn.addEventListener("click", () => {{
      isMuted = !isMuted;
      muteBtn.classList.toggle("on", isMuted);
      muteBtn.textContent = isMuted ? "Unmute" : "Mute";
    }});
    interruptBtn.addEventListener("click", clearPlayback);
  </script>
</body>
</html>
"""
