import unittest
from unittest.mock import patch

from services import background_workers


class AutoDeleteTests(unittest.TestCase):
    def test_disabling_auto_delete_keeps_job_files_but_cleans_staging_uploads(self):
        with (
            patch.object(background_workers.db, "get_setting", side_effect=lambda key, default="": {
                "auto_delete_minutes": "60",
                "auto_delete_enabled": "0",
            }.get(key, default)),
            patch.object(background_workers.db, "list_jobs_pending_auto_delete") as list_jobs,
            patch.object(
                background_workers.db,
                "list_expired_staging_uploads",
                return_value=[{"upload_token": "old-token", "file_path": "staging.tmp"}],
            ),
            patch.object(background_workers.db, "delete_staging_upload") as delete_staging,
            patch.object(background_workers.file_processor, "remove_file_safely") as remove_file,
            patch.object(background_workers.excel_logger, "sync_pending_excel_logs", return_value=0),
        ):
            result = background_workers.run_auto_cleanup_pass()

        list_jobs.assert_not_called()
        delete_staging.assert_called_once_with("old-token")
        remove_file.assert_called_once_with("staging.tmp")
        self.assertEqual(result["deleted_jobs"], 0)
        self.assertEqual(result["deleted_staging"], 1)


if __name__ == "__main__":
    unittest.main()
