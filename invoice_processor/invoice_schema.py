from copy import deepcopy
import unicodedata


def object_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TEXT = {"type": ["string", "null"]}
AMOUNT = {"type": ["integer", "null"]}
API_FIELDS = (
    "partner_code", "invoice_number", "issue_date", "due_date", "currency",
    "subtotal", "tax_amount", "total_amount",
)
INTEGER_FIELDS = {"subtotal", "tax_amount", "total_amount", "quantity", "unit_price", "amount"}
LINE_SCHEMA = object_schema({
    "description": TEXT,
    "quantity": AMOUNT,
    "unit": TEXT,
    "unit_price": AMOUNT,
    "amount": AMOUNT,
    "tax_code": {"type": ["string", "null"], "enum": ["T10", "T08", None]},
})
TAX_SUMMARY_SCHEMA = object_schema({
    "tax_code": LINE_SCHEMA["properties"]["tax_code"],
    "taxable_amount": AMOUNT,
    "tax_amount": AMOUNT,
})
INVOICE_SCHEMA = object_schema({
    "supplier": TEXT,
    "registration_no": TEXT,
    "invoice_number": TEXT,
    "issue_date": TEXT,
    "due_date": TEXT,
    "currency": TEXT,
    "tax_summary": {"type": "array", "items": TAX_SUMMARY_SCHEMA},
    "lines": {"type": "array", "items": LINE_SCHEMA},
    "subtotal": AMOUNT,
    "tax_amount": AMOUNT,
    "total_amount": AMOUNT,
})


def normalize_tax_code(value):
    if not isinstance(value, str):
        return value
    text = "".join(unicodedata.normalize("NFKC", value).upper().split())
    if not text:
        return None
    return {
        "10%": "T10", "10.0%": "T10", "T10": "T10",
        "8%": "T08", "8.0%": "T08", "T08": "T08",
    }.get(text, value)


def normalize_tax_codes(invoice):
    invoice = deepcopy(invoice)
    if isinstance(invoice, dict) and isinstance(invoice.get("lines"), list):
        for line in invoice["lines"]:
            if isinstance(line, dict) and "tax_code" in line:
                line["tax_code"] = normalize_tax_code(line["tax_code"])
        summaries = invoice.get("tax_summary", [])
        if not isinstance(summaries, list):
            return invoice
        for summary in summaries:
            if isinstance(summary, dict) and "tax_code" in summary:
                summary["tax_code"] = normalize_tax_code(summary["tax_code"])
        if len(summaries) != 1 or not isinstance(summaries[0], dict):
            return invoice
        summary = summaries[0]
        code = summary.get("tax_code")
        lines = invoice["lines"]
        if code not in ("T10", "T08") or not lines:
            return invoice
        if any(
            not isinstance(line, dict)
            or type(line.get("amount")) is not int or line["amount"] < 0
            or line.get("tax_code") not in (None, code)
            for line in lines
        ):
            return invoice
        base = summary.get("taxable_amount")
        tax = summary.get("tax_amount")
        rate = 10 if code == "T10" else 8
        if (
            type(base) is int and base > 0 and type(tax) is int
            and base == invoice.get("subtotal") == sum(line["amount"] for line in lines)
            and tax == invoice.get("tax_amount") == base * rate // 100
        ):
            for line in lines:
                if line.get("tax_code") is None:
                    line["tax_code"] = code
    return invoice


def fill_missing_fields(payload):
    payload = normalize_tax_codes(payload)
    missing = []

    def fill(row, fields, prefix=""):
        for field in fields:
            value = row.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                row[field] = 0 if field in INTEGER_FIELDS else ""
                missing.append(prefix + field)

    fill(payload, API_FIELDS)
    payload["lines"] = payload.get("lines") or [{}]
    for index, line in enumerate(payload["lines"], start=1):
        fill(line, LINE_SCHEMA["properties"], f"lines[{index}].")
    return payload, missing


def check_shape(value, schema, path="invoice"):
    """Check model JSON types without trusting the model's schema compliance."""
    expected = schema["type"]
    types = expected if isinstance(expected, list) else [expected]
    matches = {
        "null": value is None,
        "string": isinstance(value, str),
        "integer": type(value) is int,
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
    }
    if not any(matches[kind] for kind in types):
        raise ValueError(f"{path}: expected {types}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: unsupported value {value!r}")
    if isinstance(value, dict):
        if set(value) != set(schema["properties"]):
            raise ValueError(f"{path}: missing or unexpected fields")
        for key, field_schema in schema["properties"].items():
            check_shape(value[key], field_schema, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            check_shape(item, schema["items"], f"{path}[{index}]")
