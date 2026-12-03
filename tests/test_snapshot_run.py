import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from arc_lab import inference, launcher, snapshot_run, token_usage
from arc_lab.bounded_loop import digest
from arc_lab.codex_inference import SnapshotCodex
from arc_lab.role_profiles import selection


class InterruptedSnapshot(unittest.TestCase):
    def test_receipt_and_artifact_lifetimes(self):
        events = [dict(type="thread.started", thread_id="synthetic"),
                  dict(type="turn.started"),
                  dict(type="turn.completed", usage=dict(input_tokens=5, output_tokens=3))]
        for mode in ("ok", "cleanup_failed", "after_exit", "timeout_after_exit", "timeout_before_exit"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                wrapper = home / "wrapper"
                wrapper.write_text("""#!/bin/sh
set -eu
if [ "$1" = snapshot-clean ]; then echo clean >> "$HOME/clean"; test "$MODE" != cleanup_failed; exit; fi
cat >/dev/null
p="$HOME/.local/state/arc-snapshot-v1/$3"
echo launched >> "$HOME/calls"
if [ "$MODE" = timeout_before_exit ]; then sleep 8; fi
cp "$HOME/receipt" "$p/exit.json"
case "$MODE" in ok|cleanup_failed) echo after > "$p/artifact";; timeout_after_exit) sleep 8;; after_exit) kill -KILL $$;; esac
""")
                wrapper.chmod(0o700)
                output = home / "events"
                output.write_text("\n".join(map(json.dumps, events)))
                snapshot_run.record_exit(home, output, 0)
                (home / "exit.json").rename(home / "receipt")
                db = sqlite3.connect(":memory:")
                token_usage.campaign_scope(db, 100)
                op = str(uuid4())
                profile = dict(selection("worker"), backend="codex-snapshot")
                token_usage.reserve(db, op, 100, profile=profile)
                packet = dict(path="src/main.rs", source="before\n", base_sha256=digest(b"before\n"),
                    instructions="Return JSON with path,base_sha256,source (complete replacement for src/main.rs). Task.")
                from dataclasses import replace
                req = replace(inference.request_for(packet, profile, op), timeout_seconds=1)
                def account(r):
                    token_usage.observe(db, op, r.get("thread"), r.get("usage"))
                account.launch_phase = lambda name, code: launcher.phase(db, op, name, code)
                with patch.dict(os.environ, {"HOME":tmp,"MODE":mode}), patch.object(launcher, "WRAPPER", wrapper):
                    def run(): return inference.invoke(SnapshotCodex(), req, account, profile)
                    if mode == "ok":
                        self.assertEqual(run()[0]["source"], "after\n")
                    else:
                        with self.assertRaises(inference.Failure) as error: run()
                        if mode == "cleanup_failed":
                            self.assertEqual(error.exception.kind,"snapshot_cleanup_or_exit")
                        elif mode != "timeout_before_exit":
                            self.assertEqual(error.exception.subtype,"artifact_lost")
                    with self.assertRaises(FileExistsError): run()
                self.assertEqual((home/"calls").read_text(),"launched\n")
                self.assertEqual((home/"clean").read_text(),"clean\n")
                self.assertEqual(token_usage.summary(db)["known_tokens"],0 if mode == "timeout_before_exit" else 8)
                self.assertEqual(token_usage.summary(db)["unknown_attempts"],int(mode == "timeout_before_exit"))
