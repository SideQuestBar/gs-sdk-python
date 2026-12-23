from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import sidequest  # noqa: E402
from mock_server import BOARD, GOAL_ACHIEVEMENT, PLAIN_ACHIEVEMENT, TOKEN, MockServer  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n\x01\x02\x03"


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
            sq.background.submit_score(10).result(),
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
        self.assertEqual(sq.set_achievement_progress(GOAL_ACHIEVEMENT, 1.5).error.code, "bad_request")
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

    def test_a_test_token_is_never_answered_from_memory(self):
        dry = MockServer(stored=False)
        try:
            sq = self.client(env=self.env(SIDEQUEST_API_URL=dry.api_url))
            self.assertFalse(sq.unlock_achievement(PLAIN_ACHIEVEMENT).unwrap().stored)
            sq.unlock_achievement(PLAIN_ACHIEVEMENT)
            self.assertEqual(len(dry.requests), 2)
            self.assertTrue(sq.me().unwrap().test_mode)
            sq.close()
        finally:
            dry.stop()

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

    def test_a_connection_the_platform_closed_is_reopened(self):
        sq = self.client(retries=1)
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
        futures = [sq.background.set_achievement_progress(GOAL_ACHIEVEMENT, n) for n in (10, 50, 100)]
        last = sq.background.unlock_achievement(GOAL_ACHIEVEMENT)
        self.assertEqual([f.result().unwrap().progress for f in futures], [10, 50, 100])
        self.assertFalse(last.result().unwrap().newly_unlocked)
        self.assertEqual(len(self.server.requests), 3)
        self.assertEqual(sq.background.me().result().unwrap().game.slug, "racer")
        sq.close()
        self.assertEqual(sq.background.me().result().error.code, "unavailable")

    def test_format_score(self):
        def board(format, decimals, unit=""):
            return sidequest.Leaderboard("", "", "", "desc", format, decimals, unit, [], None, None)

        self.assertEqual(sidequest.format_score(12345, board("number", 0, "pts")), "12,345 pts")
        self.assertEqual(sidequest.format_score(3.14159, board("number", 2)), "3.14")
        self.assertEqual(sidequest.format_score(62345, board("time", 3)), "1:02.345")
        self.assertEqual(sidequest.format_score(59999.6, board("time", 0)), "0:59")
        self.assertEqual(sidequest.format_score(3_723_400, board("time", 1)), "1:02:03.4")


if __name__ == "__main__":
    unittest.main()
