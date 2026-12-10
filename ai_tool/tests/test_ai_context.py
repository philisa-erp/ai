# Copyright 2026 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import inspect
from functools import wraps
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user, users


class TestAiContext(TransactionCase):
    """What an AI call sees must not leak into what the person sees, nor the
    other way round: several caches are keyed by the user alone."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group = cls.env.ref("base.group_system")
        cls.user = new_test_user(
            cls.env, login="ai_context_user", groups="base.group_user,base.group_system"
        )
        cls.partner = cls.env["res.partner"].create({"name": "Context Partner"})

    def _restricting(self, drop):
        """The hook, narrowed as a scope would: every group but ``drop``."""

        def restrict(users_self, group_ids):
            return tuple(g for g in group_ids if g not in drop)

        return patch.object(
            type(self.env["res.users"]), "_ai_restrict_group_ids", restrict
        )

    def _env(self, ai=False):
        env = self.env(user=self.user)
        env.invalidate_all()
        return env(context=dict(env.context, ai_call=True)) if ai else env

    def test_groups_untouched_without_the_hook(self):
        human = self._env().user._get_group_ids()
        self.assertEqual(self._env(ai=True).user._get_group_ids(), human)

    def test_groups_reduced_only_in_an_ai_call(self):
        with self._restricting({self.group.id}):
            ai_first = self._env(ai=True).user._get_group_ids()
            human = self._env().user._get_group_ids()
            ai_after = self._env(ai=True).user._get_group_ids()
        self.assertNotIn(self.group.id, ai_first)
        self.assertIn(self.group.id, human)
        self.assertEqual(ai_first, ai_after)

    def test_context_key_alone_gives_nothing_more(self):
        """A caller that sends the key itself only gets the hook, which narrows."""
        human = self._env().user._get_group_ids()
        sent = self._env(ai=True).user._get_group_ids()
        self.assertTrue(set(sent) <= set(human))

    def test_allowed_models_kept_apart_human_first(self):
        model = "res.users"
        human_env, ai_env = self._env(), self._env(ai=True)
        with self._restricting(set(human_env.user._get_group_ids())):
            human = human_env[model].has_access("write")
            ai = ai_env[model].has_access("write")
        self.assertTrue(human)
        self.assertFalse(ai)

    def test_allowed_models_kept_apart_ai_first(self):
        model = "res.users"
        human_env, ai_env = self._env(), self._env(ai=True)
        with self._restricting(set(human_env.user._get_group_ids())):
            ai = ai_env[model].has_access("write")
            human = human_env[model].has_access("write")
        self.assertFalse(ai)
        self.assertTrue(human)

    def test_has_access_follows_the_reduced_groups(self):
        human_env, ai_env = self._env(), self._env(ai=True)
        with self._restricting(set(human_env.user._get_group_ids())):
            self.assertFalse(ai_env["res.users"].has_access("write"))
            self.assertTrue(human_env["res.users"].has_access("write"))

    def test_access_context_separates_human_and_distinct_scopes(self):
        human, ai = self._env(), self._env(ai=True)
        scoped = ai(context=dict(ai.context, ai_scope_ids=[42]))
        self.assertNotEqual(human._access_context, ai._access_context)
        self.assertNotEqual(ai._access_context, scoped._access_context)

    def test_tool_runs_in_an_ai_call(self):
        seen = []

        @wraps(type(self.env["ai.tool"])._ai_get_date)
        def probe(tool):
            seen.append((tool.env.context.get("ai_call"), tool.env.su))
            return {}

        tool = self.env.ref("ai_tool.current_date")
        with patch.object(type(tool), "_ai_get_date", probe):
            tool.with_user(self.env.ref("base.user_admin"))._execute_tool()
        self.assertEqual(seen, [(True, False)])
        self.assertFalse(self.env.context.get("ai_call"))

    def test_record_of_a_tool_runs_in_an_ai_call(self):
        seen = []

        @wraps(type(self.env["ai.tool"])._ai_post_message)
        def probe(tool, message=None, record=None, **kwargs):
            seen.append(record.env.context.get("ai_call"))
            return {}

        tool = self.env.ref("ai_tool.post_message")
        with patch.object(type(tool), "_ai_post_message", probe):
            tool.with_user(self.env.ref("base.user_admin"))._execute_tool(
                message="x", record=self.partner
            )
        self.assertEqual(seen, [True])
        self.assertFalse(self.partner.env.context.get("ai_call"))

    def test_definition_is_made_in_an_ai_call(self):
        seen = []
        tool = self.env.ref("ai_tool.current_date")

        def schema(tool):
            seen.append((tool.env.context.get("ai_call"), tool.env.su))
            return {"input": {}, "output": {}}

        function = type(tool)._ai_get_date
        with patch.object(function, "_ai_tool", schema):
            tool.with_user(self.env.ref("base.user_admin"))._get_tool_definition()
        self.assertEqual(seen, [(True, False)])

    @users("ai_context_user")
    def test_restricted_user_keeps_the_refusal(self):
        """Test with the lowest rights: the refusal is an AccessError."""
        env = self.env(context=dict(self.env.context, ai_call=True))
        with self._restricting(set(env.user._get_group_ids())):
            with self.assertRaises(AccessError):
                env["res.users"].check_access("write")

    def test_ormcache_keyed_by_user_does_not_read_the_groups(self):
        """Flag direct group reads in inspectable UID-keyed ORM caches.

        This scan only looks for _get_group_ids and all_group_ids in the cached
        method's own source. Indirect reads through has_group, ORM searches, or
        methods such as menu visibility are outside its coverage. In ir.access,
        the context in the cache key includes the AI call marker and scope IDs.
        """
        keyed_by_user = []
        for model in self.env.registry.values():
            for name in dir(model):
                method = getattr(model, name, None)
                cache = getattr(method, "__cache__", None)
                if cache is None:
                    continue
                key = " ".join(cache.args)
                if "uid" not in key or "group" in key or "context" in key:
                    continue
                try:
                    source = inspect.getsource(cache.method)
                except (OSError, TypeError):
                    continue
                if "_get_group_ids" in source or "all_group_ids" in source:
                    keyed_by_user.append(f"{model._name}.{name}")
        self.assertEqual(sorted(set(keyed_by_user)), [])
