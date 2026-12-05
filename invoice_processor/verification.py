import re
import unicodedata
from datetime import date
from .invoice_schema import INTEGER_FIELDS, normalize_tax_code, normalize_tax_codes


def invoice_findings(invoice, check_supplier=True, missing_fields=()):
    invoice = normalize_tax_codes(invoice)
    issues = []

    def add(field, message):
        issues.append({"field": field, "message": message})

    required_text = ["invoice_number"]
    if check_supplier:
        required_text.extend(("supplier", "registration_no"))
    for field in required_text:
        if not invoice[field] or not invoice[field].strip():
            add(field, f"{field}: missing.")
    if invoice["currency"] != "JPY":
        add("currency", "currency: must be JPY; confirm the original invoice.")

    dates = {}
    for field in ("issue_date", "due_date"):
        value = invoice[field]
        try:
            if not value or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError
            dates[field] = date.fromisoformat(value)
        except ValueError:
            add(field, f"{field}: missing or invalid YYYY-MM-DD date.")
    if len(dates) == 2 and dates["due_date"] < dates["issue_date"]:
        add("due_date", "Due date precedes issue date.")

    lines = invoice["lines"]
    if not lines:
        add("lines", "No line items extracted.")
    taxable = {}
    amounts_complete = bool(lines)
    tax_complete = True
    for index, line in enumerate(lines, start=1):
        for field in ("description", "unit"):
            if not line[field] or not line[field].strip():
                add(f"lines[{index}].{field}", f"Line {index}: missing {field}.")
        amount = line["amount"]
        if type(amount) is not int:
            amounts_complete = False
            add(f"lines[{index}].amount", f"Line {index}: amount must be an integer.")
        tax_code = normalize_tax_code(line["tax_code"])
        if tax_code not in ("T10", "T08"):
            tax_complete = False
            add(f"lines[{index}].tax_code", f"Line {index}: missing supported tax code.")
        elif type(amount) is int:
            code = tax_code
            taxable[code] = taxable.get(code, 0) + amount
        for field in ("quantity", "unit_price"):
            if line[field] is not None and type(line[field]) is not int:
                add(f"lines[{index}].{field}", f"Line {index}: {field} must be an integer or blank.")
        if (
            all(type(line[field]) is int for field in ("quantity", "unit_price", "amount"))
            and not any(f"lines[{index}].{field}" in missing_fields for field in ("quantity", "unit_price"))
        ):
            if line["quantity"] * line["unit_price"] != amount:
                add(
                    f"lines[{index}].amount",
                    f"Line {index}: quantity times unit price differs from amount.",
                )

    for field in ("subtotal", "tax_amount", "total_amount"):
        if type(invoice[field]) is not int:
            add(field, f"{field}: must be an integer.")
    if amounts_complete:
        subtotal = sum(line["amount"] for line in lines)
        if type(invoice["subtotal"]) is int and invoice["subtotal"] != subtotal:
            add("subtotal", f"Subtotal differs from line sum ({subtotal}).")
        if tax_complete:
            rates = {"T10": 10, "T08": 8}
            tax = sum(amount * rates[code] // 100 for code, amount in taxable.items())
            if type(invoice["tax_amount"]) is int and invoice["tax_amount"] != tax:
                add("tax_amount", f"Tax differs from tax-code subtotal calculation ({tax}).")
            if type(invoice["total_amount"]) is int and invoice["total_amount"] != subtotal + tax:
                add("total_amount", f"Total differs from subtotal plus tax ({subtotal + tax}).")
    return issues


def payload_findings(payload, missing_fields=()):
    issues = invoice_findings(payload, check_supplier=False, missing_fields=missing_fields)
    issues = [issue for issue in issues if issue["field"] not in missing_fields]
    for field in missing_fields:
        if field == "partner_code":
            continue
        name = field.rsplit(".", 1)[-1]
        message = "Value could not be found; using 0." if name in INTEGER_FIELDS else "Value could not be found."
        issues.append({"field": field, "message": message})
    if not payload["partner_code"]:
        issues.insert(0, {"field": "partner_code", "message": "Choose a supplier (partner_code is missing)."})
    return issues


def check_invoice(invoice):
    return [finding["message"] for finding in invoice_findings(invoice)]


def compare_invoices(primary, secondary, path="invoice"):
    if path == "invoice":
        primary = normalize_tax_codes(primary)
        secondary = normalize_tax_codes(secondary)
    differences = []
    if isinstance(primary, dict) and isinstance(secondary, dict):
        for key in primary:
            differences.extend(compare_invoices(primary[key], secondary.get(key), f"{path}.{key}"))
    elif isinstance(primary, list) and isinstance(secondary, list):
        if len(primary) != len(secondary):
            differences.append(f"{path}: line counts disagree.")
        for index, (left, right) in enumerate(zip(primary, secondary), start=1):
            differences.extend(compare_invoices(left, right, f"{path}[{index}]"))
    else:
        if path.endswith(".tax_code"):
            primary = normalize_tax_code(primary)
            secondary = normalize_tax_code(secondary)
        if isinstance(primary, str) and isinstance(secondary, str):
            primary = unicodedata.normalize("NFKC", primary).strip()
            secondary = unicodedata.normalize("NFKC", secondary).strip()
        if primary != secondary:
            differences.append(f"{path}: models disagree.")
    return differences
