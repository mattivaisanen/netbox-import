from django.utils.translation import gettext_lazy as _

from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem

menu = PluginMenu(
    label=_('Import'),
    icon_class='mdi mdi-table-arrow-right',
    groups=(
        (_('Import'), (
            PluginMenuItem(
                link='plugins:netbox_import:import_new',
                link_text=_('New Import'),
                permissions=['netbox_import.add_import'],
            ),
            PluginMenuItem(
                link='plugins:netbox_import:import_list',
                link_text=_('Imports'),
                permissions=['netbox_import.view_import'],
                buttons=(
                    PluginMenuButton(
                        link='plugins:netbox_import:import_new',
                        title=_('New Import'),
                        icon_class='mdi mdi-plus-thick',
                        permissions=['netbox_import.add_import'],
                    ),
                ),
            ),
        )),
        (_('Setup'), (
            PluginMenuItem(
                link='plugins:netbox_import:savedmatch_list',
                link_text=_('Saved Matches'),
                permissions=['netbox_import.view_savedmatch'],
            ),
        )),
    ),
)
