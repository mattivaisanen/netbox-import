"""How far a background check or import is. Kept in the cache, because its transaction is not visible yet."""
from django.core.cache import cache


def _key(import_):
    return f'netbox_import:progress:{import_.pk}'


def set_progress(import_, done, total):
    cache.set(_key(import_), (done, total), timeout=3600)


def get_progress(import_):
    """(done, total), or None as long as no worker has started. Total is 0 until the number of steps is known."""
    return cache.get(_key(import_))


def clear_progress(import_):
    cache.delete(_key(import_))
