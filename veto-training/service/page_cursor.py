"""Server-owned boundaries for adjacent pages. No payloads or open database cursors."""

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import secrets
from threading import Lock


def changed(db, collection):
    """Invalidate positions in the same transaction as the catalog mutation."""
    db.execute("""
        INSERT INTO page_versions (collection, version) VALUES (%s, %s)
        ON CONFLICT (collection) DO UPDATE SET version = excluded.version
    """, (collection, secrets.token_hex(16)))


def scope_digest(db, collection, *query):
    state = db.execute("""
        SELECT current_database() AS database, current_schema() AS namespace,
               (SELECT version FROM page_versions WHERE collection = %s) AS version
    """, (collection,)).fetchone()
    return sha256(repr((state, collection, query)).encode()).digest()


@dataclass(frozen=True)
class Position:
    scope: bytes
    page: int
    first: tuple
    last: tuple
    count: int
    total: int
    selected_page: int | None


# Handles keep file names and sort keys out of URLs. A restart or eviction
# resolves the requested page against current data using the numbered query.
_positions = OrderedDict()
_lock = Lock()
_salt = secrets.token_bytes(32)


def remember(position):
    token = sha256(_salt + repr(position).encode()).hexdigest()
    with _lock:
        _positions[token] = position
        _positions.move_to_end(token)
        if len(_positions) > 1024:
            _positions.popitem(last=False)
    return token


def resume(token, scope, page):
    if not isinstance(token, str):
        raise ValueError("分页游标需要是文本。")
    with _lock:
        position = _positions.get(token)
        if position and position.scope == scope and abs(page - position.page) <= 1:
            _positions.move_to_end(token)
            return position
    return None
