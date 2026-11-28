"""Sources to watch and what new turned up on them.

A source is a page (a news list) or a feed (RSS/Atom). On each check every link of the page is
compared with the links seen before; a new link whose title holds one of the keywords becomes a
news item. The first check of a source only remembers its links, so an old page doesn't flood the
report. The list of sources and keywords lives in the database on the server, not in the code:
the owner changes it through the bot or through Claude.

Some sites (Мін'юст among them) don't let in a server from abroad. Then the news of that site
is read from Google News (a feed of its pages Google found), and the source says so.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urldefrag, urljoin, urlparse

from .store import now

DEFAULT_SOURCES = [
    ('https://minjust.gov.ua/news', "Мін'юст"),
    ('https://www.kmu.gov.ua/news', 'Уряд'),
    ('https://diia.gov.ua/news', 'Дія'),
    ('https://supreme.court.gov.ua/supreme/pres-centr/news/', 'Верховний Суд'),
    ('https://www.rada.gov.ua/news/', 'Верховна Рада'),
    ('https://sud.ua/uk/news/sudova-praktyka', 'Судова практика (sud.ua)'),
]

DEFAULT_KEYWORDS = [
    'розлуч', 'розірван', 'шлюб', 'алімент', 'драцс', 'рацс', 'сімейн', 'батьківськ',
    'цивільн кодекс', 'свідоцтв', 'витяг', 'опік', 'місце проживання дитин',
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id           INTEGER PRIMARY KEY,
    url          TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1,
    added_at     TEXT NOT NULL,
    last_checked TEXT,
    last_error   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS seen_links (
    source_id INTEGER NOT NULL,
    url       TEXT NOT NULL,
    PRIMARY KEY (source_id, url)
);
CREATE TABLE IF NOT EXISTS news (
    id        INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL,
    url       TEXT NOT NULL UNIQUE,
    title     TEXT NOT NULL,
    found_at  TEXT NOT NULL,
    reported  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS news_found ON news (found_at);
CREATE TABLE IF NOT EXISTS keywords (word TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_SPACE = re.compile(r'\s+')


@dataclass(frozen=True)
class Source:
    id: int
    url: str
    name: str
    active: bool
    last_checked: str | None
    last_error: str
    via: str = ''


@dataclass(frozen=True)
class NewsItem:
    id: int
    source: str
    url: str
    title: str
    found_at: str

    def as_dict(self) -> dict:
        return {'id': self.id, 'source': self.source, 'url': self.url, 'title': self.title, 'found_at': self.found_at}


# ---------- reading pages ----------

class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self._href = dict(attrs).get('href')
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self._href is not None:
            self.links.append((self._href, _SPACE.sub(' ', ''.join(self._text)).strip()))
            self._href = None


def _is_feed(text: str) -> bool:
    head = text.lstrip()[:400].lower()
    return head.startswith('<?xml') or '<rss' in head or '<feed' in head


def _feed_links(text: str) -> list[tuple[str, str]]:
    root = ET.fromstring(text)
    out = []
    for item in root.iter():
        tag = item.tag.rsplit('}', 1)[-1]
        if tag not in ('item', 'entry'):
            continue
        title, link = '', ''
        for child in item:
            name = child.tag.rsplit('}', 1)[-1]
            if name == 'title':
                title = _SPACE.sub(' ', ''.join(child.itertext())).strip()
            elif name == 'link':
                link = (child.get('href') or child.text or '').strip()
        if link and title:
            out.append((link, title))
    return out


def links_of(page_url: str, text: str) -> list[tuple[str, str]]:
    """(absolute url, title) of the news-like links of a page or a feed, each url once.

    On a page only links to the same site with a title of at least 20 characters count:
    menus, buttons and «читати далі» fall away.
    """
    if _is_feed(text):
        raw, same_site_only, min_len = _feed_links(text), False, 1
    else:
        parser = _Links()
        parser.feed(text)
        raw, same_site_only, min_len = parser.links, True, 20
    host = urlparse(page_url).netloc.removeprefix('www.')
    seen, out = set(), []
    for href, title in raw:
        if not href or href.startswith(('#', 'mailto:', 'tel:', 'javascript:')):
            continue
        url = urldefrag(urljoin(page_url, href)).url
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            continue
        if same_site_only and parsed.netloc.removeprefix('www.') != host:
            continue
        if len(title) < min_len or url in seen or url.rstrip('/') == page_url.rstrip('/'):
            continue
        seen.add(url)
        out.append((url, title))
    return out


def matches(title: str, words: list[str]) -> bool:
    low = title.lower().replace('’', "'").replace('ʼ', "'")
    return any(w in low for w in words)


# ---------- storage ----------

class Feed:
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
            columns = {r['name'] for r in self._db.execute('PRAGMA table_info(sources)')}
            if 'via' not in columns:  # databases made before the Google News fallback
                self._db.execute("ALTER TABLE sources ADD COLUMN via TEXT NOT NULL DEFAULT ''")
            first = self._db.execute("SELECT value FROM meta WHERE key = 'seeded'").fetchone() is None
            if first:
                stamp = now()
                self._db.executemany('INSERT OR IGNORE INTO sources (url, name, added_at) VALUES (?, ?, ?)',
                                     [(u, n, stamp) for u, n in DEFAULT_SOURCES])
                self._db.executemany('INSERT OR IGNORE INTO keywords (word) VALUES (?)',
                                     [(w,) for w in DEFAULT_KEYWORDS])
                self._db.execute("INSERT INTO meta (key, value) VALUES ('seeded', ?)", (stamp,))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # meta
    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute('INSERT INTO meta (key, value) VALUES (?, ?) '
                             'ON CONFLICT (key) DO UPDATE SET value = excluded.value', (key, value))

    # sources
    def sources(self, *, active_only: bool = False) -> list[Source]:
        sql = 'SELECT * FROM sources' + (' WHERE active = 1' if active_only else '') + ' ORDER BY id'
        with self._lock:
            rows = self._db.execute(sql).fetchall()
        return [Source(r['id'], r['url'], r['name'], bool(r['active']), r['last_checked'], r['last_error'], r['via'])
                for r in rows]

    def add_source(self, url: str, name: str = '') -> Source:
        url = url.strip()
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError('Потрібна повна адреса, що починається з https://')
        name = name.strip() or parsed.netloc.removeprefix('www.')
        with self._lock:
            self._db.execute('INSERT INTO sources (url, name, added_at) VALUES (?, ?, ?) '
                             'ON CONFLICT (url) DO UPDATE SET active = 1, name = excluded.name', (url, name, now()))
            row = self._db.execute('SELECT * FROM sources WHERE url = ?', (url,)).fetchone()
        return Source(row['id'], row['url'], row['name'], True, row['last_checked'], row['last_error'], row['via'])

    def set_active(self, source_id: int, active: bool) -> Source:
        with self._lock:
            done = self._db.execute('UPDATE sources SET active = ? WHERE id = ?', (int(active), source_id)).rowcount
        if not done:
            raise KeyError(f'Джерела №{source_id} немає')
        return next(s for s in self.sources() if s.id == source_id)

    # keywords
    def keywords(self) -> list[str]:
        with self._lock:
            return [r['word'] for r in self._db.execute('SELECT word FROM keywords ORDER BY word')]

    def add_keyword(self, word: str) -> None:
        word = word.strip().lower()
        if word:
            with self._lock:
                self._db.execute('INSERT OR IGNORE INTO keywords (word) VALUES (?)', (word,))

    def remove_keyword(self, word: str) -> bool:
        with self._lock:
            return self._db.execute('DELETE FROM keywords WHERE word = ?', (word.strip().lower(),)).rowcount > 0

    # checking
    def record(self, source: Source, links: list[tuple[str, str]], words: list[str], via: str = '') -> list[NewsItem]:
        """Remember the links of one check; the new ones that match the keywords become news."""
        stamp = now()
        found: list[NewsItem] = []
        with self._lock:
            first = self._db.execute('SELECT 1 FROM seen_links WHERE source_id = ? LIMIT 1', (source.id,)).fetchone() is None
            # the links of a site and of its Google News feed differ: after a switch, only remember again
            first = first or source.via != via
            for url, title in links:
                new = self._db.execute('INSERT OR IGNORE INTO seen_links (source_id, url) VALUES (?, ?)',
                                       (source.id, url)).rowcount
                if new and not first and matches(title, words):
                    cur = self._db.execute('INSERT OR IGNORE INTO news (source_id, url, title, found_at) VALUES (?, ?, ?, ?)',
                                           (source.id, url, title, stamp))
                    if cur.rowcount:
                        found.append(NewsItem(cur.lastrowid, source.name, url, title, stamp))
            self._db.execute("UPDATE sources SET last_checked = ?, last_error = '', via = ? WHERE id = ?",
                             (stamp, via, source.id))
        return found

    def record_error(self, source: Source, error: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sources SET last_checked = ?, last_error = ?, via = '' WHERE id = ?",
                             (now(), error[:200], source.id))

    # news
    def _news(self, where: str = '', args: tuple = (), limit: int = 50) -> list[NewsItem]:
        sql = ('SELECT news.*, sources.name AS source FROM news JOIN sources ON sources.id = news.source_id '
               + where + ' ORDER BY news.found_at DESC, news.id DESC LIMIT ?')
        with self._lock:
            rows = self._db.execute(sql, args + (max(1, min(limit, 200)),)).fetchall()
        return [NewsItem(r['id'], r['source'], r['url'], r['title'], r['found_at']) for r in rows]

    def unreported(self) -> list[NewsItem]:
        return list(reversed(self._news('WHERE news.reported = 0', limit=200)))

    def mark_reported(self, ids: list[int]) -> None:
        with self._lock:
            self._db.executemany('UPDATE news SET reported = 1 WHERE id = ?', [(i,) for i in ids])

    def search(self, query: str = '', *, since: str | None = None, limit: int = 20) -> list[NewsItem]:
        where, args = [], []
        for word in query.lower().split():
            where.append('lower(news.title) LIKE ?')
            args.append(f'%{word}%')
        if since:
            where.append('news.found_at >= ?')
            args.append(since)
        return self._news(('WHERE ' + ' AND '.join(where)) if where else '', tuple(args), limit)


GOOGLE_NEWS = 'Google Новини'


def google_news_url(page_url: str) -> str:
    """A Google News feed of what Google found on the site of a page, in Ukrainian, for Ukraine."""
    host = urlparse(page_url).netloc.removeprefix('www.')
    return f'https://news.google.com/rss/search?q={quote("site:" + host)}&hl=uk&gl=UA&ceid=UA:uk'


def _without_publisher(links: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Google News titles end with « - <site name>»; the name says nothing new."""
    return [(url, title.rsplit(' - ', 1)[0] if ' - ' in title else title) for url, title in links]


def friendly(error: Exception) -> str:
    """Why a site could not be read, in plain words and without long addresses."""
    response = getattr(error, 'response', None)
    code = getattr(response, 'status_code', None)
    if code in (401, 403, 451):
        return f'сайт не пускає сервер ({code})'
    if code == 429:
        return 'сайт просить звертатися рідше (429)'
    if code:
        return f'сайт відповів {code}'
    name = type(error).__name__
    if 'Timeout' in name:
        return 'сайт не відповів вчасно'
    if 'Connect' in name:
        return "не вдалося з'єднатися"
    return f'{name}: {str(error)[:80]}'


def check(feed: Feed, fetch) -> tuple[list[NewsItem], list[str]]:
    """Check every active source. fetch(url) returns the page text or raises.

    A site that can't be read is tried once more through Google News. Returns the news found and
    the names of the sources that could be read neither way.
    """
    words = feed.keywords()
    found, failed = [], []
    for source in feed.sources(active_only=True):
        try:
            text = fetch(source.url)
            found += feed.record(source, links_of(source.url, text), words)
            continue
        except Exception as error:  # a broken site must not stop the others
            reason = friendly(error)
        try:
            text = fetch(google_news_url(source.url))
            found += feed.record(source, _without_publisher(links_of(source.url, text)), words, via=GOOGLE_NEWS)
        except Exception as error:
            feed.record_error(source, f'{reason}; через Google Новини теж ні: {friendly(error)}')
            failed.append(source.name)
    return found, failed
