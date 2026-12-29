"""
Matching the columns of a file to NetBox fields.

Fixed rules only. A column's name is compared with field names, NetBox's
labels in all of its languages, and the words in words.py. When a name could
mean several fields, or nothing at all, the values of the column are compared
with what NetBox already has. Values that clearly belong to another field than
the name says are reported, because people put columns in the wrong place.
"""
import gettext
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _

from . import words
from .import_types import LIFECYCLE, LIFECYCLE_DATES, LIFECYCLE_PREFIX, MAIN_TYPES, get_type
from .places import Places, looks_like_address
from .values import is_address, is_dns_name, is_full_dns_name, is_mac

MATCHED = 'matched'
REMEMBERED = 'remembered'
UNSURE = 'unsure'
IGNORED = 'ignored'
#: No field fits, so the values are kept in Comments.
TO_COMMENTS = 'comments'

#: Fields whose existing values can explain a column with an unknown name.
VALUE_FIELDS = ('site', 'device_type', 'role', 'manufacturer', 'location', 'rack', 'platform', 'tenant', 'cluster')
#: Part of a column's values that must be known for that.
ENOUGH = 0.5
#: Fields whose values can be told by their form alone.
FORM_FIELDS = ('mgmt_ip', 'mgmt_mac', 'address', 'mac_address')
#: The name of a column is doubted when at least CLEAR of its values fit another field and at most FEW fit its own.
CLEAR, FEW = 0.8, 0.2
#: Fields for any text. A role or site in them is no reason for doubt.
FREE_TEXT = ('description', 'comments')
#: Only virtual machines have these. Without them, a list of hosts is taken for devices, which are far more common.
VM_FIELDS = {'cluster', 'vcpus', 'memory', 'disk'}
#: How much a misspelled column name must look like the right one, from 0 to 1.
SPELLING = 0.8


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
    if 'name' in import_type.fields:
        # In a list of racks, the column "Rack" has their names. A column "VLAN" has numbers.
        with translation.override('en'):
            own = str(import_type.model._meta.verbose_name)
        add(f'{own} name', 'name')
        if 'vid' not in import_type.fields:
            for text in (own, import_type.singular, *words.FIELDS.get(import_type.model._meta.model_name, ())):
                add(str(text), 'name')
    for name in import_type.fields:
        for text in words.FIELDS.get(name.removeprefix(LIFECYCLE_PREFIX), ()):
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
    if field.kind == 'dns':
        return sum(is_dns_name(value) for value in samples) / len(samples)
    if field.kind == 'choice':
        known = {words.simplify(text) for choice in field.choices for text in choice}
        known |= {words.simplify(word) for value, _label in field.choices for word in words.CHOICES.get(value, ())}
        return sum(words.simplify(value) in known for value in samples) / len(samples)
    if field.model is not None:
        queryset = field.model.objects.all()
        if hasattr(queryset, 'restrict'):
            queryset = queryset.restrict(user, 'view')
        known = {words.simplify(value) for value in queryset.values_list(field.lookup, flat=True)[:20000]}
        unknown = [value for value in samples if words.simplify(value) not in known]
        if field.name == 'site' and any(map(looks_like_address, unknown)):
            places = Places(user)
            unknown = [value for value in unknown if not places.find(value)[1]]
        return 1 - len(unknown) / len(samples)
    return 0


def suggest(import_type, headers, rows, user, saved=None):
    """
    A field for every column: [{'field': name or '', 'state': MATCHED, ...}].
    `rows` are some rows of cells. `saved` is a SavedMatch for the same columns.
    """
    result = [{'field': '', 'state': IGNORED, 'note': ''} for _header in headers]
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
                result[index].update(field=name, state=REMEMBERED)
        return _without_outdated(import_type, result, headers, rows, user)
    if any(name and name not in names for name in simple):
        # Read the other languages only when English and Finnish do not explain every column.
        for name, fields in _translated_names(import_type).items():
            names.setdefault(name, fields)

    samples = _samples(headers, rows)
    unclear = {words.simplify(word) for word in words.UNCLEAR}
    used = {'id'}

    def take(index, name, state):
        result[index].update(field=name, state=state)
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
            take(index, fields[0], UNSURE if name in unclear else MATCHED)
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
    _find_dns_names(import_type, result, simple, names, samples, user)
    _doubt_names(import_type, result, samples, user)
    used = {match['field'] for match in result} - {'comments'} | {'id'}
    # The name says nothing: do the values?
    for index, name in enumerate(simple):
        if result[index]['field'] or name in names or not samples[index]:
            continue
        candidates = [field for field in (*VALUE_FIELDS, 'status', *FORM_FIELDS)
                      if field in import_type.fields and field not in used]
        scores = {field: known_part(import_type.fields[field], samples[index], user) for field in candidates}
        best = max(candidates, key=lambda field: scores[field], default=None)
        if best and scores[best] >= ENOUGH:
            take(index, best, UNSURE)
    # Neither do the values: is the name misspelled?
    for index, name in enumerate(simple):
        if result[index]['field'] or name in names or not samples[index]:
            continue
        field = _misspelled(name, {text: fields[0] for text, fields in names.items() if fields[0] not in used})
        has_form = field in (*FORM_FIELDS, 'mgmt_dns')
        if field and not (has_form and not known_part(import_type.fields[field], samples[index], user)):
            take(index, field, UNSURE)
    # What fits no field is not lost.
    if 'comments' in import_type.fields:
        for index, match in enumerate(result):
            if not match['field'] and samples[index] and not _is_row_number(index, rows):
                take(index, 'comments', TO_COMMENTS)
    return result


def _is_row_number(index, rows):
    """True for a column that only counts the rows: 1, 2, 3."""
    cells = [row[index] for row in rows if row[index]]
    return len(cells) > 1 and cells[0] in ('0', '1') and \
        cells == [str(number) for number in range(int(cells[0]), int(cells[0]) + len(cells))]


def is_for_comments(header):
    """True for a column that is called Comments, Notes or similar."""
    return words.simplify(header) in {words.simplify(word) for word in ('comments', *words.FIELDS['comments'])}


def state_of(header, name):
    """The state of a column that the user has matched."""
    if name == 'comments' and not is_for_comments(header):
        return TO_COMMENTS
    return MATCHED if name else IGNORED


def _samples(headers, rows):
    """Up to 50 different values of each column."""
    samples = []
    for index in range(len(headers)):
        column = dict.fromkeys(row[index] for row in rows if row[index] and row[index].casefold() not in words.BLANKS)
        samples.append(list(column)[:50])
    return samples


def _find_dns_names(import_type, result, simple, names, samples, user):
    """
    "Hostname" usually means the name of a device. When the file has two such
    columns, the one with full names, such as sw-1.example.com, has DNS names.
    """
    if 'mgmt_dns' not in import_type.fields or any(match['field'] == 'mgmt_dns' for match in result):
        return
    columns = [index for index, name in enumerate(simple) if 'name' in names.get(name, ()) and samples[index]]
    holder = next((index for index in columns if result[index]['field'] == 'name'), None)
    # For a virtual machine, "Hostname" can also be the device that it runs on.
    others = [index for index in columns if not result[index]['field'] or result[index]['field'] == 'device'
              and not known_part(import_type.fields['device'], samples[index], user)]
    if holder is None or not others:
        return
    full = {index for index in columns
            if sum(map(is_full_dns_name, samples[index])) / len(samples[index]) >= CLEAR}
    short = next((index for index in others if index not in full), None)
    if holder in full and short is not None and simple[holder] != 'name':
        result[short].update(field='name', state=MATCHED)
        result[holder].update(field='mgmt_dns', state=UNSURE)
    elif found := [index for index in others if index in full]:
        result[found[0]].update(field='mgmt_dns', state=UNSURE)


def _is_impossible(field, samples, user):
    """True if a field for addresses would get values, but not a single address."""
    return bool(samples) and field.name in FORM_FIELDS and not known_part(field, samples, user) and \
        not any('dhcp' in value.casefold() for value in samples)


def _without_outdated(import_type, result, headers, rows, user):
    """
    Remembered matches, except those that cannot be right for this file. The
    last file may have had two columns in each other's place.
    """
    samples = _samples(headers, rows)
    wrong = [index for index, match in enumerate(result) if match['field'] in import_type.fields
             and _is_impossible(import_type.fields[match['field']], samples[index], user)]
    if wrong:
        new = suggest(import_type, headers, rows, user)
        fields = {new[index]['field'] for index in wrong} - {'', 'comments'}
        for index, match in enumerate(result):
            if index in wrong or match['field'] in fields:
                result[index] = new[index]
    return result


def _misspelled(name, names):
    """The field whose name is almost this one, or None. Letters in another order, as in "Nmae", count too."""
    best, best_score = None, SPELLING
    for text, field in names.items():
        if min(len(name), len(text)) < 4:
            continue  # too short to tell
        score = 1 if sorted(name) == sorted(text) else SequenceMatcher(None, name, text).ratio()
        if score > best_score:
            best, best_score = field, score
    return best


def _doubt_names(import_type, result, samples, user):
    """
    Compare the values with the fields that the column names led to. A column
    called "Serial" with MAC addresses goes to the MAC address, and if there is
    a column "MAC" with serial numbers, the two change places. Every such
    column gets a note, and the user decides.
    """
    fields = import_type.fields

    def fits(index, name):
        return known_part(fields[name], samples[index], user)

    def better_field(index, own):
        others = [name for name in FORM_FIELDS if name in fields]
        # Numbers can be names of racks as well as positions, so they prove nothing.
        if own not in FREE_TEXT and not all(value.isdecimal() for value in samples[index]):
            others += [name for name in (*VALUE_FIELDS, 'status') if name in fields]
        scores = {name: fits(index, name) for name in others if name != own}
        best = max(scores, key=scores.get, default=None)
        return best if best and scores[best] >= CLEAR else None

    done = set()

    def doubt(index, own, field, better=None):
        text = _('The column name suggests {field}, but the values match {better}.') if better else \
            _('The column name suggests {field}, but the values do not match.')
        result[index].update(field=field, state=UNSURE, note=text.format(
            field=fields[own].label, better=fields[better].label if better else ''))
        done.add(index)

    named = {index: match['field'] for index, match in enumerate(result)
             if match['field'] not in ('', 'id') and samples[index]}
    doubtful = {index: own for index, own in named.items() if fits(index, own) <= FEW}
    for index, own in doubtful.items():
        if index in done or not (better := better_field(index, own)):
            continue
        holder = next((other for other, name in named.items() if name == better), None)
        if holder is None:
            doubt(index, own, better, better)
        elif holder in doubtful and holder not in done:
            doubt(index, own, better, better)
            doubt(holder, better, own, better_field(holder, better))
        elif own == 'mgmt_dns' and 'comments' in fields:
            doubt(index, own, 'comments', better)  # the addresses of DNS servers
        else:
            doubt(index, own, own, better)  # another column has the right values for it
    for index, own in doubtful.items():
        if index not in done and _is_impossible(fields[own], samples[index], user):
            doubt(index, own, own)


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
    best, best_score = None, -len(simple)
    for label in MAIN_TYPES:
        if label not in allowed:
            continue
        import_type = get_type(label)
        names = _names(import_type)
        fields = {field for name in simple for field in names.get(name, ())[:1]}
        required = {name for name, field in import_type.fields.items() if field.required and name != 'status'}
        # Known columns count for a type. Required fields without a column and columns without a field count against it.
        missing = required - {field for name in simple for field in names.get(name, ())}
        score = len(fields) - len(missing) - sum(name not in names for name in simple)
        if score > best_score:
            best, best_score = label, score
    if LIFECYCLE in allowed and 'dcim.device' in allowed:
        # Models with their dates, and no names of devices.
        names = _names(get_type('dcim.device'))
        fields = {field.removeprefix(LIFECYCLE_PREFIX) for name in simple for field in names.get(name, ())}
        if fields & set(LIFECYCLE_DATES) and 'device_type' in fields and not fields & {'name', 'serial', 'asset_tag'}:
            return LIFECYCLE
    if best == 'virtualization.virtualmachine' and 'dcim.device' in allowed:
        vm_names = {words.simplify(word) for word in words.FIELDS['virtual_machine']}
        names = _names(get_type(best))
        if not simple & vm_names and not any(VM_FIELDS & set(names.get(name, ())) for name in simple):
            return 'dcim.device'
    return best


def signature(headers):
    """The same for every file with the same column names, in any order."""
    return sorted(words.simplify(header) for header in headers)
