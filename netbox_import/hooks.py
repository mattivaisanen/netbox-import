"""
Lets Django and NetBox use what a check or an import knows (known.py).

Each function here first asks if a check or an import is running in this very
context. If not, Django and NetBox work as always. DEVELOPER.md lists what is
replaced. A function that is not the expected one any more is left alone, and
then imports only take longer.
"""
import logging
from contextlib import nullcontext
from functools import wraps
from inspect import signature

from django.db.models import F, ForeignKey, Model, QuerySet
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.dispatch import receiver

from core.models import ObjectChange
from extras import signals as config_contexts
from utilities import counters

from .known import current

logger = logging.getLogger('netbox.plugins.netbox_import')


# Signals

@receiver(pre_save)
def _saving(sender, instance, **kwargs):
    if known := current():
        known.is_saving(instance)


@receiver(post_save)
def _added(sender, instance, created=False, **kwargs):
    if created and (known := current()):
        known.is_added(instance)


@receiver(m2m_changed)
def _relations_change(sender, instance, action, pk_set=None, **kwargs):
    """NetBox reads an object again after its tags have changed, so nothing about it can wait any longer."""
    if action in ('pre_add', 'pre_remove') and pk_set and (known := current()):
        known.update_counters()
        known.clear_context(instance)


# Replaced functions

def _replace(owner, name, parameters):
    """Decorator: put a function in place of one of Django or NetBox, unless that one has changed."""
    original = getattr(owner, name, None)

    def decorator(make):
        if original is not None and [*signature(original).parameters] == parameters:
            setattr(owner, name, wraps(original)(make(original)))
        else:
            logger.warning('%s.%s is not the expected function. Imports work, but take longer.', owner.__name__, name)
        return make

    return decorator


@_replace(ForeignKey, 'validate', ['self', 'value', 'model_instance'])
def _validate(original):
    """Ask only once if the object behind a foreign key exists."""
    def validate(self, value, model_instance):
        known, model = current(), self.remote_field.model
        if known is None or value is None or self.remote_field.parent_link or self.remote_field.limit_choices_to or \
                self.remote_field.field_name != model._meta.pk.name:
            return original(self, value, model_instance)
        if known.exists(model, value):
            return super(ForeignKey, self).validate(value, model_instance)
        original(self, value, model_instance)
        known.is_there(model, value)
    return validate


@_replace(QuerySet, '_fetch_all', ['self'])
def _fetch_all(original):
    """Read objects from memory if possible."""
    def fetch_all(self):
        known = current()
        if known is None or self._result_cache is not None:
            return original(self)
        self._result_cache = known.answer(self)
        is_question = self._result_cache is None
        original(self)
        if is_question:
            known.read(self, self._result_cache)
    return fetch_all


@_replace(QuerySet, 'exists', ['self'])
def _exists(original):
    """Do not look for what cannot be there."""
    def exists(self):
        known = current()
        if known is not None and self._result_cache is None and known.finds_nothing(self):
            return False
        return original(self)
    return exists


@_replace(QuerySet, 'iterator', ['self', 'chunk_size'])
def _iterator(original):
    """The same for lists that are read in parts, such as the VLANs of an interface for the change log."""
    def iterator(self, chunk_size=None):
        known = current()
        if known is not None and known.finds_nothing(self):
            return iter(())
        return original(self, chunk_size)
    return iterator


@_replace(Model, '_do_insert', ['self', 'manager', 'using', 'fields', 'returning_fields', 'raw'])
def _insert(original):
    """
    Write several entries of the change log with one statement. For other
    objects the database returns the whole object, because NetBox reads it again soon.
    """
    def insert(self, manager, using, fields, returning_fields, raw):
        known, model = current(), type(self)
        if known is None or using != known.using or raw or model._meta.parents:
            return original(self, manager, using, fields, returning_fields, raw)
        if model is ObjectChange and self.pk is None:
            return [(known.log(self),)]
        if not known.is_prepared(self):
            return original(self, manager, using, fields, returning_fields, raw)
        columns = model._meta.concrete_fields
        row, = original(self, manager, using, fields, [*columns], raw)
        values = dict(zip(columns, row))
        known.keep(model, values[model._meta.pk], row)
        return [tuple(values[field] for field in returning_fields)]
    return insert


@_replace(config_contexts, 'invalidate_config_context_for_objects', ['model_label', 'pks', 'using'])
def _clear_context(original):
    """Clear the config contexts of all new objects at once."""
    def clear_context(model_label, pks, using=None):
        known, pks = current(), list(pks)
        if known is None or using != known.using or not known.put_off_context(model_label, pks):
            original(model_label, pks, using=using)
    return clear_context


@_replace(counters, 'update_counter', ['model', 'pk', 'counter_name', 'value', 'using'])
def _count(original):
    """Say that only a counter changes."""
    def count(model, pk, counter_name, value, using=None):
        known = current()
        with known.counting() if known else nullcontext():
            original(model, pk, counter_name, value, using=using)
    return count


def _write_counters(original):
    """Write the counters of new objects together. Every new device has one interface more, for example."""
    def write_counters(deltas, using):
        known = current()
        if known is None or using != known.using:
            return original(deltas, using)
        known.counted.update((model, key) for model, key, _name in deltas)
        others, changes = {}, {}
        for (model, key, name), value in deltas.items():
            if not known.is_new(model, key):
                others[model, key, name] = value
            elif value:
                changes.setdefault((model, key), {})[name] = value
        original(others, using)
        together = {}
        for (model, key), values in changes.items():
            together.setdefault((model, *sorted(values.items())), []).append(key)
        for (model, *values), keys in together.items():
            model.objects.using(using).filter(pk__in=keys).update(**{name: F(name) + value for name, value in values})
    return write_counters


if hasattr(counters, 'buffer_counter_updates'):  # not in the first 4.7 releases
    _replace(counters, '_flush_counter_updates', ['deltas', 'using'])(_write_counters)
