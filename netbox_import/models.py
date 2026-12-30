"""
The plugin's own records.

None of them is a NetBoxModel, on purpose: they are bookkeeping, not network
data. Approval plugins hold back changes to every NetBoxModel, and recording
that an import ran must not need approval. What an import writes are ordinary
NetBox objects, which go through all of NetBox's usual checks.
"""
from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from core.choices import JobStatusChoices
from utilities.querysets import RestrictedQuerySet

from .choices import ImportStatusChoices, RowStateChoices


class Import(models.Model):
    """One file (or pasted cells) on its way into NetBox."""
    name = models.CharField(verbose_name=_('file'), max_length=255)
    #: What the rows are, for example dcim.device. Null until step 1 is done.
    object_type = models.ForeignKey(
        to='contenttypes.ContentType', on_delete=models.CASCADE, related_name='+', null=True, blank=True,
        verbose_name=_('type'),
    )
    status = models.CharField(
        verbose_name=_('status'), max_length=20, choices=ImportStatusChoices, default=ImportStatusChoices.DRAFT,
    )
    user = models.ForeignKey(
        to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name='+', null=True, blank=True,
        verbose_name=_('user'),
    )
    created = models.DateTimeField(verbose_name=_('created'), auto_now_add=True)
    imported = models.DateTimeField(verbose_name=_('imported'), null=True, blank=True)
    sheet = models.CharField(verbose_name=_('sheet'), max_length=255, blank=True)
    #: The cells of every sheet, as text. Kept, so that the other sheets can be imported later.
    sheets = models.JSONField(default=list, blank=True)
    #: Column names of the selected sheet, in file order.
    headers = models.JSONField(default=list, blank=True)
    #: The answers of step 2 (see default_options() in views/columns.py).
    options = models.JSONField(default=dict, blank=True)
    #: Fixes made in step 3, in the order they were made (see fixes.py).
    fixes = models.JSONField(default=list, blank=True)
    #: Outcome of the last check: groups of problems and notes.
    check_result = models.JSONField(default=dict, blank=True)
    #: The user whose permissions the last check used.
    checked_by = models.ForeignKey(
        to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name='+', null=True, blank=True,
    )
    #: False when a fix has been made that no check has seen yet.
    is_checked = models.BooleanField(default=False)
    #: Change log request IDs of everything this import has written.
    request_ids = models.JSONField(default=list, blank=True)
    #: The background job that works on this import, if any.
    job = models.ForeignKey(
        to='core.Job', on_delete=models.SET_NULL, related_name='+', null=True, blank=True,
    )
    #: Why rows were sent back for changes: [{'by', 'comment'}]. Shown until they are imported again.
    review = models.JSONField(default=list, blank=True)
    error = models.TextField(verbose_name=_('error'), blank=True)

    objects = RestrictedQuerySet.as_manager()

    class Meta:
        ordering = ('-created', '-pk')
        verbose_name = _('import')
        verbose_name_plural = _('imports')

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('plugins:netbox_import:import', args=[self.pk])

    def get_status_color(self):
        return ImportStatusChoices.colors.get(self.status)

    @property
    def is_busy(self):
        return self.status in ImportStatusChoices.BUSY

    @property
    def is_checking_again(self):
        """True while a job checks the rows again. The user can keep working, unlike during the first check."""
        return not self.is_busy and self.job is not None and self.job.status in JobStatusChoices.ENQUEUED_STATE_CHOICES

    def save_change(self, *fields):
        """
        Save these fields after the user has changed something that a check must
        see. A check that is running has not seen it. Without its job here, it stops.
        """
        self.is_checked, self.job, self.error = False, None, ''
        self.save(update_fields=[*fields, 'is_checked', 'job', 'error'])

    @property
    def has_written(self):
        """True once some rows are in NetBox and have not been undone."""
        return bool(self.request_ids)

    @property
    def model(self):
        return self.object_type.model_class() if self.object_type_id else None


class ImportRow(models.Model):
    """One row of the file."""
    parent = models.ForeignKey(to=Import, on_delete=models.CASCADE, related_name='rows')
    #: Row number in the file, starting from 1, as a spreadsheet shows it.
    number = models.PositiveIntegerField()
    #: The cells as text, in the order of Import.headers.
    values = models.JSONField(default=list)
    #: Values typed in Edit Row: {field: text}.
    edits = models.JSONField(default=dict, blank=True)
    skip = models.BooleanField(default=False)
    state = models.CharField(max_length=20, choices=RowStateChoices, default=RowStateChoices.UNCHECKED)
    #: Fingerprint of the values that the last check used.
    checked = models.CharField(max_length=64, blank=True)
    #: Keys of the problem groups this row belongs to, with the fields they are about.
    problems = models.JSONField(default=list, blank=True)
    #: What the page shows for this row: {field: {'text', 'old', 'note'}}.
    preview = models.JSONField(default=dict, blank=True)
    #: The object this row became or changed, once imported.
    object_id = models.PositiveBigIntegerField(null=True, blank=True)
    #: IDs of the change requests of this row, when its changes needed approval (see approvals.py).
    requests = models.JSONField(default=list, blank=True)

    objects = RestrictedQuerySet.as_manager()

    class Meta:
        ordering = ('number', 'pk')
        indexes = [models.Index(fields=('parent', 'state'))]
        verbose_name = _('import row')
        verbose_name_plural = _('import rows')

    def __str__(self):
        return f'{self.parent}: {self.number}'

    def get_state_color(self):
        return RowStateChoices.colors.get(self.state)


class SavedMatch(models.Model):
    """Column matches and value fixes of an earlier import, used again for files with the same columns."""
    name = models.CharField(verbose_name=_('name'), max_length=100)
    object_type = models.ForeignKey(
        to='contenttypes.ContentType', on_delete=models.CASCADE, related_name='+', verbose_name=_('type'),
    )
    user = models.ForeignKey(
        to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name='+', null=True, blank=True,
        verbose_name=_('user'),
    )
    #: Column names, simplified and sorted. A file with the same ones is recognized.
    signature = models.JSONField(default=list)
    #: {column name: field}
    columns = models.JSONField(default=dict)
    #: The other answers of step 2.
    options = models.JSONField(default=dict, blank=True)
    #: Value fixes: [{'field', 'value', 'to', 'text'}]
    values = models.JSONField(default=list, blank=True)
    last_used = models.DateTimeField(verbose_name=_('last used'))

    objects = RestrictedQuerySet.as_manager()

    class Meta:
        ordering = ('name', 'pk')
        verbose_name = _('saved match')
        verbose_name_plural = _('saved matches')

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('plugins:netbox_import:savedmatch_edit', args=[self.pk])
