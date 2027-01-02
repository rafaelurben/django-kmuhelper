"""Tests for camt.053 (001.04 and 001.08) payment import parser and upload flow."""

import io
import re
from datetime import date, datetime, timezone as dt_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from kmuhelper.modules.integrations.paymentimport.models import (
    PaymentImport,
    PaymentImportEntry,
)
from kmuhelper.modules.integrations.paymentimport.parser import (
    CAMT_053_001_04_NS,
    CAMT_053_001_08_NS,
    CamtParseError,
    UnsupportedCamtFormatError,
    parse_camt_file,
)
from kmuhelper.modules.main.models import ContactPerson, Order, OrderItem, PaymentReceiver

User = get_user_model()


def _build_camt_xml(
    *,
    namespace: str,
    entries_xml: str,
    msgid: str = "MSG-2026-001",
    creationdate: str = "2026-03-15T20:30:00+01:00",
) -> bytes:
    cre_dt_block = f"<CreDtTm>{creationdate}</CreDtTm>" if creationdate else ""
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{namespace}">
    <BkToCstmrStmt>
        <GrpHdr>
            <MsgId>{msgid}</MsgId>
            {cre_dt_block}
        </GrpHdr>
        <Stmt>
            <Id>STMT-1</Id>
            {entries_xml}
        </Stmt>
    </BkToCstmrStmt>
</Document>
"""
    return xml.encode("utf-8")


class CamtParserTest(TestCase):
    def test_parse_camt_053_001_04_vcom_entries_and_filters(self):
        entries_xml = """
        <Ntry>
            <Amt Ccy="CHF">350.50</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts>BOOK</Sts>
            <ValDt><Dt>2026-03-14</Dt></ValDt>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
                <Prtry><Cd>1000</Cd></Prtry>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">150.00</Amt>
                    <CdtDbtInd>CRDT</CdtDbtInd>
                    <RltdPties>
                        <Dbtr><Nm>Max Muster</Nm></Dbtr>
                        <DbtrAcct><Id><IBAN>CH9300762011623852957</IBAN></Id></DbtrAcct>
                    </RltdPties>
                    <RmtInf>
                        <Strd>
                            <CdtrRefInf>
                                <Tp><CdOrPrtry><Prtry>QRR</Prtry></CdOrPrtry></Tp>
                                <Ref>000000000000000000004200001</Ref>
                            </CdtrRefInf>
                            <AddtlRmtInf>Rechnung 42</AddtlRmtInf>
                        </Strd>
                    </RmtInf>
                </TxDtls>
                <TxDtls>
                    <Amt Ccy="EUR">200.50</Amt>
                    <CdtDbtInd>CRDT</CdtDbtInd>
                    <RltdPties>
                        <Dbtr><Nm>Erika Beispiel</Nm></Dbtr>
                    </RltdPties>
                    <RmtInf>
                        <Strd>
                            <CdtrRefInf>
                                <Ref>000000000000000000004300008</Ref>
                            </CdtrRefInf>
                            <AddtlRmtInf>Zeile 1</AddtlRmtInf>
                            <AddtlRmtInf>Zeile 2</AddtlRmtInf>
                        </Strd>
                    </RmtInf>
                </TxDtls>
                <TxDtls>
                    <Amt Ccy="CHF">10.00</Amt>
                    <CdtDbtInd>DBIT</CdtDbtInd>
                    <RltdPties><Dbtr><Nm>Skipped Debit Tx</Nm></Dbtr></RltdPties>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        <!-- Non-VCOM domestic credit transfer -> ignored -->
        <Ntry>
            <Amt Ccy="CHF">99.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts>BOOK</Sts>
            <ValDt><Dt>2026-03-14</Dt></ValDt>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>DMCT</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">99.00</Amt>
                    <RltdPties><Dbtr><Nm>Other Transfer</Nm></Dbtr></RltdPties>
                </TxDtls>
            </NtryDtls>
            <AddtlNtryInf>Gutschrift Inland</AddtlNtryInf>
        </Ntry>
        <!-- Debit entry -> ignored (also lacks AddtlNtryInf) -->
        <Ntry>
            <Amt Ccy="CHF">50.00</Amt>
            <CdtDbtInd>DBIT</CdtDbtInd>
            <Sts>BOOK</Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">50.00</Amt>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        <!-- Pending entry -> ignored -->
        <Ntry>
            <Amt Ccy="CHF">75.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts>PDNG</Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">75.00</Amt>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        <!-- Reversal credit entry -> ignored -->
        <Ntry>
            <Amt Ccy="CHF">30.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <RvslInd>true</RvslInd>
            <Sts>BOOK</Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">30.00</Amt>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        """
        xml = _build_camt_xml(
            namespace=CAMT_053_001_04_NS,
            entries_xml=entries_xml,
            msgid="MSG-V04-1",
        )

        stmt = parse_camt_file(io.BytesIO(xml))
        self.assertEqual(stmt.version, "camt.053.001.04")
        self.assertEqual(stmt.msgid, "MSG-V04-1")
        self.assertEqual(stmt.creationdate, "2026-03-15T20:30:00+01:00")
        self.assertEqual(len(stmt.entries), 2)

        first, second = stmt.entries
        self.assertEqual(first.name, "Max Muster")
        self.assertEqual(first.iban, "CH9300762011623852957")
        self.assertEqual(first.ref, "000000000000000000004200001")
        self.assertEqual(first.additionalref, "Rechnung 42")
        self.assertEqual(first.valuedate, "2026-03-14")
        self.assertEqual(first.amount, 150.0)
        self.assertEqual(first.currency, "CHF")

        self.assertEqual(second.name, "Erika Beispiel")
        self.assertEqual(second.iban, "")
        self.assertEqual(second.ref, "000000000000000000004300008")
        self.assertEqual(second.additionalref, "Zeile 1 Zeile 2")
        self.assertEqual(second.amount, 200.5)
        self.assertEqual(second.currency, "EUR")

    def test_parse_camt_053_001_08_party40choice_instant_and_status(self):
        entries_xml = """
        <!-- Standard QR-bill booking (PMNT/RCDT/VCOM) -->
        <Ntry>
            <Amt Ccy="CHF">120.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>BOOK</Cd></Sts>
            <ValDt><Dt>2026-04-01</Dt></ValDt>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
                <Prtry><Cd>1000</Cd></Prtry>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">120.00</Amt>
                    <CdtDbtInd>CRDT</CdtDbtInd>
                    <RltdPties>
                        <Dbtr>
                            <Pty>
                                <Nm>Muster AG</Nm>
                            </Pty>
                        </Dbtr>
                        <DbtrAcct><Id><IBAN>CH5604835012345678009</IBAN></Id></DbtrAcct>
                    </RltdPties>
                    <RmtInf>
                        <Strd>
                            <CdtrRefInf>
                                <Tp><CdOrPrtry><Prtry>QRR</Prtry></CdOrPrtry></Tp>
                                <Ref>000000000000000000010500004</Ref>
                            </CdtrRefInf>
                            <AddtlRmtInf>Bestellung 105</AddtlRmtInf>
                        </Strd>
                    </RmtInf>
                </TxDtls>
            </NtryDtls>
            <AddtlNtryInf>Arbitrary bank text from PostFinance or UBS</AddtlNtryInf>
        </Ntry>
        <!-- Instant payment QR-bill (PMNT/RRCT/VCOM) with DtTm ValDt and Agt debtor fallback -->
        <Ntry>
            <Amt Ccy="CHF">89.95</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>BOOK</Cd></Sts>
            <ValDt><DtTm>2026-04-02T11:22:33+02:00</DtTm></ValDt>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RRCT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <CdtDbtInd>CRDT</CdtDbtInd>
                    <RltdPties>
                        <Dbtr>
                            <Agt>
                                <FinInstnId><Nm>Sample Bank AG</Nm></FinInstnId>
                            </Agt>
                        </Dbtr>
                    </RltdPties>
                    <RmtInf>
                        <Strd>
                            <CdtrRefInf>
                                <Ref>000000000000000000010600009</Ref>
                            </CdtrRefInf>
                        </Strd>
                    </RmtInf>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        <!-- Pending v08 entry -> ignored -->
        <Ntry>
            <Amt Ccy="CHF">55.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>PDNG</Cd></Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls><Amt Ccy="CHF">55.00</Amt></TxDtls>
            </NtryDtls>
        </Ntry>
        """
        xml = _build_camt_xml(
            namespace=CAMT_053_001_08_NS,
            entries_xml=entries_xml,
            msgid="MSG-V08-1",
        )

        stmt = parse_camt_file(io.BytesIO(xml))
        self.assertEqual(stmt.version, "camt.053.001.08")
        self.assertEqual(stmt.msgid, "MSG-V08-1")
        self.assertEqual(len(stmt.entries), 2)

        first, second = stmt.entries
        self.assertEqual(first.name, "Muster AG")
        self.assertEqual(first.iban, "CH5604835012345678009")
        self.assertEqual(first.ref, "000000000000000000010500004")
        self.assertEqual(first.additionalref, "Bestellung 105")
        self.assertEqual(first.valuedate, "2026-04-01")
        self.assertEqual(first.amount, 120.0)
        self.assertEqual(first.currency, "CHF")

        # Instant payment falls back to Ntry/Amt, ValDt/DtTm date prefix, and Dbtr/Agt name
        self.assertEqual(second.name, "Sample Bank AG")
        self.assertEqual(second.valuedate, "2026-04-02")
        self.assertEqual(second.amount, 89.95)
        self.assertEqual(second.currency, "CHF")
        self.assertEqual(second.ref, "000000000000000000010600009")

    def test_txdtls_level_bktxcd_matching(self):
        entries_xml = """
        <Ntry>
            <Amt Ccy="CHF">60.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>BOOK</Cd></Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>NTAV</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="CHF">40.00</Amt>
                    <BkTxCd>
                        <Domn>
                            <Cd>PMNT</Cd>
                            <Fmly>
                                <Cd>RCDT</Cd>
                                <SubFmlyCd>VCOM</SubFmlyCd>
                            </Fmly>
                        </Domn>
                    </BkTxCd>
                    <RltdPties><Dbtr><Pty><Nm>QR Payer</Nm></Pty></Dbtr></RltdPties>
                </TxDtls>
                <TxDtls>
                    <Amt Ccy="CHF">20.00</Amt>
                    <BkTxCd>
                        <Domn>
                            <Cd>PMNT</Cd>
                            <Fmly>
                                <Cd>RCDT</Cd>
                                <SubFmlyCd>DMCT</SubFmlyCd>
                            </Fmly>
                        </Domn>
                    </BkTxCd>
                    <RltdPties><Dbtr><Pty><Nm>Non-QR Payer</Nm></Pty></Dbtr></RltdPties>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        """
        xml = _build_camt_xml(namespace=CAMT_053_001_08_NS, entries_xml=entries_xml)
        stmt = parse_camt_file(io.BytesIO(xml))
        self.assertEqual(len(stmt.entries), 1)
        self.assertEqual(stmt.entries[0].name, "QR Payer")
        self.assertEqual(stmt.entries[0].amount, 40.0)
        self.assertIsNone(stmt.entries[0].valuedate)

    def test_unsupported_namespace_raises(self):
        xml = _build_camt_xml(
            namespace="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02",
            entries_xml="",
        )
        with self.assertRaises(UnsupportedCamtFormatError):
            parse_camt_file(io.BytesIO(xml))

    def test_missing_bk_to_cstmr_stmt_raises(self):
        xml = f'<Document xmlns="{CAMT_053_001_08_NS}"><Other /></Document>'.encode("utf-8")
        with self.assertRaises(UnsupportedCamtFormatError):
            parse_camt_file(io.BytesIO(xml))

    def test_malformed_xml_raises(self):
        with self.assertRaises(CamtParseError):
            parse_camt_file(io.BytesIO(b"<Document><unclosed>"))

    def test_missing_creation_date_raises(self):
        xml = _build_camt_xml(
            namespace=CAMT_053_001_08_NS,
            entries_xml="",
            creationdate="",
        )
        with self.assertRaises(CamtParseError):
            parse_camt_file(io.BytesIO(xml))

    def test_invalid_amount_raises(self):
        entries_xml = """
        <Ntry>
            <Amt Ccy="CHF">10.00</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>BOOK</Cd></Sts>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly>
                        <Cd>RCDT</Cd>
                        <SubFmlyCd>VCOM</SubFmlyCd>
                    </Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls><Amt Ccy="CHF">not-a-number</Amt></TxDtls>
            </NtryDtls>
        </Ntry>
        """
        xml = _build_camt_xml(namespace=CAMT_053_001_08_NS, entries_xml=entries_xml)
        with self.assertRaises(CamtParseError):
            parse_camt_file(io.BytesIO(xml))


class PaymentImportUploadViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="admin", password="secret", is_staff=True, is_superuser=True
        )
        self.client = Client()
        self.client.cookies.load({settings.LANGUAGE_COOKIE_NAME: "de"})
        self.client.force_login(self.user)
        self.upload_url = reverse("admin:kmuhelper_paymentimport_upload")

    def _post_xml(self, content: bytes, filename: str = "statement.xml"):
        uploaded = SimpleUploadedFile(filename, content, content_type="application/xml")
        return self.client.post(self.upload_url, {"file": uploaded})

    def test_upload_v04_and_v08_create_imports_and_prevent_duplicates(self):
        v04_xml = _build_camt_xml(
            namespace=CAMT_053_001_04_NS,
            msgid="UPLOAD-V04-1",
            entries_xml="""
            <Ntry>
                <Amt Ccy="CHF">45.00</Amt>
                <CdtDbtInd>CRDT</CdtDbtInd>
                <Sts>BOOK</Sts>
                <ValDt><Dt>2026-03-10</Dt></ValDt>
                <BkTxCd>
                    <Domn>
                        <Cd>PMNT</Cd>
                        <Fmly><Cd>RCDT</Cd><SubFmlyCd>VCOM</SubFmlyCd></Fmly>
                    </Domn>
                </BkTxCd>
                <NtryDtls>
                    <TxDtls>
                        <Amt Ccy="CHF">45.00</Amt>
                        <RltdPties>
                            <Dbtr><Nm>Hans V04</Nm></Dbtr>
                            <DbtrAcct><Id><IBAN>CH9300762011623852957</IBAN></Id></DbtrAcct>
                        </RltdPties>
                        <RmtInf>
                            <Strd>
                                <CdtrRefInf><Ref>000000000000000000001000001</Ref></CdtrRefInf>
                            </Strd>
                        </RmtInf>
                    </TxDtls>
                </NtryDtls>
            </Ntry>
            """,
        )
        resp_v04 = self._post_xml(v04_xml, "v04.xml")
        imp_v04 = PaymentImport.objects.get(data_msgid="UPLOAD-V04-1")
        self.assertRedirects(
            resp_v04, reverse("admin:kmuhelper_paymentimport_process", args=[imp_v04.pk])
        )
        entry_v04 = PaymentImportEntry.objects.get(parent=imp_v04)
        self.assertEqual(entry_v04.name, "Hans V04")
        self.assertEqual(entry_v04.valuedate, date(2026, 3, 10))
        self.assertEqual(entry_v04.amount, 45.0)

        v08_xml = _build_camt_xml(
            namespace=CAMT_053_001_08_NS,
            msgid="UPLOAD-V08-1",
            entries_xml="""
            <Ntry>
                <Amt Ccy="CHF">99.50</Amt>
                <CdtDbtInd>CRDT</CdtDbtInd>
                <Sts><Cd>BOOK</Cd></Sts>
                <ValDt><Dt>2026-03-11</Dt></ValDt>
                <BkTxCd>
                    <Domn>
                        <Cd>PMNT</Cd>
                        <Fmly><Cd>RCDT</Cd><SubFmlyCd>VCOM</SubFmlyCd></Fmly>
                    </Domn>
                    <Prtry><Cd>1000</Cd></Prtry>
                </BkTxCd>
                <NtryDtls>
                    <TxDtls>
                        <Amt Ccy="CHF">99.50</Amt>
                        <RltdPties>
                            <Dbtr><Pty><Nm>Anna V08</Nm></Pty></Dbtr>
                            <DbtrAcct><Id><IBAN>CH5604835012345678009</IBAN></Id></DbtrAcct>
                        </RltdPties>
                        <RmtInf>
                            <Strd>
                                <CdtrRefInf><Ref>000000000000000000001100006</Ref></CdtrRefInf>
                                <AddtlRmtInf>Ref Info</AddtlRmtInf>
                            </Strd>
                        </RmtInf>
                    </TxDtls>
                </NtryDtls>
            </Ntry>
            """,
        )
        resp_v08 = self._post_xml(v08_xml, "v08.xml")
        imp_v08 = PaymentImport.objects.get(data_msgid="UPLOAD-V08-1")
        self.assertRedirects(
            resp_v08, reverse("admin:kmuhelper_paymentimport_process", args=[imp_v08.pk])
        )
        entry_v08 = PaymentImportEntry.objects.get(parent=imp_v08)
        self.assertEqual(entry_v08.name, "Anna V08")
        self.assertEqual(entry_v08.iban, "CH5604835012345678009")
        self.assertEqual(entry_v08.additionalref, "Ref Info")
        self.assertEqual(entry_v08.valuedate, date(2026, 3, 11))
        self.assertEqual(entry_v08.amount, 99.5)

        # Duplicate MsgId redirects to existing change view without creating another record
        resp_dup = self._post_xml(v08_xml, "v08_dup.xml")
        self.assertRedirects(
            resp_dup, reverse("admin:kmuhelper_paymentimport_change", args=[imp_v08.pk])
        )
        self.assertEqual(PaymentImport.objects.filter(data_msgid="UPLOAD-V08-1").count(), 1)

    def test_upload_invalid_format_shows_validation_error(self):
        bad_ns = _build_camt_xml(
            namespace="urn:iso:std:iso:20022:tech:xsd:camt.054.001.08",
            entries_xml="",
        )
        resp = self._post_xml(bad_ns)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Die Datei liegt nicht im korrekten Format vor!")
        self.assertEqual(PaymentImport.objects.count(), 0)

        malformed = self._post_xml(b"<Document><broken>")
        self.assertEqual(malformed.status_code, 200)
        self.assertContains(malformed, "Die Datei kann nicht verarbeitet werden!")
        self.assertEqual(PaymentImport.objects.count(), 0)

    @override_settings(USE_THOUSAND_SEPARATOR=True)
    def test_process_view_renders_unlocalized_paid_amount_for_api(self):
        contact = ContactPerson.objects.create(
            name="Test Contact", phone="+41 00 000 00 00", email="contact@example.com"
        )
        receiver = PaymentReceiver.objects.create(
            internal_name="Firma A",
            invoice_name="Firma A AG",
            invoice_street="Musterstrasse",
            invoice_postcode="3000",
            invoice_city="Bern",
        )
        order = Order.objects.create(
            contact_person=contact,
            payment_receiver=receiver,
            is_paid=False,
            paid_on=None,
            paid_amount=None,
            invoice_date=date(2026, 11, 1),
        )
        OrderItem.objects.create(
            order=order,
            article_number="A1",
            name="Prod",
            product_price=1234.50,
            vat_rate=0.0,
        )
        order.second_save()

        payment_import = PaymentImport.objects.create(
            data_msgid="PROCESS-L10N-1",
            data_creationdate=datetime(2026, 11, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        PaymentImportEntry.objects.create(
            parent=payment_import,
            ref=f"{order.pk:022d}00001",
            valuedate=date(2026, 11, 12),
            amount=1234.50,
            currency="CHF",
            name="Max Muster",
        )

        resp = self.client.get(
            reverse("admin:kmuhelper_paymentimport_process", args=[payment_import.pk])
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        paid_on_match = re.search(r'data-paid-on="([^"]+)"', html)
        paid_amount_match = re.search(r'data-paid-amount="([^"]+)"', html)
        self.assertIsNotNone(paid_on_match)
        self.assertIsNotNone(paid_amount_match)
        self.assertEqual(paid_on_match.group(1), "2026-11-12")
        self.assertEqual(paid_amount_match.group(1), "1234.5")

        api_resp = self.client.post(
            reverse("kmuhelper:api-orders-set-paid", args=[order.pk]),
            {
                "paid_on": paid_on_match.group(1),
                "paid_amount": paid_amount_match.group(1),
            },
        )
        self.assertEqual(api_resp.status_code, 200)
        order.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertEqual(order.paid_on, date(2026, 11, 12))
        self.assertEqual(order.paid_amount, 1234.5)
