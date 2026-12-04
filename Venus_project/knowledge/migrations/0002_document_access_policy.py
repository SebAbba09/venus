import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


DOCUMENT_ROLE_GROUPS = (
    'Étudiant',
    'Personnel',
    'Administrateur documentaire',
)


def create_document_role_groups(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    database = schema_editor.connection.alias
    for name in DOCUMENT_ROLE_GROUPS:
        Group.objects.using(database).get_or_create(name=name)


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('knowledge', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='document',
            name='access_level',
            field=models.CharField(
                choices=[
                    ('student', 'Student'),
                    ('staff', 'Staff'),
                    ('admin', 'Admin'),
                    ('private', 'Private'),
                    ('group', 'Group'),
                ],
                default='student',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='document',
            name='owner',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='knowledge_documents_owned',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name='document',
            name='allowed_groups',
            field=models.ManyToManyField(
                blank=True,
                related_name='knowledge_documents',
                to='auth.group',
            ),
        ),
        migrations.CreateModel(
            name='DocumentAccessAudit',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                ('action', models.CharField(max_length=32)),
                (
                    'result',
                    models.CharField(
                        choices=[('allowed', 'Allowed'), ('denied', 'Denied')],
                        max_length=10,
                    ),
                ),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                (
                    'document',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='access_events',
                        to='knowledge.document',
                    ),
                ),
                (
                    'user',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='knowledge_access_events',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.RunPython(
            create_document_role_groups,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
