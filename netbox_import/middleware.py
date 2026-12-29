"""
Opens this plugin where NetBox would open its own import page.

NetBox links to its import pages from its menu, its lists and other plugins.
They all lead to one view per type, so the request is caught there. No NetBox
code is replaced, and anything sent to those pages still reaches NetBox.
"""
from urllib.parse import urlencode

from django.shortcuts import redirect
from django.urls import reverse

from netbox.views.generic import BulkImportView

from .import_types import get_type, has_fixed_type
from .settings import replaces_netbox_import

#: Added to the address of NetBox's import page to open it all the same.
ORIGINAL = 'netbox'


class ImportPageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        view = getattr(view_func, 'view_class', None)
        if request.method != 'GET' or view is None or not issubclass(view, BulkImportView) or \
                not has_fixed_type(view):
            return None
        if ORIGINAL in request.GET or not replaces_netbox_import():
            return None
        if not request.user.has_perms(('netbox_import.add_import', 'netbox_import.view_import')):
            return None
        import_type = get_type(view.queryset.model._meta.label_lower)
        # The registered view only: a plugin may have a second import page that works in its own way.
        if import_type is None or import_type.view_class is not view or not import_type.can_add(request.user):
            return None
        return redirect(f'{reverse("plugins:netbox_import:import_new")}?{urlencode({"type": import_type.label})}')
