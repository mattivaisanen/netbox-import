"""
What prefixes say about an IP address: its mask, if the file has none, and its
VLAN. Prefixes that are added in this import count like those in NetBox.
"""
import netaddr
from django.db.models import OuterRef, Subquery

from ipam.choices import PrefixStatusChoices
from ipam.models import VLAN, VRF, Prefix

#: Where an added mask came from. Also the remark in the list of rows.
FROM_PREFIX = 'mask_prefix'
FROM_FIX = 'mask_set'
SINGLE_HOST = 'mask_host'
REPLACED = 'mask_replaced'


def nearby(address):
    """The usual network size around an address, to describe where addresses are."""
    return netaddr.IPNetwork(f'{address}/{24 if address.version == 4 else 64}').cidr


class Masks:
    """
    NetBox cannot store an address without a mask. The mask comes from the
    smallest prefix that contains the address. Without one, it is /32 or /128.
    """

    def __init__(self, user, use_prefixes=True, fixed=None, planned=()):
        self.user = user
        self.use_prefixes = use_prefixes
        #: {4: length, 6: length} selected by the user for addresses outside all prefixes.
        self.fixed = fixed or {}
        #: Fixes with the prefixes that are saved together with the import.
        self.planned = planned
        self._vrfs = {}
        self._prefixes = {}

    def vrf(self, name):
        """The VRF with this name, or None for the global table."""
        if not name:
            return None
        if name not in self._vrfs:
            self._vrfs[name] = VRF.objects.restrict(self.user, 'view').filter(name=name).first()
        return self._vrfs[name]

    def prefix_of(self, address, vrf):
        """The smallest prefix around this address, or None."""
        return self._find(address, vrf)[0]

    def vlan_of(self, address, vrf):
        """
        The number of the VLAN of the smallest prefix, or None. Larger prefixes
        do not count: a wrong number would be worse than none.
        """
        return self._find(address, vrf)[1]

    def _find(self, address, vrf):
        """(smallest prefix around this address, number of its VLAN)"""
        key = vrf.pk if vrf else None
        if key not in self._prefixes:
            # {(IP version, length): {first address: (prefix, VLAN number)}}
            self._prefixes[key] = found = {}

            def add(prefix, vid):
                same_length = found.setdefault((prefix.version, prefix.prefixlen), {})
                # NetBox can allow the same prefix twice. The one with a VLAN says more.
                if same_length.get(prefix.first, (None, None))[1] is None:
                    same_length[prefix.first] = prefix, vid

            # A VLAN that the user may not see is not used.
            vlans = VLAN.objects.restrict(self.user, 'view').filter(pk=OuterRef('vlan'))
            for prefix, vid in Prefix.objects.restrict(self.user, 'view').filter(vrf=vrf).exclude(
                    status=PrefixStatusChoices.STATUS_CONTAINER).values_list(
                    'prefix', Subquery(vlans.values('vid')[:1])):
                add(prefix, vid)
            for fix in self.planned:
                if self.vrf(fix['vrf']) == vrf and (vrf or not fix['vrf']):
                    add(netaddr.IPNetwork(fix['prefix']), VLAN.objects.restrict(self.user, 'view').filter(
                        pk=fix['vlan']).values_list('vid', flat=True).first() if fix['vlan'] else None)
        bits = 32 if address.version == 4 else 128
        lengths = [length for version, length in self._prefixes[key] if version == address.version]
        for length in sorted(lengths, reverse=True):
            first = int(address) >> (bits - length) << (bits - length)
            if found := self._prefixes[key][address.version, length].get(first):
                return found
        return None, None

    def replaces(self, address, vrf):
        """The new prefix whose mask replaces the one that this address has in the file, or None."""
        if not any(fix.get('replace') for fix in self.planned):
            return None
        prefix = self.prefix_of(address, vrf)
        return prefix if any(
            fix.get('replace') and self.vrf(fix['vrf']) == vrf and netaddr.IPNetwork(fix['prefix']) == prefix
            for fix in self.planned) else None

    def with_mask(self, address, vrf, is_final=False):
        """
        (IPNetwork, where its mask came from). The second is None when the mask of the file is used.
        is_final: the mask was entered for this row, so nothing replaces it.
        """
        if isinstance(address, netaddr.IPNetwork):
            prefix = None if is_final else self.replaces(address.ip, vrf)
            if prefix is not None and prefix.prefixlen != address.prefixlen:
                network = netaddr.IPNetwork(address.ip)
                network.prefixlen = prefix.prefixlen
                return network, REPLACED
            return address, None
        single = 32 if address.version == 4 else 128
        length, source = self.fixed.get(address.version) or single, SINGLE_HOST
        if self.fixed.get(address.version):
            source = FROM_FIX
        if self.use_prefixes and (prefix := self.prefix_of(address, vrf)):
            length, source = prefix.prefixlen, FROM_PREFIX
        network = netaddr.IPNetwork(address)
        network.prefixlen = length
        return network, source
