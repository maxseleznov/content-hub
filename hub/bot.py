"""The Telegram bot: the owner writes an idea, the bot keeps it; buttons do the rest.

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
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from . import posts as P
from . import menu, publishing, replies, report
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


def panel() -> ReplyKeyboardMarkup:
    """The buttons that stay under the input field."""
    return ReplyKeyboardMarkup([[KeyboardButton(t) for t in row] for row in menu.PANEL], resize_keyboard=True,
                               is_persistent=True, input_field_placeholder='Ідея або текст…')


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

    async def reply(update: Update, text: str, rows=None) -> None:
        for part in report.split(text):
            await update.effective_message.reply_text(part, disable_web_page_preview=True, reply_markup=keyboard(rows))
            rows = None  # buttons go with the first part only

    async def ask(update: Update, kind: str, ref: int | None = None) -> None:
        posts.wait_for(update.effective_chat.id, kind, ref)
        await reply(update, menu.ASK[kind].format(id=ref), menu.CANCEL)

    # ---------- ideas ----------

    async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        posts.stop_waiting(update.effective_chat.id)
        await update.effective_message.reply_text(menu.WELCOME, reply_markup=panel())
        await reply(update, replies.HELP)

    async def show_ideas(update: Update, ideas, empty: str) -> None:
        await reply(update, replies.listing(ideas, empty), menu.numbers('i', [i.id for i in ideas]))

    async def on_last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        arg = ' '.join(context.args)
        limit = int(arg) if arg.strip().isdigit() else 10
        await show_ideas(update, store.recent(max(1, min(limit, 30))), 'Ідей ще немає. Напишіть першу.')

    async def find_ideas(update: Update, query: str) -> None:
        if not query.strip():
            await ask(update, 'find')
            return
        await show_ideas(update, store.search(query, limit=10), f'За «{query.strip()}» нічого не знайшов.')

    async def on_find(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await find_ideas(update, ' '.join(context.args))

    def status_handler(command: str):
        async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            await reply(update, replies.set_status(store, command, ' '.join(context.args)))
        return handle

    async def answer_waiting(update: Update, context, text: str) -> bool:
        """The message answers what a button asked for. False when nothing was asked."""
        chat = update.effective_chat.id
        waiting = posts.waiting(chat)
        if not waiting:
            return False
        kind, ref = waiting
        message = update.effective_message
        origin = getattr(message, 'forward_origin', None)
        if kind == 'channel' and origin is not None and getattr(origin, 'chat', None) is not None:
            text = f'@{origin.chat.username}' if origin.chat.username else str(origin.chat.id)
        if not text.strip():
            await reply(update, 'Чекаю на текст. Або натисніть «Скасувати».', menu.CANCEL)
            return True
        try:
            if kind == 'post':
                post = posts.create(text, source='telegram', tg_chat=chat, tg_message=message.message_id)
                posts.stop_waiting(chat)
                await send_new_card(update, post)
            elif kind == 'edit':
                post = posts.edit(ref, text=text)
                posts.stop_waiting(chat)
                await send_new_card(update, post, notice='Текст оновлено. Ось як він вийде:')
            elif kind == 'plan':
                post = posts.schedule(ref, publishing.parse_when(text, publishing.utc_now()).isoformat())
                posts.stop_waiting(chat)
                await send_new_card(update, post)
            elif kind == 'find':
                posts.stop_waiting(chat)
                await find_ideas(update, text)
            elif kind == 'channel':
                if await set_channel(update, context, text.strip()):
                    posts.stop_waiting(chat)
            elif kind == 'addsource':
                posts.stop_waiting(chat)
                await reply(update, replies.add_source(feed, text))
            elif kind == 'addword':
                posts.stop_waiting(chat)
                await reply(update, replies.add_word(feed, text))
            else:
                posts.stop_waiting(chat)
                return False
        except (ValueError, KeyError) as error:
            await reply(update, str(error).strip("'") + '\nСпробуйте ще раз або натисніть «Скасувати».', menu.CANCEL)
        return True

    async def on_idea(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        text = message.text or message.caption or ''
        if await answer_waiting(update, context, text):
            return
        if not text.strip():
            await reply(update, 'Поки зберігаю лише текст. Напишіть ідею словами або додайте підпис.')
            return
        idea = store.add(text, source='telegram', tg_chat=message.chat_id, tg_message=message.message_id)
        log.info('idea %s saved', idea.id)
        await reply(update, replies.saved(idea), menu.saved_buttons(idea))

    async def on_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.edited_message
        post = posts.by_message(message.chat_id, message.message_id)
        if post:
            text = message.text or message.caption or ''
            if text.startswith('/'):
                rest = command_rest(text)
                text = rest[0] if rest else ''
            try:
                post = posts.edit(post.id, text=text)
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

    async def on_idea_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if update.effective_chat is None or update.effective_chat.id not in owners:
            await query.answer()
            return
        number, _, action = (query.data or '')[1:].partition(':')
        idea = store.get(int(number)) if number.isdigit() else None
        if idea is None:
            await query.answer('Такої ідеї немає')
            return
        if action == 'post':
            await query.answer()
            try:
                post = posts.create(idea.text, source='telegram', idea_id=idea.id)
            except ValueError as error:
                await reply(update, str(error))
                return
            await send_new_card(update, post, notice='Чернетка з тексту ідеї. «Правити» — змінити текст.')
            return
        if action in replies.STATUS_COMMANDS:
            idea = store.update(idea.id, status=replies.STATUS_COMMANDS[action])
            await query.answer(f'№{idea.id}: {idea.status}')
            if query.message and query.message.text and query.message.text.startswith('Ідея №'):
                await edit_in_place(query, menu.idea_card(idea), menu.idea_buttons(idea))
                return
        else:
            await query.answer()
        await reply(update, menu.idea_card(idea), menu.idea_buttons(idea))

    # ---------- sources, settings ----------

    def simple(answer):
        async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            await reply(update, answer(feed, ' '.join(context.args)))
        return handle

    async def run_report(update: Update) -> None:
        from .feed import check
        from .worker import USER_AGENT, fetcher
        await reply(update, 'Перевіряю джерела, це до хвилини…')

        def build_report() -> str:
            with httpx.Client(timeout=30, follow_redirects=True, headers={'User-Agent': USER_AGENT}) as client:
                _, failed = check(feed, fetcher(client))
            news = feed.unreported()
            text = report.morning(store, news, failed, today=datetime.now(timezone.utc))
            feed.mark_reported([n.id for n in news])
            return text

        await reply(update, await asyncio.to_thread(build_report))

    async def on_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await run_report(update)

    async def set_channel(update: Update, context, name: str) -> bool:
        if not name.startswith('@') and not name.lstrip('-').isdigit():
            name = '@' + name.removeprefix('https://').removeprefix('t.me/').strip('/')
        try:
            chat = await context.bot.get_chat(name)
            member = await context.bot.get_chat_member(chat.id, context.bot.id)
        except BadRequest as error:
            await reply(update, f'Не бачу каналу {name}: {error.message}. Додайте бота адміністратором і спробуйте ще.',
                        menu.CANCEL)
            return False
        target = f'@{chat.username}' if chat.username else str(chat.id)
        can_post = member.status == 'creator' or (member.status == 'administrator' and getattr(member, 'can_post_messages', False))
        if not can_post:
            await reply(update, f'Бот у {target} ще не може публікувати. Канал → Адміністратори → бот → '
                                'увімкніть «Публікація повідомлень», тоді надішліть назву каналу ще раз.', menu.CANCEL)
            return False
        posts.set_setting('telegram_channel', target)
        await reply(update, f'Готово: дописи йтимуть у {target} ({chat.title}). Публікую тільки після вашої кнопки.')
        return True

    async def on_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        name = ' '.join(context.args).strip()
        if name:
            await set_channel(update, context, name)
        else:
            await ask(update, 'channel')

    async def on_menu_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if update.effective_chat is None or update.effective_chat.id not in owners:
            await query.answer()
            return
        chat = update.effective_chat.id
        action = (query.data or '')[2:]
        await query.answer()
        if action == 'cancel':
            posts.stop_waiting(chat)
            await edit_in_place(query, 'Добре, скасовано.', None)
        elif action in ('channel', 'addsource', 'addword'):
            await ask(update, action)
        elif action == 'sources':
            await reply(update, *menu.sources(feed))
        elif action in ('words',):
            await reply(update, *menu.words(feed))
        elif action.startswith(('off', 'on')) and action.lstrip('ofn').isdigit():
            try:
                feed.set_active(int(action.lstrip('ofn')), action.startswith('on'))
            except KeyError:
                pass
            await edit_in_place(query, *menu.sources(feed))
        elif action.startswith('dw:'):
            feed.remove_keyword(action[3:])
            await edit_in_place(query, *menu.words(feed))

    # ---------- posts ----------

    async def send_new_card(update: Update, post, notice: str = '') -> None:
        now = publishing.utc_now()
        if notice:
            await update.effective_message.reply_text(notice)
        sent = await update.effective_message.reply_text(
            publishing.card_text(post, posts), disable_web_page_preview=True,
            reply_markup=keyboard(publishing.buttons(post, now_utc=now)))
        posts.set_card(post.id, sent.chat_id, sent.message_id)

    async def edit_in_place(query, text: str, rows) -> None:
        try:
            await query.edit_message_text(text, disable_web_page_preview=True, reply_markup=keyboard(rows))
        except BadRequest as error:
            if 'not modified' not in str(error).lower():
                raise

    async def show_card(context, post, view: str) -> None:
        """Redraw the card where it already is; a post without a card gets none here."""
        if not (post.card_chat and post.card_message):
            return
        try:
            await context.bot.edit_message_text(
                publishing.card_text(post, posts, view), chat_id=post.card_chat, message_id=post.card_message,
                disable_web_page_preview=True,
                reply_markup=keyboard(publishing.buttons(post, view, now_utc=publishing.utc_now())))
        except BadRequest as error:
            if 'not modified' not in str(error).lower():
                raise
        posts.card_shown(post.id)

    async def on_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        rest = command_rest(message.text)
        if not rest:
            await ask(update, 'post')
            return
        text = rest[0]
        if text.strip().lstrip('№#').isdigit():
            idea = store.get(int(text.strip().lstrip('№#')))
            if idea is None:
                await reply(update, f'Ідеї №{text.strip()} немає.')
                return
            post = posts.create(idea.text, source='telegram', idea_id=idea.id)
        else:
            try:
                post = posts.create(text, source='telegram', tg_chat=message.chat_id, tg_message=message.message_id)
            except ValueError as error:
                await reply(update, str(error))
                return
        log.info('post %s drafted', post.id)
        await send_new_card(update, post)

    async def list_posts(update: Update, everything: bool = False) -> None:
        found = posts.list(None if everything else (P.DRAFT, P.SCHEDULED, P.FAILED), limit=15)
        if not found:
            await reply(update, f'Чернеток і запланованих дописів немає. Новий — кнопка «{menu.NEW_POST}».',
                        None if everything else [[('Показати опубліковані', 'm:allposts')]])
            return
        lines = []
        for p in found:
            state = f'на {replies.when(p.scheduled_at)}' if p.status == P.SCHEDULED else p.status
            short = ' '.join(p.text.split())
            lines.append(f'№{p.id} · {state}\n{short[:100]}' + ('…' if len(short) > 100 else ''))
        rows = menu.numbers('c', [p.id for p in found])
        if not everything:
            rows.append([('Показати й опубліковані', 'm:allposts')])
        await reply(update, '\n\n'.join(lines) + '\n\nНатисніть номер, щоб відкрити картку.', rows)

    async def on_posts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await list_posts(update, ' '.join(context.args).strip() == 'всі')

    def number_and_rest(text: str):
        parts = command_rest(text, 2)
        if not parts or not parts[0].lstrip('№#').isdigit():
            return None, ''
        return int(parts[0].lstrip('№#')), parts[1] if len(parts) > 1 else ''

    async def on_card(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, _ = number_and_rest(update.message.text)
        post = posts.get(post_id) if post_id else None
        if post is None:
            await reply(update, 'Напишіть номер допису, наприклад: /card 5')
            return
        await send_new_card(update, post)

    async def on_edit_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, text = number_and_rest(update.message.text)
        if not post_id:
            await reply(update, 'Так: /edit 5 новий текст допису')
            return
        if not text.strip():
            await ask(update, 'edit', post_id)
            return
        try:
            post = posts.edit(post_id, text=text)
        except (ValueError, KeyError) as error:
            await reply(update, str(error).strip("'"))
            return
        await send_new_card(update, post, notice='Текст оновлено. Ось як він вийде:')

    async def on_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post_id, text = number_and_rest(update.message.text)
        if not post_id:
            await reply(update, 'Так: /plan 5 29.11 10:00 (або «завтра 9:00», «18:30»), час київський')
            return
        if not text.strip():
            await ask(update, 'plan', post_id)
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
        else:
            await query.answer(notice[:190] if notice else None)
        if post is None:
            return
        if not (post.card_chat == query.message.chat_id and post.card_message == query.message.message_id):
            posts.set_card(post.id, query.message.chat_id, query.message.message_id)
            post = posts.get(post.id)
        if view == 'edit':
            await ask(update, 'edit', post.id)
            return
        if view == 'other':
            await show_card(context, post, 'main')
            await ask(update, 'plan', post.id)
            return
        await show_card(context, post, view)
        if publish_now and post.status == P.PUBLISHED:
            await context.bot.send_message(query.message.chat_id, f'Опубліковано №{post.id}:\n' + '\n'.join(post.links),
                                           disable_web_page_preview=True)

    async def on_open_card(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if update.effective_chat is None or update.effective_chat.id not in owners:
            await query.answer()
            return
        number = (query.data or '')[1:].partition(':')[0]
        post = posts.get(int(number)) if number.isdigit() else None
        await query.answer(None if post else 'Такого допису немає')
        if post:
            await send_new_card(update, post)

    # ---------- the panel under the input field ----------

    async def on_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat.id
        posts.stop_waiting(chat)
        pressed = update.message.text
        if pressed == menu.NEW_POST:
            await ask(update, 'post')
        elif pressed == menu.MY_POSTS:
            await list_posts(update)
        elif pressed == menu.IDEAS:
            await show_ideas(update, store.recent(10), 'Ідей ще немає. Напишіть першу.')
        elif pressed == menu.FIND:
            await ask(update, 'find')
        elif pressed == menu.NEWS:
            await reply(update, replies.news(feed))
        elif pressed == menu.REPORT:
            await run_report(update)
        elif pressed == menu.SETTINGS:
            await reply(update, *menu.settings(posts.telegram_channel(), feed))

    async def on_all_posts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        if update.effective_chat is not None and update.effective_chat.id in owners:
            await list_posts(update, everything=True)

    async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await answer_waiting(update, context, update.effective_message.caption or ''):
            return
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
    app.add_handler(CallbackQueryHandler(on_open_card, pattern=r'^c\d+:open$'))
    app.add_handler(CallbackQueryHandler(on_idea_button, pattern=r'^i\d+:'))
    app.add_handler(CallbackQueryHandler(on_all_posts, pattern=r'^m:allposts$'))
    app.add_handler(CallbackQueryHandler(on_menu_button, pattern=r'^m:'))
    app.add_handler(MessageHandler(owner_new & filters.Text(menu.PANEL_TEXTS), on_panel))
    app.add_handler(MessageHandler(
        only_owner & filters.UpdateType.MESSAGE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_idea))
    app.add_handler(MessageHandler(
        only_owner & filters.UpdateType.EDITED_MESSAGE & (filters.TEXT | filters.CAPTION), on_edit))
    app.add_handler(MessageHandler(only_owner & filters.UpdateType.MESSAGE & ~filters.COMMAND, on_other))

    async def post_init(application: Application) -> None:
        await application.bot.set_my_commands([
            BotCommand('start', 'Показати кнопки'),
            BotCommand('post', 'Новий допис'),
            BotCommand('posts', 'Мої дописи'),
            BotCommand('last', 'Останні ідеї'),
            BotCommand('find', 'Знайти ідею'),
            BotCommand('news', 'Нове в джерелах'),
            BotCommand('report', 'Ранковий звіт зараз'),
            BotCommand('help', 'Як користуватися'),
        ])
        # a new panel reaches the owner by itself, once, without him pressing /start
        if posts.setting('panel_version') != menu.PANEL_VERSION:
            for chat in owners:
                try:
                    await application.bot.send_message(chat, menu.WELCOME, reply_markup=panel())
                except Exception:
                    log.warning('could not send the panel to %s', chat)
            posts.set_setting('panel_version', menu.PANEL_VERSION)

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
