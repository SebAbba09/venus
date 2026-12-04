from django.contrib import admin

from .models import Conversation


# Message is deliberately NOT registered: questions and generated answers may
# quote passages of private documents, and no administrative role (document
# administrator, is_staff operator, superuser) may read them.
@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    """Metadata only (owner, dates, number of messages); never any content."""

    list_display = ('id', 'user', 'created_at', 'updated_at', 'message_count')
    list_select_related = ('user',)
    fields = ('user', 'created_at', 'updated_at', 'message_count')
    readonly_fields = fields
    ordering = ('-updated_at',)

    @admin.display(description='Messages')
    def message_count(self, obj):
        return obj.messages.count()

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
