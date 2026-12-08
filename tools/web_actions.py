"""Browser, YouTube quick-play, Google search, and webpage summarization tools."""

from __future__ import annotations

import logging
import re
import urllib.parse
import webbrowser
from typing import Any

import httpx
from bs4 import BeautifulSoup

from core.mcp_bridge import WindowsMCPBridge
from tools.registry import ToolDefinition

logger = logging.getLogger("nuvos.tools.web")

_YT_WATCH_ID_RE = re.compile(r'"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"')
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


def extract_youtube_video_id(html: str) -> str | None:
    """Extract the first YouTube videoId from search HTML."""
    match = _YT_WATCH_ID_RE.search(html or "")
    return match.group(1) if match else None


def extract_clean_text_from_html(html: str, max_chars: int = 5000) -> str:
    """Extract readable body text from HTML using BeautifulSoup."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "footer", "nav"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    text = re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True)).strip()
    if title:
        combined = f"Title: {title}\n\n{text}"
    else:
        combined = text
    return combined[:max_chars]


def _normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = f"https://{raw}"
    return raw


def open_url(url: str) -> str:
    """Open a URL in the default Windows web browser."""
    normalized = _normalize_url(url)
    if not normalized:
        return "Please provide a valid URL."
    webbrowser.open(normalized, new=2)
    return f"Opened {normalized} in your browser."


def google_search(query: str) -> str:
    """Run a Google search in the default browser."""
    q = (query or "").strip()
    if not q:
        return "Please provide a search query."
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(q)}"
    webbrowser.open(url, new=2)
    return f"Searched Google for '{q}'."


def play_youtube(query: str) -> str:
    """Resolve and directly play the top matching YouTube video in the default browser."""
    q = (query or "").strip()
    if not q:
        return "Please specify a song or video name."

    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
    try:
        with httpx.Client(timeout=8.0, headers=_HEADERS, follow_redirects=True) as client:
            resp = client.get(search_url)
            resp.raise_for_status()
            video_id = extract_youtube_video_id(resp.text)
            if video_id:
                watch_url = f"https://www.youtube.com/watch?v={video_id}"
                webbrowser.open(watch_url, new=2)
                return f"Playing YouTube video for '{q}' ({watch_url})."
    except Exception as exc:
        logger.warning("Direct YouTube resolution failed, opening search page: %s", exc)

    webbrowser.open(search_url, new=2)
    return f"Opened YouTube search results for '{q}'."


async def summarize_webpage(
    url: str | None = None,
    mcp_bridge: WindowsMCPBridge | None = None,
) -> str:
    """Fetch and extract readable content from a URL or the active browser tab."""
    if not url or not url.strip():
        if mcp_bridge is not None and mcp_bridge.is_connected and mcp_bridge.has_tool("win_Scrape"):
            try:
                dom_text = await mcp_bridge.call_tool("win_Scrape", {"use_dom": True})
                return f"Active browser tab content:\n{dom_text[:5000]}"
            except Exception as exc:
                logger.warning("Active browser tab DOM scrape failed: %s", exc)
        return "Please provide a URL, or ensure a supported browser tab is open with Windows-MCP connected."

    normalized = _normalize_url(url)
    try:
        async with httpx.AsyncClient(
            timeout=12.0, headers=_HEADERS, follow_redirects=True
        ) as client:
            resp = await client.get(normalized)
            resp.raise_for_status()
            cleaned = extract_clean_text_from_html(resp.text, max_chars=5000)
            return cleaned or f"Fetched {normalized}, but no readable text was found."
    except Exception as exc:
        return f"Failed to fetch webpage {normalized}: {exc}"


def build_web_tools(mcp_bridge: WindowsMCPBridge | None = None) -> list[ToolDefinition]:
    """Build ToolDefinition list for quick web and YouTube actions."""
    return [
        ToolDefinition(
            name="play_youtube",
            description="Play a specific song or video directly on YouTube in the default browser.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Song name, artist, or video query.",
                    }
                },
                "required": ["query"],
            },
            handler=play_youtube,
        ),
        ToolDefinition(
            name="google_search",
            description="Search Google in the default web browser.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."}
                },
                "required": ["query"],
            },
            handler=google_search,
        ),
        ToolDefinition(
            name="open_url",
            description="Open a website URL directly in the default web browser.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL or domain to open."}
                },
                "required": ["url"],
            },
            handler=open_url,
        ),
        ToolDefinition(
            name="summarize_webpage",
            description="Fetch and extract readable content from a URL or the active browser tab so it can be summarized.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Optional URL. Omit to read the active browser tab.",
                    }
                },
            },
            handler=lambda url=None: summarize_webpage(url=url, mcp_bridge=mcp_bridge),
            is_async=True,
        ),
    ]
