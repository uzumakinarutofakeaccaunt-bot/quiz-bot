import asyncio
import os
import ssl
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from aiohttp import web
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

load_dotenv()


def normalize_db_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    elif not url.startswith("postgresql+asyncpg://"):
        raise ValueError("DATABASE_URL must start with postgres:// or postgresql://")

    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query)
         if k not in ("sslmode", "channel_binding")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(q), parts.fragment))


BOT_TOKEN = os.environ["BOT_TOKEN"]
DATABASE_URL = normalize_db_url(os.environ["DATABASE_URL"])
PORT = int(os.getenv("PORT", "10000"))

ssl_ctx = ssl.create_default_context()

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
    connect_args={
        "ssl": ssl_ctx,
        "statement_cache_size": 0,
        "server_settings": {"application_name": "quiz-bot"},
    },
)


async def ping_db() -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 Привет! Каркас квиз-бота работает.\n"
        "Этап 0 пройден ✅"
    )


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
    print("[boot] checking DB...", flush=True)
    await ping_db()
    print("[boot] DB OK (Neon)", flush=True)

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
