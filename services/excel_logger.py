"""Daily persistent Excel (.xlsx) print logging for City Computer."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from config import REPORTS_DIR
from services import database as db

_EXCEL_LOCK = threading.Lock()

HEADERS = [
    "Print Date & Timestamp",
    "Token ID",
    "File Name",
    "Color Sheets Printed",
    "Black & White Sheets Printed",
    "Copies",
    "Print Side",
    "Total Income (BDT)",
    "Printer Used",
]

COLUMN_WIDTHS = [24, 12, 36, 22, 26, 10, 16, 20, 30]


def get_daily_excel_path(date_str: str | None = None) -> Path:
    """Return path like reports/2026-12-01_City_Computer_Print_Log.xlsx."""
    day = date_str or datetime.now().strftime("%Y-%m-%d")
    return REPORTS_DIR / f"{day}_City_Computer_Print_Log.xlsx"


def _init_workbook(path: Path) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Print Log"

    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    thin_side = Side(style="thin", color="CBD5E1")
    header_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(HEADERS)
    for col_idx, width in enumerate(COLUMN_WIDTHS, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = header_border
        cell.alignment = Alignment(horizontal="center" if col_idx != 3 else "left", vertical="center")
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}1"
    wb.save(str(path))
    return wb


def _append_row_to_excel(
    excel_path: Path,
    row_values: list[Any],
) -> None:
    """Thread-safe append of one formatted job row into daily .xlsx."""
    thin_side = Side(style="thin", color="E2E8F0")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    data_font = Font(name="Calibri", size=11)

    with _EXCEL_LOCK:
        for attempt in range(4):
            try:
                if excel_path.is_file():
                    wb = load_workbook(str(excel_path))
                    ws = wb["Print Log"] if "Print Log" in wb.sheetnames else wb.active
                else:
                    wb = _init_workbook(excel_path)
                    ws = wb["Print Log"]

                ws.append(row_values)
                row_idx = ws.max_row
                ws.row_dimensions[row_idx].height = 20

                for col_idx in range(1, len(HEADERS) + 1):
                    cell = ws.cell(row=row_idx, column=col_idx)
                    cell.font = data_font
                    cell.border = cell_border
                    if col_idx in (4, 5, 6):
                        cell.number_format = "#,##0"
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    elif col_idx == 8:
                        cell.number_format = "#,##0.00"
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    elif col_idx in (1, 2, 7):
                        cell.alignment = Alignment(horizontal="center", vertical="center")
                    else:
                        cell.alignment = Alignment(horizontal="left", vertical="center")

                # Update auto-filter range cleanly
                ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{row_idx}"
                wb.save(str(excel_path))
                return
            except PermissionError:
                if attempt < 3:
                    time.sleep(0.25)
                else:
                    raise


def record_job_permanently(job: dict[str, Any]) -> bool:
    """
    Record a completed/printed job permanently in SQLite print_logs AND
    in today's daily persistent Excel report. Idempotent via job['excel_logged'].
    """
    fresh = db.get_job_by_id(job["id"])
    if not fresh:
        return False
    if int(fresh.get("excel_logged") or 0) == 1:
        return False

    printed_at = fresh.get("printed_at") or db.now_iso()
    print_date = printed_at[:10]
    token_id = f"#{fresh['token_number']}"
    file_name = fresh["original_filename"]
    total_sheets = int(fresh["total_sheets"])
    color_sheets = total_sheets if fresh["color_mode"] == "color" else 0
    bw_sheets = total_sheets if fresh["color_mode"] == "bw" else 0
    copies = int(fresh["copies"])
    print_side_label = "Double-Sided" if fresh["print_side"] == "double" else "Single-Sided"
    total_income = round(float(fresh["total_cost"]), 2)
    printer_used = fresh.get("assigned_printer") or fresh.get("override_printer") or "Unknown Printer"

    db.insert_print_log(
        job_id=fresh["id"],
        print_date=print_date,
        printed_at=printed_at,
        token_id=token_id,
        file_name=file_name,
        color_sheets=color_sheets,
        bw_sheets=bw_sheets,
        copies=copies,
        print_side_label=print_side_label,
        total_income=total_income,
        printer_used=printer_used,
    )

    excel_path = get_daily_excel_path(print_date)
    row_values = [
        printed_at,
        token_id,
        file_name,
        color_sheets,
        bw_sheets,
        copies,
        print_side_label,
        total_income,
        printer_used,
    ]
    try:
        _append_row_to_excel(excel_path, row_values)
        db.update_job_fields(fresh["id"], {"excel_logged": 1})
        return True
    except PermissionError:
        # File might temporarily be open in Microsoft Excel; background worker can retry!
        return False


def sync_pending_excel_logs() -> int:
    """Retry appending any completed jobs that failed to write because Excel had the file locked."""
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'Completed' AND excel_logged = 0"
        ).fetchall()
    synced = 0
    for row in rows:
        job = db.get_job_by_id(row["id"])
        if job and record_job_permanently(job):
            synced += 1
    return synced


def ensure_today_excel_exists() -> Path:
    """Ensure today's Excel log file exists so Admin can download/inspect anytime."""
    path = get_daily_excel_path()
    with _EXCEL_LOCK:
        if not path.is_file():
            _init_workbook(path)
    return path


def list_report_files() -> list[dict[str, Any]]:
    """Return all daily Excel files in reports/ sorted newest first."""
    reports = []
    for p in sorted(REPORTS_DIR.glob("*_City_Computer_Print_Log.xlsx"), reverse=True):
        stat = p.stat()
        reports.append(
            {
                "filename": p.name,
                "date": p.name.split("_City_Computer_Print_Log.xlsx")[0],
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return reports
