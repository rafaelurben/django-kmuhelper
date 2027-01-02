from collections import Counter

from django.contrib import admin
from django.db import models, transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy

from kmuhelper.modules.main.models import Order
from kmuhelper.overrides import CustomModel
from kmuhelper.utils import formatprice

_ = gettext_lazy

AUTO_PROCESS_EXCLUDED_STATUSES = {"cancelled", "refunded", "failed", "trash"}


#############


class PaymentImport(CustomModel):
    PKFILL_WIDTH = 5

    time_imported = models.DateTimeField(
        verbose_name=_("Importiert am"),
        auto_now_add=True,
    )
    is_processed = models.BooleanField(
        verbose_name=_("Verarbeitet?"),
        default=False,
    )

    file_format = models.CharField(
        verbose_name=_("Dateiformat"),
        max_length=20,
        blank=True,
        default="",
    )
    file_version = models.CharField(
        verbose_name=_("Dateiversion"),
        max_length=50,
        blank=True,
        default="",
    )
    file_name = models.CharField(
        verbose_name=_("Dateiname"),
        max_length=255,
        blank=True,
        default="",
    )
    notes = models.TextField(
        verbose_name=_("Notizen"),
        blank=True,
        default="",
    )

    data_msgid = models.CharField(
        verbose_name=_("Nachrichtenid"),
        max_length=50,
    )
    data_creationdate = models.DateTimeField(verbose_name=_("Erstellt am"))

    # Display

    @admin.display(description=_("Anzahl Einträge"))
    def entrycount(self):
        if hasattr(self, "entries"):
            return self.entries.count()
        return None

    @admin.display(description=_("Zahlungsimport"))
    def __str__(self):
        return f"{self.time_imported} ({self.pk})"

    # Methods

    def auto_process_entries(self) -> int:
        """Automatically match and mark paid unambiguous, non-duplicate perfect matches.

        Returns the number of entries automatically processed.
        """
        auto_count = 0
        with transaction.atomic():
            entries = list(self.entries.all())
            oid_counts = Counter(oid for entry in entries if (oid := entry.order_id()) is not None)

            for entry in entries:
                if entry.status != PaymentImportEntry.ProcessingStatus.UNPROCESSED:
                    continue

                oid = entry.order_id()
                if oid is None or oid_counts[oid] != 1:
                    continue

                order = Order.objects.select_related("customer").filter(pk=oid).first()
                if order is None:
                    continue

                if order.is_paid or order.status in AUTO_PROCESS_EXCLUDED_STATUSES:
                    continue

                if not (
                    entry.currency == "CHF"
                    and order.is_correct_payment(entry.amount, entry.valuedate)
                ):
                    continue

                has_related = (
                    PaymentImportEntry.objects.filter(
                        Q(
                            amount=entry.amount,
                            currency=entry.currency,
                            iban=entry.iban,
                            ref=entry.ref,
                        )
                        | Q(orders=order)
                    )
                    .exclude(pk=entry.pk)
                    .exists()
                )
                if has_related:
                    continue

                order.mark_as_paid(paid_on=entry.valuedate, paid_amount=entry.amount)
                entry.orders.add(order)
                if order.customer is not None:
                    entry.customers.add(order.customer)
                entry.status = PaymentImportEntry.ProcessingStatus.AUTO_MATCHED
                entry.save(update_fields=["status"])
                auto_count += 1

        return auto_count

    def get_processing_context(self):
        context = {
            "processed": [],
            "unknown": [],
            "notfound": [],
            "ready": [],
            "alreadypaid": [],
            "unclear": [],
        }
        entries = (
            self.entries.prefetch_related("orders__customer", "customers").order_by("ref").all()
        )
        for entry in entries:
            oid = entry.order_id()
            data = {
                "payment": entry,
                "id": oid,
            }

            if entry.is_processed:
                linked_orders = list(entry.orders.all())
                data["orders"] = linked_orders
                data["customers"] = list(entry.customers.all())
                if len(linked_orders) == 1:
                    data["order"] = linked_orders[0]
                context["processed"].append(data)
                continue

            if oid is None:
                context["unknown"].append(data)
                continue

            order = Order.objects.select_related("customer").filter(pk=oid).first()

            related_filter = Q(
                amount=entry.amount,
                currency=entry.currency,
                iban=entry.iban,
                ref=entry.ref,
            )
            if order is not None:
                related_filter |= Q(orders=order)

            relatedpayments = (
                PaymentImportEntry.objects.filter(related_filter)
                .exclude(pk=entry.pk)
                .distinct()
                .order_by("valuedate")
            )
            if relatedpayments.exists():
                data["relatedpayments"] = list(relatedpayments)

            if order is None:
                context["notfound"].append(data)
                continue

            data["order"] = order

            if entry.currency == "CHF" and order.is_correct_payment(entry.amount, entry.valuedate):
                if order.is_paid:
                    context["alreadypaid"].append(data)
                else:
                    context["ready"].append(data)
            else:
                if order.customer:
                    data["samecustomerorders"] = order.customer.orders.exclude(id=order.id).filter(
                        is_paid=False
                    )
                context["unclear"].append(data)
        return context

    class Meta:
        verbose_name = _("Zahlungsimport")
        verbose_name_plural = _("Zahlungsimporte")

    ADMIN_ICON = "fa-solid fa-file-import"


class PaymentImportEntry(models.Model):
    class ProcessingStatus(models.TextChoices):
        UNPROCESSED = "unprocessed", _("Unverarbeitet")
        AUTO_MATCHED = "auto_matched", _("Automatisch zugeordnet")
        MANUAL_MATCHED = "manual_matched", _("Manuell zugeordnet")
        IGNORED = "ignored", _("Ignoriert")

    parent = models.ForeignKey(
        to="PaymentImport",
        on_delete=models.CASCADE,
        related_name="entries",
    )

    status = models.CharField(
        verbose_name=_("Status"),
        max_length=20,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.UNPROCESSED,
    )
    orders = models.ManyToManyField(
        to="Order",
        verbose_name=_("Bestellungen"),
        related_name="payment_import_entries",
        blank=True,
    )
    customers = models.ManyToManyField(
        to="Customer",
        verbose_name=_("Kunden"),
        related_name="payment_import_entries",
        blank=True,
    )

    ref = models.CharField(
        verbose_name=_("Referenznummer"),
        max_length=50,
        default="",
    )
    additionalref = models.CharField(
        verbose_name=_("Zusätzliche Referenz"),
        max_length=250,
        default="",
    )
    iban = models.CharField(
        verbose_name=_("IBAN"),
        max_length=34,
        default="",
    )
    name = models.CharField(
        verbose_name=_("Name"),
        max_length=250,
        default="",
    )

    valuedate = models.DateField(
        verbose_name=_("Valuta"),
        null=True,
    )

    amount = models.FloatField(
        verbose_name=_("Betrag"),
    )
    currency = models.CharField(
        verbose_name=_("Währung"),
        max_length=10,
    )

    @property
    def is_processed(self) -> bool:
        return self.status != self.ProcessingStatus.UNPROCESSED

    @admin.display(description=_("Betrag"), ordering="amount")
    def betrag(self):
        return formatprice(self.amount)

    @admin.display(description=_("ID"), ordering="ref")
    def order_id(self):
        ref = str(self.ref)
        if len(ref) == 27 and ref.isdigit() and ref[-5:-1] == "0000":
            oid = ref[:-5].lstrip("0")
            return oid or None
        return None

    @admin.display(description=_("Eintrag"))
    def __str__(self):
        return f"{self.currency} {self.amount} - {self.order_id()} - {self.name} ({self.pk})"

    class Meta:
        verbose_name = _("Zahlungsimport-Eintrag")
        verbose_name_plural = _("Zahlungsimport-Einträge")
        default_permissions = ()

    objects = models.Manager()
