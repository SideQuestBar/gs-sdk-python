"""The SideQuest game API client. Standard library only."""

from __future__ import annotations

import atexit
import base64
import http.client
import io
import json
import math
import os
import socket
import ssl
import threading
import time
import weakref
from collections import deque
from concurrent.futures import Future
from dataclasses import replace
from decimal import ROUND_HALF_UP, Context, Decimal
from functools import partial
from numbers import Integral, Real
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Tuple, TypeVar, Union
from urllib.parse import quote, urlencode, urlsplit

from ._version import __version__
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

_USER_AGENT = f"sqb-gs-sdk-python/{__version__}"
_BACKOFF_SECS = 0.4
#: A picture takes longer to send than the rest.
_UPLOAD_TIMEOUT_SECS = 60.0
#: A connection idle for longer isn't trusted: a router may have dropped it silently.
_IDLE_SECS = 30.0
#: How long an achievement the platform refused isn't asked about again.
_REFUSED_SECS = 60.0
#: Where Linux distributions keep their certificates.
_CA_FILES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)


def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    places = ssl.get_default_verify_paths()
    if places.cafile is None and places.capath is None:
        # A game frozen on another distribution looks where that one has them.
        for path in _CA_FILES:
            if os.path.exists(path):
                context.load_verify_locations(path)
                break
    return context


def _read_token(token: str) -> Dict[str, Any]:
    """Who the token says it is for, to fill in the variables that aren't set.

    A test token comes without the player's id. Empty when it can't be read;
    whether it is valid is for the platform to say.
    """
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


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

    Requests share one connection. The client can be shared between threads.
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
        :param timeout: seconds before an attempt is given up (a screenshot gets a
            minute), and the longest that the end of the program waits for
            :attr:`background` to send the rest.
        :param retries: extra attempts after a network error, a timeout or a 5xx answer.
        :param on_error: called with everything that failed but ``unavailable`` calls:
            a place to log. Runs in the thread that made the call.
        """
        env = os.environ if env is None else env
        self.api_url: str = (api_url or env.get("SIDEQUEST_API_URL") or "").rstrip("/")
        self._token: str = token or env.get("SIDEQUEST_TOKEN") or ""
        #: Whether the game has a token: False away from a station.
        self.available: bool = bool(self.api_url and self._token)
        claims = _read_token(self._token)
        player_id = env.get("SIDEQUEST_PLAYER_ID") or claims.get("sub")
        name = env.get("SIDEQUEST_USERNAME") or claims.get("name") or ""
        #: The signed-in player, or None for a guest (and away from a station).
        self.player: Optional[Player] = Player(player_id, name) if player_id else None
        #: The game's id (its package folder name).
        self.game_id: Optional[str] = env.get("SIDEQUEST_GAME_ID") or claims.get("game")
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
        self._connection: Optional[http.client.HTTPConnection] = None
        self._tls: Optional[ssl.SSLContext] = None
        self._used_at = 0.0
        self._lock = threading.Lock()
        # What the platform answered about each achievement, so that calls made
        # every frame don't become a request every frame.
        self._achieved: Dict[str, AchievementResult] = {}
        self._refused: Dict[Tuple[str, bool], Tuple[float, SideQuestError]] = {}
        #: The same calls on a worker thread, each returning a ``Future``.
        self.background: Background = Background(self)

    @property
    def player_name(self) -> Optional[str]:
        """The signed-in player's name, or None for a guest."""
        return self.player.name if self.player else None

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
            f"/leaderboards/{quote(str(board), safe='')}?{urlencode(query)}",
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
        # Real and Integral: numpy's numbers are not int and float.
        if isinstance(score, bool) or not isinstance(score, Real):
            return self._local("score_refused", "The score must be a number.")
        body: Dict[str, Any] = {"score": int(score) if isinstance(score, Integral) else float(score)}
        if detail is not None:
            body["detail"] = detail
        if metadata is not None:
            body["metadata"] = metadata
        try:
            payload = json.dumps(body, allow_nan=False).encode()
        except (TypeError, ValueError):
            return self._local("score_refused", "The score must be finite, and metadata must be JSON.")
        return self._call(
            "POST",
            f"/leaderboards/{quote(str(board), safe='')}/scores",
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
        repeating the call answers from memory without a request. In a game
        loop, make it on :attr:`background`, every frame if that is simplest.

        :param notify: False when the game shows its own "unlocked" message
            and the station's isn't wanted as well.
        """
        return self._report(achievement, math.inf, notify)

    def set_achievement_progress(
        self, achievement: str, progress: int, *, notify: bool = True
    ) -> Result[AchievementResult]:
        """Reports progress towards an achievement with a goal.

        Send the total so far, not the increase. Reaching the goal unlocks it.
        A value that isn't higher than the last one sent is answered from
        memory without a request.
        """
        if not _is_progress(progress):
            return self._local("bad_request", "progress must be a whole number, 0 or more.")
        return self._report(achievement, int(progress), notify)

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
        if not data:
            return self._local("not_an_image", "The image is empty.")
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
            upload=True,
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
        """Closes the connection. Optional: the end of the program does it too.

        :param wait: first send what :attr:`background` still has to, for up to
            ``timeout`` seconds. What is left then, or everything that hasn't
            started when False, is dropped and answers ``unavailable``.
        """
        self.background._close(self._timeout if wait else 0)
        # A request that is still going on keeps the connection.
        if self._lock.acquire(blocking=False):
            try:
                self._drop_connection()
            finally:
                self._lock.release()

    def __enter__(self) -> "SideQuest":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # --- Transport ---------------------------------------------------------

    def _report(self, achievement: str, progress: float, notify: bool) -> Result[AchievementResult]:
        """Sends progress, or an unlock when it is infinite, unless the answer is known."""
        known = self._answered(achievement, progress)
        if known is not None:
            return known
        unlock = progress == math.inf
        body: Dict[str, Any] = {} if unlock else {"progress": progress}
        if not notify:
            body["notify"] = False
        result = self._call(
            "POST",
            f"/achievements/{quote(str(achievement), safe='')}/{'unlock' if unlock else 'progress'}",
            body=json.dumps(body).encode(),
            content_type="application/json",
            parse=AchievementResult.from_json,
        )
        if result.ok:
            self._achieved[achievement] = replace(result.data, newly_unlocked=False)
        elif 400 <= result.error.status < 500 and not result.error.code.startswith("http_"):
            # The API's own refusal, not a proxy's: asking again would change nothing.
            self._refused[achievement, unlock] = (time.monotonic() + _REFUSED_SECS, result.error)
        return result

    def _answered(self, achievement: str, progress: float) -> Optional[Result[AchievementResult]]:
        """The answer to a report the platform needn't be asked about."""
        if not self.available:
            return self._unavailable()
        known = self._achieved.get(achievement)
        if known is not None and (known.unlocked or progress <= known.progress):
            return Result(known)
        refused = self._refused.get((achievement, progress == math.inf))
        if refused is not None and time.monotonic() < refused[0]:
            error = refused[1]
            return Result(error=SideQuestError(error.code, error.message, error.status))
        return None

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
        upload: bool = False,
    ) -> Result[T]:
        if not self.available:
            return self._unavailable()
        retries = self._retries if retries is None else retries
        attempt = 0
        while True:
            error, data = self._once(method, path, body, content_type, upload)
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
        upload: bool,
    ) -> Tuple[Optional[SideQuestError], Any]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if content_type:
            headers["Content-Type"] = content_type
        timeout = max(self._timeout, _UPLOAD_TIMEOUT_SECS) if upload else self._timeout
        with self._lock:
            if upload or time.monotonic() - self._used_at > _IDLE_SECS:
                self._drop_connection()
            while True:
                reused = self._connection is not None
                try:
                    connection = self._connect(timeout)
                    connection.request(method, urlsplit(self.api_url).path + path, body=body, headers=headers)
                    response = connection.getresponse()
                    status = response.status
                    raw = response.read()
                    self._used_at = time.monotonic()
                    break
                except socket.timeout:
                    self._drop_connection()
                    return SideQuestError("timeout", f"No answer within {timeout:g} s."), None
                # ValueError: an address or a token that can't be one.
                except (OSError, http.client.HTTPException, ValueError) as e:
                    self._drop_connection()
                    # The platform closes idle connections: one that was kept
                    # open may be gone. That says nothing about the network.
                    if reused:
                        continue
                    return SideQuestError("network", str(e) or type(e).__name__), None
            if upload:
                self._drop_connection()  # it has the longer timeout
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
            if 200 <= status < 300:
                return SideQuestError("bad_response", "The answer was not JSON.", status), None
        if 200 <= status < 300:
            return None, data
        info = data if isinstance(data, dict) else {}
        details = info.get("data")
        code = details.get("code") if isinstance(details, dict) else None
        return (
            SideQuestError(
                str(code or f"http_{status}"),
                str(info.get("statusMessage") or info.get("message") or f"HTTP {status}"),
                status,
            ),
            None,
        )

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        if self._connection is None:
            url = urlsplit(self.api_url)
            host, port = url.hostname or "", url.port
            if url.scheme == "https":
                self._tls = self._tls or _ssl_context()
                self._connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=self._tls)
            else:
                self._connection = http.client.HTTPConnection(host, port, timeout=timeout)
        return self._connection

    def _drop_connection(self) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except OSError:
                pass
            self._connection = None


def _is_progress(value: Any) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool) and int(value) >= 0


def _encode_pygame(surface: Any, format: Optional[str]) -> bytes:
    import pygame  # type: ignore[import-not-found,unused-ignore]  # only for games that use it

    if format is None:
        format = "jpg" if pygame.image.get_extended() else "png"
    buffer = io.BytesIO()
    pygame.image.save(surface, buffer, f"screenshot.{format}")
    return buffer.getvalue()


class _Report:
    """A request about one achievement that waits to be sent, or is being sent."""

    def __init__(self, achievement: str, progress: float, notify: bool) -> None:
        self.achievement = achievement
        self.progress = progress
        self.notify = notify
        #: One per call it answers.
        self.futures: "List[Future[Result[AchievementResult]]]" = []


class Background:
    """The calls of :class:`SideQuest` on a worker thread.

    Each one returns at once with a ``concurrent.futures.Future`` whose
    result is the :class:`Result` the blocking call would return; it never
    holds an exception. Calls are sent one at a time, in order. Check
    ``future.done()`` from the game loop, or use ``add_done_callback`` (which
    runs on the worker thread). In asyncio code: ``await asyncio.wrap_future(f)``.

    Achievements can be reported every frame: calls about one that is still
    waiting are sent together, as the highest progress.

    What is still waiting when the program ends is sent before it exits, for
    up to the client's ``timeout``.
    """

    def __init__(self, client: SideQuest) -> None:
        self._client = client
        # Never held during a request, so that a frame can't wait for one.
        self._lock = threading.Lock()
        self._waiting: "Deque[Tuple[Callable[[], None], Callable[[], None]]]" = deque()
        self._reports: Dict[str, _Report] = {}
        self._sending: Optional[_Report] = None
        #: Runs while there is something to send.
        self._thread: Optional[threading.Thread] = None
        self._closed = False

    def _submit(self, call: Callable[..., Result[T]], *args: Any, **kwargs: Any) -> "Future[Result[T]]":
        future: "Future[Result[T]]" = Future()
        if not self._client.available:
            _answer(future, self._client._unavailable())
            return future

        def run() -> None:
            if not future.cancelled():
                _answer(future, self._guarded(call, *args, **kwargs))

        with self._lock:
            sent = self._enqueue(run, lambda: _answer(future, _closed()))
        if not sent:
            _answer(future, _closed())
        return future

    def _report(self, achievement: str, progress: float, notify: bool) -> "Future[Result[AchievementResult]]":
        future: "Future[Result[AchievementResult]]" = Future()
        answer = self._client._answered(achievement, progress)
        if answer is None:
            with self._lock:
                report = self._sending
                if report is None or report.achievement != achievement or progress > report.progress:
                    report = self._reports.get(achievement)
                if report is None:
                    report = _Report(achievement, progress, notify)
                    if self._enqueue(partial(self._send, report), partial(self._drop, report)):
                        self._reports[achievement] = report
                    else:
                        answer = _closed()
                report.progress = max(report.progress, progress)
                report.futures.append(future)
        if answer is not None:
            _answer(future, answer)
        return future

    def _send(self, report: _Report) -> None:
        with self._lock:
            self._reports.pop(report.achievement, None)
            if all(future.cancelled() for future in report.futures):
                return
            self._sending = report
        result = self._guarded(self._client._report, report.achievement, report.progress, report.notify)
        with self._lock:
            self._sending = None
        for future in report.futures:
            _answer(future, result)
            if result.ok and result.data.newly_unlocked:  # by the first call, not by each
                result = Result(replace(result.data, newly_unlocked=False))

    def _drop(self, report: _Report) -> None:
        for future in report.futures:
            _answer(future, _closed())

    @staticmethod
    def _guarded(call: Callable[..., Result[T]], *args: Any, **kwargs: Any) -> Result[T]:
        try:
            return call(*args, **kwargs)
        except Exception as e:  # a bug in the SDK must not become the game's
            return Result(error=SideQuestError("internal", f"{type(e).__name__}: {e}"))

    def _enqueue(self, run: Callable[[], None], drop: Callable[[], None]) -> bool:
        if self._closed:
            return False
        if self._thread is None:
            # A daemon: the program must be able to end while the network hangs.
            thread = threading.Thread(target=self._work, name="sidequest", daemon=True)
            try:
                thread.start()
            except RuntimeError:  # the program is ending
                return False
            self._thread = thread
            _working.add(self)
        self._waiting.append((run, drop))
        return True

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._waiting:
                    self._thread = None
                    return
                run, _ = self._waiting.popleft()
            run()

    def _finish(self, timeout: Optional[float]) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _close(self, timeout: Optional[float]) -> None:
        with self._lock:
            self._closed = True
        self._finish(timeout)
        with self._lock:
            dropped = list(self._waiting)
            self._waiting.clear()
            self._reports.clear()
        for _, drop in dropped:
            drop()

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

    def unlock_achievement(
        self, achievement: str, *, notify: bool = True
    ) -> "Future[Result[AchievementResult]]":
        return self._report(achievement, math.inf, notify)

    def set_achievement_progress(
        self, achievement: str, progress: int, *, notify: bool = True
    ) -> "Future[Result[AchievementResult]]":
        if not _is_progress(progress):
            return self._submit(self._client.set_achievement_progress, achievement, progress)
        return self._report(achievement, int(progress), notify)

    def upload_screenshot(
        self, image: Image, *, content_type: Optional[str] = None
    ) -> "Future[Result[ScreenshotResult]]":
        return self._submit(self._client.upload_screenshot, image, content_type=content_type)

    def screenshot_pygame(
        self, surface: Any, *, format: Optional[str] = None
    ) -> "Future[Result[ScreenshotResult]]":
        """Copies the surface now; encodes and uploads it on the worker thread."""
        if not self._client.available:
            return self._submit(self._client.screenshot_pygame, surface)
        try:
            frame = surface.copy()
        except Exception as e:
            return self._submit(self._client._local, "not_an_image", f"Could not copy the surface: {e}")
        return self._submit(self._client.screenshot_pygame, frame, format=format)


#: The clients that have something to send.
_working: "weakref.WeakSet[Background]" = weakref.WeakSet()


@atexit.register
def _finish_all() -> None:
    for background in list(_working):
        background._finish(background._client._timeout)


def _closed() -> Result[Any]:
    return Result(error=SideQuestError("unavailable", "The client was closed."))


def _answer(future: "Future[Result[T]]", result: Result[T]) -> None:
    if future.set_running_or_notify_cancel():  # False: the game cancelled it
        future.set_result(result)


#: Enough digits for any float.
_ROUNDING = Context(prec=400, rounding=ROUND_HALF_UP)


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
    # Half up, like the website: format() alone rounds 2.5 to 2.
    exact = Decimal(int(score)) if isinstance(score, Integral) else Decimal(repr(float(score)))
    text = f"{exact.quantize(Decimal(1).scaleb(-decimals), context=_ROUNDING):,f}"
    unit = leaderboard.unit.strip()
    return f"{text} {unit}" if unit else text
