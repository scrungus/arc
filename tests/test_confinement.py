import subprocess
import sys
import unittest
from pathlib import Path


class Confinement(unittest.TestCase):
    def test_actual_linux_filter(self):
        src = Path(__file__).resolve().parents[1] / "arc_lab/evaluator.py"
        program = """
import os, runpy, socket, sys
confine=runpy.run_path(sys.argv[1])['confine']
confine()
for attempt in (lambda: open('/etc/hostname'), lambda: socket.socket(), lambda: os.fork()):
    try: attempt()
    except PermissionError: continue
    raise SystemExit('policy did not deny operation')
print('denied file open, socket creation, fork')
"""
        result = subprocess.check_output(
            [sys.executable, "-I", "-c", program, str(src)], text=True, timeout=4
        )
        self.assertIn("denied file open, socket creation, fork", result)
