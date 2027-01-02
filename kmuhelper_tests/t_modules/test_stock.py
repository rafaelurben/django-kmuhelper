"""
Tests for stock handling, atomic stock transitions, infinite_stock, and stock logging.
"""

from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import Client, RequestFactory, TestCase

from kmuhelper.modules.app.models import App_Stock
from kmuhelper.modules.emails.models import EMail
from kmuhelper.modules.main.admin import ProductAdmin
from kmuhelper.modules.main.models import (
    ContactPerson,
    Order,
    OrderItem,
    PaymentReceiver,
    Product,
    StockLogEntry,
    Supply,
    SupplyItem,
)
from kmuhelper.modules.main.utils import StockUtils

User = get_user_model()


def _attach_messages(request):
    setattr(request, "session", "session")
    messages = FallbackStorage(request)
    setattr(request, "_messages", messages)
    return request


class AtomicStockTransitionsTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(name="X X", phone="x", email="x@x")
        self.payment_receiver = PaymentReceiver.objects.create()
        self.product_a = Product.objects.create(
            article_number="A-1", name="Product A", stock_current=10, stock_target=2
        )
        self.product_b = Product.objects.create(
            article_number="B-1", name="Product B", stock_current=5, stock_target=2
        )
        self.user = User.objects.create_user(
            username="staff", password="<PASSWORD>", is_staff=True, is_superuser=True
        )
        self.factory = RequestFactory()
        self.product_admin = ProductAdmin(Product, AdminSite())

    def _create_order(self, is_shipped=True):
        return Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=is_shipped,
        )

    def test_order_second_save_removes_stock_and_aggregates_duplicate_items(self):
        order = self._create_order(is_shipped=True)
        OrderItem.objects.create(order=order, linked_product=self.product_a, quantity=2)
        OrderItem.objects.create(order=order, linked_product=self.product_a, quantity=3)
        OrderItem.objects.create(order=order, linked_product=self.product_b, quantity=1)
        OrderItem.objects.create(order=order, linked_product=None, quantity=4, name="Custom")

        order.second_save()

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 5)
        self.assertEqual(self.product_b.stock_current, 4)
        self.assertTrue(order.is_removed_from_stock)

    def test_order_second_save_is_idempotent_with_stale_instance(self):
        order = self._create_order(is_shipped=True)
        OrderItem.objects.create(order=order, linked_product=self.product_a, quantity=2)
        stale_order = Order.objects.get(pk=order.pk)

        order.second_save()
        stale_order.second_save()

        self.product_a.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 8)
        self.assertTrue(order.is_removed_from_stock)
        self.assertTrue(stale_order.is_removed_from_stock)

    def test_order_second_save_rolls_back_on_error(self):
        order = self._create_order(is_shipped=True)
        OrderItem.objects.create(order=order, linked_product=self.product_a, quantity=2)
        OrderItem.objects.create(order=order, linked_product=self.product_b, quantity=3)

        orig_update = Product.objects.get_queryset().__class__.update
        call_count = 0

        def flaky_update(qs, **kwargs):
            nonlocal call_count
            if qs.model is Product:
                call_count += 1
                if call_count == 2:
                    raise RuntimeError("Simulated DB error on second product")
            return orig_update(qs, **kwargs)

        with patch.object(Product.objects.get_queryset().__class__, "update", flaky_update):
            with self.assertRaises(RuntimeError):
                order.second_save()

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertFalse(order.is_removed_from_stock)
        order.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 10)
        self.assertEqual(self.product_b.stock_current, 5)
        self.assertFalse(order.is_removed_from_stock)

    def test_supply_add_to_stock_aggregates_and_is_idempotent(self):
        supply = Supply.objects.create(name="Test Supply")
        SupplyItem.objects.create(supply=supply, product=self.product_a, quantity=4)
        SupplyItem.objects.create(supply=supply, product=self.product_a, quantity=6)
        SupplyItem.objects.create(supply=supply, product=self.product_b, quantity=3)
        stale_supply = Supply.objects.get(pk=supply.pk)

        self.assertTrue(supply.add_to_stock())
        self.assertFalse(supply.add_to_stock())
        self.assertFalse(stale_supply.add_to_stock())

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        supply.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 20)
        self.assertEqual(self.product_b.stock_current, 8)
        self.assertTrue(supply.is_added_to_stock)
        self.assertTrue(stale_supply.is_added_to_stock)

    def test_supply_add_to_stock_rolls_back_on_error(self):
        supply = Supply.objects.create(name="Test Supply")
        SupplyItem.objects.create(supply=supply, product=self.product_a, quantity=4)
        SupplyItem.objects.create(supply=supply, product=self.product_b, quantity=3)

        orig_update = Product.objects.get_queryset().__class__.update
        call_count = 0

        def flaky_update(qs, **kwargs):
            nonlocal call_count
            if qs.model is Product:
                call_count += 1
                if call_count == 2:
                    raise RuntimeError("Simulated DB error on second product")
            return orig_update(qs, **kwargs)

        with patch.object(Product.objects.get_queryset().__class__, "update", flaky_update):
            with self.assertRaises(RuntimeError):
                supply.add_to_stock()

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertFalse(supply.is_added_to_stock)
        supply.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 10)
        self.assertEqual(self.product_b.stock_current, 5)
        self.assertFalse(supply.is_added_to_stock)

    def test_reset_stock_action_is_atomic(self):
        request = _attach_messages(self.factory.post("/admin/kmuhelper/product/"))
        request.user = self.user

        orig_save = Product.save
        call_count = 0

        def flaky_save(product_self, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("Simulated save failure")
            return orig_save(product_self, *args, **kwargs)

        with patch.object(Product, "save", flaky_save):
            with self.assertRaises(RuntimeError):
                self.product_admin.reset_stock(request, Product.objects.all())

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 10)
        self.assertEqual(self.product_b.stock_current, 5)

        self.product_admin.reset_stock(request, Product.objects.all())
        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.stock_current, 0)
        self.assertEqual(self.product_b.stock_current, 0)


class InfiniteStockTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(name="X X", phone="x", email="x@x")
        self.payment_receiver = PaymentReceiver.objects.create()
        self.normal_product = Product.objects.create(
            article_number="NORM-1",
            name="Normal Product",
            stock_current=10,
            stock_target=5,
            infinite_stock=False,
        )
        self.infinite_product = Product.objects.create(
            article_number="INF-1",
            name="Infinite Product",
            stock_current=0,
            stock_target=5,
            infinite_stock=True,
        )
        self.user = User.objects.create_user(
            username="staff_inf", password="<PASSWORD>", is_staff=True, is_superuser=True
        )
        self.factory = RequestFactory()
        self.product_admin = ProductAdmin(Product, AdminSite())

    def test_order_transition_skips_infinite_stock(self):
        order = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=True,
        )
        OrderItem.objects.create(order=order, linked_product=self.normal_product, quantity=3)
        OrderItem.objects.create(order=order, linked_product=self.infinite_product, quantity=4)

        order.second_save()

        self.normal_product.refresh_from_db()
        self.infinite_product.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.normal_product.stock_current, 7)
        self.assertEqual(self.infinite_product.stock_current, 0)
        self.assertTrue(order.is_removed_from_stock)

    def test_order_with_only_infinite_stock_marks_removed(self):
        order = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=True,
        )
        OrderItem.objects.create(order=order, linked_product=self.infinite_product, quantity=2)

        order.second_save()

        self.infinite_product.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.infinite_product.stock_current, 0)
        self.assertTrue(order.is_removed_from_stock)

    def test_supply_transition_skips_infinite_stock(self):
        supply = Supply.objects.create(name="Mixed Supply")
        SupplyItem.objects.create(supply=supply, product=self.normal_product, quantity=5)
        SupplyItem.objects.create(supply=supply, product=self.infinite_product, quantity=5)

        self.assertTrue(supply.add_to_stock())

        self.normal_product.refresh_from_db()
        self.infinite_product.refresh_from_db()
        supply.refresh_from_db()
        self.assertEqual(self.normal_product.stock_current, 15)
        self.assertEqual(self.infinite_product.stock_current, 0)
        self.assertTrue(supply.is_added_to_stock)

    def test_reset_stock_skips_infinite_stock(self):
        self.infinite_product.stock_current = 42
        self.infinite_product.save()

        request = _attach_messages(self.factory.post("/admin/kmuhelper/product/"))
        request.user = self.user
        self.product_admin.reset_stock(request, Product.objects.all())

        self.normal_product.refresh_from_db()
        self.infinite_product.refresh_from_db()
        self.assertEqual(self.normal_product.stock_current, 0)
        self.assertEqual(self.infinite_product.stock_current, 42)

    def test_stock_warnings_ignore_infinite_stock(self):
        stock_data = StockUtils.get_stock_data([self.normal_product.pk, self.infinite_product.pk])
        self.assertEqual([d.product.id for d in stock_data], [self.normal_product.pk])

        # Email warning: only infinite_product is below stock_target (0 < 5), normal is 10 >= 5
        result = StockUtils.send_stock_warning(stock_data, email_receiver="alerts@example.com")
        self.assertIsNone(result)
        self.assertEqual(EMail.objects.count(), 0)

        # Admin toast messages: no warning/error should be generated for infinite_product
        request = _attach_messages(self.factory.get("/admin/kmuhelper/product/"))
        StockUtils.generate_admin_messages(request, stock_data)
        self.assertEqual(list(get_messages(request)), [])

    def test_app_stock_queryset_and_changelist_hide_infinite_stock(self):
        self.assertEqual(
            list(App_Stock.objects.values_list("pk", flat=True)),
            [self.normal_product.pk],
        )
        self.assertEqual(Product.objects.count(), 2)

        client = Client()
        client.force_login(self.user)
        response = client.get("/admin/kmuhelper/app_stock/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Normal Product")
        self.assertNotContains(response, "Infinite Product")


class StockLogTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(name="X X", phone="x", email="x@x")
        self.payment_receiver = PaymentReceiver.objects.create()
        self.product_a = Product.objects.create(
            article_number="A-1", name="Alpha Product", stock_current=10, stock_target=2
        )
        self.product_b = Product.objects.create(
            article_number="B-1", name="Beta Product", stock_current=5, stock_target=2
        )
        self.infinite_product = Product.objects.create(
            article_number="INF-1",
            name="Infinite Product",
            stock_current=0,
            stock_target=2,
            infinite_stock=True,
        )
        self.user = User.objects.create_user(
            username="stock_admin", password="<PASSWORD>", is_staff=True, is_superuser=True
        )
        self.factory = RequestFactory()
        self.product_admin = ProductAdmin(Product, AdminSite())

    def test_order_and_supply_create_stock_logs(self):
        order = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=True,
        )
        OrderItem.objects.create(order=order, linked_product=self.product_a, quantity=3)
        OrderItem.objects.create(order=order, linked_product=self.infinite_product, quantity=2)
        order.second_save(user=self.user)

        self.assertEqual(StockLogEntry.objects.count(), 1)
        order_log = StockLogEntry.objects.first()
        self.assertEqual(order_log.product, self.product_a)
        self.assertEqual(order_log.stock_before, 10)
        self.assertEqual(order_log.stock_after, 7)
        self.assertEqual(order_log.delta, -3)
        self.assertEqual(order_log.reason, StockLogEntry.Reason.ORDER)
        self.assertEqual(order_log.order, order)
        self.assertEqual(order_log.user, self.user)

        supply = Supply.objects.create(name="Restock")
        SupplyItem.objects.create(supply=supply, product=self.product_a, quantity=5)
        SupplyItem.objects.create(supply=supply, product=self.infinite_product, quantity=5)
        self.assertTrue(supply.add_to_stock(user=self.user))

        self.assertEqual(StockLogEntry.objects.count(), 2)
        supply_log = StockLogEntry.objects.first()
        self.assertEqual(supply_log.product, self.product_a)
        self.assertEqual(supply_log.stock_before, 7)
        self.assertEqual(supply_log.stock_after, 12)
        self.assertEqual(supply_log.delta, 5)
        self.assertEqual(supply_log.reason, StockLogEntry.Reason.SUPPLY)
        self.assertEqual(supply_log.supply, supply)
        self.assertEqual(supply_log.user, self.user)

    def test_manual_save_and_reset_stock_create_logs(self):
        request = _attach_messages(self.factory.post("/admin/kmuhelper/product/"))
        request.user = self.user

        # Manual change via ProductAdmin.save_model
        self.product_a.stock_current = 14
        self.product_admin.save_model(request, self.product_a, form=None, change=True)
        self.assertEqual(StockLogEntry.objects.count(), 1)
        manual_log = StockLogEntry.objects.first()
        self.assertEqual(manual_log.stock_before, 10)
        self.assertEqual(manual_log.stock_after, 14)
        self.assertEqual(manual_log.delta, 4)
        self.assertEqual(manual_log.reason, StockLogEntry.Reason.MANUAL)
        self.assertEqual(manual_log.user, self.user)

        # Unchanged stock should not create another log entry
        self.product_admin.save_model(request, self.product_a, form=None, change=True)
        self.assertEqual(StockLogEntry.objects.count(), 1)

        # Reset stock logs non-zero normal products only
        self.product_admin.reset_stock(request, Product.objects.all())
        reset_logs = list(
            StockLogEntry.objects.filter(reason=StockLogEntry.Reason.RESET).order_by("product_id")
        )
        self.assertEqual(len(reset_logs), 2)
        self.assertEqual(
            (reset_logs[0].product, reset_logs[0].stock_before, reset_logs[0].stock_after),
            (self.product_a, 14, 0),
        )
        self.assertEqual(
            (reset_logs[1].product, reset_logs[1].stock_before, reset_logs[1].stock_after),
            (self.product_b, 5, 0),
        )

    def test_stock_log_page_filtering_and_permissions(self):
        entry_a = StockLogEntry.objects.create(
            product=self.product_a,
            stock_before=10,
            stock_after=8,
            delta=-2,
            reason=StockLogEntry.Reason.MANUAL,
            user=self.user,
        )
        entry_b = StockLogEntry.objects.create(
            product=self.product_b,
            stock_before=5,
            stock_after=9,
            delta=4,
            reason=StockLogEntry.Reason.MANUAL,
            user=self.user,
        )

        # Staff user with ONLY view_product permission should have read-only access
        staff = User.objects.create_user(username="viewer", password="<PASSWORD>", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_product"))

        client = Client()
        client.force_login(staff)

        # Unfiltered stock log page shows both products
        response = client.get("/admin/kmuhelper/stocklogentry/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.context["cl"].result_list),
            {entry_a, entry_b},
        )
        self.assertContains(response, "Alpha Product")
        self.assertContains(response, "Beta Product")

        # Filtered by product_a shows only product_a entries and the filter banner
        filtered = client.get(
            f"/admin/kmuhelper/stocklogentry/?product__id__exact={self.product_a.pk}"
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(list(filtered.context["cl"].result_list), [entry_a])
        self.assertEqual(filtered.context["filtered_product"], self.product_a)
        self.assertContains(filtered, "Gefiltert nach Produkt:")

        # Filtered by a product with no entries still renders the banner cleanly
        empty_filtered = client.get(
            f"/admin/kmuhelper/stocklogentry/?product__id__exact={self.infinite_product.pk}"
        )
        self.assertEqual(empty_filtered.status_code, 200)
        self.assertEqual(list(empty_filtered.context["cl"].result_list), [])
        self.assertEqual(empty_filtered.context["filtered_product"], self.infinite_product)
        self.assertContains(empty_filtered, "Unendlich")

        # Staff without view_product is denied
        no_perm_staff = User.objects.create_user(
            username="noperm", password="<PASSWORD>", is_staff=True
        )
        client.force_login(no_perm_staff)
        denied = client.get("/admin/kmuhelper/stocklogentry/")
        self.assertEqual(denied.status_code, 403)


class BulkAdminStockWarningDeduplicationTest(TestCase):
    def setUp(self):
        self.contact_person = ContactPerson.objects.create(name="X X", phone="x", email="x@x")
        self.payment_receiver = PaymentReceiver.objects.create()
        self.product = Product.objects.create(
            article_number="DEDUP-1",
            name="Shared Product",
            stock_current=5,
            stock_target=3,
        )
        self.user = User.objects.create_user(
            username="bulk_admin", password="<PASSWORD>", is_staff=True, is_superuser=True
        )
        self.client = Client()
        self.client.force_login(self.user)

    def test_app_shipping_bulk_save_deduplicates_stock_warnings_with_final_stock(self):
        order1 = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=False,
        )
        order2 = Order.objects.create(
            contact_person=self.contact_person,
            payment_receiver=self.payment_receiver,
            is_shipped=False,
        )
        OrderItem.objects.create(order=order1, linked_product=self.product, quantity=2)
        OrderItem.objects.create(order=order2, linked_product=self.product, quantity=2)

        # Fetch changelist to get the exact management form + initial values
        get_resp = self.client.get("/admin/kmuhelper/app_shipping/")
        self.assertEqual(get_resp.status_code, 200)
        formset = get_resp.context["cl"].formset

        post_data = {
            "form-TOTAL_FORMS": str(formset.total_form_count()),
            "form-INITIAL_FORMS": str(formset.initial_form_count()),
            "form-MIN_NUM_FORMS": str(formset.min_num),
            "form-MAX_NUM_FORMS": str(formset.max_num),
            "_save": "Save",
        }
        for i, form in enumerate(formset.forms):
            post_data[f"form-{i}-id"] = str(form.instance.pk)
            post_data[f"form-{i}-shipped_on"] = ""
            post_data[f"form-{i}-is_shipped"] = "on"
            post_data[f"form-{i}-status"] = form.instance.status
            post_data[f"form-{i}-tracking_number"] = form.instance.tracking_number

        post_resp = self.client.post("/admin/kmuhelper/app_shipping/", post_data, follow=True)
        self.assertEqual(post_resp.status_code, 200)

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_current, 1)

        msgs = [str(m) for m in get_messages(post_resp.wsgi_request)]
        stock_msgs = [m for m in msgs if "DEDUP-1" in m]
        # Exactly one warning for the shared product, with final post-shipping stock (1, going 0)
        self.assertEqual(len(stock_msgs), 1)
        self.assertIn("1", stock_msgs[0])
        self.assertIn("0", stock_msgs[0])
        self.assertFalse(hasattr(post_resp.wsgi_request, StockUtils.DEFERRED_WARNING_ATTR))

    def test_defer_admin_messages_cleans_up_on_exception(self):
        request = _attach_messages(RequestFactory().post("/admin/kmuhelper/app_shipping/"))
        with self.assertRaises(RuntimeError):
            with StockUtils.defer_admin_messages(request):
                StockUtils.queue_admin_messages(request, [self.product.pk])
                raise RuntimeError("boom")
        self.assertFalse(hasattr(request, StockUtils.DEFERRED_WARNING_ATTR))
        self.assertEqual(list(get_messages(request)), [])
