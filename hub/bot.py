"""The Telegram bot: the owner writes an idea, the bot keeps it.

It talks only to the chats listed in OWNER_CHAT_IDS and stays silent to everyone else, so a
stranger who finds the bot learns nothing. It asks Telegram for updates itself (long polling),
so the server needs no open port.

Settings (environment): TELEGRAM_BOT_TOKEN, OWNER_CHAT_IDS (comma-separated), DB_PATH.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone

import httpx
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from . import posts as P
from . import publishing, replies, report
from .feed import Feed
from .posts import Posts
from .store import Store

log = logging.getLogger('hub.bot')


def owner_chats() -> set[int]:
    raw = os.environ.get('OWNER_CHAT_IDS', '')
    chats = {int(part) for part in raw.replace(' ', '').split(',') if part.lstrip('-').isdigit()}
    if not chats:
        raise SystemExit('OWNER_CHAT_IDS is empty: the bot would answer nobody')
    return chats


def keyboard(rows) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


def command_rest(text: str, words: int = 1) -> list[str]:
    """The parts of «/command a b rest of the text», keeping the line breaks of the rest."""
    return (text or '').split(maxsplit=words)[1:]


def build(token: str, store: Store, owners: set[int], feed: Feed | None = None,
          posts: Posts | None = None) -> Application:
    feed = feed or Feed(store.path)
    posts = posts or Posts(store.path)
    only_owner = filters.Chat(chat_id=list(owners))
    # commands only from new messages: an edited «/post …» updates its draft instead of making a new one
    owner_new = only_owner & filters.UpdateType.MESSAGE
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
        post = posts.by_message(message.chat_id, message.message_id)
        if post:
            rest = command_rest(message.text or '')
            try:
                post = posts.edit(post.id, text=rest[0] if rest else '')
            except ValueError as error:
                await message.reply_text(str(error))
                return
            await show_card(context, post, 'main')
            await message.reply_text(f'Допис №{post.id} оновлено')
            return
        idea = store.replace_from_telegram(message.chat_id, message.message_id, message.text or message.caption or '')
        if idea:
            log.info('idea %s edited', idea.id)
            await message.reply_text(replies.updated(idea))

    def simple(answer):
        async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            await reply(update, answer(feed, ' '.join(context.args)))
        return handle

    async def on_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from .worker import USER_AGENT, fetcher
        import httpx
        await reply(update, 'Перевіряю джерела, це до хвилини…')

        def build_report() -> str:
            from .feed import check
            with httpx.Client(timeout=30, follow_redirects=True, headers={'User-Agent': USER_AGENT}) as client:
                _, failed = check(feed, fetcher(client))
            news = feed.unreported()
            text = report.morning(store, news, failed, today=datetime.now(timezone.utc))
            feed.mark_reported([n.id for n in news])
            return text

        text = await asyncio.to_thread(build_report)
        for part in report.split(text):
            await reply(update, part)


    # ---------- posts ----------

    async def send_new_card(update: Update, post) -> None:
        now = publishing.utc_now()
        sent = await update.effective_message.reply_text(
            publishing.card_text(post, posts), disable_web_page_preview=True,
            reply_markup=keyboard(publishing.buttons(post, now_utc=now)))
        posts.set_card(post.id, sent.chat_id, sent.message_id)

    async def show_card(context, post, view: str) -> None:
        """Redraw the card where it already is; a post without a card gets none here."""
        if not (post.card_chat and post.card_message):
            return
        try:
            await context.bot.edit_message_text(
                publishing.card_text(post, posts, view), chat_id=post.card_chat, message_id=post.card_message,
                disable_web_page_preview=True, reply_markup=keyboard(publishing.buttons(post, view, now_utc=publishing.utc_now())))
        except BadRequest as error:
            if 'not modified' not in str(error).lower():
                raise
        posts.card_shown(post.id)

    async def on_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        rest = command_rest(message.text)
        if not rest:
            await reply(update, 'Напишіть текст допису після /post (можна з нового рядка), або /post 12 — '
                                'допис із тексту ідеї №12. Я покажу чернетку з кнопками, без вас нічого не вийде.')
            return
        idea_id = None
        text = rest[0]
        if text.strip().lstrip('№#').isdigit():
            idea = store.get(int(text.strip().lstrip('№#')))
            if idea is None:
                await reply(update, f'Ідеї №{text.strip()} немає.')
                return
            idea_id, text = idea.id, idea.text
        try:
            post = posts.create(text, source='telegram', idea_id=idea_id,
                                tg_chat=message.chat_id, tg_message=None if idea_id else message.message_id)
        except ValueError as error:
            await reply(update, str(error))
            return
        log.info('post %s drafted', post.id)
        await send_new_card(update, post)

    async def on_posts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        everything = ' '.join(context.args).strip() == 'всі'
        found = posts.list(None if everything else (P.DRAFT, P.SCHEDULED, P.FAILED), limit=15)
        if not found:
            await reply(update, 'Чернеток і запланованих дописів немає. Новий: /post текст. Усі: /posts всі')
            return
        lines = []
        for p in found:
            state = f'на {replies.when(p.scheduled_at)}' if p.status == P.SCHEDULED else p.status
            short = ' '.join(p.text.split())
            lines.append(f'№{p.id} · {state}\n{short[:100]}' + ('…' if len(short) > 100 else ''))
        await reply(update, '\n\n'.join(lines) + '\n\nПоказати картку: /card 5')

    def number_and_rest(text: str):
        parts = command_rest(text, 2)
        if not parts or not parts[0].lstrip('№#').isdigit():
            return None, ''
        return int(parts[0].lstrip('№#')), parts[1] if len(parts) > 1 else ''

    async def on_card(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, _ = number_and_rest(update.message.text)
        post = posts.get(post_id) if post_id else None
        if post is None:
            await reply(update, 'Напишіть номер допису, наприклад: /card 5. Список: /posts')
            return
        await send_new_card(update, post)

    async def on_edit_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, text = number_and_rest(update.message.text)
        if not post_id or not text.strip():
            await reply(update, 'Так: /edit 5 новий текст допису')
            return
        try:
            post = posts.edit(post_id, text=text)
        except (ValueError, KeyError) as error:
            await reply(update, str(error).strip("'"))
            return
        await show_card(context, post, 'main')
        await send_new_card(update, post)

    async def on_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, text = number_and_rest(update.message.text)
        if not post_id or not text.strip():
            await reply(update, 'Так: /plan 5 29.11 10:00 (або «завтра 9:00», «18:30»), час київський')
            return
        try:
            post = posts.get(post_id)
            if post is None:
                raise KeyError(f'Допису №{post_id} немає')
            if not post.channels:
                raise ValueError('Спершу виберіть, куди публікувати')
            post = posts.schedule(post_id, publishing.parse_when(text, publishing.utc_now()).isoformat())
        except (ValueError, KeyError) as error:
            await reply(update, str(error).strip("'"))
            return
        await show_card(context, post, 'main')
        await reply(update, f'№{post.id} заплановано на {replies.when(post.scheduled_at)}. Скасувати — кнопкою на картці.')

    async def on_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        name = ' '.join(context.args).strip()
        if not name:
            current = posts.telegram_channel()
            await reply(update, (f'Канал для дописів: {current}\n' if current else 'Канал ще не задано.\n')
                        + 'Задати: /channel @назва_каналу (бот має бути там адміністратором)')
            return
        if not name.startswith('@') and not name.lstrip('-').isdigit():
            name = '@' + name.removeprefix('https://t.me/').strip('/')
        try:
            chat = await context.bot.get_chat(name)
            member = await context.bot.get_chat_member(chat.id, context.bot.id)
        except BadRequest as error:
            await reply(update, f'Не бачу каналу {name}: {error.message}. Додайте бота адміністратором і спробуйте ще.')
            return
        target = f'@{chat.username}' if chat.username else str(chat.id)
        can_post = member.status == 'creator' or (member.status == 'administrator' and getattr(member, 'can_post_messages', False))
        if not can_post:
            await reply(update, f'Бот у {target} ще не може публікувати. Канал → Адміністратори → бот → '
                                'увімкніть «Публікація повідомлень», тоді /channel ще раз.')
            return
        posts.set_setting('telegram_channel', target)
        await reply(update, f'Готово: дописи йтимуть у {target} ({chat.title}). Публікую тільки після вашої кнопки.')

    async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if update.effective_chat is None or update.effective_chat.id not in owners:
            await query.answer()
            return
        post, view, notice, publish_now = publishing.act(posts, query.data or '', now_utc=publishing.utc_now())
        if publish_now and post is not None:
            await query.answer('Публікую…')

            def go():
                with httpx.Client(timeout=30) as client:
                    return publishing.publish(posts, post.id, client, token)

            post = await asyncio.to_thread(go)
            log.info('post %s: %s', post.id, post.status)
            notice = ''
        else:
            await query.answer(notice[:190] if notice else None)
        if post is None:
            return
        if not (post.card_chat == query.message.chat_id and post.card_message == query.message.message_id):
            posts.set_card(post.id, query.message.chat_id, query.message.message_id)
            post = posts.get(post.id)
        await show_card(context, post, view)
        if publish_now and post.status == P.PUBLISHED:
            await context.bot.send_message(query.message.chat_id, f'Опубліковано №{post.id}:\n' + '\n'.join(post.links),
                                           disable_web_page_preview=True)

    async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, 'Поки зберігаю лише текст. Голосове можна надиктувати мікрофоном на клавіатурі.')

    app.add_handler(CommandHandler(['start', 'help'], on_start, filters=owner_new))
    app.add_handler(CommandHandler('last', on_last, filters=owner_new))
    app.add_handler(CommandHandler('find', on_find, filters=owner_new))
    for command in replies.STATUS_COMMANDS:
        app.add_handler(CommandHandler(command, status_handler(command), filters=owner_new))
    for command, answer in {'sources': lambda f, a: replies.sources(f), 'addsource': replies.add_source,
                            'delsource': replies.disable_source, 'news': replies.news,
                            'addword': replies.add_word, 'delword': replies.remove_word}.items():
        app.add_handler(CommandHandler(command, simple(answer), filters=owner_new))
    app.add_handler(CommandHandler('report', on_report, filters=owner_new))
    for command, handler in {'post': on_post, 'posts': on_posts, 'card': on_card, 'edit': on_edit_post,
                             'plan': on_plan, 'channel': on_channel}.items():
        app.add_handler(CommandHandler(command, handler, filters=owner_new))
    app.add_handler(CallbackQueryHandler(on_button, pattern=r'^p\d+:'))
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
            BotCommand('post', 'Новий допис (чернетка)'),
            BotCommand('posts', 'Чернетки й заплановане'),
            BotCommand('news', 'Нове в джерелах'),
            BotCommand('report', 'Ранковий звіт зараз'),
            BotCommand('sources', 'Джерела й ключові слова'),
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
    build(token, store, owner_chats()).run_polling(allowed_updates=['message', 'edited_message', 'callback_query'])


if __name__ == '__main__':
    main()
