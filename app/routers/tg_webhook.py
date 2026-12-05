"""Telegram webhook endpoint (free hosting: the bot lives inside the web process).

POST /tg/webhook/<WEBHOOK_PATH_SECRET>
  * unknown path secret or BOT_MODE != webhook  -> 404 (endpoint looks non-existent)
  * missing / wrong X-Telegram-Bot-Api-Secret-Token header -> 403
  * otherwise the update is fed to the aiogram dispatcher; always 200 afterwards so Telegram
    does not retry-storm on a handler error.
"""
from __future__ import annotations

import hmac
import logging

from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import telegram_bot
from ..config import config

log = logging.getLogger("share_earn.webhook")
router = APIRouter()

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def _eq(a: str | None, b: str) -> bool:
    return bool(a) and hmac.compare_digest(str(a).encode(), b.encode())


@router.post("/tg/webhook/{path_secret}")
async def telegram_webhook(path_secret: str, request: Request):
    if not telegram_bot.webhook_enabled() or not _eq(path_secret, config.WEBHOOK_PATH_SECRET):
        raise HTTPException(404, "Not found")
    if not _eq(request.headers.get(SECRET_HEADER), config.WEBHOOK_SECRET):
        log.warning("webhook call with bad secret token")
        raise HTTPException(403, "Forbidden")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Bad JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Bad update")
    bot = telegram_bot.get_bot()
    try:
        update = Update.model_validate(data, context={"bot": bot})
    except Exception:
        raise HTTPException(400, "Bad update")
    try:
        await telegram_bot.dp.feed_update(bot, update)
    except Exception:
        log.exception("update %s failed", data.get("update_id"))
    return JSONResponse({"ok": True})
