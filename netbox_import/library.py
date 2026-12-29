"""
The NetBox device type library, packed into the plugin.

It comes with the plugin, so that it also works on servers without internet
access and nothing about a file leaves NetBox. scripts/build_library.py makes
the file from a copy of the library.
"""
import json
import re
import zipfile
from functools import cached_property, lru_cache
from pathlib import Path
from typing import NamedTuple

from django.utils.text import slugify

from . import values, words

PATH = Path(__file__).parent / 'device_type_library.zip'
#: Most results shown for a search.
MAX_RESULTS = 20
#: Without a manufacturer, a shorter name says too little to match it.
MIN_LENGTH = 5


class Entry(NamedTuple):
    """One device type of the library."""
    slug: str
    manufacturer: str
    model: str
    part_number: str
    u_height: str
    interfaces: int
    #: Where its definition is in the packed file.
    file: str

    def __str__(self):
        return f'{self.manufacturer} {self.model}'


def same_maker(one, other):
    """True for "Cisco" and "Cisco Systems, Inc.": one name starts with all words of the other."""
    first, second = (re.findall(r'\w+', name.casefold()) for name in (one, other))
    length = min(len(first), len(second))
    return length > 0 and first[:length] == second[:length] or words.simplify(one) == words.simplify(other)


class Library:
    def __init__(self):
        with zipfile.ZipFile(PATH) as archive:
            index = json.loads(archive.read('index.json'))
        self.date = index['date']
        self.entries = [Entry(*line) for line in index['types']]

    @cached_property
    def by_slug(self):
        return {entry.slug: entry for entry in self.entries}

    @cached_property
    def by_name(self):
        """{simplified name: entries}. Lists use the model, the part number, or either with the manufacturer."""
        found = {}
        for entry in self.entries:
            names = {name for name in (entry.model, entry.part_number) if name}
            names |= {f'{entry.manufacturer} {name}' for name in names}
            for name in {words.model_key(name) for name in names}:
                found.setdefault(name, []).append(entry)
        return found

    @cached_property
    def texts(self):
        """What a search looks through, in the order of the entries."""
        return [words.model_key(f'{entry.manufacturer} {entry.model} {entry.part_number}') for entry in self.entries]

    def definition(self, slug):
        """The definition as NetBox's import form reads it, or None when the library does not have it."""
        entry = self.by_slug.get(slug)
        if entry is None:
            return None
        with zipfile.ZipFile(PATH) as archive:
            return json.loads(archive.read(entry.file))[slug]

    def match(self, name, maker=''):
        """The one device type that this name stands for, or None when there is none or more than one."""
        key = words.model_key(name)
        if not maker and len(key) < MIN_LENGTH:
            return None
        found = [entry for entry in self.by_name.get(key, ()) if not maker or same_maker(maker, entry.manufacturer)]
        if not found:
            found = self._with_other_maker_name(name, maker)
        if len(found) > 1:
            # The model says more than a part number that several models share.
            found = [entry for entry in found if words.model_key(entry.model) == key]
        return found[0] if len(found) == 1 else None

    def _with_other_maker_name(self, name, maker):
        """
        Entries for a name that starts with the manufacturer as the library
        does not write it, such as "Cisco Systems C9300-24T". What is left
        must have letters and numbers: "9300" alone could be any model.
        """
        parts = name.split()
        for index in range(1, len(parts)):
            own_maker, model = ' '.join(parts[:index]), words.model_key(' '.join(parts[index:]))
            if len(model) < MIN_LENGTH or not re.search(r'\d', model) or not re.search(r'[a-z]', model):
                continue
            if found := [entry for entry in self.by_name.get(model, ()) if same_maker(own_maker, entry.manufacturer)
                         and (not maker or same_maker(maker, entry.manufacturer))]:
                return found
        return []

    def search(self, text, maker=''):
        """
        (entries, number found, whether they are only similar) for a search.
        Every word must be in the name. Those of `maker` come first.
        """
        wanted = [key for key in map(words.model_key, text.split()) if key]
        if not wanted:
            return [], 0, False
        found, is_similar = self._with_words(wanted), False
        if not found:
            # Words such as "server" are often not in the name. Those with a number say which model it is.
            numbers = [word for word in wanted if re.search(r'\d', word)]
            found, is_similar = self._with_words(numbers) if numbers else [], True
        if not found:
            return self._similar(text, maker), 0, True
        whole = ''.join(wanted)

        def order(entry):
            model = words.model_key(entry.model)
            return (bool(maker) and not same_maker(maker, entry.manufacturer), not model.startswith(whole),
                    len(model), entry.manufacturer, entry.model)

        return sorted(found, key=order)[:MAX_RESULTS], len(found), is_similar

    def _with_words(self, wanted):
        return [entry for entry, known in zip(self.entries, self.texts) if all(word in known for word in wanted)]

    def _similar(self, text, maker):
        """Models with a similar name. Only those of the manufacturer, if it is known."""
        own = [entry for entry in self.entries if maker and same_maker(maker, entry.manufacturer)]
        names = {}
        for entry in own or self.entries:
            names.setdefault(entry.model, entry)
        return [names[name] for name in values.alike(text, names)]


@lru_cache(maxsize=1)
def get_library():
    """Read when it is first needed, and kept as long as NetBox runs."""
    return Library()


def maker_name(entry, maker, user, text=''):
    """
    The name of the manufacturer in NetBox, which may differ from the one in
    the library. `text` is the device type in the file, which can start with it.
    """
    from dcim.models import Manufacturer

    known = dict(Manufacturer.objects.restrict(user, 'view').values_list('name', 'slug'))
    if maker in known and same_maker(maker, entry.manufacturer):
        return maker
    wanted = words.simplify(entry.manufacturer)
    for name, slug in known.items():
        if words.simplify(name) == wanted or slug == slugify(entry.manufacturer):
            return name
    for name in sorted(known, key=len, reverse=True):
        if text.casefold().startswith(f'{name.casefold()} ') and same_maker(name, entry.manufacturer):
            return name
    return entry.manufacturer
