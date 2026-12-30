"""
Reading single values: numbers, dates, addresses and yes or no, and finding
what a value was probably meant to be.
"""
import json
import re
from difflib import SequenceMatcher

import netaddr
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from ipam.validators import DNSValidator

from . import words

#: How alike two texts must be to suggest one for the other, from 0 to 1.
ALIKE = 0.72
#: Most suggestions for one value.
MAX_SUGGESTIONS = 3


class ValueProblem(Exception):
    """The value cannot be used. The message is for the user."""

    def __init__(self, message, kind='value'):
        self.kind = kind
        super().__init__(message)


def is_blank(text):
    return not text or text.strip().casefold() in words.BLANKS


#
# Numbers, dates, yes or no
#

def to_boolean(text):
    """'true' or 'false'. NetBox's form would read "No" as yes."""
    simple = text.strip().casefold()
    if simple in words.YES:
        return 'true'
    if simple in words.NO:
        return 'false'
    raise ValueProblem(_('"{value}" is not a valid yes or no value.').format(value=text))


def to_number(text, whole=False):
    """A number with a decimal point, from texts such as "1 200,5" or "U12"."""
    cleaned = re.sub(r'[\s\u00a0\u202f]', '', text)
    if ',' in cleaned and '.' in cleaned:
        # The last of the two separates the decimals.
        thousands = ',' if cleaned.rindex('.') > cleaned.rindex(',') else '.'
        cleaned = cleaned.replace(thousands, '')
    cleaned = cleaned.replace(',', '.')
    # Rack units are often written as U12 or 12U.
    cleaned = re.sub(r'^U(?=\d)|(?<=\d)U$', '', cleaned, flags=re.IGNORECASE)
    if whole and re.fullmatch(r'-?\d+\.0+', cleaned):
        cleaned = cleaned.split('.')[0]
    return cleaned


def to_date(text, order=None):
    """
    YYYY-MM-DD from the usual ways to write a date. `order` is 'dmy' or 'mdy'
    for dates that can be read both ways.
    """
    text = text.strip()
    if re.match(r'^\d{4}-\d{2}-\d{2}', text):
        return text
    match = re.match(r'^(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})\b(.*)$', text)
    if not match:
        return text  # the form decides
    first, second, third, rest = match.groups()
    if len(first) == 4:
        return f'{first}-{int(second):02}-{int(third):02}{rest}'
    if len(third) not in (2, 4):
        return text
    year = third if len(third) == 4 else f'20{third}'
    first, second = int(first), int(second)
    if '.' in text or first > 12:
        order = 'dmy'  # dates with periods always have the day first
    elif second > 12:
        order = 'mdy'
    elif first == second:
        order = 'dmy'
    if order is None:
        raise ValueProblem(_('The date "{value}" is ambiguous.').format(value=text), kind='date_order')
    day, month = (first, second) if order == 'dmy' else (second, first)
    return f'{year}-{month:02}-{day:02}{rest}'


def not_a_date(text):
    """The message for a text that is not a date."""
    return _('"{value}" is not a valid date.').format(value=text)


#
# Addresses
#

def is_address(text):
    try:
        return bool(split_addresses(text)[0])
    except ValueProblem:
        return False


def is_mac(text):
    try:
        to_mac(text)
        return True
    except ValueProblem:
        return False


def to_id(text):
    if not text.isdecimal() or len(text) > 18:
        raise ValueProblem(_('"{value}" is not a valid ID.').format(value=text))
    return text


def to_parts(text):
    """The list of parts that readers.py stored as text."""
    try:
        parts = json.loads(text)
    except ValueError:
        parts = None
    if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
        raise ValueProblem(_('The value must be a list of objects. Use a YAML or JSON file.'))
    return parts


def to_mac(text):
    """AA:BB:CC:DD:EE:FF from the usual ways to write a MAC address."""
    cleaned = re.sub(r'^\s*(mac\b[\s:]*|0x)', '', text, flags=re.IGNORECASE).strip()
    parts = re.split(r'[:.;,\-\s]+', cleaned)
    if len(parts) == 6:
        # Some systems leave out the first zero of a part: 2:1a:2b:0:1:ef.
        parts = [part.zfill(2) for part in parts]
    digits = ''.join(parts)
    if not re.fullmatch(r'[0-9A-Fa-f]{12}', digits):
        raise ValueProblem(_('"{value}" is not a valid MAC address.').format(value=text))
    return ':'.join(digits[i:i + 2] for i in range(0, 12, 2)).upper()


def likely_mac(text):
    """The MAC address that was probably meant when the letters O and I stand for 0 and 1, or None."""
    changed = text.upper().replace('O', '0').replace('I', '1').replace('L', '1')
    try:
        return to_mac(changed)
    except ValueProblem:
        return None


#: Longest DNS name NetBox accepts.
DNS_NAME_LENGTH = 255


def to_dns_name(text):
    """A DNS name as NetBox stores it: in lower case, and here also without the period at the end."""
    name = text.strip().lower().removesuffix('.')
    if is_address(name):
        raise ValueProblem(_('"{value}" is an IP address, not a DNS name.').format(value=text))
    try:
        DNSValidator(name)
    except ValidationError:
        name = ''
    if not name or len(name) > DNS_NAME_LENGTH:
        raise ValueProblem(_('"{value}" is not a valid DNS name.').format(value=text))
    return name


def is_dns_name(text):
    try:
        return bool(to_dns_name(text))
    except ValueProblem:
        return False


def is_full_dns_name(text):
    """True for a name with its domain, such as sw-1.example.com. A device can have the name "sw-1" as well."""
    return is_dns_name(text) and bool(re.search(r'\.[a-z][a-z0-9-]+\.?$', text.strip().lower()))


def likely_dns_name(text):
    """The DNS name in a web address such as https://sw-1.example.com:8443/login, or None."""
    name = re.sub(r'^[a-z]+://', '', text.strip().lower())
    name = re.sub(r'(:\d+)?(/.*)?$', '', name)
    return to_dns_name(name) if is_dns_name(name) else None


#: A MAC address inside a longer text.
_MAC = re.compile(
    r'(?<![0-9A-Z])(?:(?:[0-9A-F]{1,2}[:-]){5}[0-9A-F]{1,2}|(?:[0-9A-F]{4}[.:-]){2}[0-9A-F]{4}'
    r'|[0-9A-F]{6}-[0-9A-F]{6}|[0-9A-F]{12})(?![0-9A-Z])', re.IGNORECASE)


#: Fields that people write remarks in, such as "behind the reception desk". In other fields with an object, three
#: words are more often its name: a team, a site or an operating system.
PLACES = ('location', 'rack')


def split_remark(info, text):
    """
    (value, remark) for a cell with a remark in the wrong column, such as "ask
    reception" as an IP address. The value is blank when there is only a remark.
    None when the text is a real value, or a value with an error in it.
    """
    if info.kind == 'mac':
        match = _MAC.search(text)
        value = match.group() if match else ''
        rest = text.replace(value, ' ') if value else text
        # Words, not a MAC address with a wrong character.
        is_remark = value or len(re.findall(r'\d', text)) < 4 and not re.search(r'[0-9A-F]{2}[:-]', text, re.IGNORECASE)
    elif info.kind == 'address':
        parts = text.split()
        good = [part for part in parts if is_address(part.strip(',;()'))]
        value, rest = ' '.join(part.strip(',;()') for part in good), ' '.join(p for p in parts if p not in good)
        is_remark = not re.search(r'\d[.:/]\d', rest)
    elif info.kind in ('integer', 'decimal') or info.name in ('serial', 'asset_tag'):
        value, rest = '', text
        is_remark = not re.search(r'\d', text)
    elif info.kind == 'choice' or info.kind == 'object' and info.name in PLACES:
        value, rest = '', text
        is_remark = len(text.split()) >= 3 and not re.search(r'\d', text)
    else:
        return None
    rest = rest.strip(' ,;-()')
    return (value, rest) if is_remark and rest else None


def split_addresses(text):
    """
    ([addresses], is_dhcp) from a cell. An address is an IPAddress without a
    mask or an IPNetwork with one. The word DHCP can stand alone or beside one.
    """
    dhcp = bool(re.search(r'\bdhcp\b', text, re.IGNORECASE))
    text = re.sub(r'\(?\bdhcp\b\)?', ' ', text, flags=re.IGNORECASE)
    # "192.0.2.10 255.255.255.0" and "192.0.2.10 / 24" are one address each.
    text = re.sub(r'\s*/\s*', '/', text)
    text = re.sub(r'(\d+(?:\.\d+){3})\s+(255(?:\.\d+){3})\b', r'\1/\2', text)
    found = []
    for part in re.split(r'[\s,;]+', text.strip()):
        if not part:
            continue
        try:
            if '/' in part:
                found.append(netaddr.IPNetwork(part))
            else:
                # Four numbers, not the shortened forms such as "10.1".
                found.append(netaddr.IPAddress(part, flags=netaddr.INET_PTON))
        except (netaddr.AddrFormatError, ValueError):
            raise ValueProblem(_('"{value}" is not a valid IP address.').format(value=part)) from None
    return found, dhcp


#
# Suggestions
#

def alike(value, candidates):
    """
    The candidates that look most like the value, best first. A candidate that
    only differs in capitals, spaces or punctuation comes before all others.
    """
    simple = words.simplify(value)
    if not simple:
        return []
    scored = []
    matcher = SequenceMatcher(b=simple)
    for candidate in candidates:
        other = words.simplify(candidate)
        if not other:
            continue
        matcher.set_seq1(other)
        # The first two are cheap upper bounds, which skip most candidates.
        if other != simple and (matcher.real_quick_ratio() < ALIKE or matcher.quick_ratio() < ALIKE):
            continue
        score = 2 if other == simple else matcher.ratio()
        if score >= ALIKE:
            scored.append((-score, str(candidate)))
    if scored and min(scored)[0] == -2:
        scored = [item for item in scored if item[0] == -2]
    return [candidate for _score, candidate in sorted(scored)[:MAX_SUGGESTIONS]]


def exact_choice(field, value):
    """The choice this text names, ignoring capitals, or None."""
    folded = value.strip().casefold()
    for key, label in field.choices:
        if folded in (key.casefold(), label.casefold()):
            return key
    return None


def alike_choices(field, value):
    """[(choice, label)] that the text probably means."""
    from .columns import translations_of

    simple = words.simplify(value)
    labels = dict(field.choices)
    for key in labels:
        if simple in {words.simplify(word) for word in words.CHOICES.get(key, ())}:
            return [(key, labels[key])]
    by_label = {label: key for key, label in field.choices}
    if found := alike(value, by_label):
        return [(by_label[label], label) for label in found]
    translated = translations_of(tuple(sorted(by_label)))
    return [(by_label[label], label) for label, others in translated.items()
            if simple in {words.simplify(other) for other in others}][:MAX_SUGGESTIONS]
