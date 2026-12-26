import math
import re

import aiohttp
from sqlalchemy import delete, func, select
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

from db import Question, QuestionOption, Quiz, session_scope
from utils import ensure_user

PAGE_SIZE = 8

BTN_QUIZ_LIST = "📋 Список викторин"
BTN_QUIZ_ADD = "➕ Добавить викторину"

BTN_Q_QUESTIONS = "📝 Список вопросов"
BTN_Q_ADD_QUESTION = "➕ Добавить вопрос"
BTN_Q_START = "🚀 Запустить/Остановить"
BTN_Q_RENAME = "✏️ Переименовать"
BTN_Q_DELETE = "🗑 Удалить"

BTN_QN_OPTIONS = "📋 Список ответов"
BTN_QN_ADD_OPTION = "➕ Добавить ответ"
BTN_QN_EDIT_TEXT = "✏️ Редактировать текст вопроса"
BTN_QN_EDIT_IMAGE = "🖼 Редактировать картинки вопроса"
BTN_QN_EDIT_DURATION = "⏱ Редактировать длительность вопроса"
BTN_QN_DELETE = "🗑 Удалить вопрос"

BTN_OPT_EDIT_TEXT = "✏️ Редактировать текст ответа"
BTN_OPT_SET_CORRECT = "✅ Назначить правильным"
BTN_OPT_SET_WRONG = "❌ Назначить неправильным"
BTN_OPT_DELETE = "🗑 Удалить ответ"

BTN_BACK = "⬅️ Назад"
BTN_MAIN = "🏠 Главное меню"
BTN_PREV_PAGE = "⬅️ Пред. страница"
BTN_NEXT_PAGE = "След. страница ➡️"

BTN_FINISH_OPTIONS = "✅ Завершить добавление ответов"
BTN_ADD_MORE_OPTIONS = "➕ Добавить ещё ответ"


def _main_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(BTN_QUIZ_LIST), KeyboardButton(BTN_QUIZ_ADD)]],
        resize_keyboard=True,
    )


def _quiz_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_Q_QUESTIONS), KeyboardButton(BTN_Q_ADD_QUESTION)],
            [KeyboardButton(BTN_Q_START), KeyboardButton(BTN_Q_RENAME)],
            [KeyboardButton(BTN_Q_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


def _question_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_QN_OPTIONS), KeyboardButton(BTN_QN_ADD_OPTION)],
            [KeyboardButton(BTN_QN_EDIT_TEXT)],
            [KeyboardButton(BTN_QN_EDIT_IMAGE)],
            [KeyboardButton(BTN_QN_EDIT_DURATION)],
            [KeyboardButton(BTN_QN_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


def _option_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_OPT_EDIT_TEXT)],
            [KeyboardButton(BTN_OPT_SET_CORRECT), KeyboardButton(BTN_OPT_SET_WRONG)],
            [KeyboardButton(BTN_OPT_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


def _wizard_options_kb(has_min_two: bool) -> ReplyKeyboardMarkup:
    row = [KeyboardButton(BTN_ADD_MORE_OPTIONS)]
    if has_min_two:
        row.append(KeyboardButton(BTN_FINISH_OPTIONS))
    return ReplyKeyboardMarkup(
        [row, [KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)]],
        resize_keyboard=True,
    )


async def _check_image_url(url: str) -> bool:
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.head(url, allow_redirects=True) as resp:
                if resp.status >= 400:
                    return False
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ctype and not ctype.startswith("image/"):
                    return False
                return True
    except Exception:
        return False


async def _unique_title(base: str, exclude_id: int | None = None) -> str:
    base = (base or "").strip() or "Викторина"
    base = base[:230]
    async with session_scope() as s:
        q = select(Quiz.title)
        if exclude_id is not None:
            q = q.where(Quiz.id != exclude_id)
        titles = set((await s.execute(q)).scalars().all())
    if base not in titles:
        return base
    n = 2
    while f"{base} ({n})" in titles:
        n += 1
    return f"{base} ({n})"


async def _get_quiz(quiz_id: int) -> Quiz | None:
    async with session_scope() as s:
        return await s.scalar(select(Quiz).where(Quiz.id == quiz_id))


async def _get_question(qid: int) -> Question | None:
    async with session_scope() as s:
        return await s.scalar(select(Question).where(Question.id == qid))


async def _get_option(oid: int) -> QuestionOption | None:
    async with session_scope() as s:
        return await s.scalar(select(QuestionOption).where(QuestionOption.id == oid))


async def _list_quizzes() -> list[Quiz]:
    async with session_scope() as s:
        return list((await s.execute(select(Quiz).order_by(Quiz.id))).scalars().all())


async def _list_questions(quiz_id: int) -> list[Question]:
    async with session_scope() as s:
        return list(
            (
                await s.execute(
                    select(Question)
                    .where(Question.quiz_id == quiz_id)
                    .order_by(Question.position, Question.id)
                )
            ).scalars().all()
        )


async def _list_options(question_id: int) -> list[QuestionOption]:
    async with session_scope() as s:
        return list(
            (
                await s.execute(
                    select(QuestionOption)
                    .where(QuestionOption.question_id == question_id)
                    .order_by(QuestionOption.position, QuestionOption.id)
                )
            ).scalars().all()
        )


async def _show_main(update: Update) -> None:
    await update.effective_message.reply_text("Главное меню:", reply_markup=_main_kb())


async def _show_quiz_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    quiz_id = context.user_data.get("selected_quiz_id")
    quiz = await _get_quiz(quiz_id) if quiz_id else None
    if not quiz:
        context.user_data.pop("selected_quiz_id", None)
        await _show_main(update)
        return
    async with session_scope() as s:
        qcnt = await s.scalar(
            select(func.count(Question.id)).where(Question.quiz_id == quiz.id)
        )
    await update.effective_message.reply_text(
        f"Викторина «{quiz.title}»\nВопросов: {qcnt}",
        reply_markup=_quiz_kb(),
    )


async def _show_question_menu(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              prefix: str = "") -> None:
    qid = context.user_data.get("selected_question_id")
    q = await _get_question(qid) if qid else None
    if not q:
        context.user_data.pop("selected_question_id", None)
        await _show_quiz_menu(update, context)
        return
    opts = await _list_options(q.id)
    text = (f"{prefix}\n\n" if prefix else "") + (
        f"Вопрос: {q.text}\n"
        f"Длительность: {q.duration_seconds}с\n"
        f"Картинка: {q.image_url or 'нет'}\n"
        f"Ответов: {len(opts)}"
    )
    await update.effective_message.reply_text(text, reply_markup=_question_kb())


async def _show_option_menu(update: Update, context: ContextTypes.DEFAULT_TYPE,
                            prefix: str = "") -> None:
    oid = context.user_data.get("selected_option_id")
    o = await _get_option(oid) if oid else None
    if not o:
        context.user_data.pop("selected_option_id", None)
        await _show_question_menu(update, context)
        return
    text = (f"{prefix}\n\n" if prefix else "") + (
        f"Ответ: {o.text}\n"
        f"Правильный: {'да' if o.is_correct else 'нет'}"
    )
    await update.effective_message.reply_text(text, reply_markup=_option_kb())


async def _show_quiz_list(update: Update, context: ContextTypes.DEFAULT_TYPE,
                          page: int = 0) -> None:
    quizzes = await _list_quizzes()
    if not quizzes:
        context.user_data["list_type"] = None
        await update.effective_message.reply_text(
            "Викторин пока нет. Нажми «➕ Добавить викторину».",
            reply_markup=_main_kb(),
        )
        return

    total = len(quizzes)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = quizzes[start:start + PAGE_SIZE]

    rows = []
    for i, quiz in enumerate(chunk, start=start + 1):
        rows.append([KeyboardButton(f"{i}. {quiz.title}"[:64])])

    nav = []
    if page > 0:
        nav.append(KeyboardButton(BTN_PREV_PAGE))
    if page < total_pages - 1:
        nav.append(KeyboardButton(BTN_NEXT_PAGE))
    if nav:
        rows.append(nav)
    rows.append([KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)])

    context.user_data["list_type"] = "quizzes"
    context.user_data["list_ids"] = [q.id for q in chunk]
    context.user_data["list_page"] = page
    context.user_data["list_total_pages"] = total_pages

    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужную викторину из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _show_questions_list(update: Update, context: ContextTypes.DEFAULT_TYPE,
                               page: int = 0) -> None:
    quiz_id = context.user_data.get("selected_quiz_id")
    if not quiz_id:
        await _show_main(update)
        return

    questions = await _list_questions(quiz_id)
    if not questions:
        context.user_data["list_type"] = None
        await update.effective_message.reply_text(
            "В этой викторине пока нет вопросов.",
            reply_markup=_quiz_kb(),
        )
        return

    total = len(questions)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = questions[start:start + PAGE_SIZE]

    rows = []
    for i, q in enumerate(chunk, start=start + 1):
        rows.append([KeyboardButton(f"{i}. {q.text[:55]}"[:64])])

    nav = []
    if page > 0:
        nav.append(KeyboardButton(BTN_PREV_PAGE))
    if page < total_pages - 1:
        nav.append(KeyboardButton(BTN_NEXT_PAGE))
    if nav:
        rows.append(nav)
    rows.append([KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)])

    context.user_data["list_type"] = "questions"
    context.user_data["list_ids"] = [q.id for q in chunk]
    context.user_data["list_page"] = page
    context.user_data["list_total_pages"] = total_pages

    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужный вопрос из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _show_options_list(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             page: int = 0) -> None:
    qid = context.user_data.get("selected_question_id")
    if not qid:
        await _show_main(update)
        return

    options = await _list_options(qid)
    if not options:
        context.user_data["list_type"] = None
        await update.effective_message.reply_text(
            "У этого вопроса пока нет ответов.",
            reply_markup=_question_kb(),
        )
        return

    total = len(options)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = options[start:start + PAGE_SIZE]

    rows = []
    for i, o in enumerate(chunk, start=start + 1):
        mark = "✅ " if o.is_correct else ""
        rows.append([KeyboardButton(f"{i}. {mark}{o.text[:50]}"[:64])])

    nav = []
    if page > 0:
        nav.append(KeyboardButton(BTN_PREV_PAGE))
    if page < total_pages - 1:
        nav.append(KeyboardButton(BTN_NEXT_PAGE))
    if nav:
        rows.append(nav)
    rows.append([KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)])

    context.user_data["list_type"] = "options"
    context.user_data["list_ids"] = [o.id for o in chunk]
    context.user_data["list_page"] = page
    context.user_data["list_total_pages"] = total_pages

    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужный ответ из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def cmd_start_private(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    context.user_data.clear()
    await update.effective_message.reply_text(
        "👋 Привет! Это кабинет управления викторинами.\nВыбери действие в меню ниже:",
        reply_markup=_main_kb(),
    )


async def on_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return

    await ensure_user(update.effective_user)
    text = (update.message.text or "").strip()
    awaiting = context.user_data.get("awaiting")

    # ============================================================
    # 0. Глобальные кнопки навигации
    # ============================================================
    if text == BTN_MAIN:
        context.user_data.pop("awaiting", None)
        context.user_data.pop("selected_quiz_id", None)
        context.user_data.pop("selected_question_id", None)
        context.user_data.pop("selected_option_id", None)
        await _show_main(update)
        return

    if text == BTN_BACK:
        context.user_data.pop("awaiting", None)
        if context.user_data.get("selected_option_id"):
            context.user_data.pop("selected_option_id", None)
            await _show_question_menu(update, context)
            return
        if context.user_data.get("selected_question_id"):
            context.user_data.pop("selected_question_id", None)
            await _show_quiz_menu(update, context)
            return
        if context.user_data.get("selected_quiz_id"):
            await _show_quiz_menu(update, context)
            return
        await _show_main(update)
        return

    # ============================================================
    # 1. Кнопки мастера вариантов — работают всегда при выбранном вопросе
    # ============================================================
    if text == BTN_ADD_MORE_OPTIONS:
        qid = context.user_data.get("selected_question_id")
        if not qid:
            await _show_main(update)
            return
        opts = await _list_options(qid)
        if len(opts) >= 10:
            await update.message.reply_text(
                "Достигнут максимум 10 вариантов.",
                reply_markup=_wizard_options_kb(True),
            )
            return
        context.user_data["awaiting"] = "wizard_add_option"
        await update.message.reply_text(
            "Введи текст следующего варианта:",
            reply_markup=_wizard_options_kb(len(opts) >= 2),
        )
        return

    if text == BTN_FINISH_OPTIONS:
        context.user_data.pop("awaiting", None)
        qid = context.user_data.get("selected_question_id")
        if not qid:
            await _show_main(update)
            return
        opts = await _list_options(qid)
        if len(opts) < 2:
            context.user_data["awaiting"] = "wizard_add_option"
            await update.message.reply_text(
                "Нужно минимум 2 варианта ответа. Добавь ещё вариант:",
                reply_markup=_wizard_options_kb(False),
            )
            return
        await update.message.reply_text(
            "✅ Варианты сохранены. Теперь выбери правильный ответ из списка:"
        )
        await _show_options_list(update, context, 0)
        return

    # ============================================================
    # 2. Мастер добавления вариантов (ввод текста)
    # ============================================================
    if awaiting == "wizard_add_option":
        if len(text) == 0 or len(text) > 95:
            await update.message.reply_text(
                "Текст ответа должен быть от 1 до 95 символов. Попробуй снова:",
                reply_markup=_wizard_options_kb(False),
            )
            return

        qid = context.user_data.get("selected_question_id")
        if not qid:
            context.user_data.pop("awaiting", None)
            await _show_main(update)
            return

        cnt = len(await _list_options(qid))
        if cnt >= 10:
            await update.message.reply_text(
                "Достигнут максимум 10 вариантов. Нажми «Завершить добавление ответов».",
                reply_markup=_wizard_options_kb(True),
            )
            return

        async with session_scope() as s:
            max_pos = await s.scalar(
                select(func.coalesce(func.max(QuestionOption.position), -1))
                .where(QuestionOption.question_id == qid)
            )
            s.add(QuestionOption(
                question_id=qid,
                position=(max_pos or 0) + 1,
                text=text,
                is_correct=False,
            ))
        cnt += 1
        await update.message.reply_text(
            f"Вариант {cnt} добавлен. Введи следующий вариант или нажми «Завершить добавление ответов»:",
            reply_markup=_wizard_options_kb(cnt >= 2),
        )
        return

    # ============================================================
    # 3. Ожидание ввода: ВИКТОРИНЫ
    # ============================================================
    if awaiting == "add_quiz_title":
        title = await _unique_title(text)
        async with session_scope() as s:
            quiz = Quiz(title=title, created_by_tg_id=update.effective_user.id)
            s.add(quiz)
            await s.flush()
            qid = quiz.id
        context.user_data.pop("awaiting", None)
        context.user_data["selected_quiz_id"] = qid
        await _show_quiz_menu(update, context)
        return

    if awaiting == "rename_quiz_title":
        qid = context.user_data.get("selected_quiz_id")
        if not qid:
            context.user_data.pop("awaiting", None)
            await _show_main(update)
            return
        title = await _unique_title(text, exclude_id=qid)
        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == qid))
            if quiz:
                quiz.title = title
        context.user_data.pop("awaiting", None)
        await _show_quiz_menu(update, context)
        return

    # ============================================================
    # 4. Ожидание ввода: ВОПРОСЫ
    # ============================================================
    if awaiting == "add_q_text":
        if not text:
            await update.message.reply_text("Текст вопроса не может быть пустым. Введи текст:")
            return
        if len(text) > 290:
            await update.message.reply_text("Слишком длинный текст (макс. 290 символов). Введи короче:")
            return
        quiz_id = context.user_data.get("selected_quiz_id")
        if not quiz_id:
            context.user_data.pop("awaiting", None)
            await _show_main(update)
            return
        async with session_scope() as s:
            max_pos = await s.scalar(
                select(func.coalesce(func.max(Question.position), -1))
                .where(Question.quiz_id == quiz_id)
            )
            q = Question(
                quiz_id=quiz_id,
                position=(max_pos or 0) + 1,
                text=text,
                duration_seconds=60,
            )
            s.add(q)
            await s.flush()
            new_qid = q.id
        context.user_data.pop("awaiting", None)
        context.user_data["selected_question_id"] = new_qid
        context.user_data["awaiting"] = "wizard_add_option"
        await update.message.reply_text(
            "Вопрос создан. Теперь добавь варианты ответов (от 2 до 10).\n"
            "Введи текст варианта 1:",
            reply_markup=_wizard_options_kb(False),
        )
        return

    if awaiting == "edit_q_text":
        if not text or len(text) > 290:
            await update.message.reply_text("Нужен текст от 1 до 290 символов. Попробуй снова:")
            return
        qid = context.user_data.get("selected_question_id")
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.text = text
        context.user_data.pop("awaiting", None)
        await _show_question_menu(update, context, "✅ Текст вопроса обновлён.")
        return

    if awaiting == "edit_q_image":
        if text in ("", "-", "нет", "удалить"):
            qid = context.user_data.get("selected_question_id")
            async with session_scope() as s:
                q = await s.scalar(select(Question).where(Question.id == qid))
                if q:
                    q.image_url = None
            context.user_data.pop("awaiting", None)
            await _show_question_menu(update, context, "✅ Картинка удалена.")
            return
        ok = await _check_image_url(text)
        qid = context.user_data.get("selected_question_id")
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.image_url = text[:1000]
        context.user_data.pop("awaiting", None)
        warn = "" if ok else "\n⚠️ Ссылка недоступна или не является картинкой — при показе вопрос выйдет без неё."
        await _show_question_menu(update, context, f"✅ Ссылка сохранена.{warn}")
        return

    if awaiting == "edit_q_duration":
        try:
            sec = int(text)
            if not (5 <= sec <= 600):
                raise ValueError
        except ValueError:
            await update.message.reply_text("Введи целое число секунд от 5 до 600:")
            return
        qid = context.user_data.get("selected_question_id")
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.duration_seconds = sec
        context.user_data.pop("awaiting", None)
        await _show_question_menu(update, context, f"✅ Длительность установлена: {sec}с.")
        return

    # ============================================================
    # 5. Ожидание ввода: ОТВЕТЫ
    # ============================================================
    if awaiting == "add_option_text":
        if not text or len(text) > 95:
            await update.message.reply_text("Текст ответа 1–95 символов:")
            return
        qid = context.user_data.get("selected_question_id")
        opts = await _list_options(qid)
        if len(opts) >= 10:
            context.user_data.pop("awaiting", None)
            await _show_question_menu(update, context, "⚠️ Уже 10 вариантов (максимум).")
            return
        async with session_scope() as s:
            max_pos = await s.scalar(
                select(func.coalesce(func.max(QuestionOption.position), -1))
                .where(QuestionOption.question_id == qid)
            )
            o = QuestionOption(
                question_id=qid,
                position=(max_pos or 0) + 1,
                text=text,
                is_correct=False,
            )
            s.add(o)
            await s.flush()
            oid = o.id
        context.user_data.pop("awaiting", None)
        context.user_data["selected_option_id"] = oid
        await _show_option_menu(update, context, "✅ Ответ добавлен.")
        return

    if awaiting == "edit_opt_text":
        if not text or len(text) > 95:
            await update.message.reply_text("Текст ответа 1–95 символов:")
            return
        oid = context.user_data.get("selected_option_id")
        async with session_scope() as s:
            o = await s.scalar(select(QuestionOption).where(QuestionOption.id == oid))
            if o:
                o.text = text
        context.user_data.pop("awaiting", None)
        await _show_option_menu(update, context, "✅ Текст ответа обновлён.")
        return

    # ============================================================
    # 6. Выбор из нумерованного списка
    # ============================================================
    m = re.match(r"^(\d+)\.\s+(.*)$", text)
    if m:
        idx = int(m.group(1))
        ltype = context.user_data.get("list_type")
        ids = context.user_data.get("list_ids") or []
        if 1 <= idx <= len(ids):
            item_id = ids[idx - 1]
            if ltype == "quizzes":
                context.user_data["selected_quiz_id"] = item_id
                context.user_data.pop("selected_question_id", None)
                context.user_data.pop("selected_option_id", None)
                await update.message.reply_text(f"Выбрана викторина {idx}", reply_markup=_quiz_kb())
                await _show_quiz_menu(update, context)
                return
            if ltype == "questions":
                context.user_data["selected_question_id"] = item_id
                context.user_data.pop("selected_option_id", None)
                await update.message.reply_text(f"Выбран вопрос {idx}", reply_markup=_question_kb())
                await _show_question_menu(update, context)
                return
            if ltype == "options":
                context.user_data["selected_option_id"] = item_id
                await update.message.reply_text(f"Выбран ответ {idx}", reply_markup=_option_kb())
                await _show_option_menu(update, context)
                return

    # ============================================================
    # 7. Кнопки навигации списков
    # ============================================================
    if text == BTN_QUIZ_LIST:
        await _show_quiz_list(update, context, 0)
        return

    if text == BTN_QUIZ_ADD:
        context.user_data["awaiting"] = "add_quiz_title"
        await update.message.reply_text("Введи название новой викторины:", reply_markup=_main_kb())
        return

    if text in (BTN_PREV_PAGE, BTN_NEXT_PAGE):
        ltype = context.user_data.get("list_type")
        page = context.user_data.get("list_page", 0)
        page = max(0, page - 1) if text == BTN_PREV_PAGE else page + 1
        if ltype == "quizzes":
            await _show_quiz_list(update, context, page)
        elif ltype == "questions":
            await _show_questions_list(update, context, page)
        elif ltype == "options":
            await _show_options_list(update, context, page)
        return

    # ============================================================
    # 8. Меню викторины
    # ============================================================
    if text == BTN_Q_QUESTIONS:
        await _show_questions_list(update, context, 0)
        return

    if text == BTN_Q_ADD_QUESTION:
        if not context.user_data.get("selected_quiz_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "add_q_text"
        await update.message.reply_text("Введи текст вопроса (до 290 символов):")
        return

    if text == BTN_Q_RENAME:
        if not context.user_data.get("selected_quiz_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "rename_quiz_title"
        await update.message.reply_text("Введи новое название викторины:")
        return

    if text == BTN_Q_DELETE:
        qid = context.user_data.get("selected_quiz_id")
        if qid:
            async with session_scope() as s:
                await s.execute(delete(Question).where(Question.quiz_id == qid))
                await s.execute(delete(Quiz).where(Quiz.id == qid))
            context.user_data.pop("selected_quiz_id", None)
            await update.message.reply_text("🗑 Викторина удалена.", reply_markup=_main_kb())
        else:
            await _show_main(update)
        return

    if text == BTN_Q_START:
        await update.message.reply_text(
            "Запуск из ЛС будет подключён на следующем шаге.",
            reply_markup=_quiz_kb(),
        )
        return

    # ============================================================
    # 9. Меню вопроса
    # ============================================================
    if text == BTN_QN_OPTIONS:
        await _show_options_list(update, context, 0)
        return

    if text == BTN_QN_ADD_OPTION:
        qid = context.user_data.get("selected_question_id")
        if not qid:
            await _show_main(update)
            return
        opts = await _list_options(qid)
        if len(opts) >= 10:
            await update.message.reply_text("Достигнут максимум 10 вариантов.", reply_markup=_question_kb())
            return
        context.user_data["awaiting"] = "add_option_text"
        await update.message.reply_text("Введи текст нового ответа (1–95 символов):")
        return

    if text == BTN_QN_EDIT_TEXT:
        if not context.user_data.get("selected_question_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "edit_q_text"
        await update.message.reply_text("Введи новый текст вопроса (1–290 символов):")
        return

    if text == BTN_QN_EDIT_IMAGE:
        if not context.user_data.get("selected_question_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "edit_q_image"
        await update.message.reply_text(
            "Пришли URL картинки (http/https).\n"
            "Для удаления картинки отправь «-» или «нет»."
        )
        return

    if text == BTN_QN_EDIT_DURATION:
        if not context.user_data.get("selected_question_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "edit_q_duration"
        await update.message.reply_text(
            "Введи длительность до закрытия приёма ответов на вопрос (в секундах, 5–600):"
        )
        return

    if text == BTN_QN_DELETE:
        qid = context.user_data.get("selected_question_id")
        if qid:
            async with session_scope() as s:
                await s.execute(delete(QuestionOption).where(QuestionOption.question_id == qid))
                await s.execute(delete(Question).where(Question.id == qid))
            context.user_data.pop("selected_question_id", None)
            await _show_quiz_menu(update, context)
        else:
            await _show_quiz_menu(update, context)
        return

    # ============================================================
    # 10. Меню ответа
    # ============================================================
    if text == BTN_OPT_EDIT_TEXT:
        if not context.user_data.get("selected_option_id"):
            await _show_main(update)
            return
        context.user_data["awaiting"] = "edit_opt_text"
        await update.message.reply_text("Введи новый текст ответа (1–95 символов):")
        return

    if text == BTN_OPT_SET_CORRECT:
        oid = context.user_data.get("selected_option_id")
        o = await _get_option(oid) if oid else None
        if not o:
            await _show_main(update)
            return
        async with session_scope() as s:
            await s.execute(
                QuestionOption.__table__.update()
                .where(QuestionOption.question_id == o.question_id)
                .values(is_correct=False)
            )
            row = await s.scalar(select(QuestionOption).where(QuestionOption.id == oid))
            if row:
                row.is_correct = True
        await _show_option_menu(update, context, "✅ Ответ назначен правильным.")
        return

    if text == BTN_OPT_SET_WRONG:
        oid = context.user_data.get("selected_option_id")
        o = await _get_option(oid) if oid else None
        if not o:
            await _show_main(update)
            return
        if o.is_correct:
            opts = await _list_options(o.question_id)
            other_correct = any(x.is_correct and x.id != o.id for x in opts)
            if not other_correct:
                await update.message.reply_text(
                    "У вопроса должен быть ровно один правильный ответ. "
                    "Сначала назначь правильным другой вариант.",
                    reply_markup=_option_kb(),
                )
                return
        async with session_scope() as s:
            row = await s.scalar(select(QuestionOption).where(QuestionOption.id == oid))
            if row:
                row.is_correct = False
        await _show_option_menu(update, context, "✅ Ответ отмечен как неправильный.")
        return

    if text == BTN_OPT_DELETE:
        oid = context.user_data.get("selected_option_id")
        o = await _get_option(oid) if oid else None
        if o:
            opts = await _list_options(o.question_id)
            if len(opts) <= 2:
                await update.message.reply_text(
                    "Нельзя удалить ответ: должно остаться минимум 2 варианта.",
                    reply_markup=_option_kb(),
                )
                return
            async with session_scope() as s:
                await s.execute(delete(QuestionOption).where(QuestionOption.id == oid))
            context.user_data.pop("selected_option_id", None)
            await _show_question_menu(update, context, "🗑 Ответ удалён.")
        else:
            await _show_question_menu(update, context)
        return


def register_private_handlers(app: Application) -> None:
    app.add_handler(
        CommandHandler("start", cmd_start_private, filters=filters.ChatType.PRIVATE)
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
            on_private_text,
        )
    )
