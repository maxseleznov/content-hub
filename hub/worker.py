"""The background worker: checks the sources every few hours, sends the morning report,
shows the owner the drafts Claude wrote and publishes the posts he planned, at their time.

It sends through Telegram's plain HTTP API (no polling), so it runs beside the bot without
getting in its way. Settings (environment): TELEGRAM_BOT_TOKEN, OWNER_CHAT_IDS, DB_PATH,
REPORT_TIME (Kyiv, default 09:00), CHECK_HOURS (default 3).
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import publishing, report
from .bot import owner_chats
from .feed import Feed, check
from .posts import SCHEDULED, Posts
from .replies import KYIV
from .store import Store

log = logging.getLogger('hub.worker')

USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
# what an ordinary browser sends: some sites refuse a request that carries only the user agent
HEADERS = {'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
           'Accept-Language': 'uk-UA,uk;q=0.9,en;q=0.6'}


def fetcher(client: httpx.Client):
    def fetch(url: str) -> str:
        r = client.get(url)
        r.raise_for_status()
        return r.text
    return fetch


def report_due(now_kyiv: datetime, report_time: str, last_report_day: str | None) -> bool:
    """True once a day, from REPORT_TIME on, until the report of that day is sent."""
    hour, minute = (int(x) for x in report_time.split(':'))
    return now_kyiv.strftime('%Y-%m-%d') != last_report_day and (now_kyiv.hour, now_kyiv.minute) >= (hour, minute)


def check_due(now_utc: datetime, last_check: str | None, every_hours: float) -> bool:
    if not last_check:
        return True
    return now_utc - datetime.fromisoformat(last_check) >= timedelta(hours=every_hours)


def send(client: httpx.Client, token: str, chats: set[int], text: str) -> None:
    for chat in chats:
        for part in report.split(text):
            r = client.post(f'https://api.telegram.org/bot{token}/sendMessage',
                            json={'chat_id': chat, 'text': part, 'disable_web_page_preview': True})
            if r.status_code != 200:
                log.warning('Telegram answered %s', r.status_code)


def run_posts(posts: Posts, client, token: str, chats: set[int], *, now_utc: datetime) -> None:
    """Publish what is due, then bring the cards in the owner's chat up to date."""
    owner = min(chats)
    for post in posts.due(now_utc.isoformat(timespec='seconds')):
        done = publishing.publish(posts, post.id, client, token, from_states=(SCHEDULED,))
        log.info('planned post %s: %s', post.id, done.status if done else '?')
        if done and done.card_message:
            publishing.send_card(posts, done, client, token, owner, now_utc=now_utc)
        if done:
            notice = (f'Опубліковано за планом №{done.id}:\n' + '\n'.join(done.links)) if done.links else \
                     f'Не вийшло опублікувати за планом №{done.id}: {done.error}. Картка: /card {done.id}'
            client.post(publishing.TELEGRAM.format(token=token, method='sendMessage'),
                        json={'chat_id': owner, 'text': notice, 'disable_web_page_preview': True})
    for post in posts.cards_to_send():
        publishing.send_card(posts, post, client, token, owner, now_utc=now_utc)


def run_once(store: Store, feed: Feed, client: httpx.Client, token: str, chats: set[int], *,
             now_utc: datetime, report_time: str, every_hours: float, posts: Posts | None = None) -> None:
    if posts is not None:
        try:
            run_posts(posts, client, token, chats, now_utc=now_utc)
        except Exception:
            log.exception('posts round failed')
    failed: list[str] = []
    now_kyiv = now_utc.astimezone(KYIV)
    sending = report_due(now_kyiv, report_time, feed.get_meta('last_report_day'))
    if sending or check_due(now_utc, feed.get_meta('last_check'), every_hours):
        found, failed = check(feed, fetcher(client))
        feed.set_meta('last_check', now_utc.isoformat(timespec='seconds'))
        feed.set_meta('last_failed', ', '.join(failed))
        log.info('checked sources: %d new, %d failed', len(found), len(failed))
    if sending:
        news = feed.unreported()
        failed = failed or [n for n in (feed.get_meta('last_failed') or '').split(', ') if n]
        send(client, token, chats, report.morning(store, news, failed, today=now_kyiv))
        feed.mark_reported([n.id for n in news])
        feed.set_meta('last_report_day', now_kyiv.strftime('%Y-%m-%d'))
        log.info('morning report sent: %d news', len(news))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)  # its lines would carry the bot token
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('TELEGRAM_BOT_TOKEN is not set')
    db = os.environ.get('DB_PATH', '/data/ideas.db')
    store, feed, posts = Store(db), Feed(db), Posts(db)
    chats = owner_chats()
    report_time = os.environ.get('REPORT_TIME', '09:00')
    every = float(os.environ.get('CHECK_HOURS', '3'))
    with httpx.Client(timeout=30, follow_redirects=True, headers=HEADERS) as client:
        while True:
            try:
                run_once(store, feed, client, token, chats, now_utc=datetime.now(timezone.utc),
                         report_time=report_time, every_hours=every, posts=posts)
            except Exception:
                log.exception('worker round failed')
            time.sleep(60)


if __name__ == '__main__':
    main()
