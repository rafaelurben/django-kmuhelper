from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from kmuhelper.decorators import require_all_kmuhelper_perms, require_object
from kmuhelper.modules.integrations.paymentimport.forms import CamtUploadForm
from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.modules.main.models import Order

_ = gettext_lazy

ALLOWED_MANUAL_STATUSES = {
    PaymentImportEntry.ProcessingStatus.IGNORED,
    PaymentImportEntry.ProcessingStatus.UNPROCESSED,
}


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _resolve_import_and_entry(object_id, entry_id_raw):
    """Look up a PaymentImport and its child PaymentImportEntry, or return a JSON error response."""
    import_id = _parse_int(object_id)
    payment_import = (
        PaymentImport.objects.filter(pk=import_id).first() if import_id is not None else None
    )
    if payment_import is None:
        return None, JsonResponse({"error": "Payment import not found"}, status=404)

    entry_id = _parse_int(entry_id_raw)
    if entry_id is None:
        return None, JsonResponse({"error": "Missing or invalid entry_id"}, status=400)

    entry = PaymentImportEntry.objects.filter(pk=entry_id, parent=payment_import).first()
    if entry is None:
        return None, JsonResponse({"error": "Payment import entry not found"}, status=404)

    return entry, None


def _parse_paid_fields(request):
    """Parse optional paid_on and paid_amount POST fields, returning (values, error_response)."""
    paid_on_val = None
    paid_on_raw = request.POST.get("paid_on")
    if paid_on_raw:
        try:
            paid_on_val = date.fromisoformat(paid_on_raw)
        except ValueError:
            return None, JsonResponse({"error": "Invalid paid_on date format"}, status=400)

    paid_amount_val = None
    paid_amount_raw = request.POST.get("paid_amount")
    if paid_amount_raw not in (None, ""):
        try:
            paid_amount_val = float(paid_amount_raw)
        except ValueError:
            return None, JsonResponse({"error": "Invalid paid_amount value"}, status=400)

    return (paid_on_val, paid_amount_val), None


@login_required(login_url=reverse_lazy("admin:login"))
@require_all_kmuhelper_perms(["add_paymentimport"])
def upload(request):
    if request.method == "POST":
        form = CamtUploadForm(request.POST, request.FILES)
        if form.is_valid():
            return form.create_payment_import_and_redirect(request)
    else:
        form = CamtUploadForm()

    return render(
        request,
        "admin/kmuhelper/paymentimport/upload.html",
        {"form": form, "has_permission": True},
    )


@login_required(login_url=reverse_lazy("admin:login"))
@require_all_kmuhelper_perms(["change_paymentimport"])
@require_object(PaymentImport)
def process(request, obj):
    if request.method == "POST":
        obj.notes = request.POST.get("notes", "")
        if request.POST.get("action") == "save_notes":
            obj.save(update_fields=["notes"])
            messages.success(request, gettext("Notizen wurden gespeichert!"))
            return redirect(reverse("admin:kmuhelper_paymentimport_process", args=[obj.pk]))

        obj.is_processed = True
        obj.save(update_fields=["is_processed", "notes"])
        messages.success(request, gettext("Zahlungsimport wurde als verarbeitet markiert!"))
        return redirect(reverse("admin:kmuhelper_paymentimport_changelist"))

    if obj.is_processed:
        messages.warning(
            request,
            gettext("Achtung! Dieser Zahlungsimport wurde bereits als verarbeitet markiert!"),
        )

    ctx = obj.get_processing_context()
    return render(
        request,
        "admin/kmuhelper/paymentimport/process.html",
        {
            "has_permission": True,
            "original": obj,
            "data": ctx,
        },
    )


@login_required(login_url=reverse_lazy("admin:login"))
@require_POST
@require_all_kmuhelper_perms(["change_paymentimport", "change_order"])
def mark_paid(request, object_id):
    """Mark an order as paid and connect it to a payment import entry."""
    entry, error_response = _resolve_import_and_entry(object_id, request.POST.get("entry_id"))
    if error_response is not None:
        return error_response

    order_id = _parse_int(request.POST.get("order_id"))
    if order_id is None:
        return JsonResponse({"error": "Missing or invalid order_id"}, status=400)

    order = Order.objects.select_related("customer").filter(pk=order_id).first()
    if order is None:
        return JsonResponse({"error": "Order not found"}, status=404)

    paid_values, error_response = _parse_paid_fields(request)
    if error_response is not None:
        return error_response
    paid_on_val, paid_amount_val = paid_values

    with transaction.atomic():
        order.mark_as_paid(paid_on=paid_on_val, paid_amount=paid_amount_val)
        entry.orders.add(order)
        if order.customer is not None:
            entry.customers.add(order.customer)
        if entry.status != PaymentImportEntry.ProcessingStatus.AUTO_MATCHED:
            entry.status = PaymentImportEntry.ProcessingStatus.MANUAL_MATCHED
            entry.save(update_fields=["status"])

    return JsonResponse(
        {
            "success": True,
            "order_id": order.pk,
            "entry_id": entry.pk,
            "status": entry.status,
            "status_display": str(entry.get_status_display()),
        }
    )


@login_required(login_url=reverse_lazy("admin:login"))
@require_POST
@require_all_kmuhelper_perms(["change_paymentimport"])
def set_entry_status(request, object_id):
    """Set a payment import entry's status to ignored or unprocessed."""
    entry, error_response = _resolve_import_and_entry(object_id, request.POST.get("entry_id"))
    if error_response is not None:
        return error_response

    new_status = request.POST.get("status")
    if new_status not in ALLOWED_MANUAL_STATUSES:
        return JsonResponse({"error": "Invalid status"}, status=400)

    entry.status = new_status
    entry.save(update_fields=["status"])

    return JsonResponse(
        {
            "success": True,
            "entry_id": entry.pk,
            "status": entry.status,
            "status_display": str(entry.get_status_display()),
        }
    )
