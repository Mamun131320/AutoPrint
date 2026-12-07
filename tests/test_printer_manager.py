import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services import printer_manager


class PrinterDeviceContextTests(unittest.TestCase):
    def test_create_printer_dc_applies_devmode_with_resetdc(self):
        win32gui = SimpleNamespace(
            CreateDC=Mock(return_value=123),
            ResetDC=Mock(return_value=456),
            DeleteDC=Mock(),
        )
        devmode = object()

        with patch.object(printer_manager, "win32gui", win32gui, create=True):
            handle = printer_manager._create_printer_dc("Test printer", devmode)

        self.assertEqual(handle, 456)
        win32gui.CreateDC.assert_called_once_with("WINSPOOL", "Test printer", None)
        win32gui.ResetDC.assert_called_once_with(123, devmode)
        win32gui.DeleteDC.assert_not_called()

    def test_create_printer_dc_releases_dc_when_devmode_cannot_be_applied(self):
        win32gui = SimpleNamespace(
            CreateDC=Mock(return_value=123),
            ResetDC=Mock(return_value=0),
            DeleteDC=Mock(),
        )

        with patch.object(printer_manager, "win32gui", win32gui, create=True):
            with self.assertRaisesRegex(RuntimeError, "Failed to apply print settings"):
                printer_manager._create_printer_dc("Test printer", object())

        win32gui.DeleteDC.assert_called_once_with(123)

    def test_printer_properties_prompt_rejects_cancelled_dialog(self):
        win32print = SimpleNamespace(DocumentProperties=Mock(return_value=2))
        win32con = SimpleNamespace(
            DM_IN_BUFFER=8,
            DM_OUT_BUFFER=16,
            DM_IN_PROMPT=4,
            IDOK=1,
        )

        with (
            patch.object(printer_manager, "win32print", win32print, create=True),
            patch.object(printer_manager, "win32con", win32con, create=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "the job was not printed"):
                printer_manager._show_printer_properties("Test printer", 123, object())

        self.assertEqual(win32print.DocumentProperties.call_args.args[-1], 28)

    def test_execute_windows_print_resets_printer_dc_with_duplex_devmode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "job.pdf"
            source_path.write_bytes(b"pdf")
            devmode = SimpleNamespace(Fields=0, Copies=1, Duplex=0, Color=0, Orientation=0)
            win32gui = SimpleNamespace(
                CreateDC=Mock(return_value=123),
                ResetDC=Mock(return_value=456),
                DeleteDC=Mock(),
            )
            win32print = SimpleNamespace(
                OpenPrinter=Mock(return_value=1),
                GetPrinter=Mock(return_value={"pPortName": "PORT", "pDevMode": devmode}),
                ClosePrinter=Mock(),
                DocumentProperties=Mock(return_value=1),
                DeviceCapabilities=Mock(return_value=1),
            )
            win32con = SimpleNamespace(
                DM_COPIES=1,
                DM_DUPLEX=2,
                DM_COLOR=4,
                DM_ORIENTATION=8,
                DMDUP_SIMPLEX=1,
                DMDUP_VERTICAL=2,
                DMCOLOR_MONOCHROME=1,
                DMCOLOR_COLOR=2,
                DMORIENT_LANDSCAPE=2,
                DMORIENT_PORTRAIT=1,
                DM_IN_BUFFER=8,
                DM_OUT_BUFFER=16,
                DM_IN_PROMPT=4,
                IDOK=1,
                LOGPIXELSX=88,
            )
            hdc = Mock()
            hdc.StartDoc.return_value = 99
            hdc.GetDeviceCaps.return_value = 300

            with (
                patch.object(printer_manager, "WIN32_AVAILABLE", True),
                patch.object(printer_manager, "win32gui", win32gui, create=True),
                patch.object(printer_manager, "win32print", win32print, create=True),
                patch.object(printer_manager, "win32con", win32con, create=True),
                patch.object(
                    printer_manager,
                    "win32ui",
                    SimpleNamespace(CreateDCFromHandle=Mock(return_value=hdc)),
                    create=True,
                ),
                patch.object(printer_manager.db, "get_job_by_id", return_value={"status": "Printing"}),
                patch.object(printer_manager.db, "update_job_fields"),
                patch.object(printer_manager, "_detect_preferred_orientation", return_value=1),
                patch.object(printer_manager.file_processor, "render_pdf_page_pil", return_value=Mock()),
                patch.object(printer_manager, "_draw_pil_image_to_page"),
            ):
                job_id = printer_manager._execute_windows_print(
                    {
                        "id": 1,
                        "file_path": str(source_path),
                        "edited_file_path": None,
                        "copies": 1,
                        "print_side": "double",
                        "color_mode": "bw",
                        "selected_pages": [1],
                        "token_number": 101,
                        "original_filename": "job.pdf",
                        "file_type": "pdf",
                    },
                    "Test printer",
                )

        self.assertEqual(job_id, 99)
        self.assertEqual(devmode.Duplex, win32con.DMDUP_VERTICAL)
        win32print.DocumentProperties.assert_called_once_with(
            0,
            1,
            "Test printer",
            devmode,
            devmode,
            win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER | win32con.DM_IN_PROMPT,
        )
        win32gui.CreateDC.assert_called_once_with("WINSPOOL", "Test printer", None)
        win32gui.ResetDC.assert_called_once_with(123, devmode)


if __name__ == "__main__":
    unittest.main()
