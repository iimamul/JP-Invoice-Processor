import streamlit as st
from time import monotonic

from invoice_processor.extraction import (
    MODEL,
    ExtractionError,
    check_model,
    extract_from_source,
    prepare_images,
    read_invoice,
)
from invoice_processor.verification import check_invoice, compare_invoices
from invoice_processor.invoice_results import export_results
from invoice_processor.review import (
    registration_candidate, register_result, show_editor, show_registration_check,
    verify_source_supplier,
)


st.set_page_config(page_title="Japanese Invoice Processor", layout="wide")
st.markdown(
    "<style>"
    ".block-container {padding-top: 1rem;}"
    "h1 {font-size: 2rem;} h2 {font-size: 1.25rem;}"
    "[data-testid='stHeader'] {background: transparent;}"
    "[data-testid='stElementToolbar'], [data-testid='stSkillsNudge'] {display: none;}"
    "</style>",
    unsafe_allow_html=True,
)
st.title("Japanese Invoice Processor")
st.write("Upload one or more invoice PDFs or images.")
with st.expander("Model and image settings", expanded=False):
    use_second_model = st.checkbox("Use a second model for additional review", value=False)
    auto_register = st.checkbox("Push automatically after extraction", value=False)
    primary_model = st.text_input("Primary vision model", value=MODEL).strip()
    verifier_model = st.text_input(
        "Second vision model",
        value="gemma3:4b",
        help="Install this model yourself in Ollama. It independently reads the same source.",
        disabled=not use_second_model,
    ).strip()
    max_image_edge = st.select_slider(
        "Maximum image edge (pixels)",
        options=[1280, 1600, 2000, 2400],
        value=1600,
        help="Smaller inputs may be faster but can lose fine Japanese text. No cropping or upscaling.",
    )
if auto_register:
    st.warning("Automatic push is enabled. Warnings do not block sending; the API may reject invalid data.")

files = st.file_uploader(
    "Choose invoices",
    type=["pdf", "png", "jpg", "jpeg"],
    accept_multiple_files=True,
)

if "invoice_results_v2" not in st.session_state:
    st.session_state.invoice_results_v2 = {}
results = st.session_state.invoice_results_v2
file_ids = {file.file_id for file in files}
for file_id in list(results):
    if file_id not in file_ids:
        del results[file_id]
    elif results[file_id]["status"] in ("Processing", "Verifying"):
        results[file_id].update(status="Interrupted", error="Processing was interrupted.")
    elif results[file_id]["status"] == "Registering":
        results[file_id].update(
            status="Registration unknown", registration_uncertain=True,
            registration_error="Registration was interrupted; check the API before resubmitting.",
        )


def status_rows():
    rows = []
    for file in files:
        result = results.get(file.file_id, {})
        status = result.get("status", "Waiting")
        if result.get("registration"):
            status = f"Registered ({result['registration']['accounting_id']})"
        rows.append({"File": file.name, "Status": status})
    return rows


def show_status(status_table):
    status_table.caption(" | ".join(f"{row['File']}: {row['Status']}" for row in status_rows()))


def request_processing():
    st.session_state.processing_invoices = True
    st.session_state.pop("processing_error", None)


def request_push(target):
    st.session_state.push_target = target


def push_files(target):
    for file in files:
        if target != "all" and target != file.file_id:
            continue
        result = results.setdefault(file.file_id, {"status": "Waiting"})
        invoice, _ = registration_candidate(result)
        if invoice is None:
            continue
        register_result(result, invoice, mode="batch" if target == "all" else "individual")


def show_push_feedback():
    errors, warnings, successes, notices = [], [], [], []
    for file in files:
        result = results.get(file.file_id, {})
        error = result.get("registration_error")
        if result.get("registration"):
            successes.append(f"{file.name}: Registered ({result['registration']['accounting_id']}).")
        elif error:
            if result.get("registration_uncertain"):
                warnings.append(
                    f"{file.name}: Registration not confirmed. {error} "
                    "Check API registration before retrying."
                )
            elif result.get("status") == "Push failed":
                findings = result.get("registration_findings", [])
                details = "; ".join(
                    f"{finding['field']}: {finding['message']}" for finding in findings
                )
                errors.append(f"{file.name}: Push failed. {details or error}")
            else:
                notices.append(f"{file.name}: {error}")
    if errors:
        st.error("\n\n".join(errors))
    if warnings:
        st.warning("\n\n".join(warnings))
    if successes:
        st.success("\n\n".join(successes))
    if notices:
        st.info("\n\n".join(notices))


def process_files(status_table, progress_message):
    if use_second_model and verifier_model == primary_model:
        raise ExtractionError("Choose a different second model.")
    check_model(primary_model, needs_vision=True)
    if use_second_model:
        check_model(verifier_model, needs_vision=True)
    pending_files = [
        file for file in files
        if "reviewed_data" not in results.get(file.file_id, {})
        and "reviewed_payload" not in results.get(file.file_id, {})
        and "edit_rows" not in results.get(file.file_id, {})
        and "registration" not in results.get(file.file_id, {})
        and not results.get(file.file_id, {}).get("registration_uncertain")
    ]
    for file in pending_files:
        previous = results.get(file.file_id, {})
        revision = previous.get("revision", 0) + 1
        results[file.file_id] = {"status": "Waiting", "revision": revision}
        if "selected_partner_code" in previous:
            results[file.file_id]["selected_partner_code"] = previous["selected_partner_code"]
    show_status(status_table)
    for file in pending_files:
        results[file.file_id]["status"] = "Processing"
        show_status(status_table)
        file_started = monotonic()
        try:
            text_pages, images = read_invoice(file.name, file.getvalue())
            verify_source_supplier(results[file.file_id], text_pages)
            images = prepare_images(images, max_image_edge)
            progress_message.info(f"{file.name}: waiting for {primary_model}...")
            data = extract_from_source(
                text_pages, images, primary_model,
                on_progress=lambda count, seconds: progress_message.info(
                    f"{file.name}: extracting - {count} output characters, {seconds:.0f}s"
                ),
            )
            issues = check_invoice(data)
            results[file.file_id].update(
                data=data,
                primary_model=primary_model,
                verifier_model=verifier_model if use_second_model else None,
                issues=issues,
                status="Verifying" if use_second_model else (
                    "Needs review" if issues else "Ready to push"
                ),
            )
            show_status(status_table)
            if use_second_model:
                progress_message.info(f"{file.name}: waiting for {verifier_model}...")
                second_data = extract_from_source(
                    text_pages, images, verifier_model,
                    on_progress=lambda count, seconds: progress_message.info(
                        f"{file.name}: verifying - {count} output characters, {seconds:.0f}s"
                    ),
                )
                issues = results[file.file_id]["issues"]
                issues.extend(
                    f"Second model: {issue}" for issue in check_invoice(second_data)
                )
                issues.extend(compare_invoices(data, second_data))
                results[file.file_id].update(
                    second_data=second_data,
                    status="Needs review" if issues else "Ready to push",
                )
        except ExtractionError as exc:
            results[file.file_id].update(
                status="Needs review" if "data" in results[file.file_id] else "Failed",
                error=str(exc),
            )
        if auto_register and "data" in results[file.file_id]:
            progress_message.info(f"{file.name}: pushing data...")
            register_result(
                results[file.file_id], results[file.file_id]["data"], mode="automatic",
                on_warning=lambda warnings: progress_message.warning(
                    f"{file.name}: pushing with {len(warnings)} warnings; see Validation."
                ),
            )
        results[file.file_id]["elapsed_seconds"] = monotonic() - file_started
        show_status(status_table)


@st.fragment
def show_results(status_table):
    processed_files = [
        file for file in files
        if any(
            key in results.get(file.file_id, {})
            for key in ("data", "error", "reviewed_data", "reviewed_payload")
        )
    ]
    if not processed_files:
        return
    show_status(status_table)
    st.subheader("API data")
    actions = st.columns(3)
    with actions[0]:
        push_button = st.empty()
    with actions[1]:
        batch_button = st.empty()
    with actions[2]:
        download_button = st.empty()
    push_target = st.session_state.pop("push_target", None)
    if push_target is not None:
        with st.spinner("Pushing data to API..."):
            push_files(push_target)
        show_status(status_table)
    show_push_feedback()
    file_names = {file.file_id: file.name for file in processed_files}
    if len(processed_files) > 1:
        selected_id = st.selectbox(
            "Invoice", options=list(file_names),
            format_func=lambda file_id: file_names[file_id],
        )
    else:
        selected_id = processed_files[0].file_id
    result = results.setdefault(selected_id, {"status": "Waiting"})
    if "data" in result and not result.get("source_supplier_checked"):
        selected_file = next(file for file in files if file.file_id == selected_id)
        try:
            text_pages, _ = read_invoice(selected_file.name, selected_file.getvalue())
            verify_source_supplier(result, text_pages)
        except ExtractionError as exc:
            result["source_supplier_error"] = str(exc)
    locked = "registration" in result or result.get("registration_uncertain", False)
    show_editor(result, selected_id, locked=locked)
    if result.get("registration_uncertain"):
        show_registration_check(result, selected_id)
    candidate, reason = registration_candidate(result)
    with push_button.container():
        st.button(
            "Push data to API", key=f"push_{selected_id}", disabled=candidate is None,
            on_click=request_push, args=(selected_id,), help=reason or "The API may reject invalid data.",
        )
    ready_count = sum(
        registration_candidate(results.get(file.file_id, {}))[0] is not None for file in files
    )
    if len(files) > 1:
        with batch_button.container():
            st.button(
                f"Push all data to API ({ready_count})",
                key="push_all", disabled=ready_count == 0,
                on_click=request_push, args=("all",),
            )
    records = [
        {**results.get(file.file_id, {}), "upload_id": file.file_id, "filename": file.name}
        for file in files
    ]
    with download_button.container():
        st.download_button(
            "Download all results", data=export_results(records),
            file_name="invoice_results.zip", mime="application/zip",
            disabled=not any(
                "data" in record or "edit_rows" in record or "error" in record
                for record in records
            ),
        )


if files:
    status_table = st.empty()

    progress_message = st.empty()
    processing = st.session_state.get("processing_invoices", False)
    st.button(
        "Processing..." if processing else "Process invoices",
        type="primary",
        disabled=processing or not primary_model or (use_second_model and not verifier_model),
        on_click=request_processing,
    )
    if "processing_error" in st.session_state:
        st.error(st.session_state.processing_error)
    if processing:
        try:
            with st.spinner("Processing invoices..."):
                process_files(status_table, progress_message)
        except ExtractionError as exc:
            st.session_state.processing_error = str(exc)
        finally:
            st.session_state.processing_invoices = False
        st.rerun()
    show_results(status_table)
