"""
Draft API (Vercel serverless function).

Routes (all JSON):
  POST /api/draft/start        {sessionCode, playerId}                 start the lobby's draft (any player, idempotent)
  POST /api/draft/start        {solo: true, playerName, commander{name,url}, settings}   solo draft
  GET  /api/draft/state/{id}?player={pid}&pool=1                       synced state for a player
  POST /api/draft/pick         {draftId, playerId, round, index}
  POST /api/draft/save-build   {draftId, playerId, keepRounds[], basics{W..C}}   deck builder autosave
  POST /api/draft/finalize     {draftId, playerId, keepRounds[], basics{W..C}, name}
  GET  /api/draft/deck/{code}                                          shared final deck
  GET  /api/draft/health                                               storage diagnostics
"""

import json
import random
import re
import string
import time
import traceback
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from api.draft_engine import DraftEngine, DraftError
from api.kvstore import get_store

_ENGINE: Optional[DraftEngine] = None
START_LOCK_SECONDS = 120


def get_engine() -> DraftEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = DraftEngine(get_store())
    return _ENGINE


def set_engine(engine: DraftEngine) -> None:
    global _ENGINE
    _ENGINE = engine


def commander_slug(url_or_name: str) -> Optional[str]:
    if not url_or_name:
        return None
    m = re.search(r'/commanders/([a-z0-9\-]+)', url_or_name)
    if m:
        return m.group(1)
    base = unicodedata.normalize('NFD', url_or_name.split(' // ')[0])
    base = ''.join(ch for ch in base if unicodedata.category(ch) != 'Mn').lower()
    base = re.sub(r'[^a-z0-9\s-]', '', base).strip()
    return re.sub(r'[\s-]+', '-', base) or None


def _start_from_session(engine: DraftEngine, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    from api import sessions

    code = (body.get('sessionCode') or '').upper()
    player_id = body.get('playerId') or ''
    session = sessions.get_session(code)
    if not session:
        raise DraftError('Session not found', 404)
    if session.get('draftId'):
        return 200, {'draftId': session['draftId'], 'alreadyStarted': True}
    if not any(p['id'] == player_id for p in session.get('players', [])):
        raise DraftError('You are not in this lobby', 403)
    active = sessions.active_players(session)
    waiting = [p.get('name') or f"Player {p.get('number')}" for p in active if not p.get('commanderLocked')]
    if waiting:
        raise DraftError(f'Waiting for commanders: {", ".join(waiting)}', 409)

    # Exactly one request builds the draft; everyone else is told it's on the way.
    store = engine.store
    start_key = f'session:{code}:draftstart'
    token = uuid.uuid4().hex
    if not store.set_nx(start_key, token, ex=START_LOCK_SECONDS):
        return 202, {'starting': True}
    try:
        players = []
        for p in active:
            cdata = p.get('commanderData') or {}
            players.append({
                'id': p['id'], 'name': p.get('name'), 'number': p.get('number'),
                'commanderSlug': commander_slug(p.get('commanderUrl') or cdata.get('edhrec_url') or cdata.get('name', '')),
                'commanderName': cdata.get('name'),
                'perks': [{'id': k.get('id'), 'name': k.get('name')} for k in p.get('perks', []) if isinstance(k, dict)],
            })
        settings = dict((session.get('settings') or {}).get('draft') or {})
        meta = engine.create_draft(players, settings, session_code=code)
        with sessions.session_mutex(code):
            session = sessions.get_session(code) or session
            if not session.get('draftId'):
                session['draftId'] = meta['id']
                session['state'] = 'drafting'
                sessions.save_session(session)
            draft_id = session['draftId']
        return 200, {'draftId': draft_id}
    except Exception:
        if store.get(start_key) == token:
            store.delete(start_key)   # let the next request retry
        raise


def _start_solo(engine: DraftEngine, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    commander = body.get('commander') or {}
    slug = commander_slug(commander.get('url') or commander.get('name', ''))
    if not slug:
        raise DraftError('Pick a commander first')
    player_id = ''.join(random.choices(string.ascii_lowercase + string.digits, k=16))
    name = (body.get('playerName') or 'You').strip()[:20] or 'You'
    meta = engine.create_draft([{
        'id': player_id, 'name': name, 'number': 1,
        'commanderSlug': slug, 'commanderName': commander.get('name'),
    }], body.get('settings'))
    return 200, {'draftId': meta['id'], 'playerId': player_id}


def route(method: str, path: str, query: Dict[str, str], body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    engine = get_engine()
    path = path.rstrip('/')
    if path.startswith('/api/draft'):
        path = path[len('/api/draft'):]
    parts = [p for p in path.split('/') if p]
    try:
        if method == 'POST' and parts == ['start']:
            return _start_solo(engine, body) if body.get('solo') else _start_from_session(engine, body)
        if method == 'GET' and len(parts) == 2 and parts[0] == 'state':
            return 200, engine.get_state(parts[1].upper(), query.get('player'), include_pool=query.get('pool') == '1')
        if method == 'POST' and parts == ['pick']:
            return 200, engine.submit_pick(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                           int(body.get('round', -1)), int(body.get('index', -1)))
        if method == 'POST' and parts == ['save-build']:
            return 200, engine.save_build(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                          body.get('keepRounds') or [], body.get('basics') or {}, body.get('commandTower'))
        if method == 'POST' and parts == ['finalize']:
            return 200, engine.finalize(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                        body.get('keepRounds') or [], body.get('basics') or {}, body.get('name'),
                                        body.get('commandTower'))
        if method == 'GET' and len(parts) == 2 and parts[0] == 'deck':
            return 200, engine.get_shared_deck(parts[1])
        if method == 'GET' and parts == ['health']:
            from api import sessions
            persistent = sessions.is_persistent()
            return 200, {'ok': True, 'store': type(engine.store).__name__, 'sessionsPersistent': persistent,
                         'multiplayerReady': persistent, 'serverTime': time.time()}
        return 404, {'error': True, 'message': f'Unknown draft endpoint: {method} {path}'}
    except DraftError as e:
        return e.status, {'error': True, 'message': str(e)}
    except (TypeError, ValueError) as e:
        return 400, {'error': True, 'message': f'Bad request: {e}'}
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        return 500, {'error': True, 'message': f'Server error: {e}'}


class handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')

    def _send(self, status: int, payload: Dict[str, Any]):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(200)
        self._cors()
        self.send_header('Access-Control-Max-Age', '86400')
        self.end_headers()

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        body: Dict[str, Any] = {}
        if method == 'POST':
            length = int(self.headers.get('Content-Length', 0) or 0)
            raw = self.rfile.read(length).decode('utf-8') if length else ''
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                self._send(400, {'error': True, 'message': 'Invalid JSON'})
                return
        status, payload = route(method, parsed.path, query, body)
        self._send(status, payload)

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')
