"""Back-office of the two publishing roles.

- Décisions administratives: « Direction des études » only.
- Événements de la vie étudiante: « Communication » only.

Access to /admin/ additionally requires ``is_staff`` (standard Django).  The
status is never edited in the form: it changes through the actions, which
call ``direction.services`` (synchronisation with the assistant's corpus).
Saving a record that is already published republishes it, so that the
assistant never serves an outdated text.  Nothing is ever deleted: decisions
are abrogated, events cancelled.
"""
from django.contrib import admin, messages

from knowledge.access import (
    can_manage_decisions,
    can_manage_events,
    is_document_administrator,
)

from . import services
from .models import (
    ArticleReglement,
    DecisionAdministrative,
    EvenementScolaire,
    ReglementInterieur,
)


class _LectureSeuleReglement:
    """The règlement intérieur is loaded once from the corpus: read-only."""

    def _allowed(self, request):
        user = request.user
        return (can_manage_decisions(user) or can_manage_events(user)
                or is_document_administrator(user))

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReglementInterieur)
class ReglementInterieurAdmin(_LectureSeuleReglement, admin.ModelAdmin):
    list_display = ('titre', 'intitule_version', 'nom_fichier', 'charge_le')


@admin.register(ArticleReglement)
class ArticleReglementAdmin(_LectureSeuleReglement, admin.ModelAdmin):
    list_display = ('numero', 'titre', 'titre_section')
    search_fields = ('titre', 'texte')
    fields = ('reglement', 'numero', 'titre', 'titre_section', 'texte')


class _RolePermissionsMixin:
    role_check = None  # function(user) -> bool

    def _allowed(self, request):
        return bool(type(self).role_check(request.user))

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return self._allowed(request)

    def has_change_permission(self, request, obj=None):
        return self._allowed(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        return queryset if self._allowed(request) else queryset.none()

    def _report(self, request, resultats):
        ok = [r for r in resultats if r.ok]
        refus = [r for r in resultats if not r.ok]
        if ok:
            self.message_user(
                request,
                f'{len(ok)} fiche(s) publiée(s) ou mise(s) à jour. Pensez à lancer '
                'l’indexation (manage.py indexer_direction) pour que l’assistant '
                'les retrouve.',
                messages.SUCCESS, fail_silently=True,
            )
        for resultat in refus:
            self.message_user(request, resultat.message or resultat.code,
                              messages.ERROR, fail_silently=True)

    def save_model(self, request, obj, form, change):
        if obj.cree_par_id is None:
            obj.cree_par = request.user
        super().save_model(request, obj, form, change)
        if services.est_publie(obj):
            self._report(request, [self.republier(request.user, obj)])


@admin.register(DecisionAdministrative)
class DecisionAdministrativeAdmin(_RolePermissionsMixin, admin.ModelAdmin):
    role_check = staticmethod(can_manage_decisions)
    list_display = ('reference', 'titre', 'type_decision', 'date_decision',
                    'public_concerne', 'niveau_acces', 'statut')
    list_filter = ('statut', 'type_decision', 'public_concerne', 'niveau_acces')
    search_fields = ('reference', 'titre', 'objet')
    readonly_fields = ('statut', 'publiee_le', 'abrogee_le', 'document',
                       'created_at', 'updated_at')
    fieldsets = (
        (None, {'fields': ('reference', 'titre', 'type_decision', 'objet',
                           'article_reglement')}),
        ('Dates', {'fields': ('date_decision', 'date_effet', 'date_fin_validite')}),
        ('Diffusion', {'fields': ('public_concerne', 'precision_public', 'niveau_acces')}),
        ('Suivi', {'fields': ('statut', 'publiee_le', 'abrogee_le', 'document',
                              'created_at', 'updated_at')}),
    )
    actions = ('action_publier', 'action_abroger')

    @staticmethod
    def republier(user, obj):
        return services.publier_decision(user, obj)

    @admin.action(description='Publier les décisions sélectionnées')
    def action_publier(self, request, queryset):
        self._report(request, [services.publier_decision(request.user, d) for d in queryset])

    @admin.action(description='Abroger les décisions sélectionnées')
    def action_abroger(self, request, queryset):
        self._report(request, [services.abroger_decision(request.user, d) for d in queryset])


@admin.register(EvenementScolaire)
class EvenementScolaireAdmin(_RolePermissionsMixin, admin.ModelAdmin):
    role_check = staticmethod(can_manage_events)
    list_display = ('titre', 'type_evenement', 'date_debut', 'lieu',
                    'public_concerne', 'niveau_acces', 'statut')
    list_filter = ('statut', 'type_evenement', 'public_concerne', 'niveau_acces')
    search_fields = ('titre', 'description', 'lieu', 'organisateur')
    readonly_fields = ('statut', 'publie_le', 'document', 'created_at', 'updated_at')
    fieldsets = (
        (None, {'fields': ('titre', 'type_evenement', 'description')}),
        ('Date et lieu', {'fields': ('date_debut', 'date_fin', 'lieu', 'organisateur')}),
        ('Participation', {'fields': ('inscription_requise', 'date_limite_inscription',
                                      'participation_financiere')}),
        ('Diffusion', {'fields': ('public_concerne', 'precision_public', 'niveau_acces',
                                  'decision')}),
        ('Suivi', {'fields': ('statut', 'motif_changement', 'publie_le', 'document',
                              'created_at', 'updated_at')}),
    )
    actions = ('action_publier', 'action_reporter', 'action_annuler')

    @staticmethod
    def republier(user, obj):
        return services.publier_evenement(user, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'decision':
            # Only decisions in force may frame an event.
            kwargs['queryset'] = DecisionAdministrative.objects.filter(
                statut=DecisionAdministrative.Statut.EN_VIGUEUR,
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.action(description='Publier les événements sélectionnés')
    def action_publier(self, request, queryset):
        self._report(request, [services.publier_evenement(request.user, e) for e in queryset])

    @admin.action(description='Marquer comme reportés (après modification des dates)')
    def action_reporter(self, request, queryset):
        self._report(request, [services.reporter_evenement(request.user, e) for e in queryset])

    @admin.action(description='Annuler les événements sélectionnés')
    def action_annuler(self, request, queryset):
        self._report(request, [services.annuler_evenement(request.user, e) for e in queryset])
