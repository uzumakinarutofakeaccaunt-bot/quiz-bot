import asyncio
import traceback

from aiohttp import web
from telegram import Update
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler,
    CommandHandler, ContextTypes, MessageHandler, filters,
)

from db import BOT_TOKEN, PORT, init_db
from groups import (
    cmd_quizzes_group, on_gq_callback, on_my_chat_member, track_topic,
)
from utils import ensure_user


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    print("[error] Exception while handling update:", flush=True)
    traceback.print_exception(
        type(context.error), context.error, context.error.__traceback__
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update.effective_user)
    if update.effective_chat.type == "private":
        await update.message.reply_text(
            "👋 Привет!\n\n"
            "Запуск викторин — в группе командой /quizzes (или текстом /викторины).\n"
            "Управление викторинами (создание, вопросы, ответы) появится в следующих обновлениях."
        )
    else:
        await update.message.reply_text(
            "👋 Бот готов к викторинам.\n"
            "Администратор может запустить игру командой /quizzes или текстом /викторины."
        )


def build_tg_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    # Латинская команда — для меню Telegram и корректной работы CommandHandler
    app.add_handler(CommandHandler("quizzes", cmd_quizzes_group))
    # Кириллический триггер — обрабатываем как обычный текст
    app.add_handler(
        MessageHandler(filters.Regex(r"^/викторины(@\w+)?(\s|$)"), cmd_quizzes_group)
    )
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(on_gq_callback, pattern=r"^gq:"))
    app.add_handler(
        MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, track_topic),
        group=1,
    )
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
    print("[boot] initializing DB v2...", flush=True)
    await init_db()
    print("[boot] DB v2 initialized (Neon)", flush=True)

    tg_app = build_tg_app()
    runner = await start_health_server()

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)
    print("[boot] bot is running (Step 2: groups + quiz selection)", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
