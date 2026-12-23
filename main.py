import asyncio

from aiohttp import web
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from admin import register_admin_handlers
from db import BOT_TOKEN, PORT, init_db, is_admin
from game import register_game_handlers


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if is_admin(update.effective_user.id):
        await update.message.reply_text(
            "👋 Бот запущен!\n\n"
            "Игровые команды:\n"
            "/quiz — выбрать квиз и начать игру\n"
            "/top — таблица лидеров\n"
            "/stop — остановить текущую игру\n\n"
            "Админ-команды:\n"
            "/upload — загрузить Excel с вопросами\n"
            "/quizzes — список квизов\n"
            "/set_time <id> <сек> — время на вопрос\n"
            "/delete_quiz <id> — удалить квиз\n"
            "/cancel — отменить загрузку"
        )
    else:
        await update.message.reply_text(
            "👋 Привет! Команды:\n"
            "/quiz — выбрать квиз и начать игру\n"
            "/top — таблица лидеров\n"
            "/stop — остановить текущую игру"
        )


def build_tg_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    register_admin_handlers(app)
    register_game_handlers(app)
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
