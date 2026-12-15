from django.urls import path

from . import views

app_name = 'knowledge'

urlpatterns = [
    # Management interface — document administrator only
    path('', views.document_list, name='document-list'),
    path('televerser/', views.televerser, name='televerser'),
    path('validation/', views.validation, name='validation'),
    path('validation/<int:televersement_id>/', views.valider, name='valider'),
    path('documents/create/', views.document_create, name='document-create'),
    path('documents/<int:document_id>/upload/', views.document_upload, name='document-upload'),
    path('documents/<int:document_id>/publish/', views.document_publish, name='document-publish'),
    path('documents/<int:document_id>/deactivate/', views.document_deactivate, name='document-deactivate'),
    path('documents/<int:document_id>/archive/', views.document_archive, name='document-archive'),

    # Secure download — ACL-controlled
    path('documents/<int:document_id>/download/', views.document_download, name='document-download'),
    path('documents/<int:document_id>/apercu/', views.document_apercu, name='document-apercu'),
    path('documents/<int:document_id>/apercu/<int:page>.png', views.document_apercu_page, name='document-apercu-page'),

    # JSON metadata endpoint — ACL-controlled (preserved from v1)
    path('documents/<int:document_id>/', views.document_detail, name='document-detail'),
]
