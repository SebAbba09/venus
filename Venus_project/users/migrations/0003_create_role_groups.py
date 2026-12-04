"""Create the three business role groups used by knowledge.access.

Idempotent: existing groups (same name) are kept untouched, including their
permissions and members.  No permission is granted or removed: authorisation
in Venus M2 relies on group membership checked by name in knowledge.access,
not on Django model permissions.

Reverse migration is a no-op on purpose: deleting the groups would silently
remove every user's role.
"""
from django.db import migrations


# Literal copies of knowledge.access constants (a migration must not import
# application code, which may change after the migration is written).
ROLE_GROUP_NAMES = (
    'Étudiant',
    'Personnel',
    'Administrateur documentaire',
)


def create_role_groups(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    database = schema_editor.connection.alias
    for name in ROLE_GROUP_NAMES:
        Group.objects.using(database).get_or_create(name=name)


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('users', '0002_alter_user_groups_alter_user_is_active'),
    ]

    operations = [
        migrations.RunPython(create_role_groups, migrations.RunPython.noop),
    ]
