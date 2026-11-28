"""Button flows of the bot, run against stand-ins for Telegram: what was asked, what was answered."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hub import menu
from hub.bot import build
from hub.posts import Posts
from hub.store import Store

OWNER = 42


@pytest.fixture
def bot(tmp_path):
    store, posts = Store(tmp_path / 'i.db'), Posts(tmp_path / 'i.db')
    posts.set_setting('telegram_channel', '@mseleznov')
    app = build('123456:ABCdefGhIJKlmNoPQRsTUVwxyZ0123456789', store, {OWNER}, posts=posts)
    handlers = {h.callback.__name__: h.callback for h in app.handlers[0]}
    return SimpleNamespace(store=store, posts=posts, handlers=handlers, sent=[])


def message_update(bot, text=None, caption=None, message_id=10):
    message = MagicMock()
    message.text, message.caption, message.message_id, message.chat_id = text, caption, message_id, OWNER
    message.forward_origin = None

    async def reply_text(body, **kwargs):
        bot.sent.append((body, kwargs.get('reply_markup')))
        return SimpleNamespace(chat_id=OWNER, message_id=100 + len(bot.sent))
    message.reply_text = reply_text
    upd = MagicMock()
    upd.message = upd.effective_message = message
    upd.effective_chat.id = OWNER
    return upd


def press(bot, data, message_id=7):
    upd = message_update(bot, text='Ідея №1 · картка', message_id=message_id)
    query = upd.callback_query
    query.data, query.answer = data, AsyncMock()
    query.message = upd.message
    query.edit_message_text = AsyncMock()
    return upd


def run(bot, name, upd):
    context = MagicMock()
    context.args = []
    context.bot.edit_message_text = AsyncMock()
    context.bot.send_message = AsyncMock()
    asyncio.run(bot.handlers[name](upd, context))
    return context


def labels(markup):
    return [b.text for row in markup.inline_keyboard for b in row] if markup else []


def test_new_post_button_asks_for_the_text_then_shows_the_card(bot):
    run(bot, 'on_panel', message_update(bot, text=menu.NEW_POST))
    assert bot.sent[-1][0].startswith('Надішліть текст допису')
    run(bot, 'on_idea', message_update(bot, text='Мій перший допис у канал'))
    card, markup = bot.sent[-1]
    assert card.startswith('Чернетка №1') and card.endswith('Мій перший допис у канал')
    assert 'Опублікувати' in labels(markup)
    assert bot.store.count() == 0  # the text went to the post, not to the ideas
    run(bot, 'on_idea', message_update(bot, text='А це вже ідея'))
    assert bot.store.count() == 1


def test_edit_button_asks_for_a_new_text(bot):
    post = bot.posts.create('Старий текст')
    run(bot, 'on_button', press(bot, f'p{post.id}:edit'))
    assert 'новий текст допису №1' in bot.sent[-1][0]
    run(bot, 'on_idea', message_update(bot, text='Новий текст'))
    assert bot.posts.get(post.id).text == 'Новий текст'
    assert bot.sent[-1][0].endswith('Новий текст')


def test_other_time_button_and_a_bad_time(bot):
    post = bot.posts.create('Текст')
    run(bot, 'on_button', press(bot, f'p{post.id}:other'))
    assert bot.sent[-1][0].startswith('Коли опублікувати №1')
    run(bot, 'on_idea', message_update(bot, text='колись'))
    assert 'Не зрозумів час' in bot.sent[-1][0] and bot.posts.waiting(OWNER) == ('plan', 1)
    run(bot, 'on_idea', message_update(bot, text='1.12.2030 10:00'))
    assert bot.posts.get(post.id).status == 'заплановано' and bot.posts.waiting(OWNER) is None


def test_cancel_and_panel_stop_the_waiting(bot):
    run(bot, 'on_panel', message_update(bot, text=menu.FIND))
    assert bot.posts.waiting(OWNER) == ('find', None)
    run(bot, 'on_menu_button', press(bot, 'm:cancel'))
    assert bot.posts.waiting(OWNER) is None
    run(bot, 'on_panel', message_update(bot, text=menu.NEW_POST))
    run(bot, 'on_panel', message_update(bot, text=menu.IDEAS))
    assert bot.posts.waiting(OWNER) is None


def test_find_by_button(bot):
    bot.store.add('Допис про аліменти з військового')
    run(bot, 'on_panel', message_update(bot, text=menu.FIND))
    run(bot, 'on_idea', message_update(bot, text='аліменти'))
    text, markup = bot.sent[-1]
    assert 'військового' in text and labels(markup) == ['№1']


def test_idea_buttons(bot):
    run(bot, 'on_idea', message_update(bot, text='Ідея для каналу #допис'))
    assert labels(bot.sent[-1][1]) == ['📝 Зробити допис', 'Відкрити']
    run(bot, 'on_idea_button', press(bot, 'i1:open'))
    assert bot.sent[-1][0].startswith('Ідея №1') and 'В роботі' in labels(bot.sent[-1][1])
    upd = press(bot, 'i1:work')
    run(bot, 'on_idea_button', upd)
    assert bot.store.get(1).status == 'в роботі'
    assert upd.callback_query.edit_message_text.await_count == 1
    run(bot, 'on_idea_button', press(bot, 'i1:post'))
    assert bot.posts.get(1).idea_id == 1 and bot.sent[-1][0].startswith('Чернетка №1 · з ідеї №1')


def test_settings_sources_and_words(bot):
    run(bot, 'on_panel', message_update(bot, text=menu.SETTINGS))
    assert 'Канал для дописів: @mseleznov' in bot.sent[-1][0]
    upd = press(bot, 'm:off1')
    run(bot, 'on_menu_button', upd)
    from hub.feed import Feed
    feed = Feed(bot.posts.path)
    assert not feed.sources()[0].active
    run(bot, 'on_menu_button', press(bot, 'm:dw:шлюб'))
    assert 'шлюб' not in feed.keywords()
    run(bot, 'on_menu_button', press(bot, 'm:addword'))
    run(bot, 'on_idea', message_update(bot, text='опіка'))
    assert 'опіка' in feed.keywords()


def test_posts_list_opens_cards(bot):
    bot.posts.create('Перший')
    bot.posts.create('Другий')
    run(bot, 'on_panel', message_update(bot, text=menu.MY_POSTS))
    assert labels(bot.sent[-1][1]) == ['№2', '№1', 'Показати й опубліковані']
    run(bot, 'on_open_card', press(bot, 'c1:open'))
    assert bot.sent[-1][0].startswith('Чернетка №1')
