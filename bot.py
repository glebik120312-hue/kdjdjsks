import asyncio
import html
import logging
import os
import re
import sqlite3
import uuid
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAnimation,
    InputMediaPhoto,
    Message,
)

DB_PATH = os.getenv("DB_PATH", "rubup_deals.db")
ADMIN_ID = int((os.getenv("ADMIN_ID") or "8826920476").strip())
SUPPORT_USERNAME = (os.getenv("SUPPORT_USERNAME") or "supp_deals").strip().lstrip("@") or "supp_deals"
REF_BOT_USERNAME = (os.getenv("REF_BOT_USERNAME") or "RubUpGiftApp").strip().lstrip("@") or "RubUpGiftApp"
USE_CUSTOM_EMOJI = os.getenv("USE_CUSTOM_EMOJI", "1").strip().lower() in {"1", "true", "yes", "on"}

DEFAULT_BANNER = (
    "banner_custom.mp4"
    if os.path.isfile("banner_custom.mp4")
    else ("banner_custom" if os.path.isfile("banner_custom") else None)
)


def resolve_media(env_name: str, fallback: str | None) -> str | None:
    raw = (os.getenv(env_name) or (fallback or "")).strip()
    if not raw:
        return None
    candidates = [raw]
    if not os.path.splitext(raw)[1]:
        candidates.extend([raw + ".mp4", raw + ".jpg", raw + ".png"])
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


BANNER_MAIN = resolve_media("BANNER_MAIN", DEFAULT_BANNER)
BANNER_REF = resolve_media("BANNER_REF", DEFAULT_BANNER)
BANNER_LANG = resolve_media("BANNER_LANG", DEFAULT_BANNER)
BANNER_WALLETS = resolve_media("BANNER_WALLETS", DEFAULT_BANNER)
BANNER_PROFILE = resolve_media("BANNER_PROFILE", DEFAULT_BANNER)
BANNER_DEAL = resolve_media("BANNER_DEAL", DEFAULT_BANNER)

MEDIA_FILE_ID_CACHE: dict[str, str] = {}
BAD_EMOJI_IDS: set[str] = set()

CUSTOM_EMOJI_IDS: dict[str, str] = {
    "ref": "5944970130554359187",
    "ref_link": "4916036072560919511",
    "support": "5172893417717367746",
    "zh": "5258076019495032130",
    "wallet": "5769403330761593044",
    "requisites": "5402186569006210455",
    "profile": "5886412370347036129",
    "deal": "5985472565508838112",
    "profile_wallet": "5404359483155570991",
    "profile_rating": "5438496463044752972",
    "profile_stats": "5931472654660800739",
    "profile_extra": "5958376256788502078",
    "profile_stats_alt": "5913702317667913862",
    "withdraw_btn": "5811989245761426317",
    "back": "5877536313623711363",
    "verified_badge": "5118861066981344121",
    "shield_info": "5776375003280838798",
    "support_chat": "5891243564309942507",
    "currency_gram": "5296624922934678537",
    "currency_card": "5852440446051028724",
    "currency_stars": "5463289097336405244",
    "deal_hammer": "6028226658543082010",
    "deal_payment": "5443038326535759644",
    "deal_pointer": "5389001629292837686",
    "deal_warning": "5447644880824181073",
    "seller_hand_down": "5470177992950946662",
    "seller_transfer_btn": "5199749070830197566",
}


def tg_emoji(key: str, fallback: str) -> str:
    if not USE_CUSTOM_EMOJI:
        return fallback
    emoji_id = str(CUSTOM_EMOJI_IDS.get(key, "")).strip()
    if emoji_id.isdigit() and emoji_id not in BAD_EMOJI_IDS:
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


class DealStates(StatesGroup):
    waiting_amount = State()
    waiting_description = State()
    waiting_wallet_value = State()


def init_db(db_path: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            "user_id INTEGER PRIMARY KEY, username TEXT, lang TEXT NOT NULL DEFAULT 'ru', "
            "ref_code TEXT NOT NULL UNIQUE, balance_stars INTEGER NOT NULL DEFAULT 0, "
            "completed_deals INTEGER NOT NULL DEFAULT 0, rating REAL NOT NULL DEFAULT 0.0, "
            "reviews_count INTEGER NOT NULL DEFAULT 0, gram_wallet TEXT, card_details TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS deals ("
            "deal_id TEXT PRIMARY KEY, creator_id INTEGER NOT NULL, "
            "currency TEXT NOT NULL, amount TEXT NOT NULL, description TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT 'open', buyer_id INTEGER)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS workers ("
            "user_id INTEGER PRIMARY KEY, added_by INTEGER NOT NULL)"
        )
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "username" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
        deal_cols = {r[1] for r in conn.execute("PRAGMA table_info(deals)").fetchall()}
        if "status" not in deal_cols:
            conn.execute("ALTER TABLE deals ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
        if "buyer_id" not in deal_cols:
            conn.execute("ALTER TABLE deals ADD COLUMN buyer_id INTEGER")


def upsert_user(user_id: int, username: str | None = None) -> dict[str, Any]:
    uname = (username or "").strip().lstrip("@").lower() or None
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO users (user_id, username, lang, ref_code) VALUES (?, ?, 'ru', ?)",
                (user_id, uname, uuid.uuid4().hex[:12]),
            )
        elif uname and row["username"] != uname:
            conn.execute("UPDATE users SET username = ? WHERE user_id = ?", (uname, user_id))
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row)


def get_user(user_id: int) -> dict[str, Any]:
    return upsert_user(user_id, None)


def resolve_user_target(raw: str) -> tuple[int | None, str | None]:
    token = (raw or "").strip()
    if not token:
        return None, None
    if token.lstrip("-").isdigit():
        return int(token), None
    uname = token.lstrip("@").lower()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,)).fetchone()
        if row:
            return int(row[0]), uname
    return None, uname


def is_admin(user_id: int) -> bool:
    return int(user_id) == int(ADMIN_ID)


def is_worker(user_id: int) -> bool:
    if is_admin(user_id):
        return True
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute("SELECT 1 FROM workers WHERE user_id = ?", (int(user_id),)).fetchone() is not None


def set_worker(user_id: int, added_by: int) -> None:
    get_user(user_id)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO workers (user_id, added_by) VALUES (?, ?)", (int(user_id), int(added_by)))


def remove_worker(user_id: int) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM workers WHERE user_id = ?", (int(user_id),))


def list_workers() -> list[int]:
    with sqlite3.connect(DB_PATH) as conn:
        return [int(r[0]) for r in conn.execute("SELECT user_id FROM workers ORDER BY user_id").fetchall()]


def normalize_deal_id(raw: str) -> str:
    s = (raw or "").strip().lstrip("#")
    for prefix in ("deal_", "pay_", "pay-"):
        if s.lower().startswith(prefix):
            s = s[len(prefix) :]
    return s.strip()


def get_deal(deal_id: str) -> dict[str, Any] | None:
    did = normalize_deal_id(deal_id)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM deals WHERE deal_id = ?", (did,)).fetchone()
        return dict(row) if row else None


def update_deal_status(deal_id: str, status: str, buyer_id: int | None = None) -> None:
    did = normalize_deal_id(deal_id)
    with sqlite3.connect(DB_PATH) as conn:
        if buyer_id is not None:
            conn.execute("UPDATE deals SET status = ?, buyer_id = ? WHERE deal_id = ?", (status, buyer_id, did))
        else:
            conn.execute("UPDATE deals SET status = ? WHERE deal_id = ?", (status, did))


def set_user_lang(user_id: int, lang: str) -> None:
    get_user(user_id)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE users SET lang = ? WHERE user_id = ?", (lang if lang in {"ru", "en", "zh", "ar"} else "ru", user_id))


def set_user_wallet(user_id: int, kind: str, value: str) -> None:
    get_user(user_id)
    col = "gram_wallet" if kind == "gram" else "card_details"
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(f"UPDATE users SET {col} = ? WHERE user_id = ?", (value, user_id))


def update_user_stats(
    user_id: int,
    *,
    completed_deals: int | None = None,
    inc_deals: int = 0,
    rating: float | None = None,
    reviews_count: int | None = None,
) -> None:
    get_user(user_id)
    with sqlite3.connect(DB_PATH) as conn:
        if inc_deals:
            conn.execute("UPDATE users SET completed_deals = MAX(0, completed_deals + ?) WHERE user_id = ?", (int(inc_deals), user_id))
        parts: list[str] = []
        vals: list[Any] = []
        if completed_deals is not None:
            parts.append("completed_deals = ?")
            vals.append(max(0, int(completed_deals)))
        if rating is not None:
            parts.append("rating = ?")
            vals.append(max(0.0, min(5.0, float(rating))))
        if reviews_count is not None:
            parts.append("reviews_count = ?")
            vals.append(max(0, int(reviews_count)))
        if parts:
            vals.append(user_id)
            conn.execute(f"UPDATE users SET {', '.join(parts)} WHERE user_id = ?", vals)


def btn(
    text: str,
    *,
    cb: str | None = None,
    url: str | None = None,
    style: str | None = None,
    icon_emoji_id: str | None = None,
    **kwargs,
) -> InlineKeyboardButton:
    payload: dict[str, object] = {"text": text}
    if url:
        payload["url"] = url
    else:
        payload["callback_data"] = cb or "nav:main"
    fields = getattr(InlineKeyboardButton, "model_fields", {})
    if style and "style" in fields:
        payload["style"] = style
    eid = str(icon_emoji_id or "").strip()
    if eid.isdigit() and eid not in BAD_EMOJI_IDS and USE_CUSTOM_EMOJI and "icon_custom_emoji_id" in fields:
        payload["icon_custom_emoji_id"] = eid
    for k, v in kwargs.items():
        if v is not None and k in fields:
            payload[k] = v
    try:
        return InlineKeyboardButton(**payload)
    except TypeError:
        payload.pop("style", None)
        payload.pop("icon_custom_emoji_id", None)
        return InlineKeyboardButton(**payload)


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u0421\u043e\u0437\u0434\u0430\u0442\u044c \u0441\u0434\u0435\u043b\u043a\u0443", cb="deal:new", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("deal"))],
            [btn("\u041f\u0440\u043e\u0444\u0438\u043b\u044c", cb="nav:profile", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("profile"))],
            [
                btn("\u0412\u044b\u0432\u043e\u0434", cb="nav:withdraw", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("withdraw_btn")),
                btn("\u0420\u0435\u043a\u0432\u0438\u0437\u0438\u0442\u044b", cb="nav:wallets", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("wallet")),
            ],
            [
                btn("\u0420\u0435\u0444\u0435\u0440\u0430\u043b\u044b", cb="nav:referrals", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("ref")),
                btn("\u042f\u0437\u044b\u043a", cb="nav:lang", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("zh")),
            ],
            [btn("\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430", url=f"https://t.me/{SUPPORT_USERNAME}", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("support"))],
        ]
    )


def back_kb(target: str = "nav:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u041d\u0430\u0437\u0430\u0434", cb=target, style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))]
        ]
    )



def support_deal_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430", url=f"https://t.me/{SUPPORT_USERNAME}", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("support_chat"))],
            [btn("\u041d\u0430\u0437\u0430\u0434", cb="nav:main", style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))],
        ]
    )



def worker_buy_confirm_kb(deal_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn(f"\u041f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044c \u043e\u043f\u043b\u0430\u0442\u0443 #{deal_id}", cb=f"w:confirm_pay:{deal_id}", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("deal_payment"))],
            [btn("\u041e\u0442\u043c\u0435\u043d\u0430", cb=f"deal:cancel:{deal_id}", style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))],
        ]
    )



def seller_transfer_kb(deal_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u041f\u0435\u0440\u0435\u0434\u0430\u0442\u044c", url=f"https://t.me/{SUPPORT_USERNAME}", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("seller_transfer_btn"))],
            [btn("\u041f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044c \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0443", cb=f"seller:confirm_send:{deal_id}", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("deal_payment"))],
            [btn("\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430", url=f"https://t.me/{SUPPORT_USERNAME}", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("support_chat"))],
        ]
    )



def buyer_confirm_kb(deal_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u041f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044c \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0443", cb=f"buyer:confirm_recv:{deal_id}", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("deal_payment"))],
            [btn("\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430", url=f"https://t.me/{SUPPORT_USERNAME}", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("support_chat"))],
        ]
    )



def lang_kb(*, include_back: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [btn("\U0001f1f7\U0001f1fa \u0420\u0443\u0441\u0441\u043a\u0438\u0439", cb="lang:ru", style="primary")],
        [btn("\U0001f1ec\U0001f1e7 English", cb="lang:en", style="primary")],
        [btn("\u4e2d\u6587", cb="lang:zh", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("zh"))],
        [btn("\U0001f1f8\U0001f1e6 \u0627\u0644\u0639\u0631\u0628\u064a\u0629", cb="lang:ar", style="primary")],
    ]
    if include_back:
        rows.append([btn("\u041d\u0430\u0437\u0430\u0434", cb="nav:main", style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)



def wallets_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c TON", cb="wallet:add:gram", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("currency_gram"))],
            [btn("\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u043a\u0430\u0440\u0442\u0443", cb="wallet:add:card", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("currency_card"))],
            [btn("\u041d\u0430\u0437\u0430\u0434", cb="nav:main", style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))],
        ]
    )



def currency_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn("STARS", cb="deal:currency:STARS", style="success", icon_emoji_id=CUSTOM_EMOJI_IDS.get("currency_stars")),
                btn("TON", cb="deal:currency:TON", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("currency_gram")),
            ],
            [btn("CARD", cb="deal:currency:CARD", style="primary", icon_emoji_id=CUSTOM_EMOJI_IDS.get("currency_card"))],
            [btn("\u041d\u0430\u0437\u0430\u0434", cb="nav:main", style="danger", icon_emoji_id=CUSTOM_EMOJI_IDS.get("back"))],
        ]
    )



def strip_custom_emoji(text: str) -> str:
    return re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", text)


def _media_input(media_path: str) -> Any:
    cached = MEDIA_FILE_ID_CACHE.get(media_path)
    return cached if cached else FSInputFile(media_path)


def _cache_media(msg: Message, media_path: str) -> None:
    if msg.animation:
        MEDIA_FILE_ID_CACHE[media_path] = msg.animation.file_id
    elif msg.photo:
        MEDIA_FILE_ID_CACHE[media_path] = msg.photo[-1].file_id


async def send_screen(target: Message | CallbackQuery, text: str, kb: InlineKeyboardMarkup, media: str | None = None) -> None:
    is_cb = isinstance(target, CallbackQuery)
    msg = target.message if is_cb else target
    if msg is None:
        return
    candidates = [text]
    stripped = strip_custom_emoji(text)
    if stripped != text:
        candidates.append(stripped)

    has_media = bool(media and os.path.isfile(media))
    is_video = bool(media and media.lower().endswith(".mp4"))

    for idx, payload in enumerate(candidates):
        try:
            if is_cb:
                if has_media and (msg.photo or msg.animation):
                    m_obj = _media_input(media)
                    media_obj = (
                        InputMediaAnimation(media=m_obj, caption=payload)
                        if is_video
                        else InputMediaPhoto(media=m_obj, caption=payload)
                    )
                    sent = await msg.edit_media(media=media_obj, reply_markup=kb)
                    if isinstance(sent, Message):
                        _cache_media(sent, media)
                    return
                if not has_media and not msg.photo and not msg.animation:
                    await msg.edit_text(payload, reply_markup=kb, disable_web_page_preview=True)
                    return
                await msg.edit_caption(caption=payload, reply_markup=kb)
                return
            if has_media:
                m_obj = _media_input(media)
                sent = await (
                    msg.answer_animation(animation=m_obj, caption=payload, reply_markup=kb)
                    if is_video
                    else msg.answer_photo(photo=m_obj, caption=payload, reply_markup=kb)
                )
                _cache_media(sent, media)
                return
            await msg.answer(payload, reply_markup=kb, disable_web_page_preview=True)
            return
        except TelegramBadRequest as exc:
            err = str(exc)
            if "message is not modified" in err.lower():
                return
            if idx == 0:
                for m_id in re.findall(r'emoji-id="(\d+)"', payload):
                    BAD_EMOJI_IDS.add(m_id)
                logging.warning("TG_SEND_BAD_REQUEST idx=%s: %s", idx, err)
            continue
        except Exception as exc:
            logging.warning("send_screen attempt %s failed: %s", idx, exc)
            continue

    plain = re.sub(r"<[^>]+>", "", stripped)
    if is_cb:
        try:
            await msg.delete()
        except Exception:
            pass
    await msg.answer(plain, reply_markup=kb, parse_mode=None, disable_web_page_preview=True)


router = Router()


@router.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    await state.clear()
    upsert_user(m.from_user.id, m.from_user.username)
    raw_arg = (command.args or "").strip() if command else ""
    if raw_arg:
        deal_id = normalize_deal_id(raw_arg)
        deal = get_deal(deal_id)
        if deal:
            if deal["buyer_id"] is None and deal["creator_id"] != m.from_user.id:
                update_deal_status(deal["deal_id"], deal["status"], m.from_user.id)
                deal = get_deal(deal["deal_id"]) or deal
                seller = get_user(deal["creator_id"])
                buyer_tag = f"@{html.escape(m.from_user.username)}" if m.from_user.username else f"<code>{m.from_user.id}</code>"
                try:
                    await m.bot.send_message(
                        deal["creator_id"],
                        f"{buyer_tag} (<code>{m.from_user.id}</code>) \u043f\u0440\u0438\u0441\u043e\u0435\u0434\u0438\u043d\u0438\u043b\u0441\u044f \u043a \u0441\u0434\u0435\u043b\u043a\u0435 <b>#{deal['deal_id']}</b>!\n"
                        f"\u0423\u0441\u043f\u0435\u0448\u043d\u044b\u0445 \u0441\u0434\u0435\u043b\u043e\u043a: <b>{seller['completed_deals']}</b>\n\n"
                        f"{tg_emoji('deal_warning', '\u26a0\ufe0f')} \u041d\u0435 \u043f\u0435\u0440\u0435\u0434\u0430\u0432\u0430\u0439\u0442\u0435 \u0442\u043e\u0432\u0430\u0440 \u043d\u0430 @{SUPPORT_USERNAME}, \u043f\u043e\u043a\u0430 \u0431\u043e\u0442 \u043d\u0435 \u0443\u0432\u0435\u0434\u043e\u043c\u0438\u0442 \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044f \u043e\u0431 \u043e\u043f\u043b\u0430\u0442\u0435!",
                    )
                except Exception:
                    pass
            txt = (
                f"{tg_emoji('deal_hammer', '\U0001f528')} <b>\u0421\u0434\u0435\u043b\u043a\u0430 #{deal['deal_id']}:</b>\n"
                f"<blockquote>\u0421\u0443\u043c\u043c\u0430: {html.escape(deal['amount'])} {html.escape(deal['currency'])}\n"
                f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: {html.escape(deal['description'])}</blockquote>\n\n"
                f"{tg_emoji('support_chat', '\U0001f4ac')} <b>\u041e\u043f\u043b\u0430\u0442\u0430 \u0447\u0435\u0440\u0435\u0437 \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0443:</b>\n"
                f"<blockquote>\u041d\u0430\u0436\u043c\u0438\u0442\u0435 \u043a\u043d\u043e\u043f\u043a\u0443 \u00ab\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430\u00bb \u043d\u0438\u0436\u0435 \u2014 \u043e\u043f\u0435\u0440\u0430\u0442\u043e\u0440 \u043f\u043e\u0434\u0441\u043a\u0430\u0436\u0435\u0442, \u043a\u0430\u043a \u043e\u043f\u043b\u0430\u0442\u0438\u0442\u044c.\n\n"
                f"{tg_emoji('deal_pointer', '\U0001f449')} @{SUPPORT_USERNAME}</blockquote>\n\n"
                f"<i>\u041f\u043e\u0441\u043b\u0435 \u0443\u0441\u043f\u0435\u0448\u043d\u043e\u0439 \u043e\u043f\u043b\u0430\u0442\u044b \u0441\u0442\u0430\u0442\u0443\u0441 \u0441\u0434\u0435\u043b\u043a\u0438 \u0438\u0437\u043c\u0435\u043d\u0438\u0442\u0441\u044f, \u0438 \u043f\u0440\u043e\u0434\u0430\u0432\u0435\u0446 \u043f\u043e\u043b\u0443\u0447\u0438\u0442 \u0443\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u0435!</i>"
            )
            await send_screen(m, txt, support_deal_kb(), BANNER_DEAL)
            return
        await send_screen(m, "\u0421\u0434\u0435\u043b\u043a\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430.", back_kb("nav:main"), BANNER_DEAL)
        return
    txt = (
        "\U0001f1ec\U0001f1e7 Select language:\n\n"
        "\U0001f1f7\U0001f1fa \u0412\u044b\u0431\u0435\u0440\u0438\u0442\u0435 \u044f\u0437\u044b\u043a:\n\n"
        f"{tg_emoji('zh', '\U0001f1e8\U0001f1f3')} \u9009\u62e9\u8bed\u8a00\uff1a\n\n"
        "\U0001f1f8\U0001f1e6 \u0627\u062e\u062a\u0631 \u0627\u0644\u0644\u063a\u0629:"
    )
    await send_screen(m, txt, lang_kb(include_back=False), BANNER_LANG)


@router.message(Command("worker"))
async def cmd_worker(m: Message, command: CommandObject) -> None:
    upsert_user(m.from_user.id, m.from_user.username)
    if not is_admin(m.from_user.id):
        await m.answer("\u041d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e \u043f\u0440\u0430\u0432.")
        return
    arg = (command.args or "").strip()
    if not arg:
        await m.answer("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: <code>/worker id_\u0438\u043b\u0438_@username</code>")
        return
    target_id, uname = resolve_user_target(arg)
    if target_id is None:
        await m.answer(f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c @{html.escape(uname or arg)} \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d \u0432 \u0431\u0430\u0437\u0435.")
        return
    set_worker(target_id, m.from_user.id)
    await m.answer(f"{tg_emoji('deal_payment', '\u2705')} \u0414\u043e\u0441\u0442\u0443\u043f \u0432\u043e\u0440\u043a\u0435\u0440\u0430 \u0432\u044b\u0434\u0430\u043d \u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044e <code>{target_id}</code>.")
    try:
        await m.bot.send_message(target_id, "\U0001f986 \u0412\u0430\u043c \u0432\u044b\u0434\u0430\u043d \u0434\u043e\u0441\u0442\u0443\u043f \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430. \u0412\u0432\u0435\u0434\u0438\u0442\u0435 /panel")
    except Exception:
        pass


@router.message(Command("unworker"))
async def cmd_unworker(m: Message, command: CommandObject) -> None:
    if not is_admin(m.from_user.id):
        await m.answer("\u041d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e \u043f\u0440\u0430\u0432.")
        return
    target_id, _ = resolve_user_target((command.args or "").strip())
    if target_id is None:
        await m.answer("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: <code>/unworker id_\u0438\u043b\u0438_@username</code>")
        return
    remove_worker(target_id)
    await m.answer(f"\U0001f5d1 \u0414\u043e\u0441\u0442\u0443\u043f \u0432\u043e\u0440\u043a\u0435\u0440\u0430 \u0441\u043d\u044f\u0442 \u0441 <code>{target_id}</code>.")


@router.message(Command("workers"))
async def cmd_workers(m: Message) -> None:
    if not is_admin(m.from_user.id):
        await m.answer("\u041d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e \u043f\u0440\u0430\u0432.")
        return
    ids = list_workers()
    if not ids:
        await m.answer("\u0421\u043f\u0438\u0441\u043e\u043a \u0432\u043e\u0440\u043a\u0435\u0440\u043e\u0432 \u043f\u0443\u0441\u0442 (\u0430\u0434\u043c\u0438\u043d \u0438\u043c\u0435\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f \u0432\u0441\u0435\u0433\u0434\u0430).")
        return
    await m.answer("<b>\u0412\u043e\u0440\u043a\u0435\u0440\u044b:</b>\n" + "\n".join(f"\u2022 <code>{wid}</code>" for wid in ids))


@router.message(Command("panel"))
async def cmd_panel(m: Message) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    await m.answer(
        "\U0001f986 <b>\u041f\u0440\u0438\u0432\u0435\u0442\u0441\u0442\u0432\u0443\u044e, \u0432\u043e\u0440\u043a\u0435\u0440!</b>\n\n"
        "<b>\u041d\u0430\u0448\u0438 \u043a\u043e\u043c\u0430\u043d\u0434\u044b:</b>\n"
        "\u2022 <code>/buy #\u043a\u043e\u0434_\u0441\u0434\u0435\u043b\u043a\u0438</code> \u2014 \u043e\u043f\u043b\u0430\u0442\u0430 \u0441\u0434\u0435\u043b\u043a\u0438\n"
        "\u2022 <code>/set_sdel id_\u0438\u043b\u0438_@user \u0447\u0438\u0441\u043b\u043e</code> \u2014 \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u0442\u044c \u0443\u0441\u043f\u0435\u0448\u043d\u044b\u0435 \u0441\u0434\u0435\u043b\u043a\u0438\n"
        "\u2022 <code>/set_ret id_\u0438\u043b\u0438_@user \u0440\u0435\u0439\u0442\u0438\u043d\u0433 [\u043e\u0442\u0437\u044b\u0432\u044b]</code> \u2014 \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u0442\u044c \u0440\u0435\u0439\u0442\u0438\u043d\u0433\n"
        "\u2022 <code>/twodeal id_\u0438\u043b\u0438_@user</code> \u2014 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u043e \u0432\u0442\u043e\u0440\u043e\u0439 \u0441\u0434\u0435\u043b\u043a\u0435\n"
        "\u2022 <code>/threedeal id_\u0438\u043b\u0438_@user</code> \u2014 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u043e \u0442\u0440\u0435\u0442\u044c\u0435\u0439 \u0441\u0434\u0435\u043b\u043a\u0435"
    )


@router.message(Command("buy"))
async def cmd_buy(m: Message, command: CommandObject) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    deal_id = normalize_deal_id(command.args or "")
    if not deal_id:
        await m.answer("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: <code>/buy #\u043a\u043e\u0434_\u0441\u0434\u0435\u043b\u043a\u0438</code>")
        return
    deal = get_deal(deal_id)
    if not deal:
        await m.answer(f"\u0421\u0434\u0435\u043b\u043a\u0430 <code>#{html.escape(deal_id)}</code> \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430.")
        return
    buyer_id = deal["buyer_id"] or m.from_user.id
    buyer = get_user(buyer_id)
    buyer_label = f"@{buyer['username']}" if buyer.get("username") else str(buyer_id)
    await m.answer(
        f"\u0412\u044b \u0443\u0432\u0435\u0440\u0435\u043d\u044b \u0447\u0442\u043e \u0445\u043e\u0442\u0438\u0442\u0435 \u043f\u0440\u043e\u0432\u0435\u0441\u0442\u0438 \u043e\u043f\u043b\u0430\u0442\u0443 \u043f\u043e \u0441\u0434\u0435\u043b\u043a\u0435 <code>#{deal['deal_id']}</code>?\n\n"
        f"<blockquote>\u041f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044c: {html.escape(buyer_label)} (<code>{buyer_id}</code>)\n"
        f"\u0421\u0443\u043c\u043c\u0430: {html.escape(deal['amount'])} {html.escape(deal['currency'])}\n"
        f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: {html.escape(deal['description'])}</blockquote>",
        reply_markup=worker_buy_confirm_kb(deal["deal_id"]),
    )


@router.callback_query(F.data.startswith("w:confirm_pay:"))
async def cb_worker_confirm_pay(c: CallbackQuery) -> None:
    if not is_worker(c.from_user.id):
        await c.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430", show_alert=True)
        return
    deal_id = normalize_deal_id(c.data.split(":", 2)[2])
    deal = get_deal(deal_id)
    if not deal:
        await c.answer("\u0421\u0434\u0435\u043b\u043a\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430", show_alert=True)
        return
    buyer_id = deal["buyer_id"] or c.from_user.id
    update_deal_status(deal_id, "paid", buyer_id)

    buyer_msg = (
        f"{tg_emoji('deal_hammer', '\U0001f528')} <b>\u0421\u0434\u0435\u043b\u043a\u0430 #{deal_id}:</b>\n"
        f"<blockquote>\u0421\u0443\u043c\u043c\u0430: {html.escape(deal['amount'])} {html.escape(deal['currency'])}\n"
        f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: {html.escape(deal['description'])}</blockquote>\n\n"
        "\u2605 \u0421\u0442\u0430\u0442\u0443\u0441 \u0441\u0434\u0435\u043b\u043a\u0438: <u>\u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044c \u0443\u0441\u043f\u0435\u0448\u043d\u043e \u043e\u043f\u043b\u0430\u0442\u0438\u043b</u>\n\n"
        f"{tg_emoji('deal_warning', '\u26a0\ufe0f')} \u0414\u043e\u0436\u0434\u0438\u0442\u0435\u0441\u044c, \u043f\u043e\u043a\u0430 \u043f\u0440\u043e\u0434\u0430\u0432\u0435\u0446 \u043f\u0435\u0440\u0435\u0434\u0430\u0441\u0442 \u0442\u043e\u0432\u0430\u0440 \u043d\u0430 \u0430\u043a\u043a\u0430\u0443\u043d\u0442 @{SUPPORT_USERNAME}, \u0430 \u0437\u0430\u0442\u0435\u043c \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u0435 \u044d\u0442\u043e \u0432 \u0431\u043e\u0442\u0435!"
    )
    seller_msg = (
        f"{tg_emoji('deal_hammer', '\U0001f528')} <b>\u0421\u0434\u0435\u043b\u043a\u0430 #{deal_id}:</b>\n"
        f"<blockquote>\u0421\u0443\u043c\u043c\u0430: {html.escape(deal['amount'])} {html.escape(deal['currency'])}\n"
        f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: {html.escape(deal['description'])}</blockquote>\n\n"
        "\u2605 \u0421\u0442\u0430\u0442\u0443\u0441 \u0441\u0434\u0435\u043b\u043a\u0438: <u>\u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044c \u0443\u0441\u043f\u0435\u0448\u043d\u043e \u043e\u043f\u043b\u0430\u0442\u0438\u043b</u>\n"
        f"{tg_emoji('seller_hand_down', '\U0001f447')} \u041f\u0415\u0420\u0415\u0414\u0410\u0412\u0410\u0419\u0422\u0415 \u0422\u041e\u0412\u0410\u0420 \u0422\u041e\u041b\u042c\u041a\u041e {tg_emoji('seller_hand_down', '\U0001f447')}\n"
        f"\u203c\ufe0f @{SUPPORT_USERNAME} \u203c\ufe0f\n\n"
        "<i>\u0412 \u043f\u0440\u043e\u0442\u0438\u0432\u043d\u043e\u043c \u0441\u043b\u0443\u0447\u0430\u0435 \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044c \u043d\u0435 \u0441\u043c\u043e\u0436\u0435\u0442 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044c \u043f\u043e\u043b\u0443\u0447\u0435\u043d\u0438\u0435 \u0442\u043e\u0432\u0430\u0440\u0430, \u0430 \u0432\u044b \u043d\u0435 \u0441\u043c\u043e\u0436\u0435\u0442\u0435 \u043f\u043e\u043b\u0443\u0447\u0438\u0442\u044c \u043e\u043f\u043b\u0430\u0442\u0443.</i>"
    )
    try:
        await c.bot.send_message(buyer_id, buyer_msg, reply_markup=buyer_confirm_kb(deal_id))
    except Exception:
        pass
    try:
        await c.bot.send_message(deal["creator_id"], seller_msg, reply_markup=seller_transfer_kb(deal_id))
    except Exception:
        pass
    await c.message.edit_text(f"{tg_emoji('deal_payment', '\u2705')} \u041e\u043f\u043b\u0430\u0442\u0430 \u043f\u043e \u0441\u0434\u0435\u043b\u043a\u0435 <code>#{deal_id}</code> \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u0430.")
    await c.answer()


@router.callback_query(F.data.startswith("seller:confirm_send:"))
async def cb_seller_confirm_send(c: CallbackQuery) -> None:
    deal_id = normalize_deal_id(c.data.split(":", 2)[2])
    deal = get_deal(deal_id)
    if not deal:
        await c.answer("\u0421\u0434\u0435\u043b\u043a\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430", show_alert=True)
        return
    if c.from_user.id != deal["creator_id"] and not is_worker(c.from_user.id):
        await c.answer("\u0422\u043e\u043b\u044c\u043a\u043e \u043f\u0440\u043e\u0434\u0430\u0432\u0435\u0446 \u043c\u043e\u0436\u0435\u0442 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044c \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0443", show_alert=True)
        return
    update_deal_status(deal_id, "sent_by_seller")
    buyer_id = deal["buyer_id"]
    if buyer_id:
        msg = (
            f"{tg_emoji('deal_hammer', '\U0001f528')} <b>\u0421\u0434\u0435\u043b\u043a\u0430 #{deal_id}:</b>\n"
            f"<blockquote>\u0421\u0443\u043c\u043c\u0430: {html.escape(deal['amount'])} {html.escape(deal['currency'])}\n"
            f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: {html.escape(deal['description'])}</blockquote>\n\n"
            "\u2605 \u0421\u0442\u0430\u0442\u0443\u0441 \u0441\u0434\u0435\u043b\u043a\u0438: <u>\u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044c \u043e\u043f\u043b\u0430\u0442\u0438\u043b, \u043f\u0440\u043e\u0434\u0430\u0432\u0435\u0446 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u043b \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0443 \u0442\u043e\u0432\u0430\u0440\u0430</u>\n\n"
            f"<i>\u041f\u0440\u043e\u0432\u0435\u0440\u044c\u0442\u0435 \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0443 \u0442\u043e\u0432\u0430\u0440\u0430 \u043d\u0430 @{SUPPORT_USERNAME} \u0438 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u0435 \u044d\u0442\u043e \u0432 \u0441\u0438\u0441\u0442\u0435\u043c\u0435 \u0431\u043e\u0442\u0430.</i>"
        )
        try:
            await c.bot.send_message(buyer_id, msg, reply_markup=buyer_confirm_kb(deal_id))
        except Exception:
            pass
    await c.message.edit_text(f"{tg_emoji('deal_payment', '\u2705')} \u041f\u0435\u0440\u0435\u0434\u0430\u0447\u0430 \u0442\u043e\u0432\u0430\u0440\u0430 \u043f\u043e \u0441\u0434\u0435\u043b\u043a\u0435 <code>#{deal_id}</code> \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u0430.")
    await c.answer("\u041f\u0435\u0440\u0435\u0434\u0430\u0447\u0430 \u0437\u0430\u0444\u0438\u043a\u0441\u0438\u0440\u043e\u0432\u0430\u043d\u0430")


@router.callback_query(F.data.startswith("buyer:confirm_recv:"))
async def cb_buyer_confirm_recv(c: CallbackQuery) -> None:
    deal_id = normalize_deal_id(c.data.split(":", 2)[2])
    deal = get_deal(deal_id)
    if not deal:
        await c.answer("\u0421\u0434\u0435\u043b\u043a\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430", show_alert=True)
        return
    update_deal_status(deal_id, "completed", deal["buyer_id"] or c.from_user.id)
    update_user_stats(deal["creator_id"], inc_deals=1)
    done_txt = f"{tg_emoji('deal_payment', '\u2705')} \u0421\u0434\u0435\u043b\u043a\u0430 <b>#{deal_id}</b> \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0430! \u041f\u043e\u043b\u0443\u0447\u0435\u043d\u0438\u0435 \u0442\u043e\u0432\u0430\u0440\u0430 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u043e \u0447\u0435\u0440\u0435\u0437 @{SUPPORT_USERNAME}."
    await c.message.edit_text(done_txt, reply_markup=support_deal_kb())
    try:
        await c.bot.send_message(deal["creator_id"], done_txt)
    except Exception:
        pass
    try:
        await c.bot.send_message(ADMIN_ID, f"\u2139\ufe0f \u0421\u0434\u0435\u043b\u043a\u0430 #{deal_id} \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0430 \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u0435\u043c <code>{c.from_user.id}</code>.")
    except Exception:
        pass
    await c.answer("\u0421\u0434\u0435\u043b\u043a\u0430 \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0430")


@router.message(Command("set_sdel"))
async def cmd_set_sdel(m: Message, command: CommandObject) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    parts = (command.args or "").split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await m.answer("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: <code>/set_sdel id_\u0438\u043b\u0438_@user \u0447\u0438\u0441\u043b\u043e</code>")
        return
    target_id, uname = resolve_user_target(parts[0])
    if target_id is None:
        await m.answer(f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c @{html.escape(uname or parts[0])} \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d.")
        return
    val = int(parts[1])
    update_user_stats(target_id, completed_deals=val)
    await m.answer(f"\u2705 \u0414\u043b\u044f <code>{target_id}</code> \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d\u043e \u0443\u0441\u043f\u0435\u0448\u043d\u044b\u0445 \u0441\u0434\u0435\u043b\u043e\u043a: <b>{val}</b>")


@router.message(Command("set_ret"))
async def cmd_set_ret(m: Message, command: CommandObject) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    parts = (command.args or "").split()
    if len(parts) < 2:
        await m.answer("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: <code>/set_ret id_\u0438\u043b\u0438_@user \u0440\u0435\u0439\u0442\u0438\u043d\u0433 [\u043e\u0442\u0437\u044b\u0432\u044b]</code>")
        return
    target_id, uname = resolve_user_target(parts[0])
    if target_id is None:
        await m.answer(f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c @{html.escape(uname or parts[0])} \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d.")
        return
    try:
        rating = float(parts[1].replace(",", "."))
    except ValueError:
        await m.answer("\u041d\u0435\u043a\u043e\u0440\u0440\u0435\u043a\u0442\u043d\u044b\u0439 \u0440\u0435\u0439\u0442\u0438\u043d\u0433.")
        return
    reviews = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
    update_user_stats(target_id, rating=rating, reviews_count=reviews)
    await m.answer(f"\u2705 \u0414\u043b\u044f <code>{target_id}</code> \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d \u0440\u0435\u0439\u0442\u0438\u043d\u0433: <b>{max(0.0, min(5.0, rating)):.1f}/5</b>")


@router.message(Command("twodeal"))
async def cmd_twodeal(m: Message, command: CommandObject) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    target_id, uname = resolve_user_target((command.args or "").strip())
    if target_id is None:
        await m.answer(f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c @{html.escape(uname or (command.args or ''))} \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d.")
        return
    await m.bot.send_message(target_id, f"\u26a0\ufe0f \u0414\u043b\u044f \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u043e\u0431\u043c\u0435\u043d\u0430 \u0442\u0440\u0435\u0431\u0443\u0435\u0442\u0441\u044f \u043f\u0440\u043e\u0432\u0435\u0434\u0435\u043d\u0438\u0435 <b>\u0432\u0442\u043e\u0440\u043e\u0439 \u0441\u0434\u0435\u043b\u043a\u0438</b>. \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430: @{SUPPORT_USERNAME}")
    await m.answer(f"\u2705 \u0423\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u0435 \u043e \u0432\u0442\u043e\u0440\u043e\u0439 \u0441\u0434\u0435\u043b\u043a\u0435 \u043e\u0442\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u043e <code>{target_id}</code>.")


@router.message(Command("threedeal"))
async def cmd_threedeal(m: Message, command: CommandObject) -> None:
    if not is_worker(m.from_user.id):
        await m.answer("\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u043e\u043c\u0430\u043d\u0434\u0430\u043c \u0432\u043e\u0440\u043a\u0435\u0440\u0430.")
        return
    target_id, uname = resolve_user_target((command.args or "").strip())
    if target_id is None:
        await m.answer(f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c @{html.escape(uname or (command.args or ''))} \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d.")
        return
    await m.bot.send_message(target_id, f"\u26a0\ufe0f \u0414\u043b\u044f \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u043e\u0431\u043c\u0435\u043d\u0430 \u0442\u0440\u0435\u0431\u0443\u0435\u0442\u0441\u044f \u043f\u0440\u043e\u0432\u0435\u0434\u0435\u043d\u0438\u0435 <b>\u0442\u0440\u0435\u0442\u044c\u0435\u0439 \u0441\u0434\u0435\u043b\u043a\u0438</b>. \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430: @{SUPPORT_USERNAME}")
    await m.answer(f"\u2705 \u0423\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u0435 \u043e \u0442\u0440\u0435\u0442\u044c\u0435\u0439 \u0441\u0434\u0435\u043b\u043a\u0435 \u043e\u0442\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u043e <code>{target_id}</code>.")


@router.callback_query(F.data.startswith("deal:cancel:"))
async def cb_deal_cancel(c: CallbackQuery) -> None:
    deal_id = normalize_deal_id(c.data.split(":", 2)[2])
    update_deal_status(deal_id, "cancelled")
    await c.message.edit_text(f"\u274c \u0421\u0434\u0435\u043b\u043a\u0430 <code>#{deal_id}</code> \u043e\u0442\u043c\u0435\u043d\u0435\u043d\u0430.")
    await c.answer("\u0421\u0434\u0435\u043b\u043a\u0430 \u043e\u0442\u043c\u0435\u043d\u0435\u043d\u0430")


@router.callback_query(F.data == "nav:main")
async def cb_main(c: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    upsert_user(c.from_user.id, c.from_user.username)
    txt = (
        f"{tg_emoji('verified_badge', '\u2714\ufe0f')} <b>Bot \u00b7 \u041e\u0444\u0438\u0446\u0438\u0430\u043b\u044c\u043d\u0430\u044f OTC-\u043f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u0430</b>\n\n"
        f"{tg_emoji('shield_info', '\u2611\ufe0f')} \u041c\u044b \u043f\u0440\u0435\u0434\u043e\u0441\u0442\u0430\u0432\u043b\u044f\u0435\u043c \u043f\u043e\u043b\u043d\u043e\u0441\u0442\u044c\u044e \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0437\u0438\u0440\u043e\u0432\u0430\u043d\u043d\u044b\u0439 \u0441\u0435\u0440\u0432\u0438\u0441 \u0433\u0430\u0440\u0430\u043d\u0442\u0430 \u0434\u043b\u044f \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\u0433\u043e \u043e\u0431\u043c\u0435\u043d\u0430 \u0446\u0438\u0444\u0440\u043e\u0432\u044b\u043c\u0438 \u0430\u043a\u0442\u0438\u0432\u0430\u043c\u0438.\n\n"
        f"{tg_emoji('shield_info', '\u2611\ufe0f')} <b>\u041f\u043e\u0447\u0435\u043c\u0443 \u0432\u044b\u0431\u0438\u0440\u0430\u044e\u0442 \u043d\u0430\u0441?</b>\n"
        "<blockquote>\u2022 \u0421\u0440\u0435\u0434\u0441\u0442\u0432\u0430 \u0431\u043b\u043e\u043a\u0438\u0440\u0443\u044e\u0442\u0441\u044f \u0432 \u0431\u043b\u043e\u043a\u0447\u0435\u0439\u043d\u0435 \u2014 \u043f\u0440\u043e\u0437\u0440\u0430\u0447\u043d\u043e \u0438 \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\n"
        "\u2022 \u0410\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0430\u044f \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043e\u043f\u043b\u0430\u0442\u044b \u0438 \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0438 \u0442\u043e\u0432\u0430\u0440\u0430\n"
        "\u2022 \u0421\u0438\u0441\u0442\u0435\u043c\u0430 \u0440\u0435\u0439\u0442\u0438\u043d\u0433\u0430 \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u0435\u0439 \u0438 \u043f\u0440\u043e\u0434\u0430\u0432\u0446\u043e\u0432\n"
        "\u2022 \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430 24/7</blockquote>\n\n"
        f"{tg_emoji('support_chat', '\U0001f4ac')} \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430: @{SUPPORT_USERNAME}"
    )
    await send_screen(c, txt, main_menu_kb(), BANNER_MAIN)
    await c.answer()


@router.callback_query(F.data == "nav:referrals")
async def cb_ref(c: CallbackQuery) -> None:
    u = upsert_user(c.from_user.id, c.from_user.username)
    txt = (
        f"{tg_emoji('ref', '\U0001f465')} <b>\u0420\u0435\u0444\u0435\u0440\u0430\u043b\u044c\u043d\u0430\u044f \u043f\u0440\u043e\u0433\u0440\u0430\u043c\u043c\u0430:</b>\n"
        f"<blockquote>https://t.me/{REF_BOT_USERNAME}?start={u['ref_code']}</blockquote>"
    )
    await send_screen(c, txt, back_kb("nav:main"), BANNER_REF)
    await c.answer()


@router.callback_query(F.data == "nav:lang")
async def cb_lang(c: CallbackQuery) -> None:
    upsert_user(c.from_user.id, c.from_user.username)
    txt = f"\U0001f1ec\U0001f1e7 Select language:\n\U0001f1f7\U0001f1fa \u0412\u044b\u0431\u0435\u0440\u0438\u0442\u0435 \u044f\u0437\u044b\u043a:\n{tg_emoji('zh', '\U0001f1e8\U0001f1f3')} \u9009\u62e9\u8bed\u8a00\uff1a\n\U0001f1f8\U0001f1e6 \u0627\u062e\u062a\u0631 \u0627\u0644\u0644\u063a\u0629:"
    await send_screen(c, txt, lang_kb(include_back=True), BANNER_LANG)
    await c.answer()


@router.callback_query(F.data.startswith("lang:"))
async def cb_lang_set(c: CallbackQuery) -> None:
    set_user_lang(c.from_user.id, c.data.split(":", 1)[1])
    u = upsert_user(c.from_user.id, c.from_user.username)
    await c.answer(f"\u042f\u0437\u044b\u043a: {u['lang'].upper()}")
    txt = (
        f"{tg_emoji('verified_badge', '\u2714\ufe0f')} <b>Bot \u00b7 \u041e\u0444\u0438\u0446\u0438\u0430\u043b\u044c\u043d\u0430\u044f OTC-\u043f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u0430</b>\n\n"
        f"{tg_emoji('shield_info', '\u2611\ufe0f')} \u041c\u044b \u043f\u0440\u0435\u0434\u043e\u0441\u0442\u0430\u0432\u043b\u044f\u0435\u043c \u043f\u043e\u043b\u043d\u043e\u0441\u0442\u044c\u044e \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0437\u0438\u0440\u043e\u0432\u0430\u043d\u043d\u044b\u0439 \u0441\u0435\u0440\u0432\u0438\u0441 \u0433\u0430\u0440\u0430\u043d\u0442\u0430 \u0434\u043b\u044f \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\u0433\u043e \u043e\u0431\u043c\u0435\u043d\u0430 \u0446\u0438\u0444\u0440\u043e\u0432\u044b\u043c\u0438 \u0430\u043a\u0442\u0438\u0432\u0430\u043c\u0438.\n\n"
        f"{tg_emoji('shield_info', '\u2611\ufe0f')} <b>\u041f\u043e\u0447\u0435\u043c\u0443 \u0432\u044b\u0431\u0438\u0440\u0430\u044e\u0442 \u043d\u0430\u0441?</b>\n"
        "<blockquote>\u2022 \u0421\u0440\u0435\u0434\u0441\u0442\u0432\u0430 \u0431\u043b\u043e\u043a\u0438\u0440\u0443\u044e\u0442\u0441\u044f \u0432 \u0431\u043b\u043e\u043a\u0447\u0435\u0439\u043d\u0435 \u2014 \u043f\u0440\u043e\u0437\u0440\u0430\u0447\u043d\u043e \u0438 \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\n"
        "\u2022 \u0410\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0430\u044f \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043e\u043f\u043b\u0430\u0442\u044b \u0438 \u043f\u0435\u0440\u0435\u0434\u0430\u0447\u0438 \u0442\u043e\u0432\u0430\u0440\u0430\n"
        "\u2022 \u0421\u0438\u0441\u0442\u0435\u043c\u0430 \u0440\u0435\u0439\u0442\u0438\u043d\u0433\u0430 \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u0435\u0439 \u0438 \u043f\u0440\u043e\u0434\u0430\u0432\u0446\u043e\u0432\n"
        "\u2022 \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430 24/7</blockquote>\n\n"
        f"{tg_emoji('support_chat', '\U0001f4ac')} \u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430: @{SUPPORT_USERNAME}"
    )
    await send_screen(c, txt, main_menu_kb(), BANNER_MAIN)


@router.callback_query(F.data == "nav:wallets")
async def cb_wallets(c: CallbackQuery) -> None:
    u = upsert_user(c.from_user.id, c.from_user.username)
    txt = (
        f"{tg_emoji('wallet', '\U0001f45b')} <b>\u0420\u0435\u043a\u0432\u0438\u0437\u0438\u0442\u044b:</b>\n"
        f"TON: <code>{html.escape(u['gram_wallet'] or '\u2014')}</code>\n"
        f"\u041a\u0430\u0440\u0442\u0430: <code>{html.escape(u['card_details'] or '\u2014')}</code>"
    )
    await send_screen(c, txt, wallets_kb(), BANNER_WALLETS)
    await c.answer()


@router.callback_query(F.data.startswith("wallet:add:"))
async def cb_wallet_add(c: CallbackQuery, state: FSMContext) -> None:
    kind = c.data.split(":")[-1]
    await state.set_state(DealStates.waiting_wallet_value)
    await state.update_data(wallet_kind=kind)
    prompt = (
        f"{tg_emoji('currency_gram', '\U0001f48e')} \u0412\u0432\u0435\u0434\u0438\u0442\u0435 TON \u0430\u0434\u0440\u0435\u0441:"
        if kind == "gram"
        else f"{tg_emoji('currency_card', '\U0001f4b3')} \u0412\u0432\u0435\u0434\u0438\u0442\u0435 \u0440\u0435\u043a\u0432\u0438\u0437\u0438\u0442\u044b \u043a\u0430\u0440\u0442\u044b:"
    )
    await send_screen(c, prompt, back_kb("nav:wallets"), BANNER_WALLETS)
    await c.answer()


@router.message(DealStates.waiting_wallet_value)
async def msg_wallet_val(m: Message, state: FSMContext) -> None:
    d = await state.get_data()
    val = (m.text or "").strip()
    set_user_wallet(m.from_user.id, d.get("wallet_kind", "gram"), val)
    await state.clear()
    await send_screen(m, f"{tg_emoji('deal_payment', '\u2705')} \u0421\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e: <code>{html.escape(val)}</code>", wallets_kb(), BANNER_WALLETS)


@router.callback_query(F.data == "nav:profile")
async def cb_profile(c: CallbackQuery) -> None:
    u = upsert_user(c.from_user.id, c.from_user.username)
    bal = int(u["balance_stars"] or 0)
    bal_label = f"{bal} STARS" if bal > 0 else "\u2014"
    txt = (
        f"{tg_emoji('profile', '\U0001f464')} <b>\u041f\u0440\u043e\u0444\u0438\u043b\u044c:</b>\n\n"
        f"{tg_emoji('withdraw_btn', '\U0001f4e4')} <b>\u0411\u0430\u043b\u0430\u043d\u0441:</b> {bal_label}\n"
        f"{tg_emoji('profile_stats', '\U0001f4ca')} <b>\u0423\u0441\u043f\u0435\u0448\u043d\u044b\u0435 \u0441\u0434\u0435\u043b\u043a\u0438:</b> {u['completed_deals']}\n"
        f"{tg_emoji('currency_stars', '\u2b50')} <b>\u0420\u0435\u0439\u0442\u0438\u043d\u0433:</b> {u['rating']:.1f}/5 ({u['reviews_count']})"
    )
    await send_screen(c, txt, back_kb("nav:main"), BANNER_PROFILE)
    await c.answer()


@router.callback_query(F.data == "nav:withdraw")
async def cb_withdraw(c: CallbackQuery) -> None:
    u = upsert_user(c.from_user.id, c.from_user.username)
    bal = int(u["balance_stars"] or 0)
    bal_txt = f"{bal} STARS" if bal > 0 else "\u2014"
    txt = f"{tg_emoji('withdraw_btn', '\U0001f4e4')} <b>\u0412\u044b\u0432\u043e\u0434</b>\n\u0411\u0430\u043b\u0430\u043d\u0441: <b>{bal_txt}</b>.\n\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430: @{SUPPORT_USERNAME}"
    await send_screen(c, txt, back_kb("nav:profile"), BANNER_PROFILE)
    await c.answer()


@router.callback_query(F.data == "deal:new")
async def cb_deal_new(c: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await send_screen(c, f"{tg_emoji('deal', '\U0001f381')} <b>\u0412\u044b\u0431\u0435\u0440\u0438\u0442\u0435 \u0432\u0430\u043b\u044e\u0442\u0443 \u0441\u0434\u0435\u043b\u043a\u0438:</b>", currency_kb(), BANNER_DEAL)
    await c.answer()


@router.callback_query(F.data.startswith("deal:currency:"))
async def cb_deal_cur(c: CallbackQuery, state: FSMContext) -> None:
    cur = c.data.split(":")[-1]
    await state.update_data(currency=cur)
    await state.set_state(DealStates.waiting_amount)
    await send_screen(c, f"{tg_emoji('deal_pointer', '\U0001f449')} \u0412\u0430\u043b\u044e\u0442\u0430: <b>{cur}</b>\n\u0412\u0432\u0435\u0434\u0438\u0442\u0435 \u0441\u0443\u043c\u043c\u0443 \u0441\u0434\u0435\u043b\u043a\u0438:", back_kb("deal:new"), BANNER_DEAL)
    await c.answer()


@router.message(DealStates.waiting_amount)
async def msg_deal_amt(m: Message, state: FSMContext) -> None:
    await state.update_data(amount=(m.text or "").strip())
    await state.set_state(DealStates.waiting_description)
    await send_screen(m, f"{tg_emoji('deal_pointer', '\U0001f449')} \u0412\u0432\u0435\u0434\u0438\u0442\u0435 \u043e\u043f\u0438\u0441\u0430\u043d\u0438\u0435 \u0442\u043e\u0432\u0430\u0440\u0430 / \u043f\u043e\u0434\u0430\u0440\u043a\u0430:", back_kb("deal:new"), BANNER_DEAL)


@router.message(DealStates.waiting_description)
async def msg_deal_desc(m: Message, state: FSMContext) -> None:
    d = await state.get_data()
    await state.clear()
    upsert_user(m.from_user.id, m.from_user.username)
    deal_id = uuid.uuid4().hex[:8]
    cur, amt, desc = d.get("currency", "STARS"), d.get("amount", "0"), (m.text or "").strip()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO deals (deal_id, creator_id, currency, amount, description, status) VALUES (?, ?, ?, ?, ?, 'open')",
            (deal_id, m.from_user.id, cur, amt, desc),
        )
    me = await m.bot.get_me()
    link = f"https://t.me/{me.username}?start={deal_id}"
    txt = (
        f"{tg_emoji('deal_payment', '\u2705')} <b>\u0421\u0434\u0435\u043b\u043a\u0430 \u0441\u043e\u0437\u0434\u0430\u043d\u0430!</b>\n\n"
        f"\u041d\u043e\u043c\u0435\u0440 \u0441\u0434\u0435\u043b\u043a\u0438: <code>#{deal_id}</code>\n"
        f"\u0421\u0443\u043c\u043c\u0430: <code>{html.escape(amt)}</code> {html.escape(cur)}\n"
        f"\u041e\u043f\u0438\u0441\u0430\u043d\u0438\u0435: <code>{html.escape(desc)}</code>\n\n"
        f"\u0421\u0441\u044b\u043b\u043a\u0430 \u0434\u043b\u044f \u043f\u043e\u043a\u0443\u043f\u0430\u0442\u0435\u043b\u044f:\n"
        f"<code>{link}</code>"
    )
    await send_screen(m, txt, back_kb("nav:main"), BANNER_DEAL)



def dump_kb_debug() -> None:
    logging.info("MAIN_KB_DUMP: %s", main_menu_kb().model_dump_json())


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("BOT_TOKEN is not set")
    init_db(DB_PATH)
    dump_kb_debug()
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
