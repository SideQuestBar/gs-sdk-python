"""SideQuest game SDK for Python.

Leaderboards, achievements, screenshots and the signed-in player for games on
SideQuest game stations::

    import sidequest

    sq = sidequest.SideQuest()
    if sq.player:
        print(f"Welcome, {sq.player.name}!")
    sq.background.submit_score(12345)
"""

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

__version__ = "1.1.0"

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
    "format_score",
]
