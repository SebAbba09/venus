import hashlib

from django.conf import settings
from django.db import models, transaction
from django.contrib.auth.models import Group
from django.db.models.functions import Length
from django.db.models.lookups import Exact
from pgvector.django import VectorField


class Category(models.Model):
    name = models.CharField(max_length=150, unique=True)
    slug = models.SlugField(max_length=170, unique=True)
    description = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Document(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ACTIVE = 'active', 'Active'
        INACTIVE = 'inactive', 'Inactive'
        ARCHIVED = 'archived', 'Archived'

    class AccessLevel(models.TextChoices):
        STUDENT = 'student', 'Student'
        STAFF = 'staff', 'Staff'
        ADMIN = 'admin', 'Admin'
        PRIVATE = 'private', 'Private'
        GROUP = 'group', 'Group'

    class Nature(models.TextChoices):
        """Informational scope of a document (périmètre Direction des études).

        Only REGLEMENT, DECISION and EVENEMENT documents belong to the corpus
        of the assistant.  DECISION and EVENEMENT documents are generated and
        kept in sync from the records of the ``direction`` application: they
        are never edited, versioned or published by hand.  HORS_PERIMETRE
        keeps documents created before the refocusing, out of the corpus.
        """

        REGLEMENT = 'reglement', 'Règlement ou texte de référence'
        DECISION = 'decision', 'Décision de la Direction des études'
        EVENEMENT = 'evenement', 'Événement de la vie étudiante'
        HORS_PERIMETRE = 'hors_perimetre', 'Hors périmètre (archive)'
        # Uploaded by the staff and validated (15/12/2026): readable and
        # downloadable according to its access level, never used by the assistant.
        CONSULTATION = 'consultation', 'Document à consulter (hors assistant)'

    title = models.CharField(max_length=250)
    description = models.TextField(blank=True, default='')
    category = models.ForeignKey(
        'knowledge.Category',
        on_delete=models.PROTECT,
        related_name='documents',
    )
    access_level = models.CharField(
        max_length=20,
        choices=AccessLevel.choices,
        default=AccessLevel.STUDENT,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    nature = models.CharField(
        max_length=20,
        choices=Nature.choices,
        default=Nature.REGLEMENT,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='knowledge_documents_created',
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='knowledge_documents_owned',
    )
    allowed_groups = models.ManyToManyField(
        Group,
        blank=True,
        related_name='knowledge_documents',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title

    @property
    def current_version(self):
        return self.versions.order_by('-version_number').first()

    @property
    def is_synchronised(self):
        """True for documents generated from a ``direction`` record."""
        return self.nature in SYNCHRONISED_NATURES

    @property
    def is_loaded_reglement(self):
        """True for the document of the loaded règlement intérieur."""
        return hasattr(self, 'reglement_interieur')

    @property
    def is_managed(self):
        """Never edited by hand: decisions, events and the règlement intérieur."""
        return self.is_synchronised or self.is_loaded_reglement


# Corpus of the assistant: règlement intérieur, décisions, événements.
IN_SCOPE_NATURES = (
    Document.Nature.REGLEMENT,
    Document.Nature.DECISION,
    Document.Nature.EVENEMENT,
)
# Documents generated from the records of the ``direction`` application.
SYNCHRONISED_NATURES = (
    Document.Nature.DECISION,
    Document.Nature.EVENEMENT,
)
# Documents the members of the school may open (per access level): the
# assistant's corpus plus the documents kept for consultation only.
CONSULTABLE_NATURES = IN_SCOPE_NATURES + (Document.Nature.CONSULTATION,)


class Televersement(models.Model):
    """A document uploaded by a member of staff, waiting for validation.

    The document stays a draft (out of the corpus, visible to the document
    administrators only) until an administrator publishes it as a reference
    text (used by the assistant) or as a document to consult, or refuses it.
    """

    class Statut(models.TextChoices):
        EN_ATTENTE = 'en_attente', 'En attente de validation'
        PUBLIE = 'publie', 'Publié'
        REFUSE = 'refuse', 'Refusé'

    document = models.OneToOneField(
        Document, on_delete=models.CASCADE, related_name='televersement',
    )
    soumis_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name='televersements',
    )
    soumis_le = models.DateTimeField(auto_now_add=True)
    statut = models.CharField(max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE)
    motif_refus = models.TextField(blank=True, default='')
    traite_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='televersements_traites',
    )
    traite_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-soumis_le']
        verbose_name = 'téléversement'

    def __str__(self):
        return f'{self.document.title} ({self.get_statut_display()})'


class DocumentVersion(models.Model):
    class EtatTraitement(models.TextChoices):
        """Processing state of a version (task queue ``preparer_version``).

        HISTORIQUE: version created before the state was tracked or outside
        the pipeline (tests, data loaded by hand); it stays usable as before.
        """

        RECUE = 'recue', 'Reçue, en attente de traitement'
        INGESTION = 'ingestion', 'Découpage en cours'
        INDEXATION = 'indexation', 'Indexation en cours'
        PRETE = 'prete', 'Prête'
        ECHEC = 'echec', 'Traitement en échec'
        REMPLACEE = 'remplacee', 'Remplacée avant d’être prête'
        HISTORIQUE = 'historique', 'Antérieure au suivi'

    document = models.ForeignKey(
        'knowledge.Document',
        on_delete=models.CASCADE,
        related_name='versions',
    )
    version_number = models.PositiveIntegerField()
    file = models.FileField(upload_to='knowledge/documents/%Y/%m/%d/')
    original_filename = models.CharField(max_length=255)
    checksum = models.CharField(max_length=64, blank=True, default='')
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='knowledge_versions_uploaded',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    etat_traitement = models.CharField(
        'état de traitement',
        max_length=16,
        choices=EtatTraitement.choices,
        default=EtatTraitement.HISTORIQUE,
    )
    erreur_traitement = models.TextField('erreur de traitement', blank=True, default='')
    etat_modifie_le = models.DateTimeField('état modifié le', null=True, blank=True)

    class Meta:
        ordering = ['document', '-version_number']
        constraints = [
            models.UniqueConstraint(fields=['document', 'version_number'], name='unique_document_version_number'),
        ]

    def __str__(self):
        return f"{self.document.title} v{self.version_number}"

    def save(self, *args, **kwargs):
        if self.file and not self.checksum:
            self.checksum = self._compute_checksum()
            if hasattr(self.file, 'seek'):
                self.file.seek(0)
        super().save(*args, **kwargs)

    def _compute_checksum(self):
        if not self.file:
            return ''

        file_obj = self.file
        if hasattr(file_obj, 'seek'):
            file_obj.seek(0)

        digest = hashlib.sha256()
        while True:
            chunk = file_obj.read(65536)
            if not chunk:
                break
            digest.update(chunk)

        if hasattr(file_obj, 'seek'):
            file_obj.seek(0)
        return digest.hexdigest()


# Versions the assistant may answer from: the most recent eligible version of
# an active document is used (knowledge.access.authorized_chunks_for_retrieval).
ETATS_ELIGIBLES = (
    DocumentVersion.EtatTraitement.PRETE,
    DocumentVersion.EtatTraitement.HISTORIQUE,
)


class DocumentAccessAudit(models.Model):
    class Result(models.TextChoices):
        ALLOWED = 'allowed', 'Allowed'
        DENIED = 'denied', 'Denied'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='knowledge_access_events',
    )
    document = models.ForeignKey(
        'knowledge.Document',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='access_events',
    )
    action = models.CharField(max_length=32)
    result = models.CharField(max_length=10, choices=Result.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class DocumentChunkQuerySet(models.QuerySet):
    protected_content_fields = {'content', 'content_sha256'}

    def _reject_content_fields(self, fields):
        if self.protected_content_fields.intersection(fields):
            raise ValueError(
                'DocumentChunk content and content_sha256 must be '
                'updated through save().'
            )

    def update(self, **kwargs):
        self._reject_content_fields(kwargs)
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        fields = tuple(fields)
        self._reject_content_fields(fields)
        return super().bulk_update(objs, fields, batch_size=batch_size)


class DocumentChunk(models.Model):
    objects = DocumentChunkQuerySet.as_manager()

    document_version = models.ForeignKey(
        'knowledge.DocumentVersion',
        on_delete=models.CASCADE,
        related_name='chunks',
    )
    chunk_index = models.PositiveIntegerField()
    content = models.TextField()
    content_sha256 = models.CharField(max_length=64, editable=False)
    page_number = models.PositiveIntegerField(null=True, blank=True)
    section = models.CharField(max_length=200, blank=True, default='')
    metadata = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['document_version', 'chunk_index']
        constraints = [
            models.UniqueConstraint(fields=['document_version', 'chunk_index'], name='unique_document_chunk_index'),
            models.CheckConstraint(
                condition=Exact(Length('content_sha256'), 64),
                name='document_chunk_content_sha256_length_64',
            ),
        ]

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            update_fields = set(update_fields)
            kwargs['update_fields'] = update_fields

            if 'content' not in update_fields:
                if 'content_sha256' in update_fields:
                    raise ValueError(
                        'content_sha256 is computed from content and cannot '
                        'be updated without saving content.'
                    )
                return super().save(*args, **kwargs)

        content_sha256 = hashlib.sha256(
            self.content.encode('utf-8')
        ).hexdigest()

        if update_fields is not None:
            update_fields.add('content_sha256')

        using = kwargs.get('using') or self._state.db
        with transaction.atomic(using=using):
            if self.pk:
                previous = (
                    type(self)._base_manager.using(using)
                    .select_for_update()
                    .filter(pk=self.pk)
                    .values('content', 'content_sha256')
                    .first()
                )
                if previous is not None and (
                    previous['content'] != self.content
                    or previous['content_sha256'] != content_sha256
                ):
                    ChunkEmbedding.objects.using(using).filter(
                        chunk_id=self.pk
                    ).delete()

            self.content_sha256 = content_sha256
            return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.document_version} chunk {self.chunk_index}"


class ChunkEmbedding(models.Model):
    chunk = models.ForeignKey(
        'knowledge.DocumentChunk',
        on_delete=models.CASCADE,
        related_name='embeddings',
    )
    embedding_provider = models.CharField(max_length=64, blank=True)
    embedding = VectorField(dimensions=1024)
    model_name = models.CharField(max_length=255)
    model_revision = models.CharField(max_length=128)
    content_sha256 = models.CharField(max_length=64)
    pipeline_version = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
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
            models.CheckConstraint(
                condition=Exact(Length('content_sha256'), 64),
                name='chunk_embedding_content_sha256_length_64',
            ),
        ]
