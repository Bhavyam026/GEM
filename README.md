# GeM Mumbai–Palghar Tender Tracker

A free dashboard and local collector for NPCIL, BARC and AEES GeM tenders relevant to Mumbai, Navi Mumbai, Palghar, Boisar and Tarapur.

## Scope and verification

- Buyers: Nuclear Power Corporation of India Limited (NPCIL), Bhabha Atomic Research Centre (BARC), Atomic Energy Education Society (AEES).
- Categories: AMC & maintenance, CCTV & surveillance, networking, electrical, fire safety and IT assets.
- **CCTV only:** Q3 is required. CCTV Q1/Q2 or missing/conflicting Q-tier evidence is rejected or held for review.
- Other categories do not have a Q3 restriction.
- Geography must be evidenced in the official PDF's consignee/delivery/installation section, not incidental mentions elsewhere. Conflicting city/PIN combinations are rejected for manual review.
- Active records require a valid GeM Bid Number, title, deadline, buyer, category, location evidence and unchanged original PDF.
- Secondary listings remain visibly unverified and are not counted as verified matches.

## Online scanner

`python scripts/scan_gem.py` uses the public GeM Advance Search interface. It does not bypass CAPTCHA, login, OTP, rate limits or access challenges. An incomplete run preserves the existing tender file and exits non-zero. A complete scan with zero matches is recorded as `success_no_matches`; it clears the previous verified live snapshot while preserving secondary/unverified leads. A blocked or incomplete scan preserves the previous tender data.

The scanner currently expects GeM's documented/public page markup to expose the named `csrf_bd_gem_nk` field. If GeM changes that field or presents an access challenge, the scan stops safely. It must not substitute unrelated page fields or bypass portal controls.

## Local manual PDF import (free fallback)

If GeM blocks automated access, download the original bid PDF manually in Chrome from the official GeM portal. Do not edit or re-save the PDF. Put the PDF and a JSON manifest in `inbox/`.

The importer currently supports **PDF + JSON manifest**. It does not claim to parse arbitrary saved HTML, CSV or XLSX exports. A manifest must be named `*.json` and have this shape:

```json
{
  "records": [
    {
      "bid_number": "GEM/2026/B/1234567",
      "downloaded_from_official_gem": true,
      "title": "Supply and installation of CCTV system",
      "buyer_code": "BARC",
      "category": "CCTV & Surveillance",
      "bid_end_date": "2026-12-20T17:00:00+05:30",
      "pdf_file": "GEM_2026_B_1234567.pdf",
      "official_listing_url": "https://bidplus.gem.gov.in/showbidDocument/12345678",
      "official_pdf_url": "https://bidplus.gem.gov.in/showbidDocument/12345678"
    }
  ]
}
```

Set `downloaded_from_official_gem` to true only after you personally download that exact original PDF from the official GeM portal. This is an operator attestation, not cryptographic proof of origin. Copy the bid details and exact official GeM URLs from the tender's GeM page. The importer checks that the PDF is a real PDF, corroborates the Bid Number and title, checks the labelled buyer-organisation, Ministry and Department fields, finds target geography in the consignee/delivery section, rejects conflicting city/PIN combinations, corroborates the deadline, and checks the category. For CCTV it requires explicit Q3 evidence. Image-only PDFs or missing fields fail closed and require manual review.

The PDF is archived byte-for-byte under `data/pdfs/`; SHA-256 and byte size are stored with the record. A manual import is labelled separately from a live public GeM scan: it is operator-attested, not proof that the portal was automatically scanned. Successful imports merge into existing data and do not delete other records because an inbox is not a complete search snapshot.

Run manually from the repository root:

```bat
py -3.8 scripts/import_local.py --input-dir inbox
```

The scheduled `run_local_scan.bat` runs the online scan and then processes this inbox. If there are no JSON manifests, the import step is a no-op. The runner publishes data/status changes to GitHub; Render serves the static dashboard. The runner no longer creates or modifies Task Scheduler entries on every execution.

## Scheduling

Run `install_local_scan_task.bat` once from the repository root and approve its confirmation prompt to create Windows Task Scheduler entries for 09:00, 11:00, 13:00, 15:00 and 17:00 IST, Monday through Saturday, under the current Windows account. The installer then applies missed-run and wake-from-sleep settings. The separate daily 11:00 AM task is not created by the runner anymore.

The scheduled task uses interactive-user mode (`/IT`): the Windows account must be signed in for the task to run. A fully shut-down PC cannot run a local task. Windows Task Scheduler installation and its last-run result must be checked on that PC; a repository file alone does not prove that tasks are installed. Scheduling starts the collector, not guaranteed GeM retrieval. If GeM changes its public page or returns an access challenge, the online scan stops safely; manual PDF import can still process files already placed in `inbox/`.

## Python compatibility and tests

Target local runtime: Python 3.8.10. GitHub Actions runs the unit suite on Python 3.8 and 3.11.

```bat
py -3.8 -m pip install -r requirements.txt
py -3.8 -m unittest discover -s tests -v
```

## Data files

- `data/tenders.json`: verified records and clearly labelled unverified leads.
- `data/status.json`: online scan status plus local import status.
- `data/pdfs/`: original PDF bytes; only cleaned up by the complete online scanner after a successful full scan.
