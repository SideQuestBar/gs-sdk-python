"""SideQuest game SDK for Python.

Leaderboards, achievements, screenshots and the signed-in player for games on
SideQuest game stations::

    import sidequest

    sq = sidequest.SideQuest()
    if sq.player:
        print(f"Welcome, {sq.player.name}!")
    sq.background.submit_score(12345)
"""

from ._version import __version__
from .client import Background, SideQuest, format_score
from .models import (
    PERIODS,
    Achievement,
    AchievementResult,
    Game,
    Leaderboard,
    LeaderboardEntry,
    LeaderboardPage,
    Me,
    Player,
    Result,
    ScoreResult,
    ScreenshotResult,
    SideQuestError,
)

__all__ = [
    "PERIODS",
    "Achievement",
    "AchievementResult",
    "Background",
    "Game",
    "Leaderboard",
    "LeaderboardEntry",
    "LeaderboardPage",
    "Me",
    "Player",
    "Result",
    "ScoreResult",
    "ScreenshotResult",
    "SideQuest",
    "SideQuestError",
    "__version__",
    "format_score",
]
