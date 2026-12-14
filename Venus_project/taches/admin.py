from django.contrib import admin
from django.utils import timezone

from .models import Tache


@admin.register(Tache)
class TacheAdmin(admin.ModelAdmin):
    list_display = ('pk', 'type_tache', 'etat', 'tentatives', 'cree_le', 'termine_le')
    list_filter = ('etat', 'type_tache')
    readonly_fields = [field.name for field in Tache._meta.fields]
    actions = ('relancer',)

    def has_add_permission(self, request):
        return False

    @admin.action(description='Relancer les tâches en échec sélectionnées')
    def relancer(self, request, queryset):
        nombre = queryset.filter(etat=Tache.Etat.ECHEC).update(
            etat=Tache.Etat.EN_ATTENTE, tentatives=0, executer_apres=timezone.now(),
            termine_le=None,
        )
        self.message_user(request, f'{nombre} tâche(s) remise(s) en file.')
