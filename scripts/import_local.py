#!/usr/bin/env python3
"""Import operator-downloaded GeM PDFs using a strict JSON manifest.

This does not fetch GeM pages, automate browser access, or bypass access controls.
A human downloads the original PDF from GeM and supplies listing metadata in JSON.
Only records whose key fields are corroborated by selectable PDF text are published.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from scripts.scan_gem import (
        BASE, BUYERS, IST, category_for, clean, location_evidence_text,
        location_matches, normalize, now_ist, parse_date, q_tier_for,
        target_ministry_department, valid_bid_number, valid_deadline,
        write_json_atomic,
    )
    from scripts.pdf_extract import extract_pdf_text, save_original_pdf
except ModuleNotFoundError:
    from scan_gem import (
        BASE, BUYERS, IST, category_for, clean, location_evidence_text,
        location_matches, normalize, now_ist, parse_date, q_tier_for,
        target_ministry_department, valid_bid_number, valid_deadline,
        write_json_atomic,
    )
    from pdf_extract import extract_pdf_text, save_original_pdf

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ALLOWED_CATEGORIES = (
    "AMC & Maintenance", "CCTV & Surveillance", "Networking",
    "Electrical", "Fire Safety", "IT Assets",
)


def sha256_bytes(content):
    return hashlib.sha256(content).hexdigest()


def deadline_is_in_pdf(deadline, pdf_text):
    """Require the manifest deadline's calendar date to appear in the PDF text."""
    value = clean(deadline)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            day = datetime.strptime(value, "%Y-%m-%d").date()
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            day = parsed.date()
    except ValueError:
        return False
    formats = ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d %B %Y")
    haystack = normalize(pdf_text)
    for fmt in formats:
        candidate = normalize(day.strftime(fmt))
        if candidate and candidate in haystack:
            return True
    return False


def labelled_pdf_value(pdf_text, labels):
    """Extract a labelled GeM PDF field from the field's own line."""
    names = "|".join(re.escape(label) for label in labels)
    match = re.search(
        r"(?im)^\\s*(?:" + names + r")\\s*[:：]\\s*([^\\r\\n]{1,240})",
        pdf_text,
    )
    return clean(match.group(1)) if match else ""


def buyer_field_from_pdf(pdf_text):
    return labelled_pdf_value(
        pdf_text,
        ("Organisation Name", "Organization Name", "Buyer Organisation", "Buyer Organization", "Buyer Name"),
    )


def validate_manifest_record(record, inbox_dir):
    """Validate one manifest entry and return a normalized tracker record."""
    if not isinstance(record, dict):
        raise ValueError("manifest record must be a JSON object")

    bid_number = clean(record.get("bid_number"))
    title = clean(record.get("title"))
    buyer_code = clean(record.get("buyer_code")).upper()
    category = clean(record.get("category"))
    deadline = parse_date(record.get("bid_end_date"))
    pdf_name = clean(record.get("pdf_file"))
    pdf_url = clean(record.get("official_pdf_url"))
    listing_url = clean(record.get("official_listing_url"))

    if not valid_bid_number(bid_number):
        raise ValueError("invalid GeM Bid Number")
    if not title:
        raise ValueError(bid_number + ": missing title")
    if record.get("downloaded_from_official_gem") is not True:
        raise ValueError(bid_number + ": explicitly confirm downloaded_from_official_gem=true")
    if buyer_code not in BUYERS:
        raise ValueError(bid_number + ": buyer must be NPCIL, BARC or AEES")
    if category not in ALLOWED_CATEGORIES:
        raise ValueError(bid_number + ": category is outside the configured tracker scope")
    if not valid_deadline(deadline):
        raise ValueError(bid_number + ": missing or invalid bid_end_date")
    if not pdf_name or os.path.basename(pdf_name) != pdf_name or not pdf_name.lower().endswith(".pdf"):
        raise ValueError(bid_number + ": pdf_file must be a PDF filename located directly in inbox")
    if not pdf_url.startswith(BASE + "/"):
        raise ValueError(bid_number + ": official_pdf_url must be copied from bidplus.gem.gov.in")
    if not listing_url.startswith(BASE + "/"):
        raise ValueError(bid_number + ": official_listing_url must be copied from bidplus.gem.gov.in")

    inbox_root = Path(inbox_dir).resolve()
    pdf_path = (inbox_root / pdf_name).resolve()
    if pdf_path.parent != inbox_root or not pdf_path.is_file():
        raise ValueError(bid_number + ": referenced PDF is missing or outside inbox")
    content = pdf_path.read_bytes()
    if not content.startswith(b"%PDF") or len(content) > 25 * 1024 * 1024:
        raise ValueError(bid_number + ": input is not a valid PDF or exceeds 25 MB")

    pdf_text = extract_pdf_text(content)
    if not pdf_text:
        raise ValueError(bid_number + ": PDF has no selectable text; OCR/manual review is required")
    normalized_pdf = normalize(pdf_text)
    if normalize(bid_number) not in normalized_pdf:
        raise ValueError(bid_number + ": Bid Number is not present in the PDF text")
    if normalize(title) not in normalized_pdf:
        raise ValueError(bid_number + ": tender title is not corroborated by the PDF text")

    buyer_name = BUYERS[buyer_code]["name"]
    buyer_field = buyer_field_from_pdf(pdf_text)
    buyer_normalized = normalize(buyer_field)
    aliases = BUYERS[buyer_code].get("aliases", (buyer_name,))
    buyer_ok = any(
        normalize(alias) and normalize(alias) != normalize(buyer_code)
        and normalize(alias) in buyer_normalized
        for alias in aliases
    )
    if not buyer_ok:
        buyer_ok = bool(re.search(
            r"(?<![A-Za-z0-9])" + re.escape(buyer_code) + r"(?![A-Za-z0-9])",
            buyer_field, re.I
        ))
    if not buyer_field or not buyer_ok:
        raise ValueError(bid_number + ": buyer organisation field is missing or does not match the selected buyer")

    ministry_value = labelled_pdf_value(pdf_text, ("Ministry", "Ministry/State Name", "Ministry Name"))
    department_value = labelled_pdf_value(pdf_text, ("Department", "Department Name"))
    if not target_ministry_department(ministry_value, department_value):
        raise ValueError(bid_number + ": labelled Ministry / Department fields do not confirm PMO / Department of Atomic Energy")

    evidence = location_evidence_text(pdf_text)
    locations = location_matches(evidence)
    if not locations:
        raise ValueError(bid_number + ": target geography is not evidenced in the PDF consignee/delivery section")

    detected_category = category_for(title + " " + pdf_text)
    if detected_category != category:
        raise ValueError(
            bid_number + ": manifest category does not match PDF/title classification "
            "(detected " + (detected_category or "none") + ")"
        )

    q_tier = "Not applicable"
    if category == "CCTV & Surveillance":
        q_tier = q_tier_for(title, pdf_text)
        if q_tier != "Q3":
            raise ValueError(bid_number + ": CCTV is accepted only when Q3 is explicitly present in the PDF")

    if not deadline_is_in_pdf(deadline, pdf_text):
        raise ValueError(bid_number + ": bid end date is not corroborated by the PDF text")

    archived_path = save_original_pdf(content, bid_number, DATA)
    archived_file = ROOT / archived_path
    if archived_file.read_bytes() != content:
        raise ValueError(bid_number + ": archived PDF bytes differ from the input PDF")

    return {
        "bid_number": bid_number,
        "title": title,
        "buyer": buyer_name,
        "buyer_code": buyer_code,
        "location": " / ".join(locations),
        "category": category,
        "gem_category_tier": q_tier,
        "bid_end_date": deadline,
        "url": listing_url,
        "pdf_url": pdf_url,
        "pdf_count": 1,
        "pdf_local_path": archived_path,
        "pdf_sha256": sha256_bytes(content),
        "pdf_size_bytes": len(content),
        "pdf_verified": True,
        "source_attested": True,
        "source_type": "Official GeM PDF (manual download)",
        "verification_status": "PDF content checks passed; downloaded manually from GeM",
        "is_priority": True,
        "raw_text": clean(pdf_text)[:12000],
        "first_seen": now_ist().isoformat(timespec="seconds"),
    }


def load_manifests(inbox_dir):
    inbox = Path(inbox_dir)
    if not inbox.is_dir():
        return []
    return sorted(path for path in inbox.glob("*.json") if path.is_file())


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Import manually downloaded official GeM PDFs")
    parser.add_argument("--input-dir", default=str(ROOT / "inbox"), help="Folder containing PDFs and JSON manifests")
    args = parser.parse_args()

    inbox = Path(args.input_dir).resolve()
    manifests = load_manifests(inbox)
    if not manifests:
        print(json.dumps({"import_status": "no_input", "message": "No JSON manifests found; existing data unchanged."}))
        return 0

    tenders_path = DATA / "tenders.json"
    status_path = DATA / "status.json"
    try:
        old_records = json.loads(tenders_path.read_text(encoding="utf-8"))
        if not isinstance(old_records, list):
            raise ValueError("data/tenders.json must contain a JSON array")
    except Exception as exc:
        print("Cannot safely read existing tender data: " + str(exc), file=sys.stderr)
        return 2

    status = {}
    if status_path.exists():
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
            if not isinstance(status, dict):
                raise ValueError("data/status.json must contain a JSON object")
        except Exception as exc:
            print("Cannot safely read existing scan status: " + str(exc), file=sys.stderr)
            return 2

    imported = {}
    errors = []
    for manifest_path in manifests:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            rows = manifest.get("records") if isinstance(manifest, dict) else None
            if not isinstance(rows, list) or not rows:
                raise ValueError("manifest must contain a non-empty 'records' array")
            for row in rows:
                item = validate_manifest_record(row, inbox)
                imported["bid:" + item["bid_number"].upper()] = item
        except Exception as exc:
            errors.append(manifest_path.name + ": " + str(exc))

    if errors or not imported:
        status["last_local_import_success"] = False
        status["last_local_import_ist"] = now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST")
        status["local_import_status"] = "failed_verification"
        status["local_import_warning"] = "; ".join(errors[:8]) or "No verified PDF records were imported"
        write_json_atomic(status_path, status)
        print(json.dumps({"import_status": "failed_verification", "errors": errors}, indent=2))
        return 2

    merged = {}
    for old in old_records:
        if isinstance(old, dict):
            key = "bid:" + clean(old.get("bid_number")).upper() if clean(old.get("bid_number")) else ""
            if key:
                merged[key] = old
    for key, item in imported.items():
        old = merged.get(key, {})
        # A direct live GeM scan remains the stronger provenance if both exist.
        if old.get("source_type") == "Official GeM public listing" and old.get("pdf_verified") is True:
            continue
        item["first_seen"] = old.get("first_seen") or item["first_seen"]
        item["is_new"] = key not in merged
        merged[key] = item

    output = sorted(
        merged.values(),
        key=lambda item: (item.get("bid_end_date") or "9999", item.get("buyer_code", ""), item.get("title", "")),
    )
    write_json_atomic(tenders_path, output)
    status["last_local_import_success"] = True
    status["last_local_import_ist"] = now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST")
    status["local_import_status"] = "success"
    status["local_imported_count"] = len(imported)
    status["local_import_warning"] = ""
    write_json_atomic(status_path, status)
    print(json.dumps({
        "import_status": "success",
        "manifests_processed": len(manifests),
        "records_imported": len(imported),
        "records_total": len(output),
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
