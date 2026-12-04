"""Deterministic extraction of explicitly requested items from structured lists.

Used before generation when a question explicitly asks for a category of items
(e.g. "quelles filières de licence ...") and a retrieved passage contains a
block of short lines starting with that category term. Items are returned
verbatim, never generated; when the target block is ambiguous the function
returns None and the normal grounded generation path is used.
No embedding similarity threshold is involved.
"""
import re
import unicodedata

_MAX_ITEM_WORDS = 15
_QUESTION_OPENING = re.compile(
    r"^\s*(?:quel(?:le)?s?|lesquel(?:le)?s|liste[rz]?|[ée]num[ée]re[rz]?|cite[rz]?)\b",
    re.IGNORECASE,
)
_TOKEN = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][0-9A-Za-zÀ-ÖØ-öø-ÿ]+)*")
_STOPWORDS = {
    "a", "au", "aux", "avec", "ce", "ces", "cet", "cette", "d", "dans", "de", "des", "du", "en", "est", "et",
    "il", "ils", "l", "la", "le", "les", "leur", "leurs", "notre", "nos", "ou", "par", "pour", "qu", "que",
    "qui", "sa", "se", "ses", "son", "sont", "sur", "un", "une", "votre", "vos", "y", "quel", "quelle",
    "quels", "quelles", "liste", "lister", "cite", "citer",
}


def _fold(word):
    word = unicodedata.normalize("NFKD", word.lower())
    word = "".join(ch for ch in word if not unicodedata.combining(ch))
    word = word.replace("’", "'").split("'")[-1]
    if len(word) > 3 and word.endswith(("s", "x")):
        word = word[:-1]
    return word


def _content_words(text):
    return {_fold(t) for t in _TOKEN.findall(text)} - {_fold(s) for s in _STOPWORDS}


def find_item_blocks(text):
    """Return (blocks, category_keys) for a passage.

    A category key is the folded first word of at least two short lines that
    start with a capital letter. A block is a maximal run of such item lines;
    its context is the line that immediately introduces it.
    """
    lines = [line.strip() for line in (text or "").split("\n") if line.strip()]
    counts = {}
    for line in lines:
        words = line.split()
        if len(words) <= _MAX_ITEM_WORDS and words[0][:1].isupper():
            key = _fold(words[0])
            if key and key not in _STOPWORDS:
                counts[key] = counts.get(key, 0) + 1
    keys = {k for k, c in counts.items() if c >= 2}
    blocks, context, current = [], [], None
    for line in lines:
        words = line.split()
        is_item = len(words) <= _MAX_ITEM_WORDS and words[0][:1].isupper() and _fold(words[0]) in keys
        if is_item:
            if current is None:
                # Only the immediate introduction (last non-item line) scopes the
                # block; document headers/metadata must not make a block look
                # specific to a question.
                current = {"context": context[-1] if context else "", "items": []}
                context = []
            current["items"].append((_fold(words[0]), line))
        else:
            if current is not None:
                blocks.append(current)
                current = None
            context.append(line)
    if current is not None:
        blocks.append(current)
    return blocks, keys


def requested_category(question, category_keys):
    """Category explicitly requested as a common noun, or None."""
    if not _QUESTION_OPENING.match(question or ""):
        return None
    tokens = _TOKEN.findall(question)
    found = set()
    for index, token in enumerate(tokens):
        key = _fold(token)
        if key not in category_keys:
            continue
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if following[:1].isupper():
            continue  # "Master Génie Logiciel ..." designates one specific item
        found.add(key)
    return found.pop() if len(found) == 1 else None


def structured_list_answer(question, results):
    """Return a verbatim list answer, or None when extraction is not reliable."""
    parsed = [(result, *find_item_blocks(result.chunk.content)) for result in results]
    all_keys = set().union(*(keys for _, _, keys in parsed)) if parsed else set()
    category = requested_category(question, all_keys)
    if category is None:
        return None
    candidates = []
    for result, blocks, _keys in parsed:
        for block in blocks:
            items = [line for key, line in block["items"] if key == category]
            if items:
                candidates.append((result, block, items))
    if not candidates:
        return None
    if len(candidates) > 1:
        contexts = [_content_words(block["context"]) for _, block, _ in candidates]
        shared_by_all = set.intersection(*contexts)
        question_words = _content_words(question) - {category} - shared_by_all
        scores = [len(question_words & words) for words in contexts]
        best = max(scores)
        if best == 0 or scores.count(best) != 1:
            return None  # ambiguous: keep the prudent generation path
        candidates = [candidates[scores.index(best)]]
    result, block, items = candidates[0]
    title = result.chunk.document_version.document.title
    label = items[0].split()[0]
    text = (
        f"D'après le document « {title} » (passage {result.chunk.pk}), "
        f"les éléments « {label} » demandés sont :\n"
        + "\n".join(f"- {item}" for item in items)
    )
    return {"text": text, "items": items, "category": category, "result": result,
            "context": block["context"][:300]}
