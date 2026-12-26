import math

from sqlalchemy import func, select
from telegram import (
    ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update,
)
from telegram.ext import ContextTypes

from db import (
    ChatRegistry, ChatTopic, Game, Question, Quiz, session_scope,
)
from utils import ensure_user, is_chat_admin_or_bot_admin

PAGE_SIZE = 8


async def upsert_chat(chat_id: int, chat_type: str, title: str | None,
                      active: bool = True) -> None:
    async with session_scope() as s:
        row = await s.scalar(select(ChatRegistry).where(ChatRegistry.chat_id == chat_id))
        if row is None:
            s.add(ChatRegistry(
                chat_id=chat_id, chat_type=chat_type, title=title, is_active=active
            ))
        else:
            row.chat_type = chat_type
            row.title = title
            row.is_active = active
            row.updated_at = func.now()


async def upsert_topic(chat_id: int, thread_id: int | None,
                       name: str | None = None) -> None:
    if thread_id is None:
        return
    async with session_scope() as s:
        row = await s.scalar(
            select(ChatTopic).where(
                ChatTopic.chat_id == chat_id,
                ChatTopic.thread_id == thread_id,
            )
        )
        if row is None:
            s.add(ChatTopic(chat_id=chat_id, thread_id=thread_id, name=name))
        else:
            if name:
                row.name = name
            row.last_seen_at = func.now()


async def has_active_game(chat_id: int) -> bool:
    async with session_scope() as s:
        cnt = await s.scalar(
            select(func.count(Game.id)).where(
                Game.chat_id == chat_id, Game.status == "active"
            )
        )
        return bool(cnt)


async def on_forum_topic_created(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    ftc = getattr(msg, "forum_topic_created", None)
    if not ftc:
        return
    thread_id = getattr(msg, "message_thread_id", None)
    if thread_id is None:
        return
    await upsert_topic(chat.id, thread_id, name=ftc.name)
    print(f"[topic] created chat={chat.id} thread={thread_id} name={ftc.name}", flush=True)


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cm = update.my_chat_member
    if cm is None:
        return

    chat = cm.chat
    status = cm.new_chat_member.status

    if status in (ChatMember.MEMBER, ChatMember.ADMINISTRATOR):
        await upsert_chat(chat.id, chat.type, chat.title, active=True)
        print(f"[chat] bot added/active in {chat.id} ({chat.title})", flush=True)
    elif status in (ChatMember.LEFT, ChatMember.KICKED):
        await upsert_chat(chat.id, chat.type, chat.title, active=False)

        async with session_scope() as s:
            await s.execute(
                Game.__table__.update()
                .where(Game.chat_id == chat.id, Game.status == "active")
                .values(status="cancelled", finished_at=func.now())
            )

        active_games = context.bot_data.get("active_games")
        if active_games and chat.id in active_games:
            g = active_games.pop(chat.id)
            g.finished = True
            if g.timer_task and not g.timer_task.done():
                g.timer_task.cancel()

        print(f"[chat] bot left {chat.id} ({chat.title})", flush=True)


async def track_topic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return
    msg = update.effective_message
    if not msg:
        return
    thread_id = getattr(msg, "message_thread_id", None)
    await upsert_topic(chat.id, thread_id)


async def _list_quizzes() -> list[tuple[Quiz, int]]:
    async with session_scope() as s:
        stmt = (
            select(Quiz, func.count(Question.id))
            .outerjoin(Question)
            .group_by(Quiz.id)
            .order_by(Quiz.id)
        )
        rows = (await s.execute(stmt)).all()
        return [(r[0], r[1]) for r in rows]


def _list_kb(quizzes: list[tuple[Quiz, int]], page: int) -> InlineKeyboardMarkup:
    total = len(quizzes)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = quizzes[start:start + PAGE_SIZE]

    rows = []
    for quiz, cnt in chunk:
        rows.append([InlineKeyboardButton(
            f"{quiz.title} ({cnt} вопр.)"[:64],
            callback_data=f"gq:pick:{quiz.id}:{page}",
        )])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"gq:list:{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="gq:noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Вперёд ➡️", callback_data=f"gq:list:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([InlineKeyboardButton("❌ Закрыть", callback_data="gq:close")])
    return InlineKeyboardMarkup(rows)


async def cmd_quizzes_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    chat = update.effective_chat
    msg = update.effective_message

    if chat.type == "private":
        await msg.reply_text(
            "Запуск викторин выполняется в группе.\n"
            "Добавьте бота в группу и отправьте там /викторины."
        )
        return

    await upsert_chat(chat.id, chat.type, chat.title, active=True)
    thread_id = getattr(msg, "message_thread_id", None)
    await upsert_topic(chat.id, thread_id)

    if not await is_chat_admin_or_bot_admin(update):
        await msg.reply_text("Запускать викторины могут только администраторы группы.")
        return

    active_games = context.bot_data.get("active_games") or {}
    if await has_active_game(chat.id) or (chat.id in active_games and not active_games[chat.id].finished):
        await msg.reply_text("Викторина уже идёт.")
        return

    quizzes = await _list_quizzes()
    if not quizzes:
        await msg.reply_text("Викторин пока нет. Создайте их в личных сообщениях с ботом.")
        return

    await msg.reply_text(
        "Тапни, чтобы выбрать нужную викторину из списка:",
        reply_markup=_list_kb(quizzes, 0),
    )


async def on_gq_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    chat = update.effective_chat
    msg = q.message

    parts = q.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "noop":
        await q.answer()
        return

    if action == "close":
        await q.answer()
        try:
            await msg.delete()
        except Exception:
            pass
        return

    if action == "list":
        page = int(parts[2]) if len(parts) > 2 else 0
        if not await is_chat_admin_or_bot_admin(update):
            await q.answer("Только администратор группы", show_alert=True)
            return
        quizzes = await _list_quizzes()
        await q.answer()
        try:
            await msg.edit_text(
                "Тапни, чтобы выбрать нужную викторину из списка:",
                reply_markup=_list_kb(quizzes, page),
            )
        except Exception:
            pass
        return

    if action == "pick":
        quiz_id = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0

        if not await is_chat_admin_or_bot_admin(update):
            await q.answer("Только администратор группы", show_alert=True)
            return

        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
            cnt = await s.scalar(
                select(func.count(Question.id)).where(Question.quiz_id == quiz_id)
            )

        if not quiz:
            await q.answer("Викторина не найдена", show_alert=True)
            return

        await q.answer()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("▶️ Начать", callback_data=f"gq:start:{quiz_id}:{page}")],
            [InlineKeyboardButton("⬅️ К списку", callback_data=f"gq:list:{page}")],
            [InlineKeyboardButton("❌ Отмена", callback_data="gq:close")],
        ])
        try:
            await msg.edit_text(
                f"Начать «{quiz.title}»?\nВопросов: {cnt}",
                reply_markup=kb,
            )
        except Exception:
            pass
        return

    if action == "start":
        quiz_id = int(parts[2])

        if not await is_chat_admin_or_bot_admin(update):
            await q.answer("Только администратор группы", show_alert=True)
            return

        active_games = context.bot_data.get("active_games") or {}
        if await has_active_game(chat.id) or (chat.id in active_games and not active_games[chat.id].finished):
            await q.answer("Викторина уже идёт", show_alert=True)
            return

        await q.answer()
        thread_id = getattr(msg, "message_thread_id", None)
        await upsert_topic(chat.id, thread_id)
        try:
            await msg.delete()
        except Exception:
            pass

        from game import start_quiz_game
        try:
            ok, err = await start_quiz_game(
                context, quiz_id, chat.id, thread_id, update.effective_user.id
            )
            if not ok:
                await context.bot.send_message(
                    chat_id=chat.id,
                    message_thread_id=thread_id,
                    text=err,
                )
        except Exception as e:
            print(f"[groups] start_quiz_game error: {e!r}", flush=True)
            await context.bot.send_message(
                chat_id=chat.id,
                message_thread_id=thread_id,
                text="Не удалось запустить викторину. Попробуйте ещё раз.",
            )
        return

    await q.answer()
