"""Drafts, the card's buttons, planned times and publishing, without Telegram itself."""

from datetime import datetime, timezone

import pytest

from hub import posts as P
from hub.posts import Posts
from hub.publishing import act, buttons, card_text, parse_when, publish
from hub.worker import run_posts

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)  # 14:00 Kyiv
TOKEN = '123456:SECRET-token'


@pytest.fixture
def posts(tmp_path):
    p = Posts(tmp_path / 'ideas.db')
    p.set_setting('telegram_channel', '@mseleznov')
    yield p
    p.close()


def data(rows):
    return [d for row in rows for _, d in row]


def test_draft_is_checked(posts):
    with pytest.raises(ValueError):
        posts.create('   ')
    with pytest.raises(ValueError):
        posts.create('х' * (P.MAX_LEN + 1))
    with pytest.raises(ValueError):
        posts.create('Текст', channels=['tiktok'])
    post = posts.create('Перший допис')
    assert post.channels == ['telegram'] and post.status == P.DRAFT and post.card_state == 'ok'


def test_card_shows_the_text_and_where_it_goes(posts):
    post = posts.create('Розлучення онлайн: що змінилося', source='claude', idea_id=3)
    text = card_text(post, posts)
    assert text.startswith('Чернетка №1 · від Claude · з ідеї №3\nКуди: Telegram-канал @mseleznov')
    assert text.endswith('Розлучення онлайн: що змінилося')
    assert data(buttons(post, now_utc=NOW)) == ['p1:ttelegram', 'p1:pub', 'p1:plan', 'p1:edit', 'p1:cancel']


def test_publishing_takes_two_presses(posts):
    post = posts.create('Текст')
    shown, view, _, go = act(posts, f'p{post.id}:pub', now_utc=NOW)
    assert view == 'confirm' and not go
    assert data(buttons(shown, 'confirm', now_utc=NOW)) == [f'p{post.id}:yes', f'p{post.id}:back']
    _, _, _, go = act(posts, f'p{post.id}:yes', now_utc=NOW)
    assert go


def test_no_channel_no_publishing(posts):
    post = posts.create('Текст')
    post, _, _, _ = act(posts, f'p{post.id}:ttelegram', now_utc=NOW)
    assert post.channels == []
    _, view, notice, go = act(posts, f'p{post.id}:pub', now_utc=NOW)
    assert view == 'main' and 'виберіть' in notice and not go


def test_plan_buttons_and_planning(posts):
    post = posts.create('Текст')
    _, view, _, _ = act(posts, f'p{post.id}:plan', now_utc=NOW)
    labels = [t for row in buttons(post, 'plan', now_utc=NOW) for t, _ in row]
    assert labels == ['Сьогодні 18:00', 'Завтра 09:00', 'Завтра 13:00', 'Завтра 18:00', 'Інший час', 'Назад']
    post, _, notice, _ = act(posts, f'p{post.id}:at202611290900', now_utc=NOW)
    assert post.status == P.SCHEDULED and post.scheduled_at == '2026-11-29T07:00:00+00:00'
    assert 'Заплановано' in notice
    post, _, _, _ = act(posts, f'p{post.id}:unplan', now_utc=NOW)
    assert post.status == P.DRAFT and post.scheduled_at is None
    _, view, notice, _ = act(posts, f'p{post.id}:at202611271000', now_utc=NOW)
    assert view == 'plan' and 'минув' in notice


def test_suggested_time_becomes_a_button(posts):
    post = posts.create('Текст', source='claude', suggested_at='2026-11-30T09:00:00+02:00')
    assert any(t == 'Запланувати на 30.11 09:00' for row in buttons(post, now_utc=NOW) for t, _ in row)


@pytest.mark.parametrize('text,expected', [
    ('29.11 10:00', '2026-11-29 10:00'), ('завтра 9:00', '2026-11-29 09:00'), ('18:30', '2026-11-28 18:30'),
    ('сьогодні 15.05', '2026-11-28 15:05'), ('05.01 09:00', '2027-01-05 09:00'), ('1.12.2026 8:00', '2026-12-01 08:00'),
])
def test_written_times_are_kyiv(text, expected):
    assert parse_when(text, NOW).strftime('%Y-%m-%d %H:%M') == expected


@pytest.mark.parametrize('text', ['13:00', 'вчора 9:00', '31.02 10:00', 'колись'])
def test_bad_or_past_times(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


class Telegram:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def post(self, url, json):
        self.calls.append((url.rsplit('/', 1)[-1], json))
        answer = self.answer

        class R:
            status_code = 200

            def json(self):
                return answer
        return R()


OK = {'ok': True, 'result': {'message_id': 77, 'chat': {'id': -1001, 'username': 'mseleznov'}}}


def test_publish_sends_once_and_keeps_the_link(posts):
    post = posts.create('Допис для каналу')
    tg = Telegram(OK)
    done = publish(posts, post.id, tg, TOKEN)
    assert done.status == P.PUBLISHED and done.links == ['https://t.me/mseleznov/77']
    assert tg.calls == [('sendMessage', {'chat_id': '@mseleznov', 'text': 'Допис для каналу'})]
    assert publish(posts, post.id, tg, TOKEN).status == P.PUBLISHED
    assert len(tg.calls) == 1  # pressed twice, published once


def test_failure_is_shown_without_the_token(posts):
    post = posts.create('Допис')
    done = publish(posts, post.id, Telegram({'ok': False, 'description': f'Forbidden: bot {TOKEN} is not a member'}), TOKEN)
    assert done.status == P.FAILED and TOKEN not in done.error and 'Forbidden' in done.error
    assert data(buttons(done, now_utc=NOW))[0] == f'p{post.id}:pub'
    assert posts.edit(post.id, text='Виправлений').status == P.DRAFT


def test_channel_not_set(tmp_path):
    posts = Posts(tmp_path / 'x.db')
    done = publish(posts, posts.create('Допис').id, Telegram(OK), TOKEN)
    assert done.status == P.FAILED and '/channel' in done.error


def test_worker_publishes_planned_posts_and_brings_claude_drafts(posts):
    planned = posts.create('Заплановано')
    posts.set_card(planned.id, 42, 5)
    posts.schedule(planned.id, '2026-11-28T11:59:00+00:00')
    later = posts.create('Пізніше')
    posts.schedule(later.id, '2026-11-29T07:00:00+00:00')
    claude = posts.create('Від Claude', source='claude')
    tg = Telegram(OK)
    run_posts(posts, tg, TOKEN, {42}, now_utc=NOW)
    assert posts.get(planned.id).status == P.PUBLISHED
    assert posts.get(later.id).status == P.SCHEDULED
    methods = [m for m, _ in tg.calls]
    assert methods == ['sendMessage', 'editMessageText', 'sendMessage', 'sendMessage']
    assert 'Опубліковано за планом' in tg.calls[2][1]['text']
    assert posts.get(claude.id).card_state == 'ok' and posts.get(claude.id).card_message == 77
    tg.calls.clear()
    run_posts(posts, tg, TOKEN, {42}, now_utc=NOW)
    assert tg.calls == []
    posts.edit(claude.id, text='Змінив Claude', by_claude=True)
    run_posts(posts, tg, TOKEN, {42}, now_utc=NOW)
    assert [m for m, _ in tg.calls] == ['editMessageText']


def test_post_from_an_edited_telegram_message(posts):
    post = posts.create('Було', tg_chat=42, tg_message=9)
    assert posts.by_message(42, 9).id == post.id
    assert posts.edit(post.id, text='Стало').text == 'Стало'
    posts.cancel(post.id)
    with pytest.raises(ValueError):
        posts.edit(post.id, text='Після скасування')
