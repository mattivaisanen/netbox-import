"""
Import devices, virtual machines, IP addresses and more from Excel and CSV files.

A file becomes rows (readers.py), its columns are matched to NetBox fields
(columns.py), the rows are checked with NetBox's own import forms and saved
(runner.py), and an import can be undone (undo.py). See DEVELOPER.md.
"""
from netbox.plugins import PluginConfig


class NetBoxImportConfig(PluginConfig):
    name = 'netbox_import'
    verbose_name = 'Import'
    description = 'Import devices, virtual machines, IP addresses and more into NetBox from Excel and CSV files.'
    version = '0.13.0'
    author = 'Matti'
    base_url = 'import'
    # Only claim what is tested (.github/workflows/test.yml).
    min_version = '4.7.0'

    default_settings = {
        # Largest file accepted, in megabytes.
        'max_upload_mb': 10,
        # Most rows accepted from one sheet.
        'max_rows': 5000,
        # Files with more rows than this are checked and imported by NetBox's background worker.
        'background_rows': 50,
        # Longest a background check, import or undo may take, in seconds.
        'job_timeout': 3600,
        # Imports older than this many days are deleted, with the rows of their file. 0 keeps them all.
        'retention_days': 90,
        # Import buttons and menu icons of NetBox open this plugin instead of NetBox's own import page.
        'replace_netbox_import': True,
    }

    menu = 'navigation.menu'
    middleware = ['netbox_import.middleware.ImportPageMiddleware']

    def ready(self):
        super().ready()
        # Imported to register the settings check and the daily job.
        from . import jobs, settings  # noqa: F401


config = NetBoxImportConfig
