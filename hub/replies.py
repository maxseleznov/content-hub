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
    '/new 12 — знову нова'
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
