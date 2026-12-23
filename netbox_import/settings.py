"""Reads PLUGINS_CONFIG and warns about wrong values."""
from django.core.checks import Warning, register

from netbox.plugins.utils import get_plugin_config

PLUGIN = 'netbox_import'

#: Setting -> (lowest valid value, value used instead of a wrong one).
#: A wrong retention falls back to 0, which deletes nothing.
NUMBERS = {
    'max_upload_mb': (1, 10),
    'max_rows': (1, 5000),
    'background_rows': (0, 50),
    'job_timeout': (1, 3600),
    'retention_days': (0, 0),
}


def _is_valid(key, value):
    # bool is a kind of int in Python, so rule it out.
    return isinstance(value, int) and not isinstance(value, bool) and value >= NUMBERS[key][0]


def get_number(key):
    """The setting, or a safe value if it is wrong: web servers do not run Django's checks."""
    value = get_plugin_config(PLUGIN, key)
    return value if _is_valid(key, value) else NUMBERS[key][1]


def replaces_netbox_import():
    """Anything but True leaves NetBox's own import pages in place."""
    return get_plugin_config(PLUGIN, 'replace_netbox_import') is True


@register()
def check_settings(app_configs, **kwargs):
    """Runs with manage.py commands such as migrate. No database queries."""
    found = [
        Warning(f'{key} must be a whole number of at least {lowest}. {fallback} is used.', id=f'{PLUGIN}.W001')
        for key, (lowest, fallback) in NUMBERS.items() if not _is_valid(key, get_plugin_config(PLUGIN, key))
    ]
    if not isinstance(get_plugin_config(PLUGIN, 'replace_netbox_import'), bool):
        found.append(Warning('replace_netbox_import must be True or False. False is used.', id=f'{PLUGIN}.W002'))
    return found
