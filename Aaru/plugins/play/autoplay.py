from pyrogram import filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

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


@app.on_callback_query(filters.regex(r"^AUTOPLAYPLAYER$") & ~BANNED_USERS)
async def autoplay_player_toggle(client, callback_query):
    if not callback_query.message or callback_query.message.chat.type == "private":
        return await callback_query.answer("Use this button in a group.", show_alert=True)

    try:
        member = await app.get_chat_member(
            callback_query.message.chat.id, callback_query.from_user.id
        )
        if member.status not in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR):
            return await callback_query.answer(
                "Only group admins can change Auto Play.", show_alert=True
            )
    except Exception:
        return await callback_query.answer(
            "I couldn't verify your admin rights.", show_alert=True
        )

    chat_id = callback_query.message.chat.id
    if await get_autoplay(chat_id):
        await autoplay_off(chat_id)
        state = "OFF"
    else:
        await autoplay_on(chat_id)
        state = "ON"

    current_markup = callback_query.message.reply_markup
    if current_markup:
        updated_rows = []
        for row in current_markup.inline_keyboard:
            updated_row = []
            for button in row:
                if button.callback_data == "AUTOPLAYPLAYER":
                    button = InlineKeyboardButton(
                        text=f"🎵 Auto Play: {state}",
                        callback_data="AUTOPLAYPLAYER",
                    )
                elif button.callback_data == f"ADMIN Skip|{chat_id}":
                    button = InlineKeyboardButton(
                        text="⏭ Auto Skip" if state == "ON" else "‣‣I",
                        callback_data=f"ADMIN Skip|{chat_id}",
                    )
                updated_row.append(button)
            updated_rows.append(updated_row)
        try:
            await callback_query.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(updated_rows)
            )
        except Exception:
            pass

    await callback_query.answer(f"🎵 Auto Play is now {state}.", show_alert=True)
