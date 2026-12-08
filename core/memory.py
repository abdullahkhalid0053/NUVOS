"""Persistent local SQLite memory store for NUVOS."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from rapidfuzz import fuzz


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_phone_digits(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else digits


_DURATION_RE = re.compile(
    r"(?i)\b(?:for\s+)?(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|minutes?|mins?|min|m)\b"
)
_FREE_RE = re.compile(
    r"(?i)\b(i'?m\s+free|free\s+now|available|back\s+now|done\s+now|clear\s+status|not\s+busy)\b"
)


def parse_status_phrase(
    phrase: str,
    duration_minutes: int | None = None,
) -> tuple[str, bool, int | None]:
    """Normalize natural spoken status phrases into (activity, busy, duration_minutes)."""
    raw = (phrase or "").strip()
    if not raw:
        return ("available", False, None)

    if _FREE_RE.search(raw):
        return ("available", False, None)

    parsed_mins = duration_minutes
    dur_match = _DURATION_RE.search(raw)
    if parsed_mins is None and dur_match:
        qty = float(dur_match.group(1))
        unit = dur_match.group(2).lower()
        parsed_mins = int(round(qty * 60)) if unit.startswith("h") else int(round(qty))

    cleaned = _DURATION_RE.sub("", raw)
    cleaned = re.sub(r"(?i)^\s*(i'?m|i\s+am|going\s+to\s+be|currently)\s+", "", cleaned)
    cleaned = re.sub(r"(?i)^\s*going\s+to\s+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,-")

    low = cleaned.lower()
    if low in {"class", "lecture", "school", "uni", "university"}:
        activity = "in class"
    elif low in {"sleep", "bed", "nap"}:
        activity = "sleeping"
    elif low in {"meeting", "call"}:
        activity = "in a meeting"
    elif low in {"gym", "workout"}:
        activity = "at the gym"
    elif low in {"work", "office"}:
        activity = "at work"
    elif low in {"drive", "driving", "traffic"}:
        activity = "driving"
    elif not low:
        activity = "busy"
    else:
        activity = cleaned

    return (activity, True, parsed_mins)


class MemoryStore:
    """Thread-safe SQLite store for preferences, paths, app aliases, and notes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()
        self._seed_defaults()

    @contextlib.contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paths (
                    alias TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS app_aliases (
                    alias TEXT PRIMARY KEY,
                    target TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS owner_status (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    activity TEXT NOT NULL,
                    busy INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    until_iso TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS contacts (
                    name TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    relationship TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS call_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_sid TEXT NOT NULL DEFAULT '',
                    direction TEXT NOT NULL,
                    contact_name TEXT NOT NULL DEFAULT '',
                    phone_number TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    urgent INTEGER NOT NULL DEFAULT 0,
                    transcript TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'reminder',
                    due_iso TEXT NOT NULL,
                    fired INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clipboard_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    preview TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _seed_defaults(self) -> None:
        user_home = Path(os.path.expanduser("~"))
        defaults: list[tuple[str, str, str]] = [
            ("desktop", str(user_home / "Desktop"), "Windows Desktop folder"),
            ("documents", str(user_home / "Documents"), "Windows Documents folder"),
            ("downloads", str(user_home / "Downloads"), "Windows Downloads folder"),
            (
                "projects",
                r"C:\Users\Admin\.gemini\antigravity\scratch",
                "Active coding projects folder",
            ),
            (
                "nuvos",
                str(Path(__file__).resolve().parent.parent),
                "NUVOS workspace directory",
            ),
        ]
        now = _utc_now()
        with self._session() as conn:
            for alias, path_str, desc in defaults:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO paths (alias, path, description, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (alias.lower(), path_str, desc, now),
                )

    def set_preference(self, key: str, value: str) -> None:
        now = _utc_now()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO preferences (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key.strip().lower(), str(value), now),
            )

    def get_preference(self, key: str, default: str | None = None) -> str | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT value FROM preferences WHERE key = ?",
                (key.strip().lower(),),
            ).fetchone()
            return str(row["value"]) if row else default

    def set_path(self, alias: str, path: str, description: str = "") -> None:
        now = _utc_now()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO paths (alias, path, description, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    path = excluded.path,
                    description = excluded.description,
                    updated_at = excluded.updated_at
                """,
                (alias.strip().lower(), path.strip(), description.strip(), now),
            )

    def get_path(self, alias: str) -> str | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT path FROM paths WHERE alias = ?",
                (alias.strip().lower(),),
            ).fetchone()
            return str(row["path"]) if row else None

    def set_app_alias(self, alias: str, target: str) -> None:
        now = _utc_now()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO app_aliases (alias, target, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET target = excluded.target, updated_at = excluded.updated_at
                """,
                (alias.strip().lower(), target.strip(), now),
            )

    def get_app_alias(self, alias: str) -> str | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT target FROM app_aliases WHERE alias = ?",
                (alias.strip().lower(),),
            ).fetchone()
            return str(row["target"]) if row else None

    def add_note(self, topic: str, content: str) -> int:
        now = _utc_now()
        with self._session() as conn:
            cur = conn.execute(
                "INSERT INTO notes (topic, content, created_at) VALUES (?, ?, ?)",
                (topic.strip(), content.strip(), now),
            )
            return int(cur.lastrowid or 0)

    def search_memory(self, query: str = "") -> dict[str, Any]:
        q = f"%{query.strip().lower()}%"
        with self._session() as conn:
            if query.strip():
                prefs = conn.execute(
                    "SELECT key, value FROM preferences WHERE lower(key) LIKE ? OR lower(value) LIKE ?",
                    (q, q),
                ).fetchall()
                paths = conn.execute(
                    "SELECT alias, path, description FROM paths WHERE lower(alias) LIKE ? OR lower(path) LIKE ? OR lower(description) LIKE ?",
                    (q, q, q),
                ).fetchall()
                aliases = conn.execute(
                    "SELECT alias, target FROM app_aliases WHERE lower(alias) LIKE ? OR lower(target) LIKE ?",
                    (q, q),
                ).fetchall()
                notes = conn.execute(
                    "SELECT id, topic, content, created_at FROM notes WHERE lower(topic) LIKE ? OR lower(content) LIKE ? ORDER BY id DESC LIMIT 15",
                    (q, q),
                ).fetchall()
            else:
                prefs = conn.execute("SELECT key, value FROM preferences").fetchall()
                paths = conn.execute("SELECT alias, path, description FROM paths").fetchall()
                aliases = conn.execute("SELECT alias, target FROM app_aliases").fetchall()
                notes = conn.execute(
                    "SELECT id, topic, content, created_at FROM notes ORDER BY id DESC LIMIT 15"
                ).fetchall()

        return {
            "preferences": {r["key"]: r["value"] for r in prefs},
            "paths": [dict(r) for r in paths],
            "app_aliases": {r["alias"]: r["target"] for r in aliases},
            "notes": [dict(r) for r in notes],
        }

    def list_all_paths(self) -> list[str]:
        with self._session() as conn:
            rows = conn.execute("SELECT path FROM paths").fetchall()
            return [str(r["path"]) for r in rows]

    def set_owner_status(
        self,
        activity: str,
        busy: bool | None = None,
        duration_minutes: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Update the owner's live status (e.g. 'in class', 'sleeping', 'coding')."""
        parsed_activity, parsed_busy, parsed_mins = parse_status_phrase(
            activity, duration_minutes=duration_minutes
        )
        is_busy = parsed_busy if busy is None else bool(busy)
        now_dt = datetime.now(timezone.utc)
        until_iso: str | None = None
        if is_busy and parsed_mins is not None and parsed_mins > 0:
            until_iso = (now_dt + timedelta(minutes=int(parsed_mins))).isoformat(
                timespec="seconds"
            )
        updated_at = now_dt.isoformat(timespec="seconds")

        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO owner_status (id, activity, busy, note, until_iso, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    activity = excluded.activity,
                    busy = excluded.busy,
                    note = excluded.note,
                    until_iso = excluded.until_iso,
                    updated_at = excluded.updated_at
                """,
                (parsed_activity, 1 if is_busy else 0, note.strip(), until_iso, updated_at),
            )
        return self.get_owner_status()

    def clear_owner_status(self) -> dict[str, Any]:
        """Reset owner status back to available."""
        return self.set_owner_status("available", busy=False, duration_minutes=None, note="")

    def get_owner_status(self) -> dict[str, Any]:
        """Return live owner status, automatically handling expired durations."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT activity, busy, note, until_iso, updated_at FROM owner_status WHERE id = 1"
            ).fetchone()

        if row is None:
            return {
                "activity": "available",
                "busy": False,
                "note": "",
                "until_iso": None,
                "until_local": "",
                "remaining_minutes": None,
                "updated_at": "",
            }

        activity = str(row["activity"])
        busy = bool(row["busy"])
        note = str(row["note"] or "")
        until_iso = str(row["until_iso"]) if row["until_iso"] else None
        updated_at = str(row["updated_at"] or "")
        until_local = ""
        remaining_minutes: int | None = None

        if until_iso:
            try:
                until_dt = datetime.fromisoformat(until_iso)
                now_dt = datetime.now(timezone.utc)
                if until_dt <= now_dt:
                    return {
                        "activity": "available",
                        "busy": False,
                        "note": "",
                        "until_iso": None,
                        "until_local": "",
                        "remaining_minutes": None,
                        "updated_at": updated_at,
                        "expired_previous": activity,
                    }
                remaining_minutes = max(
                    1, int((until_dt - now_dt).total_seconds() // 60)
                )
                until_local = until_dt.astimezone().strftime("%I:%M %p").lstrip("0")
            except ValueError:
                pass

        return {
            "activity": activity,
            "busy": busy,
            "note": note,
            "until_iso": until_iso,
            "until_local": until_local,
            "remaining_minutes": remaining_minutes,
            "updated_at": updated_at,
        }

    def set_contact(
        self,
        name: str,
        phone: str,
        relationship: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        """Save or update a contact for caller recognition and outbound calls."""
        display_name = name.strip()
        key = display_name.lower()
        now = _utc_now()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO contacts (name, display_name, phone, relationship, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    display_name = excluded.display_name,
                    phone = excluded.phone,
                    relationship = excluded.relationship,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (key, display_name, phone.strip(), relationship.strip(), notes.strip(), now),
            )
        return {
            "name": display_name,
            "phone": phone.strip(),
            "relationship": relationship.strip(),
            "notes": notes.strip(),
            "updated_at": now,
        }

    def get_contact_by_name(self, name: str) -> dict[str, Any] | None:
        q = (name or "").strip().lower()
        if not q:
            return None
        with self._session() as conn:
            exact = conn.execute(
                "SELECT display_name, phone, relationship, notes, updated_at FROM contacts WHERE name = ?",
                (q,),
            ).fetchone()
            if exact:
                return dict(exact)
            rows = conn.execute(
                "SELECT display_name, phone, relationship, notes, updated_at FROM contacts"
            ).fetchall()

        best_row: dict[str, Any] | None = None
        best_score = 0.0
        for row in rows:
            score = fuzz.WRatio(q, str(row["display_name"]).lower())
            if score > best_score:
                best_score = score
                best_row = dict(row)
        return best_row if best_score >= 72 else None

    def get_contact_by_phone(self, phone: str) -> dict[str, Any] | None:
        target = _normalize_phone_digits(phone)
        if not target:
            return None
        with self._session() as conn:
            rows = conn.execute(
                "SELECT display_name, phone, relationship, notes, updated_at FROM contacts"
            ).fetchall()
        for row in rows:
            if _normalize_phone_digits(str(row["phone"])) == target:
                return dict(row)
        return None

    def list_contacts(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT display_name, phone, relationship, notes, updated_at FROM contacts ORDER BY display_name"
            ).fetchall()
            return [dict(r) for r in rows]

    def log_call(
        self,
        call_sid: str,
        direction: str,
        contact_name: str,
        phone_number: str,
        summary: str,
        urgent: bool = False,
        transcript: str = "",
    ) -> int:
        now = _utc_now()
        with self._session() as conn:
            cur = conn.execute(
                """
                INSERT INTO call_logs (call_sid, direction, contact_name, phone_number, summary, urgent, transcript, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call_sid.strip(),
                    direction.strip(),
                    contact_name.strip(),
                    phone_number.strip(),
                    summary.strip(),
                    1 if urgent else 0,
                    transcript.strip(),
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    def get_recent_calls(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT id, call_sid, direction, contact_name, phone_number, summary, urgent, transcript, created_at
                FROM call_logs
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def build_phone_context(
        self,
        owner_name: str = "Abdullah",
        phone_number: str = "",
        contact_name: str = "",
    ) -> dict[str, Any]:
        """Gather live owner status, matched contact, recent notes, and recent calls."""
        status = self.get_owner_status()
        contact = None
        if phone_number:
            contact = self.get_contact_by_phone(phone_number)
        if contact is None and contact_name:
            contact = self.get_contact_by_name(contact_name)

        data = self.search_memory()
        recent_calls = self.get_recent_calls(limit=8)
        calls_with_contact: list[dict[str, Any]] = []
        target_digits = _normalize_phone_digits(phone_number)
        target_name = (contact["display_name"] if contact else contact_name).strip().lower()
        for c in recent_calls:
            c_digits = _normalize_phone_digits(str(c.get("phone_number", "")))
            c_name = str(c.get("contact_name", "")).strip().lower()
            if (target_digits and c_digits == target_digits) or (
                target_name and target_name == c_name
            ):
                calls_with_contact.append(c)
                if len(calls_with_contact) >= 3:
                    break

        return {
            "owner_name": owner_name,
            "owner_status": status,
            "contact": contact,
            "recent_notes": data["notes"][:6],
            "recent_calls_with_contact": calls_with_contact,
            "preferences": data["preferences"],
        }

    def get_context_summary(self, max_items: int = 12) -> str:
        """Render a compact summary of remembered items for the system prompt."""
        data = self.search_memory()
        lines: list[str] = []

        status = self.get_owner_status()
        status_line = f"Current owner status: {status['activity']}"
        if status.get("until_local"):
            status_line += f" (until {status['until_local']})"
        if status.get("note"):
            status_line += f" — {status['note']}"
        lines.append(status_line)

        contacts = self.list_contacts()
        if contacts:
            contact_items = [
                f"- {c['display_name']} ({c['phone']})"
                + (f" [{c['relationship']}]" if c.get("relationship") else "")
                for c in contacts[:max_items]
            ]
            lines.append("Known contacts:\n" + "\n".join(contact_items))

        if data["paths"]:
            path_items = [
                f"- {item['alias']}: {item['path']}"
                for item in data["paths"][:max_items]
            ]
            lines.append("Known folders:\n" + "\n".join(path_items))

        if data["app_aliases"]:
            alias_items = [
                f"- {k} -> {v}" for k, v in list(data["app_aliases"].items())[:max_items]
            ]
            lines.append("App aliases:\n" + "\n".join(alias_items))

        if data["preferences"]:
            pref_items = [
                f"- {k}: {v}" for k, v in list(data["preferences"].items())[:max_items]
            ]
            lines.append("User preferences:\n" + "\n".join(pref_items))

        if data["notes"]:
            note_items = [
                f"- [{n['topic']}] {n['content']}" for n in data["notes"][:5]
            ]
            lines.append("Recent notes:\n" + "\n".join(note_items))

        return "\n".join(lines)

    # --- Persistent reminders & timers ---

    def add_reminder(
        self,
        message: str,
        due_at: datetime,
        kind: str = "reminder",
    ) -> dict[str, Any]:
        """Store a reminder or timer due at *due_at* (normalized to UTC ISO)."""
        due_utc = (
            due_at.replace(tzinfo=timezone.utc)
            if due_at.tzinfo is None
            else due_at.astimezone(timezone.utc)
        )
        due_iso = due_utc.isoformat(timespec="seconds")
        now = _utc_now()
        clean_msg = (message or "Reminder").strip()
        clean_kind = (kind or "reminder").strip().lower()
        with self._session() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (message, kind, due_iso, fired, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (clean_msg, clean_kind, due_iso, now),
            )
            rem_id = int(cur.lastrowid or 0)
        return {
            "id": rem_id,
            "message": clean_msg,
            "kind": clean_kind,
            "due_iso": due_iso,
            "due_local": due_utc.astimezone().strftime("%Y-%m-%d %I:%M %p"),
            "fired": False,
            "created_at": now,
        }

    def list_reminders(self, include_fired: bool = False) -> list[dict[str, Any]]:
        """Return scheduled reminders ordered by due time."""
        sql = (
            "SELECT id, message, kind, due_iso, fired, created_at FROM reminders "
            + ("" if include_fired else "WHERE fired = 0 ")
            + "ORDER BY due_iso ASC"
        )
        with self._session() as conn:
            rows = conn.execute(sql).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["fired"] = bool(item.get("fired"))
            try:
                dt = datetime.fromisoformat(str(item["due_iso"])).astimezone()
                item["due_local"] = dt.strftime("%I:%M %p (%b %d)").lstrip("0")
            except ValueError:
                item["due_local"] = str(item.get("due_iso", ""))
            out.append(item)
        return out

    def get_due_reminders(self, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        """Return active unfired reminders whose due time is at or before *now_utc*."""
        ref = (
            now_utc.astimezone(timezone.utc)
            if now_utc is not None
            else datetime.now(timezone.utc)
        )
        ref_iso = ref.isoformat(timespec="seconds")
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT id, message, kind, due_iso, fired, created_at
                FROM reminders
                WHERE fired = 0 AND due_iso <= ?
                ORDER BY due_iso ASC
                """,
                (ref_iso,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_reminder_fired(self, reminder_id: int) -> None:
        with self._session() as conn:
            conn.execute(
                "UPDATE reminders SET fired = 1 WHERE id = ?",
                (int(reminder_id),),
            )

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                "DELETE FROM reminders WHERE id = ?",
                (int(reminder_id),),
            )
            return cur.rowcount > 0

    # --- Persistent clipboard history ---

    def add_clipboard_entry(
        self,
        content: str,
        max_entries: int = 50,
    ) -> int | None:
        """Record a new non-empty clipboard entry if different from the most recent item."""
        raw = str(content or "")
        if not raw.strip() or len(raw) > 20000:
            return None
        compact = " ".join(raw.split())
        preview = compact[:117] + "..." if len(compact) > 120 else compact
        now = _utc_now()
        cap = max(5, int(max_entries or 50))
        with self._session() as conn:
            latest = conn.execute(
                "SELECT content FROM clipboard_history ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if latest and str(latest["content"]) == raw:
                return None
            cur = conn.execute(
                """
                INSERT INTO clipboard_history (content, preview, created_at)
                VALUES (?, ?, ?)
                """,
                (raw, preview, now),
            )
            entry_id = int(cur.lastrowid or 0)
            conn.execute(
                """
                DELETE FROM clipboard_history
                WHERE id NOT IN (
                    SELECT id FROM clipboard_history ORDER BY id DESC LIMIT ?
                )
                """,
                (cap,),
            )
            return entry_id

    def list_clipboard_entries(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return recent clipboard entries newest-first."""
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT id, content, preview, created_at
                FROM clipboard_history
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit or 10)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def search_clipboard_entries(
        self,
        query: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search saved clipboard history case-insensitively."""
        needle = f"%{(query or '').strip().lower()}%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT id, content, preview, created_at
                FROM clipboard_history
                WHERE LOWER(content) LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (needle, max(1, int(limit or 10))),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_clipboard_entry(self, entry_id: int) -> dict[str, Any] | None:
        """Fetch one saved clipboard entry by ID."""
        with self._session() as conn:
            row = conn.execute(
                """
                SELECT id, content, preview, created_at
                FROM clipboard_history
                WHERE id = ?
                """,
                (int(entry_id),),
            ).fetchone()
            return dict(row) if row else None
