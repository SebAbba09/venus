# CODE MORT (14/12/2026) — démarrage Celery hérité, jamais importé (Celery non installé) ; conservé commenté.
# # celery.py
# from __future__ import absolute_import, unicode_literals
# import os
# from celery import Celery
#
# # Set the default Django settings module for the 'celery' program.
# os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Venus_project.settings')
#
# app = Celery('Venus_project')
#
# # Using a string here means the worker doesn't have to serialize
# # the configuration object to child processes.
# app.config_from_object('django.conf:settings', namespace='CELERY')
#
# # Load task modules from all registered Django app configs.
# app.autodiscover_tasks()
