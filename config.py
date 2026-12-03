"""Central configuration for the Auto Print Wi-Fi print queue app."""

import os
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "City Computer"
else:
    DATA_DIR = BASE_DIR
DB_PATH = DATA_DIR / "city_computer.db"
UPLOADS_DIR = Path.home() / "Documents" / "City Computer" / "Uploads"
PHOTO_UPLOADS_DIR = Path.home() / "Documents" / "Auto Print" / "Photo Orders"
STAGING_DIR = DATA_DIR / "uploads" / "_staging"
REPORTS_DIR = DATA_DIR / "reports"

if getattr(sys, "frozen", False):
    legacy_dir = Path(getattr(sys, "_MEIPASS", BASE_DIR))
    legacy_db = legacy_dir / "city_computer.db"
    if legacy_db.is_file() and not DB_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_db, DB_PATH)
        legacy_wal = Path(str(legacy_db) + "-wal")
        if legacy_wal.is_file():
            shutil.copy2(legacy_wal, Path(str(DB_PATH) + "-wal"))
    for folder_name in ("uploads", "reports"):
        legacy_folder = legacy_dir / folder_name
        data_folder = DATA_DIR / folder_name
        if legacy_folder.is_dir() and not data_folder.exists():
            shutil.copytree(legacy_folder, data_folder)

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
PHOTO_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
STAGING_DIR.mkdir(parents=True, exist_ok=True)
REPORTS_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_PDF_EXTENSIONS = {"pdf"}
ALLOWED_WORD_EXTENSIONS = {"doc", "docx"}
ALLOWED_EXTENSIONS = ALLOWED_IMAGE_EXTENSIONS | ALLOWED_PDF_EXTENSIONS | ALLOWED_WORD_EXTENSIONS
PHOTO_COPY_PRICES = {2: 30.0, 4: 40.0}

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 5000

DEFAULT_SETTINGS = {
    "shop_name": "City Computer",
    "color_rate": "5",
    "bw_rate": "2",
    "cooldown_seconds": "180",
    "auto_delete_minutes": "60",
    "auto_delete_enabled": "1",
    "upload_directory": str(UPLOADS_DIR),
    "preferred_ip": "",
    "allow_remote_admin": "0",
    "admin_pin": "",
    "start_with_windows": "0",
    "next_token_number": "101",
    "printer_round_robin_bw": "",
    "printer_round_robin_color": "",
}

# Canonical job and file statuses
JOB_STATUS_WAITING = "Waiting for Approval"
JOB_STATUS_APPROVED = "Approved"
JOB_STATUS_PRINTING = "Printing"
JOB_STATUS_PAUSED = "Paused"
JOB_STATUS_COMPLETED = "Completed"
JOB_STATUS_CANCELLED = "Cancelled"
JOB_STATUS_REJECTED = "Rejected"
JOB_STATUS_AUTO_DELETED = "Auto-Deleted"

FILE_STATUS_AVAILABLE = "Available"
FILE_STATUS_DELETED = "Deleted"
FILE_STATUS_AUTO_DELETED = "Auto-Deleted"
