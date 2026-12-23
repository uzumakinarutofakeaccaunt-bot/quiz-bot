import asyncio
import time
from dataclasses import dataclass, field

from sqlalchemy import func, select, text
from telegram import (
    ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Poll, Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    PollAnswerHandler,
)

from db import (
    ChatTopic, Game, GamePlayer, Question, Quiz, User,
    is_admin, session_scope,
)


# ---------- Состояние игры ----------

@dataclass
class PlayerState:
    tg_id: int
    display_name: str
    score: int = 0
    total_time_ms: int = 0


@dataclass
class GameState:
    chat_id: int
    quiz_id: int
    quiz_title: str
    questions: list[dict]
    time_per_question: int
    started_by: int
    thread_id: int | None = None
    current_idx: int = 0
    message_id: int | None = None
    poll_id: str | None = None
    question_started_at: float = 0.0
    answered: set[int] = field(default_factory=set)
    current_answers: dict[int, tuple[int, int]] = field(default_factory=dict)
    players: dict[int, PlayerState] = field(default_factory=dict)
    timer_task: asyncio.Task | None = None
    revealing: bool = False
    finished: bool = False


# ---------- Проверки прав и ветки ----------

async def _is_chat_admin_or_bot_admin(update: Update) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return False
    if is_admin(user.id):
        return True
    if chat.type == "private":
        return False
    try:
        member = await chat.get_member(user.id)
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        print(f"[chat_admin_check] error: {e}", flush=True)
        return False


async def get_chat_topic(chat_id: int) -> tuple[bool, int | None]:
    async with session_scope() as s:
        row = await s.scalar(select(ChatTopic).where(ChatTopic.chat_id == chat_id))
        if row is None:
            return False, None
        return True, row.thread_id


async def set_chat_topic(chat_id: int, thread_id: int | None, tg_id: int) -> None:
    async with session_scope() as s:
        row = await s.scalar(select(ChatTopic).where(ChatTopic.chat_id == chat_id))
        if row is None:
            s.add(ChatTopic(chat_id=chat_id, thread_id=thread_id, set_by_tg_id=tg_id))
        else:
            row.thread_id = thread_id
            row.set_by_tg_id = tg_id


async def clear_chat_topic(chat_id: int) -> bool:
    async with session_scope() as s:
        row = await s.scalar(select(ChatTopic).where(ChatTopic.chat_id == chat_id))
        if row is None:
            return False
        await s.delete(row)
        return True


# ---------- Запросы к БД ----------

async def ensure_user(tg_user) -> None:
    try:
        async with session_scope() as s:
            user = await s.scalar(select(User).where(User.tg_id == tg_user.id))
            if user is None:
                s.add(User(
                    tg_id=tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                ))
            else:
                user.username = tg_user.username
                user.first_name = tg_user.first_name
    except Exception as e:
        print(f"[ensure_user] error: {e}", flush=True)


async def _list_quizzes():
    async with session_scope() as s:
        stmt = (
            select(Quiz, func.count(Question.id))
            .outerjoin(Question)
            .group_by(Quiz.id)
            .order_by(Quiz.id)
        )
        return (await s.execute(stmt)).all()


async def _load_quiz(quiz_id: int) -> dict | None:
    async with session_scope() as s:
        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            return None
        q_rows = (
            await s.execute(
                select(Question)
                .where(Question.quiz_id == quiz_id)
                .order_by(Question.position, Question.id)
            )
        ).scalars().all()
        return {
            "id": quiz.id,
            "title": quiz.title,
            "time_per_question": quiz.time_per_question,
            "questions": [
                {
                    "id": q.id,
                    "text": q.text,
                    "option1": q.option1,
                    "option2": q.option2,
                    "option3": q.option3,
                    "option4": q.option4,
                    "correct": q.correct,
                }
                for q in q_rows
            ],
        }


async def _persist_game(state: GameState, players: list[PlayerState]) -> None:
    try:
        async with session_scope() as s:
            g = Game(
                quiz_id=state.quiz_id,
                chat_id=state.chat_id,
                started_by_tg_id=state.started_by,
                finished_at=func.now(),
            )
            s.add(g)
            await s.flush()
            for p in players:
                s.add(
                    GamePlayer(
                        game_id=g.id,
                        tg_id=p.tg_id,
                        display_name=p.display_name,
                        score=p.score,
                        total_time_ms=p.total_time_ms,
                    )
                )
    except Exception as e:
        print(f"[persist_game] error: {e}", flush=True)


# ---------- Клавиатуры ----------

def _quizzes_kb(quizzes) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            f"{q.title} ({cnt} вопр.)"[:64],
            callback_data=f"quiz_start:{q.id}",
        )]
        for q, cnt in quizzes
    ]
    return InlineKeyboardMarkup(rows)


def _confirm_kb(quiz_id: int, q_count: int, sec: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"▶️ Начать ({q_count} вопр., {sec}с)",
            callback_data=f"quiz_go:{quiz_id}",
        )],
        [InlineKeyboardButton("❌ Отмена", callback_data="quiz_cancel")],
    ])


def _top_quizzes_kb(quizzes) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(q.title[:64], callback_data=f"top:{q.id}")]
        for q, _ in quizzes
    ])


# ---------- /set_topic и /unset_topic ----------

async def cmd_set_topic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat.type == "private":
        await update.message.reply_text("Команда работает только в группах/супергруппах.")
        return
    if not await _is_chat_admin_or_bot_admin(update):
        await update.message.reply_text("Только администратор чата может настроить ветку.")
        return

    thread_id = update.effective_message.message_thread_id
    await set_chat_topic(chat.id, thread_id, update.effective_user.id)

    if thread_id is None:
        await update.message.reply_text(
            "✅ Квизы в этом чате привязаны к текущей ветке (общий чат / General).\n"
            "Если нужна отдельная ветка — зайди в неё и отправь /set_topic ещё раз."
        )
    else:
        await update.message.reply_text(
            f"✅ Квизы в этом чате привязаны к этой ветке (thread_id={thread_id})."
        )


async def cmd_unset_topic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat.type == "private":
        return
    if not await _is_chat_admin_or_bot_admin(update):
        await update.message.reply_text("Только администратор чата.")
        return
    ok = await clear_chat_topic(chat.id)
    await update.message.reply_text(
        "Привязка ветки удалена." if ok else "Привязки для этого чата не было."
    )


# ---------- /quiz ----------

async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    chat = update.effective_chat
    user = update.effective_user

    if chat.type == "private":
        if not is_admin(user.id):
            await update.message.reply_text("В личке запускать квиз может только админ бота.")
            return
    else:
        if not await _is_chat_admin_or_bot_admin(update):
            await update.message.reply_text("Запускать квиз может только администратор чата.")
            return

        current_thread = update.effective_message.message_thread_id
        found, allowed_thread = await get_chat_topic(chat.id)
        if not found:
            await update.message.reply_text(
                "В этом чате ещё не настроена ветка для квизов.\n"
                "Админ чата должен зайти в нужную ветку и отправить /set_topic."
            )
            return
        if current_thread != allowed_thread:
            await update.message.reply_text(
                "Квизы разрешено запускать только в специально отведённой ветке."
            )
            return

    quizzes = await _list_quizzes()
    if not quizzes:
        await update.message.reply_text("Квизов пока нет. Админ должен загрузить Excel.")
        return
    await update.message.reply_text("Выбери квиз:", reply_markup=_quizzes_kb(quizzes))


async def on_quiz_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    chat = update.effective_chat
    user = update.effective_user

    if chat.type == "private":
        if not is_admin(user.id):
            await q.answer("Только админ бота", show_alert=True)
            return
    else:
        if not await _is_chat_admin_or_bot_admin(update):
            await q.answer("Только администратор чата может запускать квиз", show_alert=True)
            return
        current_thread = update.effective_message.message_thread_id
        found, allowed_thread = await get_chat_topic(chat.id)
        if not found or current_thread != allowed_thread:
            await q.answer("Эта ветка не активна для квизов", show_alert=True)
            return

    await q.answer()
    quiz_id = int(q.data.split(":")[1])
    quiz = await _load_quiz(quiz_id)
    if not quiz:
        await q.message.edit_text("Квиз не найден.")
        return
    if not quiz["questions"]:
        await q.message.edit_text("В квизе нет вопросов.")
        return
    await q.message.edit_text(
        f"Квиз «{quiz['title']}»\n"
        f"Вопросов: {len(quiz['questions'])}\n"
        f"Время на вопрос: {quiz['time_per_question']}с\n\nНачать?",
        reply_markup=_confirm_kb(
            quiz["id"], len(quiz["questions"]), quiz["time_per_question"]
        ),
    )


async def on_quiz_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    chat = update.effective_chat
    if chat.type != "private" and not await _is_chat_admin_or_bot_admin(update):
        await q.answer("Только администратор чата", show_alert=True)
        return
    await q.answer()
    await q.message.edit_text("Отменено.")


async def on_quiz_go(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    chat = update.effective_chat
    user = update.effective_user
    chat_id = chat.id

    if chat.type == "private":
        if not is_admin(user.id):
            await q.answer("Только админ бота", show_alert=True)
            return
        thread_id = None
    else:
        if not await _is_chat_admin_or_bot_admin(update):
            await q.answer("Запускать квиз может только администратор чата", show_alert=True)
            return
        current_thread = update.effective_message.message_thread_id
        found, allowed_thread = await get_chat_topic(chat_id)
        if not found:
            await q.answer("Ветка для квизов не настроена. Используйте /set_topic", show_alert=True)
            return
        if current_thread != allowed_thread:
            await q.answer("Квизы разрешены только в отведённой ветке", show_alert=True)
            return
        thread_id = current_thread

    await q.answer()

    existing = context.chat_data.get("game")
    if existing and not existing.finished:
        await q.message.reply_text("В этом чате уже идёт квиз. /stop — остановить.")
        return

    quiz_id = int(q.data.split(":")[1])
    quiz = await _load_quiz(quiz_id)
    if not quiz or not quiz["questions"]:
        await q.message.edit_text("Квиз недоступен.")
        return

    await ensure_user(update.effective_user)

    state = GameState(
        chat_id=chat_id,
        quiz_id=quiz["id"],
        quiz_title=quiz["title"],
        questions=quiz["questions"],
        time_per_question=quiz["time_per_question"],
        started_by=update.effective_user.id,
        thread_id=thread_id,
    )
    context.chat_data["game"] = state

    try:
        await q.message.edit_text(
            f"🎯 Квиз «{quiz['title']}» начался!\n"
            f"Вопросов: {len(quiz['questions'])} · {quiz['time_per_question']}с на вопрос"
        )
    except BadRequest:
        pass

    await asyncio.sleep(1.5)
    await _show_question(context, state)


# ---------- Показ вопроса (нативный Telegram Quiz Poll) ----------

async def _show_question(context: ContextTypes.DEFAULT_TYPE, state: GameState) -> None:
    if state.finished:
        return

    q = state.questions[state.current_idx]
    raw_options = [q["option1"], q["option2"], q["option3"], q["option4"]]
    poll_options = [opt[:100] for opt in raw_options]

    prefix = f"Вопрос {state.current_idx + 1}/{len(state.questions)}: "
    max_q_len = 300 - len(prefix)
    q_text = q["text"]
    if len(q_text) > max_q_len:
        q_text = q_text[: max_q_len - 1] + "…"
    question_text = prefix + q_text

    correct_idx = q["correct"] - 1
    explanation = f"Правильный ответ: {poll_options[correct_idx]}"[:200]

    msg = await context.bot.send_poll(
        chat_id=state.chat_id,
        message_thread_id=state.thread_id,
        question=question_text,
        options=poll_options,
        type=Poll.QUIZ,
        correct_option_id=correct_idx,
        is_anonymous=False,
        open_period=state.time_per_question,
        explanation=explanation,
    )

    state.message_id = msg.message_id
    state.poll_id = msg.poll.id
    state.question_started_at = time.monotonic()
    state.answered = set()
    state.current_answers = {}
    state.revealing = False

    poll_map = context.bot_data.setdefault("poll_map", {})
    poll_map[msg.poll.id] = state

    state.timer_task = asyncio.create_task(_question_timer(context, state))


async def _question_timer(context: ContextTypes.DEFAULT_TYPE, state: GameState) -> None:
    try:
        await asyncio.sleep(state.time_per_question)
    except asyncio.CancelledError:
        return
    if state.finished or state.revealing:
        return
    await _reveal(context, state)


async def _delayed_reveal(
    context: ContextTypes.DEFAULT_TYPE, state: GameState, delay: float = 0.8
) -> None:
    await asyncio.sleep(delay)
    if state.finished or state.revealing:
        return
    await _reveal(context, state)


# ---------- Ответ игрока (PollAnswer) ----------

async def on_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    answer = update.poll_answer
    if not answer or not answer.user or not answer.option_ids:
        return

    poll_map = context.bot_data.get("poll_map") or {}
    state: GameState | None = poll_map.get(answer.poll_id)
    if not state or state.finished or state.revealing:
        return

    tg_id = answer.user.id
    if tg_id in state.answered:
        return

    chosen = answer.option_ids[0] + 1
    time_ms = int((time.monotonic() - state.question_started_at) * 1000)
    state.answered.add(tg_id)
    state.current_answers[tg_id] = (chosen, time_ms)

    if tg_id not in state.players:
        u = answer.user
        name = u.full_name or (f"@{u.username}" if u.username else str(tg_id))
        state.players[tg_id] = PlayerState(tg_id=tg_id, display_name=name)

    await ensure_user(answer.user)

    # В личке (соло) не ждём полный таймер — закрываем вопрос через ~0.8с
    if state.chat_id > 0:
        if state.timer_task and not state.timer_task.done():
            state.timer_task.cancel()
        asyncio.create_task(_delayed_reveal(context, state, delay=0.8))


# ---------- Итог вопроса ----------

async def _reveal(context: ContextTypes.DEFAULT_TYPE, state: GameState) -> None:
    if state.finished or state.revealing:
        return
    state.revealing = True

    poll_map = context.bot_data.get("poll_map")
    if state.poll_id and poll_map:
        poll_map.pop(state.poll_id, None)

    if state.message_id:
        try:
            await context.bot.stop_poll(
                chat_id=state.chat_id,
                message_id=state.message_id,
            )
        except BadRequest:
            pass

    q = state.questions[state.current_idx]
    correct = q["correct"]
    options = [q["option1"], q["option2"], q["option3"], q["option4"]]

    winners = []
    for tg_id, (chosen, ms) in state.current_answers.items():
        if chosen == correct:
            p = state.players[tg_id]
            p.score += 1
            p.total_time_ms += ms
            winners.append((tg_id, ms))

    lines = [
        f"❓ Вопрос {state.current_idx + 1}/{len(state.questions)} — итог",
        f"✅ Правильный ответ: {correct}. {options[correct - 1]}",
        "",
    ]
    if winners:
        winners.sort(key=lambda x: x[1])
        lines.append("🏆 Успели правильно:")
        for tg_id, ms in winners[:10]:
            lines.append(f"• {state.players[tg_id].display_name} — {ms/1000:.1f}с")
    else:
        lines.append("😕 Никто не ответил правильно.")

    await context.bot.send_message(
        chat_id=state.chat_id,
        message_thread_id=state.thread_id,
        text="\n".join(lines),
    )

    await asyncio.sleep(3)
    if state.finished:
        return

    state.current_idx += 1
    state.revealing = False
    if state.current_idx >= len(state.questions):
        await _finish(context, state)
    else:
        await _show_question(context, state)


# ---------- Финал ----------

async def _finish(context: ContextTypes.DEFAULT_TYPE, state: GameState) -> None:
    if state.finished:
        return
    state.finished = True

    poll_map = context.bot_data.get("poll_map")
    if state.poll_id and poll_map:
        poll_map.pop(state.poll_id, None)

    players = sorted(
        state.players.values(),
        key=lambda p: (-p.score, p.total_time_ms, p.tg_id),
    )

    lines = [f"🏁 Квиз «{state.quiz_title}» завершён!", ""]
    if not players:
        lines.append("Никто не набрал очков 😅")
    else:
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        for i, p in enumerate(players[:15], start=1):
            m = medals.get(i, f"{i}.")
            lines.append(
                f"{m} {p.display_name} — {p.score} очк. · {p.total_time_ms/1000:.1f}с"
            )

    await context.bot.send_message(
        chat_id=state.chat_id,
        message_thread_id=state.thread_id,
        text="\n".join(lines),
    )
    await _persist_game(state, players)
    context.chat_data.pop("game", None)


# ---------- /stop и /skip ----------

async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state: GameState | None = context.chat_data.get("game")
    if not state or state.finished:
        await update.message.reply_text("Нет активного квиза.")
        return

    user_id = update.effective_user.id
    if user_id != state.started_by and not is_admin(user_id):
        await update.message.reply_text("Остановить квиз может только запустивший или админ.")
        return

    state.finished = True
    if state.timer_task and not state.timer_task.done():
        state.timer_task.cancel()

    poll_map = context.bot_data.get("poll_map")
    if state.poll_id and poll_map:
        poll_map.pop(state.poll_id, None)

    if state.message_id:
        try:
            await context.bot.stop_poll(
                chat_id=state.chat_id, message_id=state.message_id
            )
        except BadRequest:
            pass

    context.chat_data.pop("game", None)
    await update.message.reply_text("🛑 Квиз остановлен.")


async def cmd_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state: GameState | None = context.chat_data.get("game")
    if not state or state.finished or state.revealing:
        await update.message.reply_text("Нет активного вопроса.")
        return

    user_id = update.effective_user.id
    if user_id != state.started_by and not is_admin(user_id):
        await update.message.reply_text("Пропустить вопрос может только запустивший или админ.")
        return

    if state.timer_task and not state.timer_task.done():
        state.timer_task.cancel()
    await _reveal(context, state)


# ---------- /top ----------

async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        try:
            quiz_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Использование: /top <quiz_id>")
            return
        await _show_top(update.message, quiz_id, edit=False)
        return

    quizzes = await _list_quizzes()
    if not quizzes:
        await update.message.reply_text("Квизов нет.")
        return
    await update.message.reply_text(
        "Выбери квиз для таблицы лидеров:",
        reply_markup=_top_quizzes_kb(quizzes),
    )


async def on_top_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    quiz_id = int(q.data.split(":")[1])
    await _show_top(q.message, quiz_id, edit=True)


async def _show_top(message, quiz_id: int, edit: bool) -> None:
    async with session_scope() as s:
        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            text_out = "Квиз не найден."
        else:
            stmt = text("""
                SELECT tg_id, display_name, score, total_time_ms FROM (
                    SELECT DISTINCT ON (gp.tg_id)
                        gp.tg_id, gp.display_name, gp.score, gp.total_time_ms
                    FROM game_players gp
                    JOIN games g ON g.id = gp.game_id
                    WHERE g.quiz_id = :qid
                    ORDER BY gp.tg_id, gp.score DESC, gp.total_time_ms ASC
                ) sub
                ORDER BY score DESC, total_time_ms ASC
                LIMIT 10
            """)
            rows = (await s.execute(stmt, {"qid": quiz_id})).all()
            if not rows:
                text_out = f"🏆 Топ «{quiz.title}»: пока пусто."
            else:
                lines = [f"🏆 Топ-10 · «{quiz.title}»", ""]
                medals = {1: "🥇", 2: "🥈", 3: "🥉"}
                for i, row in enumerate(rows, start=1):
                    _, name, score, ms = row
                    m = medals.get(i, f"{i}.")
                    lines.append(f"{m} {name} — {score} очк. · {ms/1000:.1f}с")
                text_out = "\n".join(lines)

    if edit:
        try:
            await message.edit_text(text_out)
        except BadRequest:
            await message.reply_text(text_out)
    else:
        await message.reply_text(text_out)


# ---------- Регистрация ----------

def register_game_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("quiz", cmd_quiz))
    app.add_handler(CommandHandler("set_topic", cmd_set_topic))
    app.add_handler(CommandHandler("unset_topic", cmd_unset_topic))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("skip", cmd_skip))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CallbackQueryHandler(on_quiz_start, pattern=r"^quiz_start:"))
    app.add_handler(CallbackQueryHandler(on_quiz_go, pattern=r"^quiz_go:"))
    app.add_handler(CallbackQueryHandler(on_quiz_cancel, pattern=r"^quiz_cancel$"))
    app.add_handler(CallbackQueryHandler(on_top_pick, pattern=r"^top:"))
    app.add_handler(PollAnswerHandler(on_poll_answer))
