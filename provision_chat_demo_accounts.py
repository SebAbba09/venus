"""Interactively create two isolated chat-demo users in venus_m2_demo only.

Run from PowerShell:
  & 'D:\\Venus_M2\\Venus_project\\.venv\\Scripts\\python.exe' `
    'D:\\Venus_M2\\provision_chat_demo_accounts.py'

Passwords are entered with getpass, validated by Django, and never written to
this script or printed. Existing users and groups are never modified.
"""

from __future__ import annotations

import getpass
import os
import sys


PROJECT_ROOT = r"D:\Venus_M2\Venus_project"
EXPECTED_DATABASE = "venus_m2_demo"
EXPECTED_ROLE = "venus_m2_app"
STUDENT_GROUP = "Étudiant"


class SetupError(RuntimeError):
    pass


def read_password(label: str) -> str:
    first = getpass.getpass(label + " : ")
    second = getpass.getpass("Confirmer le mot de passe : ")
    if not first or first != second:
        raise SetupError("Mot de passe vide ou confirmations différentes.")
    return first


def main() -> int:
    names = (
        "DJANGO_DB_ENGINE", "DJANGO_DB_NAME", "DJANGO_DB_USER",
        "DJANGO_DB_PASSWORD", "DJANGO_DB_HOST", "DJANGO_DB_PORT",
        "DJANGO_SETTINGS_MODULE",
    )
    previous = {name: os.environ.get(name) for name in names}
    db_password = None
    try:
        if not os.path.isdir(PROJECT_ROOT):
            raise SetupError("Racine du projet introuvable.")
        db_password = getpass.getpass("Mot de passe PostgreSQL (n'est pas affiché) : ")
        if not db_password:
            raise SetupError("Le mot de passe PostgreSQL ne peut pas être vide.")
        os.environ.update({
            "DJANGO_DB_ENGINE": "postgresql",
            "DJANGO_DB_NAME": EXPECTED_DATABASE,
            "DJANGO_DB_USER": EXPECTED_ROLE,
            "DJANGO_DB_PASSWORD": db_password,
            "DJANGO_DB_HOST": "127.0.0.1",
            "DJANGO_DB_PORT": "5432",
            "DJANGO_SETTINGS_MODULE": "Venus_project.settings",
        })
        sys.path.insert(0, PROJECT_ROOT)
        os.chdir(PROJECT_ROOT)

        import django

        django.setup()

        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError
        from django.db import connection, transaction
        from django.db.migrations.executor import MigrationExecutor

        if connection.vendor != "postgresql":
            raise SetupError("Django n'est pas configuré sur PostgreSQL.")
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_user")
            database, role = cursor.fetchone()
        if database != EXPECTED_DATABASE or role != EXPECTED_ROLE:
            raise SetupError(
                f"Cible refusée (base={database!r}, rôle={role!r}); aucune écriture effectuée."
            )
        executor = MigrationExecutor(connection)
        if executor.migration_plan(executor.loader.graph.leaf_nodes()):
            raise SetupError("Des migrations sont en attente; aucun compte créé.")

        student_group = Group.objects.filter(name=STUDENT_GROUP).first()
        if student_group is None:
            raise SetupError("Le groupe Étudiant attendu est absent; aucun groupe ne sera créé.")

        User = get_user_model()
        student_name = input("Identifiant du nouveau compte Étudiant [venus_chat_student] : ").strip()
        student_name = student_name or "venus_chat_student"
        outsider_name = input("Identifiant du nouveau compte authentifié sans groupe [venus_chat_no_group] : ").strip()
        outsider_name = outsider_name or "venus_chat_no_group"
        if not student_name or not outsider_name or student_name == outsider_name:
            raise SetupError("Les deux identifiants doivent être distincts et non vides.")
        if User.objects.filter(username__in=(student_name, outsider_name)).exists():
            raise SetupError("Un identifiant existe déjà; aucun compte ne sera modifié.")

        student_password = read_password(f"Mot de passe de {student_name}")
        outsider_password = read_password(f"Mot de passe de {outsider_name}")
        student_candidate = User(username=student_name, is_active=True)
        outsider_candidate = User(username=outsider_name, is_active=True)
        try:
            validate_password(student_password, user=student_candidate)
            validate_password(outsider_password, user=outsider_candidate)
        except ValidationError as exc:
            raise SetupError("Mot de passe refusé par Django : " + "; ".join(exc.messages)) from exc

        print(f"Cible confirmée : {EXPECTED_DATABASE} / {EXPECTED_ROLE}.")
        print(f"Comptes à créer : {student_name} (groupe Étudiant), {outsider_name} (sans groupe).")
        answer = input("Saisir exactement 'CREER COMPTES CHAT DEMO' pour continuer : ").strip()
        if answer != "CREER COMPTES CHAT DEMO":
            raise SetupError("Annulé; aucune écriture effectuée.")

        with transaction.atomic():
            student = User.objects.create_user(
                username=student_name,
                password=student_password,
                is_active=True,
            )
            student.groups.add(student_group)
            outsider = User.objects.create_user(
                username=outsider_name,
                password=outsider_password,
                is_active=True,
            )
            if outsider.groups.exists():
                raise SetupError("Le nouveau compte de contrôle a reçu un groupe inattendu.")

        print("Comptes créés dans venus_m2_demo.")
        print(f"Étudiant authentifiable : {student.username}; groupe Étudiant confirmé.")
        print(f"Compte authentifiable sans groupe : {outsider.username}; aucun groupe confirmé.")
        print("Aucun compte existant n'a été modifié; aucun mot de passe n'a été affiché ou écrit dans un fichier.")
        return 0
    finally:
        db_password = None
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (SetupError, KeyboardInterrupt) as exc:
        print("\nARRÊT SÛR : " + (str(exc) if not isinstance(exc, KeyboardInterrupt) else "interrompu."), file=sys.stderr)
        raise SystemExit(2)
