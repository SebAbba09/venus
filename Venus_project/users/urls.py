from django.urls import path

from . import membres, views

app_name = "users"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("verification/", views.verification_view, name="verification"),
    path("logout/", views.logout_view, name="logout"),
    path("inscription/", views.inscription_view, name="inscription"),
    path("roles/", membres.roles_view, name="roles"),
    path("membres/", membres.membres_view, name="membres"),
    path("membres/<int:user_id>/role/", membres.changer_role_view, name="membre-role"),
    path("membres/<int:user_id>/desactiver/", membres.desactiver_view, name="membre-desactiver"),
]
