"""
Optional accounts: sign in with Google to keep your finished decks and see your draft stats.

Accounts sit beside the game, never inside it: no draft or lobby endpoint reads them, and a player who
never signs in gets exactly the same game. A signed-in page "claims" a finished deck by its code after the
fact (the done screen does it automatically), which copies the deck into the account and stops its share
link from expiring.

Sign-in is off until the GOOGLE_CLIENT_ID environment variable is set (the Client ID of a Google Cloud
OAuth "Web application" client); /api/account/config tells the page whether to show the button.

  GET  /api/account/config                         {enabled, clientId}
  POST /api/account/google   {credential}          Google ID token -> {token, profile}
  POST /api/account/me       {token}               {profile}
  POST /api/account/signout  {token}
  POST /api/account/claim    {token, codes: [...]} save finished decks (by share code) to the account
  POST /api/account/decks    {token}               {decks, stats}
  POST /api/account/forget   {token, code}         remove one deck from the account
  POST /api/account/delete   {token}               delete the account and everything saved in it

Stored (no expiry unless noted): acct:{id} profile; acct:{id}:decks hash code -> deck summary;
acct:{id}:deck:{code} the full deck; auth:{token} -> account id (expires after AUTH_TTL).
Only the Google account id, first name and picture are kept: no email address.
"""

import json
import os
import re
import secrets
import time
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Tuple

from api.kvstore import get_store

AUTH_TTL = 60 * 24 * 60 * 60        # a sign-in lasts 60 days on that browser
MAX_DECKS = 500                     # per account
MAX_CLAIM = 60                      # deck codes per claim request (the first sign-in imports local history)
GOOGLE_ISSUERS = {'accounts.google.com', 'https://accounts.google.com'}
TOKENINFO = 'https://oauth2.googleapis.com/tokeninfo?id_token='


class AccountError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# edhdraft.com's Google OAuth Client ID. It is public (every page using sign-in shows it); the
# GOOGLE_CLIENT_ID environment variable overrides it, and setting that to "" switches sign-in off.
DEFAULT_CLIENT_ID = '85650799946-24mfqoknho5hgah6fuialc1n4vls5jct.apps.googleusercontent.com'


PREFS_MAX = 40000                                # settings + presets, as JSON
NAME_MAX = 20                                   # the same limit as a player's name in a game
SITES = {'moxfield': 'Moxfield', 'archidekt': 'Archidekt'}
NAME_SOURCES = ('google', 'displayName', 'moxfield', 'archidekt')
USERNAME_RE = re.compile(r'[A-Za-z0-9_.\-]{1,40}')


def shown_name(profile: Dict[str, Any]) -> str:
    """The name you play under: your choice of a custom name, a linked username, or your Google first name."""
    source = profile.get('nameFrom') or 'google'
    chosen = profile.get(source) if source != 'google' else None
    return str(chosen or profile.get('name') or 'Player')[:NAME_MAX]


def client_id() -> str:
    return os.environ.get('GOOGLE_CLIENT_ID', DEFAULT_CLIENT_ID).strip()


def dev_login_enabled() -> bool:
    """A fake sign-in for trying the account pages locally: only `python dev_server.py --dev-login`, and
    only with the in-memory store, so it can never be switched on against real data."""
    from api.kvstore import MemoryStore
    return os.environ.get('EDH_DEV_LOGIN') == '1' and isinstance(get_store(), MemoryStore)


def _google_tokeninfo(credential: str) -> Dict[str, Any]:
    """Google checks the ID token's signature and expiry for us and returns its claims."""
    try:
        with urllib.request.urlopen(TOKENINFO + urllib.parse.quote(credential), timeout=8) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise AccountError('Google did not accept that sign-in', 401) from e
    except Exception as e:  # noqa: BLE001
        raise AccountError(f'Could not reach Google to check the sign-in: {e}', 502) from e


# Swappable for tests.
verify_google: Callable[[str], Dict[str, Any]] = _google_tokeninfo


def check_claims(claims: Dict[str, Any], audience: str, now: float) -> Dict[str, Any]:
    if claims.get('aud') != audience:
        raise AccountError('That sign-in was for a different site', 401)
    if claims.get('iss') not in GOOGLE_ISSUERS:
        raise AccountError('That sign-in did not come from Google', 401)
    if float(claims.get('exp') or 0) < now:
        raise AccountError('That sign-in has expired, please try again', 401)
    if not claims.get('sub'):
        raise AccountError('Google sent no account id', 401)
    return claims


class Accounts:
    def __init__(self, store, deck_lookup: Callable[[str], Optional[str]], clock=time.time):
        self.store = store
        self.deck_lookup = deck_lookup          # share code -> deck JSON (or None)
        self.clock = clock

    # --- keys
    @staticmethod
    def _k_acct(uid): return f'acct:{uid}'
    @staticmethod
    def _k_decks(uid): return f'acct:{uid}:decks'
    @staticmethod
    def _k_deck(uid, code): return f'acct:{uid}:deck:{code}'
    @staticmethod
    def _k_auth(token): return f'auth:{token}'

    @staticmethod
    def _k_prefs(uid): return f'acct:{uid}:prefs'

    def prefs(self, token, new: Any = None) -> Dict[str, Any]:
        """Your game settings: the last ones you used and your named presets (the browser decides their shape)."""
        uid = self._uid(token)
        if new is not None:
            raw = json.dumps(new, separators=(',', ':'))
            if not isinstance(new, dict) or len(raw) > PREFS_MAX:
                raise AccountError('Those settings are too large to save')
            self.store.set(self._k_prefs(uid), raw)
            return {'prefs': new}
        raw = self.store.get(self._k_prefs(uid))
        return {'prefs': json.loads(raw) if raw else None}

    # --- sign-in
    def sign_in_google(self, credential: str) -> Dict[str, Any]:
        audience = client_id()
        if not audience:
            raise AccountError('Sign-in is not set up on this server', 404)
        if not credential or len(credential) > 5000:
            raise AccountError('Missing Google credential')
        return self._sign_in(check_claims(verify_google(credential), audience, self.clock()))

    def _sign_in(self, claims: Dict[str, Any]) -> Dict[str, Any]:
        uid = 'g' + str(claims['sub'])
        raw = self.store.get(self._k_acct(uid))
        profile = json.loads(raw) if raw else {'id': uid, 'createdAt': self.clock()}
        profile.update({
            'name': str(claims.get('given_name') or claims.get('name') or 'Player')[:40],
            'picture': str(claims.get('picture') or '')[:500],
            'lastSeen': self.clock(),
        })
        self.store.set(self._k_acct(uid), json.dumps(profile))
        token = secrets.token_urlsafe(32)
        self.store.set(self._k_auth(token), uid, ex=AUTH_TTL)
        return {'token': token, 'profile': self._public(profile)}

    def sign_in_dev(self, name: str) -> Dict[str, Any]:
        return self._sign_in({'sub': 'dev-' + (name or 'player').lower()[:20], 'given_name': name or 'Dev player'})

    def _uid(self, token: Optional[str]) -> str:
        uid = self.store.get(self._k_auth(str(token))) if token and len(str(token)) < 100 else None
        if not uid:
            raise AccountError('Please sign in again', 401)
        return uid

    def _profile(self, uid: str) -> Dict[str, Any]:
        raw = self.store.get(self._k_acct(uid))
        if not raw:
            raise AccountError('Please sign in again', 401)
        return json.loads(raw)

    @staticmethod
    def _public(profile: Dict[str, Any]) -> Dict[str, Any]:
        return {'name': shown_name(profile), 'googleName': profile.get('name'), 'picture': profile.get('picture'),
                'since': profile.get('createdAt'), 'nameFrom': profile.get('nameFrom') or 'google',
                'displayName': profile.get('displayName') or '', 'moxfield': profile.get('moxfield') or '',
                'archidekt': profile.get('archidekt') or ''}

    def update_profile(self, token, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Your name in games, and your Moxfield / Archidekt usernames (shown as links on your decks page)."""
        uid = self._uid(token)
        profile = self._profile(uid)
        if 'displayName' in changes:
            name = ' '.join(str(changes.get('displayName') or '').split())
            if len(name) > NAME_MAX:
                raise AccountError(f'Names can be up to {NAME_MAX} characters')
            profile['displayName'] = name
        for site in SITES:
            if site in changes:
                user = str(changes.get(site) or '').strip().lstrip('@')
                if user and not USERNAME_RE.fullmatch(user):
                    raise AccountError(f"That doesn't look like a {SITES[site]} username")
                profile[site] = user
        if 'nameFrom' in changes:
            source = changes.get('nameFrom')
            if source not in NAME_SOURCES:
                raise AccountError('Unknown name choice')
            profile['nameFrom'] = source
        source = profile.get('nameFrom') or 'google'
        if source != 'google' and not profile.get(source):
            raise AccountError({'displayName': 'Type the name you want to use', 'moxfield': 'Add your Moxfield username first',
                                'archidekt': 'Add your Archidekt username first'}[source])
        self.store.set(self._k_acct(uid), json.dumps(profile))
        return {'profile': self._public(profile)}

    def me(self, token) -> Dict[str, Any]:
        uid = self._uid(token)
        decks = len(self.store.hgetall(self._k_decks(uid)))
        return {'profile': {**self._public(self._profile(uid)), 'decks': decks}}

    def sign_out(self, token) -> Dict[str, Any]:
        if token and len(str(token)) < 100:
            self.store.delete(self._k_auth(str(token)))
        return {'ok': True}

    # --- decks
    def claim(self, token, codes: List[str]) -> Dict[str, Any]:
        """Save finished decks to the account (again is fine: an edited deck replaces its old copy)."""
        uid = self._uid(token)
        have = self.store.hgetall(self._k_decks(uid))
        saved, missing = [], []
        for code in [str(c).upper().strip() for c in (codes or [])][:MAX_CLAIM]:
            if not code or len(code) > 16:
                continue
            raw = self.deck_lookup(code)
            if not raw:
                missing.append(code)
                continue
            if code not in have and len(have) >= MAX_DECKS:
                raise AccountError(f'You have {MAX_DECKS} saved decks: remove some to save more', 409)
            deck = json.loads(raw)
            summary = deck_summary(deck, self.clock())
            self.store.set(self._k_deck(uid, code), raw)
            self.store.hset_many(self._k_decks(uid), {code: json.dumps(summary)})
            self.store.set(f'deck:{code}', raw)          # its share link no longer expires
            have[code] = summary
            saved.append(code)
        return {'saved': saved, 'missing': missing, 'decks': len(have)}

    def decks(self, token) -> Dict[str, Any]:
        uid = self._uid(token)
        summaries = [json.loads(v) for v in self.store.hgetall(self._k_decks(uid)).values()]
        summaries.sort(key=lambda d: d.get('createdAt') or 0, reverse=True)
        return {'profile': self._public(self._profile(uid)), 'decks': summaries, 'stats': deck_stats(summaries)}

    def forget(self, token, code: str) -> Dict[str, Any]:
        uid = self._uid(token)
        code = str(code or '').upper().strip()
        self.store.hdel(self._k_decks(uid), code)
        self.store.delete(self._k_deck(uid, code))
        return {'ok': True}

    def delete_account(self, token) -> Dict[str, Any]:
        uid = self._uid(token)
        for code in self.store.hgetall(self._k_decks(uid)):
            self.store.delete(self._k_deck(uid, code))
        self.store.delete(self._k_decks(uid))
        self.store.delete(self._k_prefs(uid))
        self.store.delete(self._k_acct(uid))
        self.store.delete(self._k_auth(str(token)))
        return {'ok': True}


def _cmc(card: Dict[str, Any]) -> float:
    try:
        return float(card.get('cmc') or 0)
    except (TypeError, ValueError):
        return 0.0


def deck_summary(deck: Dict[str, Any], now: float) -> Dict[str, Any]:
    """What the history list and the stats need from a deck (the full deck is stored separately)."""
    cmd = deck.get('commander') or {}
    cards = deck.get('cards') or []
    spells = [c for c in cards if 'Land' not in str(c.get('type') or c.get('typeLine') or '')]
    basics = sum(int(n or 0) for n in (deck.get('basics') or {}).values())
    return {
        'code': deck.get('code'),
        'name': deck.get('name'),
        'commander': {'name': cmd.get('name'), 'colorIdentity': cmd.get('colorIdentity') or [],
                      'art': cmd.get('artCrop') or cmd.get('image') or ''},
        'createdAt': deck.get('createdAt') or now,
        'savedAt': now,
        'cardCount': 1 + len(cards) + basics,
        'drafted': len(cards),                      # picks kept in the deck (no commander, no basics)
        'avgManaValue': round(sum(_cmc(c) for c in spells) / len(spells), 2) if spells else 0,
        'spells': [c.get('name') for c in spells][:120],
        'types': dict(Counter(str(c.get('type') or 'Other') for c in cards)),
        'autoBuilt': bool(deck.get('autoBuilt')),
    }


def deck_stats(summaries: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not summaries:
        return {'decks': 0}
    colors = Counter()
    for d in summaries:
        ci = d['commander'].get('colorIdentity') or []
        colors.update(ci or ['C'])
    commanders = Counter(d['commander'].get('name') for d in summaries if d['commander'].get('name'))
    cards = Counter(n for d in summaries for n in set(d.get('spells') or []))
    types = Counter()
    for d in summaries:
        types.update(d.get('types') or {})
    sizes = Counter(len(d['commander'].get('colorIdentity') or []) for d in summaries)
    avg = [d.get('avgManaValue') for d in summaries if d.get('avgManaValue')]
    return {
        'decks': len(summaries),
        'cardsDrafted': sum(int(d.get('drafted') or 0) for d in summaries),
        'colors': {c: colors.get(c, 0) for c in 'WUBRGC'},
        'colorCounts': {str(k): v for k, v in sorted(sizes.items())},
        'topCommanders': [{'name': n, 'count': c} for n, c in commanders.most_common(5)],
        'topCards': [{'name': n, 'count': c} for n, c in cards.most_common(8) if c > 1],
        'types': dict(types.most_common()),
        'avgManaValue': round(sum(avg) / len(avg), 2) if avg else 0,
        'firstDeck': min(d.get('createdAt') or 0 for d in summaries),
    }


_ACCOUNTS: Optional[Accounts] = None


def get_accounts() -> Accounts:
    global _ACCOUNTS
    if _ACCOUNTS is None:
        store = get_store()
        _ACCOUNTS = Accounts(store, lambda code: store.get(f'deck:{code}'))
    return _ACCOUNTS


def set_accounts(accounts: Optional[Accounts]) -> None:
    global _ACCOUNTS
    _ACCOUNTS = accounts


def route(method: str, path: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    parts = [p for p in path.rstrip('/').split('/') if p][2:]       # after /api/account
    try:
        if method == 'GET' and parts == ['config']:
            cid = client_id()
            dev = dev_login_enabled()
            return 200, {'enabled': bool(cid) or dev, 'clientId': cid or None, **({'devLogin': True} if dev else {})}
        acc = get_accounts()
        token = body.get('token')
        if method == 'POST' and parts == ['google']:
            return 200, acc.sign_in_google(str(body.get('credential') or ''))
        if method == 'POST' and parts == ['dev-login'] and dev_login_enabled():
            return 200, acc.sign_in_dev(str(body.get('name') or 'Dev player')[:20])
        if method == 'POST' and parts == ['me']:
            return 200, acc.me(token)
        if method == 'POST' and parts == ['signout']:
            return 200, acc.sign_out(token)
        if method == 'POST' and parts == ['claim']:
            codes = body.get('codes') or ([body['code']] if body.get('code') else [])
            return 200, acc.claim(token, codes if isinstance(codes, list) else [])
        if method == 'POST' and parts == ['profile']:
            return 200, acc.update_profile(token, {k: body[k] for k in ('displayName', 'nameFrom', *SITES) if k in body})
        if method == 'POST' and parts == ['prefs']:
            return 200, acc.prefs(token, body.get('prefs'))
        if method == 'POST' and parts == ['decks']:
            return 200, acc.decks(token)
        if method == 'POST' and parts == ['forget']:
            return 200, acc.forget(token, body.get('code'))
        if method == 'POST' and parts == ['delete']:
            return 200, acc.delete_account(token)
        return 404, {'error': True, 'message': f'Unknown account endpoint: {method} {path}'}
    except AccountError as e:
        return e.status, {'error': True, 'message': str(e)}
