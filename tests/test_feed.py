from datetime import datetime, timezone

import pytest

from hub import replies, report
from hub.feed import DEFAULT_SOURCES, Feed, check, links_of, matches
from hub.store import Store
from hub.worker import check_due, report_due, run_once

PAGE = """<html><body>
<nav><a href="/">Головна</a><a href="/news">Новини</a><a href="#top">вгору</a></nav>
<a href="/news/1">Мін'юст відкрив цифровий офіс ДРАЦС у Полтаві для всієї країни</a>
<a href="https://minjust.gov.ua/news/2#c"><span>Уряд затвердив</span> нові правила   реєстрації шлюбу онлайн</a>
<a href="https://other.site/news/3">Чужий сайт про розірвання шлюбу і аліменти тощо</a>
<a href="mailto:x@y.z">Напишіть нам листа щодо будь-яких питань</a>
</body></html>"""

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Аліменти з військових: нова постанова</title><link>https://sud.ua/a/1</link></item>
<item><title>Податки</title><link>https://sud.ua/a/2</link></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Розірвання шлюбу через Дію</title><link href="https://diia.gov.ua/n/1"/></entry></feed>"""


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'ideas.db'
    store, feed = Store(path), Feed(path)
    yield store, feed
    store.close()
    feed.close()


def test_page_links_keep_own_site_titles_only():
    links = links_of('https://minjust.gov.ua/news', PAGE)
    assert links == [
        ('https://minjust.gov.ua/news/1', "Мін'юст відкрив цифровий офіс ДРАЦС у Полтаві для всієї країни"),
        ('https://minjust.gov.ua/news/2', 'Уряд затвердив нові правила реєстрації шлюбу онлайн'),
    ]


def test_rss_and_atom_feeds():
    assert links_of('https://sud.ua/rss', RSS)[0] == ('https://sud.ua/a/1', 'Аліменти з військових: нова постанова')
    assert links_of('https://diia.gov.ua/rss', ATOM) == [('https://diia.gov.ua/n/1', 'Розірвання шлюбу через Дію')]


def test_keywords_match_parts_of_words_and_apostrophes():
    assert matches('Аліментів стане більше', ['алімент'])
    assert matches('Мінʼюст і ДРАЦС', ['драцс'])
    assert not matches('Податкова реформа', ['шлюб'])


def test_defaults_are_seeded_once_and_owner_changes_stay(tmp_path):
    feed = Feed(tmp_path / 'a.db')
    assert len(feed.sources()) == len(DEFAULT_SOURCES)
    feed.set_active(1, False)
    feed.remove_keyword('шлюб')
    feed.close()
    again = Feed(tmp_path / 'a.db')
    assert not again.sources()[0].active
    assert 'шлюб' not in again.keywords()


def test_first_check_remembers_then_only_new_matching_links_are_news(db):
    _, feed = db
    pages = {s.url: '<a href="/x/1">Стара новина про розірвання шлюбу в Україні</a>' for s in feed.sources()}
    found, failed = check(feed, lambda url: pages[url])
    assert found == [] and failed == []
    pages = {s.url: pages[s.url] + '<a href="/x/2">Нова постанова щодо аліментів і дітей</a>'
                                   '<a href="/x/3">Нова постанова щодо податків на землю</a>' for s in feed.sources()}
    found, _ = check(feed, lambda url: pages[url])
    assert len(found) == len(DEFAULT_SOURCES)
    assert all('аліментів' in n.title for n in found)
    assert check(feed, lambda url: pages[url])[0] == []


def test_a_broken_source_does_not_stop_the_others(db):
    _, feed = db

    def fetch(url):
        if 'rada' in url:
            raise TimeoutError('slow')
        return '<a href="/z">Будь-яка новина про розлучення онлайн</a>'

    _, failed = check(feed, fetch)
    assert failed == ['Верховна Рада']
    rada = next(s for s in feed.sources() if 'rada' in s.url)
    assert 'не відповів вчасно' in rada.last_error and 'Google' in rada.last_error


def test_a_site_that_refuses_the_server_is_read_through_google_news(db):
    import httpx
    _, feed = db
    calls = []
    GOOGLE = RSS.replace('https://sud.ua/a/1', 'https://news.google.com/rss/articles/x')

    def fetch(url):
        calls.append(url)
        if 'minjust.gov.ua/news' in url:
            raise httpx.HTTPStatusError('403', request=httpx.Request('GET', url), response=httpx.Response(403))
        if 'news.google.com' in url:
            assert 'site%3Aminjust.gov.ua' in url and 'hl=uk' in url
            return GOOGLE
        return '<a href="/z">Будь-яка новина про розлучення онлайн</a>'

    _, failed = check(feed, fetch)
    assert failed == []
    minjust = feed.sources()[0]
    assert minjust.via == 'Google Новини' and minjust.last_error == ''
    assert 'через Google Новини' in replies.sources(feed)
    RSS2 = GOOGLE.replace('<item>', '<item><title>Новий порядок розірвання шлюбу - Мінʼюст</title>'
                                 '<link>https://news.google.com/rss/articles/y</link></item><item>', 1)
    found, _ = check(feed, lambda url: (_ for _ in ()).throw(TimeoutError()) if 'minjust.gov.ua/news' in url
                     else RSS2 if 'news.google.com' in url and 'minjust' in url else '')
    assert [n.title for n in found] == ['Новий порядок розірвання шлюбу']


def test_add_source_validates_and_reactivates(db):
    _, feed = db
    with pytest.raises(ValueError):
        feed.add_source('minjust.gov.ua')
    s = feed.add_source('https://example.com/news', 'Приклад')
    feed.set_active(s.id, False)
    assert feed.add_source('https://example.com/news', 'Приклад').active
    assert 'Додано' in replies.add_source(feed, 'https://example.org/rss')
    assert 'вимкнено' in replies.disable_source(feed, str(s.id))
    assert 'немає' in replies.disable_source(feed, '999')


def test_schedule():
    kyiv_9 = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc).replace(hour=7)  # 09:00 Kyiv in winter
    from hub.replies import KYIV
    assert report_due(kyiv_9.astimezone(KYIV), '09:00', '2026-11-28')
    assert not report_due(kyiv_9.astimezone(KYIV), '09:00', '2026-11-29')
    assert not report_due(kyiv_9.astimezone(KYIV), '09:30', '2026-11-28')
    assert check_due(kyiv_9, None, 3)
    assert not check_due(kyiv_9, '2026-11-29T06:00:00+00:00', 3)
    assert check_due(kyiv_9, '2026-11-29T04:00:00+00:00', 3)


def test_report_text_and_split(db):
    store, feed = db
    store.add('Ідея для допису про Дію')
    store.update(store.add('Сторінка для військових').id, status='в роботі')
    text = report.morning(store, [], ['Дія'], today=datetime.now(timezone.utc))
    assert 'Нові ідеї за вчора й сьогодні: 2' in text
    assert 'В роботі' in text and 'Не відкрились: Дія' in text
    assert 'нового за ключовими словами немає' in text
    parts = report.split('абзац\n\n' * 2000, limit=100)
    assert all(len(p) <= 100 for p in parts) and len(parts) > 1


class FakeClient:
    def __init__(self):
        self.sent = []

    def get(self, url):
        class R:
            text = '<a href="/n/1">Нова новина про аліменти для всіх</a>'

            def raise_for_status(self):
                pass
        return R()

    def post(self, url, json):
        self.sent.append(json)

        class R:
            status_code = 200
        return R()


def test_worker_sends_one_report_a_day(db):
    store, feed = db
    client = FakeClient()
    morning = datetime(2026, 11, 29, 7, 5, tzinfo=timezone.utc)  # 09:05 Kyiv
    run_once(store, feed, client, 'TOKEN', {42}, now_utc=morning, report_time='09:00', every_hours=3)
    run_once(store, feed, client, 'TOKEN', {42}, now_utc=morning.replace(minute=6), report_time='09:00', every_hours=3)
    assert len(client.sent) == 1 and client.sent[0]['chat_id'] == 42
    assert feed.get_meta('last_report_day') == '2026-11-29'
