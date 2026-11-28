"""What the bot answers, apart from Telegram itself, so that it can be tested without Telegram."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .store import STATUSES, Idea, Store

KYIV = ZoneInfo('Europe/Kyiv')

HELP = (
    'Пишіть ідею одним повідомленням, я її збережу. Слова з # стануть тегами, наприклад #аліменти.\n'
    'Виправили повідомлення — виправиться й ідея.\n\n'
    '/last — останні 10 ідей\n'
    '/find слова — знайти ідею\n'
    '/work 12 — ідея №12 в роботі\n'
    '/done 12 — зроблено\n'
    '/later 12 — відкладено\n'
    '/new 12 — знову нова\n\n'
    '/news — що нового в джерелах (/news слово — пошук)\n'
    '/sources — джерела й ключові слова\n'
    '/report — ранковий звіт зараз\n\n'
    '/post текст — чернетка допису з кнопками (/post 12 — з ідеї №12)\n'
    '/posts — чернетки й заплановане\n'
    '/plan 5 завтра 9:00 — запланувати №5\n'
    '/edit 5 текст — змінити №5\n'
    '/channel @назва — канал для дописів\n'
    'Без вашої кнопки «Так, опублікувати» нічого не виходить.'
)

STATUS_COMMANDS = {'work': 'в роботі', 'done': 'зроблено', 'later': 'відкладено', 'new': 'нова'}
assert set(STATUS_COMMANDS.values()) <= set(STATUSES)

_PREVIEW = 120


def when(iso: str) -> str:
    """A stored UTC time as Kyiv day and time, e.g. «28.11 07:05»."""
    return datetime.fromisoformat(iso).astimezone(KYIV).strftime('%d.%m %H:%M')


def line(idea: Idea) -> str:
    text = ' '.join(idea.text.split())
    if len(text) > _PREVIEW:
        text = text[:_PREVIEW - 1].rstrip() + '…'
    status = '' if idea.status == 'нова' else f' [{idea.status}]'
    return f'№{idea.id} · {when(idea.created_at)}{status}\n{text}'


def saved(idea: Idea) -> str:
    tags = f" · теги: {', '.join('#' + t for t in idea.tags)}" if idea.tags else ''
    return f'Збережено №{idea.id}{tags}'


def updated(idea: Idea) -> str:
    return f'Оновлено №{idea.id}'


def listing(ideas: list[Idea], empty: str) -> str:
    if not ideas:
        return empty
    return '\n\n'.join(line(i) for i in ideas)


def last(store: Store, arg: str = '') -> str:
    try:
        limit = int(arg) if arg.strip() else 10
    except ValueError:
        limit = 10
    return listing(store.recent(max(1, min(limit, 30))), 'Ідей ще немає. Напишіть першу.')


def find(store: Store, query: str) -> str:
    query = query.strip()
    if not query:
        return 'Напишіть після /find, що шукати. Наприклад: /find аліменти військовий'
    return listing(store.search(query, limit=10), f'За «{query}» нічого не знайшов.')


def set_status(store: Store, command: str, arg: str) -> str:
    status = STATUS_COMMANDS[command]
    number = arg.strip().lstrip('№#')
    if not number.isdigit():
        return f'Напишіть номер ідеї, наприклад: /{command} 12'
    try:
        idea = store.update(int(number), status=status)
    except KeyError:
        return f'Ідеї №{number} немає.'
    return f'№{idea.id}: {status}'


# ---------- sources ----------

def _when_or(value: str | None, fallback: str) -> str:
    return when(value) if value else fallback


def sources(feed) -> str:
    rows = []
    for s in feed.sources():
        state = 'вимкнено' if not s.active else (f'помилка: {s.last_error[:60]}' if s.last_error
                                                 else f'перевірено {_when_or(s.last_checked, "ще ні")}')
        rows.append(f'№{s.id} {s.name}\n{s.url}\n{state}')
    words = ', '.join(feed.keywords()) or 'немає'
    return ('\n\n'.join(rows) or 'Джерел немає.') + (
        f'\n\nКлючові слова: {words}\n\n'
        '/addsource адреса назва — додати\n/delsource 3 — вимкнути №3\n/addword слово, /delword слово')


def add_source(feed, arg: str) -> str:
    parts = arg.strip().split(maxsplit=1)
    if not parts:
        return 'Напишіть адресу, наприклад: /addsource https://minjust.gov.ua/news Мін\'юст'
    try:
        s = feed.add_source(parts[0], parts[1] if len(parts) > 1 else '')
    except ValueError as error:
        return str(error)
    return f'Додано №{s.id} {s.name}. Першу перевірку лише запам\'ятаю, нове покажу з наступної.'


def disable_source(feed, arg: str) -> str:
    number = arg.strip().lstrip('№#')
    if not number.isdigit():
        return 'Напишіть номер джерела, наприклад: /delsource 3'
    try:
        s = feed.set_active(int(number), False)
    except KeyError as error:
        return str(error).strip("'")
    return f'№{s.id} {s.name} вимкнено. Увімкнути знову: /addsource {s.url}'


def news(feed, arg: str = '') -> str:
    found = feed.search(arg.strip(), limit=10)
    if not found:
        return 'Поки нічого не знайдено.' if not arg.strip() else f'За «{arg.strip()}» нічого не знайдено.'
    return '\n\n'.join(f'{when(n.found_at)} · {n.source}\n{n.title}\n{n.url}' for n in found)


def add_word(feed, arg: str) -> str:
    word = arg.strip().lower()
    if not word:
        return 'Напишіть слово або його початок, наприклад: /addword опік'
    feed.add_keyword(word)
    return f'Додано «{word}». Шукаю за частиною слова: «алімент» знайде й «аліментів».'


def remove_word(feed, arg: str) -> str:
    word = arg.strip().lower()
    return f'Прибрано «{word}».' if word and feed.remove_keyword(word) else f'Слова «{word}» у списку немає.'
