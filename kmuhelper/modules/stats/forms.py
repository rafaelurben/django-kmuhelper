from django import forms
from django.utils.translation import gettext_lazy as _

from kmuhelper.modules.main.models import PaymentReceiver

ACCOUNTING_MODE_VEREINNAHMT = "vereinnahmt"
ACCOUNTING_MODE_VEREINBART = "vereinbart"

ACCOUNTING_MODE_CHOICES = [
    (ACCOUNTING_MODE_VEREINNAHMT, _("Vereinnahmt (nach Zahlungsdatum)")),
    (ACCOUNTING_MODE_VEREINBART, _("Vereinbart (nach Rechnungsdatum)")),
]


class VatSalesReportForm(forms.Form):
    date_from = forms.DateField(
        label=_("Startdatum"),
        required=True,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        label=_("Enddatum"),
        required=True,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    accounting_mode = forms.ChoiceField(
        label=_("Abrechnungsart"),
        choices=ACCOUNTING_MODE_CHOICES,
        initial=ACCOUNTING_MODE_VEREINNAHMT,
        required=True,
    )
    payment_receiver = forms.ModelChoiceField(
        label=_("Zahlungsempfänger"),
        queryset=PaymentReceiver.objects.all(),
        required=False,
        empty_label=_("Alle Zahlungsempfänger"),
    )

    def clean(self):
        cleaned_data = super().clean()
        date_from = cleaned_data.get("date_from")
        date_to = cleaned_data.get("date_to")

        if date_from and date_to and date_from > date_to:
            raise forms.ValidationError(_("Das Startdatum darf nicht nach dem Enddatum liegen."))

        return cleaned_data
