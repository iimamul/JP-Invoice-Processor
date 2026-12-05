from copy import deepcopy
import re

import streamlit as st

from .accounting_client import (
    AccountingError, find_registered, get_partners, match_pdf_supplier, prepare_payload, register_invoice,
    api_error_findings,
)
from .invoice_schema import API_FIELDS, INTEGER_FIELDS, LINE_SCHEMA, fill_missing_fields
from .invoice_results import current_payload, invoice_table_rows
from .verification import payload_findings


def parse_integer(value, label):
    value = ("" if value is None else str(value)).strip()
    if not value:
        return None
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)", value):
        raise ValueError(f"{label}: enter an integer without decimals or currency symbols.")
    return int(value.replace(",", ""))


def registration_candidate(result):
    if "registration" in result:
        return None, "Already registered"
    if result.get("registration_uncertain"):
        return None, "Registration outcome must be checked first"
    if not any(key in result for key in ("data", "reviewed_data", "reviewed_payload")):
        return None, "Process the invoice or enter data first"
    invoice = result.get("reviewed_payload", result.get("api_payload", result.get("data")))
    if invoice is None:
        return None, "No extracted or edited data"
    return invoice, None


def register_result(result, invoice, mode, on_warning=None):
    """Record warnings, then let the unchanged API decide whether to accept the data."""
    result.pop("registration_error", None)
    result.pop("registration_findings", None)
    payload = invoice
    try:
        payload = deepcopy(invoice) if "partner_code" in invoice else prepare_payload(invoice, get_partners())
        if result.get("source_partner_code"):
            payload["partner_code"] = result["source_partner_code"]
        if "selected_partner_code" in result:
            payload["partner_code"] = result["selected_partner_code"]
        payload, missing = fill_missing_fields(payload)
        result["missing_fields"] = sorted(set(result.get("missing_fields", [])) | set(missing))
        if payload["partner_code"]:
            result["missing_fields"] = [field for field in result["missing_fields"] if field != "partner_code"]
        result["api_payload"] = deepcopy(payload)
        result["submitted_payload"] = deepcopy(payload)
        result["registration_mode"] = mode
        result["submission_warnings"] = payload_findings(payload, result["missing_fields"])
        result["submission_warnings"].extend(
            {"field": "partner_code", "message": message}
            for message in result.get("supplier_warnings", [])
        )
        result["submission_model_issues"] = list(result.get("issues", []))
        if result.get("error"):
            result["submission_model_issues"].append(result["error"])
        warnings = [
            finding["message"] for finding in result["submission_warnings"]
        ] + result["submission_model_issues"]
        if warnings and on_warning is not None:
            on_warning(list(dict.fromkeys(warnings)))
        result["status"] = "Registering"
        result["registration"] = register_invoice(payload)
        result["status"] = "Registered"
    except AccountingError as exc:
        result["registration_error"] = str(exc)
        result["registration_findings"] = api_error_findings(exc, payload)
        result["status"] = "Push failed"
        if exc.uncertain:
            result["registration_uncertain"] = True
            result["status"] = "Registration unknown"


def update_review(result, rows, changed_fields=()):
    result.pop("registration_error", None)
    result.pop("registration_findings", None)
    payload = {field: None for field in API_FIELDS}
    payload["partner_code"] = current_payload(result)["partner_code"]
    lines = {}
    result["edit_errors"] = {}
    for row in rows:
        field = row["Field"]
        value = ("" if row["Value"] is None else str(row["Value"])).strip() or None
        match = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", field)
        name = match[2] if match else field
        if name in INTEGER_FIELDS:
            try:
                value = parse_integer(value, field)
            except ValueError as exc:
                result["edit_errors"][field] = str(exc)
        if match:
            line = lines.setdefault(int(match[1]), {key: None for key in LINE_SCHEMA["properties"]})
            line[name] = value
        elif field in API_FIELDS:
            payload[field] = value
    payload["lines"] = [lines[index] for index in sorted(lines)]
    payload, missing = fill_missing_fields(payload)
    retained = set(result.get("missing_fields", [])) - set(changed_fields)
    result["missing_fields"] = sorted(retained | set(missing))
    result["reviewed_payload"] = payload
    result["review_issues"] = [
        finding["message"] for finding in payload_findings(payload, result["missing_fields"])
    ]
    result["status"] = "Ready to push with warnings" if result["review_issues"] else "Ready to push"
    result["editor_version"] = result.get("editor_version", 0) + 1


def commit_table_edit(result, widget_key, rows, section):
    updated = deepcopy(rows)
    values = {row["Field"]: row for row in updated}
    changed_fields = []
    for index, changes in st.session_state[widget_key]["edited_rows"].items():
        for column, value in changes.items():
            if column == "Validation":
                continue
            field = column if section == "header" else f"lines[{int(index) + 1}].{column}"
            values[field]["Value"] = value
            changed_fields.append(field)
    update_review(result, updated, changed_fields)


@st.cache_data(ttl=60, show_spinner="Loading suppliers...")
def supplier_options():
    return get_partners()


def verify_source_supplier(result, text_pages):
    try:
        result["source_partner_code"] = match_pdf_supplier(text_pages, supplier_options()) if text_pages else None
        result["source_supplier_checked"] = True
        result.pop("source_supplier_error", None)
    except AccountingError as exc:
        result["source_supplier_error"] = "PDF supplier check failed: " + str(exc)


def select_supplier(result, key):
    payload = deepcopy(current_payload(result))
    payload["partner_code"] = st.session_state[key]
    result["selected_partner_code"] = payload["partner_code"]
    result["missing_fields"] = [
        field for field in result.get("missing_fields", []) if field != "partner_code"
    ]
    if "data" in result or "reviewed_payload" in result or "reviewed_data" in result:
        result["reviewed_payload"] = payload
    else:
        result["api_payload"] = payload
    result.pop("registration_error", None)
    result.pop("registration_findings", None)
    result["status"] = "Ready to push with warnings" if payload_findings(
        payload, result.get("missing_fields", [])
    ) else "Ready to push"
    result["editor_version"] = result.get("editor_version", 0) + 1


def show_editor(result, file_id, locked=False):
    try:
        partners = supplier_options()
        result.pop("supplier_error", None)
    except AccountingError as exc:
        partners = []
        result["supplier_error"] = str(exc)
    if "api_payload" not in result:
        result["api_payload"] = prepare_payload(result.get("reviewed_data", result.get("data", {})), partners)
    elif "reviewed_payload" not in result and not result["api_payload"]["partner_code"] and partners:
        matched = prepare_payload(result.get("data", {}), partners)
        result["api_payload"]["partner_code"] = matched["partner_code"]
    payload, missing = fill_missing_fields(current_payload(result))
    if result.get("source_partner_code") and not locked:
        payload["partner_code"] = result["source_partner_code"]
    if "selected_partner_code" in result and not locked:
        payload["partner_code"] = result["selected_partner_code"]
        if payload["partner_code"]:
            missing = [field for field in missing if field != "partner_code"]
    result["missing_fields"] = sorted(set(result.get("missing_fields", [])) | set(missing))
    if payload["partner_code"]:
        result["missing_fields"] = [field for field in result["missing_fields"] if field != "partner_code"]
    if not locked:
        result["reviewed_payload" if "reviewed_payload" in result else "api_payload"] = payload
    result["supplier_warnings"] = []
    if partners and payload["partner_code"]:
        for label, source in (
            ("Extracted", result.get("reviewed_data", result.get("data"))),
            ("Second-model", result.get("second_data")),
        ):
            if source is None:
                continue
            matched = prepare_payload(source, partners)["partner_code"]
            if matched is None:
                if result.get("source_partner_code") == payload["partner_code"] and label == "Extracted":
                    result["supplier_warnings"].append("Model supplier disagrees; matched printed PDF name and registration.")
                else:
                    result["supplier_warnings"].append(f"{label} supplier could not be matched; verify your selection.")
            elif matched != payload["partner_code"]:
                result["supplier_warnings"].append(f"{label} supplier differs from your selection.")
    if result.get("source_partner_code") and result["source_partner_code"] != payload["partner_code"]:
        result["supplier_warnings"].append("Selected supplier differs from the printed PDF issuer.")
    codes = ["", *[partner["partner_code"] for partner in partners]]
    if payload["partner_code"] not in codes:
        codes.append(payload["partner_code"])
    names = {partner["partner_code"]: partner["name"] for partner in partners}
    supplier_key = f"supplier_v2_{file_id}_{result.get('revision', 0)}"
    if (
        supplier_key not in st.session_state or locked
        or ("selected_partner_code" not in result and st.session_state[supplier_key] != payload["partner_code"])
    ):
        st.session_state[supplier_key] = payload["partner_code"]
    st.selectbox(
        "Supplier (partner_code)", options=codes, key=supplier_key, disabled=locked,
        format_func=lambda code: "Choose supplier" if not code else f"{code} - {names.get(code, '')}",
        on_change=select_supplier, args=(result, supplier_key),
    )
    rows = invoice_table_rows(result)
    header = {}
    header_issues = []
    items = {}
    item_issues = {}
    for row in rows:
        field = row["Field"]
        if field == "partner_code":
            if row["Validation"] != "OK":
                header_issues.append(f"{field}: {row['Validation']}")
            continue
        match = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", field)
        if match:
            index, column = int(match[1]), match[2]
            items.setdefault(index, {})[column] = row["Value"]
            if row["Validation"] != "OK":
                item_issues.setdefault(index, []).append(f"{column}: {row['Validation']}")
        else:
            header[field] = row["Value"]
            if row["Validation"] != "OK":
                header_issues.append(f"{field}: {row['Validation']}")
    header["Validation"] = "; ".join(header_issues) or "OK"
    for index, item in items.items():
        item["Validation"] = "; ".join(item_issues.get(index, [])) or "OK"
    key = f"edit_v2_{file_id}_{result.get('revision', 0)}_{result.get('editor_version', 0)}"
    for section, data in (("header", [header]), ("items", list(items.values()))):
        st.data_editor(
            data, disabled=True if locked else ["Validation"],
            column_config={column: st.column_config.TextColumn(column) for column in data[0]},
            hide_index=True, key=f"{key}_{section}",
            on_change=commit_table_edit, args=(result, f"{key}_{section}", rows, section),
        )


def check_registration_result(result):
    result.pop("registration_findings", None)
    try:
        record = find_registered(result["submitted_payload"])
        if record is None:
            result["registration_uncertain"] = False
            result["status"] = "Ready to push"
            result["registration_error"] = "No matching registration found; retry is now available."
        else:
            result["registration_error"] = (
                f"API contains {record.get('accounting_id')}; resubmission blocked. "
                "The API list does not return full line details."
            )
            result["existing_registration"] = record
    except AccountingError as exc:
        result["registration_error"] = str(exc)


def show_registration_check(result, file_id):
    st.button(
        "Check API registration", key=f"reconcile_{file_id}",
        on_click=check_registration_result, args=(result,),
    )
