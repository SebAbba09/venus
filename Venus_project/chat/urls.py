from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("", views.conversation_view, name="conversation"),
    path("c/<int:conversation_id>/", views.conversation_view, name="conversation-ouvrir"),
    path("c/<int:conversation_id>/supprimer/", views.supprimer_conversation_view, name="conversation-supprimer"),
    path("recherche/", views.recherche_view, name="recherche"),
    path("api/messages/", views.message_view, name="message"),
    path("api/messages/flux/", views.message_flux_view, name="message-flux"),
    path("api/messages/<int:message_id>/avis/", views.avis_view, name="avis"),
]
