"""The ideas: one SQLite file with full-text search.

An idea is a short text the owner wrote down (in Telegram or through Claude), with tags taken from
its #words, a status and the time it was written. Search is full-text over the text, the tags and
the note, folds case for Cyrillic too, and matches word beginnings so «аліменти» finds «аліментів».
"""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STATUSES = ('нова', 'в роботі', 'зроблено', 'відкладено')
DEFAULT_STATUS = 'нова'

_TAG = re.compile(r'#([\w-]+)', re.UNICODE)
_WORD = re.compile(r'[\w-]+', re.UNICODE)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
    id          INTEGER PRIMARY KEY,
    text        TEXT    NOT NULL,
    tags        TEXT    NOT NULL DEFAULT '',
    status      TEXT    NOT NULL DEFAULT 'нова',
    note        TEXT    NOT NULL DEFAULT '',
    source      TEXT    NOT NULL DEFAULT 'telegram',
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    tg_chat     INTEGER,
    tg_message  INTEGER,
    UNIQUE (tg_chat, tg_message)
);
CREATE INDEX IF NOT EXISTS ideas_created ON ideas (created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS ideas_fts USING fts5 (
    text, tags, note, content = 'ideas', content_rowid = 'id', tokenize = 'unicode61'
);
CREATE TRIGGER IF NOT EXISTS ideas_ai AFTER INSERT ON ideas BEGIN
    INSERT INTO ideas_fts (rowid, text, tags, note) VALUES (new.id, new.text, new.tags, new.note);
END;
CREATE TRIGGER IF NOT EXISTS ideas_ad AFTER DELETE ON ideas BEGIN
    INSERT INTO ideas_fts (ideas_fts, rowid, text, tags, note) VALUES ('delete', old.id, old.text, old.tags, old.note);
END;
CREATE TRIGGER IF NOT EXISTS ideas_au AFTER UPDATE ON ideas BEGIN
    INSERT INTO ideas_fts (ideas_fts, rowid, text, tags, note) VALUES ('delete', old.id, old.text, old.tags, old.note);
    INSERT INTO ideas_fts (rowid, text, tags, note) VALUES (new.id, new.text, new.tags, new.note);
END;
"""


@dataclass(frozen=True)
class Idea:
    id: int
    text: str
    tags: list[str]
    status: str
    note: str
    source: str
    created_at: str
    updated_at: str

    def as_dict(self) -> dict:
        return {
            'id': self.id, 'text': self.text, 'tags': self.tags, 'status': self.status,
            'note': self.note, 'source': self.source,
            'created_at': self.created_at, 'updated_at': self.updated_at,
        }


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def tags_of(text: str) -> list[str]:
    """The #words of a text, lower-cased, without the #, each once, in order."""
    seen: list[str] = []
    for tag in _TAG.findall(text):
        tag = tag.lower().strip('-_')
        if tag and tag not in seen:
            seen.append(tag)
    return seen


def _clean_tags(tags: list[str]) -> list[str]:
    seen: list[str] = []
    for tag in tags:
        tag = tag.lower().lstrip('#').strip().strip('-_')
        if tag and tag not in seen:
            seen.append(tag)
    return seen


_ENDING = set('аеєиіїоуюяьйaeiouy')


def _stem(word: str) -> str:
    """A word cut to its beginning, so that one search finds the other endings of a Ukrainian word.

    «аліментів» → «алімент», «кордоном» → «кордон», «дію» → «ді». Rough on purpose: a search
    matches the beginnings of words, and every word of the query must match.
    """
    stem = word
    if len(stem) >= 7:
        stem = stem[:-2]
    elif len(stem) >= 5:
        stem = stem[:-1]
    while len(stem) > 3 and stem[-1] in _ENDING:
        stem = stem[:-1]
    if len(word) <= 4 and len(stem) > 2 and stem[-1] in _ENDING:
        stem = stem[:-1]
    return stem


def match_query(query: str) -> str | None:
    """An FTS5 query: every word must start one of the indexed words. None when the query has no words."""
    words = [w.strip('-_') for w in _WORD.findall(query.lower())]
    words = [w for w in words if w]
    if not words:
        return None
    return ' AND '.join(f'"{_stem(w)}"*' for w in words)


class Store:
    """All reads and writes of the ideas. Safe to share between the threads of one process."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ':memory:':
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute('PRAGMA journal_mode = WAL')
            self._db.execute('PRAGMA busy_timeout = 5000')
            self._db.execute('PRAGMA foreign_keys = ON')
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------- writing ----------

    def add(self, text: str, *, tags: list[str] | None = None, source: str = 'telegram',
            tg_chat: int | None = None, tg_message: int | None = None) -> Idea:
        text = text.strip()
        if not text:
            raise ValueError('Порожня ідея')
        all_tags = _clean_tags(tags_of(text) + (tags or []))
        stamp = now()
        with self._lock:
            cursor = self._db.execute(
                'INSERT INTO ideas (text, tags, status, source, created_at, updated_at, tg_chat, tg_message) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (text, ' '.join(all_tags), DEFAULT_STATUS, source, stamp, stamp, tg_chat, tg_message),
            )
            idea_id = cursor.lastrowid
        return self.get(idea_id)

    def replace_from_telegram(self, tg_chat: int, tg_message: int, text: str) -> Idea | None:
        """The owner edited a message that became an idea: the idea takes the new text and its #words.

        Tags given another way (through Claude) stay. Returns None when that message is no idea.
        """
        text = text.strip()
        with self._lock:
            row = self._db.execute(
                'SELECT * FROM ideas WHERE tg_chat = ? AND tg_message = ?', (tg_chat, tg_message)
            ).fetchone()
        if row is None or not text:
            return None
        old = self._idea(row)
        old_text_tags = tags_of(old.text)
        kept = [t for t in old.tags if t not in old_text_tags]
        new_tags = _clean_tags(tags_of(text) + kept)
        with self._lock:
            self._db.execute(
                'UPDATE ideas SET text = ?, tags = ?, updated_at = ? WHERE id = ?',
                (text, ' '.join(new_tags), now(), old.id),
            )
        return self.get(old.id)

    def update(self, idea_id: int, *, status: str | None = None, note: str | None = None,
               add_tags: list[str] | None = None, remove_tags: list[str] | None = None) -> Idea:
        idea = self.get(idea_id)
        if idea is None:
            raise KeyError(f'Ідеї №{idea_id} немає')
        if status is not None and status not in STATUSES:
            raise ValueError(f'Статус має бути одним із: {", ".join(STATUSES)}')
        tags = list(idea.tags)
        for tag in _clean_tags(add_tags or []):
            if tag not in tags:
                tags.append(tag)
        drop = set(_clean_tags(remove_tags or []))
        tags = [t for t in tags if t not in drop]
        with self._lock:
            self._db.execute(
                'UPDATE ideas SET status = ?, note = ?, tags = ?, updated_at = ? WHERE id = ?',
                (status or idea.status, idea.note if note is None else note.strip(), ' '.join(tags), now(), idea_id),
            )
        return self.get(idea_id)

    # ---------- reading ----------

    def get(self, idea_id: int) -> Idea | None:
        with self._lock:
            row = self._db.execute('SELECT * FROM ideas WHERE id = ?', (idea_id,)).fetchone()
        return self._idea(row) if row else None

    def recent(self, limit: int = 10, *, status: str | None = None) -> list[Idea]:
        sql, args = 'SELECT * FROM ideas', []
        if status:
            sql += ' WHERE status = ?'
            args.append(status)
        sql += ' ORDER BY created_at DESC, id DESC LIMIT ?'
        args.append(max(1, min(limit, 200)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._idea(r) for r in rows]

    def search(self, query: str = '', *, tag: str | None = None, status: str | None = None,
               since: str | None = None, until: str | None = None, limit: int = 20) -> list[Idea]:
        """Ideas matching every word of the query (by word beginnings), newest first.

        tag, status, since and until (ISO dates) narrow it down; an empty query lists by them alone.
        """
        where, args = [], []
        match = match_query(query) if query else None
        if query and match is None:
            return []
        if match:
            where.append('ideas.id IN (SELECT rowid FROM ideas_fts WHERE ideas_fts MATCH ?)')
            args.append(match)
        if tag:
            where.append("(' ' || ideas.tags || ' ') LIKE ?")
            args.append(f'% {_clean_tags([tag])[0] if _clean_tags([tag]) else tag} %')
        if status:
            where.append('ideas.status = ?')
            args.append(status)
        if since:
            where.append('ideas.created_at >= ?')
            args.append(since)
        if until:
            where.append('ideas.created_at < ?')
            args.append(until)
        sql = 'SELECT * FROM ideas'
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY created_at DESC, id DESC LIMIT ?'
        args.append(max(1, min(limit, 200)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._idea(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            return self._db.execute('SELECT COUNT(*) FROM ideas').fetchone()[0]

    def backup(self, target: str | Path) -> None:
        """A consistent copy of the database, safe while the bot and Claude keep writing."""
        with self._lock:
            dest = sqlite3.connect(str(target))
            try:
                self._db.backup(dest)
            finally:
                dest.close()

    @staticmethod
    def _idea(row: sqlite3.Row) -> Idea:
        return Idea(
            id=row['id'], text=row['text'], tags=[t for t in row['tags'].split() if t],
            status=row['status'], note=row['note'], source=row['source'],
            created_at=row['created_at'], updated_at=row['updated_at'],
        )
