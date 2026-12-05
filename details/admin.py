from django import forms
from django.contrib import admin

from accounts.admin_utils import ReadOnlyAuditAdmin
from .models import (
    PageContentLog,
    Personnel, Activity, ProcessStep, Target, ExtensionProcess,
    SitePage, PageSection, HomeThrust, HomeSectionHeading, WorkflowPhase,
    SustainableDevelopmentGoal,
)

admin.site.register(Activity)


class PersonnelForm(forms.ModelForm):
    """Limits the "reports to" dropdown to people outside the person's branch."""

    class Meta:
        model = Personnel
        fields = ("name", "position", "group", "email", "photo", "supervisor", "order")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        supervisor_field = self.fields.get("supervisor")
        if supervisor_field is None:
            return
        from .hierarchy import descendant_ids

        instance = self.instance
        if instance and instance.pk:
            # Never the person themselves, and never anyone already below them —
            # the same loop the model refuses, kept off the list so it cannot be
            # picked by accident.
            supervisor_field.queryset = Personnel.objects.exclude(
                pk__in=[instance.pk, *descendant_ids(instance)]
            ).order_by("order", "pk")
        else:
            supervisor_field.queryset = Personnel.objects.order_by("order", "pk")
        supervisor_field.empty_label = "Nobody (top of the chart)"


@admin.register(Personnel)
class PersonnelAdmin(admin.ModelAdmin):
    """The team, listed the way the public section draws it."""

    form = PersonnelForm
    list_display = ("name", "position", "group", "supervisor", "reports_count", "order")
    list_filter = ("group",)
    search_fields = ("name", "position", "email")
    list_select_related = ("supervisor",)
    ordering = ("order", "id")

    @admin.display(description="direct reports")
    def reports_count(self, obj):
        """Counted in the queryset, not per row."""
        return getattr(obj, "_reports_count", obj.direct_reports.count())

    def get_queryset(self, request):
        from django.db.models import Count

        # Rows stay in chart order rather than grouped by band: the dashboard's
        # own roster lists the bands, and here the band is a column and a filter,
        # so a branch is not split across the two it spans.
        return super().get_queryset(request).annotate(_reports_count=Count("direct_reports"))

class ProcessStepForm(forms.ModelForm):
    """Limits the parent dropdown to steps of the same process."""

    class Meta:
        model = ProcessStep
        fields = ("parent", "order", "description")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        parent_field = self.fields.get("parent")
        if parent_field is None:
            return
        queryset = ProcessStep.objects.none()
        instance = self.instance
        if instance and instance.pk and instance.process_id:
            # Siblings only, and never the step itself or anything under it.
            queryset = ProcessStep.objects.filter(process_id=instance.process_id).exclude(
                pk__in=[instance.pk] + instance.descendant_ids()
            )
        parent_field.queryset = queryset


class ProcessStepInline(admin.TabularInline):
    model = ProcessStep
    form = ProcessStepForm
    extra = 1
    ordering = ['order']
    fields = ('parent', 'order', 'description')

@admin.register(ExtensionProcess)
class ExtensionProcessAdmin(admin.ModelAdmin):
    list_display = ('title', 'order')
    ordering = ['order']
    inlines = [ProcessStepInline]

@admin.register(Target)
class TargetAdmin(admin.ModelAdmin):
    list_display = ('year', 'campus', 'metric', 'target', 'actual_total')
    list_filter = ('year', 'campus', 'metric')
    search_fields = ('campus',)
    ordering = ('-year', 'campus', 'metric')

class PageSectionInline(admin.StackedInline):
    model = PageSection
    extra = 0
    ordering = ['order', 'id']


@admin.register(SitePage)
class SitePageAdmin(admin.ModelAdmin):
    list_display = ('title', 'slug', 'is_published', 'updated_at')
    list_filter = ('is_published',)
    search_fields = ('title', 'hero_heading')
    inlines = [PageSectionInline]


@admin.register(PageSection)
class PageSectionAdmin(admin.ModelAdmin):
    list_display = ('heading', 'page', 'layout', 'is_visible', 'order')
    list_filter = ('page', 'layout', 'is_visible')
    search_fields = ('heading', 'subheading')
    ordering = ('page', 'order', 'id')


@admin.register(HomeThrust)
class HomeThrustAdmin(admin.ModelAdmin):
    list_display = ('title', 'color_class', 'is_visible', 'order')
    list_filter = ('is_visible',)
    search_fields = ('title', 'description')
    ordering = ('order', 'id')


@admin.register(SustainableDevelopmentGoal)
class SustainableDevelopmentGoalAdmin(admin.ModelAdmin):
    """The goals behind the SDG block and the proposal checklist."""
    list_display = ('code', 'title', 'is_visible', 'order')
    list_filter = ('is_visible',)
    search_fields = ('code', 'title', 'summary')
    ordering = ('order', 'code')


@admin.register(HomeSectionHeading)
class HomeSectionHeadingAdmin(admin.ModelAdmin):
    list_display = ('section', 'heading', 'subtitle', 'is_visible', 'order')
    list_filter = ('is_visible',)
    ordering = ('order', 'id')


@admin.register(WorkflowPhase)
class WorkflowPhaseAdmin(admin.ModelAdmin):
    list_display = ('label', 'key', 'weight_percent', 'is_visible', 'order')
    list_filter = ('is_visible',)
    ordering = ('order', 'id')


@admin.register(PageContentLog)
class PageContentLogAdmin(ReadOnlyAuditAdmin):
    """Read-only audit trail (edits are made from the Admin Dashboard)."""
    list_display = ('created_at', 'action', 'page_slug', 'target_label', 'summary', 'changed_by')
    list_filter = ('action', 'page_slug')
    search_fields = ('summary', 'target_label', 'page_slug')
    date_hierarchy = 'created_at'
    readonly_fields = ('action', 'page_slug', 'section_id', 'target_label',
                       'summary', 'before', 'after', 'changed_by', 'created_at')
