"""Windows printer auto-detection, smart routing, GDI/DEVMODE printing, and spooler control."""

from __future__ import annotations

import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import ImageWin

from config import (
    JOB_STATUS_APPROVED,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_PAUSED,
    JOB_STATUS_PRINTING,
)
from services import database as db
from services import excel_logger
from services import file_processor

WIN32_AVAILABLE = False
if sys.platform == "win32":
    try:
        import win32con
        import win32gui
        import win32print
        import win32ui

        WIN32_AVAILABLE = True
    except ImportError:
        WIN32_AVAILABLE = False


class PrinterRoutingError(Exception):
    """Raised when no suitable active printer is available."""


_PRINT_DISPATCH_LOCK = threading.Lock()

# Windows printer status & attribute flags
_PRINTER_STATUS_PAUSED = 0x00000001
_PRINTER_STATUS_ERROR = 0x00000002
_PRINTER_STATUS_PAPER_JAM = 0x00000008
_PRINTER_STATUS_PAPER_OUT = 0x00000010
_PRINTER_STATUS_MANUAL_FEED = 0x00000020
_PRINTER_STATUS_PAPER_PROBLEM = 0x00000040
_PRINTER_STATUS_OFFLINE = 0x00000080
_PRINTER_STATUS_NOT_AVAILABLE = 0x00001000
_PRINTER_STATUS_NO_TONER = 0x00040000
_PRINTER_STATUS_DOOR_OPEN = 0x00400000
_PRINTER_ATTR_WORK_OFFLINE = 0x00000400

_UNAVAILABLE_STATUS_MASK = (
    _PRINTER_STATUS_PAUSED
    | _PRINTER_STATUS_ERROR
    | _PRINTER_STATUS_PAPER_JAM
    | _PRINTER_STATUS_PAPER_OUT
    | _PRINTER_STATUS_OFFLINE
    | _PRINTER_STATUS_NOT_AVAILABLE
    | _PRINTER_STATUS_DOOR_OPEN
)

_JOB_STATUS_PAUSED = 0x00000001
_JOB_STATUS_ERROR = 0x00000002
_JOB_STATUS_DELETING = 0x00000004
_JOB_STATUS_PRINTING = 0x00000010
_JOB_STATUS_OFFLINE = 0x00000020
_JOB_STATUS_PRINTED = 0x00000080
_JOB_STATUS_COMPLETE = 0x00001000


def _decode_printer_status(status_code: int, attributes: int) -> tuple[bool, str]:
    """Return (is_online_and_ready, human_readable_status)."""
    reasons = []
    if attributes & _PRINTER_ATTR_WORK_OFFLINE:
        reasons.append("Offline")
    if status_code & _PRINTER_STATUS_OFFLINE:
        reasons.append("Offline")
    if status_code & _PRINTER_STATUS_PAUSED:
        reasons.append("Windows Paused")
    if status_code & _PRINTER_STATUS_ERROR:
        reasons.append("Error")
    if status_code & _PRINTER_STATUS_PAPER_JAM:
        reasons.append("Paper Jam")
    if status_code & _PRINTER_STATUS_PAPER_OUT:
        reasons.append("Paper Out")
    if status_code & _PRINTER_STATUS_DOOR_OPEN:
        reasons.append("Door Open")
    if status_code & _PRINTER_STATUS_NO_TONER:
        reasons.append("No Toner")
    if status_code & _PRINTER_STATUS_NOT_AVAILABLE:
        reasons.append("Not Available")

    is_offline = bool(
        (attributes & _PRINTER_ATTR_WORK_OFFLINE) or (status_code & _UNAVAILABLE_STATUS_MASK)
    )
    if not reasons:
        return True, "Ready"
    return not is_offline, ", ".join(dict.fromkeys(reasons))


def detect_windows_printers() -> list[dict[str, Any]]:
    """Query Windows Print Spooler for all installed local and network printers."""
    if not WIN32_AVAILABLE:
        return []

    detected: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    try:
        raw_printers = win32print.EnumPrinters(flags)
    except Exception:
        raw_printers = []

    for entry in raw_printers:
        name = entry[2]
        if not name or name in seen_names:
            continue
        seen_names.add(name)

        driver_name = ""
        port_name = ""
        c_jobs = 0
        status_code = 0
        attributes = 0
        try:
            h_printer = win32print.OpenPrinter(name)
            try:
                info = win32print.GetPrinter(h_printer, 2)
                driver_name = info.get("pDriverName") or ""
                port_name = info.get("pPortName") or ""
                c_jobs = int(info.get("cJobs") or 0)
                status_code = int(info.get("Status") or 0)
                attributes = int(info.get("Attributes") or 0)
                try:
                    enum_jobs = win32print.EnumJobs(h_printer, 0, -1, 1)
                    c_jobs = max(c_jobs, len(enum_jobs))
                except Exception:
                    pass
            finally:
                win32print.ClosePrinter(h_printer)
        except Exception:
            pass

        online, status_text = _decode_printer_status(status_code, attributes)
        detected.append(
            {
                "name": name,
                "driver_name": driver_name,
                "port_name": port_name,
                "spooler_jobs": c_jobs,
                "windows_online": online,
                "windows_status_text": status_text,
            }
        )

    return detected


def get_printers_with_live_status() -> list[dict[str, Any]]:
    """Sync Windows printers into SQLite and merge live queue/status info."""
    live_detected = detect_windows_printers()
    if live_detected:
        db.sync_detected_printers(live_detected)

    live_map = {p["name"]: p for p in live_detected}
    db_printers = db.get_all_printers_db()
    db_active_counts = db.count_active_db_jobs_by_printer()

    # Count jobs approved in DB that haven't hit Windows spooler yet
    with db.get_conn() as conn:
        unspooled_rows = conn.execute(
            """
            SELECT assigned_printer, COUNT(*) AS cnt
            FROM jobs
            WHERE status = ? AND windows_job_id IS NULL AND assigned_printer IS NOT NULL
            GROUP BY assigned_printer
            """,
            (JOB_STATUS_APPROVED,),
        ).fetchall()
    unspooled_map = {r["assigned_printer"]: int(r["cnt"]) for r in unspooled_rows}

    merged: list[dict[str, Any]] = []
    for p in db_printers:
        name = p["name"]
        live = live_map.get(name)
        if live is not None:
            windows_online = live["windows_online"]
            windows_status_text = live["windows_status_text"]
            spooler_jobs = live["spooler_jobs"]
            installed_now = True
        else:
            windows_online = False
            windows_status_text = "Not Detected" if WIN32_AVAILABLE else "pywin32 Unavailable"
            spooler_jobs = 0
            installed_now = False

        db_active = db_active_counts.get(name, 0)
        unspooled = unspooled_map.get(name, 0)
        effective_queue_count = max(spooler_jobs + unspooled, db_active)

        is_paused = bool(p["is_paused"])
        is_disabled = bool(p["is_disabled"])
        available_for_routing = installed_now and windows_online and (not is_paused) and (not is_disabled)

        merged.append(
            {
                "name": name,
                "role": p["role"],
                "is_paused": is_paused,
                "is_disabled": is_disabled,
                "driver_name": p["driver_name"],
                "port_name": p["port_name"],
                "last_seen_at": p["last_seen_at"],
                "last_assigned_at": p["last_assigned_at"],
                "installed_now": installed_now,
                "windows_online": windows_online,
                "windows_status_text": windows_status_text,
                "spooler_jobs": spooler_jobs,
                "db_active_jobs": db_active,
                "effective_queue_count": effective_queue_count,
                "available_for_routing": available_for_routing,
                "is_active": p["role"] != "unassigned" and available_for_routing,
            }
        )
    return merged


def preview_routed_printer(job: dict[str, Any], printers: list[dict[str, Any]] | None = None) -> str | None:
    """Best-effort preview of which printer a waiting job would route to right now."""
    try:
        return select_target_printer(job, printers=printers)
    except PrinterRoutingError:
        return None


def select_target_printer(job: dict[str, Any], printers: list[dict[str, Any]] | None = None) -> str:
    """
    Smart routing:
    - Respect Admin override_printer if set.
    - Color job -> active Color printer.
    - B&W job -> active B&W printer with fewest active/queued print jobs (Least Busy).
    """
    if printers is None:
        printers = get_printers_with_live_status()

    override = (job.get("override_printer") or "").strip()
    if override:
        match = next((p for p in printers if p["name"] == override), None)
        if not match:
            raise PrinterRoutingError(f"Overridden printer '{override}' was not found.")
        if match["is_disabled"]:
            raise PrinterRoutingError(f"Overridden printer '{override}' is disabled.")
        if match["is_paused"]:
            raise PrinterRoutingError(f"Overridden printer '{override}' is paused.")
        if not match["windows_online"]:
            raise PrinterRoutingError(
                f"Overridden printer '{override}' is not ready ({match['windows_status_text']})."
            )
        return override

    color_mode = job.get("color_mode", "bw")
    role_needed = "color" if color_mode == "color" else "bw"
    role_label = "Color" if role_needed == "color" else "Black & White"

    with_role = [p for p in printers if p["role"] == role_needed]
    if not with_role:
        raise PrinterRoutingError(
            f"No {role_label} printer assigned. Assign a printer role in the Printers panel first."
        )

    active = [p for p in with_role if p["available_for_routing"]]
    if not active:
        reasons = "; ".join(
            f"{p['name']}: "
            + (
                "Disabled"
                if p["is_disabled"]
                else ("Paused" if p["is_paused"] else p["windows_status_text"])
            )
            for p in with_role
        )
        raise PrinterRoutingError(f"No active {role_label} printer available ({reasons}).")

    # Sort by least busy (fewest active/queued print jobs), then least recently assigned, then name
    active.sort(
        key=lambda p: (
            int(p["effective_queue_count"]),
            p["last_assigned_at"] or "",
            p["name"].lower(),
        )
    )
    return active[0]["name"]


def _get_max_printer_copies(printer_name: str, port_name: str) -> int:
    if not WIN32_AVAILABLE:
        return 1
    try:
        cap = win32print.DeviceCapabilities(printer_name, port_name or "", win32con.DC_COPIES)
        return int(cap) if cap and cap > 0 else 1
    except Exception:
        return 1


def _find_spooler_job_id_by_docname(printer_name: str, doc_name: str) -> int | None:
    if not WIN32_AVAILABLE:
        return None
    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            jobs = win32print.EnumJobs(h_printer, 0, -1, 1)
            for j in reversed(jobs):
                if j.get("pDocument") == doc_name:
                    return int(j.get("JobId"))
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception:
        pass
    return None


def _draw_pil_image_to_page(hdc: Any, raw_hdc: int, pil_img: Any, color_mode: str) -> None:
    """Draw a PIL RGB image onto the current printer page, scaled proportionally to printable bounds."""
    printable_w = hdc.GetDeviceCaps(win32con.HORZRES)
    printable_h = hdc.GetDeviceCaps(win32con.VERTRES)

    img = pil_img
    if color_mode == "bw":
        img = img.convert("L").convert("RGB")
    elif img.mode != "RGB":
        img = img.convert("RGB")

    # If single page aspect doesn't match paper aspect (e.g. landscape page in mixed PDF), rotate to fit nicely
    img_w, img_h = img.size
    if (img_w > img_h and printable_w < printable_h) or (img_h > img_w and printable_w > printable_h):
        img = img.rotate(-90, expand=True)
        img_w, img_h = img.size

    scale = min(printable_w / max(1, img_w), printable_h / max(1, img_h))
    draw_w = max(1, int(round(img_w * scale)))
    draw_h = max(1, int(round(img_h * scale)))
    x0 = max(0, (printable_w - draw_w) // 2)
    y0 = max(0, (printable_h - draw_h) // 2)
    dst_rect = (x0, y0, x0 + draw_w, y0 + draw_h)

    hdc.StartPage()
    try:
        dib = ImageWin.Dib(img)
        dib.draw(raw_hdc, dst_rect)
    finally:
        hdc.EndPage()


def _create_printer_dc(printer_name: str, devmode: Any) -> int:
    """Create a printer DC and apply its configured DEVMODE."""
    raw_hdc = win32gui.CreateDC("WINSPOOL", printer_name, None)
    if not raw_hdc:
        raise RuntimeError(f"Failed to create Windows print device context for '{printer_name}'.")

    try:
        configured_hdc = win32gui.ResetDC(raw_hdc, devmode)
        if not configured_hdc:
            raise RuntimeError(f"Failed to apply print settings for '{printer_name}'.")
        return configured_hdc
    except Exception:
        try:
            win32gui.DeleteDC(raw_hdc)
        except Exception:
            pass
        raise


def _show_printer_properties(printer_name: str, h_printer: Any, devmode: Any) -> None:
    """Let the admin confirm driver options before the accepted job is sent."""
    result = win32print.DocumentProperties(
        0,
        h_printer,
        printer_name,
        devmode,
        devmode,
        win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER | win32con.DM_IN_PROMPT,
    )
    if result != win32con.IDOK:
        raise RuntimeError(
            f"Printer properties were cancelled for '{printer_name}'; the job was not printed."
        )


def _detect_preferred_orientation(job: dict[str, Any], source_path: Path) -> int:
    """Determine whether the job is predominantly landscape or portrait."""
    if not WIN32_AVAILABLE:
        return 1
    try:
        if job["file_type"] == "image":
            img = file_processor.load_oriented_rgb_image(source_path)
            return win32con.DMORIENT_LANDSCAPE if img.width > img.height else win32con.DMORIENT_PORTRAIT
        elif job["file_type"] == "pdf" and file_processor.fitz is not None:
            selected_pages = job.get("selected_pages") or [1]
            with file_processor.fitz.open(str(source_path)) as doc:
                landscape_count = 0
                for p in selected_pages[:10]:
                    if 1 <= p <= doc.page_count:
                        rect = doc[p - 1].rect
                        if rect.width > rect.height:
                            landscape_count += 1
                sample_n = max(1, len(selected_pages[:10]))
                if landscape_count > sample_n / 2:
                    return win32con.DMORIENT_LANDSCAPE
    except Exception:
        pass
    return win32con.DMORIENT_PORTRAIT


def _execute_windows_print(job: dict[str, Any], printer_name: str) -> int | None:
    """Send PDF or image pages to Windows Print Spooler using GDI + DEVMODE settings."""
    if not WIN32_AVAILABLE:
        raise RuntimeError(
            "pywin32 is not available on this system. Printing requires Windows with pywin32 installed."
        )

    job_id = job["id"]
    source_path = Path(job["edited_file_path"] or job["file_path"])
    if not source_path.is_file():
        raise FileNotFoundError(f"Source file not found on disk: {source_path}")

    copies = max(1, int(job["copies"]))
    print_side = job["print_side"]
    color_mode = job["color_mode"]
    selected_pages: list[int] = job.get("selected_pages") or [1]
    doc_name = f"[AutoPrint #{job['token_number']}] {job['original_filename']}"[:120]

    h_printer = win32print.OpenPrinter(printer_name)
    try:
        printer_info = win32print.GetPrinter(h_printer, 2)
        port_name = printer_info.get("pPortName") or ""
        devmode = printer_info.get("pDevMode")
        if devmode is None:
            info8 = win32print.GetPrinter(h_printer, 8)
            devmode = info8.get("pDevMode")
        if devmode is None:
            raise RuntimeError(f"Could not obtain DEVMODE for printer '{printer_name}'.")

        max_hw_copies = _get_max_printer_copies(printer_name, port_name)
        use_hw_copies = max_hw_copies > 1

        devmode.Fields |= win32con.DM_COPIES | win32con.DM_DUPLEX | win32con.DM_COLOR | win32con.DM_ORIENTATION
        devmode.Copies = copies if use_hw_copies else 1
        if use_hw_copies and hasattr(win32con, "DM_COLLATE"):
            devmode.Fields |= win32con.DM_COLLATE
            devmode.Collate = win32con.DMCOLLATE_TRUE

        devmode.Duplex = (
            win32con.DMDUP_VERTICAL if print_side == "double" else win32con.DMDUP_SIMPLEX
        )
        devmode.Color = (
            win32con.DMCOLOR_MONOCHROME if color_mode == "bw" else win32con.DMCOLOR_COLOR
        )
        devmode.Orientation = _detect_preferred_orientation(job, source_path)

        _show_printer_properties(printer_name, h_printer, devmode)
    finally:
        win32print.ClosePrinter(h_printer)

    raw_hdc = _create_printer_dc(printer_name, devmode)

    hdc = win32ui.CreateDCFromHandle(raw_hdc)
    win_job_id: int | None = None
    doc_started = False
    try:
        started_ret = hdc.StartDoc(doc_name)
        doc_started = True
        if isinstance(started_ret, int) and started_ret > 0:
            win_job_id = started_ret
        else:
            win_job_id = _find_spooler_job_id_by_docname(printer_name, doc_name)

        if win_job_id is not None:
            db.update_job_fields(job_id, {"windows_job_id": win_job_id})

        # Determine crisp render DPI capped safely at 300 DPI
        dpi_x = hdc.GetDeviceCaps(win32con.LOGPIXELSX) or 300
        render_dpi = min(300, max(150, int(dpi_x)))

        loops = 1 if use_hw_copies else copies
        for copy_idx in range(loops):
            latest = db.get_job_by_id(job_id)
            if not latest or latest["status"] == JOB_STATUS_CANCELLED:
                hdc.AbortDoc()
                doc_started = False
                return win_job_id

            if job["file_type"] == "image":
                img = file_processor.load_oriented_rgb_image(source_path)
                _draw_pil_image_to_page(hdc, raw_hdc, img, color_mode)
                img.close()
            else:
                for page_num in selected_pages:
                    latest_p = db.get_job_by_id(job_id)
                    if not latest_p or latest_p["status"] == JOB_STATUS_CANCELLED:
                        hdc.AbortDoc()
                        doc_started = False
                        return win_job_id
                    page_img = file_processor.render_pdf_page_pil(
                        source_path, page_num, dpi=render_dpi
                    )
                    try:
                        _draw_pil_image_to_page(hdc, raw_hdc, page_img, color_mode)
                    finally:
                        page_img.close()

            # If driver doesn't handle hardware copies and page count is odd in duplex mode,
            # emit a blank back page before starting the next copy on a fresh sheet.
            if (not use_hw_copies) and print_side == "double" and (len(selected_pages) % 2 == 1) and (copy_idx < loops - 1):
                hdc.StartPage()
                hdc.EndPage()

        if win_job_id is None:
            win_job_id = _find_spooler_job_id_by_docname(printer_name, doc_name)

        hdc.EndDoc()
        doc_started = False
    except Exception:
        if doc_started:
            try:
                hdc.AbortDoc()
            except Exception:
                pass
        raise
    finally:
        try:
            hdc.DeleteDC()
        except Exception:
            try:
                win32gui.DeleteDC(raw_hdc)
            except Exception:
                pass

    return win_job_id


def dispatch_print_job_async(job_id: int) -> dict[str, Any]:
    """
    Validate routing, mark job Approved, and immediately spawn background print thread.
    Returns updated job dict. Raises PrinterRoutingError or ValueError if invalid.
    """
    with _PRINT_DISPATCH_LOCK:
        job = db.get_job_by_id(job_id)
        if not job:
            raise ValueError("Print job not found.")
        if job["file_status"] != "Available":
            raise ValueError("Cannot print: uploaded file is no longer available on disk.")
        if job["status"] not in ("Waiting for Approval", "Paused") or job.get("windows_job_id"):
            raise ValueError(f"Job #{job['token_number']} cannot be approved from state '{job['status']}'.")

        printers = get_printers_with_live_status()
        target_printer = select_target_printer(job, printers=printers)

        now = db.now_iso()
        updated = db.update_job_fields(
            job_id,
            {
                "assigned_printer": target_printer,
                "status": JOB_STATUS_APPROVED,
                "approved_at": now,
                "status_note": f"Routed to {target_printer}",
            },
        )
        db.touch_printer_last_assigned(target_printer)

    worker = threading.Thread(
        target=_print_worker,
        args=(job_id, target_printer),
        daemon=True,
        name=f"print-job-{job_id}",
    )
    worker.start()
    return updated  # type: ignore[return-value]


def _print_worker(job_id: int, target_printer: str) -> None:
    """Background worker that executes Windows GDI printing and transitions status."""
    job = db.get_job_by_id(job_id)
    if not job:
        return

    # If admin paused or cancelled right before thread started, respect it
    if job["status"] in (JOB_STATUS_PAUSED, JOB_STATUS_CANCELLED):
        return

    db.update_job_fields(
        job_id,
        {
            "status": JOB_STATUS_PRINTING,
            "status_note": f"Sending to {target_printer}...",
        },
    )

    try:
        win_job_id = _execute_windows_print(job, target_printer)
        latest = db.get_job_by_id(job_id)
        if not latest or latest["status"] == JOB_STATUS_CANCELLED:
            return

        updates: dict[str, Any] = {
            "windows_job_id": win_job_id,
            "status_note": f"Printing on {target_printer}",
        }
        db.update_job_fields(job_id, updates)

        # Check immediately if Windows spooler already finished (very common on fast/virtual printers)
        if win_job_id is None or not is_windows_job_in_spooler(target_printer, win_job_id):
            finalize_job_completed(job_id)
    except Exception as exc:
        db.update_job_fields(
            job_id,
            {
                "status": JOB_STATUS_PAUSED,
                "pre_pause_status": JOB_STATUS_APPROVED,
                "status_note": f"Print error on {target_printer}: {exc}",
            },
        )


def finalize_job_completed(job_id: int, force: bool = False) -> dict[str, Any] | None:
    """Mark job Completed and permanently write its row to today's Excel report."""
    job = db.get_job_by_id(job_id)
    if not job:
        return None
    if job["status"] == JOB_STATUS_CANCELLED:
        return job
    if not force and job["status"] == JOB_STATUS_PAUSED:
        return job

    printed_at = job.get("printed_at") or db.now_iso()
    updated = db.update_job_fields(
        job_id,
        {
            "status": JOB_STATUS_COMPLETED,
            "printed_at": printed_at,
            "status_note": f"Printed on {job.get('assigned_printer') or 'Printer'}",
        },
    )
    if updated:
        excel_logger.record_job_permanently(updated)
    return db.get_job_by_id(job_id)


def is_windows_job_in_spooler(printer_name: str, win_job_id: int) -> bool:
    """Return True if the job still exists in the Windows Print Spooler."""
    if not WIN32_AVAILABLE or not printer_name or not win_job_id:
        return False
    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            jobs = win32print.EnumJobs(h_printer, 0, -1, 1)
            for j in jobs:
                if int(j.get("JobId", -1)) == int(win_job_id):
                    status = int(j.get("Status") or 0)
                    if status & (_JOB_STATUS_PRINTED | _JOB_STATUS_COMPLETE):
                        return False
                    return True
            return False
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception:
        return False


def get_windows_spooler_job_state(printer_name: str, win_job_id: int) -> str:
    """Inspect exact Windows spooler state: 'printing', 'paused', 'error', or 'done'."""
    if not WIN32_AVAILABLE or not printer_name or not win_job_id:
        return "done"
    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            jobs = win32print.EnumJobs(h_printer, 0, -1, 1)
            for j in jobs:
                if int(j.get("JobId", -1)) == int(win_job_id):
                    status = int(j.get("Status") or 0)
                    if status & _JOB_STATUS_DELETING:
                        return "cancelling"
                    if status & (_JOB_STATUS_PRINTED | _JOB_STATUS_COMPLETE):
                        return "done"
                    if status & _JOB_STATUS_PAUSED:
                        return "paused"
                    if status & (_JOB_STATUS_ERROR | _JOB_STATUS_OFFLINE):
                        return "error"
                    return "printing"
            return "done"
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception:
        return "unknown"


def control_windows_job(printer_name: str, win_job_id: int, action: str) -> bool:
    """Issue pause, resume, or cancel to a Windows spooler job."""
    if not WIN32_AVAILABLE or not printer_name or not win_job_id:
        return False
    cmd_map = {
        "pause": win32print.JOB_CONTROL_PAUSE,
        "resume": win32print.JOB_CONTROL_RESUME,
        "cancel": win32print.JOB_CONTROL_CANCEL,
    }
    cmd = cmd_map.get(action)
    if cmd is None:
        return False
    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            win32print.SetJob(h_printer, int(win_job_id), 0, None, cmd)
            return True
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception:
        return False


def pause_job(job_id: int) -> dict[str, Any] | None:
    job = db.get_job_by_id(job_id)
    if not job:
        return None
    if job["status"] not in ("Waiting for Approval", "Approved", "Printing"):
        return job

    if job.get("assigned_printer") and job.get("windows_job_id"):
        control_windows_job(job["assigned_printer"], job["windows_job_id"], "pause")

    return db.update_job_fields(
        job_id,
        {
            "pre_pause_status": job["status"],
            "status": JOB_STATUS_PAUSED,
            "status_note": "Paused by Admin",
        },
    )


def resume_job(job_id: int) -> dict[str, Any] | None:
    job = db.get_job_by_id(job_id)
    if not job:
        return None
    if job["status"] != JOB_STATUS_PAUSED:
        return job

    # If it already has a Windows spooler job ID, resume it directly in Windows Spooler
    if job.get("assigned_printer") and job.get("windows_job_id"):
        if is_windows_job_in_spooler(job["assigned_printer"], job["windows_job_id"]):
            control_windows_job(job["assigned_printer"], job["windows_job_id"], "resume")
            return db.update_job_fields(
                job_id,
                {
                    "status": JOB_STATUS_PRINTING,
                    "pre_pause_status": None,
                    "status_note": f"Resumed on {job['assigned_printer']}",
                },
            )

    prev = job.get("pre_pause_status")
    if prev == JOB_STATUS_APPROVED:
        return dispatch_print_job_async(job_id)

    # Otherwise it was paused while Waiting for Approval
    return db.update_job_fields(
        job_id,
        {
            "status": "Waiting for Approval",
            "pre_pause_status": None,
            "status_note": "Resumed to Waiting for Approval",
        },
    )


def cancel_job(job_id: int, note: str = "Cancelled by Admin") -> dict[str, Any] | None:
    job = db.get_job_by_id(job_id)
    if not job:
        return None
    if job.get("assigned_printer") and job.get("windows_job_id"):
        control_windows_job(job["assigned_printer"], job["windows_job_id"], "cancel")

    return db.update_job_fields(
        job_id,
        {
            "status": JOB_STATUS_CANCELLED,
            "status_note": note,
        },
    )
