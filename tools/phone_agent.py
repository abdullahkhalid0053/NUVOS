"""Outbound & inbound phone-call tools backed by Twilio Media Streams + Gemini Live."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from typing import Any

import httpx
import uvicorn

from config.settings import NuvosSettings
from core.memory import MemoryStore
from server.phone_prompts import (
    CallMode,
    CallSessionContext,
    build_opening_trigger,
    build_phone_system_prompt,
)
from server.twilio_bridge import CallContextStore, create_app
from tools.registry import ToolDefinition

logger = logging.getLogger("nuvos.tools.phone")


class PhoneBridgeManager:
    """Manages an embedded background Twilio/Mobile Gemini Live server and Cloudflare tunnel."""

    _TRYCLOUDFLARE_RE = re.compile(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)")

    def __init__(self, settings: NuvosSettings, memory: MemoryStore) -> None:
        self.settings = settings
        self.memory = memory
        self.context_store = CallContextStore()
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._port: int | None = None
        self._tunnel_proc: subprocess.Popen[str] | None = None
        self._tunnel_url: str = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def has_twilio_config(self) -> bool:
        return all(
            bool(v)
            for v in (
                self.settings.twilio_account_sid,
                self.settings.twilio_auth_token,
                self.settings.twilio_from_number,
                self.settings.twilio_public_url,
            )
        )

    def ensure_running(self, port: int | None = None) -> str:
        target_port = int(port or self.settings.phone_bridge_port)
        with self._lock:
            if self.is_running:
                return (
                    f"Phone bridge is already running on "
                    f"{self.settings.phone_bridge_host}:{self._port}."
                )

            app = create_app(
                settings=self.settings,
                memory=self.memory,
                context_store=self.context_store,
            )
            config = uvicorn.Config(
                app,
                host=self.settings.phone_bridge_host,
                port=target_port,
                log_level="warning",
                log_config=None,
                use_colors=False,
            )
            server = uvicorn.Server(config)
            thread = threading.Thread(
                target=server.run,
                name="nuvos-phone-bridge",
                daemon=True,
            )
            thread.start()
            self._server = server
            self._thread = thread
            self._port = target_port

        # Wait briefly for socket bind
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not thread.is_alive():
                logger.error("Phone bridge thread exited unexpectedly before binding port %s.", target_port)
                break
            try:
                with socket.create_connection(("127.0.0.1", target_port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.08)

        return (
            f"Started NUVOS phone bridge on {self.settings.phone_bridge_host}:{target_port} "
            f"(model={self.settings.gemini_live_model}, voice={self.settings.gemini_live_voice})."
        )

    def ensure_public_url(self, port: int | None = None) -> str:
        """Return TWILIO_PUBLIC_URL or launch a free Cloudflare Quick Tunnel."""
        if self.settings.twilio_public_url:
            return self.settings.twilio_public_url.rstrip("/")

        target_port = int(port or self._port or self.settings.phone_bridge_port)
        self.ensure_running(port=target_port)

        with self._lock:
            if self._tunnel_url and self._tunnel_proc and self._tunnel_proc.poll() is None:
                return self._tunnel_url

            cf_exe = self.settings.cloudflared_executable
            cf_bin = str(cf_exe) if cf_exe.exists() else (shutil.which("cloudflared") or "")
            if not cf_bin:
                return f"http://127.0.0.1:{target_port}"

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                [
                    cf_bin,
                    "tunnel",
                    "--url",
                    f"http://127.0.0.1:{target_port}",
                    "--no-autoupdate",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            self._tunnel_proc = proc
            self._tunnel_url = ""

        found_event = threading.Event()
        found_holder: list[str] = []

        def _scan_output() -> None:
            if proc.stdout is None:
                return
            for line in proc.stdout:
                m = self._TRYCLOUDFLARE_RE.search(line)
                if m:
                    found_holder.append(m.group(1))
                    found_event.set()
                    return

        scanner = threading.Thread(target=_scan_output, name="nuvos-cf-scan", daemon=True)
        scanner.start()

        if found_event.wait(timeout=18.0) and found_holder:
            with self._lock:
                self._tunnel_url = found_holder[0]
            logger.info("Cloudflare Quick Tunnel active: %s", found_holder[0])
            return found_holder[0]

        logger.warning("Timed out waiting for Cloudflare Quick Tunnel URL; using localhost fallback.")
        return f"http://127.0.0.1:{target_port}"

    async def send_ntfy_ring(
        self,
        call_url: str,
        title: str,
        message: str,
    ) -> tuple[bool, str]:
        """Send an urgent push notification with one-tap Answer Call action via ntfy."""
        topic = self.settings.ntfy_topic.strip()
        if not topic:
            return (False, "NTFY_TOPIC is not configured.")
        endpoint = f"{self.settings.ntfy_server.rstrip('/')}/{topic}"
        headers = {
            "Title": title[:120],
            "Priority": "urgent",
            "Tags": "telephone_receiver,sparkles",
            "Click": call_url,
            "Actions": f"view, Answer Call, {call_url}, clear=true",
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(endpoint, content=message.encode("utf-8"), headers=headers)
                if resp.status_code < 400:
                    return (True, endpoint)
                return (False, f"HTTP {resp.status_code}: {resp.text[:160]}")
        except Exception as exc:
            return (False, str(exc))

    async def ring_owner_mobile(
        self,
        message: str,
        reason: str = "",
        mode: CallMode = CallMode.OUTBOUND_OWNER,
        contact_name: str = "",
        send_push: bool = True,
    ) -> str:
        """Start bridge + HTTPS tunnel, register live context, and ring owner's phone via ntfy."""
        if not self.settings.gemini_api_key:
            return "GEMINI_API_KEY is not set in .env, so Gemini Live audio cannot connect."

        public_url = await asyncio.to_thread(self.ensure_public_url)
        live_ctx = self.memory.build_phone_context(
            owner_name=self.settings.owner_name,
            phone_number=self.settings.owner_phone_number,
            contact_name=contact_name or self.settings.owner_name,
        )
        ctx = CallSessionContext(
            mode=mode,
            owner_name=self.settings.owner_name,
            contact_name=contact_name,
            phone_number=self.settings.owner_phone_number,
            purpose=(f"{message}" + (f" ({reason})" if reason else "")).strip(),
            live_context=live_ctx,
        )
        token = self.context_store.put(ctx)
        call_url = f"{public_url}/call?token={urllib.parse.quote(token)}"

        if send_push and self.settings.ntfy_topic:
            ok, detail = await self.send_ntfy_ring(
                call_url=call_url,
                title=f"NUVOS Calling {self.settings.owner_name}",
                message=ctx.purpose or "Tap Answer Call to talk live with NUVOS.",
            )
            if ok:
                return (
                    f"Ringing your phone via ntfy topic '{self.settings.ntfy_topic}'. "
                    f"Tap Answer Call on your phone or open {call_url}"
                )
            return f"Live call link ready at {call_url} (ntfy alert note: {detail})."

        return f"Live mobile call ready at {call_url}"

    def stop(self) -> None:
        with self._lock:
            if self._server is not None:
                self._server.should_exit = True
            self._server = None
            self._thread = None
            if self._tunnel_proc is not None:
                try:
                    self._tunnel_proc.terminate()
                except Exception:
                    pass
                self._tunnel_proc = None
            self._tunnel_url = ""

    async def place_outbound_call(
        self,
        mode: CallMode,
        to_number: str,
        contact_name: str,
        purpose: str,
    ) -> str:
        """Prepare live memory context, register call token, and dial via Twilio REST API."""
        missing: list[str] = []
        if not self.settings.twilio_account_sid:
            missing.append("TWILIO_ACCOUNT_SID")
        if not self.settings.twilio_auth_token:
            missing.append("TWILIO_AUTH_TOKEN")
        if not self.settings.twilio_from_number:
            missing.append("TWILIO_FROM_NUMBER")
        if not self.settings.twilio_public_url:
            missing.append("TWILIO_PUBLIC_URL")
        if not self.settings.gemini_api_key:
            missing.append("GEMINI_API_KEY")
        if missing:
            return (
                "Phone calling is not configured yet. Please set these values in .env: "
                + ", ".join(missing)
                + "."
            )

        if not to_number.strip():
            return "No destination phone number was found. Save the contact or set OWNER_PHONE_NUMBER in .env."

        self.ensure_running()

        live_ctx = self.memory.build_phone_context(
            owner_name=self.settings.owner_name,
            phone_number=to_number,
            contact_name=contact_name,
        )
        ctx = CallSessionContext(
            mode=mode,
            owner_name=self.settings.owner_name,
            contact_name=contact_name,
            phone_number=to_number.strip(),
            purpose=purpose.strip(),
            live_context=live_ctx,
        )
        token = self.context_store.put(ctx)

        # Also register over HTTP if an external bridge instance is handling public traffic
        twiml_url = (
            f"{self.settings.twilio_public_url}/twiml/outbound"
            f"?token={urllib.parse.quote(token)}"
        )
        twilio_endpoint = (
            f"https://api.twilio.com/2010-04-01/Accounts/"
            f"{self.settings.twilio_account_sid}/Calls.json"
        )

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                twilio_endpoint,
                auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token),
                data={
                    "To": to_number.strip(),
                    "From": self.settings.twilio_from_number.strip(),
                    "Url": twiml_url,
                },
            )
            if resp.status_code >= 400:
                return f"Twilio API error ({resp.status_code}): {resp.text[:300]}"
            payload = resp.json()

        call_sid = str(payload.get("sid") or "")
        ctx.call_sid = call_sid
        target_label = contact_name or to_number
        return f"Calling {target_label} now (Call SID: {call_sid})."


def build_phone_tools(
    settings: NuvosSettings,
    memory: MemoryStore,
    bridge_manager: PhoneBridgeManager | None = None,
) -> list[ToolDefinition]:
    """Build ToolDefinition list for NUVOS's phone-call engine."""
    manager = bridge_manager or PhoneBridgeManager(settings, memory)

    async def call_owner(message: str, reason: str = "") -> str:
        if manager.has_twilio_config and settings.owner_phone_number:
            purpose = f"{message}" + (f" ({reason})" if reason else "")
            return await manager.place_outbound_call(
                mode=CallMode.OUTBOUND_OWNER,
                to_number=settings.owner_phone_number,
                contact_name=settings.owner_name,
                purpose=purpose.strip(),
            )
        return await manager.ring_owner_mobile(
            message=message,
            reason=reason,
            mode=CallMode.OUTBOUND_OWNER,
            send_push=True,
        )

    async def get_mobile_call_link(
        mode: str = "outbound_owner",
        contact_name: str = "",
        message: str = "",
    ) -> str:
        try:
            call_mode = CallMode(mode.strip().lower())
        except ValueError:
            call_mode = CallMode.OUTBOUND_OWNER
        return await manager.ring_owner_mobile(
            message=message or "Quick live call with NUVOS",
            mode=call_mode,
            contact_name=contact_name,
            send_push=(call_mode == CallMode.OUTBOUND_OWNER),
        )

    async def call_person(
        recipient: str,
        message: str,
        phone_number: str = "",
    ) -> str:
        contact = memory.get_contact_by_name(recipient)
        resolved_phone = phone_number.strip() or (contact["phone"] if contact else "")
        resolved_name = contact["display_name"] if contact else recipient.strip()
        if not resolved_phone:
            return (
                f"I don't have a phone number for {recipient}. "
                "Say 'save contact' with their number or provide phone_number."
            )
        return await manager.place_outbound_call(
            mode=CallMode.OUTBOUND_OTHER,
            to_number=resolved_phone,
            contact_name=resolved_name,
            purpose=message,
        )

    def get_recent_calls(limit: int = 5) -> str:
        calls = memory.get_recent_calls(limit=limit)
        if not calls:
            return "No recent phone calls logged yet."
        lines: list[str] = []
        for c in calls:
            who = c.get("contact_name") or c.get("phone_number") or "Unknown"
            urgent_tag = " [URGENT]" if c.get("urgent") else ""
            lines.append(
                f"- {c.get('direction', '')} with {who}{urgent_tag}: {c.get('summary', '')} ({c.get('created_at', '')})"
            )
        return "\n".join(lines)

    def start_phone_bridge(port: int | None = None) -> str:
        return manager.ensure_running(port=port)

    def preview_call_persona(
        mode: str = "inbound_busy",
        contact_name: str = "",
        message: str = "",
    ) -> str:
        try:
            call_mode = CallMode(mode.strip().lower())
        except ValueError:
            call_mode = CallMode.INBOUND_BUSY

        contact = memory.get_contact_by_name(contact_name) if contact_name else None
        phone = contact["phone"] if contact else ""
        resolved_name = (
            (contact["display_name"] if contact else contact_name)
            or (settings.owner_name if call_mode == CallMode.OUTBOUND_OWNER else "")
        )
        live_ctx = memory.build_phone_context(
            owner_name=settings.owner_name,
            phone_number=phone,
            contact_name=resolved_name,
        )
        ctx = CallSessionContext(
            mode=call_mode,
            owner_name=settings.owner_name,
            contact_name=resolved_name,
            phone_number=phone,
            purpose=message,
            live_context=live_ctx,
        )
        prompt = build_phone_system_prompt(ctx)
        opener = build_opening_trigger(ctx)
        return (
            f"Model={settings.gemini_live_model}, Voice={settings.gemini_live_voice}, "
            f"VAD=(start=HIGH, end=HIGH, prefix={settings.phone_vad_prefix_padding_ms}ms, "
            f"silence={settings.phone_vad_silence_ms}ms, barge_in=START_OF_ACTIVITY_INTERRUPTS)\n\n"
            f"Opening cue: {opener}\n\n{prompt}"
        )

    return [
        ToolDefinition(
            name="call_owner",
            description=(
                "Call the owner directly on their phone using NUVOS's casual Gemini Live voice "
                "(e.g. to notify that a build finished or an urgent event happened)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "What NUVOS should tell or ask the owner on the call.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Optional extra background context.",
                    },
                },
                "required": ["message"],
            },
            handler=call_owner,
            is_async=True,
        ),
        ToolDefinition(
            name="call_person",
            description=(
                "Place an outbound phone call to a contact or phone number on the owner's behalf "
                "using natural conversational speech and live status context."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": "Contact name (looked up in memory) or label.",
                    },
                    "message": {
                        "type": "string",
                        "description": "What NUVOS should communicate on the owner's behalf.",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "Optional E.164 phone number if contact isn't saved yet.",
                    },
                },
                "required": ["recipient", "message"],
            },
            handler=call_person,
            is_async=True,
        ),
        ToolDefinition(
            name="get_mobile_call_link",
            description=(
                "Start NUVOS's mobile WebRTC/WebSocket live voice bridge + free Cloudflare HTTPS tunnel, "
                "ring your phone via ntfy, and return the live /call link (no Twilio needed)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["outbound_owner", "inbound_busy", "outbound_other"],
                        "description": "Call mode for the mobile voice session.",
                    },
                    "contact_name": {
                        "type": "string",
                        "description": "Optional caller or recipient name.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Optional reason or update for the call.",
                    },
                },
            },
            handler=get_mobile_call_link,
            is_async=True,
        ),
        ToolDefinition(
            name="get_recent_calls",
            description="Review recent inbound and outbound phone call summaries and urgent flags.",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of call records to return (default 5).",
                    }
                },
            },
            handler=get_recent_calls,
        ),
        ToolDefinition(
            name="start_phone_bridge",
            description="Start the local Twilio Media Streams <-> Gemini Live WebSocket bridge server.",
            parameters={
                "type": "object",
                "properties": {
                    "port": {
                        "type": "integer",
                        "description": "Optional port override (defaults to PHONE_BRIDGE_PORT).",
                    }
                },
            },
            handler=start_phone_bridge,
        ),
        ToolDefinition(
            name="preview_call_persona",
            description=(
                "Preview the live memory context, Gemini Live voice/VAD config, and conversational "
                "persona prompt for outbound_owner, inbound_busy, or outbound_other calls."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["outbound_owner", "inbound_busy", "outbound_other"],
                        "description": "Phone call mode to preview.",
                    },
                    "contact_name": {
                        "type": "string",
                        "description": "Optional caller or recipient name.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Optional call reason/purpose.",
                    },
                },
            },
            handler=preview_call_persona,
        ),
    ]
