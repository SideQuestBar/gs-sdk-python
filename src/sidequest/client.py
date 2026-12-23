"""The SideQuest game API client. Standard library only."""

from __future__ import annotations

import http.client
import io
import json
import math
import os
import socket
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, TypeVar, Union
from urllib.parse import quote, urlencode, urlsplit

from .models import (
    Achievement,
    AchievementResult,
    Leaderboard,
    LeaderboardPage,
    Me,
    Player,
    Result,
    ScoreResult,
    ScreenshotResult,
    SideQuestError,
)

__all__ = ["SideQuest", "Background", "format_score"]

T = TypeVar("T")
Image = Union[bytes, bytearray, memoryview, str, "os.PathLike[str]"]

_USER_AGENT = "sqb-gs-sdk-python/1.0"
_BACKOFF_SECS = 0.4


def _sniff_content_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


class SideQuest:
    """A game's connection to SideQuest.

    Reads the ``SIDEQUEST_*`` variables the station starts the game with.
    Away from a station there is no token: ``available`` is False and every
    call answers an ``unavailable`` error at once, without a request.

    Calls block until the platform answers and never raise: they return a
    :class:`Result`. In a game loop, use :attr:`background` so that a frame
    never waits for the network::

        sq = SideQuest()
        sq.background.submit_score(1200)

    One connection is kept open and reused. The client can be shared between
    threads.
    """

    def __init__(
        self,
        *,
        api_url: Optional[str] = None,
        token: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        timeout: float = 10.0,
        retries: int = 2,
        on_error: Optional[Callable[[SideQuestError], None]] = None,
    ) -> None:
        """
        :param api_url: overrides ``SIDEQUEST_API_URL``.
        :param token: overrides ``SIDEQUEST_TOKEN``.
        :param env: where the variables come from; ``os.environ`` by default.
        :param timeout: seconds before a request is given up.
        :param retries: extra attempts after a network error, a timeout or a 5xx answer.
        :param on_error: called with every failed call but ``unavailable`` ones: a
            place to log. Runs in the thread that made the call.
        """
        env = os.environ if env is None else env
        self.api_url: str = (api_url or env.get("SIDEQUEST_API_URL") or "").rstrip("/")
        self._token: str = token or env.get("SIDEQUEST_TOKEN") or ""
        #: Whether the game has a token: False away from a station.
        self.available: bool = bool(self.api_url and self._token)
        player_id, name = env.get("SIDEQUEST_PLAYER_ID"), env.get("SIDEQUEST_USERNAME")
        #: The signed-in player, or None for a guest (and away from a station).
        self.player: Optional[Player] = Player(player_id, name) if player_id and name else None
        #: The game's id (its package folder name).
        self.game_id: Optional[str] = env.get("SIDEQUEST_GAME_ID") or None
        try:
            #: The launch option the player picked: 1, 2, …
            self.launch_option: Optional[int] = int(env.get("SIDEQUEST_LAUNCH_OPTION", ""))
        except ValueError:
            self.launch_option = None
        #: The id of the leaderboard that launch option shows.
        self.leaderboard_id: Optional[str] = env.get("SIDEQUEST_LEADERBOARD") or None

        self._timeout = timeout
        self._retries = max(0, retries)
        self._on_error = on_error
        url = urlsplit(self.api_url)
        self._https = url.scheme == "https"
        self._host = url.hostname or ""
        self._port = url.port
        self._base_path = url.path
        self._connection: Optional[http.client.HTTPConnection] = None
        self._lock = threading.Lock()
        # What the platform already has, so that repeating an unlock costs nothing.
        self._achieved: Dict[str, AchievementResult] = {}
        self._background: Optional[Background] = None

    @property
    def player_name(self) -> Optional[str]:
        """The signed-in player's name, or None for a guest."""
        return self.player.name if self.player else None

    @property
    def background(self) -> "Background":
        """The same calls on a worker thread, each returning a ``Future``."""
        if self._background is None:
            with self._lock:
                if self._background is None:
                    self._background = Background(self)
        return self._background

    # --- Calls -------------------------------------------------------------

    def me(self) -> Result[Me]:
        """Who and what the token is for: a quick check that everything is set up."""
        return self._call("GET", "/me", parse=Me.from_json)

    def leaderboards(self) -> Result[List[Leaderboard]]:
        """Every leaderboard of the game."""
        return self._call(
            "GET",
            "/leaderboards",
            parse=lambda d: [Leaderboard.from_json(b) for b in d.get("leaderboards") or []],
        )

    def leaderboard(
        self,
        leaderboard: Optional[str] = None,
        *,
        period: Optional[str] = None,
        key: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
    ) -> Result[LeaderboardPage]:
        """One page of a leaderboard, with the player's own entry.

        :param leaderboard: its id; the launch option's leaderboard by default.
        :param period: ``day``, ``month``, ``year`` or ``all``; the leaderboard's first by default.
        :param key: an earlier day, month or year: ``2026-12-16``, ``2026-11``, ``2025``.
        :param limit: 1 to 100.
        """
        board = leaderboard or self.leaderboard_id
        if not board:
            return self._no_leaderboard()
        query: Dict[str, Any] = {"limit": limit}
        if period:
            query["period"] = period
        if key:
            query["key"] = key
        if offset:
            query["offset"] = offset
        return self._call(
            "GET",
            f"/leaderboards/{quote(board, safe='')}?{urlencode(query)}",
            parse=LeaderboardPage.from_json,
        )

    def submit_score(
        self,
        score: float,
        *,
        leaderboard: Optional[str] = None,
        detail: Optional[str] = None,
        metadata: Any = None,
    ) -> Result[ScoreResult]:
        """Submits a score for the signed-in player.

        Only their best per ranking is kept, so send every score: the answer
        says where it improved. A time is sent in milliseconds.

        :param leaderboard: its id; the launch option's leaderboard by default.
        :param detail: a short text about the run (the car, the character), shown
            in parentheses next to the score. Cut to 64 characters.
        :param metadata: any JSON up to 1 KiB, kept with the player's best.
        """
        board = leaderboard or self.leaderboard_id
        if not board:
            return self._no_leaderboard()
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
            return self._local("score_refused", "The score must be a finite number.")
        body: Dict[str, Any] = {"score": score}
        if detail is not None:
            body["detail"] = detail
        if metadata is not None:
            body["metadata"] = metadata
        try:
            payload = json.dumps(body, allow_nan=False).encode()
        except (TypeError, ValueError):
            return self._local("score_refused", "detail must be text and metadata must be JSON.")
        return self._call(
            "POST",
            f"/leaderboards/{quote(board, safe='')}/scores",
            body=payload,
            content_type="application/json",
            parse=ScoreResult.from_json,
        )

    def achievements(self) -> Result[List[Achievement]]:
        """The game's achievements with the player's progress, secret ones included."""
        return self._call(
            "GET",
            "/achievements",
            parse=lambda d: [Achievement.from_json(a) for a in d.get("achievements") or []],
        )

    def unlock_achievement(self, achievement: str, *, notify: bool = True) -> Result[AchievementResult]:
        """Unlocks an achievement for the signed-in player.

        Call it whenever the condition is met: once the platform has it,
        repeating the call answers from memory without a request.

        :param notify: False when the game shows its own "unlocked" message
            and the station's isn't wanted as well.
        """
        known = self._achieved.get(achievement)
        if known and known.unlocked:
            return Result(_seen_again(known))
        return self._achievement(achievement, "unlock", {} if notify else {"notify": False})

    def set_achievement_progress(
        self, achievement: str, progress: int, *, notify: bool = True
    ) -> Result[AchievementResult]:
        """Reports progress towards an achievement with a goal.

        Send the total so far, not the increase. Reaching the goal unlocks it.
        A value that isn't higher than the last one sent is answered from
        memory without a request.
        """
        if isinstance(progress, bool) or not isinstance(progress, int) or progress < 0:
            return self._local("bad_request", "progress must be a whole number, 0 or more.")
        known = self._achieved.get(achievement)
        if known and (known.unlocked or progress <= known.progress):
            return Result(_seen_again(known))
        body: Dict[str, Any] = {"progress": progress}
        if not notify:
            body["notify"] = False
        return self._achievement(achievement, "progress", body)

    def upload_screenshot(
        self, image: Image, *, content_type: Optional[str] = None
    ) -> Result[ScreenshotResult]:
        """Saves an image to the signed-in player's gallery.

        Like a screenshot taken with the controller's Share button. PNG, JPEG
        or WebP, up to 16 MiB; at most 10 a minute per player.

        :param image: the encoded image, or the path of a file.
        """
        if not self.available:
            return self._unavailable()
        if isinstance(image, (str, os.PathLike)):
            try:
                with open(image, "rb") as f:
                    data = f.read()
            except OSError as e:
                return self._local("not_an_image", f"Could not read the image: {e}")
        else:
            data = bytes(image)
        # Never retried: a second attempt could save the picture twice. For
        # the same reason it doesn't go out on a connection that may have
        # gone stale.
        return self._call(
            "POST",
            "/screenshots",
            body=data,
            content_type=content_type or _sniff_content_type(data),
            parse=ScreenshotResult.from_json,
            retries=0,
            fresh=True,
        )

    def screenshot_pygame(self, surface: Any, *, format: Optional[str] = None) -> Result[ScreenshotResult]:
        """Saves a pygame surface (the screen) to the player's gallery.

        :param format: ``jpg`` or ``png``. JPEG by default where pygame can write it.
        """
        if not self.available:
            return self._unavailable()
        try:
            data = _encode_pygame(surface, format)
        except Exception as e:  # pygame.error, ImportError: nothing a game should stop for
            return self._local("not_an_image", f"Could not encode the surface: {e}")
        return self.upload_screenshot(data)

    def close(self, *, wait: bool = True) -> None:
        """Closes the connection and the worker thread.

        :param wait: finish what :attr:`background` still has to send first.
            With False, calls that haven't started are dropped.
        """
        background = self._background
        if background is not None:
            background._shutdown(wait)
        with self._lock:
            self._drop_connection()

    def __enter__(self) -> "SideQuest":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # --- Transport ---------------------------------------------------------

    def _achievement(self, achievement: str, action: str, body: Dict[str, Any]) -> Result[AchievementResult]:
        result = self._call(
            "POST",
            f"/achievements/{quote(achievement, safe='')}/{action}",
            body=json.dumps(body).encode(),
            content_type="application/json",
            parse=AchievementResult.from_json,
        )
        # A test token stores nothing, so there is nothing to remember.
        if result.data is not None and result.data.stored:
            self._achieved[achievement] = result.data
        return result

    def _unavailable(self) -> Result[Any]:
        return Result(
            error=SideQuestError("unavailable", "No SideQuest token: the game was not started by a station.")
        )

    def _local(self, code: str, message: str) -> Result[Any]:
        if not self.available:
            return self._unavailable()
        return self._failed(SideQuestError(code, message))

    def _no_leaderboard(self) -> Result[Any]:
        return self._local(
            "no_leaderboard",
            "No leaderboard id given, and this launch option has none (SIDEQUEST_LEADERBOARD).",
        )

    def _failed(self, error: SideQuestError) -> Result[Any]:
        if self._on_error is not None:
            try:
                self._on_error(error)
            except Exception:
                pass  # a logger must not break the game
        return Result(error=error)

    def _call(
        self,
        method: str,
        path: str,
        *,
        parse: Callable[[Any], T],
        body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        retries: Optional[int] = None,
        fresh: bool = False,
    ) -> Result[T]:
        if not self.available:
            return self._unavailable()
        retries = self._retries if retries is None else retries
        attempt = 0
        while True:
            error, data = self._once(method, path, body, content_type, fresh, retry_stale=retries > 0)
            if error is None:
                try:
                    return Result(parse(data))
                except (AttributeError, KeyError, TypeError, ValueError):
                    error = SideQuestError("bad_response", "The answer was not what the SDK expects.", 200)
            transient = error.code in ("network", "timeout") or error.status >= 500
            if not transient or attempt >= retries:
                return self._failed(error)
            time.sleep(_BACKOFF_SECS * 3**attempt)
            attempt += 1

    def _once(
        self,
        method: str,
        path: str,
        body: Optional[bytes],
        content_type: Optional[str],
        fresh: bool,
        retry_stale: bool,
    ) -> Tuple[Optional[SideQuestError], Any]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if content_type:
            headers["Content-Type"] = content_type
        with self._lock:
            if fresh:
                self._drop_connection()
            while True:
                reused = self._connection is not None
                try:
                    connection = self._connect()
                    connection.request(method, self._base_path + path, body=body, headers=headers)
                    response = connection.getresponse()
                    status = response.status
                    raw = response.read()
                    break
                except socket.timeout:
                    self._drop_connection()
                    return SideQuestError("timeout", f"No answer within {self._timeout:g} s."), None
                except (OSError, http.client.HTTPException) as e:
                    self._drop_connection()
                    # The platform closes idle connections: one that was kept
                    # open may be gone. That says nothing about the network.
                    if reused and retry_stale:
                        continue
                    return SideQuestError("network", str(e) or type(e).__name__), None
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
            if 200 <= status < 300:
                return SideQuestError("bad_response", "The answer was not JSON.", status), None
        if 200 <= status < 300:
            return None, data
        info = data if isinstance(data, dict) else {}
        detail = info.get("data") if isinstance(info.get("data"), dict) else {}
        return (
            SideQuestError(
                str(detail.get("code") or f"http_{status}"),
                str(info.get("statusMessage") or info.get("message") or f"HTTP {status}"),
                status,
            ),
            None,
        )

    def _connect(self) -> http.client.HTTPConnection:
        if self._connection is None:
            factory = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
            self._connection = factory(self._host, self._port, timeout=self._timeout)
        return self._connection

    def _drop_connection(self) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except OSError:
                pass
            self._connection = None


def _seen_again(known: AchievementResult) -> AchievementResult:
    if not known.newly_unlocked:
        return known
    return AchievementResult(
        stored=known.stored,
        unlocked=known.unlocked,
        newly_unlocked=False,
        unlocked_at=known.unlocked_at,
        progress=known.progress,
        goal=known.goal,
    )


def _encode_pygame(surface: Any, format: Optional[str]) -> bytes:
    import pygame  # only for games that use it

    if format is None:
        format = "jpg" if pygame.image.get_extended() else "png"
    buffer = io.BytesIO()
    pygame.image.save(surface, buffer, f"screenshot.{format}")
    return buffer.getvalue()


class Background:
    """The calls of :class:`SideQuest` on a worker thread.

    Each one returns at once with a ``concurrent.futures.Future`` whose
    result is the :class:`Result` the blocking call would return; it never
    holds an exception. Calls are sent one at a time, in order. Check
    ``future.done()`` from the game loop, or use ``add_done_callback`` (which
    runs on the worker thread). In asyncio code: ``await asyncio.wrap_future(f)``.

    What is still waiting when the program ends is sent before it exits.
    """

    def __init__(self, client: SideQuest) -> None:
        self._client = client
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sidequest")

    def _submit(self, call: Callable[..., Result[T]], *args: Any, **kwargs: Any) -> "Future[Result[T]]":
        def run() -> Result[T]:
            try:
                return call(*args, **kwargs)
            except Exception as e:  # a bug in the SDK must not become the game's
                return Result(error=SideQuestError("internal", f"{type(e).__name__}: {e}"))

        try:
            return self._executor.submit(run)
        except RuntimeError:  # after close()
            done: "Future[Result[T]]" = Future()
            done.set_result(Result(error=SideQuestError("unavailable", "The client was closed.")))
            return done

    def _shutdown(self, wait: bool) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

    def me(self) -> "Future[Result[Me]]":
        return self._submit(self._client.me)

    def leaderboards(self) -> "Future[Result[List[Leaderboard]]]":
        return self._submit(self._client.leaderboards)

    def leaderboard(
        self,
        leaderboard: Optional[str] = None,
        *,
        period: Optional[str] = None,
        key: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
    ) -> "Future[Result[LeaderboardPage]]":
        return self._submit(
            self._client.leaderboard, leaderboard, period=period, key=key, limit=limit, offset=offset
        )

    def submit_score(
        self,
        score: float,
        *,
        leaderboard: Optional[str] = None,
        detail: Optional[str] = None,
        metadata: Any = None,
    ) -> "Future[Result[ScoreResult]]":
        return self._submit(
            self._client.submit_score, score, leaderboard=leaderboard, detail=detail, metadata=metadata
        )

    def achievements(self) -> "Future[Result[List[Achievement]]]":
        return self._submit(self._client.achievements)

    def unlock_achievement(self, achievement: str, *, notify: bool = True) -> "Future[Result[AchievementResult]]":
        return self._submit(self._client.unlock_achievement, achievement, notify=notify)

    def set_achievement_progress(
        self, achievement: str, progress: int, *, notify: bool = True
    ) -> "Future[Result[AchievementResult]]":
        return self._submit(self._client.set_achievement_progress, achievement, progress, notify=notify)

    def upload_screenshot(
        self, image: Image, *, content_type: Optional[str] = None
    ) -> "Future[Result[ScreenshotResult]]":
        return self._submit(self._client.upload_screenshot, image, content_type=content_type)

    def screenshot_pygame(self, surface: Any, *, format: Optional[str] = None) -> "Future[Result[ScreenshotResult]]":
        """Copies the surface now; encodes and uploads it on the worker thread."""
        if not self._client.available:
            return self._submit(self._client._unavailable)
        try:
            frame = surface.copy()
        except Exception as e:
            return self._submit(self._client._local, "not_an_image", f"Could not copy the surface: {e}")
        return self._submit(self._client.screenshot_pygame, frame, format=format)


def format_score(score: float, leaderboard: Leaderboard) -> str:
    """A score as SideQuest shows it: ``12,345 pts`` for a number, ``1:02.345`` for a time."""
    decimals = min(max(int(leaderboard.decimals), 0), 3)
    if leaderboard.format == "time":
        sign = "-" if score < 0 else ""
        ms = abs(score)
        # Truncated, like a stopwatch: 59.9996 s never shows as 1:00.000.
        units = int(ms // 10 ** (3 - decimals))
        fraction = f".{units % 10**decimals:0{decimals}d}" if decimals else ""
        total = int(ms // 1000)
        h, m, s = total // 3600, total % 3600 // 60, total % 60
        return f"{sign}{h}:{m:02d}:{s:02d}{fraction}" if h else f"{sign}{m}:{s:02d}{fraction}"
    text = f"{score:,.{decimals}f}"
    unit = leaderboard.unit.strip()
    return f"{text} {unit}" if unit else text
