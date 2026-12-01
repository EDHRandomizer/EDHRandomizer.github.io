# EDH Randomizer Game Mode (multiplayer)

1. **Lobby** — the host creates a session (perks per player + Arena Draft settings) and shares the 5-letter code; up to 4 players join.
2. **Perks** — the host rolls commander perks (popularity shifts, color filters, extra commander choices, salty commanders).
3. **Commander selection** — each player generates commanders under their perks and locks one in. The host can force-advance idle players (they get a commander from their list, or a random popular one).
4. **Arena Draft** — the moment everyone is locked in, every player is taken to `draft.html`: synced, timed rounds of "pick 1 of 3" from their own commander's EDHREC pool, then land rounds, then a timed deck-building phase.
5. **Decks** — each player gets a shareable deck page and a deck list to paste into any Tabletop Simulator deck importer.

Reliability rules (see `api/sessions.py` and `api/draft_engine.py`):

- Every lobby write happens under a per-session lock; polling never writes.
- Kicked players never block "everyone is locked in".
- Starting the draft is idempotent: any player's client may trigger it; exactly one draft is created.
- Picks are first-write-wins; timed-out picks take the most-played card; reloading restores everything.
- If a player disappears during deck building, their deck is finished automatically from their last autosave.

Tests: `python -m pytest tests/` (engine, multiplayer HTTP suite with concurrent bots, browser end-to-end).
