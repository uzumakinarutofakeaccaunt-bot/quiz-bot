import math
import re

import aiohttp
from sqlalchemy import delete, func, select
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

from db import (
    ChatRegistry, ChatTopic, Question, QuestionOption, Quiz, UserState,
    session_scope,
)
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

BTN_IMPORT_QUESTIONS = "📥 Загрузить вопросы из файла"
BTN_IMPORT_OPTIONS = "📥 Загрузить ответы из файла"

BTN_LAUNCH_GO = "▶️ Начать"
BTN_LAUNCH_CANCEL = "❌ Отмена"

MENU_BUTTONS = {
    BTN_QUIZ_LIST, BTN_QUIZ_ADD,
    BTN_Q_QUESTIONS, BTN_Q_ADD_QUESTION, BTN_Q_START, BTN_Q_RENAME, BTN_Q_DELETE,
    BTN_QN_OPTIONS, BTN_QN_ADD_OPTION, BTN_QN_EDIT_TEXT,
    BTN_QN_EDIT_IMAGE, BTN_QN_EDIT_DURATION, BTN_QN_DELETE,
    BTN_OPT_EDIT_TEXT, BTN_OPT_SET_CORRECT, BTN_OPT_SET_WRONG, BTN_OPT_DELETE,
    BTN_BACK, BTN_MAIN, BTN_PREV_PAGE, BTN_NEXT_PAGE,
    BTN_FINISH_OPTIONS, BTN_ADD_MORE_OPTIONS,
    BTN_IMPORT_QUESTIONS, BTN_IMPORT_OPTIONS,
    BTN_LAUNCH_GO, BTN_LAUNCH_CANCEL,
}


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
            [KeyboardButton(BTN_IMPORT_QUESTIONS), KeyboardButton(BTN_Q_DELETE)],
            [KeyboardButton(BTN_QUIZ_LIST), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


def _question_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_QN_OPTIONS), KeyboardButton(BTN_QN_ADD_OPTION)],
            [KeyboardButton(BTN_IMPORT_OPTIONS)],
            [KeyboardButton(BTN_QN_EDIT_TEXT)],
            [KeyboardButton(BTN_QN_EDIT_IMAGE)],
            [KeyboardButton(BTN_QN_EDIT_DURATION)],
            [KeyboardButton(BTN_QN_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_Q_QUESTIONS), KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


def _option_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_OPT_EDIT_TEXT)],
            [KeyboardButton(BTN_OPT_SET_CORRECT), KeyboardButton(BTN_OPT_SET_WRONG)],
            [KeyboardButton(BTN_OPT_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_QN_OPTIONS), KeyboardButton(BTN_MAIN)],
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


def _launch_confirm_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_LAUNCH_GO), KeyboardButton(BTN_LAUNCH_CANCEL)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


async def _load_state(tg_id: int) -> dict:
    async with session_scope() as s:
        row = await s.scalar(select(UserState).where(UserState.tg_id == tg_id))
        if row is None:
            row = UserState(tg_id=tg_id, list_ids="", list_page=0)
            s.add(row)
            await s.flush()
            return {
                "selected_quiz_id": None,
                "selected_question_id": None,
                "selected_option_id": None,
                "awaiting": None,
                "list_type": None,
                "list_ids": [],
                "list_page": 0,
                "target_chat_id": None,
                "target_thread_id": None,
            }
        ids = []
        if row.list_ids:
            ids = [int(x) for x in row.list_ids.split(",") if x.strip().isdigit()]
        return {
            "selected_quiz_id": row.selected_quiz_id,
            "selected_question_id": row.selected_question_id,
            "selected_option_id": row.selected_option_id,
            "awaiting": row.awaiting,
            "list_type": row.list_type,
            "list_ids": ids,
            "list_page": row.list_page or 0,
            "target_chat_id": row.target_chat_id,
            "target_thread_id": row.target_thread_id,
        }


async def _save_state(tg_id: int, **kwargs) -> None:
    async with session_scope() as s:
        row = await s.scalar(select(UserState).where(UserState.tg_id == tg_id))
        if row is None:
            row = UserState(tg_id=tg_id, list_ids="", list_page=0)
            s.add(row)
        for k, v in kwargs.items():
            if k == "list_ids":
                row.list_ids = ",".join(str(i) for i in (v or []))
            else:
                setattr(row, k, v)
        row.updated_at = func.now()


async def _clear_quiz_state(tg_id: int) -> None:
    await _save_state(
        tg_id,
        selected_quiz_id=None,
        selected_question_id=None,
        selected_option_id=None,
        awaiting=None,
        list_type=None,
        list_ids=[],
        list_page=0,
        target_chat_id=None,
        target_thread_id=None,
    )


async def _recover_unfinished_question(tg_id: int) -> int | None:
    async with session_scope() as s:
        q_ids = (
            await s.execute(select(Question.id).order_by(Question.id.desc()))
        ).scalars().all()
        for qid in q_ids:
            opts = (
                await s.execute(
                    select(QuestionOption).where(QuestionOption.question_id == qid)
                )
            ).scalars().all()
            if len(opts) < 2:
                continue
            if not any(o.is_correct for o in opts):
                return qid
    return None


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


async def _get_quiz(quiz_id: int | None) -> Quiz | None:
    if not quiz_id:
        return None
    async with session_scope() as s:
        return await s.scalar(select(Quiz).where(Quiz.id == quiz_id))


async def _get_question(qid: int | None) -> Question | None:
    if not qid:
        return None
    async with session_scope() as s:
        return await s.scalar(select(Question).where(Question.id == qid))


async def _get_option(oid: int | None) -> QuestionOption | None:
    if not oid:
        return None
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


async def _count_valid_questions(quiz_id: int) -> int:
    questions = await _list_questions(quiz_id)
    valid = 0
    for q in questions:
        opts = await _list_options(q.id)
        if 2 <= len(opts) <= 10 and sum(1 for o in opts if o.is_correct) == 1:
            valid += 1
    return valid


async def _show_main(update: Update, tg_id: int) -> None:
    await _clear_quiz_state(tg_id)
    await update.effective_message.reply_text("Главное меню:", reply_markup=_main_kb())


async def _show_quiz_menu(update: Update, tg_id: int, prefix: str = "") -> None:
    state = await _load_state(tg_id)
    quiz = await _get_quiz(state["selected_quiz_id"])
    if not quiz:
        await _show_main(update, tg_id)
        return
    async with session_scope() as s:
        qcnt = await s.scalar(
            select(func.count(Question.id)).where(Question.quiz_id == quiz.id)
        )
    text = (f"{prefix}\n\n" if prefix else "") + (
        f"Викторина «{quiz.title}»\nВопросов: {qcnt}"
    )
    await update.effective_message.reply_text(text, reply_markup=_quiz_kb())


async def _show_question_menu(update: Update, tg_id: int, prefix: str = "") -> None:
    state = await _load_state(tg_id)
    q = await _get_question(state["selected_question_id"])
    if not q:
        await _save_state(tg_id, selected_question_id=None, selected_option_id=None)
        await _show_quiz_menu(update, tg_id)
        return
    opts = await _list_options(q.id)
    text = (f"{prefix}\n\n" if prefix else "") + (
        f"Вопрос: {q.text}\n"
        f"Длительность: {q.duration_seconds}с\n"
        f"Картинка: {q.image_url or 'нет'}\n"
        f"Ответов: {len(opts)}"
    )
    await update.effective_message.reply_text(text, reply_markup=_question_kb())


async def _show_option_menu(update: Update, tg_id: int, prefix: str = "") -> None:
    state = await _load_state(tg_id)
    o = await _get_option(state["selected_option_id"])
    if not o:
        await _save_state(tg_id, selected_option_id=None)
        await _show_question_menu(update, tg_id)
        return
    text = (f"{prefix}\n\n" if prefix else "") + (
        f"Ответ: {o.text}\n"
        f"Правильный: {'да' if o.is_correct else 'нет'}"
    )
    await update.effective_message.reply_text(text, reply_markup=_option_kb())


async def _show_quiz_list(update: Update, tg_id: int, page: int = 0) -> None:
    quizzes = await _list_quizzes()
    if not quizzes:
        await _save_state(tg_id, list_type=None, list_ids=[], list_page=0)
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

    await _save_state(
        tg_id,
        list_type="quizzes",
        list_ids=[q.id for q in chunk],
        list_page=page,
    )
    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужную викторину из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _show_questions_list(update: Update, tg_id: int, page: int = 0) -> None:
    state = await _load_state(tg_id)
    quiz_id = state["selected_quiz_id"]
    if not quiz_id:
        await _show_main(update, tg_id)
        return

    questions = await _list_questions(quiz_id)
    if not questions:
        await _save_state(tg_id, list_type=None, list_ids=[], list_page=0)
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

    await _save_state(
        tg_id,
        list_type="questions",
        list_ids=[q.id for q in chunk],
        list_page=page,
    )
    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужный вопрос из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _show_options_list(update: Update, tg_id: int, page: int = 0) -> None:
    state = await _load_state(tg_id)
    qid = state["selected_question_id"]
    if not qid:
        await _show_main(update, tg_id)
        return

    options = await _list_options(qid)
    if not options:
        await _save_state(tg_id, list_type=None, list_ids=[], list_page=0)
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

    await _save_state(
        tg_id,
        list_type="options",
        list_ids=[o.id for o in chunk],
        list_page=page,
    )
    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужный ответ из списка:\n"
        f"(страница {page + 1}/{total_pages})",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _show_launch_groups(update: Update, tg_id: int) -> None:
    async with session_scope() as s:
        groups = (
            await s.execute(
                select(ChatRegistry)
                .where(
                    ChatRegistry.is_active == True,
                    ChatRegistry.chat_type.in_(["group", "supergroup"]),
                )
                .order_by(ChatRegistry.chat_id)
            )
        ).scalars().all()

    if not groups:
        await update.effective_message.reply_text(
            "Добавьте бота в группу.",
            reply_markup=_quiz_kb(),
        )
        return

    if len(groups) == 1:
        await _proceed_after_group_selected(update, tg_id, groups[0].chat_id)
        return

    total = len(groups)
    rows = []
    for i, g in enumerate(groups[:PAGE_SIZE], start=1):
        title = g.title or f"Группа {g.chat_id}"
        rows.append([KeyboardButton(f"{i}. {title}"[:64])])
    rows.append([KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)])

    await _save_state(
        tg_id,
        awaiting="launch_pick_group",
        list_type="launch_groups",
        list_ids=[g.chat_id for g in groups[:PAGE_SIZE]],
        list_page=0,
        target_chat_id=None,
        target_thread_id=None,
    )
    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать группу для запуска викторины:",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
    )


async def _proceed_after_group_selected(update: Update, tg_id: int, chat_id: int) -> None:
    async with session_scope() as s:
        chat = await s.scalar(select(ChatRegistry).where(ChatRegistry.chat_id == chat_id))
        topics = (
            await s.execute(
                select(ChatTopic)
                .where(ChatTopic.chat_id == chat_id)
                .order_by(ChatTopic.thread_id)
            )
        ).scalars().all()

    chat_title = chat.title if chat else str(chat_id)

    if topics:
        rows = []
        ids = [0]
        rows.append([KeyboardButton("1. Основной чат (без темы)")])
        for i, t in enumerate(topics[:PAGE_SIZE - 1], start=2):
            tname = t.name or f"Тема {t.thread_id}"
            rows.append([KeyboardButton(f"{i}. {tname}"[:64])])
            ids.append(t.thread_id)
        rows.append([KeyboardButton(BTN_LAUNCH_CANCEL)])

        await _save_state(
            tg_id,
            awaiting="launch_pick_topic",
            list_type="launch_topics",
            list_ids=ids,
            list_page=0,
            target_chat_id=chat_id,
            target_thread_id=None,
        )
        await update.effective_message.reply_text(
            f"Группа: «{chat_title}».\nВыбери тему для запуска:",
            reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True),
        )
        return

    await _show_launch_confirm(update, tg_id, chat_id, None, chat_title)


async def _show_launch_confirm(update: Update, tg_id: int, chat_id: int,
                               thread_id: int | None, chat_title: str | None = None) -> None:
    state = await _load_state(tg_id)
    quiz = await _get_quiz(state["selected_quiz_id"])
    if not quiz:
        await _show_main(update, tg_id)
        return

    valid_cnt = await _count_valid_questions(quiz.id)
    if valid_cnt == 0:
        await update.effective_message.reply_text(
            "В викторине нет готовых вопросов (нужно 2–10 вариантов и один правильный).",
            reply_markup=_quiz_kb(),
        )
        return

    if chat_title is None:
        async with session_scope() as s:
            c = await s.scalar(select(ChatRegistry).where(ChatRegistry.chat_id == chat_id))
            chat_title = c.title if c else str(chat_id)

    await _save_state(
        tg_id,
        awaiting="launch_confirm",
        target_chat_id=chat_id,
        target_thread_id=thread_id,
        list_type=None,
        list_ids=[],
    )
    await update.effective_message.reply_text(
        f"Группа: «{chat_title}»\n"
        f"Начать «{quiz.title}»?\nВопросов: {valid_cnt}",
        reply_markup=_launch_confirm_kb(),
    )


async def cmd_start_private(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    await _clear_quiz_state(update.effective_user.id)
    await update.effective_message.reply_text(
        "👋 Привет! Это кабинет управления викторинами.\nВыбери действие в меню ниже:",
        reply_markup=_main_kb(),
    )


async def on_private_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return

    await ensure_user(update.effective_user)
    tg_id = update.effective_user.id
    doc = update.message.document
    if not doc:
        return

    state = await _load_state(tg_id)
    awaiting = state["awaiting"]

    if awaiting not in ("import_questions_file", "import_options_file"):
        await update.message.reply_text(
            "Сейчас загрузка файла не ожидается. Выбери пункт «Загрузить ... из файла» в меню."
        )
        return

    if doc.file_size and doc.file_size > 2 * 1024 * 1024:
        await update.message.reply_text("Файл слишком большой (макс. 2 МБ).")
        return

    fname = (doc.file_name or "").lower()
    if not (fname.endswith(".txt") or fname.endswith(".csv")):
        await update.message.reply_text("Поддерживаются только файлы .txt и .csv.")
        return

    file = await doc.get_file()
    data = await file.download_as_bytearray()
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = bytes(data).decode("cp1251")
        except Exception:
            await update.message.reply_text("Не удалось прочитать файл. Сохрани его в кодировке UTF-8.")
            return

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        await update.message.reply_text("Файл пустой.")
        return

    if awaiting == "import_questions_file":
        quiz_id = state["selected_quiz_id"]
        if not quiz_id:
            await _show_main(update, tg_id)
            return
        for idx,
