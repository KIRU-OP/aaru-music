from pyrogram import filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton as Button
from Aaru import app
from config import COOKIES_URL, OWNER_ID
import asyncio
import os
import requests
from urllib.parse import urlparse


def _download_cookies(url: str):
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    if not response.content:
        raise ValueError("The cookies URL returned an empty file.")

    cookies_dir = os.path.join(os.getcwd(), "cookies")
    os.makedirs(cookies_dir, exist_ok=True)
    cookies_path = os.path.join(cookies_dir, "cookies.txt")
    with open(cookies_path, "wb") as file:
        file.write(response.content)
    return cookies_path


async def set_cookies(url):
    if not isinstance(url, str) or not url.strip():
        return (
            "❌ Cookies URL is not configured.\n"
            "Set COOKIES_URL in your .env file or use /updatecookies <URL>."
        )

    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "❌ Invalid cookies URL. Please provide a complete http:// or https:// URL."

    try:
        cookies_path = await asyncio.to_thread(_download_cookies, url)
        return f"✅ Bot cookies updated and saved to:\n<code>{cookies_path}</code>"
    except requests.exceptions.RequestException as e:
        return f"❌ Error downloading cookies:\n<code>{str(e)}</code>"
    except Exception as e:
        return f"❌ Unable to update cookies:\n<code>{str(e)}</code>"


@app.on_message(
    filters.command(["updatecookies", "updatecookie", "getc"]) & filters.user(OWNER_ID)
)
async def update_cookies(client, message: Message):
    if len(message.command) > 1:
        url = message.command[1]
        if not (
            url.startswith("https://gist.github.com/")
            or url.startswith("https://batbin.me/")
            or url.startswith("https://pastebin.com/")
        ):
            return await message.reply_text(
                "❌ Invalid cookies URL.\nOnly Gist, Pastebin, and Batbin links are supported.",
                reply_markup=InlineKeyboardMarkup([
                    [Button("❌ Close", callback_data="close_cb")]
                ])
            )
    else:
        url = COOKIES_URL

    result = await set_cookies(url)
    await message.reply_text(
        result,
        reply_markup=InlineKeyboardMarkup([
            [Button("ᴄʟᴏsᴇ", callback_data="close")]
        ])
    )
