"""A stand-in for the SideQuest game API, close enough to test the SDK against."""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TOKEN = "test-token"
BOARD = "b3177276-dd67-406d-aa14-94e7e814ed2a"
GOAL_ACHIEVEMENT = "5f0c5b0e-6f3a-4a52-9d53-0b9e5f1b7a11"
PLAIN_ACHIEVEMENT = "9d2f8a44-1c0b-4f0e-8a67-3f1d2c4b5e66"

LEADERBOARD = {
    "id": BOARD,
    "name": "High score",
    "description": "",
    "order": "desc",
    "format": "number",
    "decimals": 0,
    "unit": "pts",
    "periods": ["day", "all"],
    "minScore": 0,
    "maxScore": 1_000_000,
}


class MockServer:
    def __init__(self, stored: bool = True) -> None:
        self.stored = stored
        self.reset()
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):  # quiet
                pass

            def do_GET(self):
                mock.handle(self, None)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                mock.handle(self, self.rfile.read(length))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.api_url = f"http://127.0.0.1:{self.httpd.server_address[1]}/api/game/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def reset(self) -> None:
        self.requests: list[str] = []
        self.fail_next = 0
        #: Seconds to wait before answering.
        self.delay = 0.0
        #: Answer with this status and these bytes instead: a proxy, a login page.
        self.answer_with = None
        self.close_after_next = False
        self.best = None
        self.detail = None
        self.metadata = None
        self.progress = 0
        self.unlocked: set[str] = set()
        self.screenshots: list[tuple[str, int]] = []

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def send(self, handler, status: int, body) -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        if self.close_after_next:
            # Answers, then hangs up without saying so: a stale keep-alive connection.
            self.close_after_next = False
            handler.close_connection = True
        handler.end_headers()
        try:
            handler.wfile.write(raw)
        except ConnectionError:
            handler.close_connection = True  # the client gave up waiting

    def error(self, handler, status: int, code: str, message: str) -> None:
        self.send(
            handler,
            status,
            {"error": True, "statusCode": status, "statusMessage": message, "data": {"code": code}},
        )

    def achievement(self, id: str, goal):
        unlocked = id in self.unlocked
        return {
            "stored": self.stored,
            "unlocked": unlocked,
            "newlyUnlocked": False,
            "unlockedAt": "2026-12-17T15:10:21.146Z" if unlocked else None,
            "progress": 0 if goal is None else self.progress,
            "goal": goal,
        }

    def handle(self, handler, body) -> None:
        url = urlsplit(handler.path)
        path = url.path.replace("/api/game/v1", "", 1)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        method = handler.command
        self.requests.append(f"{method} {path}" + (f"?{url.query}" if url.query else ""))
        if self.delay:
            time.sleep(self.delay)
        if self.answer_with is not None:
            return self.send(handler, *self.answer_with)
        if self.fail_next > 0:
            self.fail_next -= 1
            return self.send(handler, 503, b"Service unavailable")
        if handler.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.error(handler, 401, "token_invalid", "Invalid game token")

        if method == "GET" and path == "/me":
            return self.send(
                handler,
                200,
                {
                    "game": {"id": "g1", "slug": "racer", "title": "Racer"},
                    "player": {"id": "p1", "name": "Reese"},
                    "playerSessionEnded": None,
                    "launchOption": 1,
                    "testMode": not self.stored,
                    "expiresAt": "2027-01-01T00:00:00.000Z",
                },
            )
        if method == "GET" and path == "/leaderboards":
            return self.send(handler, 200, {"leaderboards": [LEADERBOARD]})
        if method == "GET" and path == f"/leaderboards/{BOARD}":
            period = query.get("period", "day")
            if period not in LEADERBOARD["periods"]:
                return self.error(
                    handler, 400, "period_not_enabled", "This leaderboard does not keep that period"
                )
            me = None
            if self.best is not None:
                me = {
                    "rank": 1,
                    "playerId": "p1",
                    "name": "Reese",
                    "score": self.best,
                    "achievedAt": "2026-12-17T15:10:07.195Z",
                    "detail": self.detail,
                    "metadata": self.metadata,
                    "me": True,
                }
            return self.send(
                handler,
                200,
                {
                    "leaderboard": LEADERBOARD,
                    "period": period,
                    "periodKey": query.get("key", "all" if period == "all" else "2026-12-17"),
                    "total": 1 if me else 0,
                    "entries": [me] if me else [],
                    "me": me,
                },
            )
        if method == "POST" and path == f"/leaderboards/{BOARD}/scores":
            sent = json.loads(body)
            score = sent["score"]
            if score > LEADERBOARD["maxScore"]:
                return self.error(
                    handler, 400, "score_refused", "The score is above this leaderboard's maximum."
                )
            improved = self.best is None or score > self.best
            if improved and self.stored:
                self.best = score
                self.detail = sent.get("detail")
                self.metadata = sent.get("metadata")
            best = score if improved else self.best
            return self.send(
                handler,
                200,
                {
                    "stored": self.stored,
                    "score": score,
                    "improved": ["day", "all"] if improved else [],
                    "best": {"day": best, "all": best},
                    "rank": {"day": 1, "all": 1},
                },
            )
        if method == "GET" and path == "/achievements":
            return self.send(
                handler,
                200,
                {
                    "achievements": [
                        {
                            "id": PLAIN_ACHIEVEMENT,
                            "name": "First win",
                            "description": "Win a race.",
                            "hidden": False,
                            "icon": None,
                            **self.achievement(PLAIN_ACHIEVEMENT, None),
                        },
                        {
                            "id": GOAL_ACHIEVEMENT,
                            "name": "Collector",
                            "description": "Collect 100 coins.",
                            "hidden": True,
                            "icon": "https://example.test/icon.png",
                            **self.achievement(GOAL_ACHIEVEMENT, 100),
                        },
                    ]
                },
            )
        match = re.fullmatch(r"/achievements/([^/]+)/(unlock|progress)", path)
        if method == "POST" and match:
            id, action = match.groups()
            if id not in (PLAIN_ACHIEVEMENT, GOAL_ACHIEVEMENT):
                return self.error(handler, 404, "not_found", "Achievement not found")
            goal = 100 if id == GOAL_ACHIEVEMENT else None
            was = id in self.unlocked
            if action == "progress":
                if goal is None:
                    return self.error(handler, 400, "no_goal", "This achievement has no goal")
                progress = max(self.progress, json.loads(body)["progress"])
                if self.stored:
                    self.progress = progress
                    if progress >= goal:
                        self.unlocked.add(id)
                return self.send(
                    handler,
                    200,
                    {
                        **self.achievement(id, goal),
                        "progress": progress,
                        "unlocked": was or progress >= goal,
                        "newlyUnlocked": not was and progress >= goal,
                    },
                )
            if self.stored:
                self.unlocked.add(id)
            if goal is not None and self.stored:
                self.progress = goal
            return self.send(
                handler,
                200,
                {
                    **self.achievement(id, goal),
                    "progress": goal or 0,
                    "unlocked": True,
                    "newlyUnlocked": not was,
                    "unlockedAt": "2026-12-17T15:10:21.146Z",
                },
            )
        if method == "POST" and path == "/screenshots":
            type = {b"\x89": "png", b"\xff": "jpg", b"R": "webp"}.get(body[:1])
            if type is None:
                return self.error(handler, 400, "not_an_image", "Not a PNG, JPEG or WebP image")
            self.screenshots.append((handler.headers.get("Content-Type", ""), len(body)))
            return self.send(
                handler,
                200,
                {"stored": self.stored, "id": "shot-1" if self.stored else None, "format": type},
            )
        return self.error(handler, 404, "not_found", "Not found")
