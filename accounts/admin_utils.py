"""Admin base classes shared by the accounts and details apps."""

from django.contrib import admin


class ReadOnlyAuditAdmin(admin.ModelAdmin):
    """Admin for audit rows an operator may inspect but never rewrite.

    Audit trails (site-configuration history, page-content history) are written
    by the application; adding, editing or deleting them from Django admin would
    falsify the record. ``audit_is_read_only`` documents that intent once, and a
    subclass can switch it off for a genuinely editable model.
    """

    audit_is_read_only = True

    def has_add_permission(self, request):
        return not self.audit_is_read_only

    def has_change_permission(self, request, obj=None):
        return not self.audit_is_read_only

    def has_delete_permission(self, request, obj=None):
        return not self.audit_is_read_only


class SingletonAdmin(admin.ModelAdmin):
    """Admin for the single configuration row the application reads.

    The row may be created once and edited afterwards, but deleting it would
    leave every request falling back to defaults.
    """

    allow_delete = False

    def has_delete_permission(self, request, obj=None):
        return self.allow_delete
