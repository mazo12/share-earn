"""Telegram bot core shared by both run modes.

  * webhook  (free hosting / Render): the web process receives updates at
             POST /tg/webhook/<WEBHOOK_PATH_SECRET> (see app/routers/tg_webhook.py), registers the
             webhook + Mini App menu button on startup and sends withdrawal alerts itself
             (immediately after each request + a light in-process loop while awake).
  * polling  (VPS): `python bot.py` runs the same dispatcher with long polling and a DB poll loop.

Handlers:
  /start           -> welcome + WebApp button opening WEBAPP_URL (the Mini App)
  /start <code>    -> referral: forwarded to the Mini App as ?ref=<code>
"""
from __future__ import annotations

import asyncio
import html
import logging
import re

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message,
                           WebAppInfo)
from sqlalchemy import update

from .config import config
from .db import SessionLocal
from .models import Setting, User, Withdrawal
from .money import fmt
from .services.settings import load_settings, set_setting

log = logging.getLogger("share_earn.bot")
LAST_ID_KEY = "bot_last_withdrawal_id"
REF_RE = re.compile(r"^(?:ref_|r_)?([A-Za-z0-9]{4,16})$")


# ------------------------------------------------------------------ pure helpers (unit-tested)

def parse_ref(arg: str | None) -> str | None:
    m = REF_RE.match((arg or "").strip())
    return m.group(1) if m else None


def webapp_url(ref: str | None = None, path: str = "/") -> str:
    url = config.WEBAPP_URL + path
    return f"{url}?ref={ref}" if ref else url


def start_keyboard(ref: str | None, lang: str = "ar") -> InlineKeyboardMarkup:
    label = "🚀 افتح المنصة" if lang == "ar" else "🚀 Open the app"
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, web_app=WebAppInfo(url=webapp_url(ref)))]])


def welcome_text(site_name: str, lang: str, referred: bool) -> str:
    name = html.escape(site_name)
    if lang == "ar":
        t = (f"👋 أهلاً بك في <b>{name}</b>!\n\nشارك الفيديوهات واربح عن كل مشاهدة حقيقية، "
             "واسحب أرباحك بـ USDT أو TON.\n\nاضغط الزر بالأسفل للبدء 👇")
        return t + ("\n\n🎉 تمت دعوتك بواسطة صديق." if referred else "")
    t = (f"👋 Welcome to <b>{name}</b>!\n\nShare videos, earn for every real view and withdraw in "
         "USDT or TON.\n\nTap the button below to start 👇")
    return t + ("\n\n🎉 You were invited by a friend." if referred else "")


def withdrawal_text(w: Withdrawal, u: User | None) -> str:
    who = html.escape(u.display_name) if u else f"#{w.user_id}"
    tg = f" (tg <code>{u.tg_id}</code>)" if u and u.tg_id else ""
    return (f"💸 <b>New withdrawal request #{w.id}</b>\n"
            f"User: {who} · #{w.user_id}{tg}\n"
            f"Amount: <b>{fmt(w.amount_micro)}</b>\n"
            f"Method: {w.method.replace('_', ' ')}\n"
            f"Address: <code>{html.escape(w.address)}</code>")


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Open withdrawals queue", web_app=WebAppInfo(url=config.WEBAPP_URL + "/admin/withdrawals"))]])


def fetch_new_withdrawals() -> list[tuple[Withdrawal, User | None]]:
    """Pending withdrawals created since the last check. The first run only records the current
    max id (no flood of old requests). The cursor lives in the settings table and is advanced with
    a compare-and-swap UPDATE, so two processes/tasks never alert the same request twice."""
    with SessionLocal() as db:
        s = load_settings(db)
        raw = s.raw.get(LAST_ID_KEY)
        if raw is None:
            last = db.query(Withdrawal.id).order_by(Withdrawal.id.desc()).first()
            set_setting(db, LAST_ID_KEY, last[0] if last else 0)
            try:
                db.commit()
            except Exception:  # another worker created the cursor first
                db.rollback()
            return []
        rows = (db.query(Withdrawal).filter(Withdrawal.id > int(raw or 0))
                .order_by(Withdrawal.id).limit(50).all())
        if not rows:
            return []
        claimed = db.execute(update(Setting).where(Setting.key == LAST_ID_KEY, Setting.value == raw)
                             .values(value=str(rows[-1].id)))
        if claimed.rowcount != 1:
            db.rollback()
            return []
        db.commit()
        return [(w, db.get(User, w.user_id)) for w in rows if w.status == "pending"]


# ------------------------------------------------------------------ handlers

dp = Dispatcher()


def _start_lookup(ref: str | None) -> tuple[str, str | None]:
    with SessionLocal() as db:
        site = load_settings(db).site_name
        if ref and not db.query(User.id).filter(User.ref_code == ref).first():
            ref = None
    return site, ref


@dp.message(CommandStart())
async def on_start(message: Message, command: CommandObject) -> None:
    ref = parse_ref(command.args)
    code = (message.from_user.language_code or "") if message.from_user else ""
    lang = "ar" if code.startswith("ar") else "en"
    site, ref = await asyncio.to_thread(_start_lookup, ref)
    await message.answer(welcome_text(site, lang, bool(ref)), reply_markup=start_keyboard(ref, lang))


# ------------------------------------------------------------------ admin alerts

_notify_lock: asyncio.Lock | None = None


async def notify_admins_once(bot) -> int:
    global _notify_lock
    if _notify_lock is None:
        _notify_lock = asyncio.Lock()
    sent = 0
    async with _notify_lock:
        for w, u in await asyncio.to_thread(fetch_new_withdrawals):
            for admin_id in config.ADMIN_TELEGRAM_IDS:
                try:
                    await bot.send_message(admin_id, withdrawal_text(w, u), reply_markup=admin_keyboard())
                    sent += 1
                except Exception as e:  # admin never started the bot, blocked it, etc.
                    log.warning("notify %s failed: %s", admin_id, e)
    return sent


async def notify_loop(bot, interval: int | None = None) -> None:
    if not config.ADMIN_TELEGRAM_IDS:
        log.warning("ADMIN_TELEGRAM_IDS is empty: withdrawal notifications disabled")
        return
    while True:
        try:
            await notify_admins_once(bot)
        except Exception:
            log.exception("withdrawal poll failed")
        await asyncio.sleep(max(5, interval or config.BOT_POLL_SECONDS))


# ------------------------------------------------------------------ webhook mode (inside web app)

_bot: Bot | None = None
_loop_task: asyncio.Task | None = None
_bg_tasks: set[asyncio.Task] = set()


def make_bot() -> Bot:
    return Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def get_bot() -> Bot:
    global _bot
    if _bot is None:
        _bot = make_bot()
    return _bot


def set_bot(bot) -> None:
    """Tests inject a fake/patched bot here."""
    global _bot
    _bot = bot


def webhook_enabled() -> bool:
    return config.BOT_MODE == "webhook" and bool(config.BOT_TOKEN)


async def setup_webhook(bot=None) -> bool:
    """setWebhook(PUBLIC_URL + path, secret_token) + Mini App menu button. Never raises."""
    bot = bot or get_bot()
    ok = True
    try:
        await bot.set_webhook(url=config.webhook_url, secret_token=config.WEBHOOK_SECRET,
                              allowed_updates=["message"], drop_pending_updates=False)
        log.info("Telegram webhook set: %s/tg/webhook/***", config.PUBLIC_URL or config.BASE_URL)
    except Exception as e:
        ok = False
        log.error("setWebhook failed: %s", e)
    try:  # persistent "Open" button next to the chat input
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Open", web_app=WebAppInfo(url=webapp_url())))
    except Exception as e:
        log.warning("could not set menu button: %s", e)
    return ok


async def startup() -> None:
    """Called from the FastAPI lifespan when BOT_MODE=webhook."""
    global _loop_task
    if not webhook_enabled():
        return
    bot = get_bot()
    # In the background: never delay boot (Render's port check) on a slow Telegram API.
    _bg_tasks.add(t := asyncio.create_task(setup_webhook(bot)))
    t.add_done_callback(_bg_tasks.discard)
    if not config.ADMIN_TELEGRAM_IDS:
        return
    # Alerts are normally sent right after each withdrawal request (notify_from_web). On boot we
    # also do one sweep (catches requests from a previous instance), and - only if
    # WITHDRAW_SWEEP_SECONDS > 0 - a periodic sweep while awake. The default is 0 because a
    # periodic DB query keeps Neon's free compute from scaling to zero (100 CU-hours/month).
    # The cursor is CAS-protected, so nothing is ever sent twice.
    if config.WITHDRAW_SWEEP_SECONDS > 0:
        _loop_task = asyncio.create_task(notify_loop(bot, max(30, config.WITHDRAW_SWEEP_SECONDS)))
    else:
        _bg_tasks.add(t2 := asyncio.create_task(_safe_notify(bot)))
        t2.add_done_callback(_bg_tasks.discard)


async def _safe_notify(bot) -> None:
    try:
        await notify_admins_once(bot)
    except Exception:
        log.exception("withdrawal sweep failed")


async def shutdown() -> None:
    global _loop_task, _bot
    if _loop_task:
        _loop_task.cancel()
        _loop_task = None
    if _bot is not None:
        try:
            await _bot.session.close()
        except Exception:
            pass
        _bot = None


async def notify_from_web() -> None:
    """Background task after a withdrawal request (webhook mode only). Never raises."""
    if not webhook_enabled() or not config.ADMIN_TELEGRAM_IDS:
        return
    try:
        await notify_admins_once(get_bot())
    except Exception:
        log.exception("withdrawal alert failed")
