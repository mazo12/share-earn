"""ShareEarn Telegram bot - POLLING mode (VPS).

On free hosting (Render) you do NOT run this file: the web app receives updates by webhook
(BOT_MODE=webhook, see app/telegram_bot.py and app/routers/tg_webhook.py).

  * /start           -> welcome + WebApp button opening WEBAPP_URL (the Mini App)
  * /start <code>    -> referral: forwarded to the Mini App as ?ref=<code>
  * background task  -> notifies every ADMIN_TELEGRAM_IDS admin about each new withdrawal request
                        (polls the shared database every BOT_POLL_SECONDS)

Run:  python bot.py      (same .env and database as the web app; keep BOT_MODE unset/off there)
Note: polling deletes any webhook first - don't run it while a Render deployment uses the same token.
"""
from __future__ import annotations

import asyncio
import logging

from aiogram.types import MenuButtonWebApp, WebAppInfo

from app.config import config
from app.db import Base, engine
from app.telegram_bot import (  # noqa: F401  (re-exported for tests / backwards compatibility)
    LAST_ID_KEY, REF_RE, admin_keyboard, dp, fetch_new_withdrawals, make_bot, notify_admins_once,
    notify_loop, on_start, parse_ref, start_keyboard, webapp_url, welcome_text, withdrawal_text,
)

log = logging.getLogger("share_earn.bot")


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if not config.BOT_TOKEN or config.BOT_TOKEN.startswith("123456789:"):
        raise SystemExit("Set BOT_TOKEN in .env")
    Base.metadata.create_all(engine)
    bot = make_bot()
    try:  # getUpdates is refused while a webhook is set
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception as e:
        log.warning("delete_webhook failed: %s", e)
    try:  # persistent "Open" menu button next to the chat input
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Open", web_app=WebAppInfo(url=webapp_url())))
    except Exception as e:
        log.warning("could not set menu button: %s", e)
    task = asyncio.create_task(notify_loop(bot))
    try:
        await dp.start_polling(bot)
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
