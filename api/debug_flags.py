"""Playtest flags: press D in a draft, tap the flag, and note what felt wrong ("this card doesn't belong in this
round", "this comes up too often"). Each flag saves the note together with a snapshot of the round as the server
saw it (the round's special type, all offered cards with their roles, prices and EDHREC numbers, the picks so
far, the deck's targets), so it can be reviewed later with scripts/flags.py.

Flags hold card data and notes only: no player names or ids."""
import json
import time
import uuid
from typing import Any, Dict, List

FLAGS_KEY = 'debug:flags'
MAX_FLAGS = 300            # oldest flags are dropped past this
MAX_NOTE = 2000
MAX_CLIENT = 12000         # bytes of client-side context kept per flag
CATEGORIES = ('card', 'odds', 'label', 'tip', 'ui', 'other')

_CARD_FIELDS = ('name', 'price', 'cmc', 'typeLine', 'type', 'roles', 'cutTags', 'synergy', 'inclusion', 'source',
                'gameChanger', 'winKinds', 'colorIdentity', 'rarity', 'archetype', 'tech')


def card_summary(card: Dict[str, Any]) -> Dict[str, Any]:
    return {k: card[k] for k in _CARD_FIELDS if card.get(k) not in (None, '', [])}


def _snapshot(engine, draft_id: str, player_id: str, r: int) -> Dict[str, Any]:
    """What the server knew about this player's round r."""
    meta = engine._load_meta(draft_id)
    me = engine._player(meta, player_id)
    if not me:
        return {}
    offers_raw = engine.store.hget(engine._k_offers(draft_id, player_id), str(r))
    picked = engine._in_pick_order(engine._picked_cards(draft_id, player_id))
    info = engine.round_info(meta, r) if 0 <= r < meta['totalRounds'] else None
    return {
        'phase': meta['phase'], 'round': r, 'totalRounds': meta['totalRounds'],
        'roundInfo': info, 'settings': meta['settings'],
        'commander': (me.get('commander') or {}).get('name'), 'theme': me.get('theme'),
        'perks': [p.get('id') for p in me.get('perks') or []],
        'targets': me.get('targets'),
        'offers': [card_summary(c) for c in (json.loads(offers_raw) if offers_raw else [])],
        'picks': [card_summary(c) for c in picked],
        'schedule': [e.get('special') or e.get('kind') for e in engine._schedule(meta)],
    }


def save_flag(engine, body: Dict[str, Any]) -> Dict[str, Any]:
    draft_id = str(body.get('draftId') or '').upper()
    player_id = str(body.get('playerId') or '')
    r = int(body.get('round', -1))
    category = body.get('category') if body.get('category') in CATEGORIES else 'other'
    note = str(body.get('note') or '')[:MAX_NOTE]
    client = body.get('client') or {}
    client_json = json.dumps(client)
    if len(client_json) > MAX_CLIENT:
        client = {'truncated': client_json[:MAX_CLIENT]}
    try:
        snap = _snapshot(engine, draft_id, player_id, r) if draft_id else {}
    except Exception as e:  # noqa: BLE001 - a flag should still save if the draft has expired
        snap = {'error': str(e)}
    flag = {'id': uuid.uuid4().hex[:10], 'at': time.time(), 'draftId': draft_id, 'category': category,
            'card': str(body.get('card') or '')[:200] or None, 'note': note, 'server': snap, 'client': client}
    store = engine.store
    store.hset_many(FLAGS_KEY, {flag['id']: json.dumps(flag)})
    _prune(store)
    return {'ok': True, 'id': flag['id']}


def _prune(store) -> None:
    allf = store.hgetall(FLAGS_KEY)
    if len(allf) <= MAX_FLAGS:
        return
    by_age = sorted(allf.items(), key=lambda kv: json.loads(kv[1]).get('at', 0))
    for fid, _ in by_age[:len(allf) - MAX_FLAGS]:
        store.hdel(FLAGS_KEY, fid)


def list_flags(store) -> Dict[str, Any]:
    flags: List[Dict[str, Any]] = [json.loads(v) for v in store.hgetall(FLAGS_KEY).values()]
    flags.sort(key=lambda f: f.get('at', 0))
    return {'flags': flags}


def delete_flags(store, ids: List[str]) -> Dict[str, Any]:
    for fid in ids or []:
        store.hdel(FLAGS_KEY, str(fid))
    return {'ok': True, 'left': len(store.hgetall(FLAGS_KEY))}
