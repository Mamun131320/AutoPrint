"""Background daemon workers: 1-hour file auto-deletion and Windows spooler monitor."""

from __future__ import annotations

import logging
import threading
import time

from config import JOB_STATUS_PAUSED, JOB_STATUS_PRINTING
from services import database as db
from services import excel_logger, file_processor, printer_manager

logger = logging.getLogger("city_computer.workers")

_WORKERS_STARTED = False
_WORKERS_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()


def run_auto_cleanup_pass() -> dict[str, int]:
    """Delete expired job files when enabled, and always expire abandoned staging uploads."""
    try:
        minutes = int(float(db.get_setting("auto_delete_minutes", "60") or 60))
    except ValueError:
        minutes = 60

    deleted_jobs = 0
    if db.get_setting("auto_delete_enabled", "1") == "1":
        for job in db.list_jobs_pending_auto_delete(minutes):
            file_processor.remove_file_safely(job.get("file_path"))
            file_processor.remove_file_safely(job.get("edited_file_path"))
            db.mark_job_file_auto_deleted(job["id"])
            deleted_jobs += 1

    deleted_staging = 0
    for st in db.list_expired_staging_uploads(max_age_minutes=30):
        file_processor.remove_file_safely(st.get("file_path"))
        db.delete_staging_upload(st["upload_token"])
        deleted_staging += 1

    synced_excel = excel_logger.sync_pending_excel_logs()
    return {
        "deleted_jobs": deleted_jobs,
        "deleted_staging": deleted_staging,
        "synced_excel": synced_excel,
    }


def run_spooler_sync_pass() -> None:
    """Sync active Printing/Paused jobs against live Windows Print Spooler status."""
    jobs = db.list_jobs_for_spooler_check()
    for job in jobs:
        printer_name = job.get("assigned_printer")
        win_job_id = job.get("windows_job_id")
        if not printer_name or not win_job_id:
            continue

        state = printer_manager.get_windows_spooler_job_state(printer_name, win_job_id)
        if job["status"] == JOB_STATUS_PRINTING:
            if state == "done":
                printer_manager.finalize_job_completed(job["id"])
            elif state == "paused":
                db.update_job_fields(
                    job["id"],
                    {
                        "pre_pause_status": JOB_STATUS_PRINTING,
                        "status": JOB_STATUS_PAUSED,
                        "status_note": f"Paused in Windows queue ({printer_name})",
                    },
                )
            elif state == "error":
                db.update_job_fields(
                    job["id"],
                    {"status_note": f"Printer attention needed on {printer_name}"},
                )
        elif job["status"] == JOB_STATUS_PAUSED:
            if state == "printing":
                db.update_job_fields(
                    job["id"],
                    {
                        "status": JOB_STATUS_PRINTING,
                        "pre_pause_status": None,
                        "status_note": f"Printing on {printer_name}",
                    },
                )


def _cleanup_loop() -> None:
    while not _STOP_EVENT.is_set():
        try:
            run_auto_cleanup_pass()
        except Exception as exc:
            logger.warning("Cleanup worker error: %s", exc)
        _STOP_EVENT.wait(20.0)


def _spooler_loop() -> None:
    while not _STOP_EVENT.is_set():
        try:
            run_spooler_sync_pass()
        except Exception as exc:
            logger.warning("Spooler monitor error: %s", exc)
        _STOP_EVENT.wait(3.0)


def start_background_workers() -> None:
    """Start cleanup and spooler monitor daemon threads once."""
    global _WORKERS_STARTED
    with _WORKERS_LOCK:
        if _WORKERS_STARTED:
            return
        _WORKERS_STARTED = True
        threading.Thread(target=_cleanup_loop, daemon=True, name="cc-cleanup-worker").start()
        threading.Thread(target=_spooler_loop, daemon=True, name="cc-spooler-worker").start()
