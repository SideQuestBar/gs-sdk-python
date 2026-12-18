"""python examples/quickstart.py

With a test token in the environment this shows a whole round trip; without
one, it shows that nothing breaks.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import sidequest  # noqa: E402

sq = sidequest.SideQuest(on_error=lambda e: print(f"SideQuest: {e.code}: {e.message}"))
print(f"On a station as {sq.player_name or 'a guest'}" if sq.available else "Not on a station")

me = sq.me()
if me:
    print(f"Game: {me.data.game.title}{' (test mode)' if me.data.test_mode else ''}")

boards = sq.leaderboards()
if boards and boards.data:
    board = boards.data[0]
    score = sq.submit_score(1200, leaderboard=board.id, metadata={"demo": True})
    if score:
        print("Rank:", score.data.rank, "stored:", score.data.stored)
    page = sq.leaderboard(board.id, limit=5)
    if page:
        for entry in page.data.entries:
            print(f"#{entry.rank} {entry.name} {sidequest.format_score(entry.score, board)}")

achievements = sq.background.achievements().result()
if achievements:
    for a in achievements.data:
        progress = f" ({a.progress}/{a.goal})" if a.goal else ""
        print(f"{'x' if a.unlocked else '.'} {a.name}{progress}")
