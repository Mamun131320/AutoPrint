import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz
from PIL import Image

import app as app_module
from services import database as db
from services.file_processor import combine_files_as_pdf, is_allowed_extension


class CombineFilesAsPdfTests(unittest.TestCase):
    def test_word_documents_are_allowed_but_excel_workbooks_are_not(self):
        self.assertTrue(is_allowed_extension("doc"))
        self.assertTrue(is_allowed_extension("DOCX"))
        self.assertFalse(is_allowed_extension("xls"))
        self.assertFalse(is_allowed_extension("xlsx"))

    def test_combines_pdf_jpeg_and_webp_as_pages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_pdf = root / "source.pdf"
            pdf = fitz.open()
            pdf.new_page()
            pdf.save(source_pdf)
            pdf.close()

            jpeg = root / "photo.jpg"
            Image.new("RGB", (20, 20), "red").save(jpeg)
            webp = root / "scan.webp"
            Image.new("RGB", (20, 20), "blue").save(webp)

            output_pdf = root / "combined.pdf"
            page_count = combine_files_as_pdf([source_pdf, jpeg, webp], output_pdf)

            self.assertEqual(page_count, 3)
            with fitz.open(output_pdf) as combined:
                self.assertEqual(combined.page_count, 3)

    def test_customer_upload_stages_multiple_files_as_one_pdf(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_pdf = fitz.open()
            source_pdf.new_page()
            pdf_bytes = source_pdf.tobytes()
            source_pdf.close()

            image_stream = io.BytesIO()
            Image.new("RGB", (20, 20), "green").save(image_stream, format="WEBP")
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)
            upload_dir = root / "customer-documents"

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.dict(db.DEFAULT_SETTINGS, {"upload_directory": str(upload_dir)}),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "UPLOADS_DIR", root / "uploads"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
            ):
                client = app_module.create_app().test_client()
                response = client.post(
                    "/api/customer/upload",
                    data={
                        "files": [
                            (io.BytesIO(pdf_bytes), "pages.pdf"),
                            (io.BytesIO(image_stream.getvalue()), "scan.webp"),
                        ]
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 201)
                result = response.get_json()
                self.assertEqual(result["file_count"], 2)
                self.assertEqual(result["file_ext"], "pdf")
                self.assertEqual(result["total_pages"], 2)
                submitted = client.post(
                    "/api/customer/submit",
                    json={
                        "upload_token": result["upload_token"],
                        "page_range_skipped": True,
                        "color_mode": "bw",
                        "print_side": "single",
                        "copies": 1,
                    },
                )
                self.assertEqual(submitted.status_code, 201)
                self.assertEqual(len(list(upload_dir.iterdir())), 1)

    def test_admin_can_save_windows_startup_preference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.dict(db.DEFAULT_SETTINGS, {"upload_directory": str(root / "uploads")}),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "UPLOADS_DIR", root / "uploads"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
                patch("services.tray_app.set_startup_enabled") as set_startup,
            ):
                client = app_module.create_app().test_client()
                selected_upload_dir = root / "custom uploads"
                old_upload = root / "uploads" / "existing-job.pdf"
                old_upload.write_bytes(b"old job")
                response = client.post(
                    "/api/admin/settings",
                    json={
                        "start_with_windows": True,
                        "upload_directory": str(selected_upload_dir),
                        "auto_delete_enabled": False,
                    },
                )

                self.assertEqual(response.status_code, 200)
                set_startup.assert_called_once_with(True)
                self.assertEqual(db.get_setting("start_with_windows"), "1")
                self.assertEqual(db.get_setting("upload_directory"), str(selected_upload_dir))
                self.assertEqual(db.get_setting("auto_delete_enabled"), "0")
                self.assertTrue(selected_upload_dir.is_dir())

                invalid = client.post(
                    "/api/admin/settings",
                    json={"upload_directory": "relative\\folder"},
                )
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(old_upload.read_bytes(), b"old job")

    def test_admin_upload_folder_picker_returns_selected_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)
            selected = root / "picked"
            selected.mkdir()

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "UPLOADS_DIR", root / "uploads"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
                patch("tkinter.filedialog.askdirectory", return_value=str(selected)),
            ):
                client = app_module.create_app().test_client()
                response = client.post("/api/admin/select-upload-directory")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["directory"], str(selected))

    def test_customer_upload_converts_word_document_and_rejects_excel(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)

            def fake_word_conversion(source, output):
                pdf = fitz.open()
                pdf.new_page()
                pdf.save(output)
                pdf.close()

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "UPLOADS_DIR", root / "uploads"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
                patch.object(app_module.file_processor, "convert_word_to_pdf", side_effect=fake_word_conversion),
            ):
                client = app_module.create_app().test_client()
                response = client.post(
                    "/api/customer/upload",
                    data={"files": (io.BytesIO(b"word document"), "assignment.docx")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.get_json()["file_ext"], "pdf")

                image_bytes = io.BytesIO()
                Image.new("RGB", (20, 20), "green").save(image_bytes, format="JPEG")
                combined = client.post(
                    "/api/customer/upload",
                    data={
                        "files": [
                            (io.BytesIO(b"word document"), "assignment.docx"),
                            (io.BytesIO(image_bytes.getvalue()), "photo.jpg"),
                        ]
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(combined.status_code, 201)
                self.assertEqual(combined.get_json()["file_count"], 2)
                self.assertEqual(combined.get_json()["total_pages"], 2)

                rejected = client.post(
                    "/api/customer/upload",
                    data={"files": (io.BytesIO(b"excel workbook"), "sheet.xlsx")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(rejected.status_code, 400)
                self.assertIn("Excel files are not supported", rejected.get_json()["error"])

    def test_admin_can_upload_and_remove_shop_logo(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            logo_path = root / "shop_logo.png"
            staging_dir = root / "uploads" / "_staging"
            staging_dir.mkdir(parents=True)
            image_bytes = io.BytesIO()
            Image.new("RGB", (20, 20), "blue").save(image_bytes, format="JPEG")

            with (
                patch.object(db, "DB_PATH", root / "test.db"),
                patch.object(app_module, "SHOP_LOGO_PATH", logo_path),
                patch.object(app_module, "DATA_DIR", root),
                patch.object(app_module, "STAGING_DIR", staging_dir),
                patch.object(app_module, "UPLOADS_DIR", root / "uploads"),
                patch.object(app_module.excel_logger, "ensure_today_excel_exists"),
                patch.object(app_module.printer_manager, "get_printers_with_live_status", return_value=[]),
                patch.object(app_module.background_workers, "start_background_workers"),
            ):
                client = app_module.create_app().test_client()
                response = client.post(
                    "/api/admin/shop-logo",
                    data={"logo": (io.BytesIO(image_bytes.getvalue()), "logo.jpg")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 200)
                logo_response = client.get("/shop-logo")
                self.assertEqual(logo_response.mimetype, "image/png")
                logo_response.close()
                self.assertTrue(logo_path.is_file())
                self.assertIn(b"/shop-logo?v=", client.get("/").data)
                self.assertEqual(client.get("/admin").status_code, 200)

                invalid_logo = client.post(
                    "/api/admin/shop-logo",
                    data={"logo": (io.BytesIO(b"not an image"), "logo.png")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(invalid_logo.status_code, 400)
                self.assertTrue(logo_path.is_file())

                removed = client.delete("/api/admin/shop-logo")
                self.assertEqual(removed.status_code, 200)
                self.assertFalse(logo_path.exists())


if __name__ == "__main__":
    unittest.main()
