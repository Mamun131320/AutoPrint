import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import app as app_module
from services import database as db
from services import printer_manager


class PhotoOrderTests(unittest.TestCase):
    def test_photo_request_is_saved_separately_and_completed_manually(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staging_dir = root / "uploads" / "_staging"
            photo_dir = root / "Documents" / "Auto Print" / "Photo Orders"
            staging_dir.mkdir(parents=True)
            image_bytes = io.BytesIO()
            Image.new("RGB", (40, 50), "blue").save(image_bytes, format="JPEG")

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "PHOTO_UPLOADS_DIR", photo_dir),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
            ):
                client = app_module.create_app().test_client()
                customer_page = client.get("/")
                admin_page = client.get("/admin")
                self.assertEqual(customer_page.status_code, 200)
                self.assertIn(b"Auto Print", customer_page.data)
                self.assertEqual(admin_page.status_code, 200)
                self.assertIn(b"Manage Printers", admin_page.data)
                uploaded = client.post(
                    "/api/customer/upload",
                    data={
                        "upload_kind": "photo",
                        "photo_kind": "passport",
                        "files": (io.BytesIO(image_bytes.getvalue()), "portrait.jpg"),
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(uploaded.status_code, 201)
                upload = uploaded.get_json()

                invalid_package = client.post(
                    "/api/customer/submit",
                    json={
                        "upload_token": upload["upload_token"],
                        "color_mode": "color",
                        "print_side": "single",
                        "copies": 3,
                    },
                )
                self.assertEqual(invalid_package.status_code, 400)

                submitted = client.post(
                    "/api/customer/submit",
                    json={
                        "upload_token": upload["upload_token"],
                        "page_range_skipped": True,
                        "color_mode": "color",
                        "print_side": "single",
                        "copies": 4,
                        "total_cost": 1,
                    },
                )
                self.assertEqual(submitted.status_code, 201)
                job = submitted.get_json()["job"]
                stored_file = Path(db.get_job_by_uuid(job["job_uuid"])["file_path"])
                self.assertEqual(job["upload_kind"], "photo")
                self.assertEqual(job["photo_kind"], "passport")
                self.assertEqual(job["copies"], 4)
                self.assertEqual(job["total_cost"], 40)
                self.assertEqual(stored_file.parent, photo_dir)
                self.assertTrue(stored_file.is_file())

                download = client.get(f"/api/admin/jobs/{job['id']}/photo-download")
                self.assertEqual(download.status_code, 200)
                self.assertIn("attachment", download.headers["Content-Disposition"])
                download.close()

                approve = client.post(f"/api/admin/jobs/{job['id']}/approve", json={})
                self.assertEqual(approve.status_code, 400)
                complete = client.post(f"/api/admin/jobs/{job['id']}/photo-complete", json={})
                self.assertEqual(complete.status_code, 200)
                self.assertEqual(complete.get_json()["job"]["status"], "Completed")
                self.assertTrue(stored_file.is_file())
                with db.get_conn() as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM print_logs").fetchone()[0], 0)

    def test_photo_upload_requires_one_supported_image_and_a_category(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)
            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "PHOTO_UPLOADS_DIR", root / "photos"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
            ):
                client = app_module.create_app().test_client()
                missing_category = client.post(
                    "/api/customer/upload",
                    data={
                        "upload_kind": "photo",
                        "files": (io.BytesIO(b"image bytes"), "photo.jpg"),
                    },
                    content_type="multipart/form-data",
                )
                invalid_image = client.post(
                    "/api/customer/upload",
                    data={
                        "upload_kind": "photo",
                        "photo_kind": "stamp",
                        "files": (io.BytesIO(b"not an image"), "not-a-photo.pdf"),
                    },
                    content_type="multipart/form-data",
                )

                self.assertEqual(missing_category.status_code, 400)
                self.assertEqual(invalid_image.status_code, 400)


class ActivePrinterTests(unittest.TestCase):
    def test_only_assigned_online_enabled_unpaused_printers_are_active(self):
        detected = [
            {"name": "Ready BW", "windows_online": True, "windows_status_text": "Ready", "spooler_jobs": 0},
            {"name": "Not Assigned", "windows_online": True, "windows_status_text": "Ready", "spooler_jobs": 0},
            {"name": "Offline Color", "windows_online": False, "windows_status_text": "Offline", "spooler_jobs": 0},
            {"name": "Paused BW", "windows_online": True, "windows_status_text": "Ready", "spooler_jobs": 0},
            {"name": "Disabled Color", "windows_online": True, "windows_status_text": "Ready", "spooler_jobs": 0},
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(db, "DB_PATH", Path(temp_dir) / "test.db"):
                db.init_db()
                db.sync_detected_printers(detected)
                db.update_printer_config("Ready BW", role="bw")
                db.update_printer_config("Offline Color", role="color")
                db.update_printer_config("Paused BW", role="bw", is_paused=True)
                db.update_printer_config("Disabled Color", role="color", is_disabled=True)

                with patch.object(printer_manager, "detect_windows_printers", return_value=detected):
                    printers = printer_manager.get_printers_with_live_status()

        self.assertEqual(
            {printer["name"] for printer in printers if printer["is_active"]},
            {"Ready BW"},
        )

    def test_dashboard_returns_only_active_printers_for_dashboard_and_all_for_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            printers = [
                {"name": "Active", "is_active": True},
                {"name": "Offline", "is_active": False},
            ]
            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=printers),
                patch.object(app_module.background_workers, "start_background_workers"),
                patch.object(
                    app_module.network_utils,
                    "get_shop_network_info",
                    return_value={"local_url": "http://127.0.0.1:5000", "available_ips": [], "active_ip": ""},
                ),
                patch.object(db, "get_today_summary", return_value={}),
                patch.object(db, "list_active_cooldowns", return_value=[]),
                patch.object(db, "list_jobs", return_value=[]),
                patch.object(app_module.excel_logger, "list_report_files", return_value=[]),
            ):
                response = app_module.create_app().test_client().get("/api/admin/dashboard")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual([printer["name"] for printer in payload["printers"]], ["Active"])
        self.assertEqual([printer["name"] for printer in payload["all_printers"]], ["Active", "Offline"])


if __name__ == "__main__":
    unittest.main()
