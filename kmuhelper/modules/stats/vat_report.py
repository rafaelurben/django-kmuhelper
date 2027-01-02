from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from kmuhelper.modules.main.models import Order, PaymentReceiver
from kmuhelper.modules.stats.forms import (
    ACCOUNTING_MODE_CHOICES,
    ACCOUNTING_MODE_VEREINBART,
    ACCOUNTING_MODE_VEREINNAHMT,
)
from kmuhelper.translations import langselect

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100")

PROBLEMATIC_ORDER_STATUSES = ("cancelled", "refunded", "failed", "trash")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _format_rate_label(rate: Decimal) -> str:
    # Show at least 1 decimal place (e.g. 8.1%, 0.0%, 2.6%)
    normalized = rate.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    text = f"{normalized:.2f}"
    if text.endswith("0"):
        text = text[:-1]
    return f"{text}%"


@dataclass
class ReportWarning:
    level: str  # "warning" | "info"
    message: str
    admin_url: str | None = None


@dataclass
class ProductSummaryRow:
    article_number: str
    item_type: str  # "Produkt" | "Kosten"
    name: str
    unit_price: Decimal
    skonto_percent: Decimal
    quantity: int
    vat_rate: Decimal
    net_sum: Decimal
    rate_sums: dict[Decimal, Decimal] = field(default_factory=dict)
    rate_cells: list[Decimal | None] = field(default_factory=list)

    @property
    def vat_rate_label(self) -> str:
        return _format_rate_label(self.vat_rate)

    @property
    def net_sum_rounded(self) -> Decimal:
        return _q2(self.net_sum)


@dataclass
class OrderSummaryRow:
    order_id: int
    order_pkfill: str
    customer_id: int | None
    invoice_date: date | None
    paid_on: date | None
    status_display: str
    cached_sum: Decimal
    paid_amount: Decimal | None
    skonto_percent: Decimal
    net_sum: Decimal
    rate_sums: dict[Decimal, Decimal] = field(default_factory=dict)
    rate_cells: list[Decimal | None] = field(default_factory=list)

    @property
    def net_sum_rounded(self) -> Decimal:
        return _q2(self.net_sum)


@dataclass
class TotalsSummary:
    net_total: Decimal
    vat_total: Decimal
    gross_total: Decimal
    net_by_rate: dict[Decimal, Decimal]
    vat_by_rate: dict[Decimal, Decimal]
    gross_by_rate: dict[Decimal, Decimal]
    vat_rates: list[Decimal] = field(default_factory=list)
    cached_sum_total: Decimal = ZERO
    paid_amount_total: Decimal = ZERO

    @property
    def net_total_rounded(self) -> Decimal:
        return _q2(self.net_total)

    @property
    def vat_total_rounded(self) -> Decimal:
        return _q2(self.vat_total)

    @property
    def gross_total_rounded(self) -> Decimal:
        return _q2(self.gross_total)

    @property
    def net_rate_cells(self) -> list[Decimal]:
        return [_q2(self.net_by_rate.get(r, ZERO)) for r in self.vat_rates]

    @property
    def vat_rate_cells(self) -> list[Decimal]:
        return [_q2(self.vat_by_rate.get(r, ZERO)) for r in self.vat_rates]

    @property
    def gross_rate_cells(self) -> list[Decimal]:
        return [_q2(self.gross_by_rate.get(r, ZERO)) for r in self.vat_rates]


@dataclass
class VatSalesReport:
    date_from: date
    date_to: date
    accounting_mode: str
    accounting_mode_label: str
    payment_receiver: PaymentReceiver | None
    generated_at: datetime
    vat_rates: list[Decimal]
    product_rows: list[ProductSummaryRow]
    order_rows: list[OrderSummaryRow]
    totals: TotalsSummary
    warnings: list[ReportWarning]

    @property
    def vat_rate_columns(self) -> list[tuple[Decimal, str]]:
        return [(rate, _format_rate_label(rate)) for rate in self.vat_rates]

    @property
    def order_count(self) -> int:
        return len(self.order_rows)


def _admin_order_changelist_url(params: dict) -> str:
    base = reverse("admin:kmuhelper_order_changelist")
    return f"{base}?{urlencode(params)}" if params else base


def _format_order_id_list(order_ids: list[int], limit: int = 10) -> str:
    shown = ", ".join(f"#{oid}" for oid in order_ids[:limit])
    if len(order_ids) > limit:
        shown += f", … (+{len(order_ids) - limit})"
    return shown


def _build_totals(
    vat_rates: list[Decimal],
    net_by_rate: dict[Decimal, Decimal],
    cached_sum_total: Decimal,
    paid_amount_total: Decimal,
) -> TotalsSummary:
    vat_by_rate: dict[Decimal, Decimal] = {}
    gross_by_rate: dict[Decimal, Decimal] = {}

    for rate in vat_rates:
        net = net_by_rate.get(rate, ZERO)
        vat = net * rate / HUNDRED
        vat_by_rate[rate] = vat
        gross_by_rate[rate] = net + vat

    net_total = sum((net_by_rate.get(r, ZERO) for r in vat_rates), ZERO)
    vat_total = sum((vat_by_rate[r] for r in vat_rates), ZERO)
    gross_total = net_total + vat_total

    return TotalsSummary(
        net_total=net_total,
        vat_total=vat_total,
        gross_total=gross_total,
        net_by_rate={r: net_by_rate.get(r, ZERO) for r in vat_rates},
        vat_by_rate=vat_by_rate,
        gross_by_rate=gross_by_rate,
        vat_rates=vat_rates,
        cached_sum_total=cached_sum_total,
        paid_amount_total=paid_amount_total,
    )


def build_vat_sales_report(
    date_from: date,
    date_to: date,
    accounting_mode: str = ACCOUNTING_MODE_VEREINNAHMT,
    payment_receiver: PaymentReceiver | None = None,
) -> VatSalesReport:
    """Compute the VAT sales report (both product/fee summary and per-order summary)."""
    # pylint: disable=too-many-branches
    generated_at = timezone.localtime(timezone.now())
    mode_labels = dict(ACCOUNTING_MODE_CHOICES)
    accounting_mode_label = str(mode_labels.get(accounting_mode, accounting_mode))

    base_qs = Order.objects.all()
    receiver_filter_params = {}
    if payment_receiver is not None:
        base_qs = base_qs.filter(payment_receiver=payment_receiver)
        receiver_filter_params["payment_receiver__id__exact"] = payment_receiver.pk

    if accounting_mode == ACCOUNTING_MODE_VEREINBART:
        orders_qs = base_qs.filter(
            invoice_date__gte=date_from,
            invoice_date__lte=date_to,
        ).order_by("invoice_date", "pk")
    else:
        orders_qs = base_qs.filter(
            is_paid=True,
            paid_on__gte=date_from,
            paid_on__lte=date_to,
        ).order_by("paid_on", "pk")

    orders = list(orders_qs.prefetch_related("orderitem_set", "orderfee_set"))

    # Collect warnings
    warnings: list[ReportWarning] = []

    missing_paid_on_count = base_qs.filter(is_paid=True, paid_on__isnull=True).count()
    if missing_paid_on_count:
        warnings.append(
            ReportWarning(
                level="warning",
                message=_(
                    "%(count)d bezahlte Bestellung(en) haben kein Zahlungsdatum (paid_on) und "
                    "können in der Abrechnung nach vereinnahmtem Entgelt nicht berücksichtigt werden."
                )
                % {"count": missing_paid_on_count},
                admin_url=_admin_order_changelist_url(
                    {"is_paid__exact": "1", "paid_on__isnull": "True", **receiver_filter_params}
                ),
            )
        )

    missing_paid_amount_total = base_qs.filter(is_paid=True, paid_amount__isnull=True).count()
    in_period_missing_paid_amount = sum(1 for o in orders if o.is_paid and o.paid_amount is None)
    if missing_paid_amount_total:
        if in_period_missing_paid_amount:
            msg = _(
                "%(total)d bezahlte Bestellung(en) (davon %(in_period)d im gewählten Zeitraum) "
                "haben keinen bezahlten Betrag (paid_amount). Für diese Bestellungen wird ohne "
                "Skonto bzw. mit dem Rechnungstotal gerechnet."
            ) % {
                "total": missing_paid_amount_total,
                "in_period": in_period_missing_paid_amount,
            }
        else:
            msg = _(
                "%(total)d bezahlte Bestellung(en) haben keinen bezahlten Betrag (paid_amount)."
            ) % {"total": missing_paid_amount_total}
        warnings.append(
            ReportWarning(
                level="warning",
                message=msg,
                admin_url=_admin_order_changelist_url(
                    {
                        "is_paid__exact": "1",
                        "paid_amount__isnull": "True",
                        **receiver_filter_params,
                    }
                ),
            )
        )

    if accounting_mode == ACCOUNTING_MODE_VEREINBART:
        missing_invoice_date_count = base_qs.filter(
            date__date__gte=date_from,
            date__date__lte=date_to,
            invoice_date__isnull=True,
        ).count()
        if missing_invoice_date_count:
            warnings.append(
                ReportWarning(
                    level="warning",
                    message=_(
                        "%(count)d Bestellung(en) mit Bestelldatum im gewählten Zeitraum haben "
                        "kein Rechnungsdatum (invoice_date) und wurden nicht berücksichtigt."
                    )
                    % {"count": missing_invoice_date_count},
                    admin_url=_admin_order_changelist_url(
                        {"invoice_date__isnull": "True", **receiver_filter_params}
                    ),
                )
            )

    problematic_status_ids: list[int] = []
    deviating_payment_ids: list[int] = []

    vat_rates_set: set[Decimal] = set()
    # Key: (type_sort, article_number, name, vat_rate, unit_price, skonto_percent)
    product_groups: dict[tuple, dict] = {}
    order_rows: list[OrderSummaryRow] = []
    total_net_by_rate: dict[Decimal, Decimal] = {}
    total_cached_sum = ZERO
    total_paid_amount = ZERO

    product_type_label = str(_("Produkt"))
    fee_type_label = str(_("Kosten"))

    for order in orders:
        if order.status in PROBLEMATIC_ORDER_STATUSES:
            problematic_status_ids.append(order.pk)

        skonto_percent, is_deviating = order.calc_skonto_info()
        if is_deviating:
            deviating_payment_ids.append(order.pk)

        # Gather all line entries (OrderItem + OrderFee)
        line_entries = []
        for item in order.orderitem_set.all():
            raw_net = Decimal(str(item.calc_subtotal()))
            vat_rate = _q2(Decimal(str(item.vat_rate)))
            discount = Decimal(str(item.discount))
            unit_price = _q2(Decimal(str(item.product_price)) * (HUNDRED - discount) / HUNDRED)
            line_entries.append(
                {
                    "type_sort": 0,
                    "item_type": product_type_label,
                    "article_number": item.article_number,
                    "name": langselect(item.name),
                    "vat_rate": vat_rate,
                    "unit_price": unit_price,
                    "quantity": item.quantity,
                    "raw_net": raw_net,
                }
            )

        for fee in order.orderfee_set.all():
            raw_net = Decimal(str(fee.calc_subtotal()))
            vat_rate = _q2(Decimal(str(fee.vat_rate)))
            discount = Decimal(str(fee.discount))
            unit_price = _q2(Decimal(str(fee.price)) * (HUNDRED - discount) / HUNDRED)
            line_entries.append(
                {
                    "type_sort": 1,
                    "item_type": fee_type_label,
                    "article_number": "",
                    "name": langselect(fee.name),
                    "vat_rate": vat_rate,
                    "unit_price": unit_price,
                    "quantity": 1,
                    "raw_net": raw_net,
                }
            )

        # Scaling factor:
        # - Option B in vereinnahmt mode when paid_amount is set: scale proportionally so
        #   sum(scaled_net * (1 + vat_rate/100)) == paid_amount exactly.
        # - Option A fallback in vereinbart mode or when paid_amount is None: apply nominal Skonto.
        exact_order_gross = sum(
            (e["raw_net"] * (Decimal("1") + e["vat_rate"] / HUNDRED) for e in line_entries),
            ZERO,
        )
        if (
            accounting_mode == ACCOUNTING_MODE_VEREINNAHMT
            and order.paid_amount is not None
            and exact_order_gross != ZERO
        ):
            scale_factor = Decimal(str(order.paid_amount)) / exact_order_gross
        else:
            scale_factor = (HUNDRED - skonto_percent) / HUNDRED

        order_net_sum = ZERO
        order_rate_sums: dict[Decimal, Decimal] = {}

        for entry in line_entries:
            vat_rate = entry["vat_rate"]
            vat_rates_set.add(vat_rate)

            scaled_net = entry["raw_net"] * scale_factor

            order_net_sum += scaled_net
            order_rate_sums[vat_rate] = order_rate_sums.get(vat_rate, ZERO) + scaled_net
            total_net_by_rate[vat_rate] = total_net_by_rate.get(vat_rate, ZERO) + scaled_net

            group_key = (
                entry["type_sort"],
                entry["article_number"],
                entry["name"],
                vat_rate,
                entry["unit_price"],
                skonto_percent,
            )
            if group_key not in product_groups:
                product_groups[group_key] = {
                    "article_number": entry["article_number"],
                    "item_type": entry["item_type"],
                    "name": entry["name"],
                    "unit_price": entry["unit_price"],
                    "skonto_percent": skonto_percent,
                    "quantity": 0,
                    "vat_rate": vat_rate,
                    "net_sum": ZERO,
                }
            product_groups[group_key]["quantity"] += entry["quantity"]
            product_groups[group_key]["net_sum"] += scaled_net

        cached_sum_dec = _q2(Decimal(str(order.cached_sum)))
        paid_amount_dec = (
            _q2(Decimal(str(order.paid_amount))) if order.paid_amount is not None else None
        )
        total_cached_sum += cached_sum_dec
        if paid_amount_dec is not None:
            total_paid_amount += paid_amount_dec

        order_rows.append(
            OrderSummaryRow(
                order_id=order.pk,
                order_pkfill=order.pkfill(),
                customer_id=order.customer_id,
                invoice_date=order.invoice_date,
                paid_on=order.paid_on,
                status_display=str(order.get_status_display()),
                cached_sum=cached_sum_dec,
                paid_amount=paid_amount_dec,
                skonto_percent=skonto_percent,
                net_sum=order_net_sum,
                rate_sums=order_rate_sums,
            )
        )

    if problematic_status_ids:
        warnings.append(
            ReportWarning(
                level="warning",
                message=_(
                    "%(count)d Bestellung(en) im gewählten Zeitraum haben den Status storniert, "
                    "rückerstattet, fehlgeschlagen oder gelöscht: %(ids)s"
                )
                % {
                    "count": len(problematic_status_ids),
                    "ids": _format_order_id_list(problematic_status_ids),
                },
            )
        )

    if deviating_payment_ids:
        warnings.append(
            ReportWarning(
                level="warning",
                message=_(
                    "%(count)d Bestellung(en) im gewählten Zeitraum haben einen bezahlten Betrag, "
                    "der weder dem Rechnungstotal noch einer Zahlungskondition entspricht (effektiver "
                    "Skonto wurde berechnet): %(ids)s"
                )
                % {
                    "count": len(deviating_payment_ids),
                    "ids": _format_order_id_list(deviating_payment_ids),
                },
            )
        )

    vat_rates = sorted(vat_rates_set)

    for ord_row in order_rows:
        ord_row.rate_cells = [
            _q2(ord_row.rate_sums[r]) if r in ord_row.rate_sums else None for r in vat_rates
        ]

    product_rows: list[ProductSummaryRow] = []
    for key in sorted(product_groups.keys()):
        g = product_groups[key]
        rate_sums = {g["vat_rate"]: g["net_sum"]}
        product_rows.append(
            ProductSummaryRow(
                article_number=g["article_number"],
                item_type=g["item_type"],
                name=g["name"],
                unit_price=g["unit_price"],
                skonto_percent=g["skonto_percent"],
                quantity=g["quantity"],
                vat_rate=g["vat_rate"],
                net_sum=g["net_sum"],
                rate_sums=rate_sums,
                rate_cells=[_q2(rate_sums[r]) if r in rate_sums else None for r in vat_rates],
            )
        )

    totals = _build_totals(
        vat_rates=vat_rates,
        net_by_rate=total_net_by_rate,
        cached_sum_total=total_cached_sum,
        paid_amount_total=total_paid_amount,
    )

    return VatSalesReport(
        date_from=date_from,
        date_to=date_to,
        accounting_mode=accounting_mode,
        accounting_mode_label=accounting_mode_label,
        payment_receiver=payment_receiver,
        generated_at=generated_at,
        vat_rates=vat_rates,
        product_rows=product_rows,
        order_rows=order_rows,
        totals=totals,
        warnings=warnings,
    )
