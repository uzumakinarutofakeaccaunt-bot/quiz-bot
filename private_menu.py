import csv
import io
import math
import re

import aiohttp
from openpyxl import load_workbook
from sqlalchemy import delete, func, select
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

from db import (
    ChatRegistry, ChatTopic, Question, QuestionOption, Quiz, UserState,
    is_editor, session_scope,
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


def _decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "utf-8"):
        try:
            s = data.decode(enc)
            if any('А' <= ch <= 'я' or ch in 'Ёё' for ch in s) or len(s) < 50:
                return s
        except Exception:
            pass

    candidates = []
    for enc in ("cp1251", "cp866"):
        try:
            s = data.decode(enc)
            cyr = sum(1 for ch in s if 'А' <= ch <= 'я' or ch in 'Ёё')
            weird = sum(1 for ch in s if ch in '©®Є¬Ќ¤¦')
            candidates.append((cyr - weird * 3, s))
        except Exception:
            pass

    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]
    raise ValueError("Не удалось определить кодировку файла.")


def _fix_broken_quotes(s: str) -> str:
    s = re.sub(
        r'(^|[^А-Яа-яЁёA-Za-z0-9])\?([^?]+)\?\?',
        r'\1«\2»?',
        s,
    )
    s = re.sub(
        r'(^|[^А-Яа-яЁёA-Za-z0-9])\?([^?]+)\?',
        r'\1«\2»',
        s,
    )
    return s


def _parse_structured_rows(rows: list[list[str]]) -> list[dict]:
    if not rows:
        return []

    header = [str(c).strip().lower() if c is not None else "" for c in rows[0]]
    if "question" not in header or "correct" not in header:
        return []

    q_idx = header.index("question")
    c_idx = header.index("correct")

    opt_indices = []
    for i, h in enumerate(header):
        if i == q_idx or i == c_idx:
            continue
        if h.startswith("option") or h.startswith("вариант") or h.startswith("ответ"):
            opt_indices.append(i)
    if not opt_indices:
        for i in range(len(header)):
            if i not in (q_idx, c_idx):
                opt_indices.append(i)

    result = []
    for row in rows[1:]:
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        raw_q = str(row[q_idx]).strip() if q_idx < len(row) and row[q_idx] is not None else ""
        q_text = _fix_broken_quotes(raw_q)
        if not q_text:
            continue
        opts = []
        for oi in opt_indices:
            if oi < len(row) and row[oi] is not None and str(row[oi]).strip() != "":
                opts.append(_fix_broken_quotes(str(row[oi]).strip()))
        if len(opts) < 2 or len(opts) > 10:
            raise ValueError(f"Вопрос «{q_text[:40]}…»: должно быть от 2 до 10 вариантов ответа.")
        if len(q_text) > 290:
            raise ValueError(f"Вопрос «{q_text[:40]}…» слишком длинный (макс. 290).")
        for o in opts:
            if len(o) > 95:
                raise ValueError(f"Вариант «{o[:40]}…» слишком длинный (макс. 95).")

        try:
            correct_num = int(str(row[c_idx]).strip())
        except Exception:
            raise ValueError(f"Вопрос «{q_text[:40]}…»: в колонке correct должно быть число 1–{len(opts)}.")
        if not (1 <= correct_num <= len(opts)):
            raise ValueError(f"Вопрос «{q_text[:40]}…»: correct={correct_num} вне диапазона 1–{len(opts)}.")

        result.append({
            "text": q_text[:290],
            "options": [
                {"text": o[:95], "is_correct": (idx + 1 == correct_num)}
                for idx, o in enumerate(opts)
            ],
        })
    return result


def _parse_file_questions(filename: str, data: bytes) -> list[dict]:
    fname = (filename or "").lower()

    if fname.endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
        parsed = _parse_structured_rows(rows)
        if not parsed:
            raise ValueError("В XLSX не найдены колонки question, option1..., correct.")
        return parsed

    text = _decode_bytes(data)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Файл пустой.")

    first = lines[0]
    if ";" in first or ("," in first and ("question" in first.lower() or "correct" in first.lower())):
        delim = ";" if ";" in first else ","
        rows = list(csv.reader(lines, delimiter=delim))
        if "question" in [str(c).strip().lower() for c in rows[0]]:
            parsed = _parse_structured_rows(rows)
            if parsed:
                return parsed

    # Простой режим по ТЗ: 1 строка = текст вопроса
    result = []
    for idx, ln in enumerate(lines, start=1):
        s = _fix_broken_quotes(ln.strip())
        if len(s) > 290:
            raise ValueError(f"Строка {idx}: слишком длинный текст вопроса (макс. 290).")
        result.append({"text": s, "options": []})
    return result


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
    if not is_editor(update.effective_user.id):
        await update.effective_message.reply_text(
            "Доступ к управлению викторинами ограничен. Обратитесь к владельцу бота."
        )
        return

    await ensure_user(update.effective_user)
    await _clear_quiz_state(update.effective_user.id)
    await update.effective_message.reply_text(
        "👋 Привет! Это кабинет управления викторинами.\nВыбери действие в меню ниже:",
        reply_markup=_main_kb(),
    )


async def on_private_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return
    if not is_editor(update.effective_user.id):
        await update.effective_message.reply_text(
            "Доступ к управлению викторинами ограничен."
        )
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
    if awaiting == "import_questions_file":
        if not (fname.endswith(".txt") or fname.endswith(".csv") or fname.endswith(".xlsx")):
            await update.message.reply_text("Поддерживаются .txt, .csv и .xlsx.")
            return
    else:
        if not (fname.endswith(".txt") or fname.endswith(".csv")):
            await update.message.reply_text("Поддерживаются только файлы .txt и .csv.")
            return

    file = await doc.get_file()
    data = bytes(await file.download_as_bytearray())

    if awaiting == "import_questions_file":
        quiz_id = state["selected_quiz_id"]
        if not quiz_id:
            await _show_main(update, tg_id)
            return
        try:
            parsed = _parse_file_questions(doc.file_name or "", data)
        except Exception as e:
            await update.message.reply_text(f"❌ Ошибка файла: {e}")
            return

        async with session_scope() as s:
            max_pos = await s.scalar(
                select(func.coalesce(func.max(Question.position), -1))
                .where(Question.quiz_id == quiz_id)
            )
            base_pos = (max_pos or 0) + 1
            for i, item in enumerate(parsed):
                q = Question(
                    quiz_id=quiz_id,
                    position=base_pos + i,
                    text=item["text"],
                    duration_seconds=60,
                )
                s.add(q)
                await s.flush()
                for oi, opt in enumerate(item.get("options") or []):
                    s.add(QuestionOption(
                        question_id=q.id,
                        position=oi,
                        text=opt["text"],
                        is_correct=bool(opt["is_correct"]),
                    ))

        await _save_state(tg_id, awaiting=None)
        with_opts = sum(1 for x in parsed if x.get("options"))
        if with_opts:
            await update.message.reply_text(
                f"✅ Загружено вопросов: {len(parsed)} (с вариантами ответа: {with_opts})."
            )
        else:
            await update.message.reply_text(
                f"✅ Загружено вопросов: {len(parsed)}. Добавь варианты в каждом вопросе через меню вопроса."
            )
        await _show_quiz_menu(update, tg_id)
        return

    # import_options_file
    qid = state["selected_question_id"]
    if not qid:
        await _show_main(update, tg_id)
        return
    try:
        text = _decode_bytes(data)
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")
        return

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        await update.message.reply_text("Файл пустой.")
        return

    opts: list[tuple[str, bool]] = []
    for idx, ln in enumerate(lines, start=1):
        is_correct = False
        raw = ln
        if raw.startswith("+"):
            is_correct = True
            raw = raw[1:].strip()
        raw = _fix_broken_quotes(raw)
        if not raw:
            await update.message.reply_text(f"Строка {idx}: пустой текст варианта ответа.")
            return
        if len(raw) > 95:
            await update.message.reply_text(f"Строка {idx}: слишком длинный вариант (макс. 95).")
            return
        opts.append((raw, is_correct))

    if not (2 <= len(opts) <= 10):
        await update.message.reply_text(f"Нужно от 2 до 10 вариантов ответа. В файле: {len(opts)}.")
        return
    if sum(1 for _, c in opts if c) != 1:
        await update.message.reply_text(
            "Нужен ровно один правильный вариант (отметь его знаком «+» в начале строки)."
        )
        return

    async with session_scope() as s:
        await s.execute(delete(QuestionOption).where(QuestionOption.question_id == qid))
        for i, (otext, is_corr) in enumerate(opts):
            s.add(QuestionOption(
                question_id=qid,
                position=i,
                text=otext,
                is_correct=is_corr,
            ))

    await _save_state(tg_id, awaiting=None)
    await update.message.reply_text(f"✅ Загружено ответов: {len(opts)}.")
    await _show_question_menu(update, tg_id)


async def on_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return
    if not is_editor(update.effective_user.id):
        await update.effective_message.reply_text(
            "Доступ к управлению викторинами ограничен."
        )
        return

    await ensure_user(update.effective_user)
    tg_id = update.effective_user.id
    text = (update.message.text or "").strip()

    state = await _load_state(tg_id)
    awaiting = state["awaiting"]

    if text == BTN_MAIN:
        await _show_main(update, tg_id)
        return

    if text == BTN_BACK:
        await _save_state(tg_id, awaiting=None, target_chat_id=None, target_thread_id=None)
        if state["selected_option_id"]:
            await _save_state(tg_id, selected_option_id=None)
            await _show_question_menu(update, tg_id)
            return
        if state["selected_question_id"]:
            await _save_state(tg_id, selected_question_id=None, selected_option_id=None)
            await _show_quiz_menu(update, tg_id)
            return
        if state["selected_quiz_id"]:
            await _show_quiz_menu(update, tg_id)
            return
        await _show_main(update, tg_id)
        return

    if awaiting is not None and text in MENU_BUTTONS:
        await _save_state(tg_id, awaiting=None)
        awaiting = None
        state["awaiting"] = None

    if text == BTN_LAUNCH_GO:
        if state["target_chat_id"]:
            quiz_id = state["selected_quiz_id"]
            target_chat_id = state["target_chat_id"]
            target_thread_id = state["target_thread_id"]
            quiz = await _get_quiz(quiz_id)
            if not quiz:
                await _show_main(update, tg_id)
                return
            from game import start_quiz_game
            ok, err = await start_quiz_game(
                context, quiz_id, target_chat_id, target_thread_id, tg_id
            )
            if ok:
                await _save_state(tg_id, awaiting=None, target_chat_id=None, target_thread_id=None)
                await update.message.reply_text(
                    f"✅ Викторина «{quiz.title}» запущена.",
                    reply_markup=_quiz_kb(),
                )
            else:
                await update.message.reply_text(f"❌ {err}", reply_markup=_quiz_kb())
        else:
            await _show_main(update, tg_id)
        return

    if text == BTN_LAUNCH_CANCEL:
        await _save_state(tg_id, awaiting=None, target_chat_id=None, target_thread_id=None)
        await _show_quiz_menu(update, tg_id)
        return

    if text in (BTN_ADD_MORE_OPTIONS, BTN_FINISH_OPTIONS):
        qid = state["selected_question_id"]
        if not qid:
            recovered = await _recover_unfinished_question(tg_id)
            if recovered:
                qid = recovered
                await _save_state(tg_id, selected_question_id=qid)
                state["selected_question_id"] = qid

        if not qid:
            await _show_main(update, tg_id)
            return

        opts = await _list_options(qid)

        if text == BTN_ADD_MORE_OPTIONS:
            if len(opts) >= 10:
                await update.message.reply_text(
                    "Достигнут максимум 10 вариантов.",
                    reply_markup=_wizard_options_kb(True),
                )
                return
            await _save_state(tg_id, awaiting="wizard_add_option")
            await update.message.reply_text(
                "Введи текст следующего варианта:",
                reply_markup=_wizard_options_kb(len(opts) >= 2),
            )
            return

        await _save_state(tg_id, awaiting=None)
        if len(opts) < 2:
            await _save_state(tg_id, awaiting="wizard_add_option")
            await update.message.reply_text(
                "Нужно минимум 2 варианта ответа. Добавь ещё вариант:",
                reply_markup=_wizard_options_kb(False),
            )
            return

        await update.message.reply_text(
            "✅ Варианты сохранены. Теперь выбери правильный ответ из списка:"
        )
        await _show_options_list(update, tg_id, 0)
        return

    if awaiting == "wizard_add_option":
        if len(text) == 0 or len(text) > 95:
            await update.message.reply_text(
                "Текст ответа должен быть от 1 до 95 символов. Попробуй снова:",
                reply_markup=_wizard_options_kb(False),
            )
            return

        qid = state["selected_question_id"]
        if not qid:
            recovered = await _recover_unfinished_question(tg_id)
            if recovered:
                qid = recovered
                await _save_state(tg_id, selected_question_id=qid)
            else:
                await _show_main(update, tg_id)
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

    if awaiting == "add_quiz_title":
        title = await _unique_title(text)
        async with session_scope() as s:
            quiz = Quiz(title=title, created_by_tg_id=tg_id)
            s.add(quiz)
            await s.flush()
            qid = quiz.id
        await _save_state(
            tg_id,
            awaiting=None,
            selected_quiz_id=qid,
            selected_question_id=None,
            selected_option_id=None,
            list_type=None,
            list_ids=[],
            list_page=0,
            target_chat_id=None,
            target_thread_id=None,
        )
        await _show_quiz_menu(update, tg_id)
        return

    if awaiting == "rename_quiz_title":
        qid = state["selected_quiz_id"]
        if not qid:
            await _show_main(update, tg_id)
            return
        title = await _unique_title(text, exclude_id=qid)
        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == qid))
            if quiz:
                quiz.title = title
        await _save_state(tg_id, awaiting=None)
        await _show_quiz_menu(update, tg_id, f"✅ Новое название: «{title}»")
        return

    if awaiting == "add_q_text":
        if not text:
            await update.message.reply_text("Текст вопроса не может быть пустым. Введи текст:")
            return
        if len(text) > 290:
            await update.message.reply_text("Слишком длинный текст (макс. 290 символов). Введи короче:")
            return
        quiz_id = state["selected_quiz_id"]
        if not quiz_id:
            await _show_main(update, tg_id)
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
        await _save_state(
            tg_id,
            awaiting="wizard_add_option",
            selected_question_id=new_qid,
            selected_option_id=None,
            list_type=None,
            list_ids=[],
            list_page=0,
        )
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
        qid = state["selected_question_id"]
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.text = text
        await _save_state(tg_id, awaiting=None)
        await _show_question_menu(update, tg_id, "✅ Текст вопроса обновлён.")
        return

    if awaiting == "edit_q_image":
        qid = state["selected_question_id"]
        if not qid:
            await _show_main(update, tg_id)
            return
        if text in ("", "-", "нет", "удалить"):
            async with session_scope() as s:
                q = await s.scalar(select(Question).where(Question.id == qid))
                if q:
                    q.image_url = None
            await _save_state(tg_id, awaiting=None)
            await _show_question_menu(update, tg_id, "✅ Картинка удалена.")
            return
        ok = await _check_image_url(text)
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.image_url = text[:1000]
        await _save_state(tg_id, awaiting=None)
        warn = "" if ok else "\n⚠️ Ссылка недоступна или не является картинкой — при показе вопрос выйдет без неё."
        await _show_question_menu(update, tg_id, f"✅ Ссылка сохранена.{warn}")
        return

    if awaiting == "edit_q_duration":
        try:
            sec = int(text)
            if not (5 <= sec <= 600):
                raise ValueError
        except ValueError:
            await update.message.reply_text("Введи целое число секунд от 5 до 600:")
            return
        qid = state["selected_question_id"]
        async with session_scope() as s:
            q = await s.scalar(select(Question).where(Question.id == qid))
            if q:
                q.duration_seconds = sec
        await _save_state(tg_id, awaiting=None)
        await _show_question_menu(update, tg_id, f"✅ Длительность установлена: {sec}с.")
        return

    if awaiting == "add_option_text":
        if not text or len(text) > 95:
            await update.message.reply_text("Текст ответа 1–95 символов:")
            return
        qid = state["selected_question_id"]
        opts = await _list_options(qid)
        if len(opts) >= 10:
            await _save_state(tg_id, awaiting=None)
            await _show_question_menu(update, tg_id, "⚠️ Уже 10 вариантов (максимум).")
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
        await _save_state(
            tg_id,
            awaiting=None,
            selected_option_id=oid,
        )
        await _show_option_menu(update, tg_id, "✅ Ответ добавлен.")
        return

    if awaiting == "edit_opt_text":
        if not text or len(text) > 95:
            await update.message.reply_text("Текст ответа 1–95 символов:")
            return
        oid = state["selected_option_id"]
        async with session_scope() as s:
            o = await s.scalar(select(QuestionOption).where(QuestionOption.id == oid))
            if o:
                o.text = text
        await _save_state(tg_id, awaiting=None)
        await _show_option_menu(update, tg_id, "✅ Текст ответа обновлён.")
        return

    m = re.match(r"^(\d+)\.\s+(.*)$", text)
    if m:
        idx = int(m.group(1))
        ltype = state["list_type"]
        ids = state["list_ids"] or []
        if 1 <= idx <= len(ids):
            item_id = ids[idx - 1]
            if ltype == "quizzes":
                await _save_state(
                    tg_id,
                    selected_quiz_id=item_id,
                    selected_question_id=None,
                    selected_option_id=None,
                    list_type=None,
                    list_ids=[],
                )
                await update.message.reply_text(f"Выбрана викторина {idx}", reply_markup=_quiz_kb())
                await _show_quiz_menu(update, tg_id)
                return
            if ltype == "questions":
                await _save_state(
                    tg_id,
                    selected_question_id=item_id,
                    selected_option_id=None,
                    list_type=None,
                    list_ids=[],
                )
                await update.message.reply_text(f"Выбран вопрос {idx}", reply_markup=_question_kb())
                await _show_question_menu(update, tg_id)
                return
            if ltype == "options":
                await _save_state(
                    tg_id,
                    selected_option_id=item_id,
                    list_type=None,
                    list_ids=[],
                )
                await update.message.reply_text(f"Выбран ответ {idx}", reply_markup=_option_kb())
                await _show_option_menu(update, tg_id)
                return
            if ltype == "launch_groups":
                await update.message.reply_text(f"Выбрана группа {idx}")
                await _proceed_after_group_selected(update, tg_id, item_id)
                return
            if ltype == "launch_topics":
                thread_id = None if item_id == 0 else item_id
                await update.message.reply_text(f"Выбрана тема {idx}")
                await _show_launch_confirm(
                    update, tg_id, state["target_chat_id"], thread_id
                )
                return

    if text == BTN_QUIZ_LIST:
        await _show_quiz_list(update, tg_id, 0)
        return

    if text == BTN_QUIZ_ADD:
        await _save_state(tg_id, awaiting="add_quiz_title")
        await update.message.reply_text("Введи название новой викторины:", reply_markup=_main_kb())
        return

    if text in (BTN_PREV_PAGE, BTN_NEXT_PAGE):
        ltype = state["list_type"]
        page = state["list_page"] or 0
        page = max(0, page - 1) if text == BTN_PREV_PAGE else page + 1
        if ltype == "quizzes":
            await _show_quiz_list(update, tg_id, page)
        elif ltype == "questions":
            await _show_questions_list(update, tg_id, page)
        elif ltype == "options":
            await _show_options_list(update, tg_id, page)
        return

    if text == BTN_Q_QUESTIONS:
        await _show_questions_list(update, tg_id, 0)
        return

    if text == BTN_Q_ADD_QUESTION:
        if not state["selected_quiz_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="add_q_text")
        await update.message.reply_text("Введи текст вопроса (до 290 символов):")
        return

    if text == BTN_Q_RENAME:
        if not state["selected_quiz_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="rename_quiz_title")
        await update.message.reply_text("Введи новое название викторины:")
        return

    if text == BTN_Q_DELETE:
        qid = state["selected_quiz_id"]
        if qid:
            async with session_scope() as s:
                await s.execute(delete(Question).where(Question.quiz_id == qid))
                await s.execute(delete(Quiz).where(Quiz.id == qid))
            await _show_main(update, tg_id)
        else:
            await _show_main(update, tg_id)
        return

    if text == BTN_Q_START:
        active_games = context.bot_data.get("active_games") or {}
        if active_games:
            from game import force_stop_active_game
            stopped = 0
            for cid in list(active_games.keys()):
                if await force_stop_active_game(context, cid):
                    stopped += 1
            if stopped:
                await update.message.reply_text(
                    "🛑 Викторина остановлена.",
                    reply_markup=_quiz_kb(),
                )
                return

        if not state["selected_quiz_id"]:
            await _show_main(update, tg_id)
            return
        await _show_launch_groups(update, tg_id)
        return

    if text == BTN_IMPORT_QUESTIONS:
        if not state["selected_quiz_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="import_questions_file")
        await update.message.reply_text(
            "Пришли .xlsx, .csv или .txt файл.\n\n"
            "• Для табличного файла (Excel/CSV): колонки question | option1..optionN | correct (correct = 1..N).\n"
            "• Для простого текста (по ТЗ): одна строка = текст одного вопроса.\n"
            "Отмена: /start"
        )
        return

    if text == BTN_IMPORT_OPTIONS:
        if not state["selected_question_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="import_options_file")
        await update.message.reply_text(
            "Пришли .txt или .csv файл.\n"
            "Одна строка = один вариант ответа; правильный отметь знаком «+» в начале.\n"
            "Пример:\n"
            "Волшебную палочку\n"
            "Волшебную книгу\n"
            "+Волшебное зеркало\n"
            "Волшебный посох\n\n"
            "Загрузка заменит текущие ответы вопроса. Отмена: /start"
        )
        return

    if text == BTN_QN_OPTIONS:
        await _show_options_list(update, tg_id, 0)
        return

    if text == BTN_QN_ADD_OPTION:
        qid = state["selected_question_id"]
        if not qid:
            await _show_main(update, tg_id)
            return
        opts = await _list_options(qid)
        if len(opts) >= 10:
            await update.message.reply_text("Достигнут максимум 10 вариантов.", reply_markup=_question_kb())
            return
        await _save_state(tg_id, awaiting="add_option_text")
        await update.message.reply_text("Введи текст нового ответа (1–95 символов):")
        return

    if text == BTN_QN_EDIT_TEXT:
        if not state["selected_question_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="edit_q_text")
        await update.message.reply_text("Введи новый текст вопроса (1–290 символов):")
        return

    if text == BTN_QN_EDIT_IMAGE:
        if not state["selected_question_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="edit_q_image")
        await update.message.reply_text(
            "Пришли URL картинки (http/https).\n"
            "Для удаления картинки отправь «-» или «нет»."
        )
        return

    if text == BTN_QN_EDIT_DURATION:
        if not state["selected_question_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="edit_q_duration")
        await update.message.reply_text(
            "Введи длительность до закрытия приёма ответов на вопрос (в секундах, 5–600):"
        )
        return

    if text == BTN_QN_DELETE:
        qid = state["selected_question_id"]
        if qid:
            async with session_scope() as s:
                await s.execute(delete(QuestionOption).where(QuestionOption.question_id == qid))
                await s.execute(delete(Question).where(Question.id == qid))
            await _save_state(tg_id, selected_question_id=None, selected_option_id=None)
            await _show_quiz_menu(update, tg_id)
        else:
            await _show_quiz_menu(update, tg_id)
        return

    if text == BTN_OPT_EDIT_TEXT:
        if not state["selected_option_id"]:
            await _show_main(update, tg_id)
            return
        await _save_state(tg_id, awaiting="edit_opt_text")
        await update.message.reply_text("Введи новый текст ответа (1–95 символов):")
        return

    if text == BTN_OPT_SET_CORRECT:
        oid = state["selected_option_id"]
        o = await _get_option(oid)
        if not o:
            await _show_main(update, tg_id)
            return
        async with session_scope() as s:
            rows = (
                await s.execute(
                    select(QuestionOption).where(QuestionOption.question_id == o.question_id)
                )
            ).scalars().all()
            for r in rows:
                r.is_correct = (r.id == oid)
        await _show_option_menu(update, tg_id, "✅ Ответ назначен правильным.")
        return

    if text == BTN_OPT_SET_WRONG:
        oid = state["selected_option_id"]
        o = await _get_option(oid)
        if not o:
            await _show_main(update, tg_id)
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
        await _show_option_menu(update, tg_id, "✅ Ответ отмечен как неправильный.")
        return

    if text == BTN_OPT_DELETE:
        oid = state["selected_option_id"]
        o = await _get_option(oid)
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
            await _save_state(tg_id, selected_option_id=None)
            await _show_question_menu(update, tg_id, "🗑 Ответ удалён.")
        else:
            await _show_question_menu(update, tg_id)
        return


def register_private_handlers(app: Application) -> None:
    app.add_handler(
        CommandHandler("start", cmd_start_private, filters=filters.ChatType.PRIVATE)
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.Document.ALL,
            on_private_document,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
            on_private_text,
        )
    )
