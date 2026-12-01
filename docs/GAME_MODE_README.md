# EDH Randomizer: Arena Draft game flow

Everything happens on `draft.html`. Playing alone is a game with one player, so solo and
multiplayer go through exactly the same steps and code.

1. **Home** — create a game or join one with a 5-letter code (or open the host's link: `draft.html?game=CODE`).
2. **Lobby** — players join (up to 8). The host sets perks per player (0–6), deck size, power level (bracket), pick and build timers, card and land picks, and toggles (adaptive offers, special rounds, Game Changers). The host presses Start, even alone.
3. **Perks** — everyone gets their perks, one of each type at most:
   - commander perks: popularity shifts, salty commanders, color filters, extra commander choices;
   - drafting perks: Archetype Focus, Mulligan, Double Pick, Greedy.
4. **Commander** — the server rolls each player's commanders under their perks (once; a refresh can't re-roll). Color perks ask for colors first. Players lock one in; the host can skip anyone still choosing (they get a random commander).
5. **Archetype prep** (only if someone has Archetype Focus) — those players choose one of their commander's 3 most-played EDHREC archetypes or decline. Everyone else waits on a shared 30-second timer, so the table still starts together.
6. **Draft** — synced, timed rounds: pick 1 of 3 from your commander's EDHREC pool, then land rounds. Special rounds (api/special_rounds.py) hit the whole table at once: themed rounds replace a pick and are announced one pick ahead; surprise rounds are unannounced bonus picks. Rarity decides how often each type appears. Drafting perks show up as buttons above the cards. Each opponent's chip in the top bar shows their latest pick; click it to see everything they've drafted.
7. **Build** — a timed deck-building phase (cuts, basics, Command Tower); then everyone gets a shareable deck page and a deck list for any Tabletop Simulator importer.

Old lobby links (`random_commander_game.html?session=CODE`) redirect to `draft.html?game=CODE`.

Reliability rules (see `api/sessions.py` and `api/draft_engine.py`):

- Every lobby write happens under a per-session lock; polling never writes.
- Kicked players never block "everyone is locked in".
- Starting the draft is idempotent: any player's client may trigger it; exactly one draft is created.
- Picks are first-write-wins; timed-out picks take the most-played card; reloading restores everything.
- Archetype prep ends for everyone at once (all chosen, or the deadline); an archetype still loading gets 15 extra seconds.
- Limited-use perks (Mulligan, Double Pick) are spent with one SET NX slot per use, so double clicks and two tabs can't spend them twice.
- If a player disappears during deck building, their deck is finished automatically from their last autosave.

Tests: `python -m pytest tests/` (engine, multiplayer HTTP suite with concurrent bots, browser end-to-end).
