"""Fast tool-calling LLM router supporting Gemini (primary) and Ollama (local)."""

from __future__ import annotations

from dataclasses import dataclass, field
import copy
import json
import logging
import time
from typing import Any, Callable, Literal
import uuid

import httpx
from google import genai
from google.genai import types

from config.settings import NuvosSettings

logger = logging.getLogger("nuvos.llm")

_GEMINI_UNSUPPORTED_KEYS = {
    "$schema",
    "additionalProperties",
    "default",
    "title",
    "$id",
    "$comment",
    "examples",
    "readOnly",
    "writeOnly",
    "const",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "patternProperties",
    "propertyNames",
    "unevaluatedProperties",
    "minLength",
    "maxLength",
    "pattern",
    "format",
}

_VALID_GEMINI_TYPES = {"STRING", "NUMBER", "INTEGER", "BOOLEAN", "ARRAY", "OBJECT"}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_content: Any = None


def _resolve_refs(node: Any, defs: dict[str, Any], depth: int = 0) -> Any:
    if depth > 12:
        return {"type": "string"}
    if isinstance(node, list):
        return [_resolve_refs(item, defs, depth + 1) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref = str(node["$ref"])
        ref_name = ref.split("/")[-1]
        if ref_name in defs:
            merged = copy.deepcopy(defs[ref_name])
            for k, v in node.items():
                if k != "$ref":
                    merged.setdefault(k, v)
            return _resolve_refs(merged, defs, depth + 1)
        return {"type": "string", "description": node.get("description", "")}

    return {
        k: _resolve_refs(v, defs, depth + 1)
        for k, v in node.items()
        if k not in {"$defs", "definitions"}
    }


def sanitize_schema_for_gemini(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Recursively convert an arbitrary JSON Schema into a Gemini-safe Schema dict."""
    if not schema or not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    defs: dict[str, Any] = {}
    for key in ("$defs", "definitions"):
        if isinstance(schema.get(key), dict):
            defs.update(schema[key])

    resolved = _resolve_refs(copy.deepcopy(schema), defs)

    def _clean(node: Any) -> dict[str, Any]:
        if not isinstance(node, dict):
            return {"type": "STRING"}

        # Handle anyOf / oneOf (common in Pydantic v2 Optional[...] fields)
        for union_key in ("anyOf", "oneOf"):
            if union_key in node and isinstance(node[union_key], list):
                non_null = [
                    opt
                    for opt in node[union_key]
                    if isinstance(opt, dict) and opt.get("type") != "null"
                ]
                chosen = copy.deepcopy(non_null[0]) if non_null else {"type": "string"}
                if "description" in node and "description" not in chosen:
                    chosen["description"] = node["description"]
                if "enum" in node and "enum" not in chosen:
                    chosen["enum"] = node["enum"]
                node = chosen
                break

        cleaned: dict[str, Any] = {}
        raw_type = node.get("type")
        if isinstance(raw_type, list):
            non_null_types = [t for t in raw_type if t != "null"]
            raw_type = non_null_types[0] if non_null_types else "string"

        if isinstance(raw_type, str):
            upper_t = raw_type.upper()
            cleaned["type"] = upper_t if upper_t in _VALID_GEMINI_TYPES else "STRING"
        elif "properties" in node:
            cleaned["type"] = "OBJECT"
        elif "items" in node:
            cleaned["type"] = "ARRAY"
        else:
            cleaned["type"] = "STRING"

        if "description" in node and isinstance(node["description"], str):
            cleaned["description"] = node["description"]

        if "enum" in node and isinstance(node["enum"], list) and node["enum"]:
            cleaned["enum"] = [str(v) for v in node["enum"] if v is not None]
            if cleaned["type"] not in {"STRING", "INTEGER", "NUMBER"}:
                cleaned["type"] = "STRING"

        if cleaned["type"] == "ARRAY":
            items = node.get("items")
            cleaned["items"] = _clean(items) if isinstance(items, dict) else {"type": "STRING"}

        if cleaned["type"] == "OBJECT":
            props_raw = node.get("properties")
            props_clean: dict[str, Any] = {}
            if isinstance(props_raw, dict):
                for prop_name, prop_schema in props_raw.items():
                    props_clean[str(prop_name)] = _clean(prop_schema)
            cleaned["properties"] = props_clean
            req = node.get("required")
            if isinstance(req, list):
                valid_req = [str(r) for r in req if str(r) in props_clean]
                if valid_req:
                    cleaned["required"] = valid_req

        for k in list(cleaned.keys()):
            if k in _GEMINI_UNSUPPORTED_KEYS:
                cleaned.pop(k, None)

        return cleaned

    out = _clean(resolved)
    if out.get("type") != "OBJECT":
        out = {"type": "OBJECT", "properties": {}}
    out.setdefault("properties", {})
    return out


class LLMRouter:
    """Routes multi-turn tool-calling requests to Gemini or local Ollama."""

    def __init__(self, settings: NuvosSettings) -> None:
        self.settings = settings
        self.provider: Literal["gemini", "ollama"] = settings.llm_provider
        self._gemini_client: genai.Client | None = None
        self.active_gemini_model: str = settings.gemini_model
        self._model_cooldown_until: dict[str, float] = {}

    def set_provider(self, provider: Literal["gemini", "ollama"]) -> None:
        self.provider = provider
        logger.info("LLM provider switched to: %s", provider)

    def update_gemini_config(self, api_key: str = "", model: str = "") -> None:
        """Update Gemini API key and/or primary model at runtime and reset cooldowns."""
        clean_key = (api_key or "").strip()
        clean_model = (model or "").strip()
        changed = False
        if clean_key:
            self.settings.gemini_api_key = clean_key
            self._gemini_client = None
            changed = True
        if clean_model:
            self.settings.gemini_model = clean_model
            self.active_gemini_model = clean_model
            changed = True
        if changed:
            self._model_cooldown_until.clear()
            logger.info("Gemini runtime config updated (model=%s).", self.active_gemini_model)

    def _get_gemini_client(self) -> genai.Client:
        if not self.settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to your .env file or switch NUVOS to Ollama."
            )
        if self._gemini_client is None:
            self._gemini_client = genai.Client(
                api_key=self.settings.gemini_api_key,
                http_options=types.HttpOptions(
                    timeout=15000,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
        return self._gemini_client

    def _candidate_gemini_models(self) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()
        for model in (self.settings.gemini_model, *self.settings.gemini_fallback_models):
            name = (model or "").strip()
            if name and name not in seen:
                seen.add(name)
                ordered.append(name)

        now = time.monotonic()
        ready = [m for m in ordered if now >= self._model_cooldown_until.get(m, 0.0)]
        cooling = [m for m in ordered if now < self._model_cooldown_until.get(m, 0.0)]
        return ready + cooling

    @staticmethod
    def _classify_gemini_retryable(exc: Exception) -> float | None:
        if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.ConnectError)):
            return 300.0
        msg = str(exc).lower()
        if any(tok in msg for tok in ("429", "resource_exhausted", "quota", "404", "not_found")):
            return 300.0
        if any(
            tok in msg
            for tok in ("503", "unavailable", "high demand", "overloaded", "timed out", "timeout", "500", "502", "504")
        ):
            return 300.0
        return None

    @staticmethod
    def build_gemini_declarations(
        tools: list[dict[str, Any]],
    ) -> list[types.FunctionDeclaration]:
        declarations: list[types.FunctionDeclaration] = []
        for t in tools:
            sanitized = sanitize_schema_for_gemini(t.get("parameters"))
            decl = types.FunctionDeclaration(
                name=t["name"],
                description=str(t.get("description") or t["name"])[:1024],
                parameters=sanitized,  # type: ignore[arg-type]
            )
            declarations.append(decl)
        return declarations

    @staticmethod
    def build_ollama_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ollama_tools: list[dict[str, Any]] = []
        for t in tools:
            params = t.get("parameters") or {"type": "object", "properties": {}}
            ollama_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": str(t.get("description") or t["name"]),
                        "parameters": params,
                    },
                }
            )
        return ollama_tools

    async def chat_turn(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text_chunk: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        if self.provider == "ollama":
            resp = await self._chat_ollama(system_prompt, messages, tools)
            if on_text_chunk is not None and resp.text:
                on_text_chunk(resp.text)
            return resp
        return await self._chat_gemini(
            system_prompt, messages, tools, on_text_chunk=on_text_chunk
        )

    @staticmethod
    def _collect_parts(
        parts: Any,
        text_parts: list[str],
        tool_calls: list[ToolCall],
        on_text_chunk: Callable[[str], None] | None = None,
    ) -> bool:
        emitted = False
        for part in parts or ():
            part_txt = getattr(part, "text", None)
            if part_txt:
                text_parts.append(part_txt)
                if on_text_chunk is not None:
                    on_text_chunk(part_txt)
                    emitted = True
            fc = getattr(part, "function_call", None)
            if fc is not None:
                args = dict(fc.args) if getattr(fc, "args", None) else {}
                tool_calls.append(
                    ToolCall(
                        id=getattr(fc, "id", None) or str(uuid.uuid4()),
                        name=str(fc.name),
                        arguments=args,
                    )
                )
        return emitted

    async def _chat_gemini(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text_chunk: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        client = self._get_gemini_client()
        declarations = self.build_gemini_declarations(tools)
        gemini_tools = (
            [types.Tool(function_declarations=declarations)] if declarations else None
        )

        contents = self._to_gemini_contents(messages)
        candidates_models = self._candidate_gemini_models()
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        raw_content: Any = None
        used_stream = False
        last_exc: Exception | None = None

        can_stream = (
            on_text_chunk is not None
            and hasattr(client.aio.models, "generate_content_stream")
        )

        for idx, candidate in enumerate(candidates_models):
            config_kwargs: dict[str, Any] = {
                "system_instruction": system_prompt,
                "tools": gemini_tools,
                "temperature": 0.2,
            }
            if candidate.strip().lower().startswith("gemini-4"):
                config_kwargs["thinking_config"] = types.ThinkingConfig(
                    thinking_level="LOW"  # type: ignore[arg-type]
                )
            config = types.GenerateContentConfig(**config_kwargs)

            text_parts = []
            tool_calls = []
            raw_content = None
            used_stream = False
            emitted_any = False

            try:
                if can_stream:
                    used_stream = True
                    collected_parts: list[Any] = []
                    stream = await client.aio.models.generate_content_stream(
                        model=candidate,
                        contents=contents,
                        config=config,
                    )
                    async for chunk in stream:
                        cands = getattr(chunk, "candidates", None) or []
                        c_obj = cands[0].content if cands else None
                        c_parts = getattr(c_obj, "parts", None) or ()
                        for part in c_parts:
                            collected_parts.append(part)
                        if self._collect_parts(
                            c_parts,
                            text_parts,
                            tool_calls,
                            on_text_chunk=on_text_chunk,
                        ):
                            emitted_any = True
                    raw_content = (
                        types.Content(role="model", parts=collected_parts)
                        if collected_parts
                        else None
                    )
                else:
                    response = await client.aio.models.generate_content(
                        model=candidate,
                        contents=contents,
                        config=config,
                    )
                    cands = getattr(response, "candidates", None) or []
                    raw_content = cands[0].content if cands else None
                    if raw_content and getattr(raw_content, "parts", None):
                        self._collect_parts(
                            raw_content.parts,
                            text_parts,
                            tool_calls,
                            on_text_chunk=None,
                        )

                self.active_gemini_model = candidate
                if idx > 0 or candidate != self.settings.gemini_model:
                    logger.info("Using Gemini fallback model: %s", candidate)
                break
            except Exception as exc:
                if emitted_any:
                    raise
                cooldown = self._classify_gemini_retryable(exc)
                if cooldown is None:
                    raise
                self._model_cooldown_until[candidate] = time.monotonic() + cooldown
                logger.warning(
                    "Gemini model %s unavailable (%s); trying next fallback...",
                    candidate,
                    (str(exc).splitlines() or [exc.__class__.__name__])[0][:140],
                )
                last_exc = exc
        else:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError("No Gemini model candidates configured.")

        final_text = (
            "".join(text_parts).strip()
            if used_stream
            else "\n".join(text_parts).strip()
        )
        if not used_stream and on_text_chunk is not None and final_text:
            on_text_chunk(final_text)

        return LLMResponse(
            text=final_text,
            tool_calls=tool_calls,
            raw_content=raw_content,
        )

    @staticmethod
    def _to_gemini_contents(messages: list[dict[str, Any]]) -> list[types.Content]:
        contents: list[types.Content] = []
        for msg in messages:
            role = msg.get("role")
            if role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=str(msg.get("content", "")))],
                    )
                )
            elif role == "assistant":
                raw = msg.get("raw_content")
                if isinstance(raw, types.Content):
                    contents.append(raw)
                else:
                    parts: list[types.Part] = []
                    if msg.get("content"):
                        parts.append(types.Part.from_text(text=str(msg["content"])))
                    for tc in msg.get("tool_calls", []):
                        parts.append(
                            types.Part.from_function_call(
                                name=tc["name"],
                                args=tc.get("arguments") or {},
                            )
                        )
                    if parts:
                        contents.append(types.Content(role="model", parts=parts))
            elif role == "tool_results":
                parts = []
                for tr in msg.get("results", []):
                    parts.append(
                        types.Part.from_function_response(
                            name=tr["name"],
                            response={"result": tr["output"]},
                        )
                    )
                if parts:
                    contents.append(types.Content(role="user", parts=parts))
        return contents

    async def _chat_ollama(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        ollama_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]
        for msg in messages:
            role = msg.get("role")
            if role == "user":
                ollama_messages.append(
                    {"role": "user", "content": str(msg.get("content", ""))}
                )
            elif role == "assistant":
                entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": str(msg.get("content", "")),
                }
                if msg.get("tool_calls"):
                    entry["tool_calls"] = [
                        {
                            "function": {
                                "name": tc["name"],
                                "arguments": tc.get("arguments") or {},
                            }
                        }
                        for tc in msg["tool_calls"]
                    ]
                ollama_messages.append(entry)
            elif role == "tool_results":
                for tr in msg.get("results", []):
                    ollama_messages.append(
                        {
                            "role": "tool",
                            "content": str(tr["output"]),
                            "tool_name": tr["name"],
                        }
                    )

        payload: dict[str, Any] = {
            "model": self.settings.ollama_model,
            "messages": ollama_messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = self.build_ollama_tools(tools)

        url = f"{self.settings.ollama_base_url}/api/chat"
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        msg_obj = data.get("message") or {}
        text = str(msg_obj.get("content") or "").strip()
        tool_calls: list[ToolCall] = []
        for idx, tc in enumerate(msg_obj.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"raw": args}
            tool_calls.append(
                ToolCall(
                    id=str(tc.get("id") or f"ollama_{idx}_{uuid.uuid4().hex[:6]}"),
                    name=str(fn.get("name") or ""),
                    arguments=dict(args) if isinstance(args, dict) else {},
                )
            )

        return LLMResponse(text=text, tool_calls=tool_calls, raw_content=msg_obj)

    async def analyze_image(
        self,
        image_bytes: bytes,
        prompt: str,
        mime_type: str = "image/png",
        system_prompt: str = "",
    ) -> str:
        """Analyze an image or screen capture using Gemini multimodal vision."""
        if not image_bytes:
            return "Error: No image data provided to analyze."
        if self.provider == "ollama":
            return (
                "Screen vision requires Gemini mode right now. "
                "Switch Brain to Gemini in the sidebar to analyze your screen."
            )

        client = self._get_gemini_client()
        contents = [
            types.Content(
                role="user",
                parts=[
                    types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                    types.Part.from_text(
                        text=(prompt or "Describe what is on this screen concisely.").strip()
                    ),
                ],
            )
        ]

        candidates_models = self._candidate_gemini_models()
        last_exc: Exception | None = None
        for idx, candidate in enumerate(candidates_models):
            config_kwargs: dict[str, Any] = {"temperature": 0.2}
            if system_prompt.strip():
                config_kwargs["system_instruction"] = system_prompt.strip()
            if candidate.strip().lower().startswith("gemini-4"):
                config_kwargs["thinking_config"] = types.ThinkingConfig(
                    thinking_level="LOW"  # type: ignore[arg-type]
                )
            config = types.GenerateContentConfig(**config_kwargs)
            try:
                response = await client.aio.models.generate_content(
                    model=candidate,
                    contents=contents,
                    config=config,
                )
                cands = getattr(response, "candidates", None) or []
                raw_content = cands[0].content if cands else None
                parts = getattr(raw_content, "parts", None) or ()
                text = "\n".join(
                    str(getattr(p, "text", "")).strip()
                    for p in parts
                    if getattr(p, "text", None)
                ).strip()
                self.active_gemini_model = candidate
                if idx > 0 or candidate != self.settings.gemini_model:
                    logger.info("Vision used Gemini fallback model: %s", candidate)
                return text or "I captured your screen, but received an empty visual summary."
            except Exception as exc:
                cooldown = self._classify_gemini_retryable(exc)
                if cooldown is None:
                    raise
                self._model_cooldown_until[candidate] = time.monotonic() + cooldown
                logger.warning(
                    "Gemini vision model %s unavailable (%s); trying next fallback...",
                    candidate,
                    (str(exc).splitlines() or [exc.__class__.__name__])[0][:140],
                )
                last_exc = exc

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No Gemini model candidates configured.")
