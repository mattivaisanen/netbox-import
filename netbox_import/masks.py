"""Masks for IP addresses that a file has without one."""
import netaddr

from ipam.choices import PrefixStatusChoices
from ipam.models import VRF, Prefix

#: Where an added mask came from. Also the remark in the list of rows.
FROM_PREFIX = 'mask_prefix'
FROM_FIX = 'mask_set'
SINGLE_HOST = 'mask_host'


def nearby(address):
    """The usual network size around an address, to describe where addresses are."""
    return netaddr.IPNetwork(f'{address}/{24 if address.version == 4 else 64}').cidr


class Masks:
    """
    NetBox cannot store an address without a mask. The mask comes from the
    smallest prefix that contains the address. Without one, it is /32 or /128.
    """

    def __init__(self, user, use_prefixes=True, fixed=None):
        self.user = user
        self.use_prefixes = use_prefixes
        #: {4: length, 6: length} selected by the user for addresses outside all prefixes.
        self.fixed = fixed or {}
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
        key = vrf.pk if vrf else None
        if key not in self._prefixes:
            # {(IP version, length): {first address: prefix}}
            self._prefixes[key] = found = {}
            for prefix in Prefix.objects.restrict(self.user, 'view').filter(vrf=vrf).exclude(
                    status=PrefixStatusChoices.STATUS_CONTAINER).values_list('prefix', flat=True):
                found.setdefault((prefix.version, prefix.prefixlen), {})[prefix.first] = prefix
        bits = 32 if address.version == 4 else 128
        lengths = [length for version, length in self._prefixes[key] if version == address.version]
        for length in sorted(lengths, reverse=True):
            first = int(address) >> (bits - length) << (bits - length)
            if prefix := self._prefixes[key][address.version, length].get(first):
                return prefix
        return None

    def with_mask(self, address, vrf):
        """(IPNetwork, where its mask came from). The second is None when the file had the mask."""
        if isinstance(address, netaddr.IPNetwork):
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
