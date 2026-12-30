"""
Which names and IP addresses of a file NetBox may have already. This is asked
for many rows at once, so most new rows do not need a search of their own.
Other users keep working during an import, so runner.py asks again every few
seconds, and also when a row fails.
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

    def free(self, values):
        """Those of the values that are not taken, in the form that look_up() returns."""
        return {self._key(value) for value in values if value not in self}

    def keys(self, values):
        """The values in the form that look_up() returns."""
        return {self._key(value) for value in values}

    def _add_found(self, values):
        """Remember what NetBox has, and return it."""
        found = {self._key(value) for value in values}
        self._values = found | (self._values or set())
        return found

    @staticmethod
    def _key(value):
        return value


class TakenNames(Taken):
    """Names in capitals, because NetBox does not allow names that differ in capitals only."""

    def __init__(self):
        super().__init__()
        self._is_certain = True

    def __contains__(self, value):
        # Python and PostgreSQL may have different capitals for other letters.
        return not self._is_certain or not value.isascii() or super().__contains__(value)

    @staticmethod
    def _key(value):
        return value.upper()

    def look_up(self, model, names):
        collation = model._meta.get_field('name').db_collation
        names = [Collate(Value(name), collation) if collation else Value(name) for name in {*names}]
        # NetBox compares names in capitals in some places and in small letters in others.
        found = list(model.objects.annotate(_upper=Upper('name'), _lower=Lower('name')).filter(
            Q(_upper__in=[*map(Upper, names)]) | Q(_lower__in=[*map(Lower, names)])
        ).values_list('name', flat=True))
        self._is_certain = self._is_certain and all(name.isascii() for name in found)
        return self._add_found(found)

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
        return self._add_found(address.ip for address in found)
