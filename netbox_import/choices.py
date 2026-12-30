"""Statuses of imports and of their rows."""
from django.utils.translation import gettext_lazy as _

from utilities.choices import ChoiceSet


class ImportStatusChoices(ChoiceSet):
    DRAFT = 'draft'
    CHECKING = 'checking'
    IMPORTING = 'importing'
    PARTIAL = 'partial'
    WAITING = 'waiting'
    RETURNED = 'returned'
    REJECTED = 'rejected'
    WITHDRAWN = 'withdrawn'
    IMPORTED = 'imported'
    UNDOING = 'undoing'
    UNDONE = 'undone'
    FAILED = 'failed'

    CHOICES = (
        (DRAFT, _('Not imported'), 'cyan'),
        (CHECKING, _('Checking'), 'blue'),
        (IMPORTING, _('Importing'), 'blue'),
        (PARTIAL, _('Incomplete'), 'yellow'),
        (WAITING, _('Waiting for approval'), 'yellow'),
        (RETURNED, _('Sent back'), 'yellow'),
        (REJECTED, _('Rejected'), 'red'),
        (WITHDRAWN, _('Withdrawn'), 'gray'),
        (IMPORTED, _('Imported'), 'green'),
        (UNDOING, _('Undoing'), 'blue'),
        (UNDONE, _('Undone'), 'gray'),
        (FAILED, _('Failed'), 'red'),
    )

    #: Something runs in the background: nothing about the import may change.
    BUSY = (CHECKING, IMPORTING, UNDOING)


class RowStateChoices(ChoiceSet):
    UNCHECKED = 'unchecked'
    NEW = 'new'
    CHANGE = 'change'
    SAME = 'same'
    PROBLEM = 'problem'
    SKIPPED = 'skipped'
    IMPORTED = 'imported'
    WAITING = 'waiting'
    RETURNED = 'returned'
    REJECTED = 'rejected'
    WITHDRAWN = 'withdrawn'

    CHOICES = (
        (UNCHECKED, _('Not checked'), 'gray'),
        (NEW, _('New'), 'green'),
        (CHANGE, _('Change'), 'blue'),
        (SAME, _('No change'), 'gray'),
        (PROBLEM, _('Problem'), 'red'),
        (SKIPPED, _('Skipped'), 'gray'),
        (IMPORTED, _('Imported'), 'green'),
        (WAITING, _('Waiting for approval'), 'yellow'),
        (RETURNED, _('Sent back'), 'yellow'),
        (REJECTED, _('Rejected'), 'red'),
        (WITHDRAWN, _('Withdrawn'), 'gray'),
    )

    #: Rows an import would write.
    READY = (NEW, CHANGE)
    #: Rows whose change requests are open.
    UNDECIDED = (WAITING, RETURNED)
    #: Rows whose changes were not approved. Only withdrawn ones can be opened again.
    DECLINED = (REJECTED, WITHDRAWN)
    #: Rows that are finished. They are not checked again.
    DONE = (IMPORTED, *UNDECIDED, *DECLINED)
