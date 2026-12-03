import io
import json
import unittest
from arc_lab.snapshot_diagnostics import filter_errors, summarize


class ToolObservations(unittest.TestCase):
    def test_no_event_and_early_rejection(self):
        self.assertEqual(summarize([], 0)["counts"], {})
        self.assertIsNone(summarize([], None)["patch_verification_error_lines"])
        log = b"2026-01-01T00:00:00Z ERROR codex_core::tools::router: error=apply_patch verification failed: "
        self.assertEqual(filter_errors(io.BytesIO(log + b"private"*2000 + b"\n")), 1)
        self.assertEqual(filter_errors(io.BytesIO(b"message: " + log)), 0)

    def test_outcomes_without_provider_content(self):
        def event(status, path):
            return {"type":"item.completed", "item":{"type":"file_change", "status":status,
                    "changes":[{"path":path, "payload":"private-secret"}]}}
        summary=summarize([event("completed", "/work/snapshot/src/main.rs"),
                           event("completed","snapshot/src/private-name.rs"),
                           event("failed", "/private-path"), event("failed","../private"),
                           {"type":"item.completed","item":{"type":"agent_message","text":"private"}}], 1)
        self.assertEqual(summary["counts"], dict(file_change_completed=2, completed_target=1,
            completed_other_snapshot_path=1, file_change_failed=2, failed_outside_snapshot=1,
            failed_unknown=1))
        self.assertNotIn("private",json.dumps(summary))
