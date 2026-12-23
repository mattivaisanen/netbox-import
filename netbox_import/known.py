"""
What a check or an import already knows, so that it does not ask the database
again. The functions in hooks.py let Django and NetBox use it.

NetBox validates and saves one object at a time. For each device it looks up
the site, the role and the device type again, and it asks which tags, ports and
child devices an object has that was created a moment ago. In a list with
hundreds of rows, most of the time goes to questions whose answer is known.

Known watches every statement that this transaction sends to the database. So
it knows when a table was last written, and answers only what cannot have
changed since:

- An object that was read stays the same until its table is written.
- An object that was found or saved exists until something is deleted.
- Nothing refers to a new object from a table that was not written since. Other
  users cannot refer to it either, because they cannot see it yet.

What was learned after a savepoint is forgotten when it is rolled back.

Known also collects work that NetBox does after each object and that can be
done for many at once: the change log, counters, the search index and config
contexts.
"""
import re
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache

from django.apps import apps
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import connections, transaction
from django.db.models import Model, prefetch_related_objects
from django.db.models.expressions import Col
from django.db.models.lookups import Exact, In
from django.db.models.query import FlatValuesListIterable, ModelIterable
from django.db.models.sql.where import AND, WhereNode
from django.forms import ModelChoiceField, ModelMultipleChoiceField

from core.models import ObjectChange
from dcim.models import DeviceType, ModuleType, PortTemplateMapping
from dcim.models.device_component_templates import ComponentTemplateModel
from extras.cache import invalidate_config_context_for_objects
from extras.jobs import RenderConfigContextJob
from netbox.config import get_config
from utilities import counters
from utilities.fields import CounterCacheField

WRITE = re.compile(r'\s*(INSERT INTO|UPDATE|DELETE FROM) "([^"]+)"')
SAVEPOINT = re.compile(r'\s*(SAVEPOINT|RELEASE SAVEPOINT|ROLLBACK TO SAVEPOINT) (\S+)')
#: Statements that change no rows.
HARMLESS = re.compile(r'\s*(SELECT|SET|SHOW|EXPLAIN|LOCK)\b')

#: The change log. Its entries are written together, up to the next statement that needs them.
LOG_TABLE = f'"{ObjectChange._meta.db_table}"'
#: How many numbers for entries to ask for at once.
LOG_IDS = 100

#: NetBox's mark on its search index work that waits for the transaction.
SEARCH_BATCH = '_netbox_search_flush_batch'

_current = ContextVar('netbox_import_known', default=None)


def current():
    """The Known of the check or import that is running here, or None."""
    return _current.get()


class Known:
    """
    The memory of one check or import. It ends with its transaction. A check
    is rolled back, so it does not write the change log of new objects either.
    """

    def __init__(self, using, is_check=False):
        self.using = using
        self.is_check = is_check
        self._moment = 0        # goes up with every statement that writes
        self._written = {}      # table: moment of the last write
        self._any_written = 0   # moment of a write to a table that could not be told
        self._any_updated = 0   # moment of the last change to existing rows of any table
        self._choices = {}      # what a form field was asked: (object, moment)
        self._existing = {}     # (model, primary key) of objects that exist
        self._new = {}          # (model, primary key) of objects added here: moment before that
        self._starting = {}     # id() of an object that is being added: (object, moment before that)
        self._rows = {}         # model: {primary key: values}
        self._learned = []      # (memory, key), in order, to forget them again
        self._is_counting = False
        self.holds_counters = False
        self.counted = set()    # (model, primary key) of objects whose counters were written before the end
        self._contexts = {}     # (type, primary key) of new objects without a config context: still to do
        self._search_batch = None
        self._waiting = 0       # number of commit callbacks that were tidied up
        self._savepoints = []   # (name, number of things learned before it)
        self._log = []          # change log entries that still have to be written
        self._log_ids = []      # numbers for the next ones
        self.logged = 0         # number of entries that were added to the change log

    @contextmanager
    def active(self):
        """Use this memory inside the block, which must be in a transaction."""
        token = _current.set(self)
        self._waiting = len(connections[self.using].run_on_commit)
        try:
            with ExitStack() as stack:
                stack.enter_context(connections[self.using].execute_wrapper(self._watch))
                # NetBox can update its counters, such as the number of devices of a type, once at the end. The first
                # 4.7 releases cannot. And when an administrator has added validation rules, those may read a counter.
                if hasattr(counters, 'buffer_counter_updates') and not get_config().CUSTOM_VALIDATORS:
                    self.holds_counters = True
                    stack.enter_context(counters.buffer_counter_updates(using=self.using))
                yield self
                self._finish_contexts()
            self._write_log()
        finally:
            _current.reset(token)

    # Following the statements

    def _watch(self, execute, sql, params, many, context):
        text = sql if isinstance(sql, str) else sql.as_string()
        if self._log and (LOG_TABLE in text or SAVEPOINT.match(text)):
            self._write_log(is_lost=text.startswith('ROLLBACK'))
        result = execute(sql, params, many, context)
        if match := WRITE.match(text):
            self._write(*match.groups())
        elif match := SAVEPOINT.match(text):
            self._savepoint(*match.groups())
        elif not HARMLESS.match(text):
            self._write('', None)
        return result

    def _write(self, action, table):
        if self._is_counting:
            # Only a counter changes, which matters to nobody who has the object already.
            self._rows.clear()
            return
        self._moment += 1
        if table is None:
            self._any_written = self._any_updated = self._moment
            self._rows.clear()
            self._existing.clear()
            return
        self._written[table] = self._moment
        if action != 'INSERT INTO':
            self._any_updated = self._moment
        for model in list(self._rows):
            if model._meta.db_table == table or (action != 'INSERT INTO' and _has_copies(model)):
                del self._rows[model]
        if action == 'DELETE FROM':
            for key in [key for key in self._existing if key[0]._meta.db_table == table]:
                del self._existing[key]

    def update_counters(self):
        """Let NetBox write its counters now, before something reads them."""
        if self.holds_counters:
            with self.counting():
                counters.flush_counter_updates(using=self.using)

    def refresh_counters(self, obj):
        """
        Call this right before an object is saved again. NetBox counts new
        parts, such as the ports of a device, in the database and not in this
        object. Saving would put the old numbers back.
        """
        names = counter_names(type(obj))
        if names and (not self.holds_counters or (type(obj), obj.pk) in self.counted):
            obj.refresh_from_db(fields=names)
            if snapshot := getattr(obj, '_prechange_snapshot', None):
                # This save does not change them, so the change log must not say so.
                snapshot.update({name: getattr(obj, name) for name in names if name in snapshot})

    @contextmanager
    def counting(self):
        """What is written inside this block are counters and nothing else."""
        before, self._is_counting = self._is_counting, True
        try:
            yield
        finally:
            self._is_counting = before

    def _savepoint(self, action, name):
        if action == 'SAVEPOINT':
            self._savepoints.append((name, len(self._learned)))
            return
        while self._savepoints:
            found, count = self._savepoints.pop()
            if found == name:
                break
        else:
            count = 0
        if action.startswith('ROLLBACK'):
            for memory, key in self._learned[count:]:
                memory.pop(key, None)
            del self._learned[count:]
            self._rows.clear()
            self._savepoints.append((name, count))  # Django releases it next

    def _learn(self, memory, key, value=True):
        if key not in memory:
            self._learned.append((memory, key))
        memory[key] = value

    def _last_write(self, model):
        """Moment of the last write that can have changed objects of this model."""
        moment = max(self._written.get(model._meta.db_table, 0), self._any_written)
        return max(moment, self._any_updated) if _has_copies(model) else moment

    # The change log

    def log(self, entry):
        """
        Give a new entry of the change log its number and write it later,
        together with others. One device has about six of them.
        """
        if not self._log_ids:
            with connections[self.using].cursor() as cursor:
                cursor.execute('SELECT nextval(pg_get_serial_sequence(%s, %s)) FROM generate_series(1, %s)', [
                    ObjectChange._meta.db_table, ObjectChange._meta.pk.column, LOG_IDS])
                self._log_ids = [number for number, in cursor.fetchall()][::-1]
        for field in ObjectChange._meta.concrete_fields:
            field.pre_save(entry, add=True)  # sets the time
        number = self._log_ids.pop()
        self._log.append(entry)
        self._write('INSERT INTO', ObjectChange._meta.db_table)  # for every question from now on it is there
        return number

    def _write_log(self, is_lost=False):
        """
        Write the waiting entries, or drop them when their savepoint is rolled
        back. No savepoint begins or ends in between, so an error still belongs
        to the right row.
        """
        entries, self._log = self._log, []
        if entries and not is_lost:
            # The entries are complete, also their time. "Raw" keeps Django from setting it again.
            ObjectChange._base_manager._insert(
                entries, fields=ObjectChange._meta.concrete_fields, using=self.using, raw=True)

    # Work for the end

    def after_row(self):
        """
        Join the search index work of this row with that of the rows before.
        NetBox keeps it apart for each savepoint, and looks through all of it
        for each object.
        """
        callbacks = connections[self.using].run_on_commit
        added = callbacks[self._waiting:]
        del callbacks[self._waiting:]
        if self.is_check:
            return  # nothing will be committed
        for callback in added:
            batch = getattr(callback[1], SEARCH_BATCH, None)
            if batch is None or self._search_batch is None:
                callbacks.append(callback)
                self._search_batch = batch if batch is not None else self._search_batch
                continue
            for key, action in batch.items():
                if self._search_batch.get(key) != 'remove':
                    self._search_batch[key] = action
        self._waiting = len(callbacks)

    def put_off_context(self, label, keys):
        """True if clearing the config context of these objects can wait. A new object does not have one."""
        model = apps.get_model(label)
        # NetBox asks while the object is being saved, before is_added().
        starting = {obj.pk for obj, _moment in self._starting.values() if isinstance(obj, model)}
        if not all(key in starting or self.is_new(model, key) for key in keys):
            return False
        for key in keys:
            self._learn(self._contexts, (label, key))
        return True

    def clear_context(self, obj):
        """Do it now for this object, because NetBox is about to read it again."""
        key = obj._meta.label_lower, obj.pk
        if self._contexts.get(key):
            self._contexts[key] = False
            self._clear_contexts([key])

    def _clear_contexts(self, keys):
        """Clear these config contexts, but do not start a background job for each call."""
        callbacks = connections[self.using].run_on_commit
        count = len(callbacks)
        for label in {label for label, _pk in keys}:
            invalidate_config_context_for_objects(label, [pk for name, pk in keys if name == label], using=self.using)
        del callbacks[count:]

    def _finish_contexts(self):
        if self._contexts and not self.is_check:
            self._clear_contexts([key for key, is_open in self._contexts.items() if is_open])
            transaction.on_commit(lambda: RenderConfigContextJob.enqueue_once(instance=None), using=self.using)

    # Objects that exist

    def is_new(self, model, value):
        """True for an object that was added here. Nobody else can see it or wait for it."""
        return (model._meta.concrete_model, value) in self._new

    def exists(self, model, value):
        return (model._meta.concrete_model, value) in self._existing

    def is_there(self, model, value):
        """The database has just said that this object exists."""
        self._learn(self._existing, (model._meta.concrete_model, value))

    def is_saving(self, obj):
        if obj._state.adding:
            self._starting[id(obj)] = obj, self._moment
        elif (obj._meta.label_lower, obj.pk) in self._contexts:
            # Saving writes the blank config context again.
            self._contexts[obj._meta.label_lower, obj.pk] = False

    def is_added(self, obj):
        self.is_there(type(obj), obj.pk)
        if isinstance(obj, ObjectChange):
            self.logged += 1
        # Objects that NetBox adds many at a time were not announced before.
        _obj, moment = self._starting.pop(id(obj), (obj, None))
        if moment is not None:
            self._learn(self._new, (obj._meta.concrete_model, obj.pk), moment)

    # Questions of Django and NetBox

    def answer(self, queryset):
        """The objects this queryset is about to read, or None if only the database knows."""
        query = queryset.query
        if queryset.db != self.using or query.combinator:
            return None
        if key := _only_primary_key(queryset):
            model = queryset.model
            values = self._rows.get(model, {}).get(key)
            if values is None:
                return None
            if queryset._iterable_class is FlatValuesListIterable:
                return [_own(values[_attributes(model).index(query.values_select[0])])]
            return [model.from_db(self.using, _attributes(model), [_own(value) for value in values])]
        return [] if self._finds_nothing(query) else None

    def read(self, queryset, objects):
        """Remember an object that the database returned for its primary key."""
        if len(objects) != 1 or not isinstance(objects[0], Model) or queryset.db != self.using:
            return
        if key := _only_primary_key(queryset):
            obj = objects[0]
            self.is_there(type(obj), key)
            self.keep(queryset.model, key, [obj.__dict__[name] for name in _attributes(queryset.model)])

    def keep(self, model, key, values):
        """Remember the values that the database has for an object."""
        self._rows.setdefault(model, {})[key] = [_own(value) for value in values]

    def finds_nothing(self, queryset):
        """True if this queryset cannot find anything, so that nobody has to ask."""
        return queryset.db == self.using and not queryset.query.combinator and self._finds_nothing(queryset.query)

    def _finds_nothing(self, query):
        """
        True if the queryset wants rows that refer to a new object, from a
        table that was not written since the object was added.
        """
        values = {}
        for lookup in _conditions(query.where):
            if isinstance(lookup, In):
                return True
            field, value = lookup.lhs.target, lookup.rhs
            if type(value) is not int or lookup.lhs.alias not in query.alias_map:
                continue
            table = query.alias_map[lookup.lhs.alias].table_name
            if _is_reference(field) and self._is_unused(field.remote_field.model, value, table):
                return True
            values[lookup.lhs.alias, field.attname] = value
            # Tags, MAC addresses and others refer to an object by its type and number.
            for type_name, id_name in _generic_keys(field.model):
                object_type = values.get((lookup.lhs.alias, type_name))
                object_id = values.get((lookup.lhs.alias, id_name))
                if object_type and object_id and self._is_unused(
                        ContentType.objects.get_for_id(object_type).model_class(), object_id, table):
                    return True
        return False

    def _is_unused(self, model, value, table):
        added = self._new.get((model._meta.concrete_model, value)) if model else None
        return added is not None and max(self._written.get(table, 0), self._any_written) <= added

    # Objects that many rows refer to

    def remember_choices(self, form):
        """Let the fields of an import form find an object only once."""
        for name, field in form.fields.items():
            if isinstance(field, ModelChoiceField) and not isinstance(field, ModelMultipleChoiceField):
                field.to_python = self._remembering(name, field)

    def _remembering(self, name, field):
        find = field.to_python

        def to_python(value):
            if not isinstance(value, str) or value in field.empty_values:
                return find(value)
            queryset = field.queryset
            # The form may have limited the choices to those of a site, for example.
            limits = queryset.query.sql_with_params() if queryset.query.where else None
            key = (name, queryset.model, field.to_field_name, value, limits)
            if key in self._choices:
                obj, moment = self._choices[key]
                if self._is_unchanged(obj, moment):
                    return obj
            obj = find(value)  # an error is not kept: a later row may add what is missing
            if isinstance(obj, Model):
                self._load_parts(obj)
                self._learn(self._choices, key, (obj, self._moment))
                self.is_there(type(obj), obj.pk)
            return obj

        return to_python

    def _is_unchanged(self, obj, moment, seen=None):
        """False if this object, or one that it holds on to, may have been changed since."""
        seen = seen if seen is not None else set()
        if id(obj) in seen:
            return True
        seen.add(id(obj))
        return self._last_write(type(obj)) <= moment and all(
            self._is_unchanged(related, moment, seen)
            for related in obj._state.fields_cache.values() if isinstance(related, Model))

    def _load_parts(self, obj):
        """
        Load the parts that a device or module gets from its type. NetBox reads
        them for each new device, also the many lists that are empty.
        """
        if not isinstance(obj, (DeviceType, ModuleType)):
            return
        obj._prefetched_objects_cache = getattr(obj, '_prefetched_objects_cache', {})
        for relation in obj._meta.related_objects:
            if not relation.one_to_many or not issubclass(
                    relation.related_model, (ComponentTemplateModel, PortTemplateMapping)):
                continue
            name = relation.get_accessor_name()
            if not getattr(obj, name).exists():
                # Stays empty when NetBox filters or sorts it.
                obj._prefetched_objects_cache[name] = relation.related_model._default_manager.none()
                continue
            prefetch_related_objects([obj], name)
            for template in getattr(obj, name).all():
                if hasattr(template, 'instantiate'):
                    template.instantiate = self._instantiating(template)

    @staticmethod
    def is_prepared(obj):
        return hasattr(obj, '_is_prepared')

    def _instantiating(self, template):
        instantiate = template.instantiate

        def wrapper(**kwargs):
            return self.new(instantiate(**kwargs))

        return wrapper

    def new(self, obj):
        """
        Prepare an object that is about to be added. It has no tags or other
        many-to-many relations yet. Django looks again once one is added.
        """
        obj._is_prepared = True  # see is_prepared()
        obj._prefetched_objects_cache = {**_no_relations(type(obj)), **getattr(obj, '_prefetched_objects_cache', {})}
        if self.is_check and hasattr(obj, 'to_objectchange'):
            # NetBox accepts that an object has nothing to log.
            obj.to_objectchange = lambda action: None
            obj._postchange_snapshot = None
            obj.snapshot = lambda: _light_snapshot(obj)
        return obj


def _light_snapshot(obj):
    """The values NetBox compares to see what a save changes, without the rest of the change log entry."""
    obj._prechange_snapshot = {field.name: getattr(obj, field.attname) for field in obj._meta.concrete_fields}


# About queries

def _conditions(where):
    """The conditions "column equals value" that all have to be true, and "is one of" without anything to choose."""
    if where.negated or where.connector != AND:
        return
    for child in where.children:
        if isinstance(child, WhereNode):
            yield from _conditions(child)
        elif isinstance(child, In) and isinstance(child.rhs, (list, tuple, set)) and not child.rhs:
            yield child
        elif isinstance(child, Exact) and isinstance(child.lhs, Col):
            yield child


def _only_primary_key(queryset):
    """The primary key, if the queryset asks for the object with this key, or for one column of it, and nothing else."""
    query = queryset.query
    children = query.where.children
    if len(children) != 1 or not isinstance(children[0], Exact) or not isinstance(children[0].lhs, Col):
        return None
    column, value = children[0].lhs, children[0].rhs
    if queryset._iterable_class is ModelIterable:
        is_plain = query.deferred_loading == (frozenset(), True)
    else:
        is_plain = queryset._iterable_class is FlatValuesListIterable and query.values_select and \
            query.values_select[0] in _attributes(queryset.model)
    is_plain = is_plain and (
        type(value) is int and column.target is queryset.model._meta.pk and not query.where.negated
        and not queryset._prefetch_related_lookups and not queryset._known_related_objects
        and not query.select_related and not query.annotations and not query.extra and not query.distinct
        and not query.low_mark and not query.select_for_update
        and sum(1 for count in query.alias_refcount.values() if count) == 1  # one table
    )
    return value if is_plain else None


def _own(value):
    """A copy of a value that could be changed in place, such as custom field data."""
    return deepcopy(value) if isinstance(value, (dict, list)) else value


# About models

@lru_cache(maxsize=None)
def counter_names(model):
    """Fields such as the number of interfaces of a device. NetBox keeps them itself."""
    return [field.name for field in model._meta.concrete_fields if isinstance(field, CounterCacheField)]


@lru_cache(maxsize=None)
def _attributes(model):
    return [field.attname for field in model._meta.concrete_fields]


@lru_cache(maxsize=None)
def _is_reference(field):
    """True for a foreign key with the number of another object. Fields such as _site are copies, see below."""
    return bool(
        field.is_relation and (field.many_to_one or field.one_to_one) and field.remote_field.model
        and field.target_field is field.remote_field.model._meta.pk and not field.name.startswith('_'))


@lru_cache(maxsize=None)
def _has_copies(model):
    """True for models with fields such as _site. The database itself updates those when another object changes."""
    return any(field.is_relation and field.name.startswith('_') for field in model._meta.concrete_fields)


@lru_cache(maxsize=None)
def _generic_keys(model):
    return [(model._meta.get_field(field.ct_field).attname, field.fk_field)
            for field in model._meta.private_fields if isinstance(field, GenericForeignKey)]


@lru_cache(maxsize=None)
def _no_relations(model):
    return {field.name: field.remote_field.model._default_manager.none() for field in model._meta.many_to_many}
