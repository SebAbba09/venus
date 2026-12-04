from io import BytesIO, StringIO
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from .models import (
    Category,
    ChunkEmbedding,
    Document,
    DocumentChunk,
    DocumentVersion,
)


class IngestDocumentVersionCommandTests(TestCase):
    def setUp(self):
        super().setUp()
        self.media_directory = tempfile.TemporaryDirectory()
        self.media_settings = override_settings(
            MEDIA_ROOT=self.media_directory.name
        )
        self.media_settings.enable()

        self.category = Category.objects.create(
            name='DEMO - ingestion command',
            slug='demo-ingestion-command',
        )
        self.document = Document.objects.create(
            title='DEMO - ingestion command',
            category=self.category,
        )

    def tearDown(self):
        self.media_settings.disable()
        self.media_directory.cleanup()
        super().tearDown()

    def make_version(self, number, filename, content):
        return DocumentVersion.objects.create(
            document=self.document,
            version_number=number,
            file=SimpleUploadedFile(filename, content),
            original_filename=filename,
        )

    def run_command(self, version, output=None):
        return call_command(
            'ingest_document_version',
            document_version_id=version.pk,
            stdout=output,
        )

    def test_document_version_id_is_required(self):
        with self.assertRaises(CommandError):
            call_command('ingest_document_version')

    def test_missing_document_version_is_reported(self):
        with self.assertRaisesMessage(
            CommandError,
            'Document version 999999 does not exist.',
        ):
            call_command(
                'ingest_document_version',
                document_version_id=999999,
            )

    def test_current_txt_version_is_ingested(self):
        version = self.make_version(
            1,
            'document.txt',
            b'contenu test ' * 100,
        )
        output = StringIO()

        self.run_command(version, output=output)

        self.assertGreater(version.chunks.count(), 0)
        self.assertIn(f'Document version: {version.pk}', output.getvalue())
        self.assertIn('Chunks created:', output.getvalue())

    def test_old_version_is_refused_without_modifying_its_chunks(self):
        old_version = self.make_version(1, 'old.txt', b'ancien contenu')
        existing_chunk = DocumentChunk.objects.create(
            document_version=old_version,
            chunk_index=0,
            content='chunk historique',
        )
        self.make_version(2, 'current.txt', b'contenu courant')

        with self.assertRaisesMessage(
            CommandError,
            'Refusing to ingest an old document version.',
        ):
            self.run_command(old_version)

        self.assertTrue(
            DocumentChunk.objects.filter(pk=existing_chunk.pk).exists()
        )

    def test_valid_pdf_is_ingested_when_pymupdf_is_available(self):
        try:
            import fitz
        except ImportError:
            self.skipTest('PyMuPDF is not available.')

        pdf = fitz.open()
        pdf.new_page().insert_text((72, 72), 'Contenu PDF de démonstration.')
        content = pdf.tobytes()
        pdf.close()
        version = self.make_version(1, 'document.pdf', content)

        self.run_command(version)

        self.assertGreater(version.chunks.count(), 0)

    def test_valid_docx_is_ingested_when_dependency_is_available(self):
        try:
            from docx import Document as DocxDocument
        except ImportError:
            self.skipTest('python-docx is not available.')

        docx = DocxDocument()
        docx.add_paragraph('Contenu DOCX de démonstration.')
        buffer = BytesIO()
        docx.save(buffer)
        version = self.make_version(1, 'document.docx', buffer.getvalue())

        self.run_command(version)

        self.assertGreater(version.chunks.count(), 0)

    def test_unsupported_file_type_is_reported(self):
        version = self.make_version(1, 'document.bin', b'not supported')

        with self.assertRaisesMessage(CommandError, 'Unsupported file type'):
            self.run_command(version)

        self.assertEqual(version.chunks.count(), 0)

    def test_extraction_failure_keeps_existing_chunks(self):
        version = self.make_version(1, 'invalid.txt', b'\xff\xfe\xfd')
        existing_chunk = DocumentChunk.objects.create(
            document_version=version,
            chunk_index=0,
            content='chunk à préserver',
        )

        with self.assertRaisesMessage(
            CommandError,
            'TXT file is not valid UTF-8 text.',
        ):
            self.run_command(version)

        self.assertEqual(version.chunks.count(), 1)
        self.assertTrue(
            DocumentChunk.objects.filter(
                pk=existing_chunk.pk,
                content='chunk à préserver',
            ).exists()
        )

    def test_ingestion_does_not_publish_document(self):
        version = self.make_version(1, 'document.txt', b'contenu test')
        original_status = self.document.status

        self.run_command(version)

        self.document.refresh_from_db()
        self.assertEqual(self.document.status, original_status)

    def test_ingestion_does_not_create_embeddings(self):
        version = self.make_version(1, 'document.txt', b'contenu test')

        self.run_command(version)

        self.assertFalse(
            ChunkEmbedding.objects.filter(
                chunk__document_version=version
            ).exists()
        )

    # -- Optional chunking parameters (prototype 2026-11-28) -----------------

    LONG_TEXT = ' '.join(f'mot{index}' for index in range(1000))

    def test_default_chunking_stays_800_120(self):
        from knowledge.management.commands.ingest_document_version import (
            DEFAULT_CHUNK_SIZE,
            DEFAULT_OVERLAP,
        )

        self.assertEqual((DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP), (800, 120))
        version = self.make_version(1, 'document.txt', self.LONG_TEXT.encode('utf-8'))
        output = StringIO()

        self.run_command(version, output=output)

        chunks = list(version.chunks.order_by('chunk_index'))
        self.assertEqual(len(chunks), 2)
        self.assertEqual(
            {(c.metadata['chunk_size'], c.metadata['overlap']) for c in chunks},
            {(800, 120)},
        )
        self.assertIn(
            'Chunking: chunk_size=800 overlap=120 tokenizer=WhitespaceTokenCounter',
            output.getvalue(),
        )

    def test_explicit_400_50_chunking_is_deterministic_and_lossless(self):
        from knowledge.services import WhitespaceTokenCounter, chunk_text

        version = self.make_version(1, 'document.txt', self.LONG_TEXT.encode('utf-8'))
        output = StringIO()

        call_command(
            'ingest_document_version',
            '--document-version-id', str(version.pk),
            '--chunk-size', '400',
            '--overlap', '50',
            stdout=output,
        )

        chunks = list(version.chunks.order_by('chunk_index'))
        expected = chunk_text(
            self.LONG_TEXT, 400, 50, token_counter=WhitespaceTokenCounter(),
        )
        self.assertEqual([c.content for c in chunks], expected)
        self.assertEqual([c.chunk_index for c in chunks], list(range(len(expected))))
        self.assertEqual(len(chunks), 3)
        tokens = [c.content.split() for c in chunks]
        self.assertEqual(len(tokens[0]), 400)
        self.assertEqual(tokens[0][-50:], tokens[1][:50])
        self.assertEqual(tokens[-1][-1], 'mot999')
        covered = set()
        for words in tokens:
            covered.update(words)
        self.assertEqual(covered, set(self.LONG_TEXT.split()))
        self.assertTrue(all(c.content.strip() for c in chunks))
        self.assertEqual(
            {(c.metadata['chunk_size'], c.metadata['overlap']) for c in chunks},
            {(400, 50)},
        )
        self.assertIn(
            'Chunking: chunk_size=400 overlap=50 tokenizer=WhitespaceTokenCounter',
            output.getvalue(),
        )

        # Re-running with the same parameters reproduces the same contents.
        self.run_command_with(version, chunk_size=400, overlap=50)
        self.assertEqual(
            [c.content for c in version.chunks.order_by('chunk_index')],
            expected,
        )

    def run_command_with(self, version, **kwargs):
        return call_command(
            'ingest_document_version',
            document_version_id=version.pk,
            stdout=StringIO(),
            **kwargs,
        )

    def test_invalid_chunking_parameters_are_refused_before_any_write(self):
        version = self.make_version(1, 'document.txt', self.LONG_TEXT.encode('utf-8'))
        existing_chunk = DocumentChunk.objects.create(
            document_version=version,
            chunk_index=0,
            content='chunk à préserver',
        )
        cases = [
            ({'chunk_size': 0}, '--chunk-size must be a positive integer.'),
            ({'chunk_size': -5}, '--chunk-size must be a positive integer.'),
            ({'chunk_size': 400, 'overlap': -1}, '--overlap cannot be negative.'),
            ({'chunk_size': 400, 'overlap': 400}, '--overlap must be smaller than --chunk-size.'),
            ({'chunk_size': 400, 'overlap': 500}, '--overlap must be smaller than --chunk-size.'),
            ({'overlap': 800}, '--overlap must be smaller than --chunk-size.'),
        ]
        for kwargs, message in cases:
            with self.subTest(**kwargs):
                with self.assertRaisesMessage(CommandError, message):
                    self.run_command_with(version, **kwargs)
                self.assertEqual(
                    list(version.chunks.values_list('pk', flat=True)),
                    [existing_chunk.pk],
                )

    def test_invalid_chunking_is_reported_even_for_a_missing_version(self):
        with self.assertRaisesMessage(CommandError, '--overlap cannot be negative.'):
            call_command(
                'ingest_document_version',
                document_version_id=999999,
                overlap=-1,
            )

    def test_reingestion_warns_that_reindexing_is_required(self):
        version = self.make_version(1, 'document.txt', b'contenu test ' * 100)
        self.run_command(version)
        output = StringIO()

        self.run_command(version, output=output)

        self.assertIn(
            'Existing chunks were replaced. Re-run '
            'index_document_embeddings',
            output.getvalue(),
        )
