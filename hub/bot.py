"""The Telegram bot: the owner writes an idea, the bot keeps it.

It talks only to the chats listed in OWNER_CHAT_IDS and stays silent to everyone else, so a
stranger who finds the bot learns nothing. It asks Telegram for updates itself (long polling),
so the server needs no open port.

Settings (environment): TELEGRAM_BOT_TOKEN, OWNER_CHAT_IDS (comma-separated), DB_PATH.
"""

from __future__ import annotations

import logging
import os

from telegram import BotCommand, Update
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

from . import replies
from .store import Store

log = logging.getLogger('hub.bot')


def owner_chats() -> set[int]:
    raw = os.environ.get('OWNER_CHAT_IDS', '')
    chats = {int(part) for part in raw.replace(' ', '').split(',') if part.lstrip('-').isdigit()}
    if not chats:
        raise SystemExit('OWNER_CHAT_IDS is empty: the bot would answer nobody')
    return chats


def build(token: str, store: Store, owners: set[int]) -> Application:
    only_owner = filters.Chat(chat_id=list(owners))
    app = ApplicationBuilder().token(token).build()

    async def reply(update: Update, text: str) -> None:
        await update.effective_message.reply_text(text, disable_web_page_preview=True)

    async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, replies.HELP)

    async def on_last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, replies.last(store, ' '.join(context.args)))

    async def on_find(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, replies.find(store, ' '.join(context.args)))

    def status_handler(command: str):
        async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            await reply(update, replies.set_status(store, command, ' '.join(context.args)))
        return handle

    async def on_idea(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        text = message.text or message.caption or ''
        if not text.strip():
            await reply(update, 'Поки зберігаю лише текст. Напишіть ідею словами або додайте підпис.')
            return
        idea = store.add(text, source='telegram', tg_chat=message.chat_id, tg_message=message.message_id)
        log.info('idea %s saved', idea.id)
        await reply(update, replies.saved(idea))

    async def on_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.edited_message
        idea = store.replace_from_telegram(message.chat_id, message.message_id, message.text or message.caption or '')
        if idea:
            log.info('idea %s edited', idea.id)
            await message.reply_text(replies.updated(idea))

    async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, 'Поки зберігаю лише текст. Голосове можна надиктувати мікрофоном на клавіатурі.')

    app.add_handler(CommandHandler(['start', 'help'], on_start, filters=only_owner))
    app.add_handler(CommandHandler('last', on_last, filters=only_owner))
    app.add_handler(CommandHandler('find', on_find, filters=only_owner))
    for command in replies.STATUS_COMMANDS:
        app.add_handler(CommandHandler(command, status_handler(command), filters=only_owner))
    app.add_handler(MessageHandler(
        only_owner & filters.UpdateType.MESSAGE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_idea))
    app.add_handler(MessageHandler(
        only_owner & filters.UpdateType.EDITED_MESSAGE & (filters.TEXT | filters.CAPTION), on_edit))
    app.add_handler(MessageHandler(only_owner & filters.UpdateType.MESSAGE & ~filters.COMMAND, on_other))

    async def post_init(application: Application) -> None:
        await application.bot.set_my_commands([
            BotCommand('last', 'Останні ідеї'),
            BotCommand('find', 'Знайти ідею'),
            BotCommand('work', 'Ідея в роботі'),
            BotCommand('done', 'Ідею зроблено'),
            BotCommand('later', 'Відкласти ідею'),
            BotCommand('help', 'Як користуватися'),
        ])

    app.post_init = post_init
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)  # its lines would carry the bot token
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('TELEGRAM_BOT_TOKEN is not set')
    store = Store(os.environ.get('DB_PATH', '/data/ideas.db'))
    build(token, store, owner_chats()).run_polling(allowed_updates=['message', 'edited_message'])


if __name__ == '__main__':
    main()
