# EDHRec Commander Data Scraper

Automated web scraper for EDHRec commander data using Playwright browser automation.

## Overview

This project automatically scrapes commander data from EDHRec for three different timeframes:
- **Past 2 Years** (`top_commanders_2year.csv`)
- **Past Month** (`top_commanders_month.csv`)
- **Past Week** (`top_commanders_week.csv`)

The data is automatically updated **every night at 4 AM UTC** via GitHub Actions.

## Features

- ✅ **Fully automated** - No manual CSV exports needed
- ✅ **Parallel scraping** - 3 jobs run simultaneously for faster updates
- ✅ **Stable & Reliable** - Uses Playwright (much more stable than Selenium)
- ✅ **Auto-deployment** - GitHub Pages automatically rebuilds with new data
- ✅ **Manual trigger** - Can run workflow on-demand from Actions tab

## Arena Draft

Hearthstone-Arena-style Commander drafting on the website. A game is a lobby of 1–8 players
(solo is just a one-player lobby): roll perks, choose a random commander, optionally pick an
EDHREC archetype, then draft in synced, timed rounds (pick 1 of 3, then land rounds), then a
timed deck-building phase (basics + cuts), then share the deck. See `docs/GAME_MODE_README.md`.

- `docs/draft.html` — the whole game: home, lobby, perks, commander, archetype prep, pick rounds
  (deck essentials, curve, pick tips, drafting perks, live view of other players' picks), deck builder, finished deck
- `docs/deck.html?code=XXXXXXXX` — public share page for a finished deck
- `docs/random_commander_game.html` — redirect for old lobby links
- `api/sessions.py` — lobby API (per-session locking; reads never write); `api/commanders.py` rolls commanders server-side
- `api/draft.py` → `api/draft_engine.py` — draft API and engine (pools, archetypes, drafting perks, adaptive offers,
  synced rounds, spectating, auto-build)
- `api/card_roles.py` + `api/data/card_roles.json` — ramp / draw / removal / counter / wipe tags from Scryfall
  (rebuilt weekly by `.github/workflows/update-card-roles.yml` via `scripts/build_card_roles.py`)
- `api/kvstore.py` — storage: TCP Redis, Upstash REST, or in-memory

### Tabletop Simulator deck codes

Every finished deck gets an 8-character code (shown on the deck page). A TTS importer only
needs that code:

- `GET https://edhrandomizer-api.vercel.app/api/draft/tts/{CODE}` returns JSON:
  `{code, name, player, total, commander: {name, count, scryfallId, image, imageBack, type, cmc},
  cards: [{name, count, scryfallId, image, imageBack, type, cmc}, ...], deckList}`.
  `commander` is separate from `cards`; basics appear once with their count. Every `image` is a
  Scryfall URL, so the importer never has to look cards up.
- `GET .../api/draft/tts/{CODE}?format=text` returns the plain deck list (`1 Card Name` per line, commander first).
- Codes are case-insensitive and last 90 days; unknown codes return 404.

Card data: EDHREC (recommendations, inclusion, average decks), Scryfall (cards, images, oracle
tags), and [Recommander](https://recommander.cards) (offers adapt to each player's picks).

The old Tabletop Simulator pack generator lives on in the `archive/tts-packs` branch and the
`tts-packs-final` tag.

### Develop locally

```bash
python dev_server.py           # site + every API on http://localhost:8000, in-memory storage
python dev_server.py --fast    # short timers for quick testing
```

On `localhost` the site talks to the local API automatically. To point a local page at a
Vercel preview instead, add `?api=https://<preview>.vercel.app`.
Multiplayer locally: open the host on `localhost:8000` and other players on `127.0.0.1:8000`
(separate browser storage).

### Tests

```bash
pip install -r requirements-test.txt && python -m playwright install chromium
python -m pytest tests/                       # engine units, multiplayer HTTP suite, browser end-to-end, static site
node --test "tests/js/*.test.mjs"             # deck math, land recommender, essentials + pick tips
```

All of it runs in GitHub Actions on every push (`.github/workflows/tests.yml`) without
touching EDHREC/Scryfall/Recommander (fake card data). `GET /api/draft/health` reports
whether production storage is persistent (`multiplayerReady`).

### Production storage

Multiplayer needs Redis: in Vercel, open the project, Storage → Create → Upstash for Redis,
connect it to Production and Preview, and redeploy. Any of `KV_URL` / `REDIS_URL` /
`KV_REST_API_URL`+`KV_REST_API_TOKEN` / `UPSTASH_REDIS_REST_URL`+`UPSTASH_REDIS_REST_TOKEN` works.

### Optional Google sign-in

Players can sign in with Google to keep every finished deck (its share link then never expires) and see
their draft stats on `decks.html`. It's entirely optional: no game endpoint reads accounts, and nothing
appears until the server has a Client ID. To switch it on:

1. In [Google Cloud Console](https://console.cloud.google.com/), pick or create a project, then
   APIs & Services → OAuth consent screen: choose External, fill in the app name and support email,
   and publish it (the only scopes used are the defaults: openid, profile).
2. APIs & Services → Credentials → Create credentials → OAuth client ID → Web application.
   Under Authorized JavaScript origins add `https://edhrandomizer.github.io` and `http://localhost:8000`
   (no redirect URIs needed). Copy the Client ID (it's public, not a secret).
3. In Vercel, the API project → Settings → Environment Variables: add `GOOGLE_CLIENT_ID` with that
   Client ID for Production and Preview, then redeploy.

Only the Google account id, first name and picture are stored, never the email address. Players can
delete their account from the My decks page. To try the account pages locally without Google, run
`python dev_server.py --dev-login` (a fake sign-in, only with the in-memory store).

## Local Usage

### Prerequisites

```bash
pip install -r requirements.txt
playwright install chromium
```

### Running the Scraper

Scrape all timeframes:
```bash
python scrape_edhrec_playwright.py
```

Scrape a specific timeframe:
```bash
python scrape_edhrec_playwright.py --timeframe 2year
python scrape_edhrec_playwright.py --timeframe month
python scrape_edhrec_playwright.py --timeframe week
```

Show browser window (not headless):
```bash
python scrape_edhrec_playwright.py --no-headless
```

Custom output directory:
```bash
python scrape_edhrec_playwright.py --output-dir custom/path
```

## GitHub Actions Workflow

The workflow (`.github/workflows/update-commander-data.yml`) runs **3 parallel jobs**:

1. **scrape-2year** - Scrapes 2-year data
2. **scrape-month** - Scrapes month data  
3. **scrape-week** - Scrapes week data
4. **commit-changes** - Combines all CSVs and commits if changed

### Schedule

- **Automatic**: Every night at 4 AM UTC
  - 12 AM EST / 9 PM PST (previous day)
  - 1 AM EDT / 10 PM PDT (previous day)

### Manual Trigger

1. Go to **Actions** tab in GitHub
2. Select **Update Commander Data** workflow
3. Click **Run workflow** → **Run workflow**

### Why Parallel Jobs?

- **Faster**: All 3 timeframes scrape simultaneously (~2 min total instead of ~6 min)
- **More reliable**: If one timeframe fails, the others still complete
- **Better visibility**: Can see which timeframe failed in the job list

## How GitHub Pages Auto-Updates

When the scraper updates the CSV files:

1. **Scraper runs** → Downloads latest data from EDHRec (3 parallel jobs)
2. **CSVs updated** → New data written to `docs/data/*.csv`
3. **Bot commits** → GitHub Actions bot commits: "🤖 Update commander data - 2024-10-20 04:00:00 UTC"
4. **Pages rebuilds** → GitHub Pages detects commit in `/docs` folder
5. **Site deploys** → New files go live in ~1-2 minutes
6. **Users see updates** → Next page load fetches new CSV data

**No manual intervention needed!** 🎉

## Architecture

```
GitHub Actions (4 AM UTC)
    ↓
3 Parallel Jobs:
├─ scrape-2year  → top_commanders_2year.csv
├─ scrape-month  → top_commanders_month.csv  
└─ scrape-week   → top_commanders_week.csv
    ↓
commit-changes → Combines all CSVs → Commits to repo
    ↓
GitHub Pages → Rebuilds site
    ↓
JavaScript App → Loads updated CSV data
```

## Why Playwright?

We switched from Selenium to Playwright because:

- ✅ **Much more stable** - No connection reset errors
- ✅ **Better memory management** - Can handle 4000+ commanders
- ✅ **Built-in waiting** - Smarter element detection
- ✅ **Modern API** - Cleaner, more reliable code
- ✅ **Active development** - Better maintained than Selenium

## Data Format

The scraper maintains the exact CSV format from EDHRec exports:

```csv
Rank,Colors,CMC,Name,Rarity,Type,Card Kingdom,TCGPlayer,Face to Face,Cardmarket,Cardhoarder,Salt,Decks
1,W,U,B,R,G,9,The Ur-Dragon,mythic,Creature,29.99,35,21.39,29.14,0.03,1.97,39975
```

## Troubleshooting

### Workflow Fails
- Check the Actions tab for error logs
- Verify that Playwright can access EDHRec
- Ensure repository has write permissions enabled for Actions

### Data Not Updating
- Check if the workflow ran successfully in Actions tab
- Verify changes were detected (EDHRec data might not change daily)
- Clear browser cache if old data is still showing

### Local Test Fails
- Make sure you ran `playwright install chromium`
- Check that `docs/data/` directory exists
- Try running with `--no-headless` to see what's happening

## Configuration

### Change Schedule

Edit `.github/workflows/update-commander-data.yml`:

```yaml
schedule:
  - cron: '0 4 * * *'  # Change this line
```

Cron format: `minute hour day month weekday`
- `0 4 * * *` = 4 AM every day
- `0 */6 * * *` = Every 6 hours
- `0 0 * * 0` = Midnight every Sunday

### Change Commander Count

Edit `scrape_edhrec_playwright.py`, modify `max_clicks`:

```python
self.load_all_commanders(max_clicks=39)  # 39 clicks = ~4000 commanders
```

## Contributing

When modifying the scraper:
1. Test locally first with `python scrape_edhrec_playwright.py --timeframe week`
2. Verify CSV format matches expected structure
3. Check that frontend still loads data correctly
4. Commit changes and let GitHub Actions test the workflow

## License

This scraper respects EDHRec's data and is intended for personal/educational use with their publicly available data.
