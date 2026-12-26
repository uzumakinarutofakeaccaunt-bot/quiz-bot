import asyncio
import re
import time
from dataclasses import dataclass, field

from sqlalchemy import func, select, update
from telegram import Poll, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler,
    PollAnswerHandler, filters,
)

from db import (
    Game, GameAnswer, GameParticipant, Question, QuestionOption, Quiz,
    engine, session_scope,
)
from utils import ensure_user, is_chat_admin_or_bot_admin


@dataclass
class ActiveGame:
    game_id: int
    quiz_id: int
    quiz_title: str
    chat_id: int
    thread_id: int | None
    started_by: int
    questions: list[dict]
    current_idx: int = 0
    poll_id: str | None = None
    poll_message_id: int | None = None
    question_started_at: float = 0.0
    current_answers: dict[int, tuple[int, int]] = field(default_factory=dict)
    question_answers: dict[int, dict[int, tuple[int, int]]] = field(default_factory=dict)
    participants: dict[int, dict] = field(default_factory=dict)
    timer_task: asyncio.Task | None = None
    current_timer_sleep: float = 0.0
    finished: bool = False
    stopping: bool = False


async def cancel_active_games_on_startup() -> None:
    async with engine.begin() as conn:
        await conn.execute(
            update(Game).where(Game.status == "active").values(
                status="cancelled", finished_at=func.now()
            )
        )


def get_active_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> ActiveGame | None:
    games = context.bot_data.get("active_games") or {}
    return games.get(chat_id)


def _fit(text: str, max_len: int) -> str:
    text = (text or "").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _format_numbered(text: str, number: int, max_len: int) -> str:
    text = (text or "").strip()
    if re.match(r"^\d+[\.\)]\s+", text):
        return _fit(text, max_len)
    prefix = f"{number}. "
    available = max_len - len(prefix)
    if len(text) > available:
        text = text[: max(1, available - 1)] + "…"
    return prefix + text


async def _abort_game(context: ContextTypes.DEFAULT_TYPE, game: ActiveGame,
                      user_message: str | None = None) -> None:
    if game.finished:
        return
    game.finished = True
    if game.timer_task and not game.timer_task.done():
        game.timer_task.cancel()

    (context.bot_data.get("active_games") or {}).pop(game.chat_id, None)
    if game.poll_id:
        (context.bot_data.get("poll_map") or {}).pop(game.poll_id, None)

    try:
        async with session_scope() as s:
            await s.execute(
                update(Game).where(Game.id == game.game_id).values(
                    status="cancelled", finished_at=func.now()
                )
            )
    except Exception as e:
        print(f"[game] abort persist error: {e}", flush=True)

    if user_message:
        try:
            await context.bot.send_message(
                chat_id=game.chat_id,
                message_thread_id=game.thread_id,
                text=user_message,
            )
        except Exception:
            pass


async def _load_valid_questions(quiz_id: int) -> list[dict]:
    async with session_scope() as s:
        q_rows = (
            await s.execute(
                select(Question)
                .where(Question.quiz_id == quiz_id)
                .order_by(Question.position, Question.id)
            )
        ).scalars().all()

        questions = []
        for q in q_rows:
            opts = (
                await s.execute(
                    select(QuestionOption)
                    .where(QuestionOption.question_id == q.id)
                    .order_by(QuestionOption.position, QuestionOption.id)
                )
            ).scalars().all()
            if len(opts) < 2 or len(opts) > 10:
                continue
            if sum(1 for o in opts if o.is_correct) != 1:
                continue
            questions.append({
                "id": q.id,
                "text": q.text,
                "image_url": q.image_url,
                "duration": max(5, min(600, q.duration_seconds or 60)),
                "options": [
                    {
                        "id": o.id,
                        "position": o.position,
                        "text": o.text,
                        "is_correct": o.is_correct,
                    }
                    for o in opts
                ],
            })
        return questions


async def start_quiz_game(
    context: ContextTypes.DEFAULT_TYPE,
    quiz_id: int,
    chat_id: int,
    thread_id: int | None,
    started_by_tg_id: int,
) -> tuple[bool, str]:
    active_games = context.bot_data.setdefault("active_games", {})
    existing = active_games.get(chat_id)
    if existing and not existing.finished:
        return False, "Викторина уже идёт"

    async with session_scope() as s:
        active_cnt = await s.scalar(
            select(func.count(Game.id)).where(
                Game.chat_id == chat_id, Game.status == "active"
            )
        )
        if active_cnt:
            return False, "Викторина уже идёт"

        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            return False, "Викторина не найдена"
        quiz_title = quiz.title

        questions = await _load_valid_questions(quiz_id)
        if not questions:
            return False, "В викторине нет корректных вопросов (нужно 2–10 вариантов и один правильный)."

        g = Game(
            quiz_id=quiz_id,
            chat_id=chat_id,
            thread_id=thread_id,
            started_by_tg_id=started_by_tg_id,
            status="active",
        )
        s.add(g)
        await s.flush()
        game_id = g.id

    game = ActiveGame(
        game_id=game_id,
        quiz_id=quiz_id,
        quiz_title=quiz_title,
        chat_id=chat_id,
        thread_id=thread_id,
        started_by=started_by_tg_id,
        questions=questions,
    )
    active_games[chat_id] = game
    print(
        f"[game] start game_id={game_id} quiz_id={quiz_id} chat_id={chat_id} "
        f"thread_id={thread_id} questions={len(questions)}",
        flush=True,
    )
    await _show_question(context, game)
    if game.finished:
        return False, "Не удалось отправить вопрос в чат."
    return True, ""


async def _show_question(context: ContextTypes.DEFAULT_TYPE, game: ActiveGame) -> None:
    if game.finished:
        return

    q = game.questions[game.current_idx]
    options = q["options"]

    if q.get("image_url"):
        try:
            await context.bot.send_photo(
                chat_id=game.chat_id,
                message_thread_id=game.thread_id,
                photo=q["image_url"],
            )
        except Exception as e:
            print(f"[game] image failed: {e}", flush=True)

    q_text = _format_numbered(q["text"], game.current_idx + 1, 300)
    opt_texts = [
        _format_numbered(o["text"], i + 1, 100)
        for i, o in enumerate(options)
    ]

    duration = q["duration"]
    extra = 4
    open_period = max(5, min(600, duration + extra))

    t0 = time.monotonic()
    try:
        msg = await context.bot.send_poll(
            chat_id=game.chat_id,
            message_thread_id=game.thread_id,
            question=q_text,
            options=opt_texts,
            is_anonymous=False,
            type=Poll.REGULAR,
            open_period=open_period,
            allows_revoting=False,
            hide_results_until_closes=True,
        )
    except Exception as e:
        print(f"[game] send_poll failed: {e!r}", flush=True)
        await _abort_game(
            context, game,
            "Не удалось отправить вопрос. Викторина остановлена.",
        )
        return

    elapsed = time.monotonic() - t0
    sleep_time = max(1.0, open_period - elapsed)
    game.current_timer_sleep = sleep_time
    print(
        f"[poll] q_idx={game.current_idx} open_period={open_period}s "
        f"elapsed={elapsed:.2f}s sleep={sleep_time:.2f}s",
        flush=True,
    )

    game.poll_id = msg.poll.id
    game.poll_message_id = msg.message_id
    game.question_started_at = time.monotonic()
    game.current_answers = {}
    context.bot_data.setdefault("poll_map", {})[msg.poll.id] = game
    game.timer_task = asyncio.create_task(_question_timer(context, game))


async def _question_timer(context: ContextTypes.DEFAULT_TYPE, game: ActiveGame) -> None:
    try:
        await asyncio.sleep(game.current_timer_sleep)
    except asyncio.CancelledError:
        return
    if game.finished or game.stopping:
        return
    await _close_question(context, game)


async def on_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    answer = update.poll_answer
    if not answer or not answer.user or not answer.option_ids:
        return

    poll_map = context.bot_data.get("poll_map") or {}
    game: ActiveGame | None = poll_map.get(answer.poll_id)
    if not game or game.finished or game.stopping:
        return

    tg_id = answer.user.id
    if tg_id in game.current_answers:
        return

    chosen_idx = answer.option_ids[0]
    options = game.questions[game.current_idx]["options"]
    if chosen_idx < 0 or chosen_idx >= len(options):
        return

    chosen_opt = options[chosen_idx]
    time_ms = int((time.monotonic() - game.question_started_at) * 1000)
    game.current_answers[tg_id] = (chosen_opt["id"], time_ms)

    if tg_id not in game.participants:
        u = answer.user
        full_name = u.full_name or (u.first_name or str(tg_id))
        game.participants[tg_id] = {
            "username": u.username,
            "full_name": full_name,
        }

    await ensure_user(answer.user)


async def _close_question(context: ContextTypes.DEFAULT_TYPE, game: ActiveGame) -> None:
    if game.finished:
        return

    if game.poll_id:
        (context.bot_data.get("poll_map") or {}).pop(game.poll_id, None)

    if game.poll_id and game.poll_message_id:
        try:
            await context.bot.stop_poll(
                chat_id=game.chat_id,
                message_id=game.poll_message_id,
            )
        except BadRequest:
            pass

    game.question_answers[game.current_idx] = dict(game.current_answers)

    q = game.questions[game.current_idx]
    options = q["options"]
    correct_idx = None
    for i, o in enumerate(options):
        if o["is_correct"]:
            correct_idx = i
            break

    if correct_idx is not None:
        correct_text = options[correct_idx]["text"]
        await context.bot.send_message(
            chat_id=game.chat_id,
            message_thread_id=game.thread_id,
            text=f"Правильный ответ: {correct_idx + 1}. {correct_text}",
        )

    if game.stopping:
        await _finish_game(context, game, stopped=True)
        return

    await asyncio.sleep(1)

    game.current_idx += 1
    game.poll_id = None
    game.poll_message_id = None

    if game.current_idx >= len(game.questions):
        await _finish_game(context, game, stopped=False)
    else:
        await _show_question(context, game)


async def _finish_game(context: ContextTypes.DEFAULT_TYPE, game: ActiveGame,
                       stopped: bool = False) -> None:
    if game.finished:
        return
    game.finished = True

    (context.bot_data.get("active_games") or {}).pop(game.chat_id, None)

    played_indices = sorted(game.question_answers.keys())

    stats = []
    for tg_id, info in game.participants.items():
        correct_count = 0
        total_time_ms = 0
        for idx in played_indices:
            q = game.questions[idx]
            ans = game.question_answers[idx].get(tg_id)
            if ans is None:
                total_time_ms += q["duration"] * 1000
            else:
                opt_id, ms = ans
                total_time_ms += ms
                correct_opt = next((o for o in q["options"] if o["is_correct"]), None)
                if correct_opt and opt_id == correct_opt["id"]:
                    correct_count += 1
        stats.append((tg_id, info, correct_count, total_time_ms))

    stats.sort(key=lambda x: (-x[2], x[3], x[0]))

    lines = ["Итоги викторины:"]
    if not stats:
        lines.append("Никто не участвовал.")
    else:
        for i, (tg_id, info, correct_count, _total_time) in enumerate(stats, start=1):
            uname = info.get("username")
            full_name = info.get("full_name") or str(tg_id)
            if uname:
                name_part = f"@{uname} ({full_name})"
            else:
                name_part = full_name
            lines.append(f"{i}. {name_part} ({correct_count})")

    await context.bot.send_message(
        chat_id=game.chat_id,
        message_thread_id=game.thread_id,
        text="\n".join(lines),
    )

    try:
        async with session_scope() as s:
            await s.execute(
                update(Game)
                .where(Game.id == game.game_id)
                .values(status="finished", finished_at=func.now())
            )
            for tg_id, info, correct_count, total_time_ms in stats:
                s.add(GameParticipant(
                    game_id=game.game_id,
                    tg_id=tg_id,
                    username=info.get("username"),
                    full_name=info.get("full_name") or str(tg_id),
                    correct_count=correct_count,
                    total_time_ms=total_time_ms,
                ))
            for idx in played_indices:
                q = game.questions[idx]
                correct_opt = next((o for o in q["options"] if o["is_correct"]), None)
                for tg_id, (opt_id, ms) in game.question_answers[idx].items():
                    is_corr = bool(correct_opt and opt_id == correct_opt["id"])
                    s.add(GameAnswer(
                        game_id=game.game_id,
                        question_id=q["id"],
                        tg_id=tg_id,
                        chosen_option_id=opt_id,
                        is_correct=is_corr,
                        time_ms=ms,
                    ))
    except Exception as e:
        print(f"[game] persist error: {e}", flush=True)


async def force_stop_active_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    active = get_active_game(context, chat_id)
    if not active or active.finished:
        return False

    active.stopping = True
    if active.timer_task and not active.timer_task.done():
        active.timer_task.cancel()

    if active.poll_id:
        (context.bot_data.get("poll_map") or {}).pop(active.poll_id, None)

    if active.poll_id and active.poll_message_id:
        try:
            await context.bot.stop_poll(
                chat_id=active.chat_id,
                message_id=active.poll_message_id,
            )
        except BadRequest:
            pass
        active.question_answers[active.current_idx] = dict(active.current_answers)

    await _close_question(context, active)
    return True


async def cmd_stop_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user

    game = get_active_game(context, chat.id)
    if not game or game.finished:
        await update.effective_message.reply_text("Нет активной викторины.")
        return

    if user.id != game.started_by and not await is_chat_admin_or_bot_admin(update):
        await update.effective_message.reply_text(
            "Остановить викторину может только запустивший или администратор группы."
        )
        return

    await force_stop_active_game(context, chat.id)


def register_game_handlers(app: Application) -> None:
    app.add_handler(PollAnswerHandler(on_poll_answer))
    app.add_handler(CommandHandler("stop", cmd_stop_game))
    app.add_handler(
        MessageHandler(filters.Regex(r"^/стоп(@\w+)?(\s|$)"), cmd_stop_game)
    )
