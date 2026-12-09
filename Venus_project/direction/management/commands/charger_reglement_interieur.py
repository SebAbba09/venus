from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from direction.reglement import ReglementError, charger, trouver_fichier


class Command(BaseCommand):
    help = (
        'Charge une fois pour toutes le règlement intérieur depuis son dossier '
        '(un seul fichier .docx). Le règlement chargé n’est plus modifiable.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dossier', required=True,
            help='Dossier « 01_Reglement_interieur » du corpus ESTM.',
        )

    def handle(self, *args, **options):
        try:
            chemin = trouver_fichier(options['dossier'])
            resultat = charger(chemin)
        except (ReglementError, ValidationError, OSError) as exc:
            raise CommandError(str(exc)) from exc

        reglement = resultat.reglement
        if not resultat.cree:
            self.stdout.write(f'Règlement déjà chargé (fichier identique) : {reglement}.')
            return
        self.stdout.write(self.style.SUCCESS(f'Règlement chargé : {reglement}.'))
        self.stdout.write(f'Articles : {reglement.articles.count()} ; document : {reglement.document_id}.')
        self.stdout.write(
            'Étape suivante : manage.py indexer_direction pour que l’assistant le retrouve.'
        )
