"""Saving and deleting as a user, with NetBox's object permissions and their constraints."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from utilities.permissions import get_permission_for_model

from .known import current


def may(user, obj, action):
    """True if the user may view, add, change or delete this very object, not only objects of its type."""
    if not user.has_perm(get_permission_for_model(type(obj), action)):
        return False
    if obj.pk is None:
        return True  # constraints are checked once it is saved
    queryset = type(obj)._default_manager.all()
    if not hasattr(queryset, 'restrict'):
        return user.is_superuser
    allowed = queryset.restrict(user, action)
    if not allowed.query.where:
        return True  # the permission has no conditions
    if known := current():
        known.update_counters()  # a condition may be about one of them
    return allowed.filter(pk=obj.pk).exists()


def require(user, obj, action):
    if not may(user, obj, action):
        name = obj._meta.verbose_name if obj.pk is None else f'{obj._meta.verbose_name} {obj}'
        text = {
            'add': _('You do not have permission to add this {name}.'),
            'change': _('You do not have permission to change the {name}.'),
            'delete': _('You do not have permission to delete the {name}.'),
        }[action]
        raise PermissionDenied(text.format(name=name))


def save(user, obj, only=None):
    """
    Validate and save like a form, and check the object again afterwards. With
    `only`, everything except these fields was validated in this transaction.
    """
    action = 'add' if obj.pk is None else 'change'
    require(user, obj, action)
    if action == 'change' and (known := current()):
        known.refresh_counters(obj)
    obj.full_clean(exclude={field.name for field in obj._meta.fields} - set(only) if only else None)
    obj.save()
    require(user, obj, action)
    return obj


def error_text(exc):
    """The message of an exception, for people."""
    if isinstance(exc, ValidationError):
        if hasattr(exc, 'message_dict'):
            return ' '.join(' '.join(messages) for messages in exc.message_dict.values())
        return ' '.join(exc.messages)
    return str(exc) or type(exc).__name__
