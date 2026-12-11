from typing import Union

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from Aaru import app


def help_pannel(_, START: Union[bool, int] = None):
    first = [InlineKeyboardButton(text=_["CLOSE_BUTTON"], callback_data="close")]
    second = [
        InlineKeyboardButton(
            text=_["BACK_BUTTON"],
            callback_data="settingsback_helper",
        ),
    ]
    mark = second if START else first

    rows = [
        [
            InlineKeyboardButton(text=_[f"H_B_{i}"], callback_data=f"help_callback hb{i}")
            for i in range(start, start + 3)
        ]
        for start in (1, 4, 7)
    ]
    rows.append(mark)
    return InlineKeyboardMarkup(rows)


def help_back_markup(_):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text=_["BACK_BUTTON"], callback_data="settings_back_helper")]]
    )


def private_help_panel(_):
    return [
        [
            InlineKeyboardButton(
                text=_["S_B_4"],
                url=f"https://t.me/{app.username}?start=help",
            ),
        ],
    ]
