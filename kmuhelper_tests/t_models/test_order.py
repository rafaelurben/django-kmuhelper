"""
Tests for the order model and corresponding orderitem and orderfee models
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from kmuhelper.constants import VAT_RATE_DEFAULT
from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.modules.main.models import (
    Order,
    OrderItem,
    OrderFee,
    ContactPerson,
    PaymentReceiver,
)
from kmuhelper.utils import runden


class OrderTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(name="X X", phone="x", email="x@x")
        self.payment_receiver = PaymentReceiver.objects.create()

    # Order total

    def test_order_total__no_vat(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
        )

        obj.products.through.objects.bulk_create(
            [
                OrderItem(product_price=10.5, quantity=1, vat_rate=0.0, order=obj),
                OrderItem(product_price=5.05, quantity=2, vat_rate=0.0, order=obj),
            ]
        )

        obj.fees.through.objects.bulk_create(
            [
                OrderFee(price=9.95, vat_rate=0.0, order=obj),
            ]
        )

        total_expected = 10.5 + (5.05 * 2) + 9.95
        total_calculated = obj.calc_total()

        self.assertAlmostEqual(total_expected, total_calculated, 2, "Order total does not match!")

    def test_order_total__with_vat(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
        )

        obj.products.through.objects.bulk_create(
            [
                OrderItem(product_price=10.5, quantity=1, vat_rate=VAT_RATE_DEFAULT, order=obj),
                OrderItem(product_price=5.05, quantity=2, vat_rate=VAT_RATE_DEFAULT, order=obj),
            ]
        )

        obj.fees.through.objects.bulk_create(
            [
                OrderFee(price=9.95, vat_rate=VAT_RATE_DEFAULT, order=obj),
            ]
        )

        VAT_FACTOR = 1 + 0.01 * VAT_RATE_DEFAULT
        total_expected = runden(
            runden(10.5 * VAT_FACTOR) + runden(5.05 * 2 * VAT_FACTOR) + runden(9.95 * VAT_FACTOR)
        )
        total_calculated = obj.calc_total()

        self.assertEqual(total_expected, total_calculated)

    # Order item discount

    def test_order_item__discount(self):
        item = OrderItem(product_price=5.55, quantity=17, discount=10, vat_rate=0.0)

        price_expected = runden(5.55 * 17 * (1 - 0.1))
        price_calculated = item.calc_subtotal()

        self.assertEqual(price_expected, price_calculated)

    # Skonto calculation from paid_amount

    def test_order_skonto_info__no_paid_amount(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            cached_sum=100.0,
            payment_conditions="2:10;0:30",
        )
        self.assertEqual(obj.calc_skonto_info(), (Decimal("0.00"), False))

    def test_order_skonto_info__exact_payment(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            cached_sum=100.0,
            paid_amount=100.0,
            payment_conditions="2:10;0:30",
        )
        self.assertEqual(obj.calc_skonto_info(), (Decimal("0.00"), False))

    def test_order_skonto_info__matches_payment_condition_with_5rp_rounding(self):
        # 10.80 * 0.98 = 10.584 -> runden = 10.60
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            cached_sum=10.80,
            paid_amount=10.60,
            payment_conditions="2:10;0:30",
        )
        self.assertEqual(obj.calc_skonto_info(), (Decimal("2.00"), False))
        self.assertEqual(obj.calc_skonto_percent(), Decimal("2.00"))

    def test_order_skonto_info__deviating_paid_amount(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            cached_sum=100.0,
            paid_amount=95.0,
            payment_conditions="2:10;0:30",
        )
        self.assertEqual(obj.calc_skonto_info(), (Decimal("5.00"), True))

    # Payment conditions and payment verification

    def test_payment_conditions_data__returns_date_without_invoice_date(self):
        order_dt = timezone.make_aware(datetime(2026, 5, 1, 14, 30))
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            date=order_dt,
            invoice_date=None,
            cached_sum=100.0,
            payment_conditions="2:10;0:30",
        )
        conditions = obj.get_payment_conditions_data()
        self.assertEqual(len(conditions), 2)
        for cond in conditions:
            self.assertIs(type(cond["date"]), date)
        self.assertEqual(conditions[0]["date"], date(2026, 5, 11))
        self.assertEqual(conditions[1]["date"], date(2026, 5, 31))

    def test_is_correct_payment__without_invoice_date_and_date_input(self):
        order_dt = timezone.make_aware(datetime(2026, 5, 1, 14, 30))
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            date=order_dt,
            invoice_date=None,
            cached_sum=100.0,
            payment_conditions="2:10;0:30",
        )
        self.assertTrue(obj.is_correct_payment(98.0, date(2026, 5, 11)))
        self.assertFalse(obj.is_correct_payment(98.0, date(2026, 5, 12)))
        self.assertTrue(obj.is_correct_payment(100.0, date(2026, 6, 15)))
        self.assertFalse(obj.is_correct_payment(98.0, None))
        self.assertTrue(obj.is_correct_payment(100.0, None))

    def test_is_correct_payment__with_invoice_date_and_datetime_input(self):
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            invoice_date=date(2026, 5, 1),
            cached_sum=100.0,
            payment_conditions="2:10;0:30",
        )
        self.assertTrue(
            obj.is_correct_payment(98.0, timezone.make_aware(datetime(2026, 5, 11, 23, 59)))
        )
        self.assertFalse(
            obj.is_correct_payment(98.0, timezone.make_aware(datetime(2026, 5, 12, 0, 1)))
        )
        self.assertTrue(obj.is_correct_payment(98.0, datetime(2026, 5, 11, 12, 0)))

    def test_payment_import_processing_context__without_invoice_date(self):
        order_dt = timezone.make_aware(datetime(2026, 5, 1, 14, 30))
        obj = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            date=order_dt,
            invoice_date=None,
            cached_sum=100.0,
            payment_conditions="2:10;0:30",
        )
        ref = obj.get_qr_reference_number().replace(" ", "")
        pi = PaymentImport.objects.create(
            data_msgid="MSG-1",
            data_creationdate=order_dt + timedelta(days=5),
        )
        PaymentImportEntry.objects.create(
            parent=pi,
            ref=ref,
            valuedate=date(2026, 5, 6),
            amount=98.0,
            currency="CHF",
        )
        ctx = pi.get_processing_context()
        self.assertEqual(len(ctx["ready"]), 1)
        self.assertEqual(ctx["ready"][0]["order"], obj)
