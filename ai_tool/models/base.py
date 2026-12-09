# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models

from .ir_access import AI_KEYS


class Base(models.AbstractModel):
    _inherit = "base"

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if not self.env.context.get("ai_call"):
            return domain
        # A domain can branch on groups, even when they only decrease.
        person = self.with_context(**dict.fromkeys(AI_KEYS))
        return domain & person._access_domain(operation)
