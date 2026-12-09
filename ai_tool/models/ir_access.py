# Copyright 2026 Dixmit
# Copyright 2026 ForgeFlow
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models

AI_KEYS = ("ai_call", "ai_scope_ids")


class _ScopedUser:
    """Expose the effective groups to expressions in access domains."""

    def __init__(self, user):
        self._user = user

    def __getattr__(self, name):
        if name in ("all_group_ids", "group_ids"):
            return self._user.env["res.groups"].browse(self._user._get_group_ids())
        return getattr(self._user, name)


class IrAccess(models.Model):
    _inherit = "ir.access"

    def _get_access_context(self):
        yield from super()._get_access_context()
        scoped = bool(self.env.context.get("ai_call"))
        yield scoped
        if scoped:
            yield self.env["ai.scope"]._scope_ids()

    def _eval_context(self):
        values = super()._eval_context()
        if self.env.context.get("ai_call"):
            keys = {key: self.env.context.get(key) for key in AI_KEYS}
            values["user"] = _ScopedUser(values["user"].with_context(**keys))
        return values
