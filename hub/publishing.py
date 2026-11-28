"""The post card in the bot, what its buttons do, and the publishing itself.

The card shows the text exactly as it will go out, where it goes and what can be done with it.
Publishing takes two presses: «Опублікувати», then «Так, опублікувати зараз». Planning a time is
the owner's choice too; the worker then publishes at that time.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import posts as P
from .posts import Post, Posts
from .replies import KYIV, when

TELEGRAM = 'https://api.telegram.org/bot{token}/{method}'


# ---------- the card ----------

def where(post: Post, posts: Posts) -> str:
    if not post.channels:
        return 'ще не вибрано'
    names = []
    for c in post.channels:
        name = P.CHANNELS[c]
        if c == 'telegram':
            name += f' {posts.telegram_channel()}' if posts.telegram_channel() else ' (не задано: /channel @назва)'
        names.append(name)
    return ', '.join(names)


def _header(post: Post, posts: Posts, view: str) -> str:
    who = ' · від Claude' if post.source == 'claude' else ''
    idea = f' · з ідеї №{post.idea_id}' if post.idea_id else ''
    if post.status == P.SCHEDULED:
        head = f'Заплановано №{post.id} на {when(post.scheduled_at)}'
    elif post.status == P.PUBLISHED:
        head = f'Опубліковано №{post.id} · {when(post.published_at)}\n' + '\n'.join(post.links)
    elif post.status == P.FAILED:
        head = f'Не вийшло опублікувати №{post.id}: {post.error}'
    elif post.status == P.CANCELLED:
        head = f'Скасовано №{post.id}'
    elif post.status == P.PUBLISHING:
        head = f'Публікую №{post.id}…'
    else:
        head = f'Чернетка №{post.id}{who}{idea}'
    lines = [head]
    if post.status in P.EDITABLE:
        lines.append(f'Куди: {where(post, posts)}')
    if view == 'confirm':
        lines.append(f'Опублікувати зараз: {where(post, posts)}?')
    elif view == 'plan':
        lines.append('Коли опублікувати? Виберіть час (київський) або «Інший час».')
    return '\n'.join(lines)


def card_text(post: Post, posts: Posts, view: str = 'main') -> str:
    return f'{_header(post, posts, view)}\n\n— — —\n\n{post.text}'


def plan_options(now_utc: datetime) -> list[datetime]:
    """Quick times to plan for, in Kyiv: this evening if it is still ahead, and three times tomorrow."""
    local = now_utc.astimezone(KYIV)
    today = local.replace(second=0, microsecond=0)
    out = []
    evening = today.replace(hour=18, minute=0)
    if evening - local > timedelta(minutes=10):
        out.append(evening)
    tomorrow = today + timedelta(days=1)
    out += [tomorrow.replace(hour=h, minute=0) for h in (9, 13, 18)]
    return out


def _at_label(moment: datetime, now_utc: datetime) -> str:
    local, today = moment.astimezone(KYIV), now_utc.astimezone(KYIV).date()
    day = 'Сьогодні' if local.date() == today else 'Завтра' if local.date() == today + timedelta(days=1) else local.strftime('%d.%m')
    return f'{day} {local:%H:%M}'


def buttons(post: Post, view: str = 'main', *, now_utc: datetime) -> list[list[tuple[str, str]]]:
    """Rows of (label, callback data). Callback data: p<id>:<action>."""
    b = lambda label, action: (label, f'p{post.id}:{action}')  # noqa: E731
    if post.status in (P.PUBLISHED, P.CANCELLED, P.PUBLISHING):
        return []
    if view == 'confirm':
        return [[b('Так, опублікувати зараз', 'yes')], [b('Назад', 'back')]]
    if view == 'plan':
        times = [b(_at_label(o, now_utc), 'at' + o.strftime('%Y%m%d%H%M')) for o in plan_options(now_utc)]
        return [times[i:i + 2] for i in range(0, len(times), 2)] + [[b('Інший час', 'other'), b('Назад', 'back')]]
    if post.status == P.SCHEDULED:
        return [[b('Опублікувати зараз', 'pub'), b('Скасувати план', 'unplan')], [b('Правити', 'edit')]]
    if post.status == P.FAILED:
        return [[b('Спробувати ще', 'pub'), b('Правити', 'edit')], [b('Скасувати допис', 'cancel')]]
    rows = [[b(('✅ ' if c in post.channels else '▫️ ') + name, 't' + c) for c, name in P.CHANNELS.items()]]
    rows.append([b('Опублікувати', 'pub'), b('Запланувати', 'plan')])
    if post.suggested_at and datetime.fromisoformat(post.suggested_at) > now_utc:
        at = datetime.fromisoformat(post.suggested_at).astimezone(KYIV)
        rows.append([b(f'Запланувати на {_at_label(at, now_utc)}', 'at' + at.strftime('%Y%m%d%H%M'))])
    rows.append([b('Правити', 'edit'), b('Скасувати допис', 'cancel')])
    return rows


def markup(rows: list[list[tuple[str, str]]]) -> dict:
    return {'inline_keyboard': [[{'text': t, 'callback_data': d} for t, d in row] for row in rows]}


# ---------- what a button does ----------

_DATA = re.compile(r'^p(\d+):(\w+)$')


def act(posts: Posts, data: str, *, now_utc: datetime) -> tuple[Post | None, str, str, bool]:
    """Apply a pressed button. Returns (post, view to show, short notice, publish now?).

    The views «edit» and «other» mean: the bot asks for a new text or a time by hand.
    """
    m = _DATA.match(data)
    if not m:
        return None, 'main', '', False
    post_id, action = int(m.group(1)), m.group(2)
    post = posts.get(post_id)
    if post is None:
        return None, 'main', 'Такого допису немає', False
    try:
        if action == 'pub':
            if not post.channels:
                return post, 'main', 'Спершу виберіть, куди публікувати', False
            return post, 'confirm', '', False
        if action == 'yes':
            return post, 'main', '', True
        if action in ('plan', 'edit', 'other'):
            if action == 'other' and not post.channels:
                return post, 'main', 'Спершу виберіть, куди публікувати', False
            return post, action, '', False
        if action == 'back':
            return post, 'main', '', False
        if action.startswith('t') and action[1:] in P.CHANNELS:
            return posts.toggle_channel(post_id, action[1:]), 'main', '', False
        if action.startswith('at'):
            if not post.channels:
                return post, 'main', 'Спершу виберіть, куди публікувати', False
            moment = datetime.strptime(action[2:], '%Y%m%d%H%M').replace(tzinfo=KYIV)
            if moment <= now_utc:
                return post, 'plan', 'Цей час уже минув', False
            post = posts.schedule(post_id, moment.isoformat())
            return post, 'main', f'Заплановано на {when(post.scheduled_at)}', False
        if action == 'unplan':
            return posts.unschedule(post_id), 'main', 'План скасовано, це знову чернетка', False
        if action == 'cancel':
            return posts.cancel(post_id), 'main', 'Допис скасовано', False
    except (ValueError, KeyError) as error:
        return posts.get(post_id), 'main', str(error).strip("'"), False
    return post, 'main', '', False


# ---------- a time written by hand ----------

_TIME = re.compile(r'^(?:(сьогодні|завтра)|(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?)?\s*(\d{1,2})[:.](\d{2})$')


def parse_when(text: str, now_utc: datetime) -> datetime:
    """«29.11 10:00», «завтра 9:00», «сьогодні 18:30» or «18:30» (Kyiv) as an aware time ahead of now."""
    m = _TIME.match(' '.join(text.lower().split()))
    if not m:
        raise ValueError('Не зрозумів час. Напишіть, наприклад: 29.11 10:00, завтра 9:00 або 18:30')
    word, day, month, year, hour, minute = m.groups()
    local = now_utc.astimezone(KYIV)
    try:
        if day:
            y = int(year) + (2000 if year and len(year) == 2 else 0) if year else local.year
            moment = datetime(y, int(month), int(day), int(hour), int(minute), tzinfo=KYIV)
            if not year and moment < local - timedelta(days=1):
                moment = moment.replace(year=y + 1)
        else:
            moment = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
            if word == 'завтра':
                moment += timedelta(days=1)
    except ValueError:
        raise ValueError('Такої дати чи часу не буває') from None
    if moment <= now_utc:
        raise ValueError(f'{moment:%d.%m %H:%M} уже минуло')
    return moment


# ---------- publishing ----------

def message_link(chat: dict, message_id: int) -> str:
    if chat.get('username'):
        return f'https://t.me/{chat["username"]}/{message_id}'
    return f'https://t.me/c/{str(chat["id"]).removeprefix("-100")}/{message_id}'


def publish(posts: Posts, post_id: int, client, token: str, *, from_states=(P.DRAFT, P.SCHEDULED, P.FAILED)) -> Post | None:
    """Send the post to its channels. Only one process can take a post, so it never goes out twice."""
    if not posts.claim(post_id, from_states):
        return posts.get(post_id)
    post = posts.get(post_id)
    links = []
    try:
        for channel in post.channels:
            if channel == 'telegram':
                target = posts.telegram_channel()
                if not target:
                    raise RuntimeError('канал не задано, напишіть /channel @назва')
                r = client.post(TELEGRAM.format(token=token, method='sendMessage'),
                                json={'chat_id': target, 'text': post.text})
                data = r.json()
                if not data.get('ok'):
                    raise RuntimeError(data.get('description') or f'Telegram відповів {r.status_code}')
                links.append(message_link(data['result']['chat'], data['result']['message_id']))
        return posts.finish(post_id, links)
    except Exception as error:  # the reason goes to the card, without the bot token
        return posts.fail(post_id, str(error).replace(token, '***') or type(error).__name__)


def send_card(posts: Posts, post: Post, client, token: str, chat: int, *, now_utc: datetime) -> None:
    """Show (or refresh) the card of a post in the owner's chat, through the plain HTTP API."""
    body = {'text': card_text(post, posts), 'disable_web_page_preview': True,
            'reply_markup': markup(buttons(post, now_utc=now_utc))}
    if post.card_message and post.card_chat:
        r = client.post(TELEGRAM.format(token=token, method='editMessageText'),
                        json={**body, 'chat_id': post.card_chat, 'message_id': post.card_message})
        if r.json().get('ok') or 'not modified' in (r.json().get('description') or ''):
            posts.card_shown(post.id)
            return
    r = client.post(TELEGRAM.format(token=token, method='sendMessage'), json={**body, 'chat_id': chat})
    data = r.json()
    if data.get('ok'):
        posts.set_card(post.id, chat, data['result']['message_id'])


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
