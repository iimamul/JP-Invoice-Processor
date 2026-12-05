import csv
import json
import re
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

from .extraction import FIELDS
from .accounting_client import prepare_payload
from .invoice_schema import API_FIELDS, LINE_SCHEMA, fill_missing_fields, normalize_tax_code, normalize_tax_codes
from .verification import compare_invoices, invoice_findings, payload_findings


def comparison_rows(primary, secondary=None):
    rows = []

    def add_row(label, left, right):
        compared_left, compared_right = left, right
        if label.endswith(": tax_code"):
            compared_left = normalize_tax_code(left)
            compared_right = normalize_tax_code(right)
        if secondary is None:
            comparison = "Not verified"
        elif compare_invoices(compared_left, compared_right):
            comparison = "Mismatch"
        else:
            comparison = "Both missing" if compared_left is None else "Match"
        rows.append({
            "Field": label,
            "Primary": left,
            "Second": right,
            "Comparison": comparison,
        })

    for key, label in FIELDS.items():
        add_row(label, primary.get(key), secondary.get(key) if secondary else None)
    primary_lines = primary.get("lines", [])
    secondary_lines = secondary.get("lines", []) if secondary else []
    if secondary is not None and len(primary_lines) != len(secondary_lines):
        add_row("Line count", len(primary_lines), len(secondary_lines))
    for index in range(max(len(primary_lines), len(secondary_lines))):
        left = primary_lines[index] if index < len(primary_lines) else {}
        right = secondary_lines[index] if index < len(secondary_lines) else {}
        for key in dict.fromkeys([*left, *right]):
            add_row(f"Line {index + 1}: {key}", left.get(key), right.get(key))
    return rows


def spreadsheet_value(value):
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def current_payload(result):
    if ("registration" in result or result.get("registration_uncertain")) and "submitted_payload" in result:
        return result["submitted_payload"]
    if "reviewed_payload" in result:
        return result["reviewed_payload"]
    if "api_payload" in result:
        return result["api_payload"]
    return prepare_payload(result.get("reviewed_data", result.get("data", {})), [])


def payload_rows(payload):
    rows = [{"Field": field, "Value": payload.get(field)} for field in API_FIELDS]
    for index, line in enumerate(payload.get("lines") or [{}], start=1):
        rows.extend(
            {"Field": f"lines[{index}].{field}", "Value": line.get(field)}
            for field in LINE_SCHEMA["properties"]
        )
    return rows


def invoice_table_rows(result):
    source, missing = fill_missing_fields(current_payload(result))
    missing = sorted(set(missing) | set(result.get("missing_fields", [])))
    second = result.get("second_data")
    if second is not None:
        second = normalize_tax_codes(second)
    findings = {}
    for finding in payload_findings(source, missing):
        findings.setdefault(finding["field"], []).append(finding["message"])
    for finding in result.get("registration_findings", []):
        findings.setdefault(finding["field"], []).append(finding["message"])
    if second is not None:
        for finding in invoice_findings(second, check_supplier=False):
            findings.setdefault(finding["field"], []).append("Second model: " + finding["message"])
    rows = []
    for item in payload_rows(source):
        label = item["Field"]
        line = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", label)
        edit_error = result.get("edit_errors", {}).get(label)
        messages = [edit_error] if edit_error else list(findings.get(label, []))
        if line and line[2] in ("description", "unit", "amount", "tax_code") and item["Value"] is None:
            if not messages:
                messages.append("Missing required value")
        if second is not None and label != "partner_code":
            second_lines = second["lines"]
            if line:
                index = int(line[1]) - 1
                value = second_lines[index].get(line[2]) if index < len(second_lines) else None
                if line[2] == "tax_code":
                    value = normalize_tax_code(value)
            else:
                value = second.get(label)
            compared_value = None if label in missing else item["Value"]
            if isinstance(value, str) and not value.strip():
                value = None
            if compare_invoices(compared_value, value):
                messages.append(f"Models disagree; second model: {value if value is not None else 'blank'}")
        if label == "partner_code":
            messages.extend(result.get("supplier_warnings", []))
            if result.get("supplier_error"):
                messages.append(result["supplier_error"])
            if result.get("source_supplier_error"):
                messages.append(result["source_supplier_error"])
        if label == "invoice_number":
            messages.extend(findings.get("lines", []))
            if second is not None and len(source["lines"]) != len(second["lines"]):
                messages.append("Model line counts differ")
            if result.get("error"):
                messages.append(result["error"])
        row = {"Field": label, "Value": "" if item["Value"] is None else str(item["Value"])}
        row["Validation"] = "; ".join(dict.fromkeys(messages)) or "OK"
        rows.append(row)
    return rows


def export_results(records):
    """Keep complete model output in JSON and provide one spreadsheet for the batch."""
    spreadsheet = StringIO(newline="")
    columns = [
        "Upload ID", "File", "Status", "Primary model", "Second model",
        "Field", "Primary", "Second", "Comparison", "Validation issues", "Error",
    ]
    writer = csv.DictWriter(spreadsheet, fieldnames=columns)
    writer.writeheader()
    for record in records:
        metadata = {
            "Upload ID": record["upload_id"],
            "File": record["filename"],
            "Status": record.get("status", "Waiting"),
            "Primary model": record.get("primary_model", ""),
            "Second model": record.get("verifier_model", ""),
            "Validation issues": "\n".join(record.get("issues", [])),
            "Error": record.get("error", ""),
        }
        rows = comparison_rows(record["data"], record.get("second_data")) if "data" in record else [{}]
        for row in rows:
            writer.writerow({
                key: spreadsheet_value(value) for key, value in {**metadata, **row}.items()
            })

    archive = BytesIO()
    reviewed_sheet = StringIO(newline="")
    reviewed_writer = csv.DictWriter(
        reviewed_sheet,
        fieldnames=["Upload ID", "File", "Status", "Field", "Reviewed value", "Accounting ID"],
    )
    reviewed_writer.writeheader()
    for record in records:
        if "reviewed_payload" in record:
            rows = payload_rows(record["reviewed_payload"])
        elif "reviewed_data" in record:
            rows = [
                {"Field": row["Field"], "Value": row["Primary"]}
                for row in comparison_rows(record["reviewed_data"])
            ]
        else:
            continue
        for row in rows:
            reviewed_writer.writerow({
                "Upload ID": spreadsheet_value(record["upload_id"]),
                "File": spreadsheet_value(record["filename"]),
                "Status": record.get("status", ""),
                "Field": row["Field"],
                "Reviewed value": spreadsheet_value(row["Value"]),
                "Accounting ID": record.get("registration", {}).get("accounting_id", ""),
            })
    with ZipFile(archive, "w", ZIP_DEFLATED) as output:
        output.writestr("comparison.csv", spreadsheet.getvalue().encode("utf-8-sig"))
        output.writestr("invoices.json", json.dumps(records, ensure_ascii=False, indent=2))
        output.writestr("reviewed.csv", reviewed_sheet.getvalue().encode("utf-8-sig"))
    return archive.getvalue()
