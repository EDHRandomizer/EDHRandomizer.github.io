"""
Tiny key-value store abstraction used by the draft API.

Backends:
- RedisStore: TCP Redis (redis:// or rediss:// URL, e.g. Vercel KV / Upstash KV_URL)
- UpstashRestStore: Upstash REST API (https:// URL + token), no extra dependencies
- MemoryStore: in-process dict, used for local development and tests

Only the operations the draft engine needs are implemented. All values are
strings; callers JSON-encode/decode themselves.
"""

import json
import os
import threading
import time
import urllib.request
from typing import Dict, List, Optional, Tuple


class MemoryStore:
    """In-memory store with TTL support. Thread-safe for the local dev server."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._values: Dict[str, str] = {}
        self._hashes: Dict[str, Dict[str, str]] = {}
        self._expires: Dict[str, float] = {}
        self._lock = threading.RLock()

    def _purge(self, key: str) -> None:
        exp = self._expires.get(key)
        if exp is not None and self._clock() >= exp:
            self._values.pop(key, None)
            self._hashes.pop(key, None)
            self._expires.pop(key, None)

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            self._purge(key)
            return self._values.get(key)

    def set(self, key: str, value: str, ex: Optional[int] = None) -> None:
        with self._lock:
            self._values[key] = value
            if ex:
                self._expires[key] = self._clock() + ex
            else:
                self._expires.pop(key, None)

    def set_nx(self, key: str, value: str, ex: Optional[int] = None) -> bool:
        with self._lock:
            self._purge(key)
            if key in self._values:
                return False
            self.set(key, value, ex)
            return True

    def delete(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)
            self._hashes.pop(key, None)
            self._expires.pop(key, None)

    def expire(self, key: str, seconds: int) -> None:
        with self._lock:
            if key in self._values or key in self._hashes:
                self._expires[key] = self._clock() + seconds

    def hsetnx(self, key: str, field: str, value: str) -> bool:
        with self._lock:
            self._purge(key)
            h = self._hashes.setdefault(key, {})
            if field in h:
                return False
            h[field] = value
            return True

    def hset_many(self, key: str, mapping: Dict[str, str]) -> None:
        with self._lock:
            self._purge(key)
            self._hashes.setdefault(key, {}).update(mapping)

    def hget(self, key: str, field: str) -> Optional[str]:
        with self._lock:
            self._purge(key)
            return self._hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> Dict[str, str]:
        with self._lock:
            self._purge(key)
            return dict(self._hashes.get(key, {}))

    def hdel(self, key: str, field: str) -> None:
        with self._lock:
            self._purge(key)
            self._hashes.get(key, {}).pop(field, None)

    def multi_hget(self, pairs: List[Tuple[str, str]]) -> List[Optional[str]]:
        return [self.hget(k, f) for k, f in pairs]

    def set_many(self, mapping: Dict[str, str], ex: Optional[int] = None) -> None:
        for k, v in mapping.items():
            self.set(k, v, ex=ex)

    def multi_get(self, keys: List[str]) -> List[Optional[str]]:
        return [self.get(k) for k in keys]


class RedisStore:
    """TCP Redis via the `redis` package."""

    def __init__(self, url: str):
        import redis  # imported lazily so local dev/tests don't need it
        self._r = redis.from_url(url, decode_responses=True, socket_timeout=5)

    def get(self, key):
        return self._r.get(key)

    def set(self, key, value, ex=None):
        self._r.set(key, value, ex=ex)

    def set_nx(self, key, value, ex=None):
        return bool(self._r.set(key, value, ex=ex, nx=True))

    def delete(self, key):
        self._r.delete(key)

    def expire(self, key, seconds):
        self._r.expire(key, seconds)

    def hsetnx(self, key, field, value):
        return bool(self._r.hsetnx(key, field, value))

    def hset_many(self, key, mapping):
        if mapping:
            self._r.hset(key, mapping=mapping)

    def hget(self, key, field):
        return self._r.hget(key, field)

    def hgetall(self, key):
        return self._r.hgetall(key) or {}

    def hdel(self, key, field):
        self._r.hdel(key, field)

    def multi_hget(self, pairs):
        if not pairs:
            return []
        pipe = self._r.pipeline(transaction=False)
        for k, f in pairs:
            pipe.hget(k, f)
        return pipe.execute()

    def multi_get(self, keys):
        if not keys:
            return []
        return self._r.mget(keys)

    def set_many(self, mapping, ex=None):
        if mapping:
            pipe = self._r.pipeline(transaction=False)
            for k, v in mapping.items():
                pipe.set(k, v, ex=ex)
            pipe.execute()


class UpstashRestStore:
    """Upstash Redis REST API (https URL + bearer token)."""

    def __init__(self, url: str, token: str):
        self._url = url.rstrip('/')
        self._token = token

    def _post(self, path: str, payload):
        req = urllib.request.Request(
            self._url + path,
            data=json.dumps(payload).encode('utf-8'),
            headers={
                'Authorization': f'Bearer {self._token}',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def _cmd(self, *args):
        out = self._post('', [str(a) for a in args])
        if 'error' in out:
            raise RuntimeError(out['error'])
        return out.get('result')

    def _pipeline(self, commands):
        if not commands:
            return []
        out = self._post('/pipeline', [[str(a) for a in c] for c in commands])
        return [item.get('result') for item in out]

    def get(self, key):
        return self._cmd('GET', key)

    def set(self, key, value, ex=None):
        if ex:
            self._cmd('SET', key, value, 'EX', int(ex))
        else:
            self._cmd('SET', key, value)

    def set_nx(self, key, value, ex=None):
        args = ['SET', key, value, 'NX']
        if ex:
            args += ['EX', int(ex)]
        return self._cmd(*args) == 'OK'

    def delete(self, key):
        self._cmd('DEL', key)

    def expire(self, key, seconds):
        self._cmd('EXPIRE', key, int(seconds))

    def hsetnx(self, key, field, value):
        return self._cmd('HSETNX', key, field, value) == 1

    def hset_many(self, key, mapping):
        if mapping:
            args = ['HSET', key]
            for f, v in mapping.items():
                args += [f, v]
            self._cmd(*args)

    def hget(self, key, field):
        return self._cmd('HGET', key, field)

    def hgetall(self, key):
        flat = self._cmd('HGETALL', key) or []
        return {flat[i]: flat[i + 1] for i in range(0, len(flat), 2)}

    def hdel(self, key, field):
        self._cmd('HDEL', key, field)

    def multi_hget(self, pairs):
        return self._pipeline([['HGET', k, f] for k, f in pairs])

    def multi_get(self, keys):
        if not keys:
            return []
        return self._cmd('MGET', *keys)

    def set_many(self, mapping, ex=None):
        items = list(mapping.items())
        for i in range(0, len(items), 100):      # keep each request well under Upstash's size limit
            self._pipeline([['SET', k, v] + (['EX', int(ex)] if ex else []) for k, v in items[i:i + 100]])


_STORE = None
STORE_SOURCE = 'memory'      # which environment variable configured the store (name only, for /health)


def _env_ending(*suffixes: str):
    """(name, value) of the first env var named SUFFIX or <PREFIX>_SUFFIX.

    Vercel's Upstash integration can add a custom prefix (e.g. DB_PREFIX_KV_REST_API_URL),
    so match on the suffix instead of exact names. Read-only tokens are never used for writes.
    """
    for suffix in suffixes:
        if os.environ.get(suffix):
            return suffix, os.environ[suffix]
    for suffix in suffixes:
        for name in sorted(os.environ):
            if name.endswith('_' + suffix) and 'READ_ONLY' not in name and os.environ[name]:
                return name, os.environ[name]
    return None, None


def get_store():
    """Return the process-wide store, choosing a backend from environment variables.

    Prefers Upstash REST (no extra dependencies, works everywhere), then TCP Redis.
    """
    global _STORE, STORE_SOURCE
    if _STORE is not None:
        return _STORE

    rest_name, rest_url = _env_ending('KV_REST_API_URL', 'UPSTASH_REDIS_REST_URL')
    _, rest_token = _env_ending('KV_REST_API_TOKEN', 'UPSTASH_REDIS_REST_TOKEN')
    if rest_url and rest_token and rest_url.startswith('http'):
        try:
            store = UpstashRestStore(rest_url, rest_token)
            store.get('__ping__')
            _STORE, STORE_SOURCE = store, rest_name
            print(f'[kvstore] Using Upstash REST ({rest_name})')
            return _STORE
        except Exception as e:  # fall through to TCP / memory
            print(f'[kvstore] Upstash REST unavailable ({rest_name}): {e}')

    tcp_name, tcp_url = _env_ending('KV_URL', 'REDIS_URL')
    if tcp_url and tcp_url.startswith(('redis://', 'rediss://')):
        try:
            store = RedisStore(tcp_url)
            store.get('__ping__')
            _STORE, STORE_SOURCE = store, tcp_name
            print(f'[kvstore] Using TCP Redis ({tcp_name})')
            return _STORE
        except Exception as e:
            print(f'[kvstore] TCP Redis unavailable ({tcp_name}): {e}')

    print('[kvstore] No Redis configured - using in-memory store')
    _STORE, STORE_SOURCE = MemoryStore(), 'memory'
    return _STORE


def set_store(store) -> None:
    """Override the process-wide store (tests and the local dev server)."""
    global _STORE
    _STORE = store
