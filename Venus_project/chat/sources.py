"""Where each source of an answer can be read (15/12/2026).

A passage of the règlement intérieur leads to its article on the reading page
(/informations/reglement/#article-N); any other document leads to its preview.
Retrieval only returns passages the user may read, and both pages check the
access again.  Older saved answers are enriched when they are shown.
"""
from django.apps import apps
from django.urls import reverse


def enrichir_sources(sources):
    """Add `url` (and `article`, `article_titre` for the règlement) to each source."""
    sources = [s for s in (sources or []) if isinstance(s, dict)]
    a_completer = [s.get('chunk_id') for s in sources if s.get('chunk_id') and not s.get('url')]
    articles = {}
    if a_completer:
        ArticleReglement = apps.get_model('direction', 'ArticleReglement')
        articles = {
            chunk_id: (numero, titre)
            for chunk_id, numero, titre in ArticleReglement.objects
            .filter(chunk_id__in=a_completer).values_list('chunk_id', 'numero', 'titre')
        }
    for source in sources:
        if source.get('url'):
            continue
        article = articles.get(source.get('chunk_id'))
        if article:
            source['article'], source['article_titre'] = article
            source['url'] = f"{reverse('direction:reglement')}#article-{article[0]}"
        elif isinstance(source.get('document_id'), int) and source['document_id'] > 0:
            source['url'] = reverse('knowledge:document-apercu', args=[source['document_id']])
    return sources


def grouper_sources(sources):
    """One entry per document, articles in reading order, for the page."""
    groupes = {}
    for source in enrichir_sources(sources):
        groupe = groupes.setdefault(source.get('document_id'), {
            'titre': source.get('title', ''), 'url': source.get('url', ''),
            'articles': [], 'passages': 0,
        })
        groupe['passages'] += 1
        if source.get('article') and all(a['numero'] != source['article'] for a in groupe['articles']):
            groupe['articles'].append({'numero': source['article'], 'titre': source.get('article_titre', ''),
                                       'url': source['url']})
    for groupe in groupes.values():
        groupe['articles'].sort(key=lambda a: a['numero'])
        if groupe['articles']:
            groupe['url'] = groupe['articles'][0]['url']
    return list(groupes.values())
