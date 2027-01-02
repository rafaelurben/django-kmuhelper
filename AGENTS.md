# AGENTS.md

Guide for AI agents working on **django-kmuhelper** — a reusable Django application for Swiss/Liechtenstein SMEs (KMU) featuring Swiss QR-invoice PDF generation, order/inventory/customer management, camt.053 payment import, WooCommerce sync, email templates, and Swiss VAT (MWST) reporting.

## Tech Stack & Environment

- **Python:** `>=3.12` (CI tests 3.13 & 3.14; linting runs on 3.14)
- **Framework:** Django `>=6.1, <6.2` (installable package, no project `manage.py`)
- **Package manager:** `uv` (`pyproject.toml` + `uv.lock`, `.venv` in repo root)
- **Key libraries:** `reportlab` (PDF/QR invoices), `xlsxwriter` (VAT Excel export), `defusedxml` (camt.053 XML), `WooCommerce`, `requests`, `rich`, `packaging`
- **Dev tools:** `black`, `pylint` + `pylint-django`, `coverage`

## Essential Commands

Run with `uv run --locked ...` (or `.venv/bin/python -m ...` when offline/sandboxed):

```bash
# Install / sync all dependencies (including default dev dependency group)
uv sync --locked

# Formatting (CI-enforced, line-length = 100)
uv run --locked python -m black --check .
uv run --locked python -m black .

# Linting (CI-enforced, must exit 0)
uv run --locked python -m pylint .

# Full test suite (105 tests)
uv run --locked python runtests.py

# Coverage (as run in CI for SonarQube)
uv run --locked coverage run --source="kmuhelper" runtests.py
uv run --locked coverage xml -o coverage.xml
```

### Running Targeted Tests & Migration Checks

`kmuhelper_tests/settings.py` configures SQLite without a `NAME` (in-memory DB created by Django's `TestRunner`).

- Run specific test module(s):
  ```bash
  .venv/bin/python -c "import os, sys, django; os.environ['DJANGO_SETTINGS_MODULE']='kmuhelper_tests.settings'; django.setup(); from django.conf import settings; from django.test.utils import get_runner; sys.exit(bool(get_runner(settings)().run_tests(['kmuhelper_tests.t_models.test_order'])))"
  ```
- **Test DB gotcha:** `kmuhelper_tests.t_general.test_migrations` is a `SimpleTestCase` that calls `makemigrations kmuhelper --check --dry-run`. Run it alongside at least one `TestCase` (e.g. `kmuhelper_tests.t_models.test_order`) so the test DB is initialized.
- **Offline / sandbox gotcha:** Two test files make outbound HTTP requests and will fail without network access:
  - `kmuhelper_tests/t_general/test_buildinfo.py` (queries PyPI JSON API)
  - `kmuhelper_tests/t_modules/test_pdfgeneration.py` (fetches a logo PNG from `raw.githubusercontent.com`)

## Project Structure

```text
django-kmuhelper/
├── pyproject.toml              # Package metadata, black & pylint config
├── runtests.py                 # Standalone Django test runner entry point
├── .github/workflows/          # quality.yml (black, pylint, tests, CodeQL, SonarQube), release/publish
├── docs/                       # Jekyll documentation site (German manual)
├── kmuhelper/                  # Main reusable Django app
│   ├── apps.py                 # KMUHelperConfig (default_auto_field = AutoField)
│   ├── models.py               # Re-exports all concrete/proxy models with __all__ for Django discovery
│   ├── admin.py                # Aggregates modeladmins from all modules; sets admin.site.site_url = None
│   ├── urls.py                 # Root app URLs (app_name = "kmuhelper"), includes module urls
│   ├── views.py                # home, manifest, login, error, _templatetest
│   ├── settings.py             # Public facade re-exporting kmuhelper.modules.settings.{utils,constants}
│   ├── overrides.py            # CustomModel, CustomModelAdmin, CustomTabularInline, CustomStackedInline
│   ├── decorators.py           # View decorators: perms, require_object, confirm_action
│   ├── constants.py            # Shared choices & constants (VAT_RATES, ORDERSTATUS, COUNTRIES, ADDR_*)
│   ├── translations.py         # qTranslate-X langselect(), autotranslations, Language context manager
│   ├── utils.py                # render_error, formatprice, runden (0.05 CHF), modulo10rekursiv, faq, version info
│   ├── widgets.py              # PrettyJSONWidget
│   ├── management/commands/    # kmuhelper-import-customers, model2csv
│   ├── templatetags/           # kmuhelper_tags.py, utiltags.py
│   ├── locale/{de,en,fr,it}/   # Django translations (.po/.mo) + __qr_invoice_texts.json
│   ├── migrations/             # Django migrations (ignored by pylint & SonarQube)
│   ├── external/               # Vendored third-party code (multi_email_field) — ignored by pylint, avoid editing
│   ├── templates/              # admin/kmuhelper/* (admin overrides) & kmuhelper/* (app, emails, stats, settings)
│   ├── static/                 # admin/kmuhelper/{css,js} & kmuhelper/{css,images}
│   └── modules/                # Feature modules (most follow models/admin/views/urls/forms pattern)
│       ├── config.py           # MODULES registry, model-to-module mapping, user_has_module_permission
│       ├── main/               # Core models: Order, OrderItem, OrderFee, Product, ProductCategory,
│       │                       #   Customer, Supplier, Supply, SupplyItem, ContactPerson, Fee, Note,
│       │                       #   PaymentReceiver, StockLogEntry; AddressModelMixin; StockUtils
│       ├── app/                # Proxy models over main (App_ToDo, App_Shipping, App_IncomingPayments,
│       │                       #   App_Stock, App_Arrival) for simplified workflow views
│       ├── emails/             # EMail, EMailTemplate, Attachment, EMailAttachment & sending
│       ├── pdfgeneration/      # PDFGenerator (base.py), QRInvoiceFlowable (swiss_qr_invoice.py),
│       │                       #   order/{generator,forms,views}.py (invoices & delivery notes)
│       ├── stats/              # Stats views, Swiss MWST/VAT report (vat_report.py) & XLSX (vat_export.py)
│       ├── settings/           # Setting & SettingHidden models, constants.py, utils.py, form & build info
│       ├── api/                # UUID ApiKey model, api_read/api_write/api_readwrite decorators, JSON API
│       ├── log/                # AdminLogEntry proxy model over django.contrib.admin.models.LogEntry
│       └── integrations/
│           ├── paymentimport/  # camt.053 (001.04 & 001.08) XML parser (parser.py), PaymentImport models
│           └── woocommerce/    # WooCommerce API sync (api/_base.py + resource classes), mixins, webhooks, filters
└── kmuhelper_tests/            # Test suite
    ├── settings.py / urls.py   # Minimal test project config (/kmuhelper/ and /admin/)
    ├── t_general/              # test_migrations.py, test_buildinfo.py
    ├── t_models/               # test_order.py, test_product.py
    ├── t_modules/              # test_paymentimport.py, test_pdfgeneration.py, test_stats_vat.py, test_stock.py
    └── t_urls/                 # test_admin_urls.py, test_custom_admin_urls.py, test_login.py
```

## Key Architecture & Conventions

- **Adding/modifying models:**
  1. Define models in `kmuhelper/modules/<module>/models.py` (inherit from `CustomModel` in `kmuhelper/overrides.py`).
  2. Re-export concrete/proxy models in `kmuhelper/models.py` and add them to `__all__`.
  3. Register admin classes in `kmuhelper/modules/<module>/admin.py` (adding to its `modeladmins` list, which `kmuhelper/admin.py` aggregates).
  4. If the model belongs in the KMUHelper UI navigation, add its class name to `MODULES` in `kmuhelper/modules/config.py`.
  5. Generate a Django migration — `test_migrations.py` fails CI if any model change lacks a migration.
- **Custom Admin & Inline base classes (`kmuhelper/overrides.py`):**
  - Prefer `CustomModelAdmin`, `CustomTabularInline`, `CustomStackedInline`.
  - Use `NO_ADD`, `NO_CHANGE`, `NO_DELETE`, `NO_VIEW`, `HIDDEN`, and `get_additional_readonly_fields(request, obj)` (supports `?unlock` query param).
  - `CustomModelAdmin.changelist_view` wraps bulk actions in `StockUtils.defer_admin_messages(request)` to deduplicate stock warnings.
- **Settings access & adding DB settings:**
  - Access settings via `from kmuhelper import settings` (`get_db_setting`, `set_db_setting`, `get_secret_db_setting`, `get_file_setting`, `has_file_setting`).
  - To add a new DB setting: define it in `kmuhelper/modules/settings/constants.py` (`SETTINGS` + `SETTINGS_FIELDSETS`, or `SECRET_SETTINGS`), **and** add a Django data migration (`migrations.RunPython` calling `update_or_create` on `Setting` / `SettingHidden` — see `kmuhelper/migrations/0118_proper_settings.py` as reference).
- **Permissions:** Use decorators from `kmuhelper/decorators.py` (`require_all_kmuhelper_perms`, `require_any_kmuhelper_perms`, `require_kmuhelper_module_perms`, `require_object`, `confirm_action`) or `kmuhelper/modules/api/decorators.py` (`api_read`, `api_write`, `api_readwrite`).
- **Localization & Languages:**
  - Source strings are in **German (`de`)**, wrapped with `gettext`/`gettext_lazy` (usually aliased to `_`).
  - Product/fee user data also supports inline qTranslate-X tags (`[:de]...[:fr]...[:it]...[:en]...[:]`) via `kmuhelper.translations.langselect`.
  - Country scope is Switzerland (`CH`) and Liechtenstein (`LI`); Swiss rounding (`0.05` CHF) is handled by `kmuhelper.utils.runden`.
- **Circular imports:** `kmuhelper/overrides.py` and `kmuhelper/modules/main/utils.py` use function-local imports (annotated `# pylint: disable=import-outside-toplevel`) to avoid runtime cycles. Use `from __future__ import annotations` + `if TYPE_CHECKING:` for type-only model imports.

## Code Quality & Style Standards

- **Formatting:** Always format with `black`.
- **Pylint (`pyproject.toml`):** Must pass cleanly (`pylint .` exits 0). Key constraints:
  - Prefer targeted inline `# pylint: disable=...` comments for intentional exceptions (e.g. WooCommerce catch-all handlers, base-class hook unused args) rather than weakening global config.
  - When placing inline `# pylint: disable=...` on multi-line signatures, place it inside the function body so `black` reformatting does not detach it from the relevant line.
- **Security:** Parse untrusted XML exclusively with `defusedxml` (never stdlib `xml.etree`). Use `format_html` rather than string interpolation with `mark_safe`.
- **Commits:** Conventional commit prefixes (`feat:`, `fix:`, `chore:`, etc.).
