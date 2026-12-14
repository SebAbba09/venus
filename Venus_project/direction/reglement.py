"""Loading of the règlement intérieur from its folder of the ESTM corpus.

The règlement is read from the .docx of the folder « 01_Reglement_interieur »
and stored once:

- one ``ReglementInterieur`` and one ``ArticleReglement`` per article;
- one knowledge ``Document`` (nature REGLEMENT, active, readable by students
  and staff) whose version is the original .docx, so that it can be
  downloaded as is;
- one ``DocumentChunk`` per article (instead of fixed-size windows), so that
  the assistant retrieves and cites whole articles.

Nothing is ever modified afterwards: loading the same file again does
nothing, loading another file is refused.  Embeddings are computed by
``manage.py indexer_direction``.
"""
import hashlib
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from django.core.files.base import ContentFile
from django.db import transaction

from knowledge.access import record_document_event
from knowledge.traitement import enfiler_preparation
from knowledge.models import (
    Category,
    Document,
    DocumentAccessAudit,
    DocumentChunk,
    DocumentVersion,
)

from .models import ArticleReglement, ReglementInterieur
from .validators import refuser_coordonnees_personnelles

INSTITUTION = "l'ESTM"
_TITRE_SECTION = re.compile(r'^TITRE\s+[IVXLC]+\s*:', re.IGNORECASE)
_ARTICLE = re.compile(r'^Article\s+(\d+)\s*:\s*(.+)$', re.IGNORECASE)
_VISA = re.compile(r'^Visa\b', re.IGNORECASE)
_DATE_FICHIER = re.compile(r'(\d{2})-(\d{2})-(\d{4})')


class ReglementError(ValueError):
    pass


@dataclass
class ArticleLu:
    numero: int
    titre: str
    titre_section: str
    paragraphes: list = field(default_factory=list)

    @property
    def texte(self):
        return '\n'.join(self.paragraphes)


@dataclass
class ReglementLu:
    titre: str
    articles: list
    visa: str = ''


def lire_paragraphes_docx(contenu):
    from docx import Document as DocxDocument

    try:
        document = DocxDocument(BytesIO(contenu))
    except Exception as exc:  # python-docx raises several unrelated types
        raise ReglementError('Le fichier n’est pas un document Word lisible.') from exc
    return [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]


def analyser(paragraphes):
    """Split the paragraphs into titled sections and numbered articles."""
    if not paragraphes:
        raise ReglementError('Le règlement est vide.')
    titre = paragraphes[0]
    section = ''
    articles = []
    visa = ''
    for paragraphe in paragraphes[1:]:
        if _TITRE_SECTION.match(paragraphe):
            section = paragraphe
            continue
        if _VISA.match(paragraphe):
            visa = paragraphe
            continue
        correspondance = _ARTICLE.match(paragraphe)
        if correspondance:
            articles.append(ArticleLu(int(correspondance.group(1)),
                                      correspondance.group(2).strip(), section))
            continue
        if not articles:
            raise ReglementError(
                f'Texte trouvé avant le premier article : « {paragraphe[:60]} ».'
            )
        articles[-1].paragraphes.append(paragraphe)

    if not articles:
        raise ReglementError('Aucun article trouvé (forme attendue « Article N : titre »).')
    numeros = [article.numero for article in articles]
    if numeros != list(range(1, len(articles) + 1)):
        raise ReglementError(f'Numérotation des articles inattendue : {numeros}.')
    for article in articles:
        if not article.titre_section:
            raise ReglementError(f'L’article {article.numero} n’appartient à aucun titre.')
        if not article.paragraphes:
            raise ReglementError(f'L’article {article.numero} est vide.')
    return ReglementLu(titre=titre, articles=articles, visa=visa)


def trouver_fichier(dossier):
    dossier = Path(dossier)
    if not dossier.is_dir():
        raise ReglementError(f'Dossier introuvable : {dossier}')
    fichiers = sorted(p for p in dossier.iterdir()
                      if p.suffix.lower() == '.docx' and not p.name.startswith('~$'))
    if len(fichiers) != 1:
        raise ReglementError(
            f'Le dossier doit contenir exactement un fichier .docx ({len(fichiers)} trouvé(s)).'
        )
    return fichiers[0]


def _intitule_version(nom_fichier):
    correspondance = _DATE_FICHIER.search(nom_fichier)
    if not correspondance:
        return ''
    jour, mois, annee = correspondance.groups()
    prefixe = 'projet du ' if 'projet' in nom_fichier.lower() else 'version du '
    return f'{prefixe}{jour}/{mois}/{annee}'


def _titre_document(titre, intitule):
    base = f'{titre.strip().capitalize()} de {INSTITUTION}'
    return f'{base} ({intitule})' if intitule else base


@dataclass(frozen=True)
class ResultatChargement:
    cree: bool
    reglement: ReglementInterieur


def charger(chemin):
    """Load the règlement from *chemin* (.docx); return ResultatChargement."""
    chemin = Path(chemin)
    contenu = chemin.read_bytes()
    empreinte = hashlib.sha256(contenu).hexdigest()

    existant = ReglementInterieur.objects.first()
    if existant is not None:
        if existant.sha256 == empreinte:
            return ResultatChargement(False, existant)
        raise ReglementError(
            'Un règlement intérieur est déjà chargé ; il ne peut pas être '
            'modifié ni remplacé par un autre fichier.'
        )

    lu = analyser(lire_paragraphes_docx(contenu))
    for article in lu.articles:
        # Same rule as decisions and events: nothing that identifies a person.
        refuser_coordonnees_personnelles(article.texte)
    intitule = _intitule_version(chemin.name)
    titre_document = _titre_document(lu.titre, intitule)

    with transaction.atomic():
        category, _ = Category.objects.get_or_create(
            slug='reglement-interieur', defaults={'name': 'Règlement intérieur'},
        )
        document = Document.objects.create(
            title=titre_document[:250],
            description='Texte de référence chargé depuis le corpus ; non modifiable.',
            category=category,
            nature=Document.Nature.REGLEMENT,
            access_level=Document.AccessLevel.STUDENT,
            status=Document.Status.ACTIVE,
        )
        version = DocumentVersion(
            document=document, version_number=1, original_filename=chemin.name,
        )
        version.file.save(chemin.name, ContentFile(contenu), save=False)
        version.save()
        reglement = ReglementInterieur.objects.create(
            titre=lu.titre, intitule_version=intitule, nom_fichier=chemin.name,
            sha256=empreinte, visa=lu.visa, document=document,
        )
        for index, article in enumerate(lu.articles):
            chunk = DocumentChunk.objects.create(
                document_version=version,
                chunk_index=index,
                content=(
                    f'{titre_document}\n{article.titre_section}\n'
                    f'Article {article.numero} : {article.titre}\n{article.texte}'
                ),
                section=article.titre_section[:200],
                metadata={'source_type': 'docx', 'article': article.numero,
                          'decoupage': 'un passage par article'},
            )
            ArticleReglement.objects.create(
                reglement=reglement, numero=article.numero, titre=article.titre,
                titre_section=article.titre_section, texte=article.texte,
                chunk=chunk,
            )
        # The articles are already split; the queue indexes them.
        enfiler_preparation(version)
        record_document_event(None, document, action='reglement_charge',
                              result=DocumentAccessAudit.Result.ALLOWED)
    return ResultatChargement(True, reglement)
