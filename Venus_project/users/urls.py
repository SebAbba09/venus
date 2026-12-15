from django.urls import path

from . import membres, mot_de_passe, views

app_name = "users"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("verification/", views.verification_view, name="verification"),
    path("logout/", views.logout_view, name="logout"),
    path("inscription/", views.inscription_view, name="inscription"),
    path("mot-de-passe/oublie/", mot_de_passe.OubliView.as_view(), name="mdp-oublie"),
    path("mot-de-passe/envoye/", mot_de_passe.EnvoyeView.as_view(), name="mdp-envoye"),
    path("mot-de-passe/nouveau/<uidb64>/<token>/", mot_de_passe.NouveauView.as_view(), name="mdp-nouveau"),
    path("mot-de-passe/modifie/", mot_de_passe.ModifieView.as_view(), name="mdp-modifie"),
    path("roles/", membres.roles_view, name="roles"),
    path("membres/", membres.membres_view, name="membres"),
    path("membres/<int:user_id>/role/", membres.changer_role_view, name="membre-role"),
    path("membres/<int:user_id>/desactiver/", membres.desactiver_view, name="membre-desactiver"),
]
