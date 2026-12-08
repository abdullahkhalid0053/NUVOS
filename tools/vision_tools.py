"""Multimodal live screen analysis and screenshot capture tools for NUVOS."""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Callable

from core.llm_router import LLMRouter
from tools.registry import ToolDefinition

logger = logging.getLogger("nuvos.tools.vision")


def capture_screen_png_bytes(max_width: int = 1600) -> bytes:
    """Capture the primary Windows display as PNG bytes via .NET System.Drawing."""
    target_w = max(320, int(max_width or 1600))
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_path = Path(tf.name)

    ps_path = str(tmp_path).replace("'", "''")
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
if ($bounds.Width -gt {target_w}) {{
    $newH = [int][Math]::Max(1, [Math]::Round($bounds.Height * ({target_w} / [double]$bounds.Width)))
    $scaled = New-Object System.Drawing.Bitmap($bmp, [int]{target_w}, $newH)
    $scaled.Save('{ps_path}', [System.Drawing.Imaging.ImageFormat]::Png)
    $scaled.Dispose()
}} else {{
    $bmp.Save('{ps_path}', [System.Drawing.Imaging.ImageFormat]::Png)
}}
$g.Dispose()
$bmp.Dispose()
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0 or not tmp_path.exists():
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(err or "PowerShell screen capture failed")
        return tmp_path.read_bytes()
    finally:
        try:
            if tmp_path.exists():
                os.remove(tmp_path)
        except OSError:
            pass


def capture_screenshot(
    filename: str = "",
    screenshots_dir: Path | None = None,
    capture_fn: Callable[[], bytes] | None = None,
) -> str:
    """Capture the active screen and save it into Pictures/NUVOS Screenshots."""
    target_dir = (
        Path(screenshots_dir)
        if screenshots_dir is not None
        else Path.home() / "Pictures" / "NUVOS Screenshots"
    )
    target_dir.mkdir(parents=True, exist_ok=True)

    raw_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", (filename or "").strip()).strip("._")
    if not raw_name:
        raw_name = f"nuvos_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not raw_name.lower().endswith(".png"):
        raw_name += ".png"

    out_path = target_dir / raw_name
    fn = capture_fn or capture_screen_png_bytes
    png_bytes = fn()
    if not png_bytes:
        return "Error: Screen capture returned empty image bytes."
    out_path.write_bytes(png_bytes)
    return f"Saved screenshot to {out_path}"


def build_vision_tools(
    router: LLMRouter,
    screenshots_dir: Path | None = None,
    capture_fn: Callable[[], bytes] | None = None,
) -> list[ToolDefinition]:
    """Build ToolDefinition list for multimodal screen vision and screenshot capture."""
    fn = capture_fn or capture_screen_png_bytes

    async def _analyze_screen(
        question: str = "Describe what is currently on my screen and highlight anything important.",
    ) -> str:
        png_bytes = await asyncio.to_thread(fn)
        if not png_bytes:
            return "Error: Could not capture screen image."
        prompt = (
            f"The user asked about their current Windows 11 screen:\n{question}\n\n"
            "Answer concisely in 2-4 plain-text sentences suitable for speaking aloud."
        )
        return await router.analyze_image(
            image_bytes=png_bytes,
            prompt=prompt,
            mime_type="image/png",
        )

    def _capture_screenshot(filename: str = "") -> str:
        return capture_screenshot(
            filename=filename,
            screenshots_dir=screenshots_dir,
            capture_fn=fn,
        )

    return [
        ToolDefinition(
            name="analyze_screen",
            description=(
                "Capture the current Windows screen and analyze it visually using Gemini vision "
                "to answer questions about errors, code, UI, images, or active content."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "What you want to know or inspect on the current screen.",
                    }
                },
            },
            handler=_analyze_screen,
            is_async=True,
        ),
        ToolDefinition(
            name="capture_screenshot",
            description="Save a PNG screenshot of the current primary monitor to Pictures/NUVOS Screenshots.",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Optional filename without extension.",
                    }
                },
            },
            handler=_capture_screenshot,
        ),
    ]
