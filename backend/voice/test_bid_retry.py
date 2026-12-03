from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connections
from django.test import TestCase, TransactionTestCase

from . import demo_api
from .demo_ride import initial_state
from .models import DemoRide


def focused_context():
    session = uuid4()
    DemoRide.objects.create(pk=session, state={**initial_state(), "focus": "market"})
    return {"session": session, "revision": 0, "request_id": uuid4()}


class BidRetryTests(TestCase):
    def test_retry_recovers_original_reply_after_another_command(self):
        context = focused_context()
        first = demo_api.run_demo(context, transcript="Предложи 500")
        arrived = demo_api.run_demo({**context, "revision": 1, "request_id": uuid4()}, transcript="Я на месте")
        retry = demo_api.run_demo(context, transcript="Предложи 500")
        self.assertEqual(retry["answer"], first["answer"])
        self.assertEqual(retry["audio_url"], first["audio_url"])
        self.assertEqual(retry["state"], arrived["state"])
        self.assertEqual(retry["state"]["price"], 500)

    def test_repeated_voice_bid_recovers_pending_status_even_with_stale_revision(self):
        context = {**focused_context(), "district_drive": True, "enroute_order": "market"}
        sent = demo_api.run_demo(context, transcript="Предложи 500")
        for value, revision, answer in (
            (500, 0, "Отклик уже отправлен. Ждём ответа пассажира."),
            (600, 1, "Ставка на 500 рублей уже отправлена. Ждём ответа пассажира."),
        ):
            repeat = demo_api.run_demo({**context, "revision": revision, "request_id": uuid4()},
                                       transcript=f"Предложи {value}")
            self.assertEqual(repeat["answer"], answer)
            self.assertEqual(repeat["state"]["earnings"]["offer"], sent["state"]["earnings"]["offer"])
            self.assertEqual(repeat["state"]["earnings"]["offer"]["price"], 500)
            self.assertEqual(repeat["log_details"], {"action": "info", "order_id": "market", "bid": 500})


class ConcurrentBidRetryTests(TransactionTestCase):
    def test_duplicate_reaches_the_lock_while_first_bid_is_uncommitted(self):
        context = focused_context()
        first_locked, retry_arrived, release = Event(), Event(), Event()
        commit = demo_api.commit_demo
        apply = demo_api.apply_command

        def delayed_apply(*args, **kwargs):
            first_locked.set()
            if not release.wait(5):
                self.fail("Timed out waiting for the concurrent retry")
            return apply(*args, **kwargs)

        def turn():
            try:
                return demo_api.run_demo(context, transcript="Предложи 500")
            finally:
                connections.close_all()

        def observe_commit(*args, **kwargs):
            if first_locked.is_set():
                retry_arrived.set()
            return commit(*args, **kwargs)

        with patch.object(demo_api, "apply_command", side_effect=delayed_apply) as apply_mock, \
                patch.object(demo_api, "commit_demo", side_effect=observe_commit), ThreadPoolExecutor(2) as pool:
            first = pool.submit(turn)
            try:
                self.assertTrue(first_locked.wait(5))
                retry = pool.submit(turn)
                self.assertTrue(retry_arrived.wait(5))
                self.assertFalse(retry.done())
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), retry.result(timeout=5))
            apply_mock.assert_called_once()
        self.assertEqual(DemoRide.objects.get(pk=context["session"]).revision, 1)
