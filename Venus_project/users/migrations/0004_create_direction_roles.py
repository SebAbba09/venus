"""Create the role groups of the Direction des études refocusing.

- « Direction des études »: publishes the administrative decisions;
- « Communication »: publishes the school events;
- « Enseignant »: reads, like « Personnel », the documents of level staff.

Same rules as 0003: idempotent (existing groups are kept untouched with
their permissions and members), no Django permission granted (the roles are
checked by name in knowledge.access), reverse migration is a no-op.
"""
from django.db import migrations


# Literal copies of knowledge.access constants (a migration must not import
# application code).
ROLE_GROUP_NAMES = (
    'Direction des études',
    'Communication',
    'Enseignant',
)


def create_role_groups(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    database = schema_editor.connection.alias
    for name in ROLE_GROUP_NAMES:
        Group.objects.using(database).get_or_create(name=name)


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0003_create_role_groups'),
    ]

    operations = [
        migrations.RunPython(create_role_groups, migrations.RunPython.noop),
    ]
