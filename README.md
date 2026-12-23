# SideQuest game SDK for Python

Leaderboards, achievements, screenshots and the signed-in player for games on [SideQuest](https://side-quest.bar) game stations. For pygame, pyglet, Arcade, Ren'Py, Panda3D or anything else written in Python 3.9 or later.

- **No dependencies**: the standard library only, typed.
- **Never raises.** Every call returns a `Result`. A failed request can't crash your game.
- **Never holds up a frame.** `sq.background` sends from a worker thread, in order. A dead network can't keep the game from closing either.
- **Runs anywhere.** Away from a station there is no token: every call answers `unavailable` at once, without a request.
- **Sends as little as it can.** Call it every frame if that is simplest: an achievement that is already unlocked, or progress that didn't grow, is answered from memory, and what you report during a request goes out as one more. Requests are retried when the network blinks.

The API behind it is described in the developer guide on the SideQuest Stations website (**Developer → Guide → Leaderboards, achievements and the game API**).

## Install

```bash
pip install sqb-gs-sdk        # or: uv add sqb-gs-sdk
```

Straight from GitHub, with no registry:

```bash
pip install git+https://github.com/SideQuestBar/gs-sdk-python.git
```

Or copy the [`src/sidequest`](src/sidequest) folder next to your game. It has no dependencies, so it also works in a build frozen with PyInstaller, Nuitka or cx_Freeze, on another Linux distribution than the one it was made on.

## Quick start

```python
import sidequest

sq = sidequest.SideQuest()

if sq.player:
    print(f"Welcome, {sq.player.name}!")

# At the end of a run: the leaderboard of the launch option the player picked.
result = sq.submit_score(12345)
if result and "day" in result.data.improved:
    print(f"New best today! #{result.data.rank['day']}")

# Whenever the condition is met. Sent once, then answered from memory.
sq.unlock_achievement("9d2f8a44-1c0b-4f0e-8a67-3f1d2c4b5e66")
sq.set_achievement_progress("5f0c5b0e-6f3a-4a52-9d53-0b9e5f1b7a11", coins)
```

## In a game loop

The calls above wait for the platform to answer, which takes as long as the network does. In a game loop, use `sq.background`: the same calls, each returning a [`Future`](https://docs.python.org/3/library/concurrent.futures.html#future-objects) at once.

```python
pending = None

while running:
    if player_finished and pending is None:
        pending = sq.background.submit_score(score)

    if pending is not None and pending.done():
        result = pending.result()          # a Result: never raises
        pending = None
        if result and "day" in result.data.improved:
            show_banner(f"New best today! #{result.data.rank['day']}")

    draw()
    clock.tick(60)
```

Calls you don't need an answer for can simply be fired: `sq.background.unlock_achievement(FIRST_WIN)`. They are sent one at a time, in the order you made them. Whatever is still waiting when the game ends is sent before it exits, for up to `timeout` seconds (10, unless you pass another to `SideQuest`). In asyncio code, `await asyncio.wrap_future(sq.background.submit_score(score))`.

## What the station tells your game

Read from the `SIDEQUEST_*` environment variables the launcher sets:

| Attribute           |                                                                    |
| ------------------- | ------------------------------------------------------------------ |
| `sq.available`      | `True` when there is a token. `False` on your own PC without one.  |
| `sq.player`         | The signed-in `Player(id, name)`, `None` for a guest.              |
| `sq.player_name`    | Their name, or `None`.                                             |
| `sq.game_id`        | Your game's id (the package folder name).                          |
| `sq.launch_option`  | The launch option the player picked: `1`, `2`, …                   |
| `sq.leaderboard_id` | The leaderboard that launch option shows, or `None`.               |

The player and the game's id are also in the token, so they are there when it is the only thing that is set.

A guest still gets a token: leaderboards and achievements can be read, but scores and unlocks answer `no_player`.

## Results and errors

```python
result = sq.submit_score(900)
if result:                      # or: result.ok
    result.data.rank            # {'day': 1, 'month': 3, 'all': 12}
else:
    result.error.code           # 'score_refused', 'no_player', 'network', …
    result.error.status         # the HTTP status, 0 when no answer came
    result.error.message
```

Prefer exceptions? `result.unwrap()` returns the data or raises the `SideQuestError`.

| `error.code`                                                       |                                                                |
| ------------------------------------------------------------------ | -------------------------------------------------------------- |
| `unavailable`                                                      | No token: the game wasn't started by a station.                |
| `network`, `timeout`                                               | No answer, after the retries.                                  |
| `bad_response`                                                     | An answer that isn't the platform's: a proxy, a login page.    |
| `no_leaderboard`                                                   | No id given, and the launch option has no leaderboard.         |
| `no_player`                                                        | A guest: nobody is signed in on the station.                   |
| `player_session_ended`                                             | The player signed out while the game was running.              |
| `score_refused`                                                    | Outside the leaderboard's accepted range, or not a number.     |
| `not_found`                                                        | No leaderboard or achievement with that id in your game.       |
| `period_not_enabled`, `bad_period_key`, `no_goal`, `bad_request`   | The request doesn't fit the leaderboard or achievement.        |
| `not_an_image`, `too_large`, `rate_limited`                        | Screenshots: not PNG/JPEG/WebP, over 16 MiB, over 10 a minute. |
| `storage_full`                                                     | Screenshots: no room for it on the platform right now.         |
| `token_missing`, `token_invalid`, `token_expired`, `token_revoked` | The token isn't accepted.                                      |
| `http_502` and the like                                            | An error without a code of its own, by its HTTP status.        |

None of them should stop the game: log it and play on. To log them all in one place:

```python
sq = sidequest.SideQuest(on_error=lambda e: print(f"SideQuest: {e.code}: {e.message}"))
```

## API

Every call below also exists on `sq.background`.

### `sq.submit_score(score, *, leaderboard=None, detail=None, metadata=None)`

Submits a score for the signed-in player. Only their best per ranking is kept, so send every score. `leaderboard` defaults to `sq.leaderboard_id`; `detail` is a short text about the run (the car, the character) that players see in parentheses next to the score, cut to 64 characters; `metadata` is any JSON up to 1 KiB that you want back with the score. A time is sent in **milliseconds**.

Returns a `ScoreResult`: `stored`, `score`, `improved` (the rankings, of `day`, `month`, `year`, `all`, where this is the player's new best), and `best` and `rank`, their best and its place in each ranking.

### `sq.leaderboard(leaderboard=None, *, period=None, key=None, limit=10, offset=0)`

One page of a leaderboard: `leaderboard`, `period`, `period_key`, `total`, `entries` and `me`, the player's own entry wherever it ranks (or `None`). `key` asks for an earlier day, month or year (`2026-12-16`, `2026-11`, `2025`).

```python
page = sq.leaderboard(period="all", limit=5)
if page:
    for entry in page.data.entries:
        print(entry.rank, entry.name, sidequest.format_score(entry.score, page.data.leaderboard))
```

`format_score(score, leaderboard)` formats a score the way SideQuest shows it: `12,345 pts`, `1:02.345`.

### `sq.leaderboards()`

Every leaderboard of your game.

### `sq.unlock_achievement(id, *, notify=True)`

Unlocks an achievement. Returns an `AchievementResult`: `stored`, `unlocked`, `newly_unlocked`, `unlocked_at`, `progress`, `goal`; `newly_unlocked` is `True` for one call only, however often you make it. The station shows "Achievement unlocked" over the game; pass `notify=False` if your game shows its own.

An achievement the platform refused (`not_found`, `no_player`…) isn't asked about again for a minute: until then, the call answers with the same error.

### `sq.set_achievement_progress(id, progress, *, notify=True)`

For achievements with a goal: the **total so far**, not the increase. Reaching the goal unlocks it.

### `sq.achievements()`

Every achievement of your game with the player's `unlocked`, `unlocked_at` and `progress`, and the URL of its `icon`.

### `sq.upload_screenshot(image, *, content_type=None)`

Saves a PNG, JPEG or WebP (the bytes, or the path of a file; up to 16 MiB) to the player's gallery, like a screenshot taken with the controller's Share button. At most 10 a minute per player.

### `sq.screenshot_pygame(surface, *, format=None)`

Saves a pygame surface. On `sq.background` it copies the surface at once and does the slow part, encoding and uploading, on the worker thread:

```python
sq.background.screenshot_pygame(pygame.display.get_surface())
```

With another library, encode the frame yourself and pass the bytes to `upload_screenshot`.

### `sq.me()`

What the platform knows about the token: the game, the player, `test_mode`, when it expires. Handy to check your setup.

### `sq.close(wait=True)`

Closes the connection, after sending what is still waiting for up to `timeout` seconds; with `wait=False`, what hasn't started is dropped. Optional: it happens by itself when the program ends.

## Test on your own machine

On your listing's **Leaderboards** or **Achievements** tab, **Create a test token** and set the variables it shows in the shell you start your game from:

```bash
export SIDEQUEST_API_URL=https://gs.side-quest.bar/api/game/v1
export SIDEQUEST_TOKEN=eyJhbGciOi…
export SIDEQUEST_LEADERBOARD=b3177276-dd67-406d-aa14-94e7e814ed2a
python game.py
```

`SIDEQUEST_LEADERBOARD` is yours to add: on a station it is the leaderboard of the launch option, the one `submit_score` uses when you don't name another. Copy its id from the Leaderboards tab.

A test token acts as you and works like a station's, except that nothing it sends is stored: results come back with `stored=False`, and an achievement can be unlocked again the next time the game starts.

## Develop

```bash
python -m unittest discover -s tests    # against a mock of the API
```

## License

MIT
