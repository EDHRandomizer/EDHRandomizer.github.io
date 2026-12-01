"""
Draft API (Vercel serverless function).

Routes (all JSON):
  POST /api/draft/start      {sessionCode, playerId, settings}            -> start a lobby draft (host only)
  POST /api/draft/start      {solo: true, playerName, commander{name,url}, settings} -> solo draft
  GET  /api/draft/state/{id}?player={pid}&pool=1                          -> synced state for a player
  POST /api/draft/pick       {draftId, playerId, round, index}
  POST /api/draft/finalize   {draftId, playerId, keepRounds[], basics{W..C}, name}
  GET  /api/draft/deck/{code}                                             -> shared final deck
"""

import json
import random
import re
import string
import traceback
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from api.draft_engine import DraftEngine, DraftError
from api.kvstore import get_store

_ENGINE: Optional[DraftEngine] = None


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
    slug = re.sub(r'[^a-z0-9\s-]', '', url_or_name.lower().split(' // ')[0])
    slug = re.sub(r'\s+', '-', slug.strip())
    return slug or None


def _start_from_session(engine: DraftEngine, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    from api import sessions  # imported lazily: it connects to Redis at import time

    code = (body.get('sessionCode') or '').upper()
    player_id = body.get('playerId') or ''
    session = sessions.get_session(code)
    if not session:
        raise DraftError('Session not found', 404)
    if session.get('draftId'):
        return 200, {'draftId': session['draftId'], 'alreadyStarted': True}
    if session.get('hostId') != player_id:
        raise DraftError('Only the host can start the draft', 403)
    active = [p for p in session.get('players', []) if not p.get('isKicked')]
    not_locked = [p.get('name') or f"Player {p.get('number')}" for p in active if not p.get('commanderLocked')]
    if not_locked:
        raise DraftError(f'Waiting for commanders: {", ".join(not_locked)}', 409)

    players = []
    for p in active:
        cdata = p.get('commanderData') or {}
        slug = commander_slug(p.get('commanderUrl') or cdata.get('name', ''))
        players.append({
            'id': p['id'], 'name': p.get('name'), 'number': p.get('number'),
            'commanderSlug': slug, 'commanderName': cdata.get('name'),
            'perks': [{'id': k.get('id'), 'name': k.get('name')} for k in p.get('perks', []) if isinstance(k, dict)],
        })
    meta = engine.create_draft(players, body.get('settings'), session_code=code)

    # Re-read the session so we don't clobber concurrent updates, then mark it.
    session = sessions.get_session(code) or session
    session['draftId'] = meta['id']
    session['state'] = 'drafting'
    sessions.update_session(code, session)
    return 200, {'draftId': meta['id']}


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
        if method == 'POST' and parts == ['finalize']:
            return 200, engine.finalize(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                        body.get('keepRounds') or [], body.get('basics') or {}, body.get('name'))
        if method == 'GET' and len(parts) == 2 and parts[0] == 'deck':
            return 200, engine.get_shared_deck(parts[1])
        if method == 'GET' and parts == ['health']:
            # Shows which storage backend is live (MemoryStore in production would break multiplayer).
            from api import sessions
            return 200, {'ok': True, 'store': type(engine.store).__name__,
                         'sessionsPersistent': bool(sessions.KV_ENABLED),
                         'sessionsStore': type(sessions.kv_client).__name__ if sessions.kv_client else 'memory'}
        return 404, {'error': True, 'message': f'Unknown draft endpoint: {method} {path}'}
    except DraftError as e:
        return e.status, {'error': True, 'message': str(e)}
    except (TypeError, ValueError) as e:
        return 400, {'error': True, 'message': f'Bad request: {e}'}
    except Exception as e:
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
