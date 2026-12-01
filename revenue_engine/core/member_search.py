"""
Member search, served from memory.

The member table is searched as the user types (Review, Admin pickers). A
substring search cannot use an index, so in SQL every keystroke scanned the
whole table twice (count + page): seconds per search once the Account List
grew past 100k rows on the small Azure SQL tier. Instead the columns the
search needs are held in this process (about 200 bytes a member) and searched
here, in a few milliseconds, with no database work per keystroke.

Keeping it current:
  - the API's own writes update it: put() after a member is created,
    reload() after an Account List import;
  - changes made outside this process (scripts) are noticed by a cheap
    signature query (count, highest id, active count, latest updated_at),
    run at most every RECHECK_SECONDS; a changed signature reloads.

One index per database (tests use a new SQLite file each), one API process
(infra runs a single replica with one worker), so there is nothing to share.
"""

import heapq
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Optional

from engine.db import get_connection, is_mssql

log = logging.getLogger("core.member_search")

# How often a search re-checks the table's signature for changes made outside this process.
RECHECK_SECONDS = float(os.environ.get("MEMBER_SEARCH_RECHECK_SECONDS", "15"))

_COLUMNS = ("id, name, entity_code, premier_entity_code, alliant_entity_code, account_id, "
            "billing_city, billing_state, billing_zip, is_active")
_SIGNATURE_SQL = ("SELECT COUNT(*) AS n, MAX(id) AS max_id, SUM(is_active) AS active, "
                  "MAX(updated_at) AS updated FROM member")

# Ranks, best first. Within a rank results stay in name order.
_RANK_CODE, _RANK_NAME_START, _RANK_WORD_START, _RANK_OTHER = range(4)
_KEYS = tuple(c.strip() for c in _COLUMNS.split(","))
_ID, _NAME, _IS_ACTIVE = _KEYS.index("id"), _KEYS.index("name"), _KEYS.index("is_active")
_CODES = tuple(_KEYS.index(c) for c in ("entity_code", "premier_entity_code", "alliant_entity_code"))
_CITY = _KEYS.index("billing_city")
_NOT_WORD = re.compile(r"[\W_]+")


class _View:
    """Members in name order as parallel tuples, so a search is a few plain loops over strings."""

    __slots__ = ("rows", "haystacks", "word_names", "codes")

    def __init__(self, rows: list[tuple]) -> None:
        self.rows = tuple(rows)                                   # the member's columns, in _KEYS order
        names = [(r[_NAME] or "").casefold() for r in rows]
        self.codes = tuple(                                       # casefolded entity codes
            tuple({str(r[i]).strip().casefold() for i in _CODES if r[i]}) for r in rows
        )
        # What a search word has to be in: name, entity codes, city (casefolded). Starts with the name.
        self.haystacks = tuple(
            " ".join([name, *codes, (r[_CITY] or "").casefold()])
            for r, name, codes in zip(rows, names, self.codes)
        )
        # " mercy general st mary s": finding " mer" in it is "a word of the name starts with mer".
        self.word_names = tuple(" " + _NOT_WORD.sub(" ", name) for name in names)


@dataclass(frozen=True)
class _Index:
    everyone: _View
    active: _View
    signature: tuple
    checked_at: float


_lock = threading.Lock()
_indexes: dict[str, _Index] = {}


def _build(rows: list[tuple], signature: tuple) -> _Index:
    rows = sorted(rows, key=_sort_key)
    return _Index(_View(rows), _View([r for r in rows if r[_IS_ACTIVE]]), signature, time.monotonic())


def _sort_key(row: tuple) -> tuple:
    return (row[_NAME] or "").casefold(), row[_ID]


def _database_key(conn) -> str:
    if is_mssql():
        return "mssql"
    return conn.execute("PRAGMA database_list").fetchone()[2]


def _signature(conn) -> tuple:
    return tuple(str(v) for v in conn.execute(_SIGNATURE_SQL).fetchone())


def _load(conn) -> _Index:
    started = time.perf_counter()
    # Signature first: a write landing during the load then shows up as a changed signature.
    signature = _signature(conn)
    index = _build([tuple(r) for r in conn.execute(f"SELECT {_COLUMNS} FROM member").fetchall()], signature)
    log.info("member search index loaded members=%d seconds=%.1f",
             len(index.everyone.rows), time.perf_counter() - started)
    return index


def _current(conn) -> _Index:
    """The index for conn's database: loaded on first use, reloaded when the table has changed."""
    key = _database_key(conn)
    index = _indexes.get(key)
    if index is not None and time.monotonic() - index.checked_at < RECHECK_SECONDS:
        return index
    with _lock:
        index = _indexes.get(key)
        if index is None or _signature(conn) != index.signature:
            index = _load(conn)
        else:
            index = _Index(index.everyone, index.active, index.signature, time.monotonic())
        _indexes[key] = index
        return index


def reload(conn) -> None:
    """Rebuild the index from the table (after a bulk change such as an Account List import)."""
    with _lock:
        _indexes[_database_key(conn)] = _load(conn)


def put(conn, member_id: int) -> None:
    """Add or replace one member in the index (after it is created or changed), without a full reload."""
    key = _database_key(conn)
    with _lock:
        index = _indexes.get(key)
        if index is None:
            return      # not loaded yet: the first search loads everything
        row = conn.execute(f"SELECT {_COLUMNS} FROM member WHERE id = ?", (member_id,)).fetchone()
        rows = [r for r in index.everyone.rows if r[_ID] != member_id]
        if row is not None:
            rows.append(tuple(row))
        _indexes[key] = _build(rows, _signature(conn))


def clear() -> None:
    """Forget every index (tests)."""
    with _lock:
        _indexes.clear()


def warm() -> None:
    """Load the index on its own connection, so the first search doesn't wait for it. Never raises."""
    try:
        conn = get_connection()
        try:
            _current(conn)
        finally:
            conn.close()
    except Exception:
        log.exception("could not preload the member search index; the first search will load it")


def search(conn, term: Optional[str], active_only: bool, limit: int) -> tuple[list[dict], int]:
    """
    (first *limit* members, total matching). Case-insensitive; every word of *term* must be
    in the member's name, one of its entity codes or its city. Best first: an exact entity
    code, names starting with the term, names with words starting with its words, the rest;
    in name order within each. No term: everything, in name order.

    conn may be None: a connection is then opened only if the index has to be loaded or re-checked.
    """
    if conn is None:
        index = _fresh_without_connection()
        if index is None:
            conn = get_connection()
            try:
                index = _current(conn)
            finally:
                conn.close()
    else:
        index = _current(conn)

    view = index.active if active_only else index.everyone
    term = " ".join((term or "").casefold().split())
    if not term:
        return [dict(zip(_KEYS, r)) for r in view.rows[:limit]], len(view.rows)

    words = term.split(" ")
    haystacks = view.haystacks
    matches = [i for i, h in enumerate(haystacks) if words[0] in h]
    for word in words[1:]:
        matches = [i for i in matches if word in haystacks[i]]

    codes, word_names = view.codes, view.word_names
    starts = [" " + w for w in _NOT_WORD.sub(" ", term).split()]

    def rank(i: int) -> int:
        if term in codes[i]:
            return _RANK_CODE
        if haystacks[i].startswith(term):
            return _RANK_NAME_START
        name = word_names[i]
        for start in starts:
            if start not in name:
                return _RANK_OTHER
        return _RANK_WORD_START

    best = heapq.nsmallest(limit, [(rank(i), i) for i in matches])
    return [dict(zip(_KEYS, view.rows[i])) for _, i in best], len(matches)


def _fresh_without_connection() -> Optional[_Index]:
    """The index when it is loaded and recently checked, found without opening a connection."""
    key = "mssql" if is_mssql() else _default_sqlite_key()
    index = _indexes.get(key)
    if index is not None and time.monotonic() - index.checked_at < RECHECK_SECONDS:
        return index
    return None


def _default_sqlite_key() -> str:
    from engine.db import _DEFAULT_DB_PATH
    return os.path.realpath(os.environ.get("REVENUE_DB_PATH", str(_DEFAULT_DB_PATH)))
