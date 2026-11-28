"""Which handler of the bot takes which Telegram update, without talking to Telegram."""

import pytest
from telegram import Update, User

from hub.bot import build
from hub.store import Store

OWNER = 439959179
STRANGER = 111


@pytest.fixture
def app(tmp_path):
    application = build('123456:ABCdefGhIJKlmNoPQRsTUVwxyZ0123456789', Store(tmp_path / 'i.db'), {OWNER})
    # commands are matched against the bot's own name, which Telegram would tell on start
    application.bot._bot_user = User(id=1, first_name='Ideas', is_bot=True, username='ideas_test_bot')
    return application


def update(app, chat, *, text=None, caption=None, voice=False, edited=False, entities=None):
    message = {'message_id': 7, 'date': 0, 'chat': {'id': chat, 'type': 'private'},
               'from': {'id': chat, 'is_bot': False, 'first_name': 'M'}}
    if text is not None:
        message['text'] = text
    if entities:
        message['entities'] = entities
    if caption is not None:
        message['caption'] = caption
        message['photo'] = [{'file_id': 'x', 'file_unique_id': 'y', 'width': 1, 'height': 1}]
    if voice:
        message['voice'] = {'file_id': 'v', 'file_unique_id': 'w', 'duration': 3}
    if edited:
        message['edit_date'] = 1
    return Update.de_json({'update_id': 1, ('edited_message' if edited else 'message'): message}, app.bot)


def taken_by(app, upd):
    for handler in app.handlers[0]:
        if handler.check_update(upd):
            return handler.callback.__name__
    return None


def command(text):
    return [{'type': 'bot_command', 'offset': 0, 'length': len(text.split()[0])}]


def test_owner_text_becomes_an_idea(app):
    assert taken_by(app, update(app, OWNER, text='Ідея на завтра')) == 'on_idea'


def test_photo_with_caption_becomes_an_idea(app):
    assert taken_by(app, update(app, OWNER, caption='Скрін статті конкурента')) == 'on_idea'


def test_edit_goes_to_the_edit_handler(app):
    assert taken_by(app, update(app, OWNER, text='Виправлено', edited=True)) == 'on_edit'


def test_voice_gets_the_text_only_answer(app):
    assert taken_by(app, update(app, OWNER, voice=True)) == 'on_other'


@pytest.mark.parametrize('text,handler', [
    ('/last', 'on_last'), ('/find аліменти', 'on_find'), ('/done 3', 'handle'), ('/start', 'on_start'),
])
def test_commands(app, text, handler):
    assert taken_by(app, update(app, OWNER, text=text, entities=command(text))) == handler


@pytest.mark.parametrize('kwargs', [
    {'text': 'привіт'}, {'text': '/last', 'entities': command('/last')}, {'voice': True},
    {'text': 'змінив', 'edited': True},
])
def test_strangers_get_nothing(app, kwargs):
    assert taken_by(app, update(app, STRANGER, **kwargs)) is None
