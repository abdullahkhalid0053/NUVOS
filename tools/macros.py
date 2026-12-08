"""Multi-step named workflow macros backed by config/macros.json."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from core.events import EventBus
from core.safety import SafetyDecision, SafetyGate, SafetyTier
from tools.registry import ToolDefinition
from tools.system_controls import set_brightness, set_volume, toggle_mute
from tools.web_actions import open_url, play_youtube

logger = logging.getLogger("nuvos.tools.macros")


class MacroEngine:
    """Loads, matches, saves, and executes multi-step desktop workflow macros."""

    def __init__(self, macros_file: Path) -> None:
        self.macros_file = Path(macros_file)
        self.macros_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.macros_file.exists():
            self.macros_file.write_text('{"macros": []}', encoding="utf-8")

    def load_macros(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.macros_file.read_text(encoding="utf-8"))
            macros = data.get("macros", [])
            return macros if isinstance(macros, list) else []
        except Exception as exc:
            logger.error("Failed to parse macros.json: %s", exc)
            return []

    def save_all_macros(self, macros: list[dict[str, Any]]) -> None:
        payload = {"macros": macros}
        self.macros_file.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def list_macro_names(self) -> list[str]:
        return [str(m.get("name", "")) for m in self.load_macros() if m.get("name")]

    def find_macro(self, query: str) -> dict[str, Any] | None:
        q = (query or "").strip().lower()
        if not q:
            return None

        best_macro: dict[str, Any] | None = None
        best_score = 0.0

        for macro in self.load_macros():
            name = str(macro.get("name", "")).lower()
            triggers = [str(t).lower() for t in macro.get("triggers", [])]
            candidates = [name, name.replace("_", " "), *triggers]
            for cand in candidates:
                if not cand:
                    continue
                if q == cand:
                    return macro
                score = fuzz.WRatio(q, cand)
                if score > best_score:
                    best_score = score
                    best_macro = macro

        return best_macro if best_score >= 68 else None

    def save_macro(
        self,
        name: str,
        description: str,
        triggers: list[str],
        steps: list[dict[str, Any]],
    ) -> str:
        clean_name = name.strip().lower().replace(" ", "_")
        macros = [m for m in self.load_macros() if str(m.get("name", "")).lower() != clean_name]
        macros.append(
            {
                "name": clean_name,
                "description": description.strip(),
                "triggers": [t.strip() for t in triggers if t.strip()],
                "steps": steps,
            }
        )
        self.save_all_macros(macros)
        return f"Saved macro '{clean_name}' with {len(steps)} step(s)."

    def execute_macro(
        self,
        name_or_phrase: str,
        safety: SafetyGate | None = None,
        tts: Any = None,
        stt: Any = None,
        events: EventBus | None = None,
        confirm_timeout: float = 8.0,
    ) -> str:
        macro = self.find_macro(name_or_phrase)
        if macro is None:
            available = ", ".join(self.list_macro_names()) or "none"
            return f"No macro matched '{name_or_phrase}'. Available macros: {available}."

        macro_name = str(macro.get("name", "macro"))
        steps = macro.get("steps") or []
        results: list[str] = []

        for step in steps:
            action = str(step.get("action", "")).strip().lower()
            if action == "launch_app":
                target = str(step.get("target", "")).strip()
                if target:
                    try:
                        subprocess.Popen(target, shell=True)
                        results.append(f"launched {target}")
                    except Exception as exc:
                        results.append(f"failed to launch {target}: {exc}")
            elif action == "open_url":
                url = str(step.get("url", "")).strip()
                if url:
                    open_url(url)
                    results.append(f"opened {url}")
            elif action == "play_youtube":
                query = str(step.get("query", "")).strip()
                if query:
                    play_youtube(query)
                    results.append(f"played '{query}' on YouTube")
            elif action == "set_brightness":
                level = int(step.get("level", 70))
                results.append(set_brightness(level))
            elif action == "set_volume":
                level = int(step.get("level", 50))
                results.append(set_volume(level))
            elif action == "mute_audio":
                mute = bool(step.get("mute", True))
                results.append(toggle_mute(mute))
            elif action == "close_apps":
                processes = [str(p) for p in step.get("processes", []) if p]
                if processes:
                    if safety is not None and events is not None:
                        decision = SafetyDecision(
                            SafetyTier.DESTRUCTIVE,
                            f"Macro {macro_name} wants to close {', '.join(processes)}.",
                            f"Macro {macro_name} will close {', '.join(processes)}. Say confirm or yes to close them.",
                        )
                        if not safety.request_confirmation(
                            decision, tts=tts, stt=stt, events=events, timeout=confirm_timeout
                        ):
                            results.append(f"skipped closing {', '.join(processes)}")
                            continue
                    closed = []
                    for proc_name in processes:
                        res = subprocess.run(
                            ["taskkill", "/IM", proc_name, "/F"],
                            capture_output=True,
                            text=True,
                        )
                        if res.returncode == 0:
                            closed.append(proc_name)
                    results.append(
                        f"closed {', '.join(closed)}"
                        if closed
                        else "no distracting apps were running"
                    )
            else:
                results.append(f"skipped unknown action '{action}'")

        return f"Executed macro '{macro_name}': " + "; ".join(results)


def build_macro_tools(
    engine: MacroEngine,
    safety: SafetyGate | None = None,
    tts: Any = None,
    stt: Any = None,
    events: EventBus | None = None,
    confirm_timeout: float = 8.0,
) -> list[ToolDefinition]:
    """Build ToolDefinition list for listing, running, and saving macros."""

    def _list_macros() -> str:
        macros = engine.load_macros()
        if not macros:
            return "No workflow macros are configured."
        lines = [
            f"- {m.get('name')}: {m.get('description', '')} (triggers: {', '.join(m.get('triggers', []))})"
            for m in macros
        ]
        return "\n".join(lines)

    return [
        ToolDefinition(
            name="list_macros",
            description="List all configured multi-step workflow macros and their trigger phrases.",
            parameters={"type": "object", "properties": {}},
            handler=_list_macros,
        ),
        ToolDefinition(
            name="run_macro",
            description="Run a named multi-step workflow macro such as 'coding mode', 'study mode', 'meeting mode', or 'chill mode'.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Macro name or spoken trigger phrase.",
                    }
                },
                "required": ["name"],
            },
            handler=lambda name: engine.execute_macro(
                name,
                safety=safety,
                tts=tts,
                stt=stt,
                events=events,
                confirm_timeout=confirm_timeout,
            ),
        ),
        ToolDefinition(
            name="save_macro",
            description="Save a new multi-step workflow macro into config/macros.json.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short macro identifier."},
                    "description": {"type": "string", "description": "What the macro does."},
                    "triggers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Voice phrases that trigger this macro.",
                    },
                    "steps": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "List of step dicts (action: launch_app, open_url, play_youtube, set_brightness, set_volume, mute_audio, close_apps).",
                    },
                },
                "required": ["name", "description", "triggers", "steps"],
            },
            handler=engine.save_macro,
        ),
    ]
