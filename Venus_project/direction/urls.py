from django.urls import path

from . import views

app_name = 'direction'

urlpatterns = [
    # Consultation (students, teachers, staff)
    path('', views.informations, name='informations'),
    path('reglement/', views.reglement, name='reglement'),

    # Direction des études
    path('decisions/', views.decision_liste, name='decision-liste'),
    path('decisions/nouvelle/', views.decision_creer, name='decision-creer'),
    path('decisions/<int:pk>/modifier/', views.decision_modifier, name='decision-modifier'),
    path('decisions/<int:pk>/publier/', views.decision_publier, name='decision-publier'),
    path('decisions/<int:pk>/abroger/', views.decision_abroger, name='decision-abroger'),

    # Communication
    path('evenements/', views.evenement_liste, name='evenement-liste'),
    path('evenements/nouveau/', views.evenement_creer, name='evenement-creer'),
    path('evenements/<int:pk>/modifier/', views.evenement_modifier, name='evenement-modifier'),
    path('evenements/<int:pk>/publier/', views.evenement_publier, name='evenement-publier'),
    path('evenements/<int:pk>/reporter/', views.evenement_reporter, name='evenement-reporter'),
    path('evenements/<int:pk>/annuler/', views.evenement_annuler, name='evenement-annuler'),
]
