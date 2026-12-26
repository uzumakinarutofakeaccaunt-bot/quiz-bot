import os
import ssl
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Integer, String,
    Text, UniqueConstraint, func,
)
from sqlalchemy.ext.asyncio import (
    AsyncSession, async_sessionmaker, create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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
DEFAULT_TIME_PER_QUESTION = int(os.getenv("DEFAULT_TIME_PER_QUESTION", "60"))

raw_admins = os.getenv("ADMIN_IDS", "")
ADMIN_IDS: set[int] = {int(x.strip()) for x in raw_admins.split(",") if x.strip().isdigit()}

raw_editors = os.getenv("EDITOR_IDS", "")
EDITOR_IDS: set[int] = {int(x.strip()) for x in raw_editors.split(",") if x.strip().isdigit()}
if not EDITOR_IDS:
    EDITOR_IDS = set(ADMIN_IDS)


def is_admin(tg_id: int) -> bool:
    return tg_id in ADMIN_IDS


def is_editor(tg_id: int) -> bool:
    return tg_id in EDITOR_IDS or is_admin(tg_id)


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

session_factory = async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope():
    session = session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


class Base(DeclarativeBase):
    pass


# ---------- Пользователи ----------

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------- Реестр групп и тем ----------

class ChatRegistry(Base):
    __tablename__ = "chats"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_type: Mapped[str] = mapped_column(String(32), default="group")
    title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ChatTopic(Base):
    __tablename__ = "chat_topics"
    __table_args__ = (UniqueConstraint("chat_id", "thread_id", name="uq_chat_topic"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    thread_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------- Викторины ----------

class Quiz(Base):
    __tablename__ = "quizzes"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(256), index=True)
    created_by_tg_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Question(Base):
    __tablename__ = "questions"
    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(
        ForeignKey("quizzes.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=DEFAULT_TIME_PER_QUESTION)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class QuestionOption(Base):
    __tablename__ = "question_options"
    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String(256))
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------- Игры ----------

class Game(Base):
    __tablename__ = "games"
    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(
        ForeignKey("quizzes.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    started_by_tg_id: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active")


class GameParticipant(Base):
    __tablename__ = "game_participants"
    __table_args__ = (UniqueConstraint("game_id", "tg_id", name="uq_gp_game_tg"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("games.id", ondelete="CASCADE"), index=True
    )
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str] = mapped_column(String(256))
    correct_count: Mapped[int] = mapped_column(Integer, default=0)
    total_time_ms: Mapped[int] = mapped_column(Integer, default=0)


class GameAnswer(Base):
    __tablename__ = "game_answers"
    __table_args__ = (UniqueConstraint("game_id", "question_id", "tg_id", name="uq_ga_game_q_tg"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("games.id", ondelete="CASCADE"), index=True
    )
    question_id: Mapped[int] = mapped_column(Integer, index=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    chosen_option_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False)
    time_ms: Mapped[int] = mapped_column(Integer, default=0)
    answered_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class UserState(Base):
    __tablename__ = "user_states"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    selected_quiz_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected_question_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected_option_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    awaiting: Mapped[str | None] = mapped_column(String(64), nullable=True)
    list_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    list_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    list_page: Mapped[int] = mapped_column(Integer, default=0)
    target_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
