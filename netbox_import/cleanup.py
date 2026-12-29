"""
Cleaning up names, serial numbers and similar values while a file is read.

The user selects this for each column in step 2. It changes the cells of the
file only: a value that somebody typed in Edit Row is used as it is.
"""
from django import forms
from django.utils.translation import gettext as _

from dcim.models import Device
from virtualization.models import VirtualMachine

from . import values

CASES = {'upper': str.upper, 'lower': str.lower}
#: Texts for people to read, and texts for which NetBox has its own rules.
NOT_CLEANED = ('description', 'comments', 'dns_name')
#: Objects that are often listed with their DNS name.
HOSTS = (Device, VirtualMachine)


def has_domain_option(import_type, name):
    """True for the name of a device or virtual machine, also in a list of its interfaces."""
    return name == 'name' and import_type.model in HOSTS or import_type.fields[name].model in HOSTS


def has_case_option(import_type, name):
    """True for short texts, such as names, serial numbers and custom fields."""
    form_field = import_type.fields[name].form_field
    # Subclasses are for slugs, colors, web addresses and other texts with a form of their own.
    is_short_text = type(form_field) is forms.CharField and not isinstance(form_field.widget, forms.Textarea)
    return is_short_text and name not in NOT_CLEANED or has_domain_option(import_type, name)


def read_options(post, import_type, matched):
    """{field: {'case': 'upper' or 'lower', 'domain': True, 'dns': True}} from step 2. Only what was selected."""
    found = {}
    for index, name in enumerate(matched):
        if not name:
            continue
        rule = {}
        if post.get(f'case-{index}') in CASES and has_case_option(import_type, name):
            rule['case'] = post[f'case-{index}']
        if post.get(f'domain-{index}') and has_domain_option(import_type, name):
            rule['domain'] = True
            # A column with DNS names is better than the names of the devices.
            if post.get(f'dns-{index}') and name == 'name' and 'mgmt_dns' not in matched:
                rule['dns'] = True
        if rule:
            found[name] = rule
    return found


def clean(rule, text):
    """The value after the clean-up, for example SW-1 for sw-1.example.com."""
    if rule.get('domain') and values.is_full_dns_name(text):
        text = text.strip().partition('.')[0]
    return CASES.get(rule.get('case'), str)(text)


def is_same(rule, old, new):
    """True if the value in NetBox differs from the new one only by what the clean-up changes."""
    return bool(rule and old) and clean(rule, old).casefold() == new.casefold()


def describe(rule):
    """The clean-up of a column in words, or nothing."""
    parts = {'upper': [_('uppercase')], 'lower': [_('lowercase')]}.get(rule.get('case'), [])
    if rule.get('domain'):
        parts.append(_('domain removed'))
    if rule.get('dns'):
        parts.append(_('full name saved as DNS name'))
    return ', '.join(parts)
