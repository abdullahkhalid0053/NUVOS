"""Async MCP client bridge to CursorTouch/Windows-MCP."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

try:
    from mcp.client.streamable_http import streamablehttp_client
except ImportError:  # pragma: no cover - fallback for older/newer mcp variants
    streamablehttp_client = None  # type: ignore[assignment]

from config.settings import NuvosSettings

logger = logging.getLogger("nuvos.mcp_bridge")


@dataclass
class MCPToolSpec:
    """Normalized representation of a tool exposed by Windows-MCP."""

    name: str
    original_name: str
    description: str
    input_schema: dict[str, Any]


def _extract_text_from_result(result: Any) -> str:
    """Flatten MCP CallToolResult content blocks into concise text for the LLM."""
    parts: list[str] = []
    content = getattr(result, "content", None) or []
    for block in content:
        block_type = getattr(block, "type", None)
        if block_type == "text" or hasattr(block, "text"):
            text = getattr(block, "text", "")
            if text:
                parts.append(str(text))
        elif block_type == "image" or hasattr(block, "mimeType"):
            mime = getattr(block, "mimeType", "image/png")
            data = getattr(block, "data", "")
            approx_kb = max(1, (len(data) * 3 // 4) // 1024) if data else 0
            parts.append(f"[Image captured ({mime}, ~{approx_kb} KB)]")
        elif block_type == "resource":
            res = getattr(block, "resource", None)
            parts.append(f"[Resource: {res}]")
        else:
            parts.append(str(block))

    structured = getattr(result, "structuredContent", None)
    if structured and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False))

    is_error = bool(getattr(result, "isError", False))
    output = "\n".join(p for p in parts if p).strip() or "(empty response)"
    if is_error and not output.lower().startswith("error"):
        output = f"Error: {output}"
    return output


class WindowsMCPBridge:
    """Connects to Windows-MCP over stdio or streamable-http and exposes its tools."""

    TOOL_PREFIX = "win_"

    def __init__(self, settings: NuvosSettings) -> None:
        self.settings = settings
        self._exit_stack: contextlib.AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._tools: dict[str, MCPToolSpec] = {}
        self._reverse_map: dict[str, str] = {}

    @property
    def is_connected(self) -> bool:
        return self._session is not None

    @property
    def tools(self) -> list[MCPToolSpec]:
        return list(self._tools.values())

    def has_tool(self, prefixed_name: str) -> bool:
        return prefixed_name in self._reverse_map

    def _build_serve_args(self, transport: str) -> list[str]:
        args = ["serve", "--transport", transport]
        if not self.settings.windows_mcp_control:
            args.append("--no-control")
        return args

    def _build_stdio_params(self) -> StdioServerParameters:
        py_exe = self.settings.vendor_mcp_dir / ".venv" / "Scripts" / "python.exe"
        exe = self.settings.windows_mcp_executable
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        src_dir = self.settings.vendor_mcp_dir / "src"
        if src_dir.exists():
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else str(src_dir)
            )

        if py_exe.exists():
            return StdioServerParameters(
                command=str(py_exe),
                args=["-m", "windows_mcp", *self._build_serve_args("stdio")],
                cwd=str(self.settings.vendor_mcp_dir),
                env=env,
            )

        if exe.exists():
            return StdioServerParameters(
                command=str(exe),
                args=self._build_serve_args("stdio"),
                cwd=str(self.settings.vendor_mcp_dir),
                env=env,
            )

        uv_bin = shutil.which("uv") or str(
            os.path.join(os.path.expanduser("~"), ".local", "bin", "uv.exe")
        )
        return StdioServerParameters(
            command=uv_bin,
            args=[
                "run",
                "--directory",
                str(self.settings.vendor_mcp_dir),
                "windows-mcp",
                *self._build_serve_args("stdio"),
            ],
            cwd=str(self.settings.vendor_mcp_dir),
            env=env,
        )

    async def connect(self) -> list[MCPToolSpec]:
        """Connect to Windows-MCP, initialize session, and discover tools."""
        if self._session is not None:
            return self.tools

        stack = contextlib.AsyncExitStack()
        try:
            if self.settings.windows_mcp_transport == "streamable-http":
                if streamablehttp_client is None:
                    raise RuntimeError(
                        "streamablehttp_client is unavailable in installed mcp package."
                    )
                logger.info(
                    "Connecting to Windows-MCP over streamable-http: %s",
                    self.settings.windows_mcp_http_url,
                )
                read_stream, write_stream, _ = await stack.enter_async_context(
                    streamablehttp_client(self.settings.windows_mcp_http_url)
                )
            else:
                params = self._build_stdio_params()
                logger.info(
                    "Spawning Windows-MCP over stdio: %s %s",
                    params.command,
                    " ".join(params.args),
                )
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(params)
                )

            session = await stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
            await session.initialize()

            listed = await session.list_tools()
            self._tools.clear()
            self._reverse_map.clear()

            for raw_tool in getattr(listed, "tools", []) or []:
                orig_name = str(raw_tool.name)
                prefixed = f"{self.TOOL_PREFIX}{orig_name}"
                schema = getattr(raw_tool, "inputSchema", None) or {
                    "type": "object",
                    "properties": {},
                }
                if not isinstance(schema, dict):
                    schema = {"type": "object", "properties": {}}
                spec = MCPToolSpec(
                    name=prefixed,
                    original_name=orig_name,
                    description=str(getattr(raw_tool, "description", "") or ""),
                    input_schema=schema,
                )
                self._tools[prefixed] = spec
                self._reverse_map[prefixed] = orig_name

            self._exit_stack = stack
            self._session = session
            logger.info("Connected to Windows-MCP (%d tools loaded).", len(self._tools))
            return self.tools
        except Exception:
            await stack.aclose()
            self._session = None
            self._exit_stack = None
            raise

    async def disconnect(self) -> None:
        """Close the MCP session and underlying transport cleanly."""
        stack = self._exit_stack
        self._exit_stack = None
        self._session = None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception as exc:
                logger.debug("Ignoring error during MCP disconnect: %s", exc)
        logger.info("Disconnected from Windows-MCP.")

    async def call_tool(
        self, prefixed_name: str, arguments: dict[str, Any] | None = None
    ) -> str:
        """Invoke a Windows-MCP tool by its prefixed name."""
        if self._session is None:
            await self.connect()

        if self._session is None:
            raise RuntimeError("Windows-MCP session is not connected.")

        original_name = self._reverse_map.get(prefixed_name, prefixed_name)
        args = dict(arguments or {})
        logger.debug("Calling Windows-MCP tool %s with args=%s", original_name, args)
        result = await self._session.call_tool(original_name, args)
        return _extract_text_from_result(result)
