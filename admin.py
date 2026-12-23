from sqlalchemy import delete, func, select
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

from db import (
    DEFAULT_TIME_PER_QUESTION, Question, Quiz, Setting,
    is_admin, session_scope,
)
from excel_parser import parse_questions


async def _reply(update: Update, text: str) -> None:
    await update.effective_message.reply_text(text)


async def get_default_time() -> int:
    async with session_scope() as s:
        row = await s.scalar(select(Setting).where(Setting.key == "default_time"))
        if row and row.value.isdigit():
            return int(row.value)
    return DEFAULT_TIME_PER_QUESTION


async def set_default_time(sec: int) -> None:
    async with session_scope() as s:
        row = await s.scalar(select(Setting).where(Setting.key == "default_time"))
        if row is None:
            s.add(Setting(key="default_time", value=str(sec)))
        else:
            row.value = str(sec)


async def cmd_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    context.user_data.clear()
    context.user_data["awaiting"] = "upload_file"
    await _reply(
        update,
        "📎 Пришлите .xlsx файл.\n\n"
        "Формат (1-я строка — заголовки):\n"
        "question | option1 | option2 | option3 | option4 | correct\n\n"
        "correct = номер правильного варианта (1–4).\n"
        "Отмена: /cancel",
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    context.user_data.clear()
    await _reply(update, "Отменено.")


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if context.user_data.get("awaiting") != "upload_file":
        return

    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith(".xlsx"):
        await _reply(update, "Нужен файл .xlsx")
        return

    await _reply(update, "⏳ Читаю файл…")
    file = await doc.get_file()
    data = await file.download_as_bytearray()

    try:
        questions = parse_questions(bytes(data))
    except Exception as e:
        context.user_data.clear()
        await _reply(update, f"❌ Ошибка: {e}")
        return

    context.user_data["pending_questions"] = questions
    context.user_data["awaiting"] = "upload_title"
    await _reply(update, f"✅ Прочитано вопросов: {len(questions)}.\n\nКак назвать квиз?")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    awaiting = context.user_data.get("awaiting")
    if awaiting not in ("upload_title", "upload_overwrite"):
        return

    text = (update.message.text or "").strip()

    if awaiting == "upload_title":
        if not text or len(text) > 128:
            await _reply(update, "Название не должно быть пустым и не длиннее 128 символов.")
            return

        async with session_scope() as s:
            existing = await s.scalar(select(Quiz).where(Quiz.title == text))

        if existing:
            context.user_data["pending_title"] = text
            context.user_data["awaiting"] = "upload_overwrite"
            await _reply(update, f"Квиз «{text}» уже существует. Перезаписать? (да/нет)")
            return

        await _save_and_finish(update, context, text)
        return

    if awaiting == "upload_overwrite":
        if text.lower() in ("да", "yes", "y", "д"):
            title = context.user_data["pending_title"]
            await _save_and_finish(update, context, title)
        elif text.lower() in ("нет", "no", "n", "н"):
            context.user_data.clear()
            await _reply(update, "Отменено.")
        else:
            await _reply(update, "Ответьте «да» или «нет».")


async def _save_and_finish(
    update: Update, context: ContextTypes.DEFAULT_TYPE,
    title: str,
) -> None:
    questions = context.user_data.get("pending_questions") or []
    tg_id = update.effective_user.id
    default_time = await get_default_time()

    try:
        async with session_scope() as s:
            await s.execute(delete(Question))
            await s.execute(delete(Quiz))

            quiz = Quiz(
                title=title,
                time_per_question=default_time,
                created_by_tg_id=tg_id,
            )
            s.add(quiz)
            await s.flush()

            for i, q in enumerate(questions):
                s.add(Question(quiz_id=quiz.id, position=i, **q))
            await s.flush()
            quiz_id = quiz.id
            time_per_q = quiz.time_per_question
    except Exception as e:
        context.user_data.clear()
        await _reply(update, f"❌ Ошибка сохранения: {e}")
        return

    context.user_data.clear()
    await _reply(
        update,
        f"✅ Квиз «{title}» сохранён (id={quiz_id}), вопросов: {len(questions)}, "
        f"время на вопрос: {time_per_q}с.\n"
        "Предыдущие квизы удалены.",
    )


async def cmd_quizzes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return

    async with session_scope() as s:
        stmt = (
            select(Quiz, func.count(Question.id))
            .outerjoin(Question)
            .group_by(Quiz.id)
            .order_by(Quiz.id)
        )
        rows = (await s.execute(stmt)).all()

    default_time = await get_default_time()

    if not rows:
        await _reply(update, f"Квизов пока нет. Время по умолчанию: {default_time}с.")
        return

    lines = [f"📚 Квизы (время по умолчанию: {default_time}с):"]
    for quiz, cnt in rows:
        lines.append(
            f"• id={quiz.id} — «{quiz.title}» ({cnt} вопр., {quiz.time_per_question}с)"
        )
    await _reply(update, "\n".join(lines))


async def cmd_delete_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /delete_quiz <id>")
        return
    try:
        quiz_id = int(context.args[0])
    except ValueError:
        await _reply(update, "id должен быть числом")
        return

    async with session_scope() as s:
        existing = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not existing:
            await _reply(update, "Квиз не найден.")
            return
        await s.execute(delete(Question).where(Question.quiz_id == quiz_id))
        await s.execute(delete(Quiz).where(Quiz.id == quiz_id))

    await _reply(update, f"🗑 Квиз id={quiz_id} удалён.")


async def cmd_set_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return

    # Поддержка: /set_time 15  (для последнего квиза)
    # и /set_time <id> 15 (для конкретного квиза)
    if len(context.args) == 1:
        try:
            sec = int(context.args[0])
            if not 5 <= sec <= 300:
                raise ValueError
        except ValueError:
            await _reply(update, "Использование: /set_time <секунды> или /set_time <id> <секунды> (5–300)")
            return

        async with session_scope() as s:
            quiz = await s.scalar(
                select(Quiz).order_by(Quiz.created_at.desc(), Quiz.id.desc()).limit(1)
            )
            if not quiz:
                await _reply(update, "Квиз не найден.")
                return
            quiz.time_per_question = sec
            qid = quiz.id

        await _reply(update, f"⏱ Для квиза id={qid} установлено {sec}с на вопрос.")
        return

    if len(context.args) >= 2:
        try:
            quiz_id = int(context.args[0])
            sec = int(context.args[1])
            if not 5 <= sec <= 300:
                raise ValueError
        except ValueError:
            await _reply(update, "id — число, секунды 5–300.")
            return

        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
            if not quiz:
                await _reply(update, "Квиз не найден.")
                return
            quiz.time_per_question = sec

        await _reply(update, f"⏱ Для квиза id={quiz_id} установлено {sec}с на вопрос.")
        return

    await _reply(update, "Использование: /set_time <секунды> или /set_time <id> <секунды>")


async def cmd_set_default_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        cur = await get_default_time()
        await _reply(update, f"Сейчас время по умолчанию: {cur}с.\nИспользование: /set_default_time <секунды>")
        return
    try:
        sec = int(context.args[0])
        if not 5 <= sec <= 300:
            raise ValueError
    except ValueError:
        await _reply(update, "Введите число секунд от 5 до 300.")
        return

    await set_default_time(sec)
    await _reply(
        update,
        f"✅ Время по умолчанию для новых квизов: {sec}с.\n"
        "Для текущего квиза можно изменить через /set_time."
    )


def register_admin_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("upload", cmd_upload))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("quizzes", cmd_quizzes))
    app.add_handler(CommandHandler("delete_quiz", cmd_delete_quiz))
    app.add_handler(CommandHandler("set_time", cmd_set_time))
    app.add_handler(CommandHandler("set_default_time", cmd_set_default_time))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
