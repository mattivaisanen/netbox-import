"""
Remove what would break NetBox pages once this plugin is gone. Run it while
the plugin is still installed, right before taking it out of PLUGINS.

NetBox keeps rows about the plugin's own records, such as background jobs and
saved table settings. A page that lists such a row fails once the plugin's
models are gone. This deletes those rows, and takes the plugin's object types
off permissions, saved filters and the like.

Everything that was imported is ordinary NetBox data and stays. The plugin's
own tables are left alone too; `migrate netbox_import zero` removes those.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from core.models import Job, ObjectChange
from extras.models import (
    Bookmark,
    CachedValue,
    CustomField,
    CustomLink,
    EventRule,
    ExportTemplate,
    ImageAttachment,
    JournalEntry,
    Notification,
    SavedFilter,
    Subscription,
    TableConfig,
    Tag,
    TaggedItem,
)
from users.models import ObjectPermission

APP_LABEL = 'netbox_import'


def _rows():
    """Rows in NetBox's own tables that point at this plugin's objects."""
    ours = {'object_type__app_label': APP_LABEL}
    return {
        'notifications': Notification.objects.filter(**ours),
        'bookmarks': Bookmark.objects.filter(**ours),
        'subscriptions': Subscription.objects.filter(**ours),
        'changelog entries': ObjectChange.objects.filter(
            Q(changed_object_type__app_label=APP_LABEL) | Q(related_object_type__app_label=APP_LABEL)
        ),
        'journal entries': JournalEntry.objects.filter(assigned_object_type__app_label=APP_LABEL),
        'tag assignments': TaggedItem.objects.filter(content_type__app_label=APP_LABEL),
        'image attachments': ImageAttachment.objects.filter(**ours),
        'saved table configs': TableConfig.objects.filter(**ours),
        'search index entries': CachedValue.objects.filter(**ours),
        'background jobs': Job.objects.filter(**ours),
    }


def _object_type_users():
    """
    NetBox objects limited to object types, offered on any of this plugin's.
    Each gets this plugin's types removed; the ones left with no object type
    at all were only about this plugin and are deleted.
    """
    found = {}
    for label, model in (
        ('custom fields', CustomField), ('custom links', CustomLink), ('export templates', ExportTemplate),
        ('saved filters', SavedFilter), ('tags', Tag), ('event rules', EventRule), ('permissions', ObjectPermission),
    ):
        objects = list(model.objects.filter(object_types__app_label=APP_LABEL).distinct())
        if objects:
            found[label] = objects
    return found


def _only_ours(obj):
    return not obj.object_types.exclude(app_label=APP_LABEL).exists()


class Command(BaseCommand):
    help = (
        "Delete NetBox rows that point at this plugin's records, such as background jobs, and take its object types "
        'off permissions and the like, so that NetBox keeps working after the plugin is removed.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Only show what would be removed.')
        parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive',
                            help='Do not ask for confirmation.')

    def handle(self, *args, dry_run=False, interactive=True, **options):
        rows = _rows()
        users = _object_type_users()
        object_fields = list(CustomField.objects.filter(related_object_type__app_label=APP_LABEL))

        found = False
        for name, queryset in rows.items():
            if count := queryset.count():
                found = True
                self.stdout.write(f'{count} {name} for import records')
        for label, objects in users.items():
            found = True
            deleted = [str(obj) for obj in objects if _only_ours(obj)]
            kept = [str(obj) for obj in objects if not _only_ours(obj)]
            if kept:
                self.stdout.write(f'{label} to take import object types off: {", ".join(kept)}')
            if deleted:
                self.stdout.write(f'{label} only for import objects, to delete: {", ".join(deleted)}')
        if object_fields:
            found = True
            names = ', '.join(str(field) for field in object_fields)
            self.stdout.write(f'custom fields pointing at import records, to delete: {names}')

        if not found:
            self.stdout.write('Nothing to remove.')
        if dry_run or not found:
            return
        if interactive and input('Remove these? [y/N] ').strip().lower() not in ('y', 'yes'):
            self.stdout.write('Nothing removed.')
            return

        with transaction.atomic():
            for queryset in rows.values():
                queryset.delete()
            for objects in users.values():
                for obj in objects:
                    if _only_ours(obj):
                        obj.delete()
                    else:
                        obj.object_types.remove(*obj.object_types.filter(app_label=APP_LABEL))
            for field in object_fields:
                field.delete()
        self.stdout.write(self.style.SUCCESS(
            'Done. Now run "manage.py migrate netbox_import zero", take '
            'netbox_import out of PLUGINS and restart NetBox.'
        ))
