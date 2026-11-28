"""The morning report the bot sends: new ideas, ideas in work, what turned up on the sources."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .feed import NewsItem
from .replies import KYIV, line
from .store import Store

LIMIT = 4000  # Telegram takes up to 4096 characters a message


def morning(store: Store, news: list[NewsItem], failed: list[str], *, today: datetime) -> str:
    """The report text for the morning of `today` (a Kyiv time)."""
    since = (today - timedelta(days=1)).astimezone(KYIV).replace(hour=0, minute=0, second=0, microsecond=0)
    new_ideas = store.search(since=since.astimezone(timezone.utc).isoformat(timespec='seconds'), limit=50)
    in_work = store.recent(5, status='в роботі')
    parts = [f'Доброго ранку! {today.astimezone(KYIV):%d.%m}']
    if new_ideas:
        parts.append(f'Нові ідеї за вчора й сьогодні: {len(new_ideas)}\n\n' + '\n\n'.join(line(i) for i in new_ideas[:10]))
    if in_work:
        parts.append('В роботі:\n\n' + '\n\n'.join(line(i) for i in in_work))
    if news:
        parts.append(f'Нове в джерелах: {len(news)}\n\n' + '\n\n'.join(f'{n.source}: {n.title}\n{n.url}' for n in news[:15]))
        if len(news) > 15:
            parts.append(f'…і ще {len(news) - 15}: /news')
    else:
        parts.append('У джерелах нового за ключовими словами немає.')
    if failed:
        parts.append('Не відкрились: ' + ', '.join(failed) + '. Список джерел: /sources')
    return '\n\n— — —\n\n'.join(parts)


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Messages no longer than Telegram allows, cut between paragraphs where possible."""
    out, current = [], ''
    for block in text.split('\n\n'):
        while len(block) > limit:
            if current:
                out.append(current)
                current = ''
            out.append(block[:limit])
            block = block[limit:]
        candidate = f'{current}\n\n{block}' if current else block
        if len(candidate) > limit:
            out.append(current)
            current = block
        else:
            current = candidate
    if current:
        out.append(current)
    return out
