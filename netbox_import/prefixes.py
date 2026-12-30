"""
Prefixes that NetBox does not have for the IP addresses in a file.

A prefix that the user adds in Check Rows is a fix, {prefix, vrf, site, vlan},
and is saved together with the import. Until then, masks.py already counts it.
"""
import hashlib
from collections import Counter

import netaddr
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from dcim.models import Site
from extras.models import CustomField
from ipam.choices import PrefixStatusChoices
from ipam.models import VLAN, Prefix
from utilities.exceptions import AbortRequest

from . import additions
from .access import error_text, save
from .known import current
from .masks import nearby

#: Networks that are listed. A file with more has usually another cause, such as a wrong VRF.
MAX_NETWORKS = 200


def can_add(user):
    """Without permission to view prefixes, a user would add those that exist already."""
    return additions.can_add(user, Prefix) and user.has_perm('ipam.view_prefix')


# Which prefixes are missing

def missing(built, masks):
    """
    The networks of the addresses that are in no prefix: [{'key', 'prefix',
    'vrf', 'count', 'site', 'masks', 'replace'}], most addresses first. The size of a network is the
    mask in the file or, for addresses without one, the usual size.
    """
    found = {}
    for data in built:
        vrf = masks.vrf(data.vrf)
        if data.vrf and vrf is None:
            continue  # the row has a problem with its VRF, which comes first
        for network, given in data.addresses:
            if masks.prefix_of(network.ip, vrf) is None:
                found.setdefault((data.vrf, network.ip), (network, data.record.get('site', ''), given))
    known = {}  # {VRF: networks with a mask}
    for (vrf, _address), (network, _site, _given) in found.items():
        if not _is_single(network):
            known.setdefault(vrf, set()).add(network.cidr)
    known = {vrf: sorted(networks, key=lambda item: -item.prefixlen) for vrf, networks in known.items()}
    counts, sites, lengths = Counter(), {}, {}
    for (vrf, address), (network, site, given) in found.items():
        # Other rows can say how large the network of an address without a mask is.
        key = vrf, network.cidr if not _is_single(network) else next(
            (item for item in known.get(vrf, ()) if address in item), nearby(address))
        counts[key] += 1
        sites.setdefault(key, set()).add(site)
        lengths.setdefault(key, set()).update([network.prefixlen] if given else [])
    return [{
        'key': _key(vrf, network), 'prefix': str(network), 'vrf': vrf, 'count': count,
        # Only a site that all rows agree on is suggested.
        'site': next(iter(sites[vrf, network])) if len(sites[vrf, network]) == 1 else '',
        'masks': sorted(lengths[vrf, network]),
        # An address with /32 can be right within a larger prefix, for example on a loopback interface.
        'replace': bool(lengths[vrf, network] - {128 if network.version == 6 else 32}),
    } for (vrf, network), count in counts.most_common(MAX_NETWORKS)]


def _is_single(network):
    return network.prefixlen == (32 if network.version == 4 else 128)


def _key(vrf, network):
    return hashlib.sha256(f'{vrf}|{network}'.encode()).hexdigest()[:16]


def still_missing(import_):
    """The networks of the last check without those that got a prefix since."""
    planned = [fix for fix in import_.fixes if fix['kind'] == 'prefix']
    solved = set() if import_.is_checked else {fix['key'] for fix in planned}
    return [item for item in import_.check_result.get('networks', []) if item['key'] not in solved and not any(
        is_inside(item, fix) for fix in planned)]


def is_inside(fix, other):
    """Whether the prefix of this fix is within that of the other."""
    return fix['vrf'] == other['vrf'] and netaddr.IPNetwork(fix['prefix']) in netaddr.IPNetwork(other['prefix'])


def listed_masks(lengths):
    return ', '.join(f'/{length}' for length in lengths)


# Adding them

def read(text):
    """The network in a text such as 192.0.2.0/24. Raises ValidationError."""
    address, separator, _length = text.partition('/')
    try:
        if not separator:
            raise ValueError
        netaddr.IPAddress(address)  # IPNetwork also accepts short forms such as 10/8
        return netaddr.IPNetwork(text).cidr
    except (ValueError, netaddr.AddrFormatError) as exc:
        raise ValidationError(
            _('Enter a prefix with its length, for example {example}.').format(example='192.0.2.0/24')) from exc


def validate(all_fixes, fix, user, built):
    """Raises ValidationError when this prefix is not useful here."""
    if not rows_of(fix, built):
        raise ValidationError(_('No IP address in the file is within {prefix}.').format(prefix=fix['prefix']))
    if any(other['kind'] == 'prefix' and (other['prefix'], other['vrf']) == (fix['prefix'], fix['vrf'])
           for other in all_fixes):
        raise ValidationError(_('Prefix {prefix} is already added in this import.').format(prefix=fix['prefix']))
    found = _same(fix).restrict(user, 'view').first()
    if found is not None and found.status == PrefixStatusChoices.STATUS_CONTAINER:
        raise ValidationError(_(
            'Prefix {prefix} exists in NetBox as a container, which holds other prefixes. Enter a smaller prefix.'
        ).format(prefix=fix['prefix']))
    if found is not None:
        raise ValidationError(_('Prefix {prefix} already exists in NetBox.').format(prefix=fix['prefix']))


def _same(fix):
    vrf = {'vrf__name': fix['vrf']} if fix['vrf'] else {'vrf': None}
    return Prefix.objects.filter(prefix=fix['prefix'], **vrf)


def rows_of(fix, built):
    """The rows with an address in the prefix of this fix."""
    network = netaddr.IPNetwork(fix['prefix'])
    return [data for data in built if data.vrf == fix['vrf'] and any(
        address.ip in network for address, _given in data.addresses)]


def masks_in_file(fix, built):
    """The lengths of the masks that the file has for the addresses in this prefix."""
    network = netaddr.IPNetwork(fix['prefix'])
    return sorted({address.prefixlen for data in rows_of(fix, built) for address, given in data.addresses
                   if given and address.ip in network})


def used_by(fixes, built):
    """The prefixes that contain an address of these rows."""
    return [fix for fix in fixes if rows_of(fix, built)]


def create(wanted, user, masks):
    """Save these prefixes. Returns [(fix, error)] of those that failed."""
    from django.db import transaction

    failed = []
    for fix in wanted:
        if _same(fix).exclude(status=PrefixStatusChoices.STATUS_CONTAINER).exists():
            continue  # saved with the first rows of this import, or by another user
        try:
            with transaction.atomic():
                _create_one(fix, user, masks)
        except (ValidationError, AbortRequest, PermissionDenied) as exc:
            failed.append((fix, error_text(exc)))
    return failed


def _create_one(fix, user, masks):
    prefix = Prefix(prefix=netaddr.IPNetwork(fix['prefix']), vrf=masks.vrf(fix['vrf']))
    if fix['vrf'] and prefix.vrf is None:
        raise ValidationError(_('VRF "{name}" does not exist in NetBox.').format(name=fix['vrf']))
    if fix['site']:
        prefix.scope = Site.objects.restrict(user, 'view').filter(name=fix['site']).first()
        if prefix.scope is None:
            raise ValidationError(_('Site "{name}" does not exist in NetBox.').format(name=fix['site']))
    if fix['vlan']:
        prefix.vlan = VLAN.objects.restrict(user, 'view').filter(pk=fix['vlan']).first()
        if prefix.vlan is None:
            raise ValidationError(_('The selected VLAN no longer exists in NetBox.'))
    prefix.custom_field_data = CustomField.objects.get_defaults_for_model(Prefix)
    if known := current():
        known.new(prefix)
    save(user, prefix)


def try_out(all_fixes, made, request, masks):
    """Save new prefixes and roll them back again. Returns [(fix, error)] of those that would fail."""
    with additions.rehearsal():
        additions.create(all_fixes, request)  # a prefix can belong to a new site
        return create(made, request.user, masks)
