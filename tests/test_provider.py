import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from arc_lab.cli import main


class ProviderPreflight(unittest.TestCase):
    def test_failure_blocks_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("sys.argv", ["arc", "--home", tmp, "planner-preflight", "--provider"]), patch(
                "subprocess.run", return_value=subprocess.CompletedProcess([], 1)
            ) as invoke, self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            argv = invoke.call_args.args[0]
            self.assertEqual([Path(v).name for v in argv], ["preflight"])

    def test_unknown_runner_mode_exits_before_setup(self):
        path = Path(__file__).resolve().parents[1] / "runner/preflight"
        result = subprocess.run([path, "exec"], env={"PATH": os.defpath}, check=False)
        self.assertEqual(result.returncode, 2)
