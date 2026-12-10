# Copyright 2026 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user

from ..tools import aitool


class TestAiScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group_user = cls.env.ref("base.group_user")
        cls.group_system = cls.env.ref("base.group_system")
        cls.user = new_test_user(
            cls.env,
            login="ai_scope_user",
            groups="base.group_user,base.group_system",
        )
        cls.Scope = cls.env["ai.scope"]
        cls.partner = cls.env["res.partner"].create({"name": "Scope Partner"})

    def _scope(self, **vals):
        return self.Scope.create({"name": "Scope", **vals})

    def _ai_env(self, scopes, user=None, marked=True):
        env = self.env(user=user or self.user)
        env.invalidate_all()
        context = dict(env.context, ai_scope_ids=scopes.ids)
        if marked:
            context["ai_call"] = True
        return env(context=context)

    def _groups(self, env):
        return set(env.user._get_group_ids())

    # --- groups -------------------------------------------------------------

    def test_only_these_groups_needs_groups(self):
        with self.assertRaises(ValidationError):
            self._scope(mode="groups")

    def test_all_the_groups_leaves_them_alone(self):
        scope = self._scope(mode="all", max_access="read")
        self.assertEqual(
            self._groups(self._ai_env(scope)), self._groups(self._ai_env(self.Scope))
        )

    def test_only_these_groups_reduces_the_ai_call_only(self):
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        reduced = self._groups(self._ai_env(scope))
        human = self._groups(self._ai_env(self.Scope, marked=False))
        self.assertIn(self.group_user.id, reduced)
        self.assertNotIn(self.group_system.id, reduced)
        self.assertIn(self.group_system.id, human)
        # The human cache was not changed by the AI call, in either order.
        self.assertIn(self.group_system.id, self._groups(self._ai_env(self.Scope)))

    def test_the_key_alone_does_nothing(self):
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        env = self._ai_env(scope, marked=False)
        self.assertIn(self.group_system.id, self._groups(env))

    def test_a_scope_never_gives_a_group_the_person_lacks(self):
        plain = new_test_user(
            self.env, login="ai_scope_plain", groups="base.group_user"
        )
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_system.ids)])
        env = self._ai_env(scope, user=plain)
        self.assertTrue(
            self._groups(env) <= self._groups(self._ai_env(self.Scope, plain))
        )
        self.assertNotIn(self.group_system.id, self._groups(env))

    def test_scopes_combine_to_the_narrowest(self):
        wide = self._scope(mode="groups", group_ids=[(6, 0, self.group_system.ids)])
        narrow = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        both = self._groups(self._ai_env(wide | narrow))
        self.assertTrue(both <= self._groups(self._ai_env(wide)))
        self.assertTrue(both <= self._groups(self._ai_env(narrow)))

    def test_an_archived_scope_still_bounds_the_call(self):
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        scope.active = False
        self.assertNotIn(self.group_system.id, self._groups(self._ai_env(scope)))

    def test_what_the_caller_sends_is_only_ids(self):
        first = self._scope()
        second = self._scope()
        scope_model = self.Scope.with_user(self.user)
        for ids, expected in (
            (None, ()),
            (False, ()),
            ([], ()),
            ((), ()),
            ([second.id, first.id, second.id], (first.id, second.id)),
            ((second.id, first.id), (first.id, second.id)),
        ):
            with self.subTest(ids=ids):
                scoped = scope_model.with_context(ai_call=True, ai_scope_ids=ids)
                self.assertEqual(scoped._scope_ids(), expected)
        for ids in (
            "x",
            {"a": 1},
            {first.id},
            first,
            3.5,
            0,
            True,
            [True],
            ["1"],
            [None],
            [0],
            [-1],
            [first.id, "1"],
            (first.id, 0),
        ):
            with self.subTest(ids=ids):
                scoped = scope_model.with_context(ai_call=True, ai_scope_ids=ids)
                with self.assertRaises(AccessError):
                    scoped._forced()
                self.assertEqual(scoped.with_context(ai_call=False)._scope_ids(), ())

    # --- record rules -------------------------------------------------------

    def test_dropping_a_group_never_widens_the_records(self):
        """The scope drops the group whose rule limits the tags."""
        category_model = self.env["ir.model"]._get("res.partner.category")
        every, own = self.env["res.groups"].create(
            [{"name": "Writes every tag"}, {"name": "Writes own tags"}]
        )
        Access = self.env["ir.access"]
        Access.create(
            [
                {
                    "name": group.name,
                    "model_id": category_model.id,
                    "group_id": group.id,
                    "operation": "ru",
                }
                for group in every | own
            ]
        )
        Access.create(
            {
                "name": "Limit tags for members of Own",
                "model_id": category_model.id,
                "operation": "ru",
                "domain": f"[('name', '=', 'Mine')] if {own.id} in user.group_ids.ids else []",
            }
        )
        mine, other = self.env["res.partner.category"].create(
            [{"name": "Mine"}, {"name": "Other"}]
        )
        plain = new_test_user(
            self.env, login="ai_scope_rules", groups="base.group_user"
        )
        plain.group_ids = [(4, every.id), (4, own.id)]
        scope = self._scope(mode="groups", group_ids=[(6, 0, every.ids)])
        domain = [("id", "in", (mine | other).ids)]
        Category = self.env["res.partner.category"]
        ai_env = self._ai_env(scope, user=plain)
        self.assertEqual(Category.with_user(plain).search(domain), mine)
        self.assertEqual(Category.with_env(ai_env).search(domain), mine)
        self.assertFalse(other.with_user(plain).has_access("read"))
        self.assertFalse(other.with_env(ai_env).has_access("read"))
        with self.assertRaises(AccessError):
            other.with_env(ai_env).write({"name": "Renamed by AI"})

    def _rule_asking_for_groups(self, condition):
        """Only Contact Creation sees every tag; the scope drops it."""
        self.env["ir.access"].create(
            {
                "name": "Tags by group",
                "model_id": self.env["ir.model"]._get("res.partner.category").id,
                "operation": "r",
                "domain": f"[] if {condition} else [('name', '=', 'Mine')]",
            }
        )
        mine, other = self.env["res.partner.category"].create(
            [{"name": "Mine"}, {"name": "Other"}]
        )
        person = new_test_user(
            self.env,
            login="ai_scope_rule_groups",
            groups="base.group_user,base.group_partner_manager",
        )
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        domain = [("id", "in", (mine | other).ids)]
        Category = self.env["res.partner.category"]
        self.assertEqual(Category.with_user(person).search(domain), mine | other)
        ai_env = self._ai_env(scope, user=person)
        self.assertEqual(Category.with_env(ai_env).search(domain), mine)

    def test_a_rule_asking_has_group_sees_the_scopes_groups(self):
        self._rule_asking_for_groups("user.has_group('base.group_partner_manager')")

    def test_a_rule_reading_all_group_ids_sees_the_scopes_groups(self):
        group = self.env.ref("base.group_partner_manager")
        self._rule_asking_for_groups(f"{group.id} in user.all_group_ids.ids")

    def test_a_rule_reading_group_ids_sees_the_scopes_groups(self):
        group = self.env.ref("base.group_partner_manager")
        self._rule_asking_for_groups(f"{group.id} in user.group_ids.ids")

    def test_a_group_excluded_is_the_persons(self):
        person = new_test_user(
            self.env,
            login="ai_scope_excluded",
            groups="base.group_user,base.group_partner_manager",
        )
        scope = self._scope(mode="groups", group_ids=[(6, 0, self.group_user.ids)])
        spec = "!base.group_partner_manager"
        ai = self._ai_env(scope, user=person)
        self.assertFalse(person.has_groups(spec))
        self.assertFalse(ai.user.has_groups(spec))
        self.assertFalse(ai.user.has_groups("base.group_partner_manager"))
        self.assertFalse(ai.user.has_groups(f"base.group_user,{spec}"))
        field = self.env["res.partner"]._fields["comment"]
        self.patch(field, "groups", spec)
        self.assertFalse(
            self.env["res.partner"].with_env(ai)._has_field_access(field, "read")
        )
        self.assertNotIn("comment", self.env["res.partner"].with_env(ai).fields_get())

    # --- ceiling ------------------------------------------------------------

    def test_ceiling_lets_what_it_names_and_less(self):
        scope = self._scope(max_access="write")
        Scope = self._ai_env(scope)["ai.scope"]
        self.assertIsNone(Scope._ceiling_refusal("read"))
        self.assertIsNone(Scope._ceiling_refusal("write"))
        self.assertTrue(Scope._ceiling_refusal("delete"))
        self.assertTrue(Scope._ceiling_refusal(None))

    def test_tool_without_need_requires_an_unrestricted_scope(self):
        group_scope = self._scope(
            mode="groups", group_ids=[(6, 0, self.group_user.ids)]
        )
        for scopes in (self.Scope, self._scope()):
            with self.subTest(scopes=scopes.ids):
                self.assertIsNone(self._ai_env(scopes)["ai.scope"]._ceiling_refusal(None))
        for scope in (group_scope, self._scope(allow_methods=False)):
            with self.subTest(scope=scope.id):
                self.assertTrue(self._ai_env(scope)["ai.scope"]._ceiling_refusal(None))

    def test_execute_tool_refuses_deleted_scope(self):
        scope = self._scope(max_access="read")
        tool = self._ai_env(scope).ref("ai_tool.current_date")
        self.assertIn("date", tool._execute_tool())
        scope.unlink()
        with self.assertRaisesRegex(AccessError, "AI scope.*no longer exists"):
            tool._execute_tool()

    def test_ceiling_of_methods(self):
        scope = self._scope(allow_methods=False)
        Scope = self._ai_env(scope)["ai.scope"]
        self.assertTrue(Scope._ceiling_refusal("method"))
        self.assertIsNone(Scope._ceiling_refusal("delete"))

    def test_ceiling_is_the_lowest_of_the_scopes(self):
        scopes = self._scope(max_access="write") | self._scope(max_access="read")
        self.assertEqual(self._ai_env(scopes)["ai.scope"]._ceiling(), ("read", True))

    def test_tool_over_the_ceiling_is_left_out_and_refused(self):
        scope = self._scope(max_access="read")
        env = self._ai_env(scope)
        post = env.ref("ai_tool.post_message")
        date = env.ref("ai_tool.current_date")
        self.assertEqual(post._ai_need(), "write")
        self.assertFalse(post._ai_allowed())
        self.assertTrue(date._ai_allowed())
        with self.assertRaises(AccessError):
            post._execute_tool(message="x", record=self.partner.with_env(env))
        self.assertTrue(date._execute_tool(record=date))
        # Without a scope the same tool is offered.
        self.assertTrue(
            self._ai_env(self.Scope).ref("ai_tool.post_message")._ai_allowed()
        )

    def test_need_must_be_known(self):
        with self.assertRaises(ValueError):
            aitool(need="everything")

    # --- who may write a scope ---------------------------------------------

    def test_a_plain_user_cannot_write_scopes(self):
        plain = new_test_user(
            self.env, login="ai_scope_plain2", groups="base.group_user"
        )
        with self.assertRaises(AccessError):
            self.Scope.with_user(plain).create({"name": "No"})

    def _open_access(self):
        self.env["ir.access"].create(
            {
                "name": "Scope fixture access",
                "model_id": self.env["ir.model"]._get_id("ai.scope"),
                "group_id": self.group_user.id,
                "operation": "crud",
            }
        )

    def test_nobody_goes_beyond_their_own_groups(self):
        self._open_access()
        plain = new_test_user(
            self.env, login="ai_scope_plain3", groups="base.group_user"
        )
        env = self.env(user=plain)
        with self.assertRaises(AccessError):
            env["ai.scope"].create(
                {
                    "name": "Beyond",
                    "mode": "groups",
                    "group_ids": [(6, 0, self.group_system.ids)],
                }
            )
        # A caller that catches the refusal does not keep the scope.
        self.assertFalse(self.Scope.search([("name", "=", "Beyond")]))
        own = env["ai.scope"].create(
            {
                "name": "Own",
                "mode": "groups",
                "group_ids": [(6, 0, self.group_user.ids)],
            }
        )
        with self.assertRaises(AccessError):
            own.write({"group_ids": [(6, 0, self.group_system.ids)]})

    def test_nobody_goes_beyond_their_own_ceiling(self):
        self._open_access()
        mine = self._scope(max_access="read", allow_methods=False)
        env = self._ai_env(
            mine,
            user=new_test_user(
                self.env, login="ai_scope_plain4", groups="base.group_user"
            ),
            marked=False,
        )
        with self.assertRaises(AccessError):
            env["ai.scope"].create({"name": "More", "max_access": "write"})
        with self.assertRaises(AccessError):
            env["ai.scope"].create({"name": "More", "max_access": "read"})

    def test_the_ai_may_not_change_a_scope(self):
        scope = self._scope()
        env = self._ai_env(self.Scope)
        for call in (
            lambda: env["ai.scope"].create({"name": "Mine"}),
            lambda: scope.with_env(env).write({"name": "Changed"}),
            lambda: scope.with_env(env).unlink(),
        ):
            with self.assertRaises(AccessError):
                call()
        self.assertEqual(scope.name, "Scope")
