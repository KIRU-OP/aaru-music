from pyrogram import filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.types import Message

from Aaru import app
from Aaru.utils.database import autoplay_off, autoplay_on, get_autoplay
from config import BANNED_USERS


@app.on_message(filters.command("autoplay") & filters.group & ~BANNED_USERS)
async def autoplay_settings(_, message: Message):
    if not message.from_user:
        return

    try:
        member = await app.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR):
            return await message.reply_text("Only group admins can change Auto Play.")
    except Exception:
        return await message.reply_text("I couldn't verify your admin rights.")

    if len(message.command) == 1:
        enabled = await get_autoplay(message.chat.id)
        state = "ON" if enabled else "OFF"
        return await message.reply_text(
            f"🎵 Auto Play is currently **{state}** in this group.\n\n"
            "Use /autoplay on or /autoplay off."
        )

    action = message.command[1].lower()
    if action in ("on", "enable"):
        await autoplay_on(message.chat.id)
        return await message.reply_text("🎵 Auto Play enabled for this group.")
    if action in ("off", "disable"):
        await autoplay_off(message.chat.id)
        return await message.reply_text("🎵 Auto Play disabled for this group.")

    await message.reply_text("Usage: /autoplay on or /autoplay off")
