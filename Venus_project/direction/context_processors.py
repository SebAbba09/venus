from knowledge.access import (
    can_manage_decisions,
    can_manage_events,
    is_document_administrator,
    peut_televerser,
)
from knowledge.models import Televersement
from users.membres import peut_gerer_membres


def roles(request):
    """Navigation flags for the templates (links shown per role)."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        'vm_peut_gerer_decisions': can_manage_decisions(user),
        'vm_peut_gerer_evenements': can_manage_events(user),
        'vm_est_admin_documentaire': is_document_administrator(user),
        'vm_peut_televerser': peut_televerser(user),
        'vm_peut_gerer_membres': peut_gerer_membres(user),
        # Uploads waiting for validation (badge of the navigation).
        'vm_televersements_en_attente': (
            Televersement.objects.filter(statut=Televersement.Statut.EN_ATTENTE).count()
            if is_document_administrator(user) else 0
        ),
        'vm_role': ', '.join(user.groups.values_list('name', flat=True)) or (
            'Administrateur' if user.is_superuser else 'Compte sans rôle'
        ),
    }
