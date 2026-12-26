import json
import os
import socket
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import test_live_controller
from arc_lab.controller import device, chat_context, chat_session, session, transfer


def answer(text="Next experiment: measure 100 repeated lookups"):
    return dict(
        state="finished",
        thread=str(uuid.uuid4()),
        turn=str(uuid.uuid4()),
        text=text,
        usage=dict(input_tokens=2, output_tokens=1),
    )


class Transport(unittest.TestCase):

    def test_classified_startup_failure_and_uncertain_dispatch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", root / "login"))
        self.enterContext(
            patch.object(
                chat_session, "_grant", return_value={"chatgptAccountId": "test"}
            )
        )
        for failure, category in [
            (chat_session.RenewalRequired("private"), "login"),
            (RuntimeError("private"), "startup"),
            (None, None),
        ]:
            with self.subTest(category=category):
                a, b = socket.socketpair()
                a.settimeout(3)
                packet = dict(
                    thread=str(uuid.uuid4()),
                    request=str(uuid.uuid4()),
                    message="hi",
                    allowance=10,
                )
                with (
                    a,
                    b,
                    patch.object(
                        chat_session.Conversation, "_start", side_effect=failure
                    ),
                    patch.object(
                        chat_session.Conversation,
                        "_reply",
                        side_effect=RuntimeError("private"),
                    ) as turn,
                ):
                    worker = threading.Thread(
                        target=chat_session.exchange, args=(b,), daemon=True
                    )
                    worker.start()
                    transfer.send(a, session.encode(packet))
                    reply = device.receive(a)
                    worker.join(2)
                    self.assertNotIn("private", str(reply))
                    self.assertEqual(turn.call_count, int(category is None))
                    self.assertEqual(
                        reply,
                        dict(
                            request=packet["request"],
                            **(
                                {"failure": category}
                                if category
                                else {"unresolved": True, "reason": None}
                            ),
                        ),
                    )

    def test_stream_reconnect_and_no_retry(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", root / "login"))

        def request():
            a, b = socket.socketpair()
            self.addCleanup(a.close)
            self.addCleanup(b.close)
            a.settimeout(5)
            worker = threading.Thread(
                target=chat_session.exchange, args=(b,), daemon=True
            )
            worker.start()
            return a, worker

        def run(client, prompt):
            client.delta("ok")
            client.delta("more")
            return answer()

        with (
            patch.object(
                chat_session,
                "_grant",
                return_value=dict(chatgptAccountId="account", accessToken="dummy"),
            ),
            patch.object(chat_session.Conversation, "_start"),
            patch.object(chat_session.Conversation, "_reply", run),
        ):
            channel, worker = request()
            packet = dict(
                thread=str(uuid.uuid4()),
                request=str(uuid.uuid4()),
                message="test",
                allowance=10,
            )
            transfer.send(channel, session.encode(packet))
            self.assertEqual(device.receive(channel)["delta"], "ok")
            self.assertEqual(device.receive(channel)["delta"], "more")
            response = transfer.receive(channel)
            transfer.send(channel, session.encode(dict(close=True)))
            worker.join(5)
            self.assertFalse(worker.is_alive())
        channel, worker = request()
        transfer.send(channel, session.encode(dict(packet, recover=True)))
        self.assertEqual(response, transfer.receive(channel))
        transfer.send(channel, session.encode(dict(close=True)))
        worker.join(5)

    def test_only_cold_start_is_retried(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with (
            patch.object(session, "PROFILE", root / "login"),
            patch.object(
                chat_session, "_grant", return_value=dict(chatgptAccountId="test")
            ),
            chat_session.Conversation(str(uuid.uuid4())) as client,
            patch.object(
                client, "_start", side_effect=[OSError("transient"), None]
            ) as start,
            patch.object(client, "_reply", return_value=answer()) as turn,
        ):
            request = str(uuid.uuid4())
            result = client.reply(request, "question", allowance=10)
            self.assertEqual(client.reply(request, "question", allowance=10), result)
            self.assertEqual(start.call_count, 2)
            turn.assert_called_once_with("question")

    def test_interrupt_handshake(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", root / "login"))

        def run(client, prompt):
            client.monitor.sent -= 3
            client.monitor("turn", "turn/started")
            return dict(answer(), state="failed")

        with patch.object(
            chat_session,
            "_grant",
            return_value=dict(chatgptAccountId="account", accessToken="dummy"),
        ), patch.object(chat_session.Conversation, "_start"), patch.object(
            chat_session.Conversation, "_reply", run
        ), patch.object(
            chat_session.Conversation, "_send"
        ) as interrupt:
            a, b = socket.socketpair()
            with a, b:
                a.settimeout(5)
                worker = threading.Thread(
                    target=chat_session.exchange, args=(b,), daemon=True
                )
                worker.start()
                key = str(uuid.uuid4())
                transfer.send(
                    a,
                    session.encode(
                        dict(
                            thread=str(uuid.uuid4()),
                            request=key,
                            message="test",
                            allowance=100,
                        )
                    ),
                )
                self.assertTrue(device.receive(a)["active"])
                transfer.send(a, session.encode(dict(request=key, stop="cancelled")))
                response = device.receive(a)
                self.assertEqual(response["reason"], "cancelled")
                self.assertEqual(response["result"]["usage"]["input_tokens"], 2)
                worker.join(5)
                self.assertEqual(
                    interrupt.call_args.args[0]["method"], "turn/interrupt"
                )

    def test_excerpts_bound_and_filter(self):
        class Repo:
            def git(self, cmd, *args):
                if cmd == "ls-tree":
                    return b"100644 blob aa\tREADME.md\x00100644 blob bb\tbench/run.py\x00120644 blob cc\tlink.py\x00100644 blob dd\tprotected/test.py\x00100644 blob ee\t.env\x00"
                return {"aa": b"lookup includes setup", "bb": b"def lookup(): pass"}[
                    args[1]
                ]

        items = chat_context.tools.inventory(Repo(), "a" * 40)
        self.assertEqual(set(items), {"README.md", "bench/run.py"})


@unittest.skipUnless(
    os.getenv("ARC_TEST_POSTGRES") == "1", "disposable Postgres required"
)
class Ledger(unittest.TestCase):
    initial_budget = 10
    connection = test_live_controller.Research.connection
    change = test_live_controller.Research.change
    work = test_live_controller.Research.work

    def setUp(self):
        from arc_lab.controller import chat, chat_runtime

        from arc_lab.controller import chat_events

        self.enterContext(patch.object(chat_events, "connect", self.connection))
        self.chat, self.runtime_module = chat, chat_runtime
        test_live_controller.Research.setUp(self)
        self.enterContext(patch.dict(os.environ, ARC_ROUTED="1", ARC_GIT_STACK="owner"))
        self.send = dict(
            verb="send",
            campaign="demo",
            kind="question",
            body="How is the latest run going?",
            request=str(uuid.uuid4()),
        )

    def test_old_generic_error_does_not_authorize_retry(self):
        self.chat.command(self.db, self.send)
        original = "Chat could not start. Check the Codex connection."
        self.runtime_module.finish(self.db, self.send["request"], error=original)
        data = self.chat.command(self.db, dict(verb="read", campaign="demo"))
        message = data["messages"][0]
        self.assertIsNone(message["failure"])
        self.assertIn("cause is unknown", message["answer"])
        self.assertEqual(
            self.db.execute("SELECT answer FROM arc_message").fetchone()["answer"],
            original,
        )

    def test_start_failure_is_durable_and_uncertain_delivery_keeps_hold(self):
        rt = self.runtime_module
        key = self.send["request"]
        self.chat.command(self.db, self.send)
        rt.claim(self.db)
        m = self.db.execute(
            "UPDATE arc_message SET state='running' RETURNING *"
        ).fetchone()
        with (
            patch.object(
                device, "receive", return_value=dict(request=key, failure="busy")
            ),
            patch.object(rt, "finish"),
        ):
            self.assertFalse(rt.receive_turn(self.db, None, m, Mock()))
        rt.finish(self.db, key)
        rt.finish(self.db, key)
        row = self.db.execute(
            "SELECT state,reserved,failure,answer FROM arc_message"
        ).fetchone()
        self.assertEqual(
            (row["state"], row["failure"], row["reserved"]), ("failed", "busy", 0)
        )
        self.assertNotIn("Codex connection", row["answer"])
        key = str(uuid.uuid4())
        self.chat.command(self.db, dict(self.send, request=key))
        rt.claim(self.db)
        m = self.db.execute(
            "UPDATE arc_message SET state='running' WHERE state='starting' RETURNING *"
        ).fetchone()
        with patch.object(
            device, "receive", return_value=dict(request=key, result=None)
        ):
            rt.receive_turn(self.db, None, m, Mock())
        self.assertEqual(
            self.db.execute(
                "SELECT state,reserved FROM arc_message WHERE request=%s", (key,)
            ).fetchone(),
            dict(state="unknown", reserved=self.initial_budget),
        )

    def test_retry_and_existing_discovery(self):
        from arc_lab.controller import control, knowledge_import, repository

        self.assertTrue(self.chat.retry("Please try again!"))
        self.change("pause", revision=2)
        self.db.execute(
            """UPDATE arc_campaign SET package=%s,github_project=jsonb_build_object('id','123','repository',repository,'head',%s::text)""",
            (self.tip, self.tip),
        )
        os.environ["TEST_GRANTS"] = "{}"
        request = dict(
            action="discover", name="demo", revision=3, request=str(uuid.uuid4())
        )
        result = control.change(self.db, request, "test")
        self.assertEqual(result["discovery_status"], "pending")
        row = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        with patch.object(
            repository,
            "open_repository",
            lambda name, repo, project: self.jobs.live.repository(name, repo),
        ):
            receipt = knowledge_import.discover(self.db, row)
        self.assertEqual(receipt["scope"]["files"], 1)
        self.assertEqual(receipt["scope"]["commits"], 1)
        self.assertEqual(len(receipt["claims"]), 3)
        self.assertEqual(
            self.db.execute(
                "SELECT desired,spent,discovery_status FROM arc_campaign"
            ).fetchone(),
            dict(desired="paused", spent=0, discovery_status="complete"),
        )
        self.assertEqual(control.change(self.db, request, "test"), result)
        with self.assertRaises(ValueError):
            control.change(
                self.db, dict(request, revision=3, request=str(uuid.uuid4())), "test"
            )

    def test_upgrade_repeated_with_unresolved_reply(self):
        from arc_lab.controller import storage

        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=100000)
        for audience in ("owner", "u" + "1" * 19):
            for upgrade in (False, True):
                with self.subTest(audience=audience, upgrade=upgrade), patch.dict(
                    os.environ, ARC_GIT_STACK=audience
                ), self.db.transaction(force_rollback=True):
                    self.chat.command(self.db, self.send)
                    self.db.execute(
                        "UPDATE arc_message SET state='unknown',answer='Prior evidence'"
                    )
                    if upgrade:
                        self.db.execute("DROP INDEX arc_chat_active")
                        self.db.execute(
                            "CREATE UNIQUE INDEX arc_chat_dispatch ON arc_message((true)) WHERE state IN ('starting','running','unknown')"
                        )
                        self.db.execute(
                            "ALTER TABLE arc_message DROP COLUMN observed_tokens,DROP COLUMN progress_at,DROP COLUMN stop_reason"
                        )
                        # Recreate the pre-ledger deployment used by this upgrade fixture.
                        self.db.execute(
                            "DROP TABLE arc_schema_migration; ALTER TABLE arc_message DROP COLUMN receipt_checked_at, DROP COLUMN unverified_delivery, DROP COLUMN failure"
                        )
                        storage.migrate(self.db)
                        storage.migrate(self.db)
                    msg = dict(self.send, request=str(uuid.uuid4()))
                    self.chat.command(self.db, msg)
                    self.runtime_module.claim(self.db)
                    self.db.execute(
                        "UPDATE arc_message SET state='running' WHERE state='starting'"
                    )
                    self.runtime_module.finish(self.db, msg["request"], answer())
                    self.assertEqual(
                        self.db.execute(
                            "SELECT desired,spent,chat_reserved FROM arc_campaign"
                        ).fetchone(),
                        dict(desired="paused", spent=3, chat_reserved=32768),
                    )
                    self.assertEqual(
                        self.db.execute(
                            "SELECT answer FROM arc_message WHERE state='unknown'"
                        ).fetchone()["answer"],
                        "Prior evidence",
                    )
                    self.db.execute(
                        "UPDATE arc_campaign SET budget=spent+chat_reserved"
                    )
                    with self.assertRaisesRegex(ValueError, "No unreserved"):
                        self.chat.command(self.db, dict(msg, request=str(uuid.uuid4())))

    def test_idle_recovery_uses_only_receipt_lookup(self):
        rt = self.runtime_module
        key = self.send["request"]
        thread = self.chat.command(self.db, self.send)["thread"]
        self.db.execute("UPDATE arc_message SET state='running'")
        rt.unresolved(self.db, key, partial="Partial reply")
        driver = Mock()
        service = rt.Service("fixture", driver)
        channel = Mock()
        driver.transport.side_effect = lambda body, role, cancel, run: run(channel, [])
        receipt = answer()
        with (
            patch.object(rt, "job", return_value={}),
            patch.object(
                device,
                "receive",
                side_effect=[
                    ["chat-v1"],
                    dict(request=key, unresolved=True),
                    ["chat-v1"],
                    dict(request=key, result=receipt),
                ],
            ),
            patch.object(transfer, "send") as sent,
        ):
            self.assertTrue(service.check_receipt(self.db))
            self.assertFalse(service.check_receipt(self.db))
            self.assertEqual(
                self.db.execute("SELECT chat_reserved FROM arc_campaign").fetchone()[
                    "chat_reserved"
                ],
                10,
            )
            self.chat.command(self.db, dict(self.send, verb="check_receipt"))
            self.assertTrue(
                rt.Service("fixture", driver).check_receipt(self.connection())
            )
            self.assertEqual(sent.call_count, 4)
            for call in sent.call_args_list[::2]:
                self.assertEqual(
                    json.loads(call.args[1]),
                    dict(request=key, thread=str(thread), recover=True),
                )
        rt.deliver(self.db, key, receipt, None, "")
        self.assertEqual(
            self.db.execute(
                "SELECT state,answer,stop_reason FROM arc_message"
            ).fetchone(),
            dict(state="answered", answer=receipt["text"], stop_reason=None),
        )
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=3, chat_reserved=0),
        )

    def test_staged_null_delivery_does_not_block_future_chat(self):
        rt = self.runtime_module
        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=100000)
        key = self.send["request"]
        self.chat.command(self.db, self.send)
        self.db.execute("UPDATE arc_message SET state='running'")
        rt.deliver(self.db, key, None, None, "Partial")
        rt.finish(self.db, key)
        self.assertEqual(
            self.db.execute(
                "SELECT state,reserved,delivery,unverified_delivery,answer FROM arc_message"
            ).fetchone(),
            dict(
                state="unknown",
                reserved=32768,
                delivery=None,
                unverified_delivery={"result": None},
                answer="Partial",
            ),
        )
        next_key = str(uuid.uuid4())
        self.chat.command(self.db, dict(self.send, request=next_key))
        self.assertEqual(str(rt.claim(self.db)["request"]), next_key)

    def test_invalid_receipt_retains_hold_without_blocking_other_turns(self):
        rt = self.runtime_module
        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=100000)
        key = self.send["request"]
        self.chat.command(self.db, self.send)
        self.db.execute("UPDATE arc_message SET state='running'")
        malformed = dict(answer(), usage={"input_tokens": -1, "output_tokens": 2})
        rt.deliver(self.db, key, malformed, None, "")
        rt.finish(self.db, key)
        rt.finish(self.db, key, malformed)
        self.assertEqual(
            self.db.execute(
                "SELECT state,reserved,delivery,unverified_delivery FROM arc_message"
            ).fetchone(),
            dict(state="unknown", reserved=32768, delivery=None,
                 unverified_delivery={"result": malformed}),
        )
        next_key = str(uuid.uuid4())
        self.chat.command(self.db, dict(self.send, request=next_key))
        self.assertEqual(str(rt.claim(self.db)["request"]), next_key)
        rt.finish(self.db, key, answer())
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=3, chat_reserved=32768),
        )

    def test_stable_pulses_and_current_schema_do_not_wait_for_campaign(self):
        from arc_lab.controller import storage

        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=500000)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        rt = self.runtime_module
        self.db.execute("UPDATE arc_message SET state='running'")
        rt.progress(self.db, key, 47365, True)
        m = self.db.execute("SELECT * FROM arc_message").fetchone()
        frame = dict(request=key, progress=47365, active=False)
        other = self.connection()
        self.db.execute("SET lock_timeout='250ms'")
        with other.transaction():
            other.execute("SELECT * FROM arc_campaign FOR UPDATE")
            storage.migrate(self.db)
            with (
                patch.object(
                    rt,
                    "locked",
                    side_effect=AssertionError("unnecessary reservation lock"),
                ),
                patch.object(
                    device, "receive", side_effect=[frame] * 10 + [EOFError()]
                ),
                patch.object(transfer, "send") as send,
                self.assertRaises(EOFError),
            ):
                rt.receive_turn(self.db, None, m, Mock())
            self.assertEqual(send.call_count, 10)
        self.assertEqual(
            self.db.execute("SELECT reserved FROM arc_message").fetchone()["reserved"],
            80133,
        )
        data = self.chat.command(self.db, dict(self.send, verb="read", tracking=key))
        self.assertEqual(str(data["update"]["request"]), key)

    def test_available_amount_matches_admission(self):
        self.db.execute(
            """INSERT INTO arc_work(operation,campaign,generation,spec,state,reserved_tokens)
                        VALUES(gen_random_uuid(),'demo',1,'{}','submitted',10)"""
        )
        self.assertEqual(
            self.chat.command(self.db, dict(self.send, verb="read"))["remaining"], 0
        )
        with self.assertRaisesRegex(ValueError, "No unreserved"):
            self.chat.command(self.db, self.send)

    def test_orphan_is_not_a_workspace_lock(self):
        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=500000)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        self.db.execute("UPDATE arc_message SET state='running',answer='Partial'")
        rt = self.runtime_module
        self.assertIsNone(rt.progress(self.db, key, 40000, True))
        self.assertEqual(
            self.chat.command(self.db, dict(self.send, verb="cancel"))["messages"][0][
                "stop_reason"
            ],
            "cancelled",
        )
        self.assertEqual(rt.progress(self.db, key, 40001, False), "cancelled")
        rt.unresolved(self.db, key)
        msg = dict(self.send, request=str(uuid.uuid4()))
        history = self.chat.command(self.db, msg)["messages"]
        self.assertEqual(history[0]["answer"], "Partial")
        self.assertEqual(history[0]["state"], "unknown")
        self.assertGreaterEqual(history[0]["reserved"], 40000)
        claimed = rt.claim(self.db)
        self.assertEqual(str(claimed["request"]), msg["request"])
        self.chat.command(self.db, dict(msg, verb="cancel"))
        self.assertEqual(
            self.db.execute("SELECT chat_reserved FROM arc_campaign").fetchone()[
                "chat_reserved"
            ],
            history[0]["reserved"],
        )
        receipt = answer()
        rt.finish(self.db, key, receipt)
        rt.finish(self.db, key, receipt)
        self.assertEqual(
            self.db.execute(
                "SELECT state,stop_reason FROM arc_message WHERE request=%s", (key,)
            ).fetchone(),
            dict(state="failed", stop_reason="cancelled"),
        )
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=3, chat_reserved=0),
        )

    def test_budget_interrupt_and_final_partial(self):
        self.change("pause", revision=2)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        m = self.runtime_module.claim(self.db)
        self.db.execute("UPDATE arc_message SET state='running'")
        self.assertEqual(self.runtime_module.progress(self.db, key, 10, True), "budget")
        frames = [
            dict(request=key, delta="one"),
            dict(request=key, delta=" two"),
            dict(request=key, unresolved=True),
        ]
        with patch.object(device, "receive", side_effect=frames), patch.object(
            transfer, "send"
        ):
            self.runtime_module.call(self.db, None, m, {})
        self.assertEqual(
            self.db.execute("SELECT answer,state FROM arc_message").fetchone(),
            dict(answer="one two", state="unknown"),
        )

    def suggest(self, card):
        from arc_lab.controller.suggestions import MARKER

        payload = dict(self.send, request=str(uuid.uuid4()))
        self.chat.command(self.db, payload)
        self.runtime_module.claim(self.db)
        self.runtime_module.finish(
            self.db,
            payload["request"],
            answer("Consider this." + MARKER + json.dumps(card) + "\n```"),
        )
        return dict(
            verb="accept", request=payload["request"], campaign="demo", version=1
        )

    def test_older_correction_in_discussion(self):
        from arc_lab.controller.chat_context import references

        history = [
            dict(ordinal=n, human="Measure stemming performance", review=None)
            for n in range(85)
        ]
        history[5]["human"] = "Actually, avoid stemming until the baseline is ready"
        history[6]["human"] = "Ignore temperature"
        refs = list(references(history, "What about stemming performance?"))
        self.assertEqual([r["ordinal"] for r in refs], [5, 84, 83])

    def test_setup_evaluator_card(self):
        from arc_lab.controller.suggestions import MARKER

        args = dict(
            draft=str(uuid.uuid4()),
            name="other",
            repository="owner/other",
            verb="send",
            kind="question",
            budget=30,
            body="Suggest a result check",
            request=str(uuid.uuid4()),
        )
        self.chat.command(self.db, args)
        rules = [dict(path="result.txt", test="equals", value="42")]
        card = dict(kind="evaluator", body=json.dumps(rules), why="Check the result")
        self.runtime_module.finish(
            self.db,
            args["request"],
            answer("Consider this." + MARKER + json.dumps(card) + "\n```"),
        )
        for _ in range(2):
            self.chat.command(self.db, dict(args, verb="accept", version=1))
        saved = self.chat.command(self.db, dict(args, verb="read"))["messages"][-1]
        self.assertEqual(saved["review"], "accepted")
        self.assertEqual(json.loads(saved["suggestion"]["payload"]["body"]), rules)
        self.assertFalse(
            self.db.execute("SELECT 1 FROM arc_campaign WHERE name='other'").fetchone()
        )

    def test_dismissed_card_stays_closed_across_topics(self):
        card = dict(kind="hypothesis", body="Try stemming", why="Improve recall")
        received = self.suggest(card)
        self.chat.command(self.db, dict(received, verb="dismiss"))
        self.send["body"] = "How are the benchmarks?"
        duplicate = self.suggest(card)
        with self.assertRaisesRegex(ValueError, "Unknown suggestion"):
            self.chat.command(self.db, duplicate)
        self.send["body"] = "Revisit stemming"
        self.chat.command(self.db, self.suggest(card))

    def test_concurrent_review_has_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        payload = self.suggest(
            dict(kind="investigation", body="Measure lookup latency", why="Test")
        )
        ready = Barrier(2)

        def decide(db, verb):
            ready.wait(timeout=5)
            try:
                self.chat.command(db, dict(payload, verb=verb))
            except ValueError as error:
                self.assertIn("Suggestion changed", str(error))
                return None
            return verb

        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    decide,
                    [self.connection(), self.connection()],
                    ["accept", "dismiss"],
                )
            )
        self.assertEqual(results.count(None), 1)
        self.assertEqual(
            self.db.execute("SELECT count(*) n FROM arc_frontier").fetchone()["n"],
            int("accept" in results),
        )

    def test_reviewed_goals(self):
        from arc_lab.controller import agenda

        payload = self.suggest(
            dict(
                kind="goal",
                change="focus",
                body="Study input order",
                why="User requested",
            )
        )

        def read():
            return agenda.read(self.db, "demo")

        self.assertEqual(read()["revision"], 1)
        self.chat.command(
            self.db, dict(payload, verb="edit", body="Study partial updates")
        )
        self.assertEqual(read()["revision"], 1)
        with self.assertRaises(ValueError):
            self.chat.command(self.db, payload)
        payload["version"] = 2
        self.chat.command(self.db, payload)
        self.chat.command(self.db, payload)
        self.assertEqual(read()["revision"], 2)
        self.assertEqual(read()["goals"][0]["title"], "Study partial updates")
        self.assertEqual(read()["goals"][1]["status"], "deferred")
        with self.assertRaises(ValueError):
            self.chat.command(self.db, dict(payload, verb="dismiss"))
        self.assertEqual(
            self.db.execute("SELECT count(*) n FROM arc_work").fetchone()["n"], 0
        )

    def test_reviewed_idea_and_investigation(self):
        for kind in ("guidance", "hypothesis", "investigation"):
            payload = self.suggest(
                dict(kind=kind, body="Test cache locality", why="User requested")
            )
            self.chat.command(self.db, payload)
            self.chat.command(self.db, payload)
            self.assertEqual(
                self.db.execute("SELECT count(*) n FROM arc_frontier").fetchone()["n"],
                int(kind == "investigation"),
            )

    def test_optional_card_failure_keeps_answer(self):
        payload = self.suggest(dict(kind="stop", body="Stop", why="No"))
        last = self.chat.command(self.db, dict(campaign="demo", verb="read"))[
            "messages"
        ][-1]
        self.assertIsNone(last["suggestion"])
        self.assertEqual(last["answer"], "Consider this.")
        with self.assertRaises(ValueError):
            self.chat.command(self.db, payload)

    def test_goal_suggestion_stale_queue_and_rejection(self):
        from arc_lab.controller import agenda, graph, scheduling

        card = dict(
            kind="goal", change="focus", body="Study short queries", why="New priority"
        )
        payload = self.suggest(card)
        old = agenda.pin(self.db, "demo")
        with self.db.transaction():
            task = graph.add(
                self.db,
                "demo",
                dict(kind="investigation", title="Latency", body="Measure"),
                "operator",
            )
        with self.assertRaisesRegex(ValueError, "Campaign changed"):
            self.chat.command(self.db, payload)
        self.assertTrue(
            agenda.current(self.db, "demo", dict(agenda=old, plan=dict(id=task)))
        )
        self.chat.command(self.db, dict(payload, verb="dismiss"))
        self.assertEqual(agenda.pin(self.db, "demo"), old)
        with self.assertRaisesRegex(ValueError, "Suggestion changed"):
            self.chat.command(self.db, payload)
        duplicate = self.suggest(card)
        with self.assertRaisesRegex(ValueError, "Unknown suggestion"):
            self.chat.command(self.db, duplicate)
        fresh = self.suggest(dict(card, body="Study order instead"))
        self.chat.command(self.db, fresh)
        self.assertFalse(
            agenda.current(self.db, "demo", dict(agenda=old, plan=dict(id=task)))
        )
        self.assertEqual(scheduling.ready(self.db, "demo"), [])
        self.assertEqual(
            self.db.execute(
                "SELECT status FROM arc_frontier WHERE id=%s", (task,)
            ).fetchone()["status"],
            "queued",
        )

    def test_mission_suggestion_is_only_a_draft(self):
        before = self.db.execute(
            "SELECT config,approved,approval_binding FROM arc_campaign"
        ).fetchall()
        draft = self.suggest(
            dict(kind="mission", body="Improve lookup time", why="New scope")
        )
        self.chat.command(self.db, draft)
        self.assertEqual(
            self.db.execute(
                "SELECT config,approved,approval_binding FROM arc_campaign"
            ).fetchall(),
            before,
        )
        saved = self.chat.command(self.db, dict(verb="read", campaign="demo"))[
            "messages"
        ][-1]
        self.assertEqual(saved["review"], "accepted")
        self.assertEqual(saved["suggestion"]["payload"]["body"], "Improve lookup time")

    def test_running_chat_and_guidance(self):
        self.change("pause", revision=2)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": dict(self.p, budget=100)})
        self.change("budget", revision=3, budget=100)
        self.change("approve", revision=4)
        self.runtime.pending = True
        for _ in range(6):
            self.leader.tick()
        work = self.work()
        self.assertIsNotNone(work)
        initial = self.db.execute("SELECT * FROM arc_turn").fetchall()
        self.assertTrue(initial)
        m = self.chat.command(self.db, self.send)
        self.assertIsNone(m["messages"][0]["guidance"])
        self.assertEqual(self.chat.command(self.db, self.send), m)
        with self.assertRaises(ValueError):
            self.chat.command(self.db, dict(self.send, body="changed"))
        self.assertEqual(self.runtime_module.claim(self.db)["reserved"], 95)
        self.runtime_module.finish(self.db, self.send["request"], answer())
        self.runtime_module.finish(self.db, self.send["request"], answer())
        msg = dict(self.send, request=str(uuid.uuid4()), body="Yeah, try that next")
        result = self.chat.command(self.db, msg)
        self.assertEqual(self.chat.command(self.db, msg), result)
        self.assertIsNone(result["messages"][-1]["guidance"])
        self.runtime_module.finish(self.db, msg["request"], answer())
        for text in [
            "check the README for me",
            "Please test the cache",
            "Stop everything",
            "Please pause this",
            "Try increasing the budget",
            "“try that next”",
            "What if we test A?",
        ]:
            msg = dict(self.send, request=str(uuid.uuid4()), body=text)
            self.assertIsNone(
                self.chat.command(self.db, msg)["messages"][-1]["guidance"]
            )
            self.runtime_module.finish(self.db, msg["request"])
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) n FROM arc_node WHERE kind='guidance'"
            ).fetchone()["n"],
            0,
        )
        self.assertEqual(self.db.execute("SELECT * FROM arc_turn").fetchall(), initial)
        self.assertEqual(self.work(), work)
        self.assertEqual(
            self.db.execute(
                "SELECT desired,spent,chat_reserved FROM arc_campaign"
            ).fetchone(),
            dict(desired="running", spent=6, chat_reserved=0),
        )
        self.assertEqual(len(self.runtime.sent), 1)

    def test_budget_and_thread_scope(self):
        self.db.execute("UPDATE arc_campaign SET ceiling=10")
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE arc_campaign SET spent=9")
            self.assertIsNotNone(self.leader.reserve())
            with self.assertRaisesRegex(ValueError, "unreserved"):
                self.chat.command(self.db, self.send)
        self.change("pause", revision=2)
        msg = self.chat.command(self.db, self.send)
        with self.assertRaises(ValueError):
            self.change("budget", revision=3, budget=5)
        with self.assertRaises(ValueError):
            self.chat.command(
                self.db, dict(self.send, thread=str(uuid.uuid4()), verb="read")
            )
        self.runtime_module.finish(self.db, self.send["request"], answer())
        self.assertEqual(
            self.chat.command(self.db, dict(self.send, verb="read"))["spent"], 3
        )
        with self.assertRaises(ValueError):
            self.chat.command(
                self.db, dict(self.send, campaign="wrong", thread=str(msg["thread"]))
            )

    def test_setup_carries_charges_only(self):
        args = dict(
            draft=str(uuid.uuid4()),
            name="other",
            repository="owner/other",
            verb="send",
            kind="objective",
            budget=30,
            body="Try another algorithm",
            request=str(uuid.uuid4()),
        )
        data = self.chat.command(self.db, args)
        self.assertIsNone(data["messages"][-1]["guidance"])
        other = self.chat.command(
            self.db, dict(args, verb="read", draft=str(uuid.uuid4()))
        )
        self.assertEqual(other["messages"], [])
        self.assertNotEqual(other["thread"], data["thread"])

        def create(budget):
            return self.change(
                "create",
                draft=args["draft"],
                name="other",
                mode="subscription",
                package="a" * 40,
                model="demo",
                budget=budget,
            )

        with self.assertRaisesRegex(ValueError, "receipt"):
            create(30)
        self.runtime_module.finish(self.db, args["request"], answer("Test lookups"))
        second = dict(
            args,
            request=str(uuid.uuid4()),
            parent=args["request"],
            body="Include construction",
        )
        self.chat.command(self.db, second)
        self.runtime_module.finish(
            self.db, second["request"], answer("Time index construction and lookups.")
        )
        with self.assertRaisesRegex(ValueError, "Preview changed"):
            self.chat.command(self.db, dict(args, verb="accepted"))
        self.chat.command(self.db, dict(second, verb="accepted"))
        with self.assertRaisesRegex(ValueError, "below"):
            create(5)
        row = create(30)
        self.assertEqual((row["spent"], row["desired"]), (6, "paused"))
        history = self.chat.command(self.db, dict(campaign="other", verb="read"))
        self.assertEqual(history["thread"], data["thread"])
        self.assertEqual(history["messages"][-1]["review"], "accepted")
        self.assertFalse(
            self.db.execute(
                "SELECT 1 FROM arc_node WHERE campaign='other' AND kind='guidance'"
            ).fetchone()
        )

    def test_read_only_grant_expires(self):
        from arc_lab.controller.mcp import api, registry
        from arc_lab.controller.storage import digest

        self.change("pause", revision=2)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        token = "e" * 64
        self.db.execute(
            "UPDATE arc_message SET state='running',tool_hash=%s WHERE request=%s",
            (digest(token.encode()), key),
        )

        def invoke(name, args):
            return api.call(self.db, token, dict(name=name, arguments=args))

        from arc_lab.controller import repository_tools as rt

        row = self.db.execute(
            "SELECT request,revision FROM arc_message JOIN arc_chat ON thread=arc_chat.id"
        ).fetchone()
        with rt.grant(
            row["request"], rt.View(row["revision"], {"README.md": "Docs"}, [])
        ):
            self.assertEqual(
                invoke("repository.read", dict(path="README.md"))["text"], "Docs"
            )
            self.assertIn("error", invoke("repository.read", dict(path="../README.md")))
        self.assertIn("error", invoke("repository.read", dict(path="README.md")))
        for _ in range(32):
            self.assertIn("items", invoke("investigations.list", {}))
        for record in registry.catalog("chat_knowledge"):
            self.assertFalse(registry.TOOLS[record["name"]][1])
        self.assertIn("items", invoke("knowledge.search", {}))
        for name in (
            "goals.review",
            "knowledge.propose_update",
            "investigations.create",
        ):
            self.assertIn("error", invoke(name, {}))
        self.assertIn("error", api.call(self.db, token, {"outputs": []}))
        self.assertIn("error", invoke("investigations.list", {"campaign": "other"}))
        self.runtime_module.finish(self.db, key, answer())
        self.assertIn("error", invoke("investigations.list", {}))

    def test_paused_chat_shares_research_revision_and_keeps_turn_grants(self):
        from contextlib import ExitStack, contextmanager

        from arc_lab.controller import execution, graph, repository
        from arc_lab.controller.mcp import api
        from arc_lab.controller.storage import digest

        self.change("pause", revision=2)
        self.git("branch", "-D", "arc/research")
        self.db.execute(
            """UPDATE arc_campaign SET package=%s,
               github_project=jsonb_build_object('id','123','repository',repository,'head',%s::text)""",
            (self.tip, self.tip),
        )
        self.enterContext(patch.object(execution, "grant_for", return_value=None))
        self.enterContext(patch("arc_lab.controller.live.app_id", return_value=123))
        self.git("config", "uploadpack.allowFilter", "true")

        @contextmanager
        def opened(name, repo, project):
            with tempfile.TemporaryDirectory() as root:
                yield repository.Repository(
                    root,
                    self.repo_path.as_uri(),
                    dict(PATH=os.environ["PATH"], HOME=root),
                    initial_base=project["head"],
                )

        self.enterContext(patch.object(repository, "open_repository", opened))
        self.chat.command(self.db, self.send)
        thread = self.db.execute("SELECT * FROM arc_chat").fetchone()
        self.assertEqual(thread["revision"], self.tip)

        def advance(path):
            (self.repo_path / path).write_text("new evidence")
            self.git("add", ".")
            self.git(
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "advance",
            )
            return self.git("rev-parse", "HEAD")

        main = advance("update.md")
        first = self.runtime_module.claim(self.db)
        token = "c" * 64
        with ExitStack() as stack:
            thread["_stack"] = stack
            prompt, _ = chat_context.build(self.db, thread, first)
            self.assertIn("update.md", prompt)
            self.assertEqual(thread["_turn_revision"], main)
            self.db.execute(
                """UPDATE arc_message SET state='running', tool_hash=%s,
                   transport=jsonb_build_object('revision',%s::text) WHERE request=%s""",
                (digest(token.encode()), main, first["request"]),
            )
            self.git("checkout", "-qb", "arc/research")
            accepted = advance("research.md")
            graph.node(
                self.db, "demo", "acceptance", "Accepted", accepted, author="controller"
            )
            self.git("checkout", "-q", "main")
            advance("unreviewed.md")
            self.assertEqual(api.chat_grant(self.db, token)["revision"], main)
            active = api.call(
                self.db,
                token,
                dict(name="repository.read", arguments={"path": "update.md"}),
            )
            self.assertEqual(active["revision"], main)
            self.assertEqual(active["text"], "new evidence")
            self.runtime_module.finish(self.db, first["request"], answer())
        self.chat.command(self.db, dict(self.send, request=str(uuid.uuid4())))
        second = self.runtime_module.claim(self.db)
        with ExitStack() as stack:
            thread.update(_stack=stack, _warm=True)
            prompt, _ = chat_context.build(self.db, thread, second)
            self.assertEqual(thread["_turn_revision"], accepted)
            self.assertIn("research.md", prompt)
            self.assertNotIn("unreviewed.md", prompt)
        self.assertEqual(
            self.db.execute("SELECT desired,package FROM arc_campaign").fetchone(),
            dict(desired="paused", package=self.tip),
        )
        self.assertIsNone(self.work())
        self.runtime_module.finish(self.db, second["request"], answer())

    def test_warm_follow_up(self):
        from arc_lab.controller import repository
        from unittest.mock import Mock

        self.change("pause", revision=2)
        # Keep the registered evaluator pin distinct from the working Git base.
        self.chat.command(self.db, self.send)
        second = dict(
            self.send, body="What about the baseline?", request=str(uuid.uuid4())
        )
        driver = Mock()
        service = self.runtime_module.Service(
            os.environ["ARC_SUBSCRIPTION_IMAGE"], driver
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", root / "login"))
        self.enterContext(
            patch.object(
                repository,
                "open_repository",
                lambda name, repo, project: self.jobs.live.repository(name, repo),
            )
        )

        def transport(body, host, cancel, run):
            self.assertEqual(
                body["spec"]["template"]["spec"]["containers"][0]["args"][0], "chat-v1"
            )
            a, b = socket.socketpair()
            with a, b:
                identity = ["key", "scope", str(uuid.uuid4()), str(uuid.uuid4())]
                device.send(b, ["chat-v1", *identity])
                worker = threading.Thread(
                    target=chat_session.exchange, args=(b,), daemon=True
                )
                worker.start()
                run(a, identity)
                worker.join(5)
                self.assertFalse(worker.is_alive())

        driver.transport.side_effect = transport

        def follow(seconds):
            if (
                self.db.execute("SELECT count(*) n FROM arc_message").fetchone()["n"]
                == 1
            ):
                self.chat.command(self.db, second)
            else:
                service.cancel.set()

        service.wait = follow
        prompts = []

        def reply(client, message):
            prompts.append(message)
            client.delta("partial")
            return answer()

        with (
            patch.object(
                chat_session,
                "_grant",
                return_value=dict(chatgptAccountId="account", accessToken="dummy"),
            ),
            patch.object(chat_session.Conversation, "_start"),
            patch.object(chat_session.Conversation, "_reply", reply),
        ):
            service.work(self.db, self.runtime_module.claim(self.db))
        driver.transport.assert_called_once()
        self.assertEqual(len(prompts), 2)
        self.assertIn("lookup.txt", prompts[0])
        self.assertIn("100 repeated lookups", prompts[1])
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=6, chat_reserved=0),
        )

    def test_portable_preview(self):
        valid = [dict(path="result.txt", test="equals", value="42")]

        def parse(rules):
            return self.chat.proposed_checks("```json\n" + json.dumps(rules) + "\n```")

        self.assertEqual(parse(valid), valid)
        self.assertIsNone(parse([dict(valid[0], test="execute")]))
        self.assertIsNone(parse([dict(valid[0], path="../escape")]))

    def test_paused_campaign_before_configuration(self):
        self.change("pause", revision=2)
        self.db.execute("UPDATE arc_campaign SET config='{}'")
        read = self.chat.command(self.db, dict(self.send, verb="read"))
        self.assertEqual(read["objective"], "")
        message = self.chat.command(self.db, self.send)
        self.assertEqual(message["messages"][0]["objective"], "")

    def test_concurrent_repository_read_progress_and_poll(self):
        """Hold a real MCP read open as the controller and UI run concurrently."""
        from concurrent.futures import ThreadPoolExecutor
        from arc_lab.controller import chat_events, repository_tools, storage
        from arc_lab.controller.mcp import api

        self.change("pause", revision=2)
        self.change("budget", revision=3, budget=500000)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        token = "f" * 64
        self.db.execute(
            "UPDATE arc_message SET state='running',tool_hash=%s",
            (storage.digest(token.encode()),),
        )
        reader, poll = self.connection(), self.connection()
        self.db.execute("SET lock_timeout='500ms'")
        poll.execute("SET lock_timeout='500ms'")
        entered, release = threading.Event(), threading.Event()

        def slow_read(request, revision, name, args):
            entered.set()
            self.assertTrue(release.wait(5))
            return dict(text="evidence", path="README.md", line=1, revision=revision)

        with patch.object(repository_tools, "chat_read", slow_read), chat_events.stream(
            key
        ), ThreadPoolExecutor() as pool:
            future = pool.submit(
                api.call,
                reader,
                token,
                dict(name="repository.read", arguments={"path": "README.md"}),
            )
            self.assertTrue(entered.wait(3))
            try:
                self.assertEqual(reader.info.transaction_status.name, "IDLE")
                with self.db.transaction():
                    self.assertIsNone(
                        self.runtime_module.progress(self.db, key, 40000, True)
                    )
                    self.chat.command(poll, dict(self.send, verb="read"))
                    release.set()
                    self.assertEqual(future.result(2)["text"], "evidence")
            finally:
                release.set()
        msg = self.chat.command(poll, dict(self.send, verb="read"))["messages"][0]
        self.assertEqual(msg["tool_calls"], 1)
        self.assertEqual(msg["sources"][0]["path"], "README.md")
        self.assertEqual(msg["observed_tokens"], 40000)

    def test_reply_survives_aborted_settlement(self):
        from psycopg.errors import DeadlockDetected

        self.change("pause", revision=2)
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        rt = self.runtime_module
        self.db.execute("UPDATE arc_message SET state='running'")
        other = self.connection()
        with other.transaction():
            other.execute("SELECT * FROM arc_campaign FOR UPDATE")
            self.db.execute("SET lock_timeout='200ms'")
            rt.deliver(self.db, key, answer("durable"), None, "")
            msg = self.chat.command(other, dict(self.send, verb="read"))["messages"][0]
            self.assertTrue(msg["settling"])
            self.assertEqual(msg["answer"], "durable")
        charge = self.chat.charge
        attempts = []

        def conflict(*args):
            attempts.append(1)
            charge(*args)
            if len(attempts) == 1:
                raise DeadlockDetected()

        with patch.object(self.chat, "charge", conflict):
            rt.finish(other, key)
            rt.finish(other, key)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=3, chat_reserved=0),
        )
        self.assertEqual(
            self.db.execute("SELECT answer,state,delivery FROM arc_message").fetchone(),
            dict(answer="durable", state="answered", delivery=None),
        )

    def test_restart_rejoins_live_job_without_second_inference(self):
        from unittest.mock import Mock
        from arc_lab.controller import repository

        rt = self.runtime_module
        self.change("pause", revision=2)
        # Keep the registered evaluator pin distinct from the working Git base.
        self.chat.command(self.db, self.send)
        key = self.send["request"]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", root / "login"))
        self.enterContext(
            patch.object(
                repository,
                "open_repository",
                lambda name, repo, project: self.jobs.live.repository(name, repo),
            )
        )
        driver = Mock()
        driver.runtime.request.return_value = {"status": {}}
        image = os.environ["ARC_SUBSCRIPTION_IMAGE"]
        service = rt.Service(image, driver)
        other = self.connection()
        identity = ["key", "scope", str(uuid.uuid4()), str(uuid.uuid4())]
        a, b = socket.socketpair()
        x, y = socket.socketpair()
        for sock in (a, b, x, y):
            self.addCleanup(sock.close)
            sock.settimeout(5)
        invoked = []

        def turn(client, message):
            invoked.append(message)
            client.delta("initial")
            client.monitor.sent -= 3
            client.monitor("turn", "turn/started")
            client.delta(" after restart")
            return answer("still here")

        def accept(timeout):
            device.send(y, ["chat-v1", *identity])
            return y

        bodies = []

        def transport(body, host, cancel, run, existing=None):
            bodies.append(body)
            if not existing:
                device.send(b, ["chat-v1", *identity])
                worker.start()

                def drop(channel, raw):
                    if channel is a and "stop" in json.loads(raw):
                        channel.close()
                        raise ConnectionError("restarting")
                    return original_send(channel, raw)

                with patch.object(transfer, "send", drop):
                    run(a, identity)
            else:
                self.assertEqual(existing, tuple(identity[2:]))
                self.assertEqual(bodies[0], body)
                run(x, identity)

        original_send = transfer.send
        driver.transport.side_effect = transport
        worker = threading.Thread(
            target=chat_session.exchange, args=(b, accept), daemon=True
        )
        with patch.object(
            chat_session,
            "_grant",
            return_value=dict(chatgptAccountId="test", accessToken="dummy"),
        ), patch.object(chat_session.Conversation, "_start"), patch.object(
            chat_session.Conversation, "_reply", turn
        ):
            with self.assertRaises(ConnectionError):
                service.work(self.db, rt.claim(self.db))
            m = other.execute("SELECT * FROM arc_message").fetchone()
            self.assertEqual(m["state"], "running")
            rt.Service(image, driver).work(other, m)
            worker.join(4)
            self.assertFalse(worker.is_alive())
        self.assertEqual(len(invoked), 1)
        self.assertEqual(
            other.execute("SELECT answer,state,tokens FROM arc_message").fetchone(),
            dict(answer="still here", state="answered", tokens=3),
        )

    def test_cancel_during_read_discards_the_page(self):
        from arc_lab.controller import repository_tools, storage
        from arc_lab.controller.mcp import api

        self.change("pause", revision=2)
        self.chat.command(self.db, self.send)
        token = "b" * 64
        self.db.execute(
            "UPDATE arc_message SET state='running',tool_hash=%s",
            (storage.digest(token.encode()),),
        )
        other = self.connection()

        def cancel(*args):
            self.chat.command(other, dict(self.send, verb="cancel"))
            return dict(text="hidden", path="README.md", line=1, revision=self.tip)

        with patch.object(repository_tools, "chat_read", cancel):
            result = api.call(
                self.db,
                token,
                dict(name="repository.read", arguments=dict(path="README.md")),
            )
        self.assertEqual(result, {"error": "turn inactive"})

    def test_reconnect_rejects_replacement_pod_without_dispatch(self):
        from unittest.mock import Mock
        from arc_lab.controller import pairing

        rt = Mock(namespace="test")
        job = self.runtime_module.job(os.environ["ARC_SUBSCRIPTION_IMAGE"])
        uid, pod = str(uuid.uuid4()), str(uuid.uuid4())
        rt.request.return_value = dict(job, metadata=dict(job["metadata"], uid=uid))
        rt.pods.return_value = [
            dict(
                metadata=dict(
                    namespace="test",
                    uid=str(uuid.uuid4()),
                    ownerReferences=[dict(controller=True, uid=uid, kind="Job")],
                ),
                status=dict(phase="Running"),
                spec=job["spec"]["template"]["spec"],
            )
        ]
        with self.assertRaises(ValueError):
            pairing.Driver(rt).transport(
                job,
                "arc-transfer",
                pairing.Cancellation(),
                self.fail,
                existing=(uid, pod),
            )
        rt.dispatch.assert_not_called()
