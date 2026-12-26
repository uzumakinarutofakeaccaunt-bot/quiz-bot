import asyncio

from aiohttp import web
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from db import BOT_TOKEN, PORT, init_db


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("🛠 Бот обновляется до версии 2.0 по новому ТЗ. Скоро вернёмся!")


def build_tg_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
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
    print("[boot] bot is running (maintenance stub)", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
