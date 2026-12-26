from sqlalchemy import select
from telegram import ChatMember, Update

from db import User, is_admin, session_scope


async def ensure_user(tg_user) -> None:
    if tg_user is None:
        return
    try:
        async with session_scope() as s:
            user = await s.scalar(select(User).where(User.tg_id == tg_user.id))
            if user is None:
                s.add(User(
                    tg_id=tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                ))
            else:
                user.username = tg_user.username
                user.first_name = tg_user.first_name
                user.last_name = tg_user.last_name
    except Exception as e:
        print(f"[ensure_user] error: {e}", flush=True)


async def is_chat_admin_or_bot_admin(update: Update) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return False
    if is_admin(user.id):
        return True
    if chat.type == "private":
        return False
    try:
        member = await chat.get_member(user.id)
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        print(f"[chat_admin_check] error: {e}", flush=True)
        return False
