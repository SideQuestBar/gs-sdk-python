"""What the SideQuest game API answers, as plain immutable objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Generic, List, Mapping, Optional, TypeVar

T = TypeVar("T")

#: The rankings a leaderboard can keep.
PERIODS = ("day", "month", "year", "all")


class SideQuestError(Exception):
    """What went wrong.

    ``code`` is the API's ``data.code`` (``score_refused``, ``no_player``,
    ``not_found``, …) or one of the SDK's own: ``unavailable`` (no token: not
    on a station), ``network``, ``timeout``, ``bad_response`` (an answer that
    isn't the platform's), ``no_leaderboard``.
    ``status`` is the HTTP status, 0 when no answer came.
    """

    def __init__(self, code: str, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def __repr__(self) -> str:
        return f"SideQuestError(code={self.code!r}, message={self.message!r}, status={self.status})"


@dataclass(frozen=True)
class Result(Generic[T]):
    """The outcome of a call: ``data`` when ``ok``, ``error`` otherwise.

    No call of the SDK raises. A result is truthy when it succeeded::

        result = sq.submit_score(1200)
        if result:
            print(result.data.rank)
        else:
            print(result.error.code)
    """

    # Each is None when it is the other's turn. Typed as if it never were, so
    # that a type checker accepts ``if result: result.data.rank``.
    data: T = None  # type: ignore[assignment]
    error: SideQuestError = None  # type: ignore[assignment]

    @property
    def ok(self) -> bool:
        return self.error is None

    def __bool__(self) -> bool:
        return self.error is None

    def unwrap(self) -> T:
        """The data, or the error raised: for those who prefer exceptions."""
        if self.error is not None:
            raise self.error
        return self.data


@dataclass(frozen=True)
class Player:
    id: str
    name: str


@dataclass(frozen=True)
class Leaderboard:
    id: str
    name: str
    description: str
    #: ``desc``: the highest score wins. ``asc``: the lowest (a lap time).
    order: str
    #: ``number``, or ``time``: the score is milliseconds, shown as ``1:02.345``.
    format: str
    #: Fraction digits shown: of the number, or of the seconds of a time.
    decimals: int
    unit: str
    #: The rankings it keeps, of ``day``, ``month``, ``year``, ``all``.
    periods: List[str]
    min_score: Optional[float]
    max_score: Optional[float]

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Leaderboard":
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            description=str(d.get("description", "")),
            order=str(d.get("order", "desc")),
            format=str(d.get("format", "number")),
            decimals=int(d.get("decimals") or 0),
            unit=str(d.get("unit", "")),
            periods=list(d.get("periods") or []),
            min_score=d.get("minScore"),
            max_score=d.get("maxScore"),
        )


@dataclass(frozen=True)
class LeaderboardEntry:
    rank: int
    player_id: str
    name: str
    score: float
    #: ISO 8601.
    achieved_at: str
    #: The short text shown next to the score, if the game sent one.
    detail: Optional[str]
    #: What the game sent with the score.
    metadata: Any
    #: Whether this is the signed-in player's entry.
    me: bool

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "LeaderboardEntry":
        return cls(
            rank=int(d.get("rank") or 0),
            player_id=str(d.get("playerId", "")),
            name=str(d.get("name", "")),
            score=d.get("score", 0),
            achieved_at=str(d.get("achievedAt", "")),
            detail=d.get("detail"),
            metadata=d.get("metadata"),
            me=bool(d.get("me")),
        )


@dataclass(frozen=True)
class LeaderboardPage:
    leaderboard: Leaderboard
    period: str
    #: ``2026-12-17``, ``2026-12``, ``2026`` or ``all``.
    period_key: str
    #: How many players are ranked.
    total: int
    entries: List[LeaderboardEntry]
    #: The signed-in player's entry wherever it ranks; None for a guest or without a score.
    me: Optional[LeaderboardEntry]

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "LeaderboardPage":
        me = d.get("me")
        return cls(
            leaderboard=Leaderboard.from_json(d.get("leaderboard") or {}),
            period=str(d.get("period", "")),
            period_key=str(d.get("periodKey", "")),
            total=int(d.get("total") or 0),
            entries=[LeaderboardEntry.from_json(e) for e in d.get("entries") or []],
            me=LeaderboardEntry.from_json(me) if me else None,
        )


@dataclass(frozen=True)
class ScoreResult:
    #: False with a test token or in a preview: checked and ranked, not kept.
    stored: bool
    score: float
    #: The rankings where this score is the player's new best.
    improved: List[str]
    #: The player's best in each ranking, this score included.
    best: Dict[str, float] = field(default_factory=dict)
    #: The place of that best in each ranking.
    rank: Dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "ScoreResult":
        return cls(
            stored=bool(d.get("stored")),
            score=d.get("score", 0),
            improved=list(d.get("improved") or []),
            best=dict(d.get("best") or {}),
            rank={k: int(v) for k, v in (d.get("rank") or {}).items()},
        )


@dataclass(frozen=True)
class Achievement:
    id: str
    name: str
    description: str
    #: Secret until unlocked. The game always gets the real name and description.
    hidden: bool
    #: The progress that unlocks it, or None when it is unlocked directly.
    goal: Optional[int]
    #: URL of its 256 x 256 icon.
    icon: Optional[str]
    unlocked: bool
    unlocked_at: Optional[str]
    progress: int

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Achievement":
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            description=str(d.get("description", "")),
            hidden=bool(d.get("hidden")),
            goal=d.get("goal"),
            icon=d.get("icon"),
            unlocked=bool(d.get("unlocked")),
            unlocked_at=d.get("unlockedAt"),
            progress=int(d.get("progress") or 0),
        )


@dataclass(frozen=True)
class AchievementResult:
    #: False with a test token or in a preview.
    stored: bool
    unlocked: bool
    #: Unlocked by this call (False when it already was).
    newly_unlocked: bool
    unlocked_at: Optional[str]
    progress: int
    goal: Optional[int]

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "AchievementResult":
        return cls(
            stored=bool(d.get("stored")),
            unlocked=bool(d.get("unlocked")),
            newly_unlocked=bool(d.get("newlyUnlocked")),
            unlocked_at=d.get("unlockedAt"),
            progress=int(d.get("progress") or 0),
            goal=d.get("goal"),
        )


@dataclass(frozen=True)
class ScreenshotResult:
    #: False with a test token or in a preview.
    stored: bool
    id: Optional[str]
    #: ``jpg``, ``png`` or ``webp``.
    format: str

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "ScreenshotResult":
        return cls(stored=bool(d.get("stored")), id=d.get("id"), format=str(d.get("format", "")))


@dataclass(frozen=True)
class Game:
    id: str
    slug: str
    title: str


@dataclass(frozen=True)
class Me:
    """Who and what the token is for, as the platform sees it."""

    game: Game
    #: None for a guest, or once the player signed out.
    player: Optional[Player]
    #: Why the token no longer acts for its player, when they signed out.
    player_session_ended: Optional[str]
    launch_option: Optional[int]
    #: Test tokens and previews: nothing is stored.
    test_mode: bool
    expires_at: str

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Me":
        game = d.get("game") or {}
        player = d.get("player")
        return cls(
            game=Game(str(game.get("id", "")), str(game.get("slug", "")), str(game.get("title", ""))),
            player=Player(str(player.get("id", "")), str(player.get("name", ""))) if player else None,
            player_session_ended=d.get("playerSessionEnded"),
            launch_option=d.get("launchOption"),
            test_mode=bool(d.get("testMode")),
            expires_at=str(d.get("expiresAt", "")),
        )
