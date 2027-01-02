"""
Tests for MWST-Abrechnung (Verkauf), Excel export, and automated payment fields.
"""

import io
import zipfile
from datetime import date, datetime
from decimal import Decimal

from django.conf import settings
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.modules.integrations.woocommerce.api.orders import WCOrdersAPI
from kmuhelper.modules.main.admin import OrderAdmin
from kmuhelper.modules.main.models import (
    ContactPerson,
    Customer,
    Order,
    OrderFee,
    OrderItem,
    PaymentReceiver,
)
from kmuhelper.modules.stats.forms import (
    ACCOUNTING_MODE_VEREINBART,
    ACCOUNTING_MODE_VEREINNAHMT,
)
from kmuhelper.modules.stats.vat_export import build_vat_sales_xlsx
from kmuhelper.modules.stats.vat_report import build_vat_sales_report

User = get_user_model()


class VatSalesReportTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(
            name="Test Contact", phone="+41 00 000 00 00", email="contact@example.com"
        )
        self.receiver_a = PaymentReceiver.objects.create(
            internal_name="Firma A",
            swiss_uid="CHE-116.281.710",
            invoice_name="Firma A AG",
            invoice_street="Musterstrasse",
            invoice_postcode="3000",
            invoice_city="Bern",
        )
        self.receiver_b = PaymentReceiver.objects.create(
            internal_name="Firma B",
            invoice_name="Firma B GmbH",
            invoice_street="Nebenstrasse",
            invoice_postcode="8000",
            invoice_city="Zürich",
        )
        self.customer = Customer.objects.create(
            first_name="Erika",
            last_name="Musterfrau-Geheim",
            company="Geheimfirma AG",
            email="secret@geheimfirma.ch",
            addr_billing_first_name="Erika",
            addr_billing_last_name="Musterfrau-Geheim",
            addr_billing_company="Geheimfirma AG",
            addr_billing_address_1="Geheimweg 99",
            addr_billing_postcode="3000",
            addr_billing_city="Bern",
        )

        self.user = User.objects.create_user(
            username="admin", password="secret", is_staff=True, is_superuser=True
        )
        self.client = Client()
        self.client.cookies.load({settings.LANGUAGE_COOKIE_NAME: "de"})
        self.client.force_login(self.user)

    def _create_order(
        self,
        *,
        items=None,
        fees=None,
        is_paid=True,
        paid_on=date(2026, 2, 15),
        paid_amount=None,
        invoice_date=date(2026, 2, 1),
        payment_conditions="2:10;0:30",
        status="completed",
        payment_receiver=None,
        customer=None,
        order_date=None,
    ):
        order = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=payment_receiver or self.receiver_a,
            customer=customer,
            is_paid=is_paid,
            paid_on=paid_on,
            invoice_date=invoice_date,
            payment_conditions=payment_conditions,
            status=status,
        )
        if order_date is not None:
            Order.objects.filter(pk=order.pk).update(date=order_date)
            order.refresh_from_db()

        for item_kwargs in items or []:
            OrderItem.objects.create(order=order, **item_kwargs)
        for fee_kwargs in fees or []:
            OrderFee.objects.create(order=order, **fee_kwargs)

        order.second_save()
        if paid_amount is not None:
            order.paid_amount = paid_amount
            order.save()
        return order

    # --- Automated payment population ---

    def test_mark_as_paid_action_populates_paid_on_and_paid_amount(self):
        order = self._create_order(
            items=[
                {"article_number": "A1", "name": "Prod", "product_price": 100.0, "vat_rate": 8.1}
            ],
            is_paid=False,
            paid_on=None,
            paid_amount=None,
        )
        factory = RequestFactory()
        request = factory.post("/")
        request.user = self.user
        setattr(request, "session", "session")
        setattr(request, "_messages", FallbackStorage(request))

        model_admin = OrderAdmin(Order, AdminSite())
        model_admin.mark_as_paid(request, Order.objects.filter(pk=order.pk))

        order.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertEqual(order.paid_on, timezone.localdate())
        self.assertEqual(order.paid_amount, order.cached_sum)

    def test_paymentimport_mark_paid_accepts_and_defaults_paid_fields(self):
        order1 = self._create_order(
            items=[
                {"article_number": "A1", "name": "Prod", "product_price": 100.0, "vat_rate": 8.1}
            ],
            is_paid=False,
            paid_on=None,
            paid_amount=None,
        )
        order2 = self._create_order(
            items=[
                {"article_number": "A1", "name": "Prod", "product_price": 50.0, "vat_rate": 8.1}
            ],
            is_paid=False,
            paid_on=None,
            paid_amount=None,
        )
        payment_import = PaymentImport.objects.create(
            data_msgid="VAT-MARK-PAID-1",
            data_creationdate=timezone.now(),
        )
        entry1 = PaymentImportEntry.objects.create(
            parent=payment_import,
            amount=105.95,
            currency="CHF",
        )
        entry2 = PaymentImportEntry.objects.create(
            parent=payment_import,
            amount=54.05,
            currency="CHF",
        )
        mark_paid_url = reverse("admin:kmuhelper_paymentimport_mark_paid", args=[payment_import.pk])

        # With explicit paid_on and paid_amount (PaymentImport flow)
        resp1 = self.client.post(
            mark_paid_url,
            {
                "entry_id": entry1.pk,
                "order_id": order1.pk,
                "paid_on": "2026-03-10",
                "paid_amount": "105.95",
            },
        )
        self.assertEqual(resp1.status_code, 200)
        order1.refresh_from_db()
        self.assertTrue(order1.is_paid)
        self.assertEqual(order1.paid_on, date(2026, 3, 10))
        self.assertEqual(order1.paid_amount, 105.95)

        # Without explicit params (fallback to today & cached_sum)
        resp2 = self.client.post(
            mark_paid_url,
            {"entry_id": entry2.pk, "order_id": order2.pk},
        )
        self.assertEqual(resp2.status_code, 200)
        order2.refresh_from_db()
        self.assertTrue(order2.is_paid)
        self.assertEqual(order2.paid_on, timezone.localdate())
        self.assertEqual(order2.paid_amount, order2.cached_sum)

        # Invalid date format rejected
        resp3 = self.client.post(
            mark_paid_url,
            {"entry_id": entry2.pk, "order_id": order2.pk, "paid_on": "not-a-date"},
        )
        self.assertEqual(resp3.status_code, 400)

    def test_woocommerce_sync_sets_paid_on_without_overwriting_existing(self):
        api = WCOrdersAPI(wcapi=None)
        wc_payload = {
            "id": 999,
            "status": "completed",
            "payment_method": "bacs",
            "date_paid": "2026-03-15T14:22:01",
            "date_created_gmt": "2026-03-14T10:00:00",
            "customer_id": 0,
            "customer_note": "",
            "order_key": "wc_order_test",
            "total": "108.10",
            "billing": {
                "first_name": "Max",
                "last_name": "Muster",
                "company": "",
                "address_1": "",
                "address_2": "",
                "city": "Bern",
                "state": "",
                "postcode": "3000",
                "country": "CH",
                "email": "",
                "phone": "",
            },
            "shipping": {
                "first_name": "Max",
                "last_name": "Muster",
                "company": "",
                "address_1": "",
                "address_2": "",
                "city": "Bern",
                "state": "",
                "postcode": "3000",
                "country": "CH",
            },
            "line_items": [
                {"product_id": 0, "quantity": 1, "subtotal": "100.00", "name": "Item", "sku": "S1"}
            ],
            "shipping_lines": [],
            "fee_lines": [],
            "coupon_lines": [],
        }

        created = api.create_object_from_data(wc_payload)
        self.assertTrue(created.is_paid)
        self.assertEqual(created.paid_on, date(2026, 3, 15))
        self.assertEqual(created.paid_amount, 108.10)

        # User manually changes paid_on and paid_amount in KMUHelper
        created.paid_on = date(2026, 3, 20)
        created.paid_amount = 105.95
        created.save()

        # Subsequent WooCommerce update must NOT overwrite existing paid_on or paid_amount
        wc_payload["date_paid"] = "2026-03-18T09:00:00"
        wc_payload["total"] = "108.10"
        api.update_object_from_data(created, wc_payload)
        created.refresh_from_db()
        self.assertEqual(created.paid_on, date(2026, 3, 20))
        self.assertEqual(created.paid_amount, 105.95)

        # If paid_on / paid_amount were None, WooCommerce update fills them in
        created.paid_on = None
        created.paid_amount = None
        created.save()
        api.update_object_from_data(created, wc_payload)
        created.refresh_from_db()
        self.assertEqual(created.paid_on, date(2026, 3, 18))
        self.assertEqual(created.paid_amount, 108.10)

    # --- VAT report calculations & grouping ---

    def test_option_b_vereinnahmt_reconciles_to_paid_amount_with_skonto(self):
        # 1x 10.00 @ 8.1% -> cached_sum = 10.80, 2% Skonto -> paid_amount = 10.60
        self._create_order(
            items=[
                {
                    "article_number": "W1",
                    "name": "[:de]Widget[:fr]Bidule[:]",
                    "product_price": 10.0,
                    "quantity": 1,
                    "vat_rate": 8.1,
                }
            ],
            paid_on=date(2026, 2, 10),
            paid_amount=10.60,
            payment_conditions="2:10;0:30",
        )

        report = build_vat_sales_report(
            date_from=date(2026, 1, 1),
            date_to=date(2026, 3, 31),
            accounting_mode=ACCOUNTING_MODE_VEREINNAHMT,
        )

        self.assertEqual(report.order_count, 1)
        self.assertEqual(len(report.product_rows), 1)
        row = report.product_rows[0]
        self.assertEqual(row.name, "Widget")
        self.assertEqual(row.skonto_percent, Decimal("2.00"))
        # Brutto total matches paid_amount (10.60) exactly
        self.assertEqual(report.totals.gross_total_rounded, Decimal("10.60"))
        self.assertEqual(report.totals.paid_amount_total, Decimal("10.60"))
        # Product sheet and order sheet net sums match identically
        self.assertEqual(report.product_rows[0].net_sum, report.order_rows[0].net_sum)
        self.assertEqual(report.warnings, [])

    def test_multi_rate_order_grouping_line_discount_and_fees(self):
        # Order 1: Product A (10.00, 10% line discount -> unit_price 9.00, qty 2 @ 8.1%)
        #          + Food item (20.00 @ 2.6%) + Shipping fee (8.00 @ 8.1%) + Coupon (-5.00 @ 8.1%)
        o1 = self._create_order(
            items=[
                {
                    "article_number": "A01",
                    "name": "Artikel A",
                    "product_price": 10.0,
                    "discount": 10.0,
                    "quantity": 2,
                    "vat_rate": 8.1,
                },
                {
                    "article_number": "F01",
                    "name": "Lebensmittel",
                    "product_price": 20.0,
                    "quantity": 1,
                    "vat_rate": 2.6,
                },
            ],
            fees=[
                {"name": "Versandkosten", "price": 8.0, "vat_rate": 8.1},
                {"name": "Coupon: SAVE5", "price": -5.0, "vat_rate": 8.1},
            ],
            paid_on=date(2026, 2, 1),
            payment_conditions="2:10;0:30",
        )
        o1.paid_amount = o1.cached_sum
        o1.save()

        # Order 2: Same Artikel A with raw price 9.00 and 0% discount -> same effective unit price 9.00!
        o2 = self._create_order(
            items=[
                {
                    "article_number": "A01",
                    "name": "Artikel A",
                    "product_price": 9.0,
                    "discount": 0.0,
                    "quantity": 3,
                    "vat_rate": 8.1,
                }
            ],
            paid_on=date(2026, 2, 20),
            payment_conditions="2:10;0:30",
        )
        o2.paid_amount = o2.cached_sum
        o2.save()

        report = build_vat_sales_report(
            date_from=date(2026, 1, 1),
            date_to=date(2026, 3, 31),
            accounting_mode=ACCOUNTING_MODE_VEREINNAHMT,
        )

        self.assertEqual(report.vat_rates, [Decimal("2.60"), Decimal("8.10")])
        # Artikel A from o1 (qty 2, eff price 9.00) and o2 (qty 3, eff price 9.00) merged into 1 row!
        art_a_rows = [r for r in report.product_rows if r.article_number == "A01"]
        self.assertEqual(len(art_a_rows), 1)
        self.assertEqual(art_a_rows[0].quantity, 5)
        self.assertEqual(art_a_rows[0].unit_price, Decimal("9.00"))

        # Fees present with negative coupon handled
        fee_rows = [r for r in report.product_rows if r.item_type == "Kosten"]
        self.assertEqual(len(fee_rows), 2)

        # Total gross reconciles to sum of paid_amount
        expected_paid = Decimal(str(o1.paid_amount)) + Decimal(str(o2.paid_amount))
        self.assertEqual(report.totals.gross_total_rounded, expected_paid.quantize(Decimal("0.01")))

    def test_vereinbart_mode_and_payment_receiver_filter(self):
        # Unpaid order invoiced in Q1 for receiver_a -> included in vereinbart, excluded in vereinnahmt
        self._create_order(
            items=[
                {"article_number": "U1", "name": "Unpaid", "product_price": 100.0, "vat_rate": 8.1}
            ],
            is_paid=False,
            paid_on=None,
            paid_amount=None,
            invoice_date=date(2026, 1, 15),
            payment_receiver=self.receiver_a,
        )
        # Paid order invoiced in Q1 for receiver_b -> excluded when filtering by receiver_a
        self._create_order(
            items=[
                {"article_number": "B1", "name": "Other", "product_price": 50.0, "vat_rate": 8.1}
            ],
            is_paid=True,
            paid_on=date(2026, 1, 20),
            paid_amount=54.05,
            invoice_date=date(2026, 1, 16),
            payment_receiver=self.receiver_b,
        )
        # Order created in Q1 without invoice_date -> triggers warning in vereinbart mode
        self._create_order(
            items=[
                {"article_number": "N1", "name": "NoInv", "product_price": 20.0, "vat_rate": 8.1}
            ],
            is_paid=False,
            paid_on=None,
            paid_amount=None,
            invoice_date=None,
            payment_receiver=self.receiver_a,
            order_date=timezone.make_aware(datetime(2026, 2, 1, 12, 0)),
        )

        report = build_vat_sales_report(
            date_from=date(2026, 1, 1),
            date_to=date(2026, 3, 31),
            accounting_mode=ACCOUNTING_MODE_VEREINBART,
            payment_receiver=self.receiver_a,
        )

        self.assertEqual(report.order_count, 1)
        self.assertEqual(report.totals.net_total_rounded, Decimal("100.00"))
        self.assertEqual(report.totals.vat_total_rounded, Decimal("8.10"))
        self.assertEqual(report.totals.gross_total_rounded, Decimal("108.10"))
        self.assertTrue(any("Rechnungsdatum" in w.message for w in report.warnings))

    def test_warnings_for_missing_paid_on_paid_amount_status_and_deviation(self):
        # Paid order missing paid_on and paid_amount
        self._create_order(
            items=[
                {"article_number": "X1", "name": "Missing", "product_price": 10.0, "vat_rate": 8.1}
            ],
            is_paid=True,
            paid_on=None,
            paid_amount=None,
        )
        # Paid order in period missing paid_amount, with refunded status
        self._create_order(
            items=[
                {"article_number": "X2", "name": "Refunded", "product_price": 20.0, "vat_rate": 8.1}
            ],
            is_paid=True,
            paid_on=date(2026, 2, 5),
            paid_amount=None,
            status="refunded",
        )
        # Paid order in period with deviating paid_amount
        self._create_order(
            items=[
                {"article_number": "X3", "name": "Dev", "product_price": 100.0, "vat_rate": 0.0}
            ],
            is_paid=True,
            paid_on=date(2026, 2, 6),
            paid_amount=91.0,
            payment_conditions="2:10;0:30",
        )

        report = build_vat_sales_report(
            date_from=date(2026, 1, 1),
            date_to=date(2026, 3, 31),
            accounting_mode=ACCOUNTING_MODE_VEREINNAHMT,
        )

        messages = [w.message for w in report.warnings]
        self.assertTrue(any("Zahlungsdatum" in m for m in messages))
        self.assertTrue(any("bezahlten Betrag" in m for m in messages))
        self.assertTrue(any("storniert" in m for m in messages))
        self.assertTrue(any("Zahlungskondition" in m for m in messages))

        # Verify all generated admin warning URLs return HTTP 200
        for warning in report.warnings:
            if warning.admin_url:
                resp = self.client.get(warning.admin_url)
                self.assertEqual(resp.status_code, 200, f"Admin URL failed: {warning.admin_url}")

    # --- Views, privacy, and Excel export ---

    def test_view_permissions_and_empty_form(self):
        url = reverse("kmuhelper:stats-vat-sales")

        # Empty GET renders form cleanly
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "MWST-Abrechnung (Verkauf)")
        self.assertNotContains(resp, "Nach Produkt / Kosten")

        # Invalid range shows error
        resp_bad = self.client.get(
            url,
            {"date_from": "2026-03-31", "date_to": "2026-01-01", "accounting_mode": "vereinnahmt"},
        )
        self.assertEqual(resp_bad.status_code, 200)
        self.assertContains(resp_bad, "Startdatum darf nicht nach dem Enddatum liegen")

        # User without view_order gets 403
        unpriv = User.objects.create_user(username="noperm", password="secret")
        self.client.force_login(unpriv)
        resp_denied = self.client.get(url)
        self.assertEqual(resp_denied.status_code, 403)

        # User with view_order gets 200
        perm = Permission.objects.get(codename="view_order")
        unpriv.user_permissions.add(perm)
        resp_ok = self.client.get(url)
        self.assertEqual(resp_ok.status_code, 200)

    def test_html_and_xlsx_export_exclude_customer_pii_and_include_metadata_and_formulas(self):
        self._create_order(
            items=[
                {
                    "article_number": "P100",
                    "name": "Testprodukt",
                    "product_price": 100.0,
                    "quantity": 2,
                    "vat_rate": 8.1,
                }
            ],
            paid_on=date(2026, 2, 12),
            paid_amount=216.20,
            customer=self.customer,
            payment_receiver=self.receiver_a,
        )

        url = reverse("kmuhelper:stats-vat-sales")
        params = {
            "date_from": "2026-01-01",
            "date_to": "2026-03-31",
            "accounting_mode": "vereinnahmt",
            "payment_receiver": str(self.receiver_a.pk),
        }

        # HTML view
        html_resp = self.client.get(url, params)
        self.assertEqual(html_resp.status_code, 200)
        html_text = html_resp.content.decode()
        self.assertIn("Testprodukt", html_text)
        self.assertIn(str(self.customer.pk), html_text)
        self.assertNotIn("Musterfrau-Geheim", html_text)
        self.assertNotIn("Geheimfirma", html_text)
        self.assertNotIn("secret@geheimfirma.ch", html_text)
        self.assertNotIn("Geheimweg 99", html_text)

        # XLSX download
        xlsx_resp = self.client.get(url, {**params, "format": "xlsx"})
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertEqual(
            xlsx_resp["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn(
            'filename="mwst-verkauf_2026-01-01_2026-03-31.xlsx"',
            xlsx_resp["Content-Disposition"],
        )

        with zipfile.ZipFile(io.BytesIO(xlsx_resp.content)) as zf:
            names = zf.namelist()
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet2.xml", names)

            workbook_xml = zf.read("xl/workbook.xml").decode("utf-8")
            self.assertIn("Nach Produkt", workbook_xml)
            self.assertIn("Nach Bestellung", workbook_xml)

            all_xml = "\n".join(
                zf.read(name).decode("utf-8", errors="ignore")
                for name in names
                if name.endswith(".xml")
            )
            # Metadata present
            self.assertIn("Erstellt am", all_xml)
            self.assertIn("2026-01-01 – 2026-03-31", all_xml)
            self.assertIn("Firma A (CHE-116.281.710)", all_xml)
            # Excel formulas present
            self.assertIn("SUM(", all_xml)
            # Zero customer PII anywhere in workbook
            self.assertNotIn("Musterfrau-Geheim", all_xml)
            self.assertNotIn("Geheimfirma", all_xml)
            self.assertNotIn("secret@geheimfirma.ch", all_xml)
            self.assertNotIn("Geheimweg 99", all_xml)

    def test_empty_xlsx_export_has_no_broken_formulas(self):
        report = build_vat_sales_report(
            date_from=date(2025, 1, 1),
            date_to=date(2025, 1, 31),
            accounting_mode=ACCOUNTING_MODE_VEREINNAHMT,
        )
        xlsx_bytes = build_vat_sales_xlsx(report)
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            sheet2 = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
            self.assertNotIn("=SUM(", sheet1)
            self.assertNotIn("=SUM(", sheet2)
