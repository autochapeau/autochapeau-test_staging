from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form, TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged("post_install", "-at_install")
class TestAdditionalLeaders(TransactionCase):
    def test_keep_leader_and_members(self):
        users = self.env(context=dict(self.env.context, no_reset_password=True))
        first, second = [
            new_test_user(users, login=login, groups="base.group_user")
            for login in ("qa_additional_leader_a", "qa_additional_leader_b")
        ]
        primary = self.env.ref("base.user_admin")
        team = self.env["crm.team"].create({"name": "Leader test", "user_id": primary.id})
        members = team.member_ids
        with Form(team, view="sales_team.crm_team_view_form") as form:
            form.team_leader_ids.add(first)
            form.team_leader_ids.add(second)
        team.invalidate_recordset()
        self.assertEqual(set(team.team_leader_ids.ids), {primary.id, first.id, second.id})
        self.assertEqual(team.user_id, primary)
        self.assertEqual(team.member_ids, members)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            team.write({"team_leader_ids": [Command.link(self.env.ref("base.public_user").id)]})
        team.write({"team_leader_ids": [Command.unlink(first.id)]})
        self.assertEqual(team.team_leader_ids, primary | second)
        team.write({"additional_leader_ids": [Command.link(first.id)]})
        self.assertNotIn(first, team.team_leader_ids)
        self.assertEqual(team.user_id, primary)
        self.assertEqual(team.member_ids, members)
