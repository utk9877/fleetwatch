import logging

import httpx

from .config import Settings

logger = logging.getLogger("fleetwatch")


def notify(settings: Settings, message: str) -> None:
    if not settings.discord_webhook_url:
        logger.info("notification: %s", message)
        return
    try:
        response = httpx.post(settings.discord_webhook_url, json={"content": message}, timeout=5)
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        logger.error("discord notification failed: HTTP %s", error.response.status_code)
    except httpx.HTTPError as error:
        logger.error("discord notification failed: %s", type(error).__name__)
