from io import BytesIO
from openpyxl import Workbook
from sqlalchemy import func, select
from telegram import (
    InputFile, InlineKeyboardButton, InlineKeyboardMarkup, Update,
)
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

from db import Question, Quiz, is_admin, session_scope


async def _reply(update: Update, text: str, **kwargs) -> None:
    await update.effective_message.reply_text(text, **kwargs)


# ---------- /template ----------

async def cmd_template(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    wb = Workbook()
    ws = wb.active
    ws.append(["question", "option1", "option2", "option3", "option4", "correct"])
    ws.append(["Столица Франции?", "Париж", "Лион", "Марсель", "Ницца", 1])
    ws.append(["2 + 2 = ?", "3", "4", "5", "6", 2])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    await update.message.reply_document(
        document=InputFile(buf, filename="template.xlsx"),
        caption="Шаблон для загрузки вопросов. correct = 1..4.",
    )


# ---------- /questions <quiz_id> ----------

async def cmd_questions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /questions <quiz_id>")
        return
    try:
        quiz_id = int(context.args[0])
    except ValueError:
        await _reply(update, "quiz_id должен быть числом.")
        return

    async with session_scope() as s:
        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            await _reply(update, "Квиз не найден.")
            return
        qs = (
            await s.execute(
                select(Question)
                .where(Question.quiz_id == quiz_id)
                .order_by(Question.position, Question.id)
            )
        ).scalars().all()

    if not qs:
        await _reply(update, f"В квизе «{quiz.title}» нет вопросов.")
        return

    lines = [f"📝 «{quiz.title}» (id={quiz.id}) — {len(qs)} вопр.:", ""]
    for q in qs[:40]:
        opts = [q.option1, q.option2, q.option3, q.option4]
        corr = opts[q.correct - 1]
        lines.append(
            f"#{q.id}: {q.text[:80]}\n"
            f"   ✅ {q.correct}. {corr[:60]}"
        )
    if len(qs) > 40:
        lines.append(f"\n…и ещё {len(qs) - 40} вопросов.")
    await _reply(update, "\n".join(lines))


# ---------- /add_question <quiz_id> ----------

async def cmd_add_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /add_question <quiz_id>")
        return
    try:
        quiz_id = int(context.args[0])
    except ValueError:
        await _reply(update, "quiz_id должен быть числом.")
        return

    async with session_scope() as s:
        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            await _reply(update, "Квиз не найден.")
            return

    context.user_data.clear()
    context.user_data["quiz_id"] = quiz_id
    context.user_data["awaiting"] = "add_q_text"
    await _reply(
        update,
        f"Добавляем вопрос в «{quiz.title}» (id={quiz_id}).\n\n"
        "Шаг 1/6: пришли текст вопроса.\nОтмена: /cancel",
    )


# ---------- /edit_question <question_id> ----------

async def cmd_edit_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /edit_question <question_id>")
        return
    try:
        qid = int(context.args[0])
    except ValueError:
        await _reply(update, "question_id должен быть числом.")
        return

    async with session_scope() as s:
        q = await s.scalar(select(Question).where(Question.id == qid))
        if not q:
            await _reply(update, "Вопрос не найден.")
            return
        text_preview = q.text
        opts = [q.option1, q.option2, q.option3, q.option4]
        correct = q.correct

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Текст", callback_data=f"eq:{qid}:text")],
        [
            InlineKeyboardButton("1️⃣ Вар.1", callback_data=f"eq:{qid}:1"),
            InlineKeyboardButton("2️⃣ Вар.2", callback_data=f"eq:{qid}:2"),
        ],
        [
            InlineKeyboardButton("3️⃣ Вар.3", callback_data=f"eq:{qid}:3"),
            InlineKeyboardButton("4️⃣ Вар.4", callback_data=f"eq:{qid}:4"),
        ],
        [InlineKeyboardButton("✅ Правильный ответ", callback_data=f"eq:{qid}:correct")],
        [InlineKeyboardButton("❌ Закрыть", callback_data="eq:close")],
    ])
    await _reply(
        update,
        f"Вопрос #{qid}:\n{text_preview}\n\n"
        f"1. {opts[0]}\n2. {opts[1]}\n3. {opts[2]}\n4. {opts[3]}\n"
        f"Правильный: {correct}\n\nЧто изменить?",
        reply_markup=kb,
    )


async def on_edit_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not is_admin(update.effective_user.id):
        await q.answer("Только админ", show_alert=True)
        return

    parts = q.data.split(":")
    if len(parts) > 1 and parts[1] == "close":
        await q.answer()
        await q.message.edit_text("Редактирование закрыто.")
        return

    qid = int(parts[1])
    field = parts[2]
    await q.answer()

    context.user_data.clear()
    context.user_data["edit_qid"] = qid
    context.user_data["edit_field"] = field
    context.user_data["awaiting"] = "edit_q_value"

    prompts = {
        "text": "Пришли новый текст вопроса:",
        "1": "Пришли новый вариант 1:",
        "2": "Пришли новый вариант 2:",
        "3": "Пришли новый вариант 3:",
        "4": "Пришли новый вариант 4:",
        "correct": "Пришли номер правильного варианта (1–4):",
    }
    await q.message.reply_text(prompts[field] + "\nОтмена: /cancel")


# ---------- /delete_question <question_id> ----------

async def cmd_delete_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /delete_question <question_id>")
        return
    try:
        qid = int(context.args[0])
    except ValueError:
        await _reply(update, "question_id должен быть числом.")
        return

    async with session_scope() as s:
        q = await s.scalar(select(Question).where(Question.id == qid))
        if not q:
            await _reply(update, "Вопрос не найден.")
            return
        await s.delete(q)

    await _reply(update, f"🗑 Вопрос #{qid} удалён.")


# ---------- /export <quiz_id> ----------

async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await _reply(update, "Использование: /export <quiz_id>")
        return
    try:
        quiz_id = int(context.args[0])
    except ValueError:
        await _reply(update, "quiz_id должен быть числом.")
        return

    async with session_scope() as s:
        quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
        if not quiz:
            await _reply(update, "Квиз не найден.")
            return
        qs = (
            await s.execute(
                select(Question)
                .where(Question.quiz_id == quiz_id)
                .order_by(Question.position, Question.id)
            )
        ).scalars().all()

    wb = Workbook()
    ws = wb.active
    ws.append(["question", "option1", "option2", "option3", "option4", "correct"])
    for q in qs:
        ws.append([q.text, q.option1, q.option2, q.option3, q.option4, q.correct])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    safe_title = "".join(
        c for c in quiz.title if c.isalnum() or c in (" ", "_", "-")
    ).strip() or f"quiz_{quiz.id}"

    await update.message.reply_document(
        document=InputFile(buf, filename=f"{safe_title}.xlsx"),
        caption=f"Экспорт квиза «{quiz.title}» ({len(qs)} вопр.)",
    )


# ---------- Обработка текстовых шагов (group=1) ----------

async def on_text_steps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    awaiting = context.user_data.get("awaiting")
    if not awaiting or not (awaiting.startswith("add_q_") or awaiting == "edit_q_value"):
        return

    text = (update.message.text or "").strip()
    if not text:
        await _reply(update, "Текст не может быть пустым.")
        return

    if awaiting == "edit_q_value":
        qid = context.user_data["edit_qid"]
        field = context.user_data["edit_field"]

        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if not q:
                context.user_data.clear()
                await _reply(update, "Вопрос не найден.")
                return

            if field == "text":
                q.text = text[:1024]
                done_msg = "Текст обновлён ✅"
            elif field == "correct":
                try:
                    val = int(text)
                    if val not in (1, 2, 3, 4):
                        raise ValueError
                except ValueError:
                    await _reply(update, "Введи число 1–4.")
                    return
                q.correct = val
                done_msg = f"Правильный ответ теперь {val} ✅"
            elif field in ("1", "2", "3", "4"):
                setattr(q, f"option{field}", text[:256])
                done_msg = f"Вариант {field} обновлён ✅"
            else:
                context.user_data.clear()
                await _reply(update, "Неизвестное поле.")
                return

        context.user_data.clear()
        await _reply(update, done_msg)
        return

    quiz_id = context.user_data["quiz_id"]

    if awaiting == "add_q_text":
        context.user_data["new_text"] = text[:1024]
        context.user_data["awaiting"] = "add_q_opt1"
        await _reply(update, "Шаг 2/6: вариант 1:")
        return

    if awaiting == "add_q_opt1":
        context.user_data["new_o1"] = text[:256]
        context.user_data["awaiting"] = "add_q_opt2"
        await _reply(update, "Шаг 3/6: вариант 2:")
        return

    if awaiting == "add_q_opt2":
        context.user_data["new_o2"] = text[:256]
        context.user_data["awaiting"] = "add_q_opt3"
        await _reply(update, "Шаг 4/6: вариант 3:")
        return

    if awaiting == "add_q_opt3":
        context.user_data["new_o3"] = text[:256]
        context.user_data["awaiting"] = "add_q_opt4"
        await _reply(update, "Шаг 5/6: вариант 4:")
        return

    if awaiting == "add_q_opt4":
        context.user_data["new_o4"] = text[:256]
        context.user_data["awaiting"] = "add_q_correct"
        await _reply(update, "Шаг 6/6: номер правильного варианта (1–4):")
        return

    if awaiting == "add_q_correct":
        try:
            val = int(text)
            if val not in (1, 2, 3, 4):
                raise ValueError
        except ValueError:
            await _reply(update, "Введи число от 1 до 4.")
            return

        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
            if not quiz:
                context.user_data.clear()
                await _reply(update, "Квиз не найден.")
                return
            max_pos = await s.scalar(
                select(func.coalesce(func.max(Question.position), -1))
                .where(Question.quiz_id == quiz_id)
            )
            q = Question(
                quiz_id=quiz_id,
                text=context.user_data["new_text"],
                option1=context.user_data["new_o1"],
                option2=context.user_data["new_o2"],
                option3=context.user_data["new_o3"],
                option4=context.user_data["new_o4"],
                correct=val,
                position=(max_pos or 0) + 1,
            )
            s.add(q)
            await s.flush()
            new_id = q.id

        context.user_data.clear()
        await _reply(update, f"✅ Вопрос добавлен (id={new_id}) в квиз id={quiz_id}.")


def register_manual_admin_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("template", cmd_template))
    app.add_handler(CommandHandler("questions", cmd_questions))
    app.add_handler(CommandHandler("add_question", cmd_add_question))
    app.add_handler(CommandHandler("edit_question", cmd_edit_question))
    app.add_handler(CommandHandler("delete_question", cmd_delete_question))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(CallbackQueryHandler(on_edit_pick, pattern=r"^eq:"))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_steps),
        group=1,
    )
