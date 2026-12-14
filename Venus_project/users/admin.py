from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group

from knowledge.access import (
    COMMUNICATION_GROUP,
    DIRECTION_GROUP,
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    TEACHER_GROUP,
)

from .models import User


# (action name, group name) — one admin action per role, used to activate
# the accounts created by the public sign-up (users.forms.InscriptionForm).
ROLE_ACTIONS = (
    ("activer_comme_etudiant", STUDENT_GROUP),
    ("activer_comme_personnel", STAFF_GROUP),
    ("activer_comme_enseignant", TEACHER_GROUP),
    ("activer_comme_direction_des_etudes", DIRECTION_GROUP),
    ("activer_comme_communication", COMMUNICATION_GROUP),
    ("activer_comme_administrateur_documentaire", DOCUMENT_ADMIN_GROUP),
)


def _activation_action(name, group_name):
    def action(modeladmin, request, queryset):
        group, _ = Group.objects.get_or_create(name=group_name)
        count = 0
        for user in queryset:
            user.is_active = True
            user.save(update_fields=["is_active"])
            user.groups.add(group)
            count += 1
        modeladmin.message_user(
            request,
            f"{count} compte(s) activé(s) avec le rôle « {group_name} ».",
            messages.SUCCESS,
        )

    action.__name__ = name
    action.short_description = f"Activer et attribuer le rôle « {group_name} »"
    # Granting a role changes the account: a staff member who may only view
    # users must not be able to activate accounts or hand out roles.
    action.allowed_permissions = ("change",)
    return action


class VenusUserAdmin(UserAdmin):
    list_display = ("username", "email", "first_name", "last_name", "is_active", "is_staff")
    list_filter = ("is_active", "groups", "is_staff", "is_superuser")
    actions = [_activation_action(name, group) for name, group in ROLE_ACTIONS]


admin.site.register(User, VenusUserAdmin)
