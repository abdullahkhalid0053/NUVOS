"""Smart clipboard, fuzzy file search, and folder organizer tools."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pyperclip
from rapidfuzz import fuzz

from core.memory import MemoryStore
from tools.registry import ToolDefinition

_CATEGORY_MAP: dict[str, set[str]] = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico", ".heic"},
    "Documents": {
        ".pdf",
        ".doc",
        ".docx",
        ".txt",
        ".md",
        ".rtf",
        ".odt",
        ".xls",
        ".xlsx",
        ".csv",
        ".ppt",
        ".pptx",
    },
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".flv"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
    "Installers": {".exe", ".msi", ".msix", ".appx", ".bat", ".cmd"},
    "Code": {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".json",
        ".yaml",
        ".yml",
        ".html",
        ".css",
        ".ps1",
        ".sh",
        ".sql",
    },
}


def _category_for_ext(ext: str) -> str:
    ext_low = ext.lower()
    for category, extensions in _CATEGORY_MAP.items():
        if ext_low in extensions:
            return category
    return "Other"


def _resolve_folder(folder: str, memory: MemoryStore | None = None) -> Path:
    raw = (folder or "Downloads").strip()
    if memory is not None:
        remembered = memory.get_path(raw.lower())
        if remembered:
            return Path(remembered)

    home = Path(os.path.expanduser("~"))
    shortcuts = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
    }
    if raw.lower() in shortcuts:
        return shortcuts[raw.lower()]
    return Path(os.path.expandvars(os.path.expanduser(raw)))


def read_clipboard() -> str:
    """Read current text from the Windows clipboard."""
    try:
        text = pyperclip.paste()
        if not text:
            return "The clipboard is currently empty."
        if len(text) > 4000:
            return f"Clipboard ({len(text)} chars, truncated):\n{text[:4000]}"
        return text
    except Exception as exc:
        return f"Failed to read clipboard: {exc}"


def write_clipboard(text: str) -> str:
    """Copy text to the Windows clipboard."""
    try:
        pyperclip.copy(text)
        return f"Copied {len(text)} characters to the clipboard."
    except Exception as exc:
        return f"Failed to write clipboard: {exc}"


def summarize_clipboard() -> str:
    """Return clipboard text stats and content so the LLM can summarize it concisely."""
    try:
        text = pyperclip.paste()
        if not text or not text.strip():
            return "The clipboard is empty."
        lines = [ln for ln in text.splitlines() if ln.strip()]
        words = text.split()
        preview = text[:3500]
        return (
            f"Clipboard stats: {len(words)} words, {len(lines)} lines, {len(text)} chars.\n"
            f"Content:\n{preview}"
        )
    except Exception as exc:
        return f"Failed to read clipboard: {exc}"


def search_files(
    query: str = "",
    folders: list[str] | None = None,
    extension: str | None = None,
    limit: int = 15,
    memory: MemoryStore | None = None,
) -> str:
    """Fuzzy search local files across Desktop, Documents, Downloads, and remembered folders."""
    home = Path(os.path.expanduser("~"))
    search_roots: list[Path] = []
    if folders:
        search_roots = [_resolve_folder(f, memory) for f in folders]
    else:
        search_roots = [home / "Desktop", home / "Documents", home / "Downloads"]
        if memory is not None:
            for p_str in memory.list_all_paths():
                p = Path(p_str)
                if p not in search_roots:
                    search_roots.append(p)

    ext_filter = ""
    if extension:
        ext_filter = extension.strip().lower()
        if not ext_filter.startswith("."):
            ext_filter = f".{ext_filter}"

    query_norm = (query or "").strip().lower()
    scored: list[tuple[float, Path]] = []
    seen: set[Path] = set()

    for root in search_roots:
        if not root.exists() or not root.is_dir():
            continue
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root):
            # Prune heavy or hidden directories for fast search
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and d not in {"node_modules", ".venv", "__pycache__", "vendor", ".git"}
            ]
            for fname in filenames:
                scanned += 1
                if scanned > 4000:
                    break
                fpath = Path(dirpath) / fname
                if fpath in seen:
                    continue
                if ext_filter and fpath.suffix.lower() != ext_filter:
                    continue
                seen.add(fpath)
                if not query_norm:
                    scored.append((100.0, fpath))
                else:
                    score = max(
                        fuzz.WRatio(query_norm, fname.lower()),
                        fuzz.partial_ratio(query_norm, str(fpath).lower()) * 0.85,
                    )
                    if score >= 52:
                        scored.append((score, fpath))
            if scanned > 4000:
                break

    if not scored:
        return f"No matching files found for query '{query}'."

    scored.sort(key=lambda item: item[0], reverse=True)
    top = scored[: max(1, min(30, int(limit)))]
    lines = [f"{idx}. {path}" for idx, (_, path) in enumerate(top, start=1)]
    return f"Found {len(scored)} match(es). Top {len(top)}:\n" + "\n".join(lines)


def organize_folder(
    folder: str = "Downloads",
    dry_run: bool = False,
    memory: MemoryStore | None = None,
) -> str:
    """Organize loose files in a folder into category subfolders by file type."""
    target = _resolve_folder(folder, memory)
    if not target.exists() or not target.is_dir():
        return f"Folder not found: {target}"

    moves: list[tuple[Path, Path, str]] = []
    for entry in target.iterdir():
        if not entry.is_file():
            continue
        if entry.name.startswith(".") or entry.name.lower() == "desktop.ini":
            continue
        category = _category_for_ext(entry.suffix)
        dest_dir = target / category
        dest_file = dest_dir / entry.name
        if dest_file.exists():
            stem = entry.stem
            suffix = entry.suffix
            counter = 1
            while dest_file.exists():
                dest_file = dest_dir / f"{stem} ({counter}){suffix}"
                counter += 1
        moves.append((entry, dest_file, category))

    if not moves:
        return f"No loose files to organize in {target}."

    counts: dict[str, int] = {}
    for src, dst, cat in moves:
        counts[cat] = counts.get(cat, 0) + 1
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))

    summary = ", ".join(f"{cat}: {cnt}" for cat, cnt in sorted(counts.items()))
    prefix = "Dry run — would organize" if dry_run else "Organized"
    return f"{prefix} {len(moves)} file(s) in {target} ({summary})."


def build_workspace_tools(memory: MemoryStore) -> list[ToolDefinition]:
    """Build ToolDefinition list for smart clipboard and file management."""
    return [
        ToolDefinition(
            name="read_clipboard",
            description="Read the current text stored on the Windows clipboard.",
            parameters={"type": "object", "properties": {}},
            handler=read_clipboard,
        ),
        ToolDefinition(
            name="write_clipboard",
            description="Write text onto the Windows clipboard.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to copy to clipboard."}
                },
                "required": ["text"],
            },
            handler=write_clipboard,
        ),
        ToolDefinition(
            name="summarize_clipboard",
            description="Retrieve clipboard text and metadata to summarize what the user copied.",
            parameters={"type": "object", "properties": {}},
            handler=summarize_clipboard,
        ),
        ToolDefinition(
            name="search_files",
            description="Fuzzy search local files by name or extension across Desktop, Documents, Downloads, and remembered folders.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "File name or keyword."},
                    "folders": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of folder paths or aliases.",
                    },
                    "extension": {
                        "type": "string",
                        "description": "Optional file extension filter (e.g. 'pdf', '.py').",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results to return (default 15).",
                    },
                },
            },
            handler=lambda query="", folders=None, extension=None, limit=15: search_files(
                query=query,
                folders=folders,
                extension=extension,
                limit=limit,
                memory=memory,
            ),
        ),
        ToolDefinition(
            name="organize_folder",
            description="Organize loose files in a folder (e.g. Downloads, Desktop) into subfolders by file type.",
            parameters={
                "type": "object",
                "properties": {
                    "folder": {
                        "type": "string",
                        "description": "Folder name or path (default 'Downloads').",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "If true, preview file moves without modifying disk.",
                    },
                },
            },
            handler=lambda folder="Downloads", dry_run=False: organize_folder(
                folder=folder,
                dry_run=dry_run,
                memory=memory,
            ),
        ),
    ]
