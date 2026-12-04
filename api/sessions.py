"""
Lobby sessions API (Vercel serverless function).

A session is the multiplayer lobby: players join, the host rolls commander perks,
everyone picks and locks a commander, then the Arena Draft starts (api/draft.py).

Routes (JSON):
  POST /api/sessions/create            {playerName, perksCount, draftSettings}
  POST /api/sessions/join              {sessionCode, playerName, link?: {site: moxfield|archidekt, user}}
  POST /api/sessions/rejoin            {sessionCode, playerId}
  POST /api/sessions/update-name       {sessionCode, playerId, playerName}
  POST /api/sessions/roll-perks        {sessionCode, playerId}            host only
  POST /api/sessions/mark-perks-seen   {sessionCode, playerId}            "ready": read my perks
  POST /api/sessions/update-settings   {sessionCode, playerId, perksCount, draft}   host only, in the lobby
  POST /api/sessions/generate-commanders {sessionCode, playerId, colors}   server rolls this player's choices once
  POST /api/sessions/select-commander  {sessionCode, playerId, index}   (remembered; auto-lock uses it)
  POST /api/sessions/lock-commander    {sessionCode, playerId, index}   (or legacy commanderUrl + commanderData)
  POST /api/sessions/force-advance     {sessionCode, playerId}            host only
  POST /api/sessions/kick              {sessionCode, playerId, kickPlayerId}  host only
  POST /api/sessions/heartbeat         {sessionCode, playerId}            "I'm here" (every ~10s)
  POST /api/sessions/claim-host        {sessionCode, playerId}            take over when the host is gone
  GET  /api/sessions/{code}            (players carry a computed `online` flag)

Consistency rules (these prevent lobby desyncs):
- every write is a read-modify-write under a per-session lock (session_mutex)
- reads never write (polling only refreshes the TTL)
- "everyone locked in" only counts players who haven't been kicked
"""

import contextlib
import csv
import json
import os
import random
import re
import string
import time
import uuid
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, List, Optional

from api.kvstore import MemoryStore, get_store
from api.perk_roller import handle_roll_perks_request

SESSION_TTL = 12 * 60 * 60     # refreshed on every read/write, so active lobbies never expire
MAX_PLAYERS = 4
MAX_PERKS = 6                  # 4 commander perk types + drafting perk types
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ==========================================
# STORAGE
# ==========================================

def _key(code: str) -> str:
    return f'session:{code}'


def is_persistent() -> bool:
    return not isinstance(get_store(), MemoryStore)


def get_session(code: str) -> Optional[Dict[str, Any]]:
    if not code:
        return None
    raw = get_store().get(_key(code.upper()))
    return json.loads(raw) if raw else None


def save_session(session: Dict[str, Any]) -> None:
    session['updated_at'] = time.time()
    get_store().set(_key(session['sessionCode']), json.dumps(session), ex=SESSION_TTL)


PRESENCE_SECONDS = 90      # "online" = checked in this recently (background tabs only tick ~once a minute)


def _k_seen(code: str, player_id: str) -> str:
    return f'session:{code.upper()}:seen:{player_id}'


def mark_seen(code: str, player_id: Optional[str]) -> None:
    if player_id:
        get_store().set(_k_seen(code, player_id), '1', ex=PRESENCE_SECONDS)


def with_presence(session: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of the session with each player's `online` flag (presence lives outside the document)."""
    out = dict(session)
    keys = [_k_seen(session['sessionCode'], p['id']) for p in session.get('players', [])]
    seen = get_store().multi_get(keys) if keys else []
    out['players'] = [dict(p, online=v is not None) for p, v in zip(session.get('players', []), seen)]
    return out


def touch_session(code: str) -> None:
    """Keep an active lobby alive without rewriting it (no read-modify-write)."""
    get_store().expire(_key(code.upper()), SESSION_TTL)


@contextlib.contextmanager
def session_mutex(code: str, timeout: float = 8.0):
    """Serialize writes to one session across concurrent requests and serverless instances."""
    store = get_store()
    key = f'lock:session:{code.upper()}'
    token = uuid.uuid4().hex
    deadline = time.time() + timeout
    acquired = False
    while time.time() < deadline:
        if store.set_nx(key, token, ex=10):
            acquired = True
            break
        time.sleep(0.02)
    if not acquired:
        # Writing without the lock could silently lose another player's change: ask the client to retry.
        print(f'[sessions] lock timeout for {code}')
        raise SessionError(503, 'The game is busy right now; please try again')
    try:
        yield
    finally:
        if acquired and store.get(key) == token:
            store.delete(key)


# ==========================================
# HELPERS
# ==========================================

def generate_session_code() -> str:
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=5))


def generate_player_id() -> str:
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=16))


PROFILE_SITES = ('moxfield', 'archidekt')
_USERNAME = re.compile(r'[A-Za-z0-9_.\-]{1,40}')


def player_link(raw: Any) -> Optional[Dict[str, str]]:
    """A signed-in player's Moxfield or Archidekt username, so the lobby can link their name to that profile."""
    if not isinstance(raw, dict) or raw.get('site') not in PROFILE_SITES:
        return None
    user = str(raw.get('user') or '').strip()
    return {'site': raw['site'], 'user': user} if _USERNAME.fullmatch(user) else None


def new_player(number: int, name: str, link: Any = None) -> Dict[str, Any]:
    return {
        'id': generate_player_id(),
        'number': number,
        'name': name,
        'link': player_link(link),
        'perks': [],
        'hasSeenPerks': False,
        'commanders': [],
        'commandersGenerated': False,
        'commanderUrl': None,
        'commanderData': None,
        'commanderLocked': False,
        'selectedCommanderIndex': None,
    }


def active_players(session: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [p for p in session.get('players', []) if not p.get('isKicked')]


def all_locked(session: Dict[str, Any]) -> bool:
    players = active_players(session)
    return bool(players) and all(p.get('commanderLocked') for p in players)


def edhrec_slug(name: str) -> str:
    import re
    import unicodedata
    base = unicodedata.normalize('NFD', name.split(' // ')[0])
    base = ''.join(ch for ch in base if unicodedata.category(ch) != 'Mn').lower()
    base = re.sub(r'[^a-z0-9\s-]', '', base).strip()
    return re.sub(r'[\s-]+', '-', base)


def random_popular_commander(max_rank: int = 300) -> Dict[str, Any]:
    """A real commander for players who never picked one (used by force-advance)."""
    path = os.path.join(ROOT, 'docs', 'data', 'top_commanders_month.csv')
    names: List[str] = []
    try:
        with open(path, encoding='utf-8') as f:
            for row in csv.DictReader(f):
                if row.get('Rank', '').isdigit() and int(row['Rank']) <= max_rank and ' // ' not in row['Name']:
                    names.append(row['Name'])
    except OSError as e:
        print(f'[sessions] could not read commander rankings: {e}')
    name = random.choice(names) if names else "Atraxa, Praetors' Voice"
    return {'name': name, 'edhrec_url': f'https://edhrec.com/commanders/{edhrec_slug(name)}', 'auto_generated': True}


def normalized_draft_settings(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from api.draft_engine import normalize_settings
    return normalize_settings(raw or {})


def cors_headers() -> Dict[str, str]:
    return {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type',
    }


class SessionError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _code(data: Dict[str, Any]) -> str:
    return str(data.get('sessionCode') or '').strip().upper()


def _free_number(session: Dict[str, Any]) -> int:
    """Lowest seat number not used by a player who's still in the game (kicked players free theirs)."""
    taken = {p.get('number') for p in active_players(session)}
    return next(n for n in range(1, MAX_PLAYERS + 2) if n not in taken)


def _load(code: str) -> Dict[str, Any]:
    session = get_session(code)
    if not session:
        raise SessionError(404, 'Session not found')
    return session


def _player(session: Dict[str, Any], player_id: str) -> Dict[str, Any]:
    player = next((p for p in session['players'] if p['id'] == player_id), None)
    if not player:
        raise SessionError(404, 'Player not found')
    return player


# ==========================================
# OPERATIONS (request data -> response; easy to test)
# ==========================================

DEFAULT_COMMANDER_SECONDS = 90     # commander selection timer (0 = none)
DEFAULT_PERKS_SECONDS = 20          # time to read your perks before everyone moves on (0 = wait for everyone to ready up)
LAUNCH_COUNTDOWN_SECONDS = 20       # everyone locked in: time to read the table's commanders (pools build meanwhile)
AUTO_LOCK_GRACE = 3.0               # seconds after the deadline before the server locks in for stragglers


def _period(value) -> str:
    return value if value in ('week', 'month', '2year') else 'month'


def _commander_seconds(value) -> int:
    try:
        return max(0, min(600, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_COMMANDER_SECONDS


def _perks_seconds(value) -> int:
    try:
        return max(0, min(300, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_PERKS_SECONDS


def _perks_ready(player: Dict[str, Any]) -> bool:
    return bool(player.get('hasSeenPerks')) or not player.get('perks')


def _maybe_finish_perks(session: Dict[str, Any], force: bool = False) -> bool:
    """Perks phase: once everyone has readied up (or the reading timer ran out, or the host moves on),
    everyone goes to commander selection together and its timer starts."""
    if session.get('state') != 'perks':
        return False
    deadline = session.get('perksDeadline')
    if not (force or all(_perks_ready(p) for p in active_players(session)) or (deadline and time.time() >= deadline)):
        return False
    for p in session['players']:
        p['hasSeenPerks'] = True
    session['state'] = 'selecting'
    session['perksDeadline'] = None
    _start_commander_timer(session)
    return True


def _start_commander_timer(session: Dict[str, Any]) -> None:
    secs = (session.get('settings') or {}).get('commanderSeconds', DEFAULT_COMMANDER_SECONDS)
    session['commanderDeadline'] = time.time() + secs if secs else None


def _mark_ready(session: Dict[str, Any]) -> None:
    """Everyone is locked in: the draft starts after the launch countdown (none when playing alone)."""
    session['state'] = 'complete'
    if not session.get('launchAt'):
        solo = len(active_players(session)) <= 1
        session['launchAt'] = time.time() + (0 if solo else LAUNCH_COUNTDOWN_SECONDS)


def _auto_lock(session: Dict[str, Any]) -> None:
    """Lock in a commander for everyone who hasn't: the one they last selected (else their first choice;
    a random popular one only if they never got choices)."""
    for player in active_players(session):
        if player.get('commanderLocked'):
            continue
        commanders = player.get('commanders') or []
        if commanders:
            index = player.get('selectedCommanderIndex')
            if not isinstance(index, int) or not 0 <= index < len(commanders):
                index = 0
            chosen = commanders[index]
            player['selectedCommanderIndex'] = index
        else:
            chosen = random_popular_commander()
            player['selectedCommanderIndex'] = 0
        player['commanderUrl'] = chosen.get('edhrec_url') or chosen.get('url') or ''
        player['commanderData'] = chosen
        player['commanderLocked'] = True
        player['autoLocked'] = True
        player['hasSeenPerks'] = True     # they're past the perks screen now
    _mark_ready(session)


def op_create(data: Dict[str, Any]) -> Dict[str, Any]:
    name = (data.get('playerName') or '').strip()[:20] or 'Player 1'
    try:
        perks_count = max(0, min(MAX_PERKS, int(data.get('perksCount', 3))))
    except (TypeError, ValueError):
        perks_count = 3
    code = generate_session_code()
    while get_session(code):
        code = generate_session_code()
    host = new_player(1, name, data.get('link'))
    session = {
        'sessionCode': code,
        'hostId': host['id'],
        'state': 'waiting',          # waiting -> perks (ready up) -> selecting -> complete (all locked) -> drafting
        'settings': {
            'perksCount': perks_count,
            'commanderPeriod': _period(data.get('commanderPeriod')),
            'commanderSeconds': _commander_seconds(data.get('commanderSeconds', DEFAULT_COMMANDER_SECONDS)),
            'perksSeconds': _perks_seconds(data.get('perksSeconds', DEFAULT_PERKS_SECONDS)),
            'draft': normalized_draft_settings(data.get('draftSettings')),
        },
        'players': [host],
        'draftId': None,
        'created_at': time.time(),
    }
    save_session(session)
    mark_seen(code, host['id'])
    return {'sessionCode': code, 'playerId': host['id'], 'sessionData': with_presence(session)}


def op_join(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        if len(active_players(session)) >= MAX_PLAYERS:
            raise SessionError(400, 'Session is full')
        if session['state'] not in ('waiting', 'rolling', 'perks', 'selecting'):
            raise SessionError(400, 'This game has already started drafting')
        number = _free_number(session)
        name = (data.get('playerName') or '').strip()[:20] or f'Player {number}'
        player = new_player(number, name, data.get('link'))
        if session['state'] in ('perks', 'selecting'):
            player['hasSeenPerks'] = True        # perks were dealt before they came: nothing to read
        session['players'].append(player)
        save_session(session)
    mark_seen(code, player['id'])
    return {'playerId': player['id'], 'sessionData': with_presence(session)}


def op_rejoin(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = next((p for p in session['players'] if p['id'] == data.get('playerId')), None)
        if not player:
            raise SessionError(404, 'Player not found in this session')
        if player.get('isKicked'):
            if session.get('draftId') or session['state'] == 'drafting':
                raise SessionError(409, 'The draft already started without you')
            if len(active_players(session)) >= MAX_PLAYERS:
                raise SessionError(400, 'Session is full')
            if player.get('number') in {p.get('number') for p in active_players(session)}:
                player['number'] = _free_number(session)
            player['isKicked'] = False
            player.pop('kickedAt', None)
            if session['state'] == 'complete' and not player.get('commanderLocked'):
                session['state'] = 'selecting'      # the game waits for their commander again
                session.pop('launchAt', None)
            save_session(session)
        else:
            touch_session(code)
    mark_seen(code, player['id'])
    return {'playerId': player['id'], 'sessionData': with_presence(session), 'rejoined': True}


def op_update_name(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        name = (data.get('playerName') or '').strip()[:20]
        if name:
            player['name'] = name
            save_session(session)
    return session


def op_update_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    """Host changes game settings while everyone is still in the lobby."""
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only the host can change settings')
        if session['state'] != 'waiting':
            raise SessionError(409, 'Settings are locked once the game starts')
        settings = session.setdefault('settings', {})
        if 'perksCount' in data:
            try:
                settings['perksCount'] = max(0, min(MAX_PERKS, int(data['perksCount'])))
            except (TypeError, ValueError):
                raise SessionError(400, 'Invalid perks count')
        if 'commanderPeriod' in data:
            settings['commanderPeriod'] = _period(data['commanderPeriod'])
        if 'commanderSeconds' in data:
            settings['commanderSeconds'] = _commander_seconds(data['commanderSeconds'])
        if 'perksSeconds' in data:
            settings['perksSeconds'] = _perks_seconds(data['perksSeconds'])
        if isinstance(data.get('draft'), dict):
            merged = dict(settings.get('draft') or {})
            merged.update(data['draft'])
            settings['draft'] = normalized_draft_settings(merged)
        save_session(session)
    return session


def op_roll_perks(data: Dict[str, Any]) -> Dict[str, Any]:
    """Host starts the game: everyone gets their perks (or none, if perks are off)."""
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        if session['state'] not in ('waiting', 'rolling'):
            return session   # already rolled: idempotent, never re-roll mid-game
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only the host can start the game')
        if int((session.get('settings') or {}).get('perksCount', 3)) == 0:
            for p in session['players']:
                p['perks'] = []
                p['hasSeenPerks'] = True
            session['state'] = 'selecting'
            _start_commander_timer(session)
            save_session(session)
            return session
        ok, status, message, updated = handle_roll_perks_request(session, data.get('playerId'))
        if not ok:
            raise SessionError(status, message)
        for p in updated['players']:
            p['perks'] = dedupe_perks(p.get('perks') or [])
            p['hasSeenPerks'] = False
        # Everyone reads their perks and readies up; the commander timer starts when they're done.
        updated['state'] = 'perks'
        secs = _perks_seconds((updated.get('settings') or {}).get('perksSeconds', DEFAULT_PERKS_SECONDS))
        updated['perksDeadline'] = time.time() + secs if secs else None
        updated['commanderDeadline'] = None
        _maybe_finish_perks(updated)              # nobody has any perks to read
        save_session(updated)
    return updated


PERK_FIELDS = ('id', 'name', 'rarity', 'description', 'perkPhase', 'effects', 'icon', 'type', 'group')


def perk_catalog() -> Dict[str, Dict[str, Any]]:
    """Every perk by id, with its type (for "one of each type"), group name and icon."""
    from api.perk_roller import PerkRoller
    roller = PerkRoller()
    catalog: Dict[str, Dict[str, Any]] = {}
    for group in roller.perks_data.get('perkTypes', []):
        for perk in group.get('perks', []):
            entry = dict(perk)
            entry['type'] = perk.get('type') or group.get('type') or roller.get_perk_type(perk)
            entry['group'] = group.get('name')
            entry.setdefault('perkPhase', 'drafting')
            catalog[perk['id']] = entry
    return catalog


def public_perk(perk: Dict[str, Any]) -> Dict[str, Any]:
    return {k: perk.get(k) for k in PERK_FIELDS if perk.get(k) is not None}


def dedupe_perks(perks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """At most one perk of each type per player; duplicates become an unused type of the same rarity."""
    catalog = perk_catalog()
    perks = [catalog.get(p.get('id'), p) for p in perks]
    rolled_types = {p.get('type') for p in perks}
    out: List[Dict[str, Any]] = []
    used = set()
    for perk in perks:
        if perk.get('type') in used:
            free = [q for q in catalog.values() if q['type'] not in used | rolled_types]
            same_rarity = [q for q in free if q.get('rarity') == perk.get('rarity')]
            if not (same_rarity or free):
                continue
            perk = random.choice(same_rarity or free)
        used.add(perk.get('type'))
        out.append(public_perk(perk))
    return out


def op_generate_commanders(data: Dict[str, Any]) -> Dict[str, Any]:
    """Roll this player's commander choices on the server, applying their perks. Only once per game."""
    from api.commanders import generate_commanders
    from api.draft import get_engine
    code = _code(data)
    session = _load(code)
    player = _player(session, data.get('playerId'))
    if player.get('commandersGenerated'):
        return session
    if session['state'] not in ('selecting', 'complete'):
        raise SessionError(409, 'Commanders are chosen after the game starts')
    # Nobody is offered a commander another player is choosing from (or already locked in).
    taken = {(p.get('commanderData') or {}).get('name') for p in active_players(session) if p.get('commanderLocked')}
    taken |= {c.get('name') for p in active_players(session) if p['id'] != player['id'] for c in p.get('commanders') or []}
    try:
        draft_settings = (session.get('settings') or {}).get('draft') or {}
        commanders = generate_commanders(get_engine().source, player.get('perks') or [], data.get('colors'),
                                         exclude={t for t in taken if t},
                                         period=(session.get('settings') or {}).get('commanderPeriod', 'month'),
                                         fit=draft_settings.get('commanderFit', True) is not False,
                                         curve=draft_settings.get('popularityCurve', True) is not False,
                                         new_bias=draft_settings.get('newCommanderBias', 'normal'))
    except ValueError as e:
        raise SessionError(400, str(e))
    if not commanders:
        raise SessionError(502, 'Could not find commanders right now; please try again')
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if not player.get('commandersGenerated'):
            player['commanders'] = commanders
            player['commandersGenerated'] = True
            player['colorSelections'] = data.get('colors') or []
            save_session(session)
    return session


def op_mark_perks_seen(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if not player.get('hasSeenPerks'):
            player['hasSeenPerks'] = True
            _maybe_finish_perks(session)          # the last one to ready up starts commander selection
            save_session(session)
    return {'success': True, 'sessionData': with_presence(session)}


def op_update_commanders(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if player.get('commandersGenerated') and not data.get('force'):
            raise SessionError(403, 'Commanders already generated. Cannot regenerate.')
        if player.get('commanderLocked'):
            raise SessionError(409, 'Commander already locked')
        player['commanders'] = (data.get('commanders') or [])[:10]
        player['commandersGenerated'] = True
        if data.get('colorSelections') is not None:
            player['colorSelections'] = data['colorSelections']
        save_session(session)
    return session


def op_select_commander(data: Dict[str, Any]) -> Dict[str, Any]:
    """Remember which commander the player has selected (not locked), so time running out locks that one."""
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        try:
            index = int(data.get('index'))
        except (TypeError, ValueError):
            raise SessionError(400, 'Choose one of your commanders')
        if not 0 <= index < len(player.get('commanders') or []):
            raise SessionError(400, 'Choose one of your commanders')
        if not player.get('commanderLocked') and player.get('selectedCommanderIndex') != index:
            player['selectedCommanderIndex'] = index
            save_session(session)
    return {'success': True, 'index': index}


def op_lock_commander(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if session.get('draftId'):
            return session
        if not player.get('commanderLocked'):
            if data.get('index') is not None:
                # Pick one of the commanders the server rolled for this player.
                choices = player.get('commanders') or []
                try:
                    index = int(data['index'])
                    chosen = choices[index]
                except (TypeError, ValueError, IndexError):
                    raise SessionError(400, 'Choose one of your commanders')
                player['commanderUrl'] = chosen.get('edhrec_url', '')
                player['commanderData'] = chosen
                player['selectedCommanderIndex'] = index
            else:
                commander_data = data.get('commanderData') or {}
                player['commanderUrl'] = data.get('commanderUrl') or ''
                player['commanderData'] = commander_data
                if 'selectedCommanderIndex' in commander_data:
                    player['selectedCommanderIndex'] = commander_data['selectedCommanderIndex']
            player['commanderLocked'] = True
        if all_locked(session):
            _mark_ready(session)            # ready to draft; any client may now start it
        save_session(session)
    return session


def op_force_advance(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only the host can force advance')
        if session.get('state') == 'perks':
            _maybe_finish_perks(session, force=True)
            save_session(session)
            return session
        _auto_lock(session)
        save_session(session)
    return session


def op_kick(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only host can kick players')
        if data.get('playerId') == data.get('kickPlayerId'):
            raise SessionError(400, 'Cannot kick yourself')
        target = _player(session, data.get('kickPlayerId'))
        target['isKicked'] = True
        target['kickedAt'] = time.time()
        _maybe_finish_perks(session)
        if session['state'] in ('waiting', 'rolling', 'selecting') and all_locked(session):
            _mark_ready(session)            # the kicked player was the only one not locked in
        save_session(session)
    return {'sessionData': session, 'kickedPlayer': {'id': target['id'], 'name': target.get('name', 'Unknown')}}


def op_heartbeat(data: Dict[str, Any]) -> Dict[str, Any]:
    code = _code(data)
    session = _load(code)
    _player(session, data.get('playerId'))
    touch_session(code)
    mark_seen(code, data.get('playerId'))
    return {'ok': True}


def op_claim_host(data: Dict[str, Any]) -> Dict[str, Any]:
    """Become the host when the current host has been gone for a while (closed the tab, lost wifi)."""
    code = _code(data)
    with session_mutex(code):
        session = _load(code)
        me = _player(session, data.get('playerId'))
        if me.get('isKicked'):
            raise SessionError(403, 'You are not in this game')
        if session['hostId'] == me['id']:
            return with_presence(session)
        if session.get('draftId'):
            raise SessionError(409, 'The draft has already started')
        host_here = get_store().get(_k_seen(code, session['hostId'])) is not None
        host = next((p for p in session['players'] if p['id'] == session['hostId']), None)
        if host_here and host and not host.get('isKicked'):
            raise SessionError(409, 'The host is still here')
        session['hostId'] = me['id']
        save_session(session)
    mark_seen(code, me['id'])
    return with_presence(session)


def op_get(code: str) -> Dict[str, Any]:
    session = _load(code.upper())
    perks_deadline = session.get('perksDeadline')
    if session.get('state') == 'perks' and perks_deadline and time.time() >= perks_deadline:
        # Perk reading time is up: everyone moves on to commander selection together.
        with session_mutex(code.upper()):
            session = _load(code.upper())
            if _maybe_finish_perks(session):
                save_session(session)
    deadline = session.get('commanderDeadline')
    if session.get('state') == 'selecting' and deadline and time.time() > deadline + AUTO_LOCK_GRACE:
        # Commander timer ran out: lock in for whoever hasn't chosen (the only write a read can trigger).
        with session_mutex(code.upper()):
            session = _load(code.upper())
            if session.get('state') == 'selecting':
                _auto_lock(session)
                save_session(session)
    touch_session(code)
    return dict(with_presence(session), serverNow=time.time())


def op_test_perks() -> Dict[str, Any]:
    path = os.path.join(ROOT, 'docs', 'data', 'perks.json')
    result = {'perks_path': path, 'file_exists': os.path.exists(path), 'loaded': False, 'error': None}
    try:
        with open(path, encoding='utf-8') as f:
            perks = json.load(f)
        result.update(loaded=True, version=perks.get('version', 'unknown'),
                      perk_count=sum(len(t.get('perks', [])) for t in perks.get('perkTypes', [])))
    except Exception as e:  # noqa: BLE001 - diagnostic endpoint
        result['error'] = str(e)
    return result


POST_ROUTES = {
    '/create': op_create, '': op_create,
    '/join': op_join, '/rejoin': op_rejoin, '/update-name': op_update_name,
    '/roll-perks': op_roll_perks, '/roll-powerups': op_roll_perks, '/start': op_roll_perks,
    '/update-settings': op_update_settings, '/generate-commanders': op_generate_commanders,
    '/mark-perks-seen': op_mark_perks_seen, '/update-commanders': op_update_commanders,
    '/select-commander': op_select_commander, '/lock-commander': op_lock_commander, '/force-advance': op_force_advance,
    '/kick': op_kick, '/heartbeat': op_heartbeat, '/claim-host': op_claim_host,
}


def route(method: str, path: str, data: Dict[str, Any]):
    path = path.split('?')[0].rstrip('/')
    if path.startswith('/api/sessions'):
        path = path[len('/api/sessions'):]
    try:
        if method == 'POST':
            if path == '/test-perks':
                return 200, op_test_perks()
            op = POST_ROUTES.get(path)
            if not op:
                return 404, {'error': True, 'message': f'Endpoint not found: {path}'}
            return 200, op(data)
        if method == 'GET' and path and '/' not in path[1:]:
            return 200, op_get(path.strip('/'))
        return 404, {'error': True, 'message': f'Endpoint not found: {path}'}
    except SessionError as e:
        return e.status, {'error': True, 'message': str(e)}
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        return 500, {'error': True, 'message': f'Server error: {e}'}


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(200)
        for k, v in cors_headers().items():
            self.send_header(k, v)
        self.send_header('Access-Control-Max-Age', '86400')
        self.end_headers()

    def _send(self, status: int, payload: Dict[str, Any]):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        for k, v in cors_headers().items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0) or 0)
        raw = self.rfile.read(length).decode('utf-8') if length else ''
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._send(400, {'error': True, 'message': 'Invalid JSON'})
            return
        self._send(*route('POST', self.path, data))

    def do_GET(self):
        self._send(*route('GET', self.path, {}))
