from django import forms

from .models import ArticleReglement, DecisionAdministrative, EvenementScolaire

_DATE = forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')
_DATETIME = forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M')


class ArticleChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'Article {obj.numero} : {obj.titre}'


class DecisionForm(forms.ModelForm):
    article_reglement = ArticleChoiceField(
        queryset=ArticleReglement.objects.order_by('numero'),
        required=False,
        label='Article du règlement intérieur',
        empty_label='— Aucun article en particulier —',
    )

    class Meta:
        model = DecisionAdministrative
        fields = [
            'reference', 'titre', 'type_decision', 'objet', 'article_reglement',
            'date_decision', 'date_effet', 'date_fin_validite',
            'public_concerne', 'precision_public', 'niveau_acces',
        ]
        widgets = {
            'objet': forms.Textarea(attrs={'rows': 8}),
            'date_decision': _DATE,
            'date_effet': _DATE,
            'date_fin_validite': _DATE,
        }


class EvenementForm(forms.ModelForm):
    class Meta:
        model = EvenementScolaire
        fields = [
            'titre', 'type_evenement', 'description',
            'date_debut', 'date_fin', 'lieu', 'organisateur',
            'inscription_requise', 'date_limite_inscription', 'participation_financiere',
            'public_concerne', 'precision_public', 'niveau_acces',
            'decision', 'motif_changement',
        ]
        widgets = {
            'description': forms.Textarea(attrs={'rows': 6}),
            'date_debut': _DATETIME,
            'date_fin': _DATETIME,
            'date_limite_inscription': _DATETIME,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('date_debut', 'date_fin', 'date_limite_inscription'):
            self.fields[name].input_formats = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M']
        # Only decisions in force may frame an event.
        self.fields['decision'].queryset = DecisionAdministrative.objects.filter(
            statut=DecisionAdministrative.Statut.EN_VIGUEUR,
        )
        self.fields['decision'].required = False
        self.fields['motif_changement'].help_text = (
            'À renseigner en cas de report ou d’annulation.'
        )
