"""
Which names and IP addresses of a file NetBox may have already. This is asked
once for the whole file, so most new rows do not need a search of their own.
"""
from django.db.models import F, Q, UniqueConstraint, Value
from django.db.models.functions import Cast, Collate, Lower, Upper

from ipam.fields import IPAddressField
from ipam.lookups import Host
from ipam.models import IPAddress


class Taken:
    """
    Values that may be in use. When in doubt a value counts as taken, which
    costs a search and nothing else.
    """

    def __init__(self):
        self._values = None  # not known yet

    def __contains__(self, value):
        return self._values is None or self._key(value) in self._values

    def add(self, value):
        if self._values is not None:
            self._values.add(self._key(value))

    @staticmethod
    def _key(value):
        return value


class TakenNames(Taken):
    """Names in capitals, because NetBox does not allow names that differ in capitals only."""

    def __contains__(self, value):
        # Python and PostgreSQL may have different capitals for other letters.
        return not value.isascii() or super().__contains__(value)

    @staticmethod
    def _key(value):
        return value.upper()

    def look_up(self, model, names):
        collation = model._meta.get_field('name').db_collation
        names = [Collate(Value(name), collation) if collation else Value(name) for name in {*names}]
        # NetBox compares names in capitals in some places and in small letters in others.
        found = list(model.objects.annotate(_upper=Upper('name'), _lower=Lower('name')).filter(
            Q(_upper__in=[*map(Upper, names)]) | Q(_lower__in=[*map(Lower, names)])
        ).values_list('name', flat=True)) if names else []
        if all(name.isascii() for name in found):
            self._values = {self._key(name) for name in found}

    def without_name_rules(self, obj):
        """Let NetBox check the name of this new object only if it is taken. The database checks it once more."""
        if self._values is None:
            return
        get_constraints = obj.get_constraints

        def constraints():
            found = get_constraints()
            if not obj.name or obj.name in self:
                return found
            return [(model, [rule for rule in rules if not _is_about_name(rule)]) for model, rules in found]

        obj.get_constraints = constraints


def _is_about_name(rule):
    if not isinstance(rule, UniqueConstraint):
        return False
    return 'name' in rule.fields or any(
        isinstance(part, F) and part.name == 'name' for expression in rule.expressions for part in expression.flatten())


class TakenAddresses(Taken):
    """IP addresses without their masks, of all VRFs."""

    def look_up(self, addresses):
        found = IPAddress.objects.annotate(_host=Cast(Host('address'), IPAddressField())).filter(
            _host__in=[str(address) for address in {*addresses}]).values_list('address', flat=True)
        self._values = {address.ip for address in found}
