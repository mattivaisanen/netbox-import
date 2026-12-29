"""
The management interface of a device or virtual machine: the interface itself,
its IP addresses (the first becomes the primary IP), their DNS name and its MAC
address.
"""
import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from dcim.choices import InterfaceTypeChoices
from dcim.models import Interface, MACAddress
from ipam.models import IPAddress
from virtualization.models import VMInterface

from . import approvals
from .access import save
from .taken import TakenAddresses

#: Interfaces with such names carry management traffic only.
MANAGEMENT_NAMES = ('mgmt', 'management', 'oob', 'ilo', 'idrac', 'bmc', 'ipmi')

#: Common ways to write the name of a VLAN interface, such as Vlan100, VLAN 100 and vl100.
VLAN_NAME = re.compile(r'vl(?:an)?[ _-]?0*(\d+)', re.IGNORECASE)

#: Remark on a DNS name that is saved on an address which is not in the row.
ON_PRIMARY = 'on_primary'


class AddressTaken(Exception):
    """The address belongs to something else in NetBox. It is never moved."""

    def __init__(self, address, holder):
        self.address = address
        self.holder = holder
        super().__init__(str(address))


class ManagementWriter:
    def __init__(self, user, options, vrf, known, batch_id=None):
        self.user = user
        self.vrf = vrf
        self.known = known
        self.batch_id = batch_id
        self.added = None  # the interface that was added last
        self.taken = TakenAddresses()
        self.name = options.get('mgmt_interface') or 'mgmt0'
        self.type = options.get('mgmt_type') or InterfaceTypeChoices.TYPE_OTHER

    def write(self, obj, data, is_new=False):
        """
        Give `obj` what its row says. Nothing is saved for parts that are right
        already. Pass is_new for an object that was validated and added just now.
        """
        mac = data.record.get('mgmt_mac')
        name = data.record.get('mgmt_dns')
        data.old_dns = []
        if name and not data.addresses and (primary := self.primary_of(obj)) and not data.address_left_out:
            self.dns_name(primary, name, data)
            data.notes['mgmt_dns'] = ON_PRIMARY
        if not data.addresses and not mac:
            return
        existing = [self.find_address(obj, network) for network, _given in data.addresses]
        interface = next((address.assigned_object for address in existing if address and address.assigned_object), None)
        interface = interface or self.interface(obj, data.record.get('mgmt_interface'), data.vlan_name)
        data.interface_name = interface.name
        written = []
        versions = set()
        for (network, given), address in zip(data.addresses, existing):
            # The DNS name is for the primary addresses: the first one of each IP version.
            is_primary = network.version not in versions
            versions.add(network.version)
            written.append(self.address(interface, network, given, address, data, name if is_primary else None))
        if mac:
            self.mac(interface, mac)
        if data.notes.get('mgmt_ip') != approvals.LATER:
            self.primary(obj, written, is_new)

    def interface(self, obj, wanted, vlan_name=''):
        """
        The interface for the addresses of a row, added if there is none. wanted:
        the name in the file. vlan_name: what it is called after its VLAN.
        """
        model = VMInterface if obj._meta.model_name == 'virtualmachine' else Interface
        parent = 'virtual_machine' if model is VMInterface else 'device'
        interfaces = list(model.objects.filter(**{parent: obj}))
        if not wanted:
            vlan = vlan_number(vlan_name)
            if vlan and (found := next((item for item in interfaces if vlan_number(item.name) == vlan), None)):
                return found
            # An object keeps the interface that it has, unless that one is for another VLAN.
            primary = self.primary_of(obj)
            if primary is not None and primary.assigned_object in interfaces and not (
                    vlan and vlan_number(primary.assigned_object.name)):
                return primary.assigned_object
            # A device type often brings its own management interface under another name.
            managed = [interface for interface in interfaces if getattr(interface, 'mgmt_only', False)]
            if len(managed) == 1 and not vlan:
                return managed[0]
        name = wanted or vlan_name or self.name
        for interface in interfaces:
            if interface.name.casefold() == name.casefold():
                return interface
        interface = self.known.new(model(**{parent: obj}, name=name))
        if model is Interface:
            # VLAN interfaces are not physical ports.
            interface.type = InterfaceTypeChoices.TYPE_VIRTUAL if vlan_name and not wanted else self.type
            interface.mgmt_only = name.casefold().startswith(MANAGEMENT_NAMES)
        save(self.user, interface)
        self.added = interface.pk
        return interface

    def find_address(self, obj, network):
        """The IPAddress NetBox already has, if `obj` may use it."""
        if network.ip not in self.taken:
            self.taken.add(network.ip)  # this row may add it
            return None
        found = list(IPAddress.objects.filter(address__net_host=str(network.ip), vrf=self.vrf))
        for address in found:
            if self.owner(address) == obj:
                return address
        free = [address for address in found if address.assigned_object is None]
        if free:
            return free[0]
        if found:
            holder = self.owner(found[0])
            visible = type(holder).objects.restrict(self.user, 'view').filter(pk=holder.pk).exists()
            raise AddressTaken(network.ip, str(holder) if visible else '')
        return None

    @staticmethod
    def primary_of(obj):
        return obj.primary_ip4 or obj.primary_ip6

    @staticmethod
    def owner(address):
        assigned = address.assigned_object
        return getattr(assigned, 'parent_object', None) or assigned if assigned is not None else None

    def address(self, interface, network, given, address, data, name=None):
        if address is None:
            address = self.known.new(IPAddress(address=network, vrf=self.vrf, assigned_object=interface,
                                               dns_name=name or ''))
            if data.dhcp:
                address.status = 'dhcp'
            return save(self.user, address)
        # A mask that was added here does not replace one that somebody entered.
        new_mask = given and address.address.prefixlen != network.prefixlen
        if new_mask or address.assigned_object is None:
            address.snapshot()
            if new_mask:
                address.address = network
            if address.assigned_object is None:
                address.assigned_object = interface
            if name and has_other_name(address, name):
                self.set_name(address, name, data)
            if not self.change(address):
                # Only an address on the device's own interface can become its primary one.
                data.notes['mgmt_ip'] = approvals.LATER
        elif name:
            self.dns_name(address, name, data)
        return address

    def dns_name(self, address, name, data):
        """Change the DNS name of an address that needs no other change."""
        if has_other_name(address, name):
            address.snapshot()
            self.set_name(address, name, data)
            self.change(address)

    @staticmethod
    def set_name(address, name, data):
        data.old_dns.append(address.dns_name)
        address.dns_name = name

    def primary(self, obj, addresses, is_new):
        """The first address of each IP version becomes the primary one."""
        changed = []
        for version, name in ((4, 'primary_ip4'), (6, 'primary_ip6')):
            first = next((address for address in addresses if address.address.version == version), None)
            if first is not None and getattr(obj, f'{name}_id') != first.pk:
                if not changed:
                    obj.snapshot()
                setattr(obj, name, first)
                changed.append(name)
        if changed:
            self.change(obj, only=changed if is_new else None)

    def change(self, obj, only=None):
        """
        Save a changed object. Returns False when an approval plugin has stored
        the change as a request and stopped the save, which is not a failure.
        """
        last_request = approvals.last_request(self.batch_id)
        try:
            save(self.user, obj, only)
        except ValidationError:
            if not approvals.is_waiting(self.batch_id, last_request):
                raise
            return False
        return True

    def mac(self, interface, text):
        is_new = interface.pk == self.added
        current = interface.primary_mac_address
        if current is not None and str(current.mac_address).upper() == text:
            return
        mac = next((mac for mac in interface.mac_addresses.all() if str(mac.mac_address).upper() == text), None)
        if mac is None:
            mac = save(self.user, self.known.new(MACAddress(mac_address=text, assigned_object=interface)))
        interface.snapshot()
        interface.primary_mac_address = mac
        self.change(interface, only=['primary_mac_address'] if is_new else None)


def vlan_number(name):
    """100 for an interface called Vlan100, or None."""
    match = VLAN_NAME.fullmatch(name.strip())
    return int(match[1]) if match else None


def has_other_name(address, name):
    return address.dns_name.lower().removesuffix('.') != name


def taken_text(exc):
    if exc.holder:
        return _('{address} is already used by {holder}.').format(address=exc.address, holder=exc.holder)
    return _('{address} is already in use in NetBox.').format(address=exc.address)
