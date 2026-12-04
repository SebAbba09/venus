from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def refuse_reverse_provider_identity(apps, schema_editor):
    raise IrreversibleError(
        'knowledge.0004_chunk_embedding_provider cannot be unapplied because '
        'it establishes provider-aware embedding identities.'
    )


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge', '0003_chunk_embedding'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='chunkembedding',
            name='uniq_chunk_embedding_source',
        ),
        migrations.AddField(
            model_name='chunkembedding',
            name='embedding_provider',
            field=models.CharField(blank=True, default='', max_length=64),
            preserve_default=False,
        ),
        migrations.RunPython(
            migrations.RunPython.noop,
            reverse_code=refuse_reverse_provider_identity,
        ),
        migrations.AddConstraint(
            model_name='chunkembedding',
            constraint=models.UniqueConstraint(
                fields=(
                    'chunk',
                    'embedding_provider',
                    'model_name',
                    'model_revision',
                    'content_sha256',
                    'pipeline_version',
                ),
                name='uniq_chunk_embedding_source_with_provider',
            ),
        ),
    ]
