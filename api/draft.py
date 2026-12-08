"""
Draft API (Vercel serverless function).

Every draft starts from a lobby session; playing alone is just a lobby with one player.
This function also serves the lobby (/api/sessions/*, see api/sessions.py) so both always
share one process and store, even when no Redis is configured.

Routes (all JSON):
  POST /api/draft/start        {sessionCode, playerId}                 start the lobby's draft (any player, idempotent)
  GET  /api/draft/state/{id}?player={pid}&pool=1                       synced state for a player
  POST /api/draft/prep         {draftId, playerId, archetype|null}     Archetype Focus choice (null = decline)
  POST /api/draft/pick         {draftId, playerId, round, index, index2?}   index2 = Double Pick perk
  POST /api/draft/reroll       {draftId, playerId, round, seen}        Mulligan perk
  POST /api/draft/select       {draftId, playerId, round, index}       multiplayer: card picked if time runs out
  GET  /api/draft/table/{id}?player={pid}                              everyone's picks so far (live)
  GET  /api/draft/picks/{id}/{target}?player={pid}                     one player's picks (spectating)
  POST /api/draft/save-build   {draftId, playerId, keepRounds[], basics{W..C}}   deck builder autosave
  POST /api/draft/finalize     {draftId, playerId, keepRounds[], basics{W..C}, name}
  GET  /api/draft/deck/{code}                                          shared final deck
  GET  /api/draft/tts/{code}[?format=text]                             deck for the Tabletop Simulator importer
  GET  /api/draft/health                                               storage diagnostics
"""

import json
import re
import time
import traceback
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from api.draft_engine import DraftEngine, DraftError, archetypes_from_taglinks
from api.kvstore import get_store

_ENGINE: Optional[DraftEngine] = None
START_LOCK_SECONDS = 75     # a little over the function's 60s limit: a killed start is retried soon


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


COMMANDER_INFO_TTL = 7 * 86400


def commander_info(engine: DraftEngine, commander: str) -> Dict[str, Any]:
    """For the locked-in screen: the commander's most-played EDHREC themes, its EDHREC popularity rank,
    and its power tier (api/commander_power.py)."""
    slug = commander_slug(commander or '')
    if not slug:
        raise DraftError('Unknown commander', 400)
    key = f'cmdinfo2:{slug}'
    cached = engine.store.get(key)
    if cached:
        return json.loads(cached)
    try:
        page = engine.source.edhrec_page(slug, None, '')
    except AttributeError:          # card sources without EDHREC pages (tests)
        page = None
    info = {'slug': slug, 'themes': [a['name'] for a in archetypes_from_taglinks((page or {}).get('_taglinks'))][:3]}
    try:
        power = engine.power_lookup(slug)
    except Exception as e:  # noqa: BLE001
        print(f'[draft] commander power lookup failed: {e}')
        power = None
    info['rank'] = ((page or {}).get('card') or {}).get('rank') or (power or {}).get('rank')
    info['power'] = (power or {}).get('power')
    info['tier'] = (power or {}).get('tier')
    if page is not None:
        engine.store.set(key, json.dumps(info), ex=COMMANDER_INFO_TTL)
    return info


def _start_from_session(engine: DraftEngine, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    from api import sessions

    code = str(body.get('sessionCode') or '').strip().upper()
    player_id = body.get('playerId') or ''
    session = sessions.get_session(code)
    if not session:
        raise DraftError('Session not found', 404)
    if session.get('draftId'):
        try:
            phase = engine._load_meta(session['draftId']).get('phase')
        except DraftError:
            phase = None
        return 200, {'draftId': session['draftId'], 'alreadyStarted': True, 'phase': phase}
    active = sessions.active_players(session)
    if not any(p['id'] == player_id for p in active):
        raise DraftError('You are not in this lobby', 403)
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
                'perks': [{key: k.get(key) for key in ('id', 'name', 'rarity', 'description', 'perkPhase', 'effects', 'icon', 'type')}
                          for k in p.get('perks', []) if isinstance(k, dict)],
            })
        settings = dict((session.get('settings') or {}).get('draft') or {})
        # Round 1 starts when the launch countdown ends (or as soon as the pools are ready, if later).
        meta = engine.create_draft(players, settings, session_code=code, start_at=session.get('launchAt'))
        with sessions.session_mutex(code):
            session = sessions.get_session(code) or session
            if not session.get('draftId'):
                session['draftId'] = meta['id']
                session['state'] = 'drafting'
                sessions.save_session(session)
            draft_id = session['draftId']
        return 200, {'draftId': draft_id, 'phase': meta['phase']}
    except Exception:
        if store.get(start_key) == token:
            store.delete(start_key)   # let the next request retry
        raise


def route(method: str, path: str, query: Dict[str, str], body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    engine = get_engine()
    path = path.rstrip('/')
    if path.startswith('/api/draft'):
        path = path[len('/api/draft'):]
    parts = [p for p in path.split('/') if p]
    try:
        if method == 'POST' and parts == ['start']:
            return _start_from_session(engine, body)
        if method == 'GET' and parts == ['commander-info']:
            return 200, commander_info(engine, query.get('commander', ''))
        if method == 'GET' and len(parts) == 2 and parts[0] == 'state':
            return 200, engine.get_state(parts[1].upper(), query.get('player'), include_pool=query.get('pool') == '1')
        if method == 'POST' and parts == ['prep']:
            return 200, engine.submit_prep(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                           body.get('archetype') or None)
        if method == 'POST' and parts == ['pick']:
            index2 = body.get('index2')
            return 200, engine.submit_pick(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                           int(body.get('round', -1)), int(body.get('index', -1)),
                                           int(index2) if index2 is not None else None,
                                           [int(i) for i in body.get('indexes') or []])
        if method == 'POST' and parts == ['select']:
            return 200, engine.select_offer(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                            int(body.get('round', -1)), int(body.get('index', -1)))
        if method == 'POST' and parts == ['reroll']:
            return 200, engine.reroll(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                      int(body.get('round', -1)), int(body.get('seen', 0) or 0))
        if method == 'GET' and len(parts) == 2 and parts[0] == 'table':
            return 200, engine.get_table(parts[1].upper(), query.get('player'))
        if method == 'GET' and len(parts) == 3 and parts[0] == 'picks':
            return 200, engine.get_player_picks(parts[1].upper(), query.get('player'), parts[2])
        if method == 'POST' and parts == ['save-build']:
            return 200, engine.save_build(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                          body.get('keepRounds') or [], body.get('basics') or {}, body.get('commandTower'))
        if method == 'POST' and parts == ['finalize']:
            return 200, engine.finalize(str(body.get('draftId', '')).upper(), body.get('playerId', ''),
                                        body.get('keepRounds') or [], body.get('basics') or {}, body.get('name'),
                                        body.get('commandTower'))
        if method == 'GET' and len(parts) == 2 and parts[0] == 'deck':
            return 200, engine.get_shared_deck(parts[1])
        if method == 'GET' and len(parts) == 2 and parts[0] == 'tts':
            return 200, engine.tts_deck(parts[1])
        if parts and parts[0] == 'flags':
            from api import debug_flags
            if method == 'POST' and parts == ['flags']:
                return 200, debug_flags.save_flag(engine, body)
            if method == 'GET' and parts == ['flags']:
                return 200, debug_flags.list_flags(engine.store)
            if method == 'POST' and parts == ['flags', 'delete']:
                return 200, debug_flags.delete_flags(engine.store, body.get('ids') or [])
        if method == 'GET' and parts == ['health']:
            from api import sessions
            persistent = sessions.is_persistent()
            from api import kvstore
            return 200, {'ok': True, 'store': type(engine.store).__name__, 'storeConfiguredBy': kvstore.STORE_SOURCE,
                         'sessionsPersistent': persistent, 'multiplayerReady': persistent, 'serverTime': time.time()}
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

    def _send_text(self, status: int, text: str):
        body = text.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self._cors()
        self.end_headers()
        self.wfile.write(body)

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
        if parsed.path.startswith('/api/sessions'):
            from api import sessions
            status, payload = sessions.route(method, parsed.path, body)
        elif parsed.path.startswith('/api/account'):
            from api import accounts           # optional Google sign-in: never touches the game itself
            status, payload = accounts.route(method, parsed.path, body)
        else:
            status, payload = route(method, parsed.path, query, body)
        if status == 200 and query.get('format') == 'text' and 'deckList' in payload:
            self._send_text(status, payload['deckList'] + '\n')
            return
        self._send(status, payload)

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')
