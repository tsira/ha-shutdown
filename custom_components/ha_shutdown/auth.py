"""Admin authorization shared by services and control entities."""

from __future__ import annotations

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized


async def async_require_admin(hass: HomeAssistant, context: Context | None) -> None:
    """Require an admin user for interactive calls; allow automations and system calls.

    Home Assistant's default "Users" group may control every entity, so button presses and
    switch toggles must enforce the same admin boundary as the integration's services.
    """
    user_id = getattr(context, "user_id", None)
    if not user_id:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_admin:
        raise Unauthorized(context=context, permission="admin")
