import math
import re

from sqlalchemy import delete, func, select
from telegram import (
    KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update,
)
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

from db import Question, Quiz, session_scope
from utils import ensure_user

PAGE_SIZE = 8

BTN_QUIZ_LIST = "📋 Список викторин"
BTN_QUIZ_ADD = "➕ Добавить викторину"

BTN_Q_QUESTIONS = "📝 Список вопросов"
BTN_Q_ADD_QUESTION = "➕ Добавить вопрос"
BTN_Q_START = "🚀 Запустить/Остановить"
BTN_Q_RENAME = "✏️ Переименовать"
BTN_Q_DELETE = "🗑 Удалить"

BTN_BACK = "⬅️ Назад"
BTN_MAIN = "🏠 Главное меню"

BTN_PREV_PAGE = "⬅️ Пред. страница"
BTN_NEXT_PAGE = "След. страница ➡️"

MENU_TEXTS = {
    BTN_QUIZ_LIST, BTN_QUIZ_ADD,
    BTN_Q_QUESTIONS, BTN_Q_ADD_QUESTION, BTN_Q_START,
    BTN_Q_RENAME, BTN_Q_DELETE,
    BTN_BACK, BTN_MAIN,
    BTN_PREV_PAGE, BTN_NEXT_PAGE,
}


def _main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_QUIZ_LIST), KeyboardButton(BTN_QUIZ_ADD)],
        ],
        resize_keyboard=True,
    )


def _quiz_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_Q_QUESTIONS), KeyboardButton(BTN_Q_ADD_QUESTION)],
            [KeyboardButton(BTN_Q_START), KeyboardButton(BTN_Q_RENAME)],
            [KeyboardButton(BTN_Q_DELETE), KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN)],
        ],
        resize_keyboard=True,
    )


async def _unique_title(base: str) -> str:
    base = (base or "").strip()
    if not base:
        base = "Викторина"
    base = base[:230]

    async with session_scope() as s:
        titles = set(
            (await s.execute(select(Quiz.title))).scalars().all()
        )

    if base not in titles:
        return base

    n = 2
    while True:
        candidate = f"{base} ({n})"
        if candidate not in titles:
            return candidate
        n += 1


async def _get_quiz(quiz_id: int) -> Quiz | None:
    async with session_scope() as s:
        return await s.scalar(select(Quiz).where(Quiz.id == quiz_id))


async def _list_quizzes() -> list[Quiz]:
    async with session_scope() as s:
        return list(
            (await s.execute(select(Quiz).order_by(Quiz.id))).scalars().all()
        )


def _build_list_kb(quizzes: list[Quiz], page: int) -> tuple[ReplyKeyboardMarkup, int]:
    total = len(quizzes)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = quizzes[start:start + PAGE_SIZE]

    rows = []
    for i, quiz in enumerate(chunk, start=start + 1):
        rows.append([KeyboardButton(f"{i}. {quiz.title}"[:64])])

    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(BTN_PREV_PAGE))
    if page < total_pages - 1:
        nav_row.append(KeyboardButton(BTN_NEXT_PAGE))
    if nav_row:
        rows.append(nav_row)

    rows.append([KeyboardButton(BTN_BACK), KeyboardButton(BTN_MAIN)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True), total_pages


async def _show_main_menu(update: Update) -> None:
    await update.effective_message.reply_text(
        "Главное меню:",
        reply_markup=_main_menu_kb(),
    )


async def _show_quiz_list(update: Update, context: ContextTypes.DEFAULT_TYPE,
                          page: int = 0) -> None:
    quizzes = await _list_quizzes()
    if not quizzes:
        context.user_data["list_quizzes"] = []
        context.user_data["list_page"] = 0
        await update.effective_message.reply_text(
            "Викторин пока нет. Нажми «➕ Добавить викторину».",
            reply_markup=_main_menu_kb(),
        )
        return

    kb, total_pages = _build_list_kb(quizzes, page)
    actual_page = max(0, min(page, total_pages - 1))
    start = actual_page * PAGE_SIZE
    chunk = quizzes[start:start + PAGE_SIZE]

    context.user_data["list_quizzes"] = [q.id for q in chunk]
    context.user_data["list_page"] = actual_page
    context.user_data["list_total_pages"] = total_pages

    await update.effective_message.reply_text(
        "Тапни, чтобы выбрать нужную викторину из списка:\n"
        f"(страница {actual_page + 1}/{total_pages})",
        reply_markup=kb,
    )


async def _show_selected_quiz_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    quiz_id = context.user_data.get("selected_quiz_id")
    if not quiz_id:
        await _show_main_menu(update)
        return

    quiz = await _get_quiz(quiz_id)
    if not quiz:
        context.user_data.pop("selected_quiz_id", None)
        await _show_main_menu(update)
        return

    async with session_scope() as s:
        qcnt = await s.scalar(
            select(func.count(Question.id)).where(Question.quiz_id == quiz.id)
        )

    await update.effective_message.reply_text(
        f"Викторина «{quiz.title}»\nВопросов: {qcnt}",
        reply_markup=_quiz_menu_kb(),
    )


async def cmd_start_private(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    context.user_data.clear()
    await update.effective_message.reply_text(
        "👋 Привет! Это кабинет управления викторинами.\n"
        "Выбери действие в меню ниже:",
        reply_markup=_main_menu_kb(),
    )


async def on_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return

    await ensure_user(update.effective_user)
    text = (update.message.text or "").strip()
    awaiting = context.user_data.get("awaiting")

    # --- Ожидание ввода названия викторины ---
    if awaiting == "add_quiz_title":
        title = await _unique_title(text)
        async with session_scope() as s:
            quiz = Quiz(title=title, created_by_tg_id=update.effective_user.id)
            s.add(quiz)
            await s.flush()
            quiz_id = quiz.id
        context.user_data.pop("awaiting", None)
        context.user_data["selected_quiz_id"] = quiz_id
        await update.message.reply_text(
            f"✅ Викторина «{title}» создана.",
            reply_markup=_quiz_menu_kb(),
        )
        return

    if awaiting == "rename_quiz_title":
        quiz_id = context.user_data.get("selected_quiz_id")
        if not quiz_id:
            context.user_data.pop("awaiting", None)
            await _show_main_menu(update)
            return

        new_base = text
        async with session_scope() as s:
            quiz = await s.scalar(select(Quiz).where(Quiz.id == quiz_id))
            if not quiz:
                context.user_data.pop("awaiting", None)
                await _show_main_menu(update)
                return
            # Уникальное имя (исключая текущую викторину)
            existing_titles = set(
                (await s.execute(select(Quiz.title).where(Quiz.id != quiz_id))).scalars().all()
            )
            base = (new_base or "").strip() or "Викторина"
            base = base[:230]
            title = base
            if title in existing_titles:
                n = 2
                while f"{base} ({n})" in existing_titles:
                    n += 1
                title = f"{base} ({n})"
            quiz.title = title

        context.user_data.pop("awaiting", None)
        await update.message.reply_text(
            f"✅ Викторина переименована в «{title}».",
            reply_markup=_quiz_menu_kb(),
        )
        return

    # --- Главное меню ---
    if text == BTN_MAIN:
        context.user_data.pop("selected_quiz_id", None)
        await _show_main_menu(update)
        return

    if text == BTN_QUIZ_LIST:
        await _show_quiz_list(update, context, page=0)
        return

    if text == BTN_QUIZ_ADD:
        context.user_data.pop("selected_quiz_id", None)
        context.user_data["awaiting"] = "add_quiz_title"
        await update.message.reply_text(
            "Введи название новой викторины:",
            reply_markup=_main_menu_kb(),
        )
        return

    # --- Пагинация списка ---
    if text in (BTN_PREV_PAGE, BTN_NEXT_PAGE):
        page = context.user_data.get("list_page", 0)
        if text == BTN_PREV_PAGE:
            page = max(0, page - 1)
        else:
            page += 1
        await _show_quiz_list(update, context, page=page)
        return

    # --- Выбор викторины из нумерованного списка ---
    m = re.match(r"^(\d+)\.\s+(.*)$", text)
    if m and context.user_data.get("list_quizzes") is not None:
        idx = int(m.group(1))
        chunk_ids = context.user_data.get("list_quizzes") or []
        if 1 <= idx <= len(chunk_ids):
            quiz_id = chunk_ids[idx - 1]
            quiz = await _get_quiz(quiz_id)
            if quiz:
                context.user_data["selected_quiz_id"] = quiz.id
                await update.message.reply_text(
                    f"Выбрана викторина {idx}: {quiz.title}",
                    reply_markup=_quiz_menu_kb(),
                )
                return

    # --- Кнопки меню викторины ---
    if text == BTN_BACK:
        await _show_quiz_list(update, context, page=context.user_data.get("list_page", 0))
        return

    if text == BTN_Q_RENAME:
        if not context.user_data.get("selected_quiz_id"):
            await _show_main_menu(update)
            return
        context.user_data["awaiting"] = "rename_quiz_title"
        await update.message.reply_text("Введи новое название викторины:")
        return

    if text == BTN_Q_DELETE:
        quiz_id = context.user_data.get("selected_quiz_id")
        if not quiz_id:
            await _show_main_menu(update)
            return
        quiz = await _get_quiz(quiz_id)
        if quiz:
            async with session_scope() as s:
                await s.execute(delete(Question).where(Question.quiz_id == quiz_id))
                await s.execute(delete(Quiz).where(Quiz.id == quiz_id))
            context.user_data.pop("selected_quiz_id", None)
            await update.message.reply_text(
                f"🗑 Викторина «{quiz.title}» удалена.",
                reply_markup=_main_menu_kb(),
            )
        else:
            context.user_data.pop("selected_quiz_id", None)
            await _show_main_menu(update)
        return

    if text == BTN_Q_QUESTIONS:
        quiz_id = context.user_data.get("selected_quiz_id")
        quiz = await _get_quiz(quiz_id) if quiz_id else None
        if not quiz:
            await _show_main_menu(update)
            return
        async with session_scope() as s:
            qs = (
                await s.execute(
                    select(Question)
                    .where(Question.quiz_id == quiz.id)
                    .order_by(Question.position, Question.id)
                )
            ).scalars().all()
        if not qs:
            await update.message.reply_text(
                "В этой викторине пока нет вопросов.",
                reply_markup=_quiz_menu_kb(),
            )
            return
        lines = [f"Вопросы викторины «{quiz.title}»:"]
        for i, q in enumerate(qs, start=1):
            lines.append(f"{i}. {q.text[:60]}")
        await update.message.reply_text("\n".join(lines), reply_markup=_quiz_menu_kb())
        return

    if text == BTN_Q_ADD_QUESTION or text == BTN_Q_START:
        await update.message.reply_text(
            "Этот раздел будет подключён на следующих шагах.",
            reply_markup=_quiz_menu_kb(),
        )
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
