"""
Finding the site at a street address. Files often say where a device is with an
address instead of a name. In NetBox only sites have a physical address,
locations do not, so an address in either column leads to a site.
"""
import re
import unicodedata
from difflib import SequenceMatcher
from functools import cached_property

from dcim.models import Site

from .values import MAX_SUGGESTIONS

#: Most sites compared with the addresses of a file.
MAX_SITES = 20000
#: How alike two addresses with the same numbers must be, from 0 to 1. "Oak Street" and "Elm Street" must not pass.
SIMILAR = 0.85
#: Short and long forms that count as the same word.
SHORT_FORMS = {'street': 'st', 'road': 'rd', 'avenue': 'ave', 'boulevard': 'blvd', 'drive': 'dr', 'lane': 'ln'}

SAME, ALMOST = 'same', 'almost'


def split(text):
    """The words and numbers of an address: "Oak Street 12B" is oak, st, 12, b."""
    text = unicodedata.normalize('NFKD', str(text).casefold())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r'\b[a-z]{1,2}-(?=\d{5}\b)', '', text)       # FI-00100
    text = re.sub(r'\b(\d{3}) (\d{2})\b(?!\d)', r'\1\2', text)  # 123 45
    return [SHORT_FORMS.get(part, part) for part in re.findall(r'\d+|[^\W\d_]+', text)]


def _is_postcode(part):
    return len(part) == 5 and part.isdecimal()


def _is_address(parts):
    """An address has a street and a number. "Room" or "12" alone say nothing."""
    return any(part.isdecimal() for part in parts) and any(len(part) > 2 and part.isalpha() for part in parts)


def looks_like_address(text):
    return _is_address(split(text))


def _numbers(parts):
    return [part for part in parts if part.isdecimal()]


def _is_house_part(part):
    """The B of "12 B", or the 14 of "12-14"."""
    return part.isdecimal() or len(part) == 1


def compare(one, other):
    """
    SAME, ALMOST or None for two split addresses. One of them may lack the
    postal code, the city or the country. ALMOST is a spelling difference, or a
    number that only one of them has, as in "Oak Street 12" and "Oak Street 12 B".
    """
    if not any(map(_is_postcode, one)) or not any(map(_is_postcode, other)):
        one, other = ([part for part in parts if not _is_postcode(part)] for parts in (one, other))
    short, long = sorted((one, other), key=len)
    if not _is_address(short):
        return None
    for start in range(len(long) - len(short) + 1):
        if long[start:start + len(short)] == short:
            before, after = long[:start], long[start + len(short):]
            is_other = _numbers(before + after) or after and _is_house_part(after[0])
            return ALMOST if is_other else SAME
    # "12 B" and "12" with a city after it: compare without the entrance.
    short, long = sorted(([part for part in parts if len(part) > 1 or part.isdecimal()] for parts in (one, other)),
                         key=len)
    start = long[:len(short)]
    if _numbers(start) == _numbers(short) and \
            SequenceMatcher(None, ''.join(short), ''.join(start)).ratio() >= SIMILAR:
        return ALMOST
    return None


class Places:
    """The sites that a user may see, by their physical address."""

    def __init__(self, user):
        self.user = user
        self._found = {}

    @cached_property
    def _by_number(self):
        """{number: [(site, address, its parts)]}. Two addresses without a common number never match."""
        found = {}
        sites = Site.objects.restrict(self.user, 'view').exclude(physical_address='')
        for name, address in sites.values_list('name', 'physical_address')[:MAX_SITES]:
            parts = split(address)
            shown = ', '.join(filter(None, map(str.strip, address.splitlines())))
            for number in set(_numbers(parts)):
                found.setdefault(number, []).append((name, shown, parts))
        return found

    def find(self, text):
        """
        ({site: address}, is_same) for an address. When a site has the same
        address, those that are only similar are left out.
        """
        if text not in self._found:
            self._found[text] = self._find(split(text))
        return self._found[text]

    def _find(self, parts):
        if not _is_address(parts):
            return {}, False
        found = {SAME: {}, ALMOST: {}}
        for number in set(_numbers(parts)):
            for name, address, others in self._by_number.get(number, ()):
                if result := compare(parts, others):
                    found[result][name] = address
        return (found[SAME], True) if found[SAME] else (found[ALMOST], False)

    def suggest(self, field, text, site=''):
        """
        Suggestions for an address in the column of a site or a location, as in
        Groups. `site` is the site that the row has already. It stays: at another
        address, the user has to decide which of the two is right.
        """
        found, is_same = self.find(text)
        if field.model is not Site and site:
            found = {name: address for name, address in found.items() if name == site}
        is_certain = is_same and len(found) == 1
        return [{
            'label': name if field.model is Site else f'{Site._meta.verbose_name.title()} {name}',
            'to': {field.name: name} if field.model is Site else {'site': name, field.name: ''},
            'address': address, 'is_certain': is_certain, 'is_same_address': is_same,
        } for name, address in sorted(found.items())[:MAX_SUGGESTIONS]]
