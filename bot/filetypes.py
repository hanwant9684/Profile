"""Per-user file-type filter.

Each user can switch file types on/off with /filetypes.  Only the enabled types are downloaded / uploaded / directly extracted
in single links, /batch, /mlinks and albums.  Everything else is skipped.

Storage: users.allowed_file_types = JSON list of enabled keys, NULL = all enabled.
"""
import json
import logging
from typing import Optional

from pyrogram import filters, enums
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery,
)

from bot.config import app
from bot.database import get_user, create_user, save_allowed_file_types

logger = logging.getLogger(__name__)

# Returned by download_handler when a link was skipped only because of the filter.
FILTERED = "FILTERED"

# (key, button label) — order = button order
FILE_TYPES = [
    ("video",      "🎬 Video"),
    ("audio",      "🎵 Audio"),
    ("photo",      "🖼 Photo"),
    ("document",   "📄 Document"),
    ("voice",      "🎙 Voice"),
    ("video_note", "⭕ Video Note"),
    ("gif",        "🎞 GIF"),
    ("sticker",    "🏷 Sticker"),
    ("text",       "💬 Text"),
]
ALL_KEYS = [k for k, _ in FILE_TYPES]
LABELS = {k: l.split(" ", 1)[1] for k, l in FILE_TYPES}   # label without emoji


# ── Parsing / describing ─────────────────────────────────────────────────────

def parse_allowed(user) -> Optional[set]:
    """Return the set of enabled keys, or None when every type is enabled."""
    raw = (user or {}).get("allowed_file_types")
    if not raw:
        return None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    allowed = {k for k in data if k in ALL_KEYS}
    if not allowed or allowed >= set(ALL_KEYS):
        return None
    return allowed


def describe_allowed(allowed: Optional[set]) -> str:
    if allowed is None:
        return "All file types"
    return ", ".join(LABELS[k] for k in ALL_KEYS if k in allowed)


def label_for(key: Optional[str]) -> str:
    return LABELS.get(key, "Unsupported")


# ── Classification ───────────────────────────────────────────────────────────

def _by_mime(mime: Optional[str]) -> str:
    mime = (mime or "").lower()
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("image/"):
        return "photo"
    return "document"


def classify_pyro(m) -> Optional[str]:
    """Category key for a Pyrogram Message / Story (None = unsupported media)."""
    media = getattr(m, "media", None)
    if not media:
        return "text" if getattr(m, "text", None) else None
    name = getattr(media, "name", str(media))
    simple = {
        "VIDEO": "video", "AUDIO": "audio", "PHOTO": "photo",
        "VOICE": "voice", "VIDEO_NOTE": "video_note",
        "ANIMATION": "gif", "STICKER": "sticker",
    }
    if name in simple:
        return simple[name]
    if name == "DOCUMENT":
        # A video/audio/image sent "as file" still counts as that file type.
        return _by_mime(getattr(getattr(m, "document", None), "mime_type", None))
    return None


def classify_telethon(m) -> Optional[str]:
    """Category key for a Telethon Message (None = unsupported media)."""
    media = getattr(m, "media", None)
    if not media:
        return "text" if getattr(m, "message", None) else None
    try:
        from telethon.tl.types import MessageMediaWebPage
        if isinstance(media, MessageMediaWebPage):
            return "text"           # link preview, not a file
    except Exception:
        pass
    if getattr(m, "sticker", None):
        return "sticker"
    if getattr(m, "voice", None):
        return "voice"
    if getattr(m, "video_note", None):
        return "video_note"
    if getattr(m, "gif", None):
        return "gif"
    if getattr(m, "photo", None):
        return "photo"
    if getattr(m, "audio", None):
        return "audio"
    if getattr(m, "video", None):
        return "video"
    if getattr(m, "document", None):
        return _by_mime(getattr(getattr(m, "file", None), "mime_type", None))
    return None


# ── Settings UI ──────────────────────────────────────────────────────────────

def _settings_text(allowed: Optional[set]) -> str:
    on = set(ALL_KEYS) if allowed is None else allowed
    return (
        "📁 **File Type Settings**\n\n"
        "Choose which file types the bot may download, upload or directly "
        "extract in single links, /batch, /mlinks and albums.\n"
        "✅ = allowed · ❌ = skipped\n\n"
        f"**Active:** {describe_allowed(allowed)}\n"
        f"**Enabled:** {len(on)}/{len(ALL_KEYS)}\n\n"
        "_Changes apply to the next link / batch you send._"
    )


def _settings_keyboard(allowed: Optional[set]) -> InlineKeyboardMarkup:
    on = set(ALL_KEYS) if allowed is None else allowed
    rows, row = [], []
    for key, label in FILE_TYPES:
        mark = "✅" if key in on else "❌"
        row.append(InlineKeyboardButton(f"{mark} {label}", callback_data=f"ft:t:{key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([
        InlineKeyboardButton("✅ Select All", callback_data="ft:all"),
        InlineKeyboardButton("✖️ Close", callback_data="ft:close"),
    ])
    return InlineKeyboardMarkup(rows)


async def _ensure_user(tg_user) -> Optional[dict]:
    user = await get_user(tg_user.id)
    if not user:
        user = await create_user(
            tg_user.id, tg_user.username,
            f"{tg_user.first_name or ''} {tg_user.last_name or ''}".strip(),
        )
    return user


async def send_filetype_settings(message):
    """Reply with the file-type picker (used by /filetypes)."""
    user = await _ensure_user(message.from_user)
    allowed = parse_allowed(user)
    await message.reply(_settings_text(allowed), reply_markup=_settings_keyboard(allowed))


@app.on_message(filters.command("filetypes") & filters.private)
async def filetypes_command(client, message):
    await send_filetype_settings(message)


@app.on_callback_query(filters.regex(r"^ft:"))
async def filetypes_callback(client, cq: CallbackQuery):
    parts = cq.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "close":
        await cq.answer("Saved ✅")
        try:
            await cq.message.delete()
        except Exception:
            pass
        return

    user = await _ensure_user(cq.from_user)
    allowed = parse_allowed(user)
    current = set(ALL_KEYS) if allowed is None else set(allowed)

    if action == "all":
        current = set(ALL_KEYS)
    elif action == "t" and len(parts) > 2 and parts[2] in ALL_KEYS:
        key = parts[2]
        if key in current:
            if len(current) == 1:
                await cq.answer(
                    "At least one file type must stay ON, otherwise everything would be skipped.",
                    show_alert=True,
                )
                return
            current.discard(key)
        else:
            current.add(key)
    else:
        await cq.answer()
        return

    new_allowed = None if current >= set(ALL_KEYS) else current
    await save_allowed_file_types(
        cq.from_user.id, None if new_allowed is None else [k for k in ALL_KEYS if k in current]
    )
    try:
        await cq.message.edit_text(
            _settings_text(new_allowed), reply_markup=_settings_keyboard(new_allowed)
        )
    except MessageNotModified:
        pass
    except Exception as e:
        logger.debug(f"filetypes edit failed: {e}")
    await cq.answer()
