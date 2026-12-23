import asyncio
import traceback

from aiohttp import web
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from admin import register_admin_handlers
from db import BOT_TOKEN, PORT, init_db, is_admin
from game import ensure_user, register_game_handlers
from manual_admin import register_manual_admin_handlers


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    print("[error] Exception while handling update:", flush=True)
    traceback.print_exception(
        type(context.error), context.error, context.error.__traceback__
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)

    if is_admin(update.effective_user.id):
        await update.message.reply_text(
            "👋 Бот запущен!\n\n"
            "🎮 Игра:\n"
            "/quiz — выбрать квиз и начать игру (админ чата / админ бота)\n"
            "/top — таблица лидеров\n"
            "/skip — завершить текущий вопрос\n"
            "/stop — остановить игру\n\n"
            "🧵 Настройка ветки в группе:\n"
            "/set_topic — привязать текущую ветку для квизов\n"
            "/unset_topic — снять привязку\n\n"
            "📥 Загрузка файлом:\n"
            "/upload — загрузить Excel с вопросами\n"
            "/template — скачать шаблон Excel\n"
            "/export <id> — выгрузить квиз в Excel\n"
            "/quizzes — список квизов\n"
            "/set_time <id> <сек> — время на вопрос\n"
            "/delete_quiz <id> — удалить квиз\n\n"
            "✏️ Ручные правки:\n"
            "/questions <id> — вопросы квиза\n"
            "/add_question <id> — добавить вопрос\n"
            "/edit_question <id> — изменить вопрос\n"
            "/delete_question <id> — удалить вопрос\n"
            "/cancel — отменить текущее действие"
        )
    else:
        await update.message.reply_text(
            "👋 Привет! Команды:\n"
            "/quiz — выбрать квиз (запуск: админ чата в отведённой ветке)\n"
            "/top — таблица лидеров\n"
            "/stop — остановить текущую игру\n\n"
            "Если ты админ группы и хочешь привязать ветку для квизов — отправь в нужной ветке:\n"
            "/set_topic — привязать эту ветку\n"
            "/unset_topic — снять привязку"
        )


def build_tg_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    register_admin_handlers(app)
    register_manual_admin_handlers(app)
    register_game_handlers(app)
    app.add_error_handler(error_handler)
    return app


async def start_health_server() -> web.AppRunner:
    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    web_app.router.add_get("/health", health)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print(f"[health] listening on :{PORT}", flush=True)
    return runner


async def main() -> None:
    print("[boot] initializing DB...", flush=True)
    await init_db()
    print("[boot] DB initialized (Neon)", flush=True)

    tg_app = build_tg_app()
    runner = await start_health_server()

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)
    print("[boot] bot is running", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
