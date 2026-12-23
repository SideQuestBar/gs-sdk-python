from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from concurrent.futures import wait
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from mock_server import BOARD, GOAL_ACHIEVEMENT, PLAIN_ACHIEVEMENT, TOKEN, MockServer

import sidequest

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
PNG = b"\x89PNG\r\n\x1a\n\x01\x02\x03"


def jwt(**claims):
    """A token as the platform makes them; nobody checks the signature here."""
    parts = ({"alg": "HS256", "typ": "JWT"}, claims)
    return (
        ".".join(base64.urlsafe_b64encode(json.dumps(p).encode()).decode().rstrip("=") for p in parts)
        + ".c2ln"
    )


class SideQuestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = MockServer()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.server.reset()
        self.clients = []

    def tearDown(self):
        for client in self.clients:
            client.close()

    def env(self, **changes):
        env = {
            "SIDEQUEST_API_URL": self.server.api_url + "/",
            "SIDEQUEST_TOKEN": TOKEN,
            "SIDEQUEST_USERNAME": "Reese",
            "SIDEQUEST_PLAYER_ID": "p1",
            "SIDEQUEST_GAME_ID": "racer",
            "SIDEQUEST_LAUNCH_OPTION": "2",
            "SIDEQUEST_LEADERBOARD": BOARD,
        }
        env.update(changes)
        return {k: v for k, v in env.items() if v is not None}

    def client(self, env=None, **options):
        client = sidequest.SideQuest(env=self.env() if env is None else env, **options)
        self.clients.append(client)
        return client

    def test_reads_what_the_station_set(self):
        sq = self.client()
        self.assertTrue(sq.available)
        self.assertEqual(sq.api_url, self.server.api_url)
        self.assertEqual(sq.player, sidequest.Player("p1", "Reese"))
        self.assertEqual(sq.player_name, "Reese")
        self.assertEqual(sq.game_id, "racer")
        self.assertEqual(sq.launch_option, 2)
        self.assertEqual(sq.leaderboard_id, BOARD)

    def test_a_test_token_says_who_it_is_for(self):
        token = jwt(sub="p7", name="Zoë 🎮", game="racer", knd="dev")
        sq = self.client(env={"SIDEQUEST_API_URL": self.server.api_url, "SIDEQUEST_TOKEN": token})
        self.assertEqual(sq.player, sidequest.Player("p7", "Zoë 🎮"))
        self.assertEqual(sq.game_id, "racer")
        # What the station set wins.
        self.assertEqual(self.client(env=self.env(SIDEQUEST_TOKEN=token)).player_name, "Reese")
        for guest in (jwt(game="racer", knd="station"), "test-token", "a.b.c", "a.bnVsbA.c", "a.é.c"):
            self.assertIsNone(self.client(env={}, token=guest).player)

    def test_away_from_a_station_nothing_is_sent(self):
        sq = self.client(env={})
        self.assertFalse(sq.available)
        self.assertIsNone(sq.player)
        self.assertIsNone(sq.launch_option)
        for result in (
            sq.me(),
            sq.submit_score(10),
            sq.unlock_achievement(PLAIN_ACHIEVEMENT),
            sq.upload_screenshot(PNG),
            sq.background.submit_score(10).result(0),
            sq.background.unlock_achievement(PLAIN_ACHIEVEMENT).result(0),
        ):
            self.assertFalse(result)
            self.assertEqual(result.error.code, "unavailable")

    def test_scores_and_leaderboards(self):
        sq = self.client()
        score = sq.submit_score(1200, detail="Skyline", metadata={"car": "red"}).unwrap()
        self.assertTrue(score.stored)
        self.assertEqual(score.improved, ["day", "all"])
        self.assertEqual(score.rank, {"day": 1, "all": 1})
        self.assertEqual(score.best["all"], 1200)
        page = sq.leaderboard(period="all", limit=5).unwrap()
        self.assertEqual(page.me.score, 1200)
        self.assertEqual(page.me.metadata, {"car": "red"})
        self.assertEqual(page.me.detail, "Skyline")
        self.assertTrue(page.entries[0].me)
        self.assertEqual(page.period_key, "all")
        self.assertEqual(page.leaderboard.max_score, 1_000_000)
        self.assertEqual(self.server.requests[-1], f"GET /leaderboards/{BOARD}?limit=5&period=all")
        self.assertEqual(sq.leaderboards().unwrap()[0].id, BOARD)

    def test_errors_come_back_with_their_code(self):
        seen = []
        sq = self.client(on_error=seen.append)
        refused = sq.submit_score(5_000_000)
        self.assertFalse(refused.ok)
        self.assertEqual((refused.error.code, refused.error.status), ("score_refused", 400))
        self.assertEqual(sq.leaderboard(period="year").error.code, "period_not_enabled")
        self.assertEqual([e.code for e in seen], ["score_refused", "period_not_enabled"])
        with self.assertRaises(sidequest.SideQuestError):
            refused.unwrap()

    def test_refuses_locally_what_the_api_would_refuse(self):
        sq = self.client(env=self.env(SIDEQUEST_LEADERBOARD=None))
        self.assertEqual(sq.submit_score(10).error.code, "no_leaderboard")
        self.assertEqual(sq.leaderboard().error.code, "no_leaderboard")
        self.assertEqual(sq.submit_score(float("nan"), leaderboard=BOARD).error.code, "score_refused")
        self.assertEqual(sq.submit_score(1, leaderboard=BOARD, metadata=object()).error.code, "score_refused")
        self.assertEqual(sq.submit_score("10", leaderboard=BOARD).error.code, "score_refused")
        for progress in (1.5, -1, True, "3"):
            self.assertEqual(
                sq.set_achievement_progress(GOAL_ACHIEVEMENT, progress).error.code, "bad_request"
            )
            answer = sq.background.set_achievement_progress(GOAL_ACHIEVEMENT, progress).result()
            self.assertEqual(answer.error.code, "bad_request")
        self.assertEqual(sq.upload_screenshot(b"").error.code, "not_an_image")
        self.assertEqual(self.server.requests, [])

    def test_an_unlock_is_only_sent_once(self):
        sq = self.client()
        self.assertTrue(sq.unlock_achievement(PLAIN_ACHIEVEMENT).unwrap().newly_unlocked)
        again = sq.unlock_achievement(PLAIN_ACHIEVEMENT).unwrap()
        self.assertTrue(again.unlocked)
        self.assertFalse(again.newly_unlocked)
        self.assertEqual(len(self.server.requests), 1)

    def test_progress_is_only_sent_when_it_grows(self):
        sq = self.client()
        self.assertEqual(sq.set_achievement_progress(GOAL_ACHIEVEMENT, 37).unwrap().progress, 37)
        self.assertEqual(sq.set_achievement_progress(GOAL_ACHIEVEMENT, 20).unwrap().progress, 37)
        self.assertEqual(len(self.server.requests), 1)
        done = sq.set_achievement_progress(GOAL_ACHIEVEMENT, 100).unwrap()
        self.assertTrue(done.unlocked and done.newly_unlocked)
        self.assertFalse(sq.set_achievement_progress(GOAL_ACHIEVEMENT, 150).unwrap().newly_unlocked)
        self.assertEqual(len(self.server.requests), 2)
        collector = next(a for a in sq.achievements().unwrap() if a.id == GOAL_ACHIEVEMENT)
        self.assertEqual((collector.unlocked, collector.progress, collector.goal), (True, 100, 100))
        self.assertTrue(collector.hidden)

    def test_a_test_token_behaves_like_a_station_but_stores_nothing(self):
        dry = MockServer(stored=False)
        try:
            sq = self.client(env=self.env(SIDEQUEST_API_URL=dry.api_url))
            first = sq.unlock_achievement(PLAIN_ACHIEVEMENT).unwrap()
            self.assertEqual((first.stored, first.newly_unlocked), (False, True))
            again = sq.unlock_achievement(PLAIN_ACHIEVEMENT).unwrap()
            self.assertEqual((again.stored, again.unlocked, again.newly_unlocked), (False, True, False))
            self.assertEqual(len(dry.requests), 1)
            self.assertTrue(sq.me().unwrap().test_mode)
            sq.close()
        finally:
            dry.stop()

    def test_an_unlock_called_every_frame_is_one_request_and_one_new_unlock(self):
        sq = self.client()
        self.server.delay = 0.05
        futures = [sq.background.unlock_achievement(PLAIN_ACHIEVEMENT) for _ in range(60)]
        results = [f.result().unwrap() for f in futures]
        self.assertEqual(len(self.server.requests), 1)
        self.assertTrue(all(r.unlocked for r in results))
        self.assertEqual([r.newly_unlocked for r in results], [True] + [False] * 59)

    def test_progress_reported_meanwhile_goes_out_once_as_the_highest(self):
        sq = self.client()
        self.server.delay = 0.1
        first = sq.background.set_achievement_progress(GOAL_ACHIEVEMENT, 1)
        while not self.server.requests:
            time.sleep(0.005)
        rest = [sq.background.set_achievement_progress(GOAL_ACHIEVEMENT, n) for n in (2, 60, 3, 100, 40)]
        same = sq.background.set_achievement_progress(GOAL_ACHIEVEMENT, 1)
        self.assertEqual(first.result().unwrap().progress, 1)
        self.assertEqual(same.result().unwrap().progress, 1)
        self.assertEqual([f.result().unwrap().progress for f in rest], [100] * 5)
        self.assertEqual([f.result().unwrap().newly_unlocked for f in rest], [True] + [False] * 4)
        self.assertEqual(len(self.server.requests), 2)

    def test_calls_made_meanwhile_share_a_failure(self):
        sq = self.client(retries=0)
        self.server.delay = 0.05
        self.server.fail_next = 1
        futures = [sq.background.unlock_achievement(PLAIN_ACHIEVEMENT) for _ in range(20)]
        self.assertEqual({f.result().error.code for f in futures}, {"http_503"})
        self.assertEqual(len(self.server.requests), 1)
        # It may pass, so the next call asks again. Nor is a proxy's "not found" the platform's.
        self.server.answer_with = (404, b"404 page not found")
        self.assertEqual(sq.unlock_achievement(PLAIN_ACHIEVEMENT).error.code, "http_404")
        self.server.answer_with = None
        self.assertTrue(sq.background.unlock_achievement(PLAIN_ACHIEVEMENT).result())

    def test_what_the_platform_refused_is_not_asked_again_at_once(self):
        seen = []
        sq = self.client(on_error=lambda e: seen.append(e.code))
        for _ in range(3):
            self.assertEqual(sq.unlock_achievement("nope").error.code, "not_found")
            self.assertEqual(sq.background.unlock_achievement("nope").result().error.code, "not_found")
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(seen, ["not_found"])
        # No goal: progress is refused, an unlock is not.
        self.assertEqual(sq.set_achievement_progress(PLAIN_ACHIEVEMENT, 3).error.code, "no_goal")
        self.assertTrue(sq.unlock_achievement(PLAIN_ACHIEVEMENT))
        with mock.patch("time.monotonic", return_value=time.monotonic() + 61):
            sq.unlock_achievement("nope")
        self.assertEqual(len(self.server.requests), 4)

    def test_achievement_errors(self):
        sq = self.client()
        error = sq.unlock_achievement("nope").error
        self.assertEqual((error.code, error.status), ("not_found", 404))
        self.assertEqual(sq.set_achievement_progress(PLAIN_ACHIEVEMENT, 3).error.code, "no_goal")

    def test_screenshots(self):
        sq = self.client()
        shot = sq.upload_screenshot(PNG).unwrap()
        self.assertEqual((shot.stored, shot.id, shot.format), (True, "shot-1", "png"))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(PNG)
        try:
            self.assertTrue(sq.upload_screenshot(f.name))
        finally:
            os.unlink(f.name)
        self.assertTrue(sq.upload_screenshot(memoryview(PNG), content_type="image/png"))
        self.assertEqual(self.server.screenshots, [("image/png", 11)] * 3)
        self.assertEqual(sq.upload_screenshot(b"\x01\x02\x03").error.code, "not_an_image")
        self.assertEqual(sq.upload_screenshot("/nonexistent/shot.png").error.code, "not_an_image")

    def test_retries_when_the_platform_is_briefly_away(self):
        sq = self.client()
        self.server.fail_next = 1
        self.assertTrue(sq.submit_score(10))
        self.assertEqual(len(self.server.requests), 2)

    def test_gives_up_after_the_retries_and_never_retries_a_screenshot(self):
        sq = self.client(retries=1)
        self.server.fail_next = 5
        error = sq.me().error
        self.assertEqual((error.code, error.status), ("http_503", 503))
        self.assertEqual(len(self.server.requests), 2)
        sq.upload_screenshot(PNG)
        self.assertEqual(len(self.server.requests), 3)

    def test_an_answer_that_is_not_the_platforms_never_raises(self):
        for body in (b"", b"null", b"[]", b'"ok"', b"<html>Sign in to the wifi</html>"):
            sq = self.client()
            self.server.answer_with = (200, body)
            for result in (
                sq.me(),
                sq.leaderboards(),
                sq.leaderboard(),
                sq.submit_score(1),
                sq.achievements(),
                sq.unlock_achievement(PLAIN_ACHIEVEMENT),
            ):
                self.assertEqual((result.error.code, result.error.status), ("bad_response", 200), body)

    def test_an_address_or_a_token_that_cannot_be_one_never_raises(self):
        for changes in (
            {"SIDEQUEST_API_URL": "http://localhost:abc/api"},
            {"SIDEQUEST_API_URL": "http://[::1/api"},
            {"SIDEQUEST_API_URL": "nonsense"},
            {"SIDEQUEST_TOKEN": "a\nb"},
            {"SIDEQUEST_TOKEN": "…"},
        ):
            sq = self.client(env=self.env(**changes), retries=0)
            self.assertEqual(sq.me().error.code, "network", changes)

    def test_a_connection_the_platform_closed_is_reopened(self):
        sq = self.client(retries=0)
        self.server.close_after_next = True
        self.assertTrue(sq.me())
        self.assertTrue(sq.submit_score(10))
        self.assertTrue(sq.me())

    def test_a_dead_connection_and_a_wrong_token(self):
        dead = self.client(env=self.env(SIDEQUEST_API_URL="http://127.0.0.1:9/api/game/v1"), retries=0)
        self.assertEqual(dead.me().error.code, "network")
        wrong = self.client(env=self.env(SIDEQUEST_TOKEN="wrong"))
        error = wrong.me().error
        self.assertEqual((error.code, error.status), ("token_invalid", 401))

    def test_background_calls_keep_their_order(self):
        sq = self.client()
        futures = [sq.background.submit_score(10), sq.background.unlock_achievement(PLAIN_ACHIEVEMENT)]
        futures += [sq.background.me(), sq.background.submit_score(20)]
        wait(futures)
        self.assertEqual(
            [r.rsplit("/", 1)[1] for r in self.server.requests], ["scores", "unlock", "me", "scores"]
        )
        self.assertEqual(futures[2].result().unwrap().game.slug, "racer")
        sq.close()
        self.assertEqual(sq.background.me().result().error.code, "unavailable")
        self.assertTrue(sq.me())

    def test_a_frame_never_waits_for_a_request(self):
        self.server.delay = 0.5
        sq = self.client()
        blocking = threading.Thread(target=sq.me)
        blocking.start()
        time.sleep(0.05)
        started = time.perf_counter()
        pending = [sq.background.submit_score(1), sq.background.unlock_achievement(PLAIN_ACHIEVEMENT)]
        sq.close(wait=False)
        self.assertLess(time.perf_counter() - started, 0.2)
        # What was dropped is answered, not cancelled.
        self.assertEqual({f.result().error.code for f in pending if f.result().error}, {"unavailable"})
        blocking.join()

    def test_a_cancelled_call_is_not_sent(self):
        sq = self.client()
        self.server.delay = 0.1
        first = sq.background.me()
        cancelled = [sq.background.submit_score(5), sq.background.unlock_achievement(PLAIN_ACHIEVEMENT)]
        self.assertTrue(all(f.cancel() for f in cancelled))
        self.assertTrue(first.result())
        self.assertTrue(sq.background.me().result())
        self.assertEqual(self.server.requests, ["GET /me", "GET /me"])

    def run_game(self, code, url):
        code = f"import sys; sys.path.insert(0, {SRC!r}); import sidequest\n" + textwrap.dedent(code)
        env = dict(os.environ, **self.env(SIDEQUEST_API_URL=url))
        started = time.perf_counter()
        subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=30)
        return time.perf_counter() - started

    def test_what_is_waiting_is_sent_before_the_program_ends(self):
        self.server.delay = 0.1
        self.run_game(
            f"""
            sq = sidequest.SideQuest()
            for score in (1, 2, 3):
                sq.background.submit_score(score)
            sq.background.unlock_achievement({PLAIN_ACHIEVEMENT!r})
            """,
            self.server.api_url,
        )
        self.assertEqual(len(self.server.requests), 4)
        self.assertIn(PLAIN_ACHIEVEMENT, self.server.unlocked)

    def test_the_program_ends_when_the_network_does_not_answer(self):
        with socket.create_server(("127.0.0.1", 0)) as nobody:  # accepts, and never answers
            took = self.run_game(
                """
                sq = sidequest.SideQuest(timeout=0.5)
                for score in range(20):
                    sq.background.submit_score(score)
                """,
                f"http://127.0.0.1:{nobody.getsockname()[1]}",
            )
        self.assertLess(took, 3)

    def test_certificates_are_found_on_another_distribution(self):
        nowhere = ssl.get_default_verify_paths()._replace(cafile=None, capath=None)
        with (
            tempfile.NamedTemporaryFile(suffix=".crt") as bundle,
            mock.patch("ssl.get_default_verify_paths", return_value=nowhere),
            mock.patch("sidequest.client._CA_FILES", ("/nonexistent.crt", bundle.name)),
            mock.patch.object(ssl.SSLContext, "load_verify_locations") as load,
        ):
            sidequest.client._ssl_context()
        load.assert_called_with(bundle.name)

    def test_format_score(self):
        def board(format, decimals, unit=""):
            return sidequest.Leaderboard("", "", "", "desc", format, decimals, unit, [], None, None)

        self.assertEqual(sidequest.format_score(12345, board("number", 0, "pts")), "12,345 pts")
        self.assertEqual(sidequest.format_score(3.14159, board("number", 2)), "3.14")
        self.assertEqual(sidequest.format_score(62345, board("time", 3)), "1:02.345")
        self.assertEqual(sidequest.format_score(59999.6, board("time", 0)), "0:59")
        self.assertEqual(sidequest.format_score(3_723_400, board("time", 1)), "1:02:03.4")
        # As the website rounds them.
        rounded = [
            sidequest.format_score(v, board("number", d))
            for v, d in ((2.5, 0), (0.5, 0), (1.005, 2), (-1.5, 0))
        ]
        self.assertEqual(rounded, ["3", "1", "1.01", "-2"])
        self.assertEqual(sidequest.format_score(1e16, board("number", 1)), "10,000,000,000,000,000.0")


if __name__ == "__main__":
    unittest.main()
