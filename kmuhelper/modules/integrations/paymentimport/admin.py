from django.contrib import admin
from django.urls import path, reverse
from django.utils.html import format_html_join
from django.utils.translation import gettext_lazy

from kmuhelper.modules.integrations.paymentimport import views
from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.overrides import CustomModelAdmin, CustomTabularInline

_ = gettext_lazy


class PaymentImportAdminEntryInline(CustomTabularInline):
    model = PaymentImportEntry
    verbose_name = _("Eintrag")
    verbose_name_plural = _("Einträge")
    extra = 0

    fields = (
        "status",
        "currency",
        "betrag",
        "ref",
        "order_id",
        "display_orders",
        "display_customers",
        "valuedate",
        "name",
        "iban",
        "additionalref",
    )
    readonly_fields = (
        "status",
        "order_id",
        "betrag",
        "display_orders",
        "display_customers",
    )
    ordering = ("ref",)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("orders", "customers")

    @admin.display(description=_("Bestellungen"))
    def display_orders(self, obj):
        orders = list(obj.orders.all())
        if not orders:
            return "-"
        return format_html_join(
            ", ",
            '<a href="{}">#{}</a>',
            ((reverse("admin:kmuhelper_order_change", args=[o.pk]), o.pk) for o in orders),
        )

    @admin.display(description=_("Kunden"))
    def display_customers(self, obj):
        customers = list(obj.customers.all())
        if not customers:
            return "-"
        return format_html_join(
            ", ",
            '<a href="{}">{}</a>',
            ((reverse("admin:kmuhelper_customer_change", args=[c.pk]), str(c)) for c in customers),
        )

    # Permissions

    NO_ADD = True
    NO_CHANGE = True
    NO_DELETE = True

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("kmuhelper.view_paymentimport") or request.user.has_perm(
            "kmuhelper.change_paymentimport"
        )


@admin.register(PaymentImport)
class PaymentImportAdmin(CustomModelAdmin):
    readonly_fields = (
        "time_imported",
        "data_msgid",
        "data_creationdate",
        "file_format",
        "file_version",
        "file_name",
    )

    fieldsets = [
        (_("Infos"), {"fields": ["is_processed", "time_imported", "notes"]}),
        (
            _("Datei & Daten"),
            {
                "fields": [
                    ("file_format", "file_version"),
                    "file_name",
                    "data_msgid",
                    "data_creationdate",
                ]
            },
        ),
    ]

    ordering = ("is_processed",)

    list_display = (
        "pkfill",
        "time_imported",
        "entrycount",
        "is_processed",
        "file_version",
        "data_msgid",
    )
    list_filter = ("is_processed", "file_format", "file_version")

    inlines = (PaymentImportAdminEntryInline,)

    save_on_top = True

    # Views

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name

        urls = super().get_urls()

        my_urls = [
            path(
                "upload/",
                self.admin_site.admin_view(views.upload),
                name="%s_%s_upload" % info,
            ),
            path(
                "<path:object_id>/process/",
                self.admin_site.admin_view(views.process),
                name="%s_%s_process" % info,
            ),
            path(
                "<path:object_id>/process/mark-paid/",
                self.admin_site.admin_view(views.mark_paid),
                name="%s_%s_mark_paid" % info,
            ),
            path(
                "<path:object_id>/process/set-status/",
                self.admin_site.admin_view(views.set_entry_status),
                name="%s_%s_set_status" % info,
            ),
        ]
        return my_urls + urls

    # Permissions

    def has_add_permission(self, request):
        return False


#


modeladmins = [
    (PaymentImport, PaymentImportAdmin),
]
