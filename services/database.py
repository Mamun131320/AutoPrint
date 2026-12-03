"""SQLite database layer for Auto Print Wi-Fi Print Queue."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from config import (
    DB_PATH,
    DEFAULT_SETTINGS,
    FILE_STATUS_AVAILABLE,
    FILE_STATUS_AUTO_DELETED,
    FILE_STATUS_DELETED,
    JOB_STATUS_APPROVED,
    JOB_STATUS_AUTO_DELETED,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_PAUSED,
    JOB_STATUS_PRINTING,
    JOB_STATUS_REJECTED,
    JOB_STATUS_WAITING,
)

ACTIVE_QUEUE_STATUSES = (
    JOB_STATUS_WAITING,
    JOB_STATUS_APPROVED,
    JOB_STATUS_PRINTING,
    JOB_STATUS_PAUSED,
)

_DB_INIT_LOCK = threading.Lock()


def now_iso() -> str:
    """Return local ISO-8601 timestamp with seconds precision."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    """Return local YYYY-MM-DD date string."""
    return datetime.now().strftime("%Y-%m-%d")


def calculate_pricing(
    selected_pages_count: int,
    color_mode: str,
    print_side: str,
    copies: int,
    color_rate: float,
    bw_rate: float,
) -> dict[str, Any]:
    """Compute physical paper sheets and total BDT cost."""
    pages = max(1, int(selected_pages_count))
    copies_int = max(1, int(copies))
    if print_side == "double":
        sheets_per_copy = math.ceil(pages / 2)
    else:
        sheets_per_copy = pages
    total_sheets = sheets_per_copy * copies_int
    rate_per_sheet = float(color_rate) if color_mode == "color" else float(bw_rate)
    total_cost = round(total_sheets * rate_per_sheet, 2)
    return {
        "sheets_per_copy": sheets_per_copy,
        "total_sheets": total_sheets,
        "rate_per_sheet": rate_per_sheet,
        "total_cost": total_cost,
    }


def _create_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def get_conn():
    """Yield a SQLite connection with automatic commit/rollback and close."""
    conn = _create_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create database schema and seed default settings."""
    with _DB_INIT_LOCK:
        with get_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS printers (
                    name TEXT PRIMARY KEY,
                    role TEXT NOT NULL DEFAULT 'unassigned',
                    is_paused INTEGER NOT NULL DEFAULT 0,
                    is_disabled INTEGER NOT NULL DEFAULT 0,
                    driver_name TEXT DEFAULT '',
                    port_name TEXT DEFAULT '',
                    last_seen_at TEXT DEFAULT '',
                    last_assigned_at TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS staging_uploads (
                    upload_token TEXT PRIMARY KEY,
                    client_ip TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    upload_kind TEXT NOT NULL DEFAULT 'document',
                    photo_kind TEXT NOT NULL DEFAULT '',
                    original_filename TEXT NOT NULL,
                    stored_filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_ext TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    file_size_bytes INTEGER NOT NULL,
                    total_pages INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_number INTEGER UNIQUE NOT NULL,
                    job_uuid TEXT UNIQUE NOT NULL,
                    client_ip TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    upload_kind TEXT NOT NULL DEFAULT 'document',
                    photo_kind TEXT NOT NULL DEFAULT '',
                    original_filename TEXT NOT NULL,
                    stored_filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    edited_file_path TEXT,
                    edit_params_json TEXT,
                    file_ext TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    file_size_bytes INTEGER NOT NULL,
                    total_pages INTEGER NOT NULL,
                    page_range_str TEXT NOT NULL,
                    page_range_skipped INTEGER NOT NULL DEFAULT 0,
                    selected_pages_json TEXT NOT NULL,
                    selected_pages_count INTEGER NOT NULL,
                    color_mode TEXT NOT NULL,
                    print_side TEXT NOT NULL,
                    copies INTEGER NOT NULL DEFAULT 1,
                    sheets_per_copy INTEGER NOT NULL,
                    total_sheets INTEGER NOT NULL,
                    rate_per_sheet REAL NOT NULL,
                    total_cost REAL NOT NULL,
                    assigned_printer TEXT,
                    override_printer TEXT,
                    windows_job_id INTEGER,
                    queue_position INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    pre_pause_status TEXT,
                    status_note TEXT DEFAULT '',
                    file_status TEXT NOT NULL DEFAULT 'Available',
                    excel_logged INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    printed_at TEXT,
                    file_deleted_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS idx_jobs_queue_pos ON jobs(queue_position);
                CREATE INDEX IF NOT EXISTS idx_jobs_file_status ON jobs(file_status);
                CREATE INDEX IF NOT EXISTS idx_jobs_token ON jobs(token_number);

                CREATE TABLE IF NOT EXISTS rate_limits (
                    identifier TEXT PRIMARY KEY,
                    last_submitted_at TEXT NOT NULL,
                    last_token_number INTEGER
                );

                CREATE TABLE IF NOT EXISTS print_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER UNIQUE NOT NULL,
                    print_date TEXT NOT NULL,
                    printed_at TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    color_sheets INTEGER NOT NULL,
                    bw_sheets INTEGER NOT NULL,
                    copies INTEGER NOT NULL,
                    print_side TEXT NOT NULL,
                    total_income REAL NOT NULL,
                    printer_used TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_print_logs_date ON print_logs(print_date);
                """
            )
            for table in ("staging_uploads", "jobs"):
                columns = {
                    row["name"]
                    for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for column, definition in (
                    ("upload_kind", "TEXT NOT NULL DEFAULT 'document'"),
                    ("photo_kind", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if column not in columns:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, str(value)),
                )


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    if "selected_pages_json" in d and d["selected_pages_json"]:
        try:
            d["selected_pages"] = json.loads(d["selected_pages_json"])
        except Exception:
            d["selected_pages"] = []
    if "edit_params_json" in d:
        if d["edit_params_json"]:
            try:
                d["edit_params"] = json.loads(d["edit_params_json"])
            except Exception:
                d["edit_params"] = None
        else:
            d["edit_params"] = None
    if "token_number" in d:
        d["token_display"] = f"#{d['token_number']}"
    return d


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def get_all_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    result = dict(DEFAULT_SETTINGS)
    for row in rows:
        result[row["key"]] = row["value"]
    return result


def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return row["value"]
    return DEFAULT_SETTINGS.get(key, default)


def update_settings(updates: dict[str, Any]) -> dict[str, str]:
    with get_conn() as conn:
        for key, value in updates.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
    return get_all_settings()


def get_pricing_rates() -> tuple[float, float]:
    settings = get_all_settings()
    try:
        color_rate = max(0.0, float(settings.get("color_rate", "5")))
    except ValueError:
        color_rate = 5.0
    try:
        bw_rate = max(0.0, float(settings.get("bw_rate", "2")))
    except ValueError:
        bw_rate = 2.0
    return color_rate, bw_rate


# ---------------------------------------------------------------------------
# Staging Uploads (Step 1 upload -> Step 6 submit)
# ---------------------------------------------------------------------------


def save_staging_upload(
    upload_token: str,
    client_ip: str,
    device_id: str,
    original_filename: str,
    stored_filename: str,
    file_path: str,
    file_ext: str,
    file_type: str,
    file_size_bytes: int,
    total_pages: int,
    upload_kind: str = "document",
    photo_kind: str = "",
) -> dict[str, Any]:
    created_at = now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO staging_uploads (
                upload_token, client_ip, device_id, upload_kind, photo_kind, original_filename,
                stored_filename, file_path, file_ext, file_type,
                file_size_bytes, total_pages, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                upload_token,
                client_ip,
                device_id,
                upload_kind,
                photo_kind,
                original_filename,
                stored_filename,
                file_path,
                file_ext,
                file_type,
                file_size_bytes,
                total_pages,
                created_at,
            ),
        )
        row = conn.execute(
            "SELECT * FROM staging_uploads WHERE upload_token = ?",
            (upload_token,),
        ).fetchone()
    return dict(row)


def get_staging_upload(upload_token: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM staging_uploads WHERE upload_token = ?",
            (upload_token,),
        ).fetchone()
    return dict(row) if row else None


def delete_staging_upload(upload_token: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM staging_uploads WHERE upload_token = ?",
            (upload_token,),
        ).fetchone()
        if row:
            conn.execute(
                "DELETE FROM staging_uploads WHERE upload_token = ?",
                (upload_token,),
            )
            return dict(row)
    return None


def list_expired_staging_uploads(max_age_minutes: int = 30) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM staging_uploads").fetchall()
    now = datetime.now()
    expired = []
    for r in rows:
        try:
            created = datetime.strptime(r["created_at"], "%Y-%m-%d %H:%M:%S")
            if (now - created).total_seconds() >= max_age_minutes * 60:
                expired.append(dict(r))
        except Exception:
            expired.append(dict(r))
    return expired


# ---------------------------------------------------------------------------
# Rate Limiting (3-minute cooldown per user/device/IP)
# ---------------------------------------------------------------------------


def _rate_identifiers(client_ip: str, device_id: str) -> list[str]:
    ids = []
    if client_ip:
        ids.append(f"ip:{client_ip.strip()}")
    if device_id:
        ids.append(f"dev:{device_id.strip()}")
    return ids


def check_rate_limit(client_ip: str, device_id: str) -> dict[str, Any]:
    cooldown_sec = int(float(get_setting("cooldown_seconds", "180") or 180))
    ids = _rate_identifiers(client_ip, device_id)
    if not ids or cooldown_sec <= 0:
        return {"allowed": True, "retry_after_seconds": 0, "cooldown_seconds": cooldown_sec}

    placeholders = ",".join("?" for _ in ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM rate_limits WHERE identifier IN ({placeholders})",
            ids,
        ).fetchall()

    now = datetime.now()
    max_remaining = 0
    last_token = None
    for row in rows:
        try:
            last_dt = datetime.strptime(row["last_submitted_at"], "%Y-%m-%d %H:%M:%S")
            elapsed = (now - last_dt).total_seconds()
            if elapsed < cooldown_sec:
                rem = math.ceil(cooldown_sec - elapsed)
                if rem > max_remaining:
                    max_remaining = rem
                    last_token = row["last_token_number"]
        except Exception:
            continue

    return {
        "allowed": max_remaining <= 0,
        "retry_after_seconds": max(0, max_remaining),
        "cooldown_seconds": cooldown_sec,
        "last_token_number": last_token,
    }


def record_rate_limit(
    conn: sqlite3.Connection,
    client_ip: str,
    device_id: str,
    token_number: int,
    timestamp_iso: str,
) -> None:
    for ident in _rate_identifiers(client_ip, device_id):
        conn.execute(
            """
            INSERT INTO rate_limits (identifier, last_submitted_at, last_token_number)
            VALUES (?, ?, ?)
            ON CONFLICT(identifier) DO UPDATE SET
                last_submitted_at = excluded.last_submitted_at,
                last_token_number = excluded.last_token_number
            """,
            (ident, timestamp_iso, token_number),
        )


def reset_rate_limit(
    client_ip: str | None = None,
    device_id: str | None = None,
    job_id: int | None = None,
) -> int:
    with get_conn() as conn:
        if job_id is not None:
            row = conn.execute(
                "SELECT client_ip, device_id FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row:
                client_ip = row["client_ip"]
                device_id = row["device_id"]
        ids = _rate_identifiers(client_ip or "", device_id or "")
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        cur = conn.execute(
            f"DELETE FROM rate_limits WHERE identifier IN ({placeholders})",
            ids,
        )
        return cur.rowcount


def reset_all_rate_limits() -> int:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM rate_limits")
        return cur.rowcount


def list_active_cooldowns() -> list[dict[str, Any]]:
    cooldown_sec = int(float(get_setting("cooldown_seconds", "180") or 180))
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM rate_limits ORDER BY last_submitted_at DESC").fetchall()

    now = datetime.now()
    active = []
    for row in rows:
        try:
            last_dt = datetime.strptime(row["last_submitted_at"], "%Y-%m-%d %H:%M:%S")
            elapsed = (now - last_dt).total_seconds()
            if elapsed < cooldown_sec:
                ident = row["identifier"]
                kind, value = ident.split(":", 1) if ":" in ident else ("id", ident)
                active.append(
                    {
                        "identifier": ident,
                        "kind": "IP" if kind == "ip" else "Device",
                        "value": value,
                        "remaining_seconds": math.ceil(cooldown_sec - elapsed),
                        "last_submitted_at": row["last_submitted_at"],
                        "last_token_number": row["last_token_number"],
                    }
                )
        except Exception:
            continue
    return active


# ---------------------------------------------------------------------------
# Jobs CRUD & Queue Ordering
# ---------------------------------------------------------------------------


def create_job_from_staging(
    staging: dict[str, Any],
    final_file_path: str,
    final_stored_filename: str,
    page_range_str: str,
    page_range_skipped: bool,
    selected_pages: list[int],
    color_mode: str,
    print_side: str,
    copies: int,
    total_cost_override: float | None = None,
    assigned_printer_hint: str | None = None,
) -> dict[str, Any]:
    color_rate, bw_rate = get_pricing_rates()
    pricing = calculate_pricing(
        selected_pages_count=len(selected_pages),
        color_mode=color_mode,
        print_side=print_side,
        copies=copies,
        color_rate=color_rate,
        bw_rate=bw_rate,
    )
    if total_cost_override is not None:
        pricing["total_cost"] = round(float(total_cost_override), 2)
    created_at = now_iso()
    job_uuid = uuid.uuid4().hex

    conn = _create_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'next_token_number'"
        ).fetchone()
        next_setting_val = int(row_setting["value"]) if row_setting else 101

        row_max_tok = conn.execute("SELECT COALESCE(MAX(token_number), 100) AS m FROM jobs").fetchone()
        token_number = max(next_setting_val, int(row_max_tok["m"]) + 1)

        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('next_token_number', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(token_number + 1),),
        )

        row_max_pos = conn.execute("SELECT COALESCE(MAX(queue_position), 0) AS p FROM jobs").fetchone()
        queue_position = int(row_max_pos["p"]) + 1

        cur = conn.execute(
            """
            INSERT INTO jobs (
                token_number, job_uuid, client_ip, device_id, upload_kind, photo_kind,
                original_filename, stored_filename, file_path,
                file_ext, file_type, file_size_bytes, total_pages,
                page_range_str, page_range_skipped, selected_pages_json, selected_pages_count,
                color_mode, print_side, copies,
                sheets_per_copy, total_sheets, rate_per_sheet, total_cost,
                assigned_printer, queue_position, status, file_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token_number,
                job_uuid,
                staging["client_ip"],
                staging["device_id"],
                staging.get("upload_kind", "document"),
                staging.get("photo_kind", ""),
                staging["original_filename"],
                final_stored_filename,
                final_file_path,
                staging["file_ext"],
                staging["file_type"],
                staging["file_size_bytes"],
                staging["total_pages"],
                page_range_str,
                1 if page_range_skipped else 0,
                json.dumps(selected_pages),
                len(selected_pages),
                color_mode,
                print_side,
                copies,
                pricing["sheets_per_copy"],
                pricing["total_sheets"],
                pricing["rate_per_sheet"],
                pricing["total_cost"],
                assigned_printer_hint,
                queue_position,
                JOB_STATUS_WAITING,
                FILE_STATUS_AVAILABLE,
                created_at,
            ),
        )
        job_id = cur.lastrowid

        conn.execute(
            "DELETE FROM staging_uploads WHERE upload_token = ?",
            (staging["upload_token"],),
        )
        record_rate_limit(
            conn,
            staging["client_ip"],
            staging["device_id"],
            token_number,
            created_at,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_job_by_id(job_id)  # type: ignore[return-value]


def get_job_by_id(job_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_dict(row)


def get_job_by_uuid(job_uuid: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_uuid = ?", (job_uuid,)).fetchone()
    return _row_to_dict(row)


def get_job_by_token(token_number: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE token_number = ?", (token_number,)).fetchone()
    return _row_to_dict(row)


def list_jobs(filter_status: str = "all") -> list[dict[str, Any]]:
    with get_conn() as conn:
        if filter_status == "active":
            placeholders = ",".join("?" for _ in ACTIVE_QUEUE_STATUSES)
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY queue_position ASC, id ASC",
                ACTIVE_QUEUE_STATUSES,
            ).fetchall()
        elif filter_status == "history":
            placeholders = ",".join("?" for _ in ACTIVE_QUEUE_STATUSES)
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE status NOT IN ({placeholders}) ORDER BY id DESC",
                ACTIVE_QUEUE_STATUSES,
            ).fetchall()
        else:
            # Active items first in priority order, followed by recent finished items
            placeholders = ",".join("?" for _ in ACTIVE_QUEUE_STATUSES)
            active_rows = conn.execute(
                f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY queue_position ASC, id ASC",
                ACTIVE_QUEUE_STATUSES,
            ).fetchall()
            hist_rows = conn.execute(
                f"SELECT * FROM jobs WHERE status NOT IN ({placeholders}) ORDER BY id DESC LIMIT 150",
                ACTIVE_QUEUE_STATUSES,
            ).fetchall()
            rows = list(active_rows) + list(hist_rows)
    return [_row_to_dict(r) for r in rows if r is not None]


def list_jobs_for_spooler_check() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status IN (?, ?) ORDER BY id ASC",
            (JOB_STATUS_PRINTING, JOB_STATUS_PAUSED),
        ).fetchall()
    return [_row_to_dict(r) for r in rows if r is not None]


def list_jobs_pending_auto_delete(max_age_minutes: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE file_status = ? AND status != ?",
            (FILE_STATUS_AVAILABLE, JOB_STATUS_PRINTING),
        ).fetchall()
    now = datetime.now()
    due = []
    for row in rows:
        try:
            created = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S")
            if (now - created).total_seconds() >= max_age_minutes * 60:
                due.append(_row_to_dict(row))
        except Exception:
            continue
    return [d for d in due if d is not None]


def update_job_fields(job_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
    if not fields:
        return get_job_by_id(job_id)
    cols = ", ".join(f"{k} = ?" for k in fields.keys())
    vals = list(fields.values()) + [job_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", vals)
    return get_job_by_id(job_id)


def complete_photo_job(job_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE jobs
            SET status = ?, status_note = ?, printed_at = ?
            WHERE id = ? AND upload_kind = 'photo' AND status = ?
            """,
            (
                JOB_STATUS_COMPLETED,
                "Prepared and completed manually by admin",
                now_iso(),
                job_id,
                JOB_STATUS_WAITING,
            ),
        )
    return get_job_by_id(job_id)


def update_job_options_and_reprice(
    job_id: int,
    *,
    color_mode: str | None = None,
    print_side: str | None = None,
    copies: int | None = None,
    page_range_str: str | None = None,
    selected_pages: list[int] | None = None,
    page_range_skipped: bool | None = None,
    override_printer: str | None = None,
    clear_override_printer: bool = False,
) -> dict[str, Any] | None:
    job = get_job_by_id(job_id)
    if not job:
        return None

    new_color = color_mode if color_mode in ("bw", "color") else job["color_mode"]
    new_side = print_side if print_side in ("single", "double") else job["print_side"]
    new_copies = max(1, int(copies)) if copies is not None else job["copies"]
    new_pages = selected_pages if selected_pages is not None else job["selected_pages"]
    new_range_str = page_range_str if page_range_str is not None else job["page_range_str"]
    new_skipped = (
        (1 if page_range_skipped else 0)
        if page_range_skipped is not None
        else job["page_range_skipped"]
    )

    color_rate, bw_rate = get_pricing_rates()
    pricing = calculate_pricing(
        selected_pages_count=len(new_pages),
        color_mode=new_color,
        print_side=new_side,
        copies=new_copies,
        color_rate=color_rate,
        bw_rate=bw_rate,
    )

    updates: dict[str, Any] = {
        "color_mode": new_color,
        "print_side": new_side,
        "copies": new_copies,
        "page_range_str": new_range_str,
        "page_range_skipped": new_skipped,
        "selected_pages_json": json.dumps(new_pages),
        "selected_pages_count": len(new_pages),
        "sheets_per_copy": pricing["sheets_per_copy"],
        "total_sheets": pricing["total_sheets"],
        "rate_per_sheet": pricing["rate_per_sheet"],
        "total_cost": pricing["total_cost"],
    }
    if clear_override_printer:
        updates["override_printer"] = None
    elif override_printer is not None:
        updates["override_printer"] = override_printer or None

    return update_job_fields(job_id, updates)


def move_job_in_queue(job_id: int, direction: str) -> bool:
    placeholders = ",".join("?" for _ in ACTIVE_QUEUE_STATUSES)
    conn = _create_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT id, queue_position FROM jobs WHERE status IN ({placeholders}) "
            "ORDER BY queue_position ASC, id ASC",
            ACTIVE_QUEUE_STATUSES,
        ).fetchall()
        ids = [r["id"] for r in rows]
        if job_id not in ids:
            conn.rollback()
            return False
        idx = ids.index(job_id)
        swap_idx = idx - 1 if direction == "up" else idx + 1
        if swap_idx < 0 or swap_idx >= len(rows):
            conn.rollback()
            return False

        pos_a = rows[idx]["queue_position"]
        pos_b = rows[swap_idx]["queue_position"]
        if pos_a == pos_b:
            pos_b = pos_a + (1 if direction == "down" else -1)
        conn.execute("UPDATE jobs SET queue_position = ? WHERE id = ?", (pos_b, rows[idx]["id"]))
        conn.execute("UPDATE jobs SET queue_position = ? WHERE id = ?", (pos_a, rows[swap_idx]["id"]))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_job_record(job_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


def mark_job_file_auto_deleted(job_id: int) -> dict[str, Any] | None:
    job = get_job_by_id(job_id)
    if not job:
        return None
    updates: dict[str, Any] = {
        "file_status": FILE_STATUS_AUTO_DELETED,
        "file_deleted_at": now_iso(),
    }
    if job["status"] in (JOB_STATUS_WAITING, JOB_STATUS_PAUSED):
        # Unprinted job whose file expired after 1 hour becomes Auto-Deleted
        if not job.get("windows_job_id"):
            updates["status"] = JOB_STATUS_AUTO_DELETED
            updates["status_note"] = "File auto-deleted after 1 hour without approval."
    return update_job_fields(job_id, updates)


def mark_job_file_manually_deleted(job_id: int) -> dict[str, Any] | None:
    return update_job_fields(
        job_id,
        {
            "file_status": FILE_STATUS_DELETED,
            "file_deleted_at": now_iso(),
        },
    )


# ---------------------------------------------------------------------------
# Printers Table
# ---------------------------------------------------------------------------


def sync_detected_printers(detected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_time = now_iso()
    with get_conn() as conn:
        for p in detected:
            conn.execute(
                """
                INSERT INTO printers (name, role, is_paused, is_disabled, driver_name, port_name, last_seen_at)
                VALUES (?, 'unassigned', 0, 0, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    driver_name = excluded.driver_name,
                    port_name = excluded.port_name,
                    last_seen_at = excluded.last_seen_at
                """,
                (p["name"], p.get("driver_name", ""), p.get("port_name", ""), seen_time),
            )
        rows = conn.execute("SELECT * FROM printers ORDER BY name ASC").fetchall()
    return [dict(r) for r in rows]


def get_all_printers_db() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM printers ORDER BY name ASC").fetchall()
    return [dict(r) for r in rows]


def get_printer_db(name: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM printers WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def update_printer_config(
    name: str,
    *,
    role: str | None = None,
    is_paused: bool | None = None,
    is_disabled: bool | None = None,
) -> dict[str, Any] | None:
    fields: dict[str, Any] = {}
    if role in ("color", "bw", "unassigned"):
        fields["role"] = role
    if is_paused is not None:
        fields["is_paused"] = 1 if is_paused else 0
    if is_disabled is not None:
        fields["is_disabled"] = 1 if is_disabled else 0
    if not fields:
        return get_printer_db(name)
    cols = ", ".join(f"{k} = ?" for k in fields.keys())
    vals = list(fields.values()) + [name]
    with get_conn() as conn:
        conn.execute(f"UPDATE printers SET {cols} WHERE name = ?", vals)
    return get_printer_db(name)


def touch_printer_last_assigned(name: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE printers SET last_assigned_at = ? WHERE name = ?",
            (now_iso(), name),
        )


def count_active_db_jobs_by_printer() -> dict[str, int]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT assigned_printer, COUNT(*) AS cnt
            FROM jobs
            WHERE status IN (?, ?) AND assigned_printer IS NOT NULL
            GROUP BY assigned_printer
            """,
            (JOB_STATUS_APPROVED, JOB_STATUS_PRINTING),
        ).fetchall()
    return {r["assigned_printer"]: int(r["cnt"]) for r in rows if r["assigned_printer"]}


# ---------------------------------------------------------------------------
# Permanent Print Logs & Today Summary
# ---------------------------------------------------------------------------


def insert_print_log(
    job_id: int,
    print_date: str,
    printed_at: str,
    token_id: str,
    file_name: str,
    color_sheets: int,
    bw_sheets: int,
    copies: int,
    print_side_label: str,
    total_income: float,
    printer_used: str,
) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO print_logs (
                job_id, print_date, printed_at, token_id, file_name,
                color_sheets, bw_sheets, copies, print_side, total_income, printer_used
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                print_date,
                printed_at,
                token_id,
                file_name,
                color_sheets,
                bw_sheets,
                copies,
                print_side_label,
                total_income,
                printer_used,
            ),
        )
        return cur.rowcount > 0


def get_today_summary() -> dict[str, Any]:
    today = today_str()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS jobs_printed,
                COALESCE(SUM(color_sheets), 0) AS color_sheets,
                COALESCE(SUM(bw_sheets), 0) AS bw_sheets,
                COALESCE(SUM(total_income), 0) AS total_income
            FROM print_logs
            WHERE print_date = ?
            """,
            (today,),
        ).fetchone()
        pending_row = conn.execute(
            """
            SELECT
                COUNT(*) AS pending_jobs,
                COALESCE(SUM(total_cost), 0) AS pending_amount
            FROM jobs
            WHERE status IN (?, ?, ?)
            """,
            (JOB_STATUS_WAITING, JOB_STATUS_APPROVED, JOB_STATUS_PAUSED),
        ).fetchone()
    return {
        "date": today,
        "jobs_printed": int(row["jobs_printed"]) if row else 0,
        "color_sheets": int(row["color_sheets"]) if row else 0,
        "bw_sheets": int(row["bw_sheets"]) if row else 0,
        "total_income": round(float(row["total_income"]), 2) if row else 0.0,
        "pending_jobs": int(pending_row["pending_jobs"]) if pending_row else 0,
        "pending_amount": round(float(pending_row["pending_amount"]), 2) if pending_row else 0.0,
    }
