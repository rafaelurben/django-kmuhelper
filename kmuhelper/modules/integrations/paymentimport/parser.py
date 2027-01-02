"""Parser for ISO 20022 camt.053 (001.04 and 001.08) statements under Swiss Payment Standards."""

from dataclasses import dataclass
from xml.etree.ElementTree import Element

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, parse as parse_xml

CAMT_053_001_04_NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.04"
CAMT_053_001_08_NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"

SUPPORTED_VERSIONS: dict[str, str] = {
    CAMT_053_001_04_NS: "camt.053.001.04",
    CAMT_053_001_08_NS: "camt.053.001.08",
}

# Swiss Payment Standards (SPS) Bank Transaction Codes (Domain, Family, Sub-Family)
# for incoming QR-bill payments with agreed commercial / structured reference data.
SUPPORTED_BKTXCD: set[tuple[str, str, str]] = {
    ("PMNT", "RCDT", "VCOM"),  # Received Credit Transfer with Agreed Commercial Information
    ("PMNT", "RRCT", "VCOM"),  # Received Real-Time (Instant) Credit Transfer with VCOM (SIC5)
}


class CamtParseError(Exception):
    """Raised when a camt.053 XML file cannot be parsed or is missing required data."""


class UnsupportedCamtFormatError(CamtParseError):
    """Raised when the XML document is not a supported camt.053 version."""


@dataclass(frozen=True)
class ParsedCamtEntry:
    """Single incoming payment transaction extracted from a camt.053 statement."""

    name: str
    iban: str
    ref: str
    additionalref: str
    valuedate: str | None
    amount: float
    currency: str


@dataclass(frozen=True)
class ParsedCamtStatement:
    """Parsed metadata and incoming payment transactions from a camt.053 file."""

    version: str
    msgid: str
    creationdate: str
    entries: list[ParsedCamtEntry]
    file_format: str = "xml"


def _extract_namespace(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag[1 : tag.index("}")]
    return ""


def _find_text(element: Element, path: str) -> str:
    node = element.find(path)
    if node is not None and node.text is not None:
        return node.text.strip()
    return ""


def _get_entry_status(entry: Element, version: str) -> str:
    if version == "camt.053.001.08":
        return _find_text(entry, "./{*}Sts/{*}Cd")
    return _find_text(entry, "{*}Sts")


def _get_bktxcd(element: Element) -> tuple[str, str, str] | None:
    domn = _find_text(element, "./{*}BkTxCd/{*}Domn/{*}Cd")
    fmly = _find_text(element, "./{*}BkTxCd/{*}Domn/{*}Fmly/{*}Cd")
    subfmly = _find_text(element, "./{*}BkTxCd/{*}Domn/{*}Fmly/{*}SubFmlyCd")
    if domn and fmly and subfmly:
        return (domn, fmly, subfmly)
    return None


def _get_valuedate(entry: Element) -> str | None:
    date_text = _find_text(entry, "./{*}ValDt/{*}Dt")
    if date_text:
        return date_text
    datetime_text = _find_text(entry, "./{*}ValDt/{*}DtTm")
    if len(datetime_text) >= 10:
        return datetime_text[:10]
    return None


def _get_debtor_name(txdtls: Element, version: str) -> str:
    if version == "camt.053.001.08":
        return _find_text(txdtls, "./{*}RltdPties/{*}Dbtr/{*}Pty/{*}Nm") or _find_text(
            txdtls, "./{*}RltdPties/{*}Dbtr/{*}Agt/{*}FinInstnId/{*}Nm"
        )
    return _find_text(txdtls, "./{*}RltdPties/{*}Dbtr/{*}Nm")


def _get_additional_remittance_info(txdtls: Element) -> str:
    parts = [
        node.text.strip()
        for node in txdtls.findall("./{*}RmtInf/{*}Strd/{*}AddtlRmtInf")
        if node.text and node.text.strip()
    ]
    return " ".join(parts)


def _parse_transaction(
    txdtls: Element, entry: Element, version: str, valuedate: str | None
) -> ParsedCamtEntry:
    amt_node = txdtls.find("{*}Amt")
    if amt_node is None:
        amt_node = entry.find("{*}Amt")
    if amt_node is None or not (amt_node.text and amt_node.text.strip()):
        raise CamtParseError("Missing transaction amount (Amt)")

    try:
        amount = float(amt_node.text.strip())
    except ValueError as error:
        raise CamtParseError(f"Invalid transaction amount: {amt_node.text!r}") from error

    return ParsedCamtEntry(
        name=_get_debtor_name(txdtls, version),
        iban=_find_text(txdtls, "./{*}RltdPties/{*}DbtrAcct/{*}Id/{*}IBAN"),
        ref=_find_text(txdtls, "./{*}RmtInf/{*}Strd/{*}CdtrRefInf/{*}Ref"),
        additionalref=_get_additional_remittance_info(txdtls),
        valuedate=valuedate,
        amount=amount,
        currency=amt_node.attrib.get("Ccy", "CHF"),
    )


def _parse_entry(entry: Element, version: str) -> list[ParsedCamtEntry]:
    is_credit = _find_text(entry, "{*}CdtDbtInd") == "CRDT"
    is_reversal = _find_text(entry, "{*}RvslInd").lower() == "true"
    status = _get_entry_status(entry, version)

    if not is_credit or is_reversal or (status and status != "BOOK"):
        return []

    entry_matches_bktxcd = _get_bktxcd(entry) in SUPPORTED_BKTXCD
    valuedate = _get_valuedate(entry)
    parsed: list[ParsedCamtEntry] = []

    for txdtls in entry.findall("./{*}NtryDtls/{*}TxDtls"):
        tx_cdt_dbt = _find_text(txdtls, "{*}CdtDbtInd")
        if tx_cdt_dbt and tx_cdt_dbt != "CRDT":
            continue

        if not (entry_matches_bktxcd or _get_bktxcd(txdtls) in SUPPORTED_BKTXCD):
            continue

        parsed.append(_parse_transaction(txdtls, entry, version, valuedate))

    return parsed


def parse_camt_file(source) -> ParsedCamtStatement:
    """Parse a camt.053.001.04 or camt.053.001.08 XML file into a ParsedCamtStatement."""
    try:
        tree = parse_xml(source)
    except (ParseError, DefusedXmlException) as error:
        raise CamtParseError(str(error)) from error

    root = tree.getroot()
    namespace = _extract_namespace(str(root.tag))
    version = SUPPORTED_VERSIONS.get(namespace)
    msg = root.find("{*}BkToCstmrStmt")

    if version is None or msg is None:
        raise UnsupportedCamtFormatError(
            f"Unsupported camt namespace or missing BkToCstmrStmt: {namespace!r}"
        )

    msgid = _find_text(msg, "./{*}GrpHdr/{*}MsgId")
    creationdate = _find_text(msg, "./{*}GrpHdr/{*}CreDtTm")
    if not creationdate:
        raise CamtParseError("Missing required element GrpHdr/CreDtTm")

    entries: list[ParsedCamtEntry] = []
    for entry in msg.findall("./{*}Stmt/{*}Ntry"):
        entries.extend(_parse_entry(entry, version))

    return ParsedCamtStatement(
        version=version,
        msgid=msgid,
        creationdate=creationdate,
        entries=entries,
    )
