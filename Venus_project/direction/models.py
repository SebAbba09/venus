"""Records of the Direction des études scope.

Two kinds of information are managed by Venus M2 besides the règlement
intérieur:

- the administrative decisions of the Direction des études
  (``DecisionAdministrative``), published by the « Direction des études » role;
- the student-life events (``EvenementScolaire``: outings, parties,
  tournaments, clubs and amicale activities, cultural days...), published by
  the « Communication » role only.  Academic dates (exam sessions,
  defences) are administrative decisions, not events.

Each published record is rendered as a text document (``knowledge.Document``
of nature DECISION or EVENEMENT) so that the existing pipeline — ACL,
ingestion, indexing, retrieval — serves it to the assistant.  The link is the
``document`` field; the synchronisation is done by ``direction.services``.

No record may identify a person (individual sanctions, names, contacts):
see ``direction.validators``.
"""
from django.conf import settings
from django.db import models
from django.db.models import F, Q

from .validators import refuser_coordonnees_personnelles


class ReglementImmuableError(RuntimeError):
    """The règlement intérieur is loaded once and can never be modified."""


class _ImmuableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ReglementImmuableError('Le règlement intérieur ne peut pas être modifié.')

    def delete(self):
        raise ReglementImmuableError('Le règlement intérieur ne peut pas être supprimé.')


class _Immuable(models.Model):
    """Insert-only rows: any update or deletion is refused."""

    objects = _ImmuableQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ReglementImmuableError('Le règlement intérieur ne peut pas être modifié.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ReglementImmuableError('Le règlement intérieur ne peut pas être supprimé.')


class ReglementInterieur(_Immuable):
    """The ESTM règlement intérieur, loaded from its folder of the corpus.

    Created once by ``manage.py charger_reglement_interieur`` from the .docx
    of the folder « 01_Reglement_interieur ».  It cannot be modified: a new
    règlement would be a new, separately loaded text.  ``document`` is the
    knowledge document through which the assistant retrieves its articles.
    """

    titre = models.CharField(max_length=250)
    intitule_version = models.CharField(
        'version', max_length=100, blank=True,
        help_text='Par exemple « projet du 11/11/2026 » (version de travail).',
    )
    nom_fichier = models.CharField('fichier source', max_length=255)
    sha256 = models.CharField('empreinte SHA-256', max_length=64, unique=True)
    visa = models.CharField(max_length=250, blank=True)
    document = models.OneToOneField(
        'knowledge.Document', on_delete=models.PROTECT,
        related_name='reglement_interieur',
    )
    charge_le = models.DateTimeField('chargé le', auto_now_add=True)

    class Meta:
        verbose_name = 'règlement intérieur'
        verbose_name_plural = 'règlement intérieur'

    def __str__(self):
        if self.intitule_version:
            return f'{self.titre} ({self.intitule_version})'
        return self.titre


class ArticleReglement(_Immuable):
    reglement = models.ForeignKey(
        ReglementInterieur, on_delete=models.PROTECT, related_name='articles',
    )
    numero = models.PositiveSmallIntegerField('numéro')
    titre = models.CharField(max_length=250)
    titre_section = models.CharField('titre de la section', max_length=250)
    texte = models.TextField()
    chunk = models.OneToOneField(
        'knowledge.DocumentChunk', on_delete=models.PROTECT,
        related_name='article_reglement',
        help_text='Passage indexé pour l’assistant (un passage par article).',
    )

    class Meta:
        ordering = ['reglement', 'numero']
        verbose_name = 'article du règlement intérieur'
        verbose_name_plural = 'articles du règlement intérieur'
        constraints = [
            models.UniqueConstraint(fields=['reglement', 'numero'],
                                    name='article_numero_unique'),
        ]

    def __str__(self):
        return f'Article {self.numero} : {self.titre}'


class NiveauAcces(models.TextChoices):
    """Readers of the record, mapped onto ``knowledge.Document.AccessLevel``."""

    TOUS = 'student', 'Étudiants, enseignants et personnel'
    PERSONNEL = 'staff', 'Enseignants et personnel uniquement'


class PublicConcerne(models.TextChoices):
    TOUS = 'tous', "Toute l'école"
    LICENCE = 'licence', 'Étudiants de licence'
    MASTER = 'master', 'Étudiants de master'
    COURS_DU_JOUR = 'cours_du_jour', 'Cours du jour'
    COURS_DU_SOIR = 'cours_du_soir', 'Cours du soir'
    ENSEIGNANTS = 'enseignants', 'Enseignants'
    PERSONNEL = 'personnel', 'Personnel administratif'


_NO_PERSONAL_DATA = (
    'Information générale uniquement : aucun nom, aucune adresse ni aucun '
    'numéro permettant d’identifier une personne.'
)


class DecisionAdministrative(models.Model):
    class Type(models.TextChoices):
        NOTE_SERVICE = 'note_service', 'Note de service'
        CALENDRIER = 'calendrier', 'Calendrier académique'
        EXAMENS = 'examens', 'Examens, rattrapages et soutenances'
        FRAIS = 'frais', 'Frais et tarifs'
        DEROGATION = 'derogation', 'Dérogation collective'
        VIE_ETUDIANTE = 'vie_etudiante', 'Vie associative et engagement'
        REGLEMENT = 'reglement', 'Règlement intérieur (visa, révision)'
        AUTRE = 'autre', 'Autre décision'

    class Statut(models.TextChoices):
        BROUILLON = 'brouillon', 'Brouillon'
        EN_VIGUEUR = 'en_vigueur', 'En vigueur'
        ABROGEE = 'abrogee', 'Abrogée'

    reference = models.CharField(
        'référence', max_length=50, unique=True,
        help_text='Référence interne de la décision, par exemple DE-2027-004.',
    )
    titre = models.CharField(
        max_length=250, validators=[refuser_coordonnees_personnelles],
    )
    type_decision = models.CharField(
        'type de décision', max_length=20, choices=Type.choices,
    )
    objet = models.TextField(
        'texte de la décision', validators=[refuser_coordonnees_personnelles],
        help_text=_NO_PERSONAL_DATA,
    )
    article_reglement = models.ForeignKey(
        ArticleReglement, on_delete=models.PROTECT, null=True, blank=True,
        related_name='decisions', verbose_name='article du règlement intérieur',
        help_text='Article appliqué ou précisé par la décision, s’il y en a un '
                  '(par exemple l’article 15 pour les frais de rattrapage).',
    )
    date_decision = models.DateField('date de la décision')
    date_effet = models.DateField(
        'date d’entrée en vigueur', null=True, blank=True,
        help_text='Laisser vide si la décision s’applique dès sa date.',
    )
    date_fin_validite = models.DateField(
        'fin de validité', null=True, blank=True,
    )
    public_concerne = models.CharField(
        'public concerné', max_length=20, choices=PublicConcerne.choices,
        default=PublicConcerne.TOUS,
    )
    precision_public = models.CharField(
        'précision sur le public', max_length=200, blank=True,
        validators=[refuser_coordonnees_personnelles],
        help_text='Par exemple « Licence 2, cours du jour ». Jamais de nom.',
    )
    niveau_acces = models.CharField(
        'diffusion', max_length=10, choices=NiveauAcces.choices,
        default=NiveauAcces.TOUS,
    )
    statut = models.CharField(
        max_length=20, choices=Statut.choices, default=Statut.BROUILLON,
    )
    document = models.OneToOneField(
        'knowledge.Document', on_delete=models.PROTECT, null=True, blank=True,
        related_name='decision', editable=False,
        help_text='Document généré pour l’assistant (ne pas modifier à la main).',
    )
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='decisions_creees', editable=False,
    )
    publiee_le = models.DateTimeField(null=True, blank=True, editable=False)
    abrogee_le = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_decision', 'reference']
        verbose_name = 'décision administrative'
        verbose_name_plural = 'décisions administratives'
        constraints = [
            models.CheckConstraint(
                condition=Q(date_fin_validite__isnull=True)
                | Q(date_fin_validite__gte=F('date_decision')),
                name='decision_fin_apres_decision',
            ),
        ]

    def __str__(self):
        return f'{self.reference} — {self.titre}'

    def clean(self):
        from django.core.exceptions import ValidationError

        debut = self.date_effet or self.date_decision
        if self.date_fin_validite and debut and self.date_fin_validite < debut:
            raise ValidationError({
                'date_fin_validite': 'La fin de validité précède l’entrée en vigueur.',
            })


class EvenementScolaire(models.Model):
    class Type(models.TextChoices):
        SORTIE = 'sortie', 'Sortie ou excursion'
        SOIREE = 'soiree', 'Soirée, gala ou fête'
        JOURNEE = 'journee', 'Journée culturelle, d’intégration ou thématique'
        SPORT = 'sport', 'Tournoi ou activité sportive'
        CLUB = 'club', 'Activité d’un club ou de l’amicale'
        SPECTACLE = 'spectacle', 'Concert, spectacle ou concours'
        CONFERENCE = 'conference', 'Conférence, atelier ou rencontre'
        SOLIDARITE = 'solidarite', 'Action citoyenne ou solidaire'
        CEREMONIE = 'ceremonie', 'Cérémonie festive (rentrée, remise de diplômes)'
        AUTRE = 'autre', 'Autre événement'

    class Statut(models.TextChoices):
        BROUILLON = 'brouillon', 'Brouillon'
        PREVU = 'prevu', 'Prévu'
        REPORTE = 'reporte', 'Reporté'
        ANNULE = 'annule', 'Annulé'

    titre = models.CharField(
        max_length=250, validators=[refuser_coordonnees_personnelles],
    )
    type_evenement = models.CharField(
        'type d’événement', max_length=20, choices=Type.choices,
    )
    description = models.TextField(
        validators=[refuser_coordonnees_personnelles],
        help_text=_NO_PERSONAL_DATA,
    )
    date_debut = models.DateTimeField('début')
    date_fin = models.DateTimeField('fin', null=True, blank=True)
    lieu = models.CharField(
        max_length=200, blank=True, validators=[refuser_coordonnees_personnelles],
    )
    organisateur = models.CharField(
        max_length=200, blank=True, validators=[refuser_coordonnees_personnelles],
        help_text='Club, amicale ou service organisateur (pas de nom de personne).',
    )
    public_concerne = models.CharField(
        'public concerné', max_length=20, choices=PublicConcerne.choices,
        default=PublicConcerne.TOUS,
    )
    precision_public = models.CharField(
        'précision sur le public', max_length=200, blank=True,
        validators=[refuser_coordonnees_personnelles],
    )
    niveau_acces = models.CharField(
        'diffusion', max_length=10, choices=NiveauAcces.choices,
        default=NiveauAcces.TOUS,
    )
    inscription_requise = models.BooleanField('inscription requise', default=False)
    date_limite_inscription = models.DateTimeField(
        'date limite d’inscription', null=True, blank=True,
    )
    participation_financiere = models.PositiveIntegerField(
        'participation financière (FCFA)', null=True, blank=True,
    )
    decision = models.ForeignKey(
        DecisionAdministrative, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='evenements',
        verbose_name='décision associée',
        help_text='Décision de la Direction des études qui autorise ou '
                  'encadre l’événement, le cas échéant.',
    )
    statut = models.CharField(
        max_length=20, choices=Statut.choices, default=Statut.BROUILLON,
    )
    motif_changement = models.CharField(
        'motif du report ou de l’annulation', max_length=250, blank=True,
        validators=[refuser_coordonnees_personnelles],
    )
    document = models.OneToOneField(
        'knowledge.Document', on_delete=models.PROTECT, null=True, blank=True,
        related_name='evenement', editable=False,
        help_text='Document généré pour l’assistant (ne pas modifier à la main).',
    )
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='evenements_crees', editable=False,
    )
    publie_le = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_debut']
        verbose_name = 'événement de la vie étudiante'
        verbose_name_plural = 'événements de la vie étudiante'
        constraints = [
            models.CheckConstraint(
                condition=Q(date_fin__isnull=True) | Q(date_fin__gte=F('date_debut')),
                name='evenement_fin_apres_debut',
            ),
        ]

    def __str__(self):
        return f'{self.titre} ({self.date_debut:%d/%m/%Y})'

    def clean(self):
        from django.core.exceptions import ValidationError

        errors = {}
        if self.date_fin and self.date_debut and self.date_fin < self.date_debut:
            errors['date_fin'] = 'La fin précède le début.'
        if self.date_limite_inscription and not self.inscription_requise:
            errors['date_limite_inscription'] = (
                'Une date limite n’a de sens que si l’inscription est requise.'
            )
        if (
            self.date_limite_inscription and self.date_debut
            and self.date_limite_inscription > self.date_debut
        ):
            errors['date_limite_inscription'] = (
                'La date limite d’inscription doit précéder le début.'
            )
        if errors:
            raise ValidationError(errors)
