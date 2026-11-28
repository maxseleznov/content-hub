"""The bot's buttons: the panel under the input field, the idea card and the settings.

Everything here is text and button rows (label, callback data), so it can be tested without
Telegram. The bot turns the rows into Telegram keyboards.
"""

from __future__ import annotations

from .replies import STATUS_COMMANDS, when
from .store import Idea

NEW_POST, MY_POSTS = '📝 Новий допис', '📋 Мої дописи'
IDEAS, FIND = '💡 Останні ідеї', '🔎 Знайти ідею'
NEWS, REPORT = '📰 Новини', '☀️ Звіт зараз'
SETTINGS = '⚙️ Налаштування'
PANEL = [[NEW_POST, MY_POSTS], [IDEAS, FIND], [NEWS, REPORT], [SETTINGS]]
PANEL_TEXTS = [t for row in PANEL for t in row]
PANEL_VERSION = '1'  # raise it when the panel changes: the bot then sends the new one on start

WELCOME = (
    'Кнопки тепер унизу, під полем вводу.\n\n'
    'Ідея: просто напишіть її одним повідомленням, я збережу. Слова з # стануть тегами.\n'
    f'{NEW_POST} — я попрошу текст і покажу чернетку з кнопками.\n'
    'Без вашого «Так, опублікувати зараз» нічого не виходить.'
)

ASK = {
    'post': 'Надішліть текст допису одним повідомленням, точно таким, яким він має вийти.',
    'edit': 'Надішліть новий текст допису №{id} одним повідомленням.',
    'plan': 'Коли опублікувати №{id}? Напишіть день і час за Києвом, наприклад: 29.11 10:00, завтра 9:00 або 18:30.',
    'find': 'Що шукати? Напишіть слово або кілька.',
    'channel': 'Перешліть сюди будь-який допис зі свого каналу або напишіть його назву, наприклад @mseleznov.',
    'addsource': 'Надішліть адресу сторінки новин або RSS. Назву можна дописати через пробіл: https://minjust.gov.ua/news Мін\'юст',
    'addword': 'Надішліть слово або його початок, наприклад «опік». Шукаю за частиною слова.',
}

CANCEL = [[('Скасувати', 'm:cancel')]]

_STATUS_LABEL = {'work': 'В роботі', 'done': 'Зроблено', 'later': 'Відкласти', 'new': 'Знову нова'}


def idea_card(idea: Idea) -> str:
    tags = f"\nТеги: {', '.join('#' + t for t in idea.tags)}" if idea.tags else ''
    note = f'\nПримітка: {idea.note}' if idea.note else ''
    return f'Ідея №{idea.id} · {when(idea.created_at)} · {idea.status}{tags}{note}\n\n{idea.text}'


def idea_buttons(idea: Idea) -> list[list[tuple[str, str]]]:
    statuses = [(label, f'i{idea.id}:{cmd}') for cmd, label in _STATUS_LABEL.items()
                if STATUS_COMMANDS[cmd] != idea.status]
    return [statuses, [('📝 Зробити допис', f'i{idea.id}:post')]]


def saved_buttons(idea: Idea) -> list[list[tuple[str, str]]]:
    return [[('📝 Зробити допис', f'i{idea.id}:post'), ('Відкрити', f'i{idea.id}:open')]]


def numbers(prefix: str, ids: list[int]) -> list[list[tuple[str, str]]]:
    """Buttons «№12» that open a card, five a row."""
    cells = [(f'№{i}', f'{prefix}{i}:open') for i in ids]
    return [cells[i:i + 5] for i in range(0, len(cells), 5)]


def settings(channel: str | None, feed) -> tuple[str, list[list[tuple[str, str]]]]:
    active = sum(1 for s in feed.sources() if s.active)
    text = (f'Канал для дописів: {channel or "ще не задано"}\n'
            f'Джерел новин: {active}, ключових слів: {len(feed.keywords())}')
    return text, [[('📣 Канал для дописів', 'm:channel')], [('🌐 Джерела новин', 'm:sources')],
                  [('🔑 Ключові слова', 'm:words')]]


def sources(feed) -> tuple[str, list[list[tuple[str, str]]]]:
    lines, rows = [], []
    for s in feed.sources():
        via = f' (сайт не пускає сервер, читаю через {s.via})' if s.via else ''
        state = 'вимкнено' if not s.active else (f'помилка: {s.last_error[:120]}' if s.last_error
                                                 else f'перевірено {when(s.last_checked) if s.last_checked else "ще ні"}{via}')
        lines.append(f'№{s.id} {s.name} — {state}\n{s.url}')
        rows.append([(f'Вимкнути №{s.id} {s.name}'[:40], f'm:off{s.id}') if s.active
                     else (f'Увімкнути №{s.id} {s.name}'[:40], f'm:on{s.id}')])
    rows.append([('➕ Додати джерело', 'm:addsource')])
    return '\n\n'.join(lines) or 'Джерел немає.', rows


def words(feed) -> tuple[str, list[list[tuple[str, str]]]]:
    found = feed.keywords()
    text = ('Новиною стає посилання, в чиїй назві є одне з цих слів (або їх початок).\n'
            'Натисніть слово, щоб прибрати його.')
    cells = [(f'✖ {w}', f'm:dw:{w}') for w in found if len(f'm:dw:{w}'.encode()) <= 64]
    rows = [cells[i:i + 3] for i in range(0, len(cells), 3)]
    return text, rows + [[('➕ Додати слово', 'm:addword')]]
