"""Posts: drafts, the plan and what was published.

A post goes out only when the owner presses «Так, опублікувати» (or plans it) in his bot.
Claude can write and change drafts, never publish them. The channels (for now his Telegram
channel) live in the settings table of the database on the server, not in the code.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .store import now

DRAFT, SCHEDULED, PUBLISHING, PUBLISHED, FAILED, CANCELLED = (
    'чернетка', 'заплановано', 'публікується', 'опубліковано', 'помилка', 'скасовано')
EDITABLE = (DRAFT, SCHEDULED, FAILED)

CHANNELS = {'telegram': 'Telegram-канал'}

MAX_LEN = 3800  # Telegram takes 4096 a message; the card in the bot adds a header

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id           INTEGER PRIMARY KEY,
    text         TEXT NOT NULL,
    channels     TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'чернетка',
    source       TEXT NOT NULL DEFAULT 'telegram',
    idea_id      INTEGER,
    suggested_at TEXT,
    scheduled_at TEXT,
    published_at TEXT,
    links        TEXT NOT NULL DEFAULT '',
    error        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    tg_chat      INTEGER,
    tg_message   INTEGER,
    card_chat    INTEGER,
    card_message INTEGER,
    card_state   TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS posts_status ON posts (status, scheduled_at);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass(frozen=True)
class Post:
    id: int
    text: str
    channels: list[str]
    status: str
    source: str
    idea_id: int | None
    suggested_at: str | None
    scheduled_at: str | None
    published_at: str | None
    links: list[str]
    error: str
    created_at: str
    updated_at: str
    card_chat: int | None
    card_message: int | None
    card_state: str

    def as_dict(self) -> dict:
        return {'id': self.id, 'text': self.text, 'channels': self.channels, 'status': self.status,
                'source': self.source, 'idea_id': self.idea_id, 'suggested_at': self.suggested_at,
                'scheduled_at': self.scheduled_at, 'published_at': self.published_at,
                'links': self.links, 'error': self.error, 'created_at': self.created_at}


def _utc(value: str | None) -> str | None:
    """An ISO time as UTC text, or None for an empty value. A time without a zone is refused."""
    if not value:
        return None
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('Час потрібен із часовим поясом, наприклад 2026-11-29T08:00:00+00:00')
    return moment.astimezone(timezone.utc).isoformat(timespec='seconds')


def _check(text: str, channels: list[str]) -> tuple[str, list[str]]:
    text = text.strip()
    if not text:
        raise ValueError('Порожній допис')
    if len(text) > MAX_LEN:
        raise ValueError(f'Допис задовгий: {len(text)} символів, у Telegram вміщується до {MAX_LEN}')
    unknown = [c for c in channels if c not in CHANNELS]
    if unknown:
        raise ValueError(f'Невідомий канал: {", ".join(unknown)}. Є: {", ".join(CHANNELS)}')
    return text, list(dict.fromkeys(channels))


class Posts:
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
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # settings
    def setting(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute('INSERT INTO settings (key, value) VALUES (?, ?) '
                             'ON CONFLICT (key) DO UPDATE SET value = excluded.value', (key, value))

    # what the bot waits for from a chat after a button («send the text of the post»), so it lasts a restart
    def waiting(self, chat: int) -> tuple[str, int | None] | None:
        value = self.setting(f'waiting:{chat}')
        if not value:
            return None
        kind, _, ref = value.partition(':')
        return kind, int(ref) if ref else None

    def wait_for(self, chat: int, kind: str, ref: int | None = None) -> None:
        self.set_setting(f'waiting:{chat}', f'{kind}:{ref if ref is not None else ""}')

    def stop_waiting(self, chat: int) -> None:
        with self._lock:
            self._db.execute('DELETE FROM settings WHERE key = ?', (f'waiting:{chat}',))

    def telegram_channel(self) -> str | None:
        return self.setting('telegram_channel')

    # writing
    def create(self, text: str, *, channels: list[str] | None = None, source: str = 'telegram',
               idea_id: int | None = None, suggested_at: str | None = None,
               tg_chat: int | None = None, tg_message: int | None = None) -> Post:
        text, channels = _check(text, list(CHANNELS) if channels is None else channels)
        stamp = now()
        with self._lock:
            cur = self._db.execute(
                'INSERT INTO posts (text, channels, source, idea_id, suggested_at, created_at, updated_at, '
                'tg_chat, tg_message, card_state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (text, ' '.join(channels), source, idea_id, _utc(suggested_at), stamp, stamp, tg_chat, tg_message,
                 # the bot shows its own drafts at once; the worker brings Claude's to the owner
                 'new' if source == 'claude' else 'ok'))
        return self.get(cur.lastrowid)

    def _set(self, post_id: int, allowed: tuple[str, ...] | None, **fields) -> Post:
        post = self.get(post_id)
        if post is None:
            raise KeyError(f'Допису №{post_id} немає')
        if allowed is not None and post.status not in allowed:
            raise ValueError(f'Допис №{post_id} уже {post.status}')
        fields['updated_at'] = now()
        sql = ', '.join(f'{k} = ?' for k in fields)
        with self._lock:
            self._db.execute(f'UPDATE posts SET {sql} WHERE id = ?', (*fields.values(), post_id))
        return self.get(post_id)

    def edit(self, post_id: int, *, text: str | None = None, channels: list[str] | None = None,
             suggested_at: str | None = None, by_claude: bool = False) -> Post:
        """Change a post not yet published. A changed text of a failed post makes it a draft again."""
        post = self.get(post_id)
        if post is None:
            raise KeyError(f'Допису №{post_id} немає')
        new_text, new_channels = _check(post.text if text is None else text,
                                        post.channels if channels is None else channels)
        fields = {'text': new_text, 'channels': ' '.join(new_channels)}
        if suggested_at is not None:
            fields['suggested_at'] = _utc(suggested_at)
        if post.status == FAILED:
            fields.update(status=DRAFT, error='')
        if by_claude:
            fields['card_state'] = 'stale' if post.card_message else 'new'
        return self._set(post_id, EDITABLE, **fields)

    def toggle_channel(self, post_id: int, channel: str) -> Post:
        post = self.get(post_id)
        if post is None:
            raise KeyError(f'Допису №{post_id} немає')
        channels = [c for c in post.channels if c != channel] if channel in post.channels else post.channels + [channel]
        return self.edit(post_id, channels=channels)

    def schedule(self, post_id: int, at_utc: str) -> Post:
        return self._set(post_id, (DRAFT, SCHEDULED), status=SCHEDULED, scheduled_at=_utc(at_utc))

    def unschedule(self, post_id: int) -> Post:
        return self._set(post_id, (SCHEDULED,), status=DRAFT, scheduled_at=None)

    def cancel(self, post_id: int) -> Post:
        return self._set(post_id, EDITABLE, status=CANCELLED)

    def claim(self, post_id: int, from_states: tuple[str, ...]) -> bool:
        """Take the post for publishing; False when another process took it or it is no longer there."""
        marks = ', '.join('?' for _ in from_states)
        with self._lock:
            return self._db.execute(f'UPDATE posts SET status = ?, updated_at = ? WHERE id = ? AND status IN ({marks})',
                                    (PUBLISHING, now(), post_id, *from_states)).rowcount == 1

    def finish(self, post_id: int, links: list[str]) -> Post:
        stamp = now()
        return self._set(post_id, None, status=PUBLISHED, published_at=stamp, links=' '.join(links), error='')

    def fail(self, post_id: int, error: str) -> Post:
        return self._set(post_id, None, status=FAILED, error=error[:300])

    def set_card(self, post_id: int, chat: int, message: int) -> None:
        with self._lock:
            self._db.execute("UPDATE posts SET card_chat = ?, card_message = ?, card_state = 'ok' WHERE id = ?",
                             (chat, message, post_id))

    def card_shown(self, post_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE posts SET card_state = 'ok' WHERE id = ?", (post_id,))

    # reading
    def get(self, post_id: int) -> Post | None:
        with self._lock:
            row = self._db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
        return self._post(row) if row else None

    def by_message(self, chat: int, message: int) -> Post | None:
        with self._lock:
            row = self._db.execute('SELECT * FROM posts WHERE tg_chat = ? AND tg_message = ?', (chat, message)).fetchone()
        return self._post(row) if row else None

    def list(self, statuses: tuple[str, ...] | None = None, limit: int = 20) -> list[Post]:
        sql, args = 'SELECT * FROM posts', []
        if statuses:
            sql += f' WHERE status IN ({", ".join("?" for _ in statuses)})'
            args += statuses
        sql += ' ORDER BY id DESC LIMIT ?'
        with self._lock:
            rows = self._db.execute(sql, (*args, max(1, min(limit, 200)))).fetchall()
        return [self._post(r) for r in rows]

    def due(self, now_utc: str) -> list[Post]:
        with self._lock:
            rows = self._db.execute('SELECT * FROM posts WHERE status = ? AND scheduled_at <= ? ORDER BY scheduled_at',
                                    (SCHEDULED, now_utc)).fetchall()
        return [self._post(r) for r in rows]

    def cards_to_send(self) -> list[Post]:
        """Drafts Claude wrote or changed whose card in the bot is missing or out of date."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM posts WHERE card_state != 'ok' AND status IN (?, ?, ?) ORDER BY id",
                                    EDITABLE).fetchall()
        return [self._post(r) for r in rows]

    @staticmethod
    def _post(r: sqlite3.Row) -> Post:
        return Post(r['id'], r['text'], [c for c in r['channels'].split() if c], r['status'], r['source'],
                    r['idea_id'], r['suggested_at'], r['scheduled_at'], r['published_at'],
                    [x for x in r['links'].split() if x], r['error'], r['created_at'], r['updated_at'],
                    r['card_chat'], r['card_message'], r['card_state'])
