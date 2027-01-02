"""Tests for camt.053 (001.04 and 001.08) payment import parser and upload flow."""

import io
import re
from datetime import date, datetime, timezone as dt_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import NoReverseMatch, reverse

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
from kmuhelper.modules.main.models import (
    ContactPerson,
    Customer,
    Order,
    OrderItem,
    PaymentReceiver,
)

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
        self.assertEqual(imp_v04.file_format, "xml")
        self.assertEqual(imp_v04.file_version, "camt.053.001.04")
        self.assertEqual(imp_v04.file_name, "v04.xml")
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
        self.assertEqual(imp_v08.file_format, "xml")
        self.assertEqual(imp_v08.file_version, "camt.053.001.08")
        self.assertEqual(imp_v08.file_name, "v08.xml")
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
        entry = PaymentImportEntry.objects.create(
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
            reverse("admin:kmuhelper_paymentimport_mark_paid", args=[payment_import.pk]),
            {
                "entry_id": entry.pk,
                "order_id": order.pk,
                "paid_on": paid_on_match.group(1),
                "paid_amount": paid_amount_match.group(1),
            },
        )
        self.assertEqual(api_resp.status_code, 200)
        order.refresh_from_db()
        entry.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertEqual(order.paid_on, date(2026, 11, 12))
        self.assertEqual(order.paid_amount, 1234.5)
        self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.MANUAL_MATCHED)
        self.assertIn(order, entry.orders.all())


class PaymentImportProcessingWorkflowTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="admin_proc", password="secret", is_staff=True, is_superuser=True
        )
        self.client = Client()
        self.client.cookies.load({settings.LANGUAGE_COOKIE_NAME: "de"})
        self.client.force_login(self.user)
        self.upload_url = reverse("admin:kmuhelper_paymentimport_upload")

        self.contact = ContactPerson.objects.create(
            name="Contact", phone="+41 00 000 00 00", email="c@example.com"
        )
        self.receiver = PaymentReceiver.objects.create(
            internal_name="Firma",
            invoice_name="Firma AG",
            invoice_street="Strasse 1",
            invoice_postcode="3000",
            invoice_city="Bern",
        )
        self.customer = Customer.objects.create(first_name="Max", last_name="Muster")

    def _create_order(
        self,
        price: float = 100.0,
        *,
        customer=None,
        is_paid: bool = False,
        is_shipped: bool = False,
        status: str = "pending",
    ) -> Order:
        order = Order.objects.create(
            contact_person=self.contact,
            payment_receiver=self.receiver,
            customer=customer,
            is_paid=is_paid,
            is_shipped=is_shipped,
            status=status,
            invoice_date=date(2026, 3, 1),
        )
        OrderItem.objects.create(
            order=order,
            article_number="A1",
            name="Item",
            product_price=price,
            vat_rate=0.0,
        )
        order.second_save()
        return order

    def _build_tx_xml(
        self,
        *,
        amount: str,
        ref: str,
        name: str = "Max Muster",
        iban: str = "CH9300762011623852957",
        valuedate: str = "2026-03-10",
        currency: str = "CHF",
    ) -> str:
        return f"""
        <Ntry>
            <Amt Ccy="{currency}">{amount}</Amt>
            <CdtDbtInd>CRDT</CdtDbtInd>
            <Sts><Cd>BOOK</Cd></Sts>
            <ValDt><Dt>{valuedate}</Dt></ValDt>
            <BkTxCd>
                <Domn>
                    <Cd>PMNT</Cd>
                    <Fmly><Cd>RCDT</Cd><SubFmlyCd>VCOM</SubFmlyCd></Fmly>
                </Domn>
            </BkTxCd>
            <NtryDtls>
                <TxDtls>
                    <Amt Ccy="{currency}">{amount}</Amt>
                    <RltdPties>
                        <Dbtr><Pty><Nm>{name}</Nm></Pty></Dbtr>
                        <DbtrAcct><Id><IBAN>{iban}</IBAN></Id></DbtrAcct>
                    </RltdPties>
                    <RmtInf>
                        <Strd>
                            <CdtrRefInf><Ref>{ref}</Ref></CdtrRefInf>
                        </Strd>
                    </RmtInf>
                </TxDtls>
            </NtryDtls>
        </Ntry>
        """

    def _post_xml(self, content: bytes, filename: str = "statement.xml"):
        uploaded = SimpleUploadedFile(filename, content, content_type="application/xml")
        return self.client.post(self.upload_url, {"file": uploaded})

    def test_auto_processes_unambiguous_match_and_skips_duplicates_and_cancelled(self):
        perfect_order = self._create_order(
            120.0, customer=self.customer, is_shipped=True, status="pending"
        )
        dup_order = self._create_order(80.0, customer=self.customer)
        cancelled_order = self._create_order(50.0, customer=self.customer, status="cancelled")

        entries_xml = (
            self._build_tx_xml(
                amount="120.00",
                ref=perfect_order.get_qr_reference_number().replace(" ", ""),
            )
            + self._build_tx_xml(
                amount="80.00",
                ref=dup_order.get_qr_reference_number().replace(" ", ""),
                valuedate="2026-03-10",
            )
            + self._build_tx_xml(
                amount="80.00",
                ref=dup_order.get_qr_reference_number().replace(" ", ""),
                valuedate="2026-03-11",
            )
            + self._build_tx_xml(
                amount="50.00",
                ref=cancelled_order.get_qr_reference_number().replace(" ", ""),
            )
        )
        xml = _build_camt_xml(
            namespace=CAMT_053_001_08_NS,
            msgid="AUTO-PROC-1",
            entries_xml=entries_xml,
        )

        resp = self._post_xml(xml, "march_2026.xml")
        imp = PaymentImport.objects.get(data_msgid="AUTO-PROC-1")
        self.assertRedirects(resp, reverse("admin:kmuhelper_paymentimport_process", args=[imp.pk]))
        # Import stays unprocessed until manually confirmed
        self.assertFalse(imp.is_processed)
        self.assertEqual(imp.file_format, "xml")
        self.assertEqual(imp.file_version, "camt.053.001.08")
        self.assertEqual(imp.file_name, "march_2026.xml")

        # Perfect order was auto-processed
        perfect_order.refresh_from_db()
        self.assertTrue(perfect_order.is_paid)
        self.assertEqual(perfect_order.paid_on, date(2026, 3, 10))
        self.assertEqual(perfect_order.paid_amount, 120.0)
        self.assertEqual(perfect_order.status, "completed")

        perfect_entry = imp.entries.get(amount=120.0)
        self.assertEqual(perfect_entry.status, PaymentImportEntry.ProcessingStatus.AUTO_MATCHED)
        self.assertEqual(list(perfect_entry.orders.all()), [perfect_order])
        self.assertEqual(list(perfect_entry.customers.all()), [self.customer])

        # Duplicate order paid twice in same file -> NEITHER auto-processed
        dup_order.refresh_from_db()
        self.assertFalse(dup_order.is_paid)
        dup_entries = list(imp.entries.filter(amount=80.0))
        self.assertEqual(len(dup_entries), 2)
        for entry in dup_entries:
            self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.UNPROCESSED)
            self.assertEqual(entry.orders.count(), 0)

        # Cancelled order -> NOT auto-processed
        cancelled_order.refresh_from_db()
        self.assertFalse(cancelled_order.is_paid)
        cancelled_entry = imp.entries.get(amount=50.0)
        self.assertEqual(cancelled_entry.status, PaymentImportEntry.ProcessingStatus.UNPROCESSED)

        # Reloading process context places auto-processed entry in "processed", NOT "alreadypaid"
        ctx = imp.get_processing_context()
        self.assertEqual(len(ctx["processed"]), 1)
        self.assertEqual(ctx["processed"][0]["payment"], perfect_entry)
        self.assertEqual(len(ctx["alreadypaid"]), 0)
        self.assertEqual(len(ctx["ready"]), 3)

    def test_auto_process_skips_duplicate_across_previous_import(self):
        order = self._create_order(60.0, customer=self.customer)
        ref = order.get_qr_reference_number().replace(" ", "")

        prev_import = PaymentImport.objects.create(
            data_msgid="PREV-IMP-1",
            data_creationdate=datetime(2026, 3, 9, 12, 0, tzinfo=dt_timezone.utc),
        )
        PaymentImportEntry.objects.create(
            parent=prev_import,
            ref=ref,
            iban="CH9300762011623852957",
            valuedate=date(2026, 3, 9),
            amount=60.0,
            currency="CHF",
            name="Max Muster",
        )

        xml = _build_camt_xml(
            namespace=CAMT_053_001_08_NS,
            msgid="NEXT-IMP-1",
            entries_xml=self._build_tx_xml(amount="60.00", ref=ref),
        )
        self._post_xml(xml)
        imp = PaymentImport.objects.get(data_msgid="NEXT-IMP-1")

        order.refresh_from_db()
        self.assertFalse(order.is_paid)
        entry = imp.entries.get()
        self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.UNPROCESSED)

    def test_manual_mark_paid_links_multiple_orders_m2m_and_reload_keeps_processed(self):
        order1 = self._create_order(40.0, customer=self.customer)
        order2 = self._create_order(60.0, customer=self.customer)
        imp = PaymentImport.objects.create(
            data_msgid="MANUAL-M2M-1",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        entry = PaymentImportEntry.objects.create(
            parent=imp,
            ref=order1.get_qr_reference_number().replace(" ", ""),
            valuedate=date(2026, 3, 12),
            amount=100.0,
            currency="CHF",
            name="Max Muster",
        )

        mark_paid_url = reverse("admin:kmuhelper_paymentimport_mark_paid", args=[imp.pk])
        resp1 = self.client.post(
            mark_paid_url,
            {
                "entry_id": entry.pk,
                "order_id": order1.pk,
                "paid_on": "2026-03-12",
                "paid_amount": "40.0",
            },
        )
        self.assertEqual(resp1.status_code, 200)
        self.assertTrue(resp1.json()["success"])

        resp2 = self.client.post(
            mark_paid_url,
            {
                "entry_id": entry.pk,
                "order_id": order2.pk,
                "paid_on": "2026-03-12",
            },
        )
        self.assertEqual(resp2.status_code, 200)

        entry.refresh_from_db()
        self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.MANUAL_MATCHED)
        self.assertEqual(set(entry.orders.all()), {order1, order2})
        self.assertEqual(list(entry.customers.all()), [self.customer])

        order2.refresh_from_db()
        self.assertTrue(order2.is_paid)
        self.assertEqual(order2.paid_amount, 60.0)
        self.assertEqual(order2.paid_on, date(2026, 3, 12))

        # Reloading process view places entry in processed, not unclear/alreadypaid
        ctx = imp.get_processing_context()
        self.assertEqual(len(ctx["processed"]), 1)
        self.assertEqual(set(ctx["processed"][0]["orders"]), {order1, order2})
        self.assertEqual(len(ctx["unclear"]), 0)
        self.assertEqual(len(ctx["alreadypaid"]), 0)

        # Process page renders cleanly with multiple linked orders
        process_resp = self.client.get(
            reverse("admin:kmuhelper_paymentimport_process", args=[imp.pk])
        )
        self.assertEqual(process_resp.status_code, 200)
        self.assertContains(process_resp, "Bereits verarbeitete Zahlungen (1)")
        self.assertContains(process_resp, "Verknüpfte Bestellungen (2)")

    def test_set_entry_status_ignored_and_unprocessed(self):
        imp = PaymentImport.objects.create(
            data_msgid="IGNORE-1",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        entry = PaymentImportEntry.objects.create(
            parent=imp,
            ref="UNKNOWN-REF",
            valuedate=date(2026, 3, 12),
            amount=15.0,
            currency="CHF",
            name="Unknown Payer",
        )

        # Unknown entry renders properly on process page (bugfix verification)
        resp_before = self.client.get(
            reverse("admin:kmuhelper_paymentimport_process", args=[imp.pk])
        )
        self.assertEqual(resp_before.status_code, 200)
        self.assertContains(resp_before, "Unknown Payer")
        self.assertContains(resp_before, "UNKNOWN-REF")

        set_status_url = reverse("admin:kmuhelper_paymentimport_set_status", args=[imp.pk])
        resp_ign = self.client.post(
            set_status_url,
            {"entry_id": entry.pk, "status": PaymentImportEntry.ProcessingStatus.IGNORED},
        )
        self.assertEqual(resp_ign.status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.IGNORED)

        ctx = imp.get_processing_context()
        self.assertEqual(len(ctx["processed"]), 1)
        self.assertEqual(len(ctx["unknown"]), 0)

        # Invalid status rejected
        resp_bad = self.client.post(
            set_status_url,
            {"entry_id": entry.pk, "status": "auto_matched"},
        )
        self.assertEqual(resp_bad.status_code, 400)

        # Reset back to unprocessed
        resp_reset = self.client.post(
            set_status_url,
            {"entry_id": entry.pk, "status": PaymentImportEntry.ProcessingStatus.UNPROCESSED},
        )
        self.assertEqual(resp_reset.status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.status, PaymentImportEntry.ProcessingStatus.UNPROCESSED)

    def test_mark_paid_permissions_and_validation_and_old_api_removed(self):
        with self.assertRaises(NoReverseMatch):
            reverse("kmuhelper:api-orders-set-paid", args=[1])

        order = self._create_order(30.0)
        imp1 = PaymentImport.objects.create(
            data_msgid="PERM-1",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        imp2 = PaymentImport.objects.create(
            data_msgid="PERM-2",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        entry_other = PaymentImportEntry.objects.create(parent=imp2, amount=30.0, currency="CHF")
        entry_ok = PaymentImportEntry.objects.create(parent=imp1, amount=30.0, currency="CHF")

        url = reverse("admin:kmuhelper_paymentimport_mark_paid", args=[imp1.pk])

        # Entry belonging to a different PaymentImport returns 404
        resp_wrong_parent = self.client.post(
            url, {"entry_id": entry_other.pk, "order_id": order.pk}
        )
        self.assertEqual(resp_wrong_parent.status_code, 404)

        # Staff with only change_paymentimport (missing change_order) gets 403
        staff = User.objects.create_user(username="limited_staff", password="secret", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="change_paymentimport"))
        staff_client = Client()
        staff_client.force_login(staff)
        resp_denied = staff_client.post(url, {"entry_id": entry_ok.pk, "order_id": order.pk})
        self.assertEqual(resp_denied.status_code, 403)

    def test_notes_editable_on_process_page_and_admin_change_view(self):
        imp = PaymentImport.objects.create(
            data_msgid="NOTES-1",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        process_url = reverse("admin:kmuhelper_paymentimport_process", args=[imp.pk])

        # Save notes without marking import as processed
        resp_save = self.client.post(
            process_url, {"notes": "Waiting on customer reply", "action": "save_notes"}
        )
        self.assertRedirects(resp_save, process_url)
        imp.refresh_from_db()
        self.assertEqual(imp.notes, "Waiting on customer reply")
        self.assertFalse(imp.is_processed)

        # Finalize processing also persists updated notes
        resp_done = self.client.post(process_url, {"notes": "Resolved via refund"})
        self.assertRedirects(resp_done, reverse("admin:kmuhelper_paymentimport_changelist"))
        imp.refresh_from_db()
        self.assertEqual(imp.notes, "Resolved via refund")
        self.assertTrue(imp.is_processed)

        # Notes are also editable via standard Django admin change view
        change_url = reverse("admin:kmuhelper_paymentimport_change", args=[imp.pk])
        resp_admin = self.client.post(
            change_url,
            {
                "is_processed": "on",
                "notes": "Edited from admin",
                "entries-TOTAL_FORMS": "0",
                "entries-INITIAL_FORMS": "0",
                "entries-MIN_NUM_FORMS": "0",
                "entries-MAX_NUM_FORMS": "1000",
            },
        )
        self.assertRedirects(resp_admin, reverse("admin:kmuhelper_paymentimport_changelist"))
        imp.refresh_from_db()
        self.assertEqual(imp.notes, "Edited from admin")

    def test_customer_merge_preserves_payment_import_entries_and_order_id_hardening(self):
        other_customer = Customer.objects.create(first_name="Duplicate", last_name="Muster")
        imp = PaymentImport.objects.create(
            data_msgid="MERGE-1",
            data_creationdate=datetime(2026, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
        )
        entry = PaymentImportEntry.objects.create(
            parent=imp,
            ref="000000000000000000000000000",
            amount=10.0,
            currency="CHF",
        )
        entry.customers.add(other_customer)

        # All-zero ref returns None instead of empty string
        self.assertIsNone(entry.order_id())
        entry.ref = "00000000000000000000AB00001"
        self.assertIsNone(entry.order_id())

        self.customer.combine_with_customer(other_customer)
        entry.refresh_from_db()
        self.assertIn(self.customer, entry.customers.all())
