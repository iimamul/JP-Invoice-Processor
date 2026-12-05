import unicodedata
import re

import requests

from .invoice_schema import API_FIELDS, LINE_SCHEMA, normalize_tax_codes


BASE_URL = "http://localhost:8080"
HEADERS = {"X-API-Key": "demo-key-1234"}


class AccountingError(Exception):
    def __init__(self, message, uncertain=False, code=None, details=None):
        super().__init__(message)
        self.uncertain = uncertain
        self.code = code
        self.details = details


def api_request(method, path, payload=None):
    is_write = method == "POST"
    try:
        response = requests.request(
            method, BASE_URL + path, headers=HEADERS, json=payload, timeout=(5, 30),
        )
    except requests.RequestException as exc:
        raise AccountingError(
            f"Accounting API request failed: {exc}", uncertain=is_write,
        ) from exc
    try:
        body = response.json()
        if not isinstance(body, dict) or type(body.get("success")) is not bool:
            raise ValueError("Invalid response envelope")
    except ValueError as exc:
        raise AccountingError("Accounting API returned an invalid response.", uncertain=is_write) from exc
    if not response.ok or not body["success"]:
        error = body.get("error") or {}
        if not isinstance(error, dict):
            error = {}
        raise AccountingError(
            f"{error.get('code', response.status_code)}: "
            f"{error.get('message', 'Accounting request failed')} "
            f"{error.get('details') or ''}",
            uncertain=is_write and response.status_code >= 500,
            code=error.get("code"),
            details=error.get("details"),
        )
    data = body.get("data")
    if not isinstance(data, dict):
        raise AccountingError("Accounting API returned invalid data.", uncertain=is_write)
    return data


def get_partners():
    data = api_request("GET", "/partners")
    partners = data.get("partners")
    if not isinstance(partners, list) or any(
        not isinstance(partner, dict)
        or not all(isinstance(partner.get(key), str) for key in ("name", "registration_no", "partner_code"))
        or not isinstance(partner.get("aliases"), list)
        or not all(isinstance(alias, str) for alias in partner["aliases"])
        for partner in partners
    ):
        raise AccountingError("Accounting API returned an invalid supplier master.")
    return partners


def normalize_name(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def match_pdf_supplier(text_pages, partners):
    lines = [line.strip() for page in text_pages for line in page.splitlines() if line.strip()]
    matches = set()
    for partner in partners:
        names = [normalize_name(name) for name in [partner["name"], *partner["aliases"]]]
        for index, line in enumerate(lines):
            recipient = " ".join(lines[index:index + 2])
            if "御中" in recipient or "様" in recipient:
                continue
            if not any(name in normalize_name(line) for name in names):
                continue
            nearby = "\n".join(lines[index:index + 6])
            registration = re.escape(partner["registration_no"])
            if re.search(r"(?<![A-Za-z0-9])" + registration + r"(?![A-Za-z0-9])", nearby):
                matches.add(partner["partner_code"])
    return next(iter(matches)) if len(matches) == 1 else None


def prepare_payload(invoice, partners):
    invoice = normalize_tax_codes(invoice)
    supplier = invoice.get("supplier") or ""
    registration_no = invoice.get("registration_no") or ""
    matches = [
        partner for partner in partners
        if partner["registration_no"] == registration_no.strip()
        and normalize_name(supplier) in {
            normalize_name(name) for name in [partner["name"], *partner["aliases"]]
        }
    ]
    payload = {key: invoice.get(key) for key in API_FIELDS}
    payload["lines"] = invoice.get("lines", [])
    payload["partner_code"] = matches[0]["partner_code"] if len(matches) == 1 else None
    return payload


def find_registered(payload):
    records = api_request("GET", "/invoices").get("invoices")
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise AccountingError("Accounting API returned an invalid invoice list.")
    return next((
        record for record in records
        if record.get("partner_code") == payload["partner_code"]
        and record.get("invoice_number") == payload["invoice_number"]
    ), None)


def register_invoice(payload):
    if find_registered(payload) is not None:
        raise AccountingError(
            "DUPLICATE_INVOICE: this supplier/invoice number is already registered.",
            code="DUPLICATE_INVOICE",
        )
    result = api_request("POST", "/invoices", payload)
    if not isinstance(result.get("accounting_id"), str):
        raise AccountingError("Registration response has no accounting ID.", uncertain=True)
    return result


def api_error_findings(error, payload):
    details = error.details if isinstance(error.details, dict) else {}

    def finding(field, message=None):
        match = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", field)
        if match:
            value = payload["lines"][int(match[1]) - 1].get(match[2])
        else:
            value = payload.get(field)
        sent = "(empty)" if value is None or value == "" else str(value)
        return {
            "field": field,
            "message": f"API: sent {sent}. {message or str(error)}",
        }

    if error.code == "AMOUNT_MISMATCH":
        for field, expected, basis in (
            ("subtotal", "expected_subtotal", "sum of item amounts"),
            ("tax_amount", "expected_tax", "item amounts and tax codes"),
            ("total_amount", "expected_total", "subtotal plus tax"),
        ):
            if expected in details:
                return [finding(field, f"Expected {details[expected]} from {basis}; check those values.")]
    elif error.code == "VALIDATION_ERROR":
        line = re.search(r"lines\[(\d+)\]\.(\w+)", str(error))
        if line and line[2] in LINE_SCHEMA["properties"]:
            index = int(line[1])
            lines = payload.get("lines", [])
            if index < len(lines) and isinstance(lines[index], dict):
                field = f"lines[{index + 1}].{line[2]}"
                message = str(error).replace(line[0], f"Item {index + 1} {line[2]}")
                return [finding(field, message)]
        for field in re.findall(r"'([a-z_]+)'", str(error)):
            if field in API_FIELDS:
                return [finding(field)]
        if "Only JPY is supported" in str(error):
            return [finding("currency")]
    elif error.code == "PARTNER_NOT_FOUND":
        return [finding("partner_code")]
    elif error.code == "DUE_DATE_BEFORE_ISSUE_DATE":
        return [finding("due_date", f"Must be on or after issue_date {payload.get('issue_date')}.")]
    elif error.code == "UNKNOWN_TAX_CODE":
        unknown = details.get("unknown_tax_codes")
        if not isinstance(unknown, list):
            return []
        return [
            finding(f"lines[{index}].tax_code", str(error))
            for index, line in enumerate(payload.get("lines", []), start=1)
            if line.get("tax_code") in unknown
        ]
    elif error.code == "DUPLICATE_INVOICE":
        return [finding("invoice_number", f"Already registered for supplier {payload.get('partner_code')}.")]
    return []
