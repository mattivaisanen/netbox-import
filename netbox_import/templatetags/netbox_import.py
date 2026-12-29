"""Template tags of the plugin."""
from django import template
from django.apps import apps

from utilities.templatetags.builtins.tags import static_with_params

register = template.Library()


@register.simple_tag
def import_static(name):
    """The address of a file of this plugin. It changes with every version, so that browsers do not keep an old file."""
    return static_with_params(f'netbox_import/{name}', v=apps.get_app_config('netbox_import').version)
