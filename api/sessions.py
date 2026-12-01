"""
Lobby sessions API (Vercel serverless function).

A session is the multiplayer lobby: players join, the host rolls commander perks,
everyone picks and locks a commander, then the Arena Draft starts (api/draft.py).

Routes (JSON):
  POST /api/sessions/create            {playerName, perksCount, avatarMode, draftSettings}
  POST /api/sessions/join              {sessionCode, playerName}
  POST /api/sessions/rejoin            {sessionCode, playerId}
  POST /api/sessions/update-name       {sessionCode, playerId, playerName}
  POST /api/sessions/roll-perks        {sessionCode, playerId}            host only
  POST /api/sessions/mark-perks-seen   {sessionCode, playerId}
  POST /api/sessions/update-commanders {sessionCode, playerId, commanders, colorSelections, force}
  POST /api/sessions/lock-commander    {sessionCode, playerId, commanderUrl, commanderData}
  POST /api/sessions/force-advance     {sessionCode, playerId}            host only
  POST /api/sessions/kick              {sessionCode, playerId, kickPlayerId}  host only
  POST /api/sessions/heartbeat         {sessionCode, playerId}
  GET  /api/sessions/{code}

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
import string
import time
import uuid
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, List, Optional

from api.kvstore import MemoryStore, get_store
from api.perk_roller import handle_roll_perks_request

SESSION_TTL = 12 * 60 * 60     # refreshed on every read/write, so active lobbies never expire
MAX_PLAYERS = 4
MAX_PERKS = 4                  # only 4 commander perk types exist right now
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
        print(f'[sessions] lock timeout for {code}; proceeding without it')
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


def new_player(number: int, name: str) -> Dict[str, Any]:
    return {
        'id': generate_player_id(),
        'number': number,
        'name': name,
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

def op_create(data: Dict[str, Any]) -> Dict[str, Any]:
    name = (data.get('playerName') or '').strip()[:20] or 'Player 1'
    try:
        perks_count = max(1, min(MAX_PERKS, int(data.get('perksCount', 3))))
    except (TypeError, ValueError):
        perks_count = 3
    code = generate_session_code()
    while get_session(code):
        code = generate_session_code()
    host = new_player(1, name)
    session = {
        'sessionCode': code,
        'hostId': host['id'],
        'state': 'waiting',          # waiting -> selecting -> complete (all locked) -> drafting
        'settings': {
            'perksCount': perks_count,
            'avatarMode': bool(data.get('avatarMode', False)),
            'draft': normalized_draft_settings(data.get('draftSettings')),
        },
        'players': [host],
        'draftId': None,
        'created_at': time.time(),
    }
    save_session(session)
    return {'sessionCode': code, 'playerId': host['id'], 'sessionData': session}


def op_join(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        if len(session['players']) >= MAX_PLAYERS:
            raise SessionError(400, 'Session is full')
        if session['state'] not in ('waiting', 'rolling', 'selecting'):
            raise SessionError(400, 'This game has already started drafting')
        number = len(session['players']) + 1
        name = (data.get('playerName') or '').strip()[:20] or f'Player {number}'
        player = new_player(number, name)
        session['players'].append(player)
        save_session(session)
    return {'playerId': player['id'], 'sessionData': session}


def op_rejoin(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        player = next((p for p in session['players'] if p['id'] == data.get('playerId')), None)
        if not player:
            raise SessionError(404, 'Player not found in this session')
        if player.get('isKicked'):
            player['isKicked'] = False
            player.pop('kickedAt', None)
            save_session(session)
        else:
            touch_session(code)
    return {'playerId': player['id'], 'sessionData': session, 'rejoined': True}


def op_update_name(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        name = (data.get('playerName') or '').strip()[:20]
        if name:
            player['name'] = name
            save_session(session)
    return session


def op_roll_perks(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        if session['state'] not in ('waiting', 'rolling'):
            return session   # already rolled: idempotent, never re-roll mid-game
        ok, status, message, updated = handle_roll_perks_request(session, data.get('playerId'))
        if not ok:
            raise SessionError(status, message)
        save_session(updated)
    return updated


def op_mark_perks_seen(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if not player.get('hasSeenPerks'):
            player['hasSeenPerks'] = True
            save_session(session)
    return {'success': True}


def op_update_commanders(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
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


def op_lock_commander(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        player = _player(session, data.get('playerId'))
        if session.get('draftId'):
            return session
        commander_data = data.get('commanderData') or {}
        if not player.get('commanderLocked'):
            player['commanderUrl'] = data.get('commanderUrl') or ''
            player['commanderData'] = commander_data
            player['commanderLocked'] = True
            if 'selectedCommanderIndex' in commander_data:
                player['selectedCommanderIndex'] = commander_data['selectedCommanderIndex']
        if all_locked(session):
            session['state'] = 'complete'   # ready to draft; any client may now start it
        save_session(session)
    return session


def op_force_advance(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only the host can force advance')
        for player in active_players(session):
            if player.get('commanderLocked'):
                continue
            commanders = [c for c in player.get('commanders', []) if c.get('edhrec_url') or c.get('url')]
            if commanders:
                index = random.randrange(len(commanders))
                chosen = commanders[index]
                player['selectedCommanderIndex'] = index
            else:
                chosen = random_popular_commander()
                player['selectedCommanderIndex'] = 0
            player['commanderUrl'] = chosen.get('edhrec_url') or chosen.get('url') or ''
            player['commanderData'] = chosen
            player['commanderLocked'] = True
        session['state'] = 'complete'
        save_session(session)
    return session


def op_kick(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    with session_mutex(code):
        session = _load(code)
        if session['hostId'] != data.get('playerId'):
            raise SessionError(403, 'Only host can kick players')
        if data.get('playerId') == data.get('kickPlayerId'):
            raise SessionError(400, 'Cannot kick yourself')
        target = _player(session, data.get('kickPlayerId'))
        target['isKicked'] = True
        target['kickedAt'] = time.time()
        if session['state'] in ('waiting', 'rolling', 'selecting') and all_locked(session):
            session['state'] = 'complete'   # the kicked player was the only one not locked in
        save_session(session)
    return {'sessionData': session, 'kickedPlayer': {'id': target['id'], 'name': target.get('name', 'Unknown')}}


def op_heartbeat(data: Dict[str, Any]) -> Dict[str, Any]:
    code = (data.get('sessionCode') or '').upper()
    _load(code)
    touch_session(code)
    return {'ok': True}


def op_get(code: str) -> Dict[str, Any]:
    session = _load(code.upper())
    touch_session(code)
    return session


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
    '/roll-perks': op_roll_perks, '/roll-powerups': op_roll_perks,
    '/mark-perks-seen': op_mark_perks_seen, '/update-commanders': op_update_commanders,
    '/lock-commander': op_lock_commander, '/force-advance': op_force_advance,
    '/kick': op_kick, '/heartbeat': op_heartbeat,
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
