"""Closure tests: role groups are created by migration (S-30..S-32, PLAN_TESTS_CIBLES_V2.md)."""
import importlib
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import TestCase

from knowledge.access import (
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    is_document_administrator,
)
from users.models import User

migration = importlib.import_module('users.migrations.0003_create_role_groups')


class RoleGroupMigrationTests(TestCase):
    def _run_again(self):
        migration.create_role_groups(apps, SimpleNamespace(connection=connection))

    def test_groups_exist_after_migrate(self):
        names = set(Group.objects.values_list('name', flat=True))
        self.assertTrue({STUDENT_GROUP, STAFF_GROUP, DOCUMENT_ADMIN_GROUP} <= names)

    def test_migration_constants_match_access_constants(self):
        self.assertEqual(
            set(migration.ROLE_GROUP_NAMES),
            {STUDENT_GROUP, STAFF_GROUP, DOCUMENT_ADMIN_GROUP},
        )

    def test_rerun_is_idempotent_and_keeps_permissions_and_members(self):
        group = Group.objects.get(name=STAFF_GROUP)
        permission = Permission.objects.first()
        group.permissions.add(permission)
        member = User.objects.create_user('cl_member', password='pass-1234')
        member.groups.add(group)

        self._run_again()

        self.assertEqual(Group.objects.filter(name=STAFF_GROUP).count(), 1)
        group.refresh_from_db()
        self.assertIn(permission, group.permissions.all())
        self.assertIn(member, group.user_set.all())

    def test_group_existence_alone_grants_nothing(self):
        user = User.objects.create_user('cl_nobody', password='pass-1234')
        self.assertFalse(is_document_administrator(user))
