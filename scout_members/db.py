from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
import shutil
import uuid

SECTION_ORDER = ["Joeys", "Cubs", "Scouts", "Venturers", "Rovers"]
GENDERS = ["Male", "Female", "Other", "Not Disclosed"]

_APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = _APP_ROOT / "data"
DB_PATH = DATA_DIR / "membership.db"
ATTACHMENTS_ROOT = DATA_DIR / "event_attachments"

_SECTION_RANK = {s: i for i, s in enumerate(SECTION_ORDER)}


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return {str(r[1]) for r in cur.fetchall()}


def _migrate(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "members")
    if "address_line1" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN address_line1 TEXT DEFAULT ''")
    if "address_line2" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN address_line2 TEXT DEFAULT ''")
    if "suburb" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN suburb TEXT DEFAULT ''")
    if "state" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN state TEXT DEFAULT ''")
    if "postcode" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN postcode TEXT DEFAULT ''")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS member_sections (
            member_id INTEGER NOT NULL,
            section TEXT NOT NULL,
            PRIMARY KEY (member_id, section),
            FOREIGN KEY (member_id) REFERENCES members(id) ON DELETE CASCADE
        );
        """
    )

    cur = conn.execute("SELECT COUNT(*) FROM member_sections")
    if cur.fetchone()[0] == 0:
        conn.execute(
            """
            INSERT OR IGNORE INTO member_sections (member_id, section)
            SELECT id, section FROM members
            WHERE section IS NOT NULL AND trim(section) != ''
            """
        )

    if "archived" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")

    if "address" in cols:
        conn.execute(
            """
            UPDATE members SET address_line1 = trim(address)
            WHERE (address_line1 IS NULL OR trim(address_line1) = '')
              AND address IS NOT NULL AND trim(address) != ''
            """
        )


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                section TEXT NOT NULL DEFAULT '',
                is_adult INTEGER NOT NULL DEFAULT 0,
                first_name TEXT NOT NULL,
                last_name TEXT NOT NULL,
                address TEXT DEFAULT '',
                member_email TEXT DEFAULT '',
                parent_email TEXT DEFAULT '',
                dob TEXT DEFAULT '',
                gender TEXT NOT NULL DEFAULT 'Not Disclosed',
                medical_conditions TEXT DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                location TEXT DEFAULT '',
                risk_assessment_text TEXT DEFAULT '',
                risk_file_relpath TEXT DEFAULT '',
                risk_file_original_name TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS event_attendees (
                event_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                paid INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (event_id, member_id),
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
                FOREIGN KEY (member_id) REFERENCES members(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        _migrate(conn)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


def _order_sections(sections: list[str]) -> list[str]:
    uniq = list(dict.fromkeys(sections))
    return sorted(uniq, key=lambda s: (_SECTION_RANK.get(s, 999), s))


def _parse_sections_from_row(d: dict[str, Any]) -> list[str]:
    raw = d.get("sections_raw")
    if raw and str(raw).strip():
        parts = [p.strip() for p in str(raw).split("|") if p.strip()]
        if parts:
            return _order_sections(parts)
    leg = (d.get("section") or "").strip()
    if leg:
        return _order_sections([leg])
    return []


def _strip_sections_raw(d: dict[str, Any]) -> dict[str, Any]:
    d = dict(d)
    secs = _parse_sections_from_row(d)
    d.pop("sections_raw", None)
    d["sections"] = secs
    return d


def _set_member_sections(conn: sqlite3.Connection, member_id: int, sections: list[str]) -> None:
    conn.execute("DELETE FROM member_sections WHERE member_id = ?", (member_id,))
    for sec in _order_sections(list(dict.fromkeys(s.strip() for s in sections if s and s.strip()))):
        if sec in SECTION_ORDER:
            conn.execute(
                "INSERT INTO member_sections (member_id, section) VALUES (?, ?)",
                (member_id, sec),
            )


def _legacy_section_value(sections: list[str]) -> str:
    return sections[0] if sections else ""


# --- Members ---


def list_members(name_query: str = "") -> list[dict[str, Any]]:
    q = (name_query or "").strip().lower()
    with get_conn() as conn:
        sub = (
            "(SELECT GROUP_CONCAT(ms.section, '|') FROM member_sections ms "
            "WHERE ms.member_id = m.id)"
        )
        base = f"""
            SELECT m.*, {sub} AS sections_raw
            FROM members m
        """
        if q:
            cur = conn.execute(
                base
                + """
                WHERE lower(m.first_name || ' ' || m.last_name) LIKE ?
                   OR lower(m.last_name || ' ' || m.first_name) LIKE ?
                ORDER BY m.last_name, m.first_name
                """,
                (f"%{q}%", f"%{q}%"),
            )
        else:
            cur = conn.execute(base + " ORDER BY m.last_name, m.first_name")
        return [_strip_sections_raw(_row_to_dict(r)) for r in cur.fetchall()]


def list_members_event_picker(*, adults_only: bool = False) -> list[dict[str, Any]]:
    """Active (non-archived) members only; sorted by first name then last name."""
    with get_conn() as conn:
        sub = (
            "(SELECT GROUP_CONCAT(ms.section, '|') FROM member_sections ms "
            "WHERE ms.member_id = m.id)"
        )
        sql = f"""
            SELECT m.*, {sub} AS sections_raw
            FROM members m
            WHERE IFNULL(m.archived, 0) = 0
        """
        if adults_only:
            sql += " AND m.is_adult = 1"
        sql += " ORDER BY m.first_name COLLATE NOCASE, m.last_name COLLATE NOCASE"
        cur = conn.execute(sql)
        return [_strip_sections_raw(_row_to_dict(r)) for r in cur.fetchall()]


def get_member(member_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        sub = (
            "(SELECT GROUP_CONCAT(ms.section, '|') FROM member_sections ms "
            "WHERE ms.member_id = m.id)"
        )
        cur = conn.execute(
            f"SELECT m.*, {sub} AS sections_raw FROM members m WHERE m.id = ?",
            (member_id,),
        )
        row = cur.fetchone()
        return _strip_sections_raw(_row_to_dict(row)) if row else None


def insert_member(data: dict[str, Any]) -> int:
    sections = data.get("sections") or []
    if not sections and data.get("section"):
        sections = [data["section"]]
    sections = _order_sections([s for s in sections if s])
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO members (
                section, is_adult, first_name, last_name,
                address_line1, address_line2, suburb, state, postcode,
                member_email, parent_email, dob, gender, medical_conditions,
                archived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _legacy_section_value(sections),
                1 if data.get("is_adult") else 0,
                data["first_name"].strip(),
                data["last_name"].strip(),
                data.get("address_line1", "").strip(),
                data.get("address_line2", "").strip(),
                data.get("suburb", "").strip(),
                data.get("state", "").strip(),
                data.get("postcode", "").strip(),
                data.get("member_email", "").strip(),
                data.get("parent_email", "").strip(),
                data.get("dob", "").strip(),
                data.get("gender", "Not Disclosed"),
                data.get("medical_conditions", "").strip(),
                1 if data.get("archived") else 0,
            ),
        )
        mid = int(cur.lastrowid)
        _set_member_sections(conn, mid, [s for s in sections])
        return mid


def update_member(member_id: int, data: dict[str, Any]) -> None:
    sections = data.get("sections") or []
    if not sections and data.get("section"):
        sections = [data["section"]]
    sections = _order_sections([s for s in sections if s])
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE members SET
                section = ?, is_adult = ?, first_name = ?, last_name = ?,
                address_line1 = ?, address_line2 = ?, suburb = ?, state = ?, postcode = ?,
                member_email = ?, parent_email = ?, dob = ?,
                gender = ?, medical_conditions = ?, archived = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                _legacy_section_value(sections),
                1 if data.get("is_adult") else 0,
                data["first_name"].strip(),
                data["last_name"].strip(),
                data.get("address_line1", "").strip(),
                data.get("address_line2", "").strip(),
                data.get("suburb", "").strip(),
                data.get("state", "").strip(),
                data.get("postcode", "").strip(),
                data.get("member_email", "").strip(),
                data.get("parent_email", "").strip(),
                data.get("dob", "").strip(),
                data.get("gender", "Not Disclosed"),
                data.get("medical_conditions", "").strip(),
                1 if data.get("archived") else 0,
                member_id,
            ),
        )
        _set_member_sections(conn, member_id, [s for s in sections])


def delete_member(member_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM members WHERE id = ?", (member_id,))


def has_medical(text: str | None) -> bool:
    return bool(text and text.strip())


def member_display_sections(m: dict[str, Any]) -> str:
    secs = m.get("sections") or []
    return ", ".join(secs) if secs else ""


# --- Events ---


def list_events() -> list[dict[str, Any]]:
    with get_conn() as conn:
        cur = conn.execute(
            "SELECT * FROM events ORDER BY datetime(created_at) DESC, id DESC"
        )
        return [_row_to_dict(r) for r in cur.fetchall()]


def get_event(event_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        cur = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        row = cur.fetchone()
        return _row_to_dict(row) if row else None


def insert_event(data: dict[str, Any]) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO events (title, description, location, risk_assessment_text)
            VALUES (?, ?, ?, ?)
            """,
            (
                data["title"].strip(),
                data.get("description", "").strip(),
                data.get("location", "").strip(),
                data.get("risk_assessment_text", "").strip(),
            ),
        )
        eid = int(cur.lastrowid)
    (ATTACHMENTS_ROOT / str(eid)).mkdir(parents=True, exist_ok=True)
    return eid


def update_event(event_id: int, data: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE events SET
                title = ?, description = ?, location = ?,
                risk_assessment_text = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                data["title"].strip(),
                data.get("description", "").strip(),
                data.get("location", "").strip(),
                data.get("risk_assessment_text", "").strip(),
                event_id,
            ),
        )


def delete_event(event_id: int) -> None:
    folder = ATTACHMENTS_ROOT / str(event_id)
    with get_conn() as conn:
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)


def set_event_risk_file(event_id: int, stored_name: str, original_name: str) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE events SET
                risk_file_relpath = ?, risk_file_original_name = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (stored_name, original_name, event_id),
        )


def clear_event_risk_file(event_id: int) -> None:
    ev = get_event(event_id)
    if not ev:
        return
    rel = ev.get("risk_file_relpath") or ""
    if rel:
        path = DATA_DIR / rel
        if path.is_file():
            path.unlink(missing_ok=True)
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE events SET risk_file_relpath = '', risk_file_original_name = '',
            updated_at = datetime('now') WHERE id = ?
            """,
            (event_id,),
        )


def event_risk_file_abs(event_row: dict[str, Any]) -> Path | None:
    rel = event_row.get("risk_file_relpath") or ""
    if not rel:
        return None
    p = DATA_DIR / rel
    return p if p.is_file() else None


def store_uploaded_risk_file(event_id: int, source_path: Path, original_name: str) -> None:
    dest_dir = ATTACHMENTS_ROOT / str(event_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored = f"{uuid.uuid4().hex}_{original_name}"
    dest = dest_dir / stored
    shutil.copy2(source_path, dest)
    rel = dest.relative_to(DATA_DIR).as_posix()
    set_event_risk_file(event_id, rel, original_name)


# --- Attendees ---


def list_attendees_for_event(event_id: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        sub = (
            "(SELECT GROUP_CONCAT(ms.section, '|') FROM member_sections ms "
            "WHERE ms.member_id = m.id)"
        )
        cur = conn.execute(
            f"""
            SELECT m.*, ea.paid, {sub} AS sections_raw
            FROM event_attendees ea
            JOIN members m ON m.id = ea.member_id
            WHERE ea.event_id = ?
            ORDER BY m.is_adult DESC, m.last_name, m.first_name
            """,
            (event_id,),
        )
        return [_strip_sections_raw(_row_to_dict(r)) for r in cur.fetchall()]


def set_attendees(event_id: int, member_ids: list[int]) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM event_attendees WHERE event_id = ?", (event_id,))
        for mid in member_ids:
            conn.execute(
                "INSERT INTO event_attendees (event_id, member_id, paid) VALUES (?, ?, 0)",
                (event_id, mid),
            )


def add_attendee(event_id: int, member_id: int) -> bool:
    """Return False if member is archived or missing."""
    with get_conn() as conn:
        cur = conn.execute(
            "SELECT IFNULL(archived, 0) FROM members WHERE id = ?", (member_id,)
        )
        row = cur.fetchone()
        if not row or row[0]:
            return False
        conn.execute(
            """
            INSERT OR IGNORE INTO event_attendees (event_id, member_id, paid)
            VALUES (?, ?, 0)
            """,
            (event_id, member_id),
        )
    return True


def remove_attendee(event_id: int, member_id: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM event_attendees WHERE event_id = ? AND member_id = ?",
            (event_id, member_id),
        )


def set_attendee_paid(event_id: int, member_id: int, paid: bool) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE event_attendees SET paid = ? WHERE event_id = ? AND member_id = ?
            """,
            (1 if paid else 0, event_id, member_id),
        )


# --- Settings ---


def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        cur = conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cur.fetchone()
        return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )


def get_smtp_settings() -> dict[str, str]:
    return {
        "smtp_host": get_setting("smtp_host"),
        "smtp_port": get_setting("smtp_port", "587"),
        "smtp_user": get_setting("smtp_user"),
        "smtp_password": get_setting("smtp_password"),
        "smtp_use_tls": get_setting("smtp_use_tls", "1"),
        "from_address": get_setting("from_address"),
    }


def save_smtp_settings(d: dict[str, str]) -> None:
    for k, v in d.items():
        set_setting(k, v)
