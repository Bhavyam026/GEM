#!/usr/bin/env python3
"""Public GeM collector restricted to NPCIL, BARC and AEES.

Uses only public BidPlus pages. It does not bypass CAPTCHA, login, OTP,
rate limits or other access controls. An incomplete scan never replaces data.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
from http.cookiejar import CookieJar

try:
    from scripts.pdf_extract import extract_detail_documents, extract_pdf_text, save_original_pdf
except ModuleNotFoundError:
    from pdf_extract import extract_detail_documents, extract_pdf_text, save_original_pdf

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BASE = "https://bidplus.gem.gov.in"
ALL_BIDS = BASE + "/all-bids"
ADVANCE_SEARCH = BASE + "/advance-search"
SEARCH_API = BASE + "/search-bids"
IST = timezone(timedelta(hours=5, minutes=30), name="IST")
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
REQUEST_DELAY = 0.75
MAX_PAGES_PER_BUYER = 500

BUYERS = {
    "NPCIL": {
        "name": "Nuclear Power Corporation of India Limited",
        "organization": "NUCLEAR POWER CORPORATION OF INDIA LIMITED",
        "aliases": ("NUCLEAR POWER CORPORATION OF INDIA LIMITED", "NPCIL"),
    },
    "BARC": {
        "name": "Bhabha Atomic Research Centre",
        "organization": "Bhabha Atomic Research Centre",
        "aliases": ("Bhabha Atomic Research Centre", "BARC"),
    },
    "AEES": {
        "name": "Atomic Energy Education Society",
        "organization": "Atomic Energy Education Society (AEES)",
        "aliases": ("Atomic Energy Education Society (AEES)", "Atomic Energy Education Society", "AEES"),
    },
}

MINISTRY = "PMO"
DEPARTMENT = "Department of Atomic Energy"
PAGE_SIZE = 10

SEARCH_TERMS = {
    # Specific equipment/work categories take precedence over generic AMC/O&M wording.
    "CCTV & Surveillance": ("CCTV", "NVR", "DVR", "IP Camera", "Video Surveillance", "Surveillance Camera"),
    "Networking": ("Networking", "Network equipment", "Network", "LAN Switch", "Router", "Optical Fiber", "Network Switch", "Firewall"),
    "Electrical": (
        "O&M of Electrical Work", "Electrical Work", "Electrical Panel", "PLC SCADA",
        "Electrical Cable", "Earthing", "Electrical Wiring", "Lighting Fixture",
        "Ceiling Fan", "Exhaust Fan", "LED Bulb", "Bulb", "Tube Light", "Street Light",
        "Bulkhead Light", "Power Cable", "Copper Cable", "MCB", "MCCB", "Transformer",
        "Electric Motor", "Switchgear", "Switch Gear", "LT Panel", "HT Panel",
        "Distribution Panel", "Control Panel", "Electrical Maintenance",
    ),
    "Fire Safety": ("Fire Alarm", "Fire Safety", "Fire Extinguisher", "Smoke Detector", "Fire Detection"),
    "IT Assets": ("Desktop Computer", "Laptop", "Computer Monitor", "Printer", "IT Equipment", "Server"),
    "AMC & Maintenance": ("Annual Maintenance Contract", "Annual Maintenance", "AMC", "Comprehensive Annual Maintenance", "Comprehensive Maintenance Contract", "CAMC", "CMC", "Operation and Maintenance", "O&M", "Maintenance Services", "Maintenance Contract"),
}


def now_ist():
    return datetime.now(IST)


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize(value):
    return re.sub(r"[^a-z0-9]+", " ", clean(value).lower()).strip()


def normalize_bid_number(value):
    return re.sub(r"\s+", "", clean(value).upper())


def canonical_url(value):
    value = clean(value)
    if not value:
        return ""
    p = urlsplit(value)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))


def record_key(record):
    number = normalize_bid_number(record.get("bid_number", ""))
    if number:
        return "bid:" + number
    url = canonical_url(record.get("url", ""))
    if url:
        return "url:" + url
    return "text:" + hashlib.sha256(clean(record.get("raw_text", "")).encode()).hexdigest()


def dedupe_records(records):
    result = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        key = record_key(record)
        if key in result:
            first_seen = result[key].get("first_seen") or record.get("first_seen")
            result[key].update({k: v for k, v in record.items() if v not in (None, "")})
            result[key]["first_seen"] = first_seen
        else:
            result[key] = dict(record)
            result[key]["id"] = key
    return result


def first_value(doc, *keys):
    for key in keys:
        value = doc.get(key, "")
        if isinstance(value, list):
            value = value[0] if value else ""
        if value not in (None, ""):
            return clean(value)
    return ""


def doc_fields(doc):
    return {
        "bid_number": first_value(doc, "b_bid_number"),
        "bid_id": first_value(doc, "b_id"),
        "category_raw": first_value(doc, "b_category_name"),
        "title": first_value(doc, "bbt_title"),
        "department": first_value(doc, "ba_official_details_deptName"),
        "ministry": first_value(doc, "ba_official_details_minName"),
        "start": first_value(doc, "final_start_date_sort"),
        "end": first_value(doc, "final_end_date_sort"),
    }


def buyer_field_text(doc, fields):
    values = [fields.get("department", ""), fields.get("ministry", "")]
    for key, value in doc.items():
        key_low = key.lower()
        if any(marker in key_low for marker in ("org", "buyer", "agency", "purchaser")):
            if isinstance(value, list):
                values.extend(value)
            else:
                values.append(value)
    return clean(" ".join(clean(value) for value in values if value))


def buyer_matches(buyer_key, buyer_fields, *detail_sources):
    all_text = " ".join(clean(source) for source in (buyer_fields, *detail_sources) if source)
    normalized_text = normalize(all_text)
    aliases = BUYERS[buyer_key].get("aliases", (BUYERS[buyer_key]["name"],))
    acronym = normalize(buyer_key)
    if any(
        normalize(alias) and normalize(alias) != acronym and normalize(alias) in normalized_text
        for alias in aliases
    ):
        return True
    # Accept an acronym only from explicit buyer/organisation fields, never
    # merely because it appears somewhere in a technical specification.
    acronym = buyer_key
    return bool(re.search(
        r"(?<![A-Za-z0-9])" + re.escape(acronym) + r"(?![A-Za-z0-9])",
        clean(buyer_fields), re.I
    ))


def target_ministry_department(ministry, department, *detail_sources):
    """Require the exact PMO / Department of Atomic Energy scope."""
    ministry_text = normalize(" ".join([clean(ministry), *[clean(x) for x in detail_sources if x]]))
    department_text = normalize(" ".join([clean(department), *[clean(x) for x in detail_sources if x]]))
    pmo_ok = bool(re.search(r"\bpmo\b", ministry_text)) or "prime minister s office" in ministry_text
    department_ok = "department of atomic energy" in department_text
    return pmo_ok and department_ok


def category_for(text):
    low = clean(text).lower()
    for category, terms in SEARCH_TERMS.items():
        if any(term.lower() in low for term in terms):
            return category
    return ""


def q_tier_for(*sources):
    """Return Q3 only when explicitly evidenced; Q2 is rejected, conflicts are manual."""
    text = " ".join(clean(source) for source in sources if source)
    tiers = set(re.findall(r"\bQ\s*[-:]?\s*([234])\b", text, re.I))
    if len(tiers) != 1:
        return "manual_review"
    tier = next(iter(tiers))
    return "Q" + tier if tier == "3" else "rejected"


def office_name_for(*sources):
    """Read GeM's Office Name separately from its buyer organisation."""
    text = " ".join(clean(source) for source in sources if source)
    match = re.search(
        r"(?:Office Name|कार्यालय का नाम)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9 .&()/-]{0,30}?)(?=\s+(?:Contact|Grievance|Organisation|Department|Item Category)\b|[\u0900-\u097F]|$)",
        text, re.I
    )
    return clean(match.group(1)).strip(" .|:-") if match else ""


def location_evidence_text(*sources):
    """Limit geography checks to consignee/delivery fields, excluding later bid clauses."""
    text = " ".join(clean(source) for source in sources if source)
    low = text.lower()
    markers = (
        "consignees/reporting officer and quantity",
        "delivery location",
        "place of delivery",
        "installation location",
        "delivery address",
        "ship to",
    )
    section_ends = (
        "buyer added bid specific terms and conditions",
        "buyer added terms and conditions",
        "additional terms and conditions",
        "general terms and conditions",
        "documents required",
        "technical specifications",
        "scope of work",
    )
    snippets = []
    for marker in markers:
        start = 0
        while True:
            pos = low.find(marker, start)
            if pos < 0:
                break
            end = min(len(text), pos + 1800)
            for end_marker in section_ends:
                found = low.find(end_marker, pos + len(marker), end)
                if found >= 0:
                    end = min(end, found)
            snippets.append(text[pos:end])
            start = pos + len(marker)
    return " ".join(snippets)


def location_matches(text):
    """Accept target places only when any accompanying PIN is geographically consistent."""
    low = clean(text).lower()
    pins = re.findall(r"(?<!\d)[1-9]\d{5}(?!\d)", low)
    prefixes = set(pin[:3] for pin in pins)
    matches = []
    has_navi = bool(re.search(r"\bnavi\s+mumbai\b", low))
    has_mumbai = bool(re.search(r"\bmumbai\b", low)) and not has_navi
    has_palghar = bool(re.search(r"\bpalghar\b", low))
    has_boisar = bool(re.search(r"\bboisar\b", low))
    has_tarapur = bool(re.search(r"\btarapur\b", low))

    navi_pin_ok = not pins or all(pin.startswith(("4006", "4007", "410")) for pin in pins)
    mumbai_pin_ok = not pins or all(pin.startswith(("4000", "4001", "4002", "4003", "4004", "4005")) for pin in pins)
    if has_navi and navi_pin_ok:
        matches.append("Navi Mumbai")
    elif has_mumbai and mumbai_pin_ok:
        matches.append("Mumbai")

    palghar_area = has_palghar or has_boisar or has_tarapur
    if palghar_area and (not prefixes or prefixes.issubset({"401"})):
        if has_palghar or prefixes:
            matches.append("Palghar")
        if has_boisar:
            matches.append("Boisar")
        if has_tarapur:
            matches.append("Tarapur")

    # PIN-only fallback is intentionally limited to commonly used Mumbai / Navi Mumbai
    # and Palghar-district ranges; unrelated 400xxx districts are not inferred as Mumbai.
    if not matches and not (has_navi or has_mumbai or palghar_area):
        if prefixes == {"401"}:
            matches.append("Palghar")
        elif prefixes == {"400"}:
            if re.search(r"\b4007\d{2}\b", low):
                matches.append("Navi Mumbai")
            elif re.search(r"\b400[01]\d{2}\b", low):
                matches.append("Mumbai")
    return list(dict.fromkeys(matches))


def parse_date(value):
    value = clean(value)
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(IST).isoformat(timespec="minutes")
    except ValueError:
        for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(value[:19], fmt)
                if fmt in ("%d-%m-%Y", "%Y-%m-%d"):
                    return parsed.date().isoformat()
                return parsed.replace(tzinfo=IST).isoformat(timespec="minutes")
            except ValueError:
                pass
    return value

def valid_bid_number(value):
    return bool(re.fullmatch(r"GEM/\d{4}/B/\d+", clean(value), re.I))


def valid_deadline(value):
    value = clean(value)
    if not value:
        return False
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            datetime.strptime(value, "%Y-%m-%d")
            return True
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None
    except (TypeError, ValueError):
        return False


def verified_record_errors(record):
    """Reject records unless identity, scope, geography, deadline and original PDF are verified."""
    errors = []
    if not valid_bid_number(record.get("bid_number")):
        errors.append("invalid or missing GeM Bid Number")
    if not clean(record.get("title")):
        errors.append("missing tender title")
    if not valid_deadline(record.get("bid_end_date")):
        errors.append("missing or invalid bid end date")
    if record.get("buyer_code") not in BUYERS:
        errors.append("buyer is outside NPCIL/BARC/AEES scope")
    if record.get("source_type") != "Official GeM public listing":
        errors.append("source is not the official GeM listing")
    if record.get("pdf_verified") is not True:
        errors.append("official PDF is not verified")
    pdf_path = clean(record.get("pdf_local_path"))
    if not pdf_path.startswith("data/pdfs/") or ".." in Path(pdf_path).parts:
        errors.append("PDF path is missing or outside data/pdfs")
    else:
        full_path = ROOT / pdf_path
        try:
            if not full_path.is_file():
                errors.append("saved original PDF is missing or invalid")
            else:
                pdf_bytes = full_path.read_bytes()
                if not pdf_bytes.startswith(b"%PDF"):
                    errors.append("saved original PDF is missing or invalid")
                if not re.fullmatch(r"[0-9a-f]{64}", clean(record.get("pdf_sha256")), re.I):
                    errors.append("original PDF SHA-256 is missing or invalid")
                elif hashlib.sha256(pdf_bytes).hexdigest().lower() != clean(record.get("pdf_sha256")).lower():
                    errors.append("original PDF SHA-256 does not match the saved bytes")
                if record.get("pdf_size_bytes") != len(pdf_bytes):
                    errors.append("original PDF byte size does not match the saved bytes")
        except OSError:
            errors.append("saved original PDF cannot be read")
    if not clean(record.get("pdf_url")).startswith(BASE + "/"):
        errors.append("PDF URL is not an official GeM URL")
    if record.get("category") == "CCTV & Surveillance" and record.get("gem_category_tier") != "Q3":
        errors.append("CCTV tender is not explicitly verified as Q3")
    if not clean(record.get("location")):
        errors.append("official PDF location evidence is missing")
    return errors


def write_json_atomic(path, value):
    """Write JSON atomically so an interrupted run cannot truncate the last good file."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def bid_is_active(value):
    """Keep date-only deadlines through the end of that IST day."""
    value = clean(value)
    if not value:
        return True
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.strptime(value, "%Y-%m-%d").date() >= now_ist().date()
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST) >= now_ist()
    except ValueError:
        return True


class TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    # GeM may include legacy conditional declarations such as <![if !IE]>
    # and <![endif]>. ParserBase routes these through parse_marked_section,
    # not parse_html_declaration; unknown section names can crash Python 3.8.
    # Preserve standard marked sections and skip only the legacy wrappers.
    def parse_marked_section(self, i):
        if self.rawdata.startswith("<![", i):
            end = self.rawdata.find(">", i + 3)
            if end < 0:
                return -1
            declaration = self.rawdata[i + 3:end].strip()
            section = declaration.split(None, 1)[0].upper() if declaration else ""
            if section not in ("CDATA", "IGNORE", "INCLUDE", "RCDATA", "TEMP"):
                return end + 1
        return super().parse_marked_section(i)

    def error(self, message):
        return

    def handle_data(self, data):
        if clean(data):
            self.parts.append(clean(data))

    def text(self):
        return clean(" ".join(self.parts))


class AccessChallengeError(RuntimeError):
    pass


class GeMSession:
    def __init__(self):
        self.jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar))
        self.csrf = ""

    def request_bytes(self, url, data=None, headers=None, attempts=3):
        request_headers = {"User-Agent": USER_AGENT}
        if headers:
            request_headers.update(headers)
        last_error = None
        for attempt in range(attempts):
            try:
                request = Request(url, data=data, headers=request_headers)
                with self.opener.open(request, timeout=40) as response:
                    return response.read()
            except HTTPError as exc:
                if exc.code in (401, 403, 429):
                    raise AccessChallengeError(
                        f"GeM returned HTTP {exc.code}; stopped without retrying or bypassing access controls"
                    ) from exc
                if exc.code == 404:
                    body = exc.read()
                    try:
                        json.loads(body.decode("utf-8", "replace"))
                        return body
                    except Exception:
                        raise
                raise
            except (URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(2 ** attempt)
        raise RuntimeError(f"GeM network request failed after {attempts} attempts: {last_error}")

    def request(self, url, data=None, headers=None, attempts=3):
        raw = self.request_bytes(url, data=data, headers=headers, attempts=attempts)
        return raw.decode("utf-8", "replace")

    def init(self):
        # GeM exposes its session CSRF value on the public All Bids page
        # (including inline script markup), not necessarily on Advance Search.
        html = self.request(ALL_BIDS, headers={"Accept": "text/html"})
        low = html.lower()
        if any(marker in low for marker in ("captcha", "access denied", "verify you are human")):
            raise AccessChallengeError("GeM displayed an access challenge; manual review required")

        token_patterns = (
            r"""name=["']csrf_bd_gem_nk["']\s+value=["']([a-f0-9]{32})["']""",
            r"""value=["']([a-f0-9]{32})["']\s+name=["']csrf_bd_gem_nk["']""",
            r"""csrf_bd_gem_nk.{0,160}?["']([a-f0-9]{32})["']""",
        )
        token = ""
        for pattern in token_patterns:
            match = re.search(pattern, html, re.I | re.S)
            if match:
                token = match.group(1)
                break

        # Some portal releases place the token only on the public Advance Search page.
        if not token:
            advance_html = self.request(ADVANCE_SEARCH, headers={"Accept": "text/html"})
            advance_low = advance_html.lower()
            if any(marker in advance_low for marker in ("captcha", "access denied", "verify you are human")):
                raise AccessChallengeError("GeM displayed an access challenge; manual review required")
            for pattern in token_patterns:
                match = re.search(pattern, advance_html, re.I | re.S)
                if match:
                    token = match.group(1)
                    break

        if not token:
            raise RuntimeError("Could not find GeM CSRF token in fresh public All Bids or Advance Search HTML")
        self.csrf = token

    @staticmethod
    def build_advance_payload(buyer_key, page):
        if buyer_key not in BUYERS:
            raise ValueError("Unsupported buyer: " + str(buyer_key))
        return {
            "searchType": "ministry-search",
            "ministry": MINISTRY,
            "buyerState": "",
            "organization": BUYERS[buyer_key]["organization"],
            "department": DEPARTMENT,
            "bidEndFromMin": "",
            "bidEndToMin": "",
            "page": int(page),
        }

    def search(self, buyer_key, page):
        if not self.csrf:
            self.init()
        payload = self.build_advance_payload(buyer_key, page)
        body = urlencode({
            "payload": json.dumps(payload, separators=(",", ":")),
            "csrf_bd_gem_nk": self.csrf,
        }).encode()
        raw = self.request(
            SEARCH_API,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Accept": "application/json",
                "Referer": ADVANCE_SEARCH,
                "Origin": BASE,
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        data = json.loads(raw)
        if data.get("code") != 200:
            raise RuntimeError("GeM Advance Search returned unexpected response code " + str(data.get("code")))
        response = data.get("response", {}).get("response", {})
        if not isinstance(response, dict):
            raise RuntimeError("GeM Advance Search response structure changed")
        docs = response.get("docs")
        if not isinstance(docs, list):
            raise RuntimeError("GeM Advance Search did not return a docs array")
        return {
            "total": int(response.get("numFound", 0)),
            "start": int(response.get("start", 0)),
            "current_page": data.get("current_page"),
            "docs": docs,
        }

    def detail(self, bid_id):
        # GeM's public showbidDocument endpoint returns the original PDF bytes.
        return self.request_bytes(
            BASE + "/showbidDocument/" + str(bid_id),
            headers={"Accept": "application/pdf,*/*", "Referer": ALL_BIDS},
        )


def scan_buyer(session, buyer_key, counters):
    buyer_name = BUYERS[buyer_key]["name"]
    page = 1
    total = 0
    records = {}
    while True:
        if page > MAX_PAGES_PER_BUYER:
            raise RuntimeError(f"{buyer_key}: exceeded safety limit of {MAX_PAGES_PER_BUYER} pages; scan marked incomplete")
        result = session.search(buyer_key, page)
        page_total, start, current_page, docs = (
            result["total"], result["start"], result["current_page"], result["docs"]
        )
        expected_start = (page - 1) * PAGE_SIZE
        if start != expected_start:
            raise RuntimeError(
                f"{buyer_key}: expected result start {expected_start} on page {page}, got {start}; scan incomplete"
            )
        if current_page is not None and int(current_page) != page - 1:
            raise RuntimeError(
                f"{buyer_key}: GeM current_page mismatch on page {page}; scan incomplete"
            )
        # GeM's observed numFound changed between adjacent requests (447/448).
        # Retain the largest count seen so pagination cannot stop prematurely.
        total = max(total, page_total)
        counters["pages_scanned"] += 1
        counters["records_seen"] += len(docs)
        if not docs:
            if page == 1 and total == 0:
                break
            if start < total:
                raise RuntimeError(f"{buyer_key}: page {page} was empty before reported total {total}; incomplete scan")
            break

        for doc in docs:
            fields = doc_fields(doc)
            bid_id = fields["bid_id"]
            if not bid_id:
                continue
            bid_number = fields["bid_number"]
            if not valid_bid_number(bid_number) or not fields["title"] or not fields["end"]:
                counters["warnings"].append("Search result missing a valid Bid Number, title or closing date; record rejected")
                continue
            key = record_key({"bid_number": bid_number, "url": BASE + "/showbidDocument/" + bid_id})
            if key in records:
                continue

            doc_text = json.dumps(doc, ensure_ascii=False)

            try:
                detail_response = session.detail(bid_id)
                counters["details_checked"] += 1
                if isinstance(detail_response, bytes) and detail_response.startswith(b"%PDF"):
                    # Save the exact official GeM response; do not re-render,
                    # watermark, convert, or alter the original PDF.
                    detail_url = BASE + "/showbidDocument/" + bid_id
                    pdf_local_path = save_original_pdf(detail_response, bid_number)
                    pdf_text = extract_pdf_text(detail_response)
                    if not pdf_text:
                        raise RuntimeError("Official GeM PDF contains no extractable text; manual review required")
                    detail_text = pdf_text
                    pdf_texts = [pdf_text]
                    pdf_urls = [detail_url]
                    counters["pdfs_checked"] += 1
                else:
                    detail_html = (
                        detail_response.decode("utf-8", "replace")
                        if isinstance(detail_response, bytes) else str(detail_response)
                    )
                    low_html = detail_html.lower()
                    if any(marker in low_html for marker in ("captcha", "access denied", "verify you are human")):
                        raise AccessChallengeError("GeM displayed an access challenge on a bid detail page")
                    parser = TextOnly()
                    parser.feed(detail_html)
                    detail_text = parser.text()
                    pdf_texts, pdf_urls, pdf_errors, pdf_local_path = extract_detail_documents(
                        detail_html, BASE + "/showbidDocument/" + bid_id, session, bid_number
                    )
                    counters["pdfs_checked"] += len(pdf_urls)
                    if pdf_errors:
                        counters["warnings"].extend(pdf_errors[:2])
                    if not pdf_urls:
                        raise RuntimeError("Official bid detail response was not a PDF and contained no verified PDF link")
            except AccessChallengeError:
                raise
            except Exception as exc:
                # Preserve the actual traceback: the previous warning-only
                # handling hid the source of runtime failures on Python 3.8.
                trace = " | ".join(line.strip() for line in traceback.format_exc().strip().splitlines()[-4:])
                counters["warnings"].append(
                    f"{bid_number or bid_id}: {type(exc).__name__}: {str(exc)[:180]} | TRACE: {trace[:700]}"
                )
                detail_text = ""
                pdf_texts, pdf_urls, pdf_local_path = [], [], ""
            finally:
                time.sleep(REQUEST_DELAY)

            combined = clean(" ".join([
                doc_text, fields["title"], fields["category_raw"],
                fields["department"], fields["ministry"], detail_text, " ".join(pdf_texts),
            ]))
            # Confirm the buyer against the full public detail/document text,
            # not just the search result row (which may omit the organisation).
            if not buyer_matches(buyer_key, buyer_field_text(doc, fields), detail_text, " ".join(pdf_texts)):
                continue
            if not target_ministry_department(fields["ministry"], fields["department"], detail_text, " ".join(pdf_texts)):
                continue
            category = category_for(combined)
            # The Q3-only rule applies to CCTV product/category bids only.
            # Facility-management and other service tenders have no Q-tier gate.
            q_tier = "Not applicable"
            if category == "CCTV & Surveillance":
                q_tier = q_tier_for(fields["category_raw"], detail_text, " ".join(pdf_texts))
                if q_tier != "Q3":
                    continue
            # Geography must be evidenced by text extracted from the official
            # downloaded GeM PDF, not merely the listing/search result.
            office_name = office_name_for(detail_text, " ".join(pdf_texts))
            location_evidence = location_evidence_text(" ".join(pdf_texts))
            locations = location_matches(location_evidence + " " + office_name)
            if not category or not locations:
                continue

            pdf_bytes = (ROOT / pdf_local_path).read_bytes()
            record = {
                "bid_number": bid_number,
                "title": fields["title"],
                "buyer": buyer_name,
                "buyer_code": buyer_key,
                "office_name": office_name,
                "location": " / ".join(locations),
                "category": category,
                "gem_category_tier": q_tier,
                "bid_start_date": parse_date(fields["start"]),
                "bid_end_date": parse_date(fields["end"]),
                "url": BASE + "/showbidDocument/" + bid_id,
                "pdf_url": pdf_urls[0] if pdf_urls else "",
                "pdf_count": len(pdf_urls),
                "pdf_local_path": pdf_local_path,
                "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
                "pdf_size_bytes": len(pdf_bytes),
                "pdf_verified": bool(pdf_local_path),
                "is_priority": True,
                "verification_status": "Official GeM listing checked",
                "source_type": "Official GeM public listing",
                "raw_text": combined[:12000],
                "first_seen": now_ist().isoformat(timespec="seconds"),
            }
            records[key] = record
            time.sleep(REQUEST_DELAY)

        if start + len(docs) >= total:
            break
        if len(docs) < PAGE_SIZE:
            raise RuntimeError(
                f"{buyer_key}: only {len(docs)} records on page {page} while total={total}; refusing an incomplete scan"
            )
        page += 1
        time.sleep(REQUEST_DELAY)
    return records


def main():
    DATA.mkdir(exist_ok=True)
    tenders_path = DATA / "tenders.json"
    status_path = DATA / "status.json"
    try:
        old = json.loads(tenders_path.read_text(encoding="utf-8"))
        if not isinstance(old, list):
            raise ValueError("data/tenders.json must contain a JSON array")
    except FileNotFoundError:
        old = []
    except Exception as exc:
        print(
            json.dumps({
                "last_scan_success": False,
                "scan_status": "failed_existing_data",
                "warning": "Existing tender data could not be read; no scan or data replacement was attempted: " + str(exc)[:250],
            }, indent=2),
            file=sys.stderr,
        )
        sys.exit(2)
    try:
        previous_status = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(previous_status, dict):
            raise ValueError("data/status.json must contain a JSON object")
    except FileNotFoundError:
        previous_status = {}
    except Exception as exc:
        print(
            "Existing scan status could not be read; no scan was attempted: " + str(exc),
            file=sys.stderr,
        )
        sys.exit(2)
    previous = dedupe_records(old)
    counters = {
        "buyers_completed": 0,
        "pages_scanned": 0,
        "records_seen": 0,
        "details_checked": 0,
        "pdfs_checked": 0,
        "warnings": [],
    }
    started = now_ist()
    try:
        if os.environ.get("GEM_BROWSER_MODE", "").strip() == "1":
            try:
                from scripts.browser_session import BrowserGeMSession
            except ModuleNotFoundError:
                from browser_session import BrowserGeMSession
            session = BrowserGeMSession()
            print("GeM browser mode: visible Chrome; manual challenge verification only.")
        else:
            session = GeMSession()
        session.init()
        found = {}
        for buyer_key in ("NPCIL", "BARC", "AEES"):
            buyer_records = scan_buyer(session, buyer_key, counters)
            found.update(buyer_records)
            # Count a buyer only after every page for that buyer completed.
            counters["buyers_completed"] += 1
            # Keep the organizations strictly sequential, never concurrent.
            time.sleep(REQUEST_DELAY)

        if hasattr(session, "close"):
            session.close()

        # A paginated search is not a successful tender scan if detail/PDF
        # verification raised errors. Fail closed and retain the previous
        # tender JSON rather than publishing an empty/partial replacement.
        if counters["warnings"]:
            raise RuntimeError(
                "Detail/PDF verification incomplete; previous tender data preserved. "
                + " | ".join(counters["warnings"][:3])
            )
        if counters["buyers_completed"] != len(BUYERS):
            raise RuntimeError(
                "Only " + str(counters["buyers_completed"]) + " of " + str(len(BUYERS)) +
                " buyer searches completed; previous tender data preserved."
            )
        if counters["pages_scanned"] == 0:
            raise RuntimeError("No GeM search pages were received; previous tender data preserved.")
        # Zero results are valid only after all three buyer searches complete.
        if counters["records_seen"] > 0 and counters["pdfs_checked"] == 0:
            raise RuntimeError("No official GeM PDFs were verified; previous tender data preserved.")
        for item in found.values():
            errors = verified_record_errors(item)
            if errors:
                raise RuntimeError("Tender failed publication verification (" + clean(item.get("bid_number")) + "): " + "; ".join(errors))

        for key, item in found.items():
            old_item = previous.get(key, {})
            item["first_seen"] = old_item.get("first_seen") or item["first_seen"]
            item["is_new"] = key not in previous

        # Expired tenders and their PDF copies leave the active dashboard.
        active_found = {
            key: item for key, item in found.items()
            if bid_is_active(item.get("bid_end_date", ""))
        }
        # Preserve secondary/unverified leads in their separate dashboard section.
        # A complete scan only replaces the verified live snapshot; it must not erase
        # manually curated leads that the online collector cannot independently verify.
        for key, item in previous.items():
            if not (
                item.get("source_type") == "Official GeM public listing"
                and item.get("pdf_verified") is True
            ):
                active_found.setdefault(key, item)
        output = sorted(
            active_found.values(),
            key=lambda item: (item.get("bid_end_date") or "9999", item.get("buyer_code", ""), item.get("title", "")),
        )
        write_json_atomic(tenders_path, output)
        # Cleanup is deliberately after a complete successful scan only.
        keep_pdfs = {
            str(item.get("pdf_local_path", ""))
            for item in output if item.get("pdf_verified") is True
        }
        pdf_dir = DATA / "pdfs"
        if pdf_dir.exists():
            for pdf_file in pdf_dir.glob("*.pdf"):
                relative = "data/pdfs/" + pdf_file.name
                if relative not in keep_pdfs:
                    pdf_file.unlink()
        status = {
            "last_scan_success": True,
            "scan_status": "success" if found else "success_no_matches",
            "last_scan_ist": now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST"),
            "last_success_ist": now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST"),
            "last_verified_sync": now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST"),
            "scan_started_ist": started.strftime("%d-%b-%Y %I:%M:%S %p IST"),
            "buyers_scanned": ["NPCIL", "BARC", "AEES"],
            "buyers_completed": counters["buyers_completed"],
            "pages_scanned": counters["pages_scanned"],
            "records_seen": counters["records_seen"],
            "details_checked": counters["details_checked"],
            "pdfs_checked": counters["pdfs_checked"],
            "matches_saved": len(found),
            "warning": "; ".join(counters["warnings"][:10]),
        }
    except Exception as exc:
        if "session" in locals() and hasattr(session, "close"):
            try:
                session.close()
            except Exception:
                pass
        if isinstance(exc, AccessChallengeError) or type(exc).__name__ == "BrowserAccessChallenge":
            scan_status = "blocked_challenge"
        elif counters["pages_scanned"] == 0 and counters["records_seen"] == 0:
            scan_status = "no_verified_data"
        else:
            scan_status = "failed_verification"
        status = {
            "last_scan_success": False,
            "scan_status": scan_status,
            "last_scan_ist": now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST"),
            "last_success_ist": previous_status.get("last_success_ist", ""),
            "last_verified_sync": previous_status.get("last_verified_sync", previous_status.get("last_success_ist", "")),
            "buyers_scanned": ["NPCIL", "BARC", "AEES"],
            "buyers_completed": counters["buyers_completed"],
            "pages_scanned": counters["pages_scanned"],
            "records_seen": counters["records_seen"],
            "details_checked": counters["details_checked"],
            "pdfs_checked": counters["pdfs_checked"],
            "matches_saved": 0,
            "warning": "Scan incomplete; previous tender data preserved. " + str(exc)[:300],
        }
    # Preserve the independent local-import result when the online collector runs.
    for key in (
        "last_local_import_success",
        "last_local_import_ist",
        "local_import_status",
        "local_imported_count",
        "local_import_warning",
    ):
        if key in previous_status:
            status[key] = previous_status[key]
    write_json_atomic(status_path, status)
    print(json.dumps(status, indent=2))
    if not status["last_scan_success"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
