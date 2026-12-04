import hashlib

import django.db.models.deletion
import pgvector.django
from django.db import migrations, models
from django.db.models.functions import Length
from django.db.models.lookups import Exact


def require_vector_extension(apps, schema_editor):
    connection = schema_editor.connection

    if connection.vendor == 'sqlite':
        return
    if connection.vendor != 'postgresql':
        raise RuntimeError(
            "ChunkEmbedding requires PostgreSQL or SQLite; "
            f"unsupported database vendor: {connection.vendor}."
        )

    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT 1 FROM pg_extension WHERE extname = %s',
            ['vector'],
        )
        if cursor.fetchone():
            return

    raise RuntimeError(
        "The PostgreSQL extension 'vector' is not installed in this database. "
        "Ask a database administrator to provision pgvector before applying "
        "the Knowledge migrations; the application role will not create it."
    )


def backfill_chunk_content_sha256(apps, schema_editor):
    DocumentChunk = apps.get_model('knowledge', 'DocumentChunk')
    database = schema_editor.connection.alias
    batch = []

    chunks = (
        DocumentChunk.objects.using(database)
        .only('pk', 'content')
        .iterator(chunk_size=500)
    )

    for chunk in chunks:
        chunk.content_sha256 = hashlib.sha256(
            chunk.content.encode('utf-8')
        ).hexdigest()
        batch.append(chunk)

        if len(batch) == 500:
            DocumentChunk.objects.using(database).bulk_update(
                batch,
                ['content_sha256'],
                batch_size=500,
            )
            batch = []

    if batch:
        DocumentChunk.objects.using(database).bulk_update(
            batch,
            ['content_sha256'],
            batch_size=500,
        )


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge', '0002_document_access_policy'),
    ]

    operations = [
        migrations.RunPython(
            require_vector_extension,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.AddField(
            model_name='documentchunk',
            name='content_sha256',
            field=models.CharField(
                blank=True,
                editable=False,
                max_length=64,
                null=True,
            ),
        ),
        migrations.RunPython(
            backfill_chunk_content_sha256,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name='documentchunk',
            name='content_sha256',
            field=models.CharField(
                editable=False,
                max_length=64,
            ),
        ),
        migrations.AddConstraint(
            model_name='documentchunk',
            constraint=models.CheckConstraint(
                condition=Exact(Length('content_sha256'), 64),
                name='document_chunk_content_sha256_length_64',
            ),
        ),
        migrations.CreateModel(
            name='ChunkEmbedding',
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
                (
                    'embedding',
                    pgvector.django.VectorField(dimensions=1024),
                ),
                ('model_name', models.CharField(max_length=255)),
                ('model_revision', models.CharField(max_length=128)),
                ('content_sha256', models.CharField(max_length=64)),
                ('pipeline_version', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                (
                    'chunk',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='embeddings',
                        to='knowledge.documentchunk',
                    ),
                ),
            ],
            options={
                'constraints': [
                    models.UniqueConstraint(
                        fields=(
                            'chunk',
                            'model_name',
                            'model_revision',
                            'content_sha256',
                            'pipeline_version',
                        ),
                        name='uniq_chunk_embedding_source',
                    ),
                    models.CheckConstraint(
                        condition=Exact(Length('content_sha256'), 64),
                        name='chunk_embedding_content_sha256_length_64',
                    ),
                ],
            },
        ),
    ]
