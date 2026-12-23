"""
Matching the columns of a file to NetBox fields.

Fixed rules only. A column's name is compared with field names, NetBox's
labels in all of its languages, and the words in words.py. When a name could
mean several fields, or nothing at all, the values of the column are compared
with what NetBox already has.
"""
import gettext
import re
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.utils import translation

from . import words
from .import_types import MAIN_TYPES, get_type
from .values import is_address, is_mac

MATCHED = 'matched'
REMEMBERED = 'remembered'
UNSURE = 'unsure'
IGNORED = 'ignored'

#: Fields whose existing values can explain a column with an unknown name.
VALUE_FIELDS = ('site', 'device_type', 'role', 'manufacturer', 'location', 'rack', 'platform', 'tenant', 'cluster')
#: Part of a column's values that must be known for that.
ENOUGH = 0.5


@lru_cache(maxsize=1)
def _catalogs():
    """Paths of NetBox's translation files, except English."""
    return tuple(sorted(
        path for path in Path(settings.BASE_DIR, 'translations').glob('*/LC_MESSAGES/django.mo')
        if path.parts[-3] != 'en'
    ))


@lru_cache(maxsize=256)
def translations_of(texts):
    """
    {English text: its translations} from all of NetBox's languages. The files
    are read once and not kept, because together they are large.
    """
    found = {text: set() for text in texts}
    for path in _catalogs():
        with path.open('rb') as file:
            catalog = gettext.GNUTranslations(file)
        for text in texts:
            translated = catalog.gettext(text)
            if translated != text:
                found[text].add(translated)
    return found


@lru_cache(maxsize=256)
def _english_labels(label):
    with translation.override('en'):
        return {name: str(field.form_field.label or '') if field.form_field else str(field.label)
                for name, field in get_type(label).fields.items()}


def _names(import_type):
    """{simplified column name: [fields it can mean]} from NetBox's fields and words.py."""
    names = {}

    def add(text, field):
        fields = names.setdefault(words.simplify(text), [])
        if field not in fields:
            fields.append(field)

    labels = _english_labels(import_type.label)
    # Exact names first: a column called "location" means Location before anything else.
    for name in import_type.fields:
        if name == 'id':
            continue  # see _are_ids()
        for text in (name, labels.get(name), str(import_type.fields[name].label)):
            if text:
                add(text, name)
                add(re.sub(r'\(.*\)$', '', text), name)  # Position (U)
    for name in import_type.fields:
        for text in words.FIELDS.get(name, ()):
            add(text, name)
    names.pop('', None)
    return names


def _translated_names(import_type):
    names = {}
    labels = _english_labels(import_type.label)
    translated = translations_of(tuple(sorted(set(filter(None, labels.values())))))
    for name, label in labels.items():
        for text in translated.get(label, ()):
            names.setdefault(words.simplify(text), []).append(name)
    names.pop('', None)
    return names


def known_part(field, samples, user):
    """How many of these values NetBox knows for this field, from 0 to 1."""
    if not samples:
        return 0
    if field.kind == 'address':
        return sum(is_address(value) for value in samples) / len(samples)
    if field.kind == 'mac':
        return sum(is_mac(value) for value in samples) / len(samples)
    if field.kind == 'choice':
        known = {words.simplify(text) for choice in field.choices for text in choice}
        known |= {words.simplify(word) for value, _label in field.choices for word in words.CHOICES.get(value, ())}
        return sum(words.simplify(value) in known for value in samples) / len(samples)
    if field.model is not None:
        queryset = field.model.objects.all()
        if hasattr(queryset, 'restrict'):
            queryset = queryset.restrict(user, 'view')
        known = {words.simplify(value) for value in queryset.values_list(field.lookup, flat=True)[:20000]}
        return sum(words.simplify(value) in known for value in samples) / len(samples)
    return 0


def suggest(import_type, headers, rows, user, saved=None):
    """
    A field for every column: [{'field': name or '', 'state': MATCHED, ...}].
    `rows` are some rows of cells. `saved` is a SavedMatch for the same columns.
    """
    result = [{'field': '', 'state': IGNORED} for _header in headers]
    names = _names(import_type)
    simple = [words.simplify(re.sub(r' \(\d+\)$', '', header)) for header in headers]
    # "Notes 2" is one more column for comments. Other fields can have one column only.
    for index, name in enumerate(simple):
        base = name.rstrip('0123456789')
        if name not in names and names.get(base) == ['comments']:
            simple[index] = base
    if saved is not None:
        for index, header in enumerate(headers):
            name = saved.columns.get(header, '')
            # The same columns can come from another list, so IDs are compared every time.
            if name in import_type.fields and (
                    name != 'id' or _are_ids(import_type, index, simple, names, rows)):
                result[index] = {'field': name, 'state': REMEMBERED}
        return result
    if any(name and name not in names for name in simple):
        # Read the other languages only when English and Finnish do not explain every column.
        for name, fields in _translated_names(import_type).items():
            names.setdefault(name, fields)

    samples = []
    for index in range(len(headers)):
        column = dict.fromkeys(row[index] for row in rows if row[index] and row[index].casefold() not in words.BLANKS)
        samples.append(list(column)[:50])

    used = {'id'}

    def take(index, name, state):
        result[index] = {'field': name, 'state': state}
        if name != 'comments':  # several columns can go there
            used.add(name)

    for index, name in enumerate(simple):
        if name in ('id', 'netboxid') and _are_ids(import_type, index, simple, names, rows):
            take(index, 'id', MATCHED)
            break
    # Columns with one possible meaning come first, so that they are not taken by a guess.
    for index, name in enumerate(simple):
        fields = names.get(name, ())
        if len(fields) == 1 and fields[0] not in used and not result[index]['field']:
            take(index, fields[0], MATCHED)
    for index, name in enumerate(simple):
        fields = [field for field in names.get(name, ()) if field not in used]
        if result[index]['field'] or not fields:
            continue
        scores = {field: known_part(import_type.fields[field], samples[index], user) for field in fields}
        best = max(fields, key=lambda field: scores[field])
        exact = fields[0] if words.simplify(fields[0]) == name else None
        if scores[best] >= ENOUGH:
            take(index, best, MATCHED if best == exact else UNSURE)
        else:
            take(index, exact or fields[0], UNSURE)
    # The name says nothing: do the values?
    for index, name in enumerate(simple):
        if result[index]['field'] or name in names or not samples[index]:
            continue
        candidates = [field for field in (*VALUE_FIELDS, 'status', 'mgmt_ip', 'mgmt_mac', 'address', 'mac_address')
                      if field in import_type.fields and field not in used]
        scores = {field: known_part(import_type.fields[field], samples[index], user) for field in candidates}
        best = max(candidates, key=lambda field: scores[field], default=None)
        if best and scores[best] >= ENOUGH:
            take(index, best, UNSURE)
    return result


def _are_ids(import_type, index, simple, names, rows):
    """
    True when a column has NetBox's own IDs, as in its exports. Other lists
    number their rows too, and a wrong match would change the wrong objects. So
    the ID and the name of most rows have to belong together.
    """
    rule = import_type.match_rule(None)
    if rule is None:
        return False
    key = rule.required[0]
    other = next((i for i, name in enumerate(simple) if key in names.get(name, ())[:1]), None)
    if other is None:
        return False
    wanted = {row[index]: row[other] for row in rows if row[index].isdecimal() and len(row[index]) < 19 and row[other]}
    if not wanted:
        return False
    found = import_type.model.objects.in_bulk([int(pk) for pk in wanted])
    same = sum(words.simplify(str(getattr(found.get(int(pk)), key, ''))) == words.simplify(text)
               for pk, text in wanted.items())
    return same / len(wanted) > ENOUGH


def guess_type(headers, allowed):
    """The type that explains the columns best, as a label from `allowed`."""
    simple = {words.simplify(header) for header in headers} - {''}
    best, best_score = None, 0
    for label in MAIN_TYPES:
        if label not in allowed:
            continue
        import_type = get_type(label)
        names = _names(import_type)
        fields = {field for name in simple for field in names.get(name, ())[:1]}
        required = {name for name, field in import_type.fields.items() if field.required and name != 'status'}
        # Known columns count for a type, and required fields that no column has count against it.
        missing = required - {field for name in simple for field in names.get(name, ())}
        score = len(fields) - len(missing)
        if score > best_score:
            best, best_score = label, score
    return best


def signature(headers):
    """The same for every file with the same column names, in any order."""
    return sorted(words.simplify(header) for header in headers)
