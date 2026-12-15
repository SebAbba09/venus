import mimetypes
import os
from pathlib import Path
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .access import (
    can_manage_document,
    can_view_document,
    is_document_administrator,
    is_foreign_private,
    peut_televerser,
    record_document_event,
    visible_documents_for_user,
)
from .models import Category, Document, DocumentAccessAudit, DocumentVersion, Televersement
from .publication import change_document_status
from .traitement import enfiler_preparation
from .services import extract_document_text


def document_label_for(user, document):
    """Title shown to *user*; neutral label for another user's private
    document (decision D-S1: id only, nothing identifying)."""
    if is_foreign_private(user, document):
        return f'Document privé #{document.pk}'
    return document.title


def _masked_view_of(document, current_version=None):
    """Neutral stand-ins for another user's private document.

    Only what status management needs (id, status, access level, version
    number) is copied.  Title, description, category, owner and file names
    are never handed to the template layer, so a template mistake cannot
    leak them (server-side protection, D-S1).
    """
    masked_document = SimpleNamespace(
        pk=document.pk,
        title=f'Document privé #{document.pk}',
        description='',
        category=None,
        owner=None,
        status=document.status,
        get_status_display=document.get_status_display(),
        access_level=document.access_level,
        get_access_level_display=document.get_access_level_display(),
    )
    masked_version = None
    if current_version is not None:
        masked_version = SimpleNamespace(
            version_number=current_version.version_number,
            original_filename='',
        )
    return masked_document, masked_version

MAX_DOCUMENT_UPLOAD_BYTES = 10 * 1024 * 1024


# ---------------------------------------------------------------------------
# Decorators / helpers
# ---------------------------------------------------------------------------

def _require_document_admin(view_fn):
    """Decorator: user must be authenticated AND be a document administrator."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.shortcuts import redirect as _redirect
            return _redirect('users:login')
        if not is_document_administrator(request.user):
            return HttpResponseForbidden(
                'Accès réservé aux Administrateurs documentaires.'
            )
        return view_fn(request, *args, **kwargs)
    wrapper.__name__ = view_fn.__name__
    wrapper.__doc__ = view_fn.__doc__
    return wrapper


def _get_next_version_number(document):
    """Return the next version number for a document (max existing + 1, min 1)."""
    existing = document.versions.aggregate(
        max_v=__import__('django.db.models', fromlist=['Max']).Max('version_number')
    )['max_v']
    return (existing or 0) + 1


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

class DocumentCreateForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = [
            'title',
            'description',
            'category',
            'access_level',
            'owner',
            'allowed_groups',
        ]
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'allowed_groups': forms.CheckboxSelectMultiple(),
        }
        labels = {
            'title': 'Titre',
            'description': 'Description',
            'category': 'Catégorie',
            'access_level': "Niveau d\u2019acc\u00e8s",
            'owner': 'Propriétaire',
            'allowed_groups': 'Groupes autorisés',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Restrict owner choices to real users (no anonymous placeholder)
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.fields['owner'].queryset = User.objects.order_by('username')
        self.fields['owner'].required = False
        # Only show business groups (not internal Django groups)
        from .access import (
            COMMUNICATION_GROUP,
            DIRECTION_GROUP,
            DOCUMENT_ADMIN_GROUP,
            STAFF_GROUP,
            STUDENT_GROUP,
            TEACHER_GROUP,
        )
        self.fields['allowed_groups'].queryset = Group.objects.filter(
            name__in=(
                STUDENT_GROUP, STAFF_GROUP, TEACHER_GROUP,
                DOCUMENT_ADMIN_GROUP, DIRECTION_GROUP, COMMUNICATION_GROUP,
            )
        ).order_by('name')
        self.fields['allowed_groups'].required = False

    def clean(self):
        """Cross-field validation rules enforced server-side.

        These rules are intentionally kept in the form (not only in JavaScript)
        so that direct POST requests without a browser also trigger them.

        Rules:
        - PRIVATE: owner is required.
        - GROUP: at least one entry in allowed_groups is required.
        - STUDENT / STAFF / ADMIN: no additional constraint on owner or
          allowed_groups (they are simply ignored at ACL evaluation time).
        """
        cleaned = super().clean()
        access_level = cleaned.get('access_level')
        owner = cleaned.get('owner')
        allowed_groups = cleaned.get('allowed_groups')

        if access_level == Document.AccessLevel.PRIVATE:
            if not owner:
                self.add_error(
                    'owner',
                    'Un document de portée « private » doit avoir un propriétaire.'
                )

        if access_level == Document.AccessLevel.GROUP:
            if not allowed_groups:
                self.add_error(
                    'allowed_groups',
                    'Un document de portée « group » doit avoir au moins un groupe autorisé.'
                )

        return cleaned


class DocumentVersionUploadForm(forms.ModelForm):
    """Upload form for a document version file.

    Accepted formats: PDF, DOCX, TXT.

    Validation strategy:
    - Extension check (first pass): quick rejection of obviously wrong types.
    - Magic-byte check (second pass): reads the first 8 bytes of the file to
      confirm the actual binary format, regardless of the filename or the
      Content-Type header supplied by the browser.  This prevents a renamed
      file from bypassing the format gate.

    Magic signatures used:
      PDF  : b'%PDF-'        (first 5 bytes)
      DOCX : b'PK\\x03\\x04'  (first 4 bytes — ZIP container)
      TXT  : no fixed magic; accepted when extension is .txt and the first
             512 bytes are valid UTF-8.

    File size limit:
      Files larger than 10 Mio are refused before a DocumentVersion or a
      permanent storage object is created. This business limit is independent
      from Django's memory-upload threshold.
    """

    # Magic-byte signatures for binary formats
    _PDF_MAGIC  = b'%PDF-'
    _DOCX_MAGIC = b'PK\x03\x04'

    class Meta:
        model = DocumentVersion
        fields = ['file']
        labels = {'file': 'Fichier (PDF, DOCX ou TXT)'}

    def clean_file(self):
        uploaded = self.cleaned_data.get('file')
        if not uploaded:
            return uploaded

        if uploaded.size > MAX_DOCUMENT_UPLOAD_BYTES:
            raise forms.ValidationError(
                'Le fichier dépasse la taille maximale autorisée (10 Mio).'
            )

        # ── 1. Extension check ───────────────────────────────────────────────
        ext = Path(uploaded.name).suffix.lower()
        if ext not in ('.pdf', '.docx', '.txt'):
            raise forms.ValidationError(
                'Format non supporté. Utilisez PDF, DOCX ou TXT.'
            )

        # ── 2. Magic-byte check ──────────────────────────────────────────────
        # Read the first 8 bytes without consuming the upload stream.
        uploaded.seek(0)
        header = uploaded.read(8)
        uploaded.seek(0)

        if ext == '.pdf':
            if not header.startswith(self._PDF_MAGIC):
                raise forms.ValidationError(
                    'Le fichier ne semble pas être un PDF valide '
                    '(en-tête de fichier incorrect).'
                )

        elif ext == '.docx':
            if not header.startswith(self._DOCX_MAGIC):
                raise forms.ValidationError(
                    'Le fichier ne semble pas être un DOCX valide '
                    '(en-tête de fichier incorrect).'
                )

        elif ext == '.txt':
            # TXT has no binary magic; verify the first 512 bytes are valid UTF-8.
            uploaded.seek(0)
            sample = uploaded.read(512)
            uploaded.seek(0)
            try:
                sample.decode('utf-8')
            except UnicodeDecodeError:
                raise forms.ValidationError(
                    'Le fichier TXT ne semble pas être du texte UTF-8 valide.'
                )

        return uploaded


# ---------------------------------------------------------------------------
# Existing view — preserved exactly
# ---------------------------------------------------------------------------

@require_GET
def document_detail(request, document_id):
    """JSON endpoint: returns document metadata if the user is authorised."""
    document = Document.objects.filter(pk=document_id).first()
    if document is None or not can_view_document(request.user, document):
        record_document_event(
            request.user,
            document,
            action='view',
            result='denied',
        )
        raise Http404

    record_document_event(
        request.user,
        document,
        action='view',
        result='allowed',
    )
    return JsonResponse({
        'id': document.pk,
        'title': document.title,
    })


# ---------------------------------------------------------------------------
# Document list
# ---------------------------------------------------------------------------

@_require_document_admin
def document_list(request):
    """List all documents for the document administrator, with filters."""
    # One query per relation, whatever the number of documents: versions are
    # prefetched and the current one is picked in Python; the règlement link
    # (Document.is_managed) is joined.
    documents = Document.objects.select_related(
        'category', 'owner', 'reglement_interieur',
    ).prefetch_related('versions').order_by('title')

    # Optional filters
    status_filter = request.GET.get('status', '')
    access_filter = request.GET.get('access_level', '')
    if status_filter:
        documents = documents.filter(status=status_filter)
    if access_filter:
        documents = documents.filter(access_level=access_filter)

    # Annotate current version number for display.  Private documents of
    # other users stay listed (their status can still be managed, D-S1) but
    # every identifying field is masked SERVER-SIDE: title, description,
    # category, owner and file name never reach the template.  Masked rows
    # are moved after the others and sorted by id, so that their position
    # in the title ordering does not hint at the hidden title.
    doc_list = []
    masked_list = []
    for doc in documents:
        current = max(doc.versions.all(), key=lambda v: v.version_number, default=None)
        masked = is_foreign_private(request.user, doc)
        if masked:
            shown_doc, shown_version = _masked_view_of(doc, current)
        else:
            shown_doc, shown_version = doc, current
        entry = {
            'document': shown_doc,
            'current_version': shown_version,
            'masked': masked,
            'display_title': document_label_for(request.user, doc),
            # Règlement, decisions and events: no manual action is offered.
            'managed': doc.is_managed,
            # Processing state of the latest version (task queue); the error
            # text is shown to administrators only for unmasked documents.
            'etat': current.etat_traitement if current else '',
            'etat_label': current.get_etat_traitement_display() if current else '',
            'erreur': (current.erreur_traitement if current and not masked else ''),
        }
        (masked_list if masked else doc_list).append(entry)
    doc_list.extend(sorted(masked_list, key=lambda item: item['document'].pk))

    context = {
        'doc_list': doc_list,
        'status_choices': Document.Status.choices,
        'access_choices': Document.AccessLevel.choices,
        'selected_status': status_filter,
        'selected_access': access_filter,
    }
    return render(request, 'knowledge/document_list.html', context)


# ---------------------------------------------------------------------------
# Document create
# ---------------------------------------------------------------------------

@_require_document_admin
def document_create(request):
    """Create a new document (draft by default). Admin doc only."""
    if request.method == 'POST':
        form = DocumentCreateForm(request.POST)
        if form.is_valid():
            document = form.save(commit=False)
            document.status = Document.Status.DRAFT
            # Refocusing: a document created by hand is an archive, never part
            # of the assistant's corpus (règlement loaded from the corpus,
            # decisions and events published from their dedicated pages).
            document.nature = Document.Nature.HORS_PERIMETRE
            document.created_by = request.user
            document.save()
            form.save_m2m()
            record_document_event(
                request.user,
                document,
                action='create',
                result=DocumentAccessAudit.Result.ALLOWED,
            )
            messages.success(request, f'Document « {document.title} » créé (brouillon). Uploadez maintenant un fichier pour pouvoir le publier.')
            return redirect('knowledge:document-list')
    else:
        form = DocumentCreateForm()

    return render(request, 'knowledge/document_create.html', {'form': form})


# ---------------------------------------------------------------------------
# Document version upload
# ---------------------------------------------------------------------------

@_require_document_admin
def document_upload(request, document_id):
    """Upload a new version file for an existing document. Admin doc only.

    For the private document of another user the upload stays possible (it
    is the only authorised way to supply the file of a private document
    created for a third party, D-S2) but the page is masked server-side:
    no title, no previous file names, no uploader names.
    """
    document = get_object_or_404(Document, pk=document_id)
    masked = is_foreign_private(request.user, document)
    label = document_label_for(request.user, document)

    if document.is_managed:
        # Decision and event documents are generated from their record
        # (direction.services); the règlement intérieur is loaded once from
        # the corpus and never modified.  A manual upload would contradict them.
        record_document_event(
            request.user,
            document,
            action='upload_refused_managed',
            result=DocumentAccessAudit.Result.DENIED,
        )
        messages.error(
            request,
            f'« {label} » est géré par l’application (règlement intérieur, '
            'décision ou événement) : aucun fichier ne peut y être téléversé.',
        )
        return redirect('knowledge:document-list')

    if request.method == 'POST':
        form = DocumentVersionUploadForm(request.POST, request.FILES)
        if form.is_valid():
            with transaction.atomic():
                version = form.save(commit=False)
                version.document = document
                version.version_number = _get_next_version_number(document)
                version.original_filename = request.FILES['file'].name
                version.uploaded_by = request.user
                version.etat_traitement = DocumentVersion.EtatTraitement.RECUE
                version.save()
                # Ingestion and indexing run in the task queue (lancer_worker).
                enfiler_preparation(version)
            record_document_event(
                request.user,
                document,
                action='upload_version',
                result=DocumentAccessAudit.Result.ALLOWED,
            )
            messages.success(
                request,
                f'Version {version.version_number} uploadée pour « {label} ».'
            )
            suite = (
                ' D\u2019ici là, l\u2019assistant continue d\u2019utiliser la version '
                'précédente prête.' if version.version_number > 1
                else ' L\u2019assistant l\u2019utilisera dès qu\u2019elle sera prête.'
            )
            messages.info(
                request,
                f'La version {version.version_number} sera découpée puis indexée '
                'automatiquement par la file de tâches.' + suite
            )
            return redirect('knowledge:document-list')
    else:
        form = DocumentVersionUploadForm()

    current_versions = (
        document.versions.none() if masked
        else document.versions.order_by('-version_number')
    )
    return render(request, 'knowledge/document_upload.html', {
        'document': _masked_view_of(document)[0] if masked else document,
        'display_title': label,
        'masked': masked,
        'form': form,
        'current_versions': current_versions,
    })


# ---------------------------------------------------------------------------
# Lifecycle actions (POST only)
# ---------------------------------------------------------------------------

def _lifecycle_action(request, document_id, new_status, refused_prefix, success_msg):
    """Shared view logic; the business rules live in knowledge.publication."""
    if not request.user.is_authenticated:
        return redirect('users:login')
    if not is_document_administrator(request.user):
        return HttpResponseForbidden('Accès réservé aux Administrateurs documentaires.')

    document = get_object_or_404(Document, pk=document_id)
    label = document_label_for(request.user, document)
    result = change_document_status(request.user, document, new_status)
    if result.ok:
        messages.success(request, success_msg.format(title=label))
    else:
        messages.error(request, f'« {label} » {refused_prefix} : {result.message}')
    return redirect('knowledge:document-list')


@require_POST
def document_publish(request, document_id):
    """Publish a document through knowledge.publication.change_document_status.

    The document must have at least one version with an exploitable file
    before it can be made active.  If no valid version exists the document
    stays in its current status, an error message is shown, and the refusal
    is recorded in the audit trail (same rule for web and Django admin).
    """
    return _lifecycle_action(
        request, document_id,
        Document.Status.ACTIVE, 'ne peut pas être publié',
        '« {title} » publié et accessible aux utilisateurs.',
    )


@require_POST
def document_deactivate(request, document_id):
    return _lifecycle_action(
        request, document_id,
        Document.Status.INACTIVE, 'ne peut pas être désactivé',
        '« {title} » désactivé.',
    )


@require_POST
def document_archive(request, document_id):
    return _lifecycle_action(
        request, document_id,
        Document.Status.ARCHIVED, 'ne peut pas être archivé',
        '« {title} » archivé.',
    )


# ---------------------------------------------------------------------------
# Secure file download
# ---------------------------------------------------------------------------

@login_required(login_url='users:login')
@require_GET
def document_download(request, document_id):
    """Serve the current version file only if the user is authorised.

    Security invariants:
    - User must be authenticated (enforced by @login_required).
    - Document must exist and be accessible via can_view_document (ACL check).
    - Document must be ACTIVE for ordinary users; admin doc bypasses this via
      can_view_document which already handles all statuses.
    - The file is never served from MEDIA_URL directly; this view is the only
      path to the content.
    - If no version exists, a 404 is returned rather than an error.
    """
    document = Document.objects.filter(pk=document_id).first()

    if document is None or not can_view_document(request.user, document):
        record_document_event(
            request.user,
            document,
            action='download',
            result='denied',
        )
        raise Http404

    current_version = document.versions.order_by('-version_number').first()
    if current_version is None or not current_version.file:
        record_document_event(
            request.user,
            document,
            action='download',
            result='denied',
        )
        raise Http404

    # Verify the file actually exists on disk before serving
    try:
        file_path = current_version.file.path
    except Exception:
        raise Http404

    if not os.path.exists(file_path):
        raise Http404

    record_document_event(
        request.user,
        document,
        action='download',
        result='allowed',
    )

    content_type, _ = mimetypes.guess_type(file_path)
    content_type = content_type or 'application/octet-stream'

    response = FileResponse(
        open(file_path, 'rb'),
        content_type=content_type,
        as_attachment=True,
        filename=current_version.original_filename or Path(file_path).name,
    )
    return response


# ---------------------------------------------------------------------------
# Preview before download (15/12/2026): PDF pages as images, text otherwise.
# Same access rule as the download; nothing is stored, nothing is framed.
# ---------------------------------------------------------------------------

APERCU_PAGES_MAX = 5
APERCU_TEXTE_MAX = 8000


def _version_visible(request, document_id, action='preview'):
    """Current version of a document the user may see, else 404 (audited)."""
    document = Document.objects.filter(pk=document_id).first()
    if document is None or not can_view_document(request.user, document):
        record_document_event(request.user, document, action=action, result='denied')
        raise Http404
    version = document.versions.order_by('-version_number').first()
    if version is None or not version.file:
        raise Http404
    try:
        chemin = version.file.path
    except Exception:
        raise Http404
    if not os.path.exists(chemin):
        raise Http404
    return document, version, chemin


@login_required(login_url='users:login')
@require_GET
def document_apercu(request, document_id):
    document, version, chemin = _version_visible(request, document_id)
    record_document_event(request.user, document, action='preview', result='allowed')
    extension = Path(chemin).suffix.lower()
    nb_pages, sections, tronque, erreur = 0, [], False, ''
    if extension == '.pdf':
        try:
            import fitz
            with fitz.open(chemin) as pdf:
                nb_pages = pdf.page_count
        except Exception:
            erreur = 'Ce PDF ne peut pas être affiché.'
    else:
        try:
            longueur = 0
            for partie in extract_document_text(chemin, extension):
                reste = APERCU_TEXTE_MAX - longueur
                if reste <= 0:
                    tronque = True
                    break
                texte = partie['text']
                if len(texte) > reste:
                    texte, tronque = texte[:reste].rsplit(' ', 1)[0] + ' …', True
                longueur += len(texte)
                sections.append({'titre': partie.get('section') or '', 'texte': texte})
        except Exception:
            erreur = 'Le contenu de ce fichier ne peut pas être affiché.'
    return render(request, 'knowledge/apercu.html', {
        'document': document,
        'version': version,
        'type': extension.lstrip('.').upper(),
        'nb_pages': nb_pages,
        'pages': range(1, min(nb_pages, APERCU_PAGES_MAX) + 1),
        'pages_restantes': max(nb_pages - APERCU_PAGES_MAX, 0),
        'sections': sections,
        'tronque': tronque,
        'erreur': erreur,
    })


@login_required(login_url='users:login')
@require_GET
def document_apercu_page(request, document_id, page):
    _document, _version, chemin = _version_visible(request, document_id)
    if Path(chemin).suffix.lower() != '.pdf' or not 1 <= page <= APERCU_PAGES_MAX:
        raise Http404
    try:
        import fitz
        with fitz.open(chemin) as pdf:
            if page > pdf.page_count:
                raise Http404
            image = pdf[page - 1].get_pixmap(dpi=110).tobytes('png')
    except Http404:
        raise
    except Exception:
        raise Http404
    reponse = HttpResponse(image, content_type='image/png')
    reponse['Cache-Control'] = 'private, max-age=300'
    return reponse


# ---------------------------------------------------------------------------
# Upload by the staff, then validation by a document administrator (15/12/2026)
# ---------------------------------------------------------------------------

CATEGORIE_TELEVERSEMENTS = ('documents-televerses', 'Documents téléversés')


class TeleversementForm(forms.Form):
    titre = forms.CharField(label='Titre du document', max_length=250)
    description = forms.CharField(
        label='Description (facultatif)', required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        help_text='Ce que contient le document et à qui il s’adresse.',
    )
    fichier = forms.FileField(
        label='Fichier', help_text='PDF, DOCX ou TXT, 10 Mio au maximum.',
        widget=forms.ClearableFileInput(attrs={'accept': '.pdf,.docx,.txt'}),
    )

    def clean_fichier(self):
        # Same checks as the administrators' upload (size, extension, magic bytes).
        controle = DocumentVersionUploadForm(files={'file': self.cleaned_data['fichier']})
        if not controle.is_valid():
            raise forms.ValidationError(controle.errors['file'])
        return controle.cleaned_data['file']


class ValidationForm(forms.Form):
    DECISIONS = (('publier', 'Publier'), ('refuser', 'Refuser'))
    CLASSEMENTS = (
        ('reference', 'Texte de référence : l’assistant peut s’en servir pour répondre'),
        ('consultation', 'Document à consulter : téléchargeable, sans servir aux réponses'),
    )
    ACCES = (
        (Document.AccessLevel.STUDENT, 'Étudiants et personnel'),
        (Document.AccessLevel.STAFF, 'Personnel uniquement'),
    )

    decision = forms.ChoiceField(choices=DECISIONS)
    classement = forms.ChoiceField(choices=CLASSEMENTS, required=False)
    acces = forms.ChoiceField(choices=ACCES, required=False)
    motif = forms.CharField(required=False, max_length=1000)

    def clean(self):
        donnees = super().clean()
        if donnees.get('decision') == 'publier':
            if not donnees.get('classement'):
                self.add_error('classement', 'Choisissez le classement du document.')
            if not donnees.get('acces'):
                self.add_error('acces', 'Choisissez qui peut consulter le document.')
        if donnees.get('decision') == 'refuser' and not (donnees.get('motif') or '').strip():
            self.add_error('motif', 'Indiquez le motif du refus : il sera montré à l’auteur de l’envoi.')
        return donnees


def _require_peut_televerser(view_fn):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('users:login')
        if not peut_televerser(request.user):
            return HttpResponseForbidden('Téléversement réservé aux membres du personnel de l’établissement.')
        return view_fn(request, *args, **kwargs)
    wrapper.__name__ = view_fn.__name__
    wrapper.__doc__ = view_fn.__doc__
    return wrapper


@_require_peut_televerser
def televerser(request):
    """Upload a document; it waits for the validation of a document administrator."""
    if request.method == 'POST':
        form = TeleversementForm(request.POST, request.FILES)
        if form.is_valid():
            slug, nom = CATEGORIE_TELEVERSEMENTS
            categorie, _ = Category.objects.get_or_create(slug=slug, defaults={'name': nom})
            fichier = form.cleaned_data['fichier']
            with transaction.atomic():
                document = Document.objects.create(
                    title=form.cleaned_data['titre'],
                    description=form.cleaned_data['description'],
                    category=categorie,
                    access_level=Document.AccessLevel.STAFF,
                    status=Document.Status.DRAFT,
                    nature=Document.Nature.HORS_PERIMETRE,
                    created_by=request.user,
                    owner=request.user,
                )
                version = DocumentVersion.objects.create(
                    document=document,
                    version_number=1,
                    file=fichier,
                    original_filename=fichier.name,
                    uploaded_by=request.user,
                    etat_traitement=DocumentVersion.EtatTraitement.RECUE,
                )
                Televersement.objects.create(document=document, soumis_par=request.user)
                # Prepared in advance (task queue): published at once when validated.
                enfiler_preparation(version)
            record_document_event(request.user, document, action='televersement',
                                  result=DocumentAccessAudit.Result.ALLOWED)
            messages.success(
                request,
                f'« {document.title} » est envoyé. Un administrateur documentaire va le relire avant publication.',
            )
            return redirect('knowledge:televerser')
    else:
        form = TeleversementForm()
    envois = list(Televersement.objects.filter(soumis_par=request.user)
                  .select_related('document').prefetch_related('document__versions'))
    for envoi in envois:
        # File type badge of the list (PDF, DOCX, TXT).
        premiere = min(envoi.document.versions.all(), key=lambda v: v.version_number, default=None)
        envoi.extension = Path(premiere.original_filename).suffix.lstrip('.').upper() if premiere else ''
    return render(request, 'knowledge/televerser.html', {'form': form, 'envois': envois})


@_require_document_admin
def validation(request):
    """Uploads waiting for a decision, then the last ones processed."""
    base = Televersement.objects.select_related('document', 'soumis_par', 'traite_par')
    return render(request, 'knowledge/validation.html', {
        'en_attente': base.filter(statut=Televersement.Statut.EN_ATTENTE).order_by('soumis_le'),
        'traites': base.exclude(statut=Televersement.Statut.EN_ATTENTE).order_by('-traite_le')[:10],
        'form': ValidationForm(),
    })


@require_POST
@_require_document_admin
def valider(request, televersement_id):
    envoi = get_object_or_404(
        Televersement.objects.select_related('document'),
        pk=televersement_id, statut=Televersement.Statut.EN_ATTENTE,
    )
    document = envoi.document
    form = ValidationForm(request.POST)
    if not form.is_valid():
        for erreurs in form.errors.values():
            for erreur in erreurs:
                messages.error(request, f'« {document.title} » : {erreur}')
        return redirect('knowledge:validation')

    if form.cleaned_data['decision'] == 'publier':
        document.nature = (Document.Nature.REGLEMENT if form.cleaned_data['classement'] == 'reference'
                           else Document.Nature.CONSULTATION)
        document.access_level = form.cleaned_data['acces']
        document.save(update_fields=('nature', 'access_level', 'updated_at'))
        resultat = change_document_status(request.user, document, Document.Status.ACTIVE)
        nouveau_statut = Televersement.Statut.PUBLIE
    else:
        resultat = change_document_status(request.user, document, Document.Status.ARCHIVED)
        nouveau_statut = Televersement.Statut.REFUSE
        envoi.motif_refus = form.cleaned_data['motif'].strip()

    if not resultat.ok:
        messages.error(request, f'« {document.title} » : {resultat.message}')
        return redirect('knowledge:validation')
    envoi.statut = nouveau_statut
    envoi.traite_par = request.user
    envoi.traite_le = timezone.now()
    envoi.save()
    messages.success(request, f'« {document.title} » : {envoi.get_statut_display().lower()}.')
    return redirect('knowledge:validation')
