import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from arc_lab.core import Lab
from arc_lab.local_codex import bounded, run_local

FAKE = """#!/usr/bin/python3
import json,os,sys
if sys.argv[1:]==['login','status']:
    print('Logged in using ChatGPT', file=sys.stderr)
elif '--help' in sys.argv:
    print('--ephemeral --ignore-user-config --ignore-rules --output-schema --json --sandbox --skip-git-repo-check')
    print(SAFETY)
else:
    assert not any(k in os.environ for k in ('OPENAI_API_KEY','GITHUB_TOKEN','KUBECONFIG','SSH_AUTH_SOCK'))
    assert '--no-tools' in sys.argv and 'read-only' in sys.argv and '--output-schema' in sys.argv
    assert len(os.listdir('.'))==1 and os.listdir('.')[0]=='answer.schema.json'
    assert 'choices' in json.load(sys.stdin)
    print(json.dumps({'type':'thread.started','thread_id':'fixture'}))
    print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':json.dumps({'candidate':'index','rationale':'Test preprocessing.'})}}))
    print(json.dumps({'type':'turn.completed','usage':{'input_tokens':2,'output_tokens':3}}))
"""


class Planner(unittest.TestCase):
    def test_local_transport_guards_and_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            l = Lab(tmp)
            self.addCleanup(l.db.close)
            c = l.create(b"# Synthetic", "lookup")
            l.configure(
                c,
                "lookup",
                1,
                "local",
                planner={"model": "fixture", "effort": "low", "seconds": 3},
            )
            l.action(c, "approve", l.verify(c))
            binary = Path(tmp) / "test-cli"
            binary.write_text(FAKE.replace("SAFETY", "'missing'"))
            binary.chmod(stat.S_IRWXU)
            with self.assertRaisesRegex(PermissionError, "no-tools"):
                run_local(l, c, str(binary))
            self.assertEqual(l.report(c)["usage"]["codex_sessions"], 0)
            binary.write_text(FAKE.replace("SAFETY", "'--no-tools'"))
            with patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "test-marker", "KUBECONFIG": "test-marker"},
            ):
                answer = run_local(l, c, str(binary))
            self.assertEqual(l.report(c)["usage"]["codex_known_tokens"], 5)
            self.assertEqual(answer["provider_usage"]["output_tokens"], 3)
            with self.assertRaisesRegex(ValueError, "allowance"):
                run_local(l, c, str(binary))
            self.assertEqual(l.report(c)["usage"]["codex_sessions"], 1)

    def test_real_process_timeout_and_output_cap(self):
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(TimeoutError):
                bounded(
                    [sys.executable, "-c", "import time;time.sleep(2)"], tmp, {}, 0.1
                )
            with self.assertRaisesRegex(ValueError, "output limit"):
                bounded([sys.executable, "-c", "print('x'*70000)"], tmp, {}, 2)
