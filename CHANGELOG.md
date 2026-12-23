# Changelog

## 1.1.0

- `detail` in `submit_score` and in leaderboard entries: a short text about the run (the car, the character), shown in parentheses next to the score.
- A dead network can't keep the game from closing: what `sq.background` still has to send when the program ends gets `timeout` seconds. Before, each waiting call was tried to the end.
- Achievements can be reported every frame: calls about one that is still waiting are sent together, as the highest progress, and one the platform refused isn't asked about again for a minute.
- A game frozen on another Linux distribution (with PyInstaller on Ubuntu, for instance) finds the station's certificates. Before, all its calls failed with `CERTIFICATE_VERIFY_FAILED`.
- With a test token, `player` is you instead of `None`, and `game_id` is set: they are read from the token when the variables are missing. An achievement is newly unlocked once per run, as on a station.
- Nothing raises any more on a malformed address or token, or a score too large for a float, and a call dropped by `close(wait=False)` answers `unavailable` instead of raising `CancelledError`.
- The first use of `sq.background` never waits for a request another thread is making, nor does `close(wait=False)`.
- numpy numbers are accepted as scores and progress, and `format_score` rounds like the website (2.5 is `3`).
- A connection that was idle for 30 seconds isn't reused, and a screenshot has a minute to upload.
- A type checker accepts `if result: result.data.rank`.

## 1.0.0

- First release: the environment, leaderboards, achievements, screenshots and `me`.
