import rich

from django import forms
from django.contrib import messages
from django.core.validators import FileExtensionValidator
from django.db import transaction
from django.shortcuts import redirect, reverse
from django.utils.translation import gettext_lazy, gettext, ngettext

from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.modules.integrations.paymentimport.parser import (
    CamtParseError,
    ParsedCamtStatement,
    UnsupportedCamtFormatError,
    parse_camt_file,
)

_ = gettext_lazy


def log(string, *args):
    rich.print("[deep_pink4][KMUHelper Paymentimport][/] -", string, *args)


#####


class CamtUploadForm(forms.Form):
    """Form for uploading and processing camt.053.001.04 and camt.053.001.08 files"""

    # Fieldsets

    fieldsets = [{"fields": ["file"], "name": _("Dateiupload")}]

    # Fields

    file = forms.FileField(
        label=_("XML-Datei"),
        help_text=_(
            "Die Datei muss nach dem camt.053.001.04 oder camt.053.001.08 Standard aufgebaut sein und Detailinformationen enthalten."
        ),
        validators=[FileExtensionValidator(["xml"])],
    )

    def clean_file(self):
        file = self.cleaned_data.get("file")

        if file:
            try:
                self.cleaned_data["camt_data"] = parse_camt_file(file)
            except UnsupportedCamtFormatError as error:
                raise forms.ValidationError(
                    gettext("Die Datei liegt nicht im korrekten Format vor!")
                ) from error
            except CamtParseError as error:
                raise forms.ValidationError(
                    gettext("Die Datei kann nicht verarbeitet werden! Fehler: %s") % error
                ) from error

        return file

    def create_payment_import_and_redirect(self, request):
        statement: ParsedCamtStatement | None = self.cleaned_data.get("camt_data")
        if statement is None:
            messages.error(
                request,
                _("Bei der Verarbeitung ist ein Fehler aufgetreten: %s") % "Missing parsed data",
            )
            return redirect(reverse("admin:kmuhelper_paymentimport_upload"))

        if statement.msgid and PaymentImport.objects.filter(data_msgid=statement.msgid).exists():
            dbentry = PaymentImport.objects.get(data_msgid=statement.msgid)
            messages.error(
                request,
                _(
                    "Eine Datei mit der Nachrichtenid '%s' wurde bereits zu einem früheren Zeitpunkt importiert! Der Import wurde abgebrochen!"
                )
                % statement.msgid,
            )
            return redirect(reverse("admin:kmuhelper_paymentimport_change", args=[dbentry.pk]))

        uploaded_file = self.cleaned_data.get("file")
        file_name = (uploaded_file.name or "")[:255] if uploaded_file else ""

        log(
            f"Start processing ({statement.version}) - "
            f"Message id: '{statement.msgid}' - Creation date: '{statement.creationdate}'"
        )

        with transaction.atomic():
            dbentry = PaymentImport.objects.create(
                data_msgid=statement.msgid,
                data_creationdate=statement.creationdate,
                file_format=statement.file_format,
                file_version=statement.version,
                file_name=file_name,
            )

            entry_objects = []
            for entry in statement.entries:
                log(
                    f"- - {entry.amount} {entry.currency} '{entry.name}' '{entry.iban}' "
                    f"{entry.ref} '{entry.additionalref}'"
                )
                entry_objects.append(
                    PaymentImportEntry(
                        parent=dbentry,
                        name=entry.name,
                        iban=entry.iban,
                        ref=entry.ref,
                        additionalref=entry.additionalref,
                        valuedate=entry.valuedate,
                        amount=entry.amount,
                        currency=entry.currency,
                    )
                )

            if entry_objects:
                PaymentImportEntry.objects.bulk_create(entry_objects)

            auto_count = dbentry.auto_process_entries()

        if auto_count:
            messages.success(
                request,
                ngettext(
                    "Zahlungsimport wurde erfolgreich importiert! (%d Eintrag automatisch zugeordnet)",
                    "Zahlungsimport wurde erfolgreich importiert! (%d Einträge automatisch zugeordnet)",
                    auto_count,
                )
                % auto_count,
            )
        else:
            messages.success(request, _("Zahlungsimport wurde erfolgreich importiert!"))
        return redirect(reverse("admin:kmuhelper_paymentimport_process", args=[dbentry.pk]))
