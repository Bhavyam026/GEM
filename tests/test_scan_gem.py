import unittest
from unittest.mock import patch
import tempfile
import json
from urllib.parse import parse_qs
from pathlib import Path

import scripts.scan_gem as scan_module
from scripts.scan_gem import (
    AccessChallengeError,
    normalize_bid_number, record_key, dedupe_records,
    buyer_matches, category_for, location_matches, q_tier_for, office_name_for, bid_is_active,
    target_ministry_department, location_evidence_text, verified_record_errors, BUYERS, GeMSession, SEARCH_API, ADVANCE_SEARCH, ALL_BIDS, TextOnly,
)
from scripts.pdf_extract import TenderLinks, safe_pdf_filename, save_original_pdf, extract_pdf_text



class AdvanceSearchApiTests(unittest.TestCase):
    def test_exact_organization_payloads_for_all_three_buyers(self):
        expected = {
            "NPCIL": "NUCLEAR POWER CORPORATION OF INDIA LIMITED",
            "BARC": "Bhabha Atomic Research Centre",
            "AEES": "Atomic Energy Education Society (AEES)",
        }
        for buyer, organization in expected.items():
            payload = GeMSession.build_advance_payload(buyer, 1)
            self.assertEqual(payload, {
                "searchType": "ministry-search",
                "ministry": "PMO",
                "buyerState": "",
                "organization": organization,
                "department": "Department of Atomic Energy",
                "bidEndFromMin": "",
                "bidEndToMin": "",
                "page": 1,
            })
            self.assertEqual(BUYERS[buyer]["organization"], organization)

    def test_page_two_uses_same_organization_and_page_number_two(self):
        payload = GeMSession.build_advance_payload("NPCIL", 2)
        self.assertEqual(payload["organization"], "NUCLEAR POWER CORPORATION OF INDIA LIMITED")
        self.assertEqual(payload["page"], 2)
        self.assertEqual(payload["searchType"], "ministry-search")

    def test_detail_endpoint_requests_original_pdf_bytes(self):
        session = GeMSession()
        captured = {}

        def fake_request_bytes(url, data=None, headers=None, attempts=3):
            captured["url"] = url
            captured["headers"] = headers
            return b"%PDF-1.4 test"

        session.request_bytes = fake_request_bytes
        result = session.detail("10040816")
        self.assertEqual(result, b"%PDF-1.4 test")
        self.assertEqual(captured["url"], "https://bidplus.gem.gov.in/showbidDocument/10040816")
        self.assertIn("application/pdf", captured["headers"]["Accept"])

    def test_search_posts_form_payload_to_advance_search_endpoint(self):
        session = GeMSession()
        session.csrf = "fresh-session-token"
        captured = {}

        def fake_request(url, data=None, headers=None, attempts=3):
            captured["url"] = url
            captured["form"] = parse_qs(data.decode("utf-8"))
            captured["headers"] = headers
            return json.dumps({
                "code": 200,
                "response": {"response": {
                    "numFound": 448,
                    "start": 10,
                    "docs": [{"b_id": [123]}],
                }},
                "current_page": 1,
            })

        session.request = fake_request
        result = session.search("NPCIL", 2)
        sent_payload = json.loads(captured["form"]["payload"][0])
        self.assertEqual(captured["url"], SEARCH_API)
        self.assertEqual(captured["headers"]["Referer"], ADVANCE_SEARCH)
        self.assertEqual(captured["form"]["csrf_bd_gem_nk"], ["fresh-session-token"])
        self.assertEqual(sent_payload["organization"], "NUCLEAR POWER CORPORATION OF INDIA LIMITED")
        self.assertEqual(sent_payload["page"], 2)
        self.assertEqual(result["total"], 448)
        self.assertEqual(result["start"], 10)
        self.assertEqual(result["current_page"], 1)
        self.assertEqual(len(result["docs"]), 1)

    def test_csrf_is_read_from_public_all_bids_inline_script(self):
        session = GeMSession()
        token = "a" * 32
        captured = {}

        def fake_request(url, data=None, headers=None, attempts=3):
            captured["url"] = url
            return '<script>var csrf_bd_gem_nk = "' + token + '";</script>'

        session.request = fake_request
        session.init()
        self.assertEqual(captured["url"], ALL_BIDS)
        self.assertEqual(session.csrf, token)

    def test_csrf_hidden_input_is_read_from_public_all_bids_page(self):
        session = GeMSession()
        token = "b" * 32
        session.request = lambda *args, **kwargs: (
            '<input type="hidden" name="csrf_bd_gem_nk" value="' + token + '">'
        )
        session.init()
        self.assertEqual(session.csrf, token)

    def test_csrf_falls_back_to_advance_search_public_page(self):
        session = GeMSession()
        token = "c" * 32
        requested = []

        def fake_request(url, data=None, headers=None, attempts=3):
            requested.append(url)
            if url == ALL_BIDS:
                return '<html>public bids page</html>'
            return '<script>var csrf_bd_gem_nk = "' + token + '";</script>'

        session.request = fake_request
        session.init()
        self.assertEqual(requested, [ALL_BIDS, ADVANCE_SEARCH])
        self.assertEqual(session.csrf, token)


class DeduplicationTests(unittest.TestCase):
    def test_bid_number_normalizes_case_and_whitespace(self):
        self.assertEqual(normalize_bid_number(" gem / 2026 / b / 12345 "), "GEM/2026/B/12345")

    def test_same_bid_number_is_one_record_and_first_seen_is_preserved(self):
        rows = [
            {"bid_number": "GEM/2026/B/12345", "title": "Old title", "first_seen": "2026-11-01"},
            {"bid_number": " gem / 2026 / b / 12345 ", "title": "Updated title", "first_seen": "2026-11-12"},
        ]
        unique = dedupe_records(rows)
        self.assertEqual(len(unique), 1)
        item = next(iter(unique.values()))
        self.assertEqual(item["title"], "Updated title")
        self.assertEqual(item["first_seen"], "2026-11-01")
        self.assertEqual(item["id"], "bid:GEM/2026/B/12345")

    def test_url_is_fallback_identity(self):
        a = {"url": "https://bidplus.gem.gov.in/showbidDocument/123?x=1"}
        b = {"url": "https://BIDPLUS.GEM.GOV.IN/showbidDocument/123#details"}
        self.assertEqual(record_key(a), record_key(b))
        self.assertTrue(record_key(a).startswith("url:"))


class BuyerAndCategoryTests(unittest.TestCase):
    def test_only_exact_buyer_aliases_match(self):
        self.assertTrue(buyer_matches("NPCIL", "Nuclear Power Corporation of India Limited"))
        self.assertTrue(buyer_matches("BARC", "Buyer: BARC"))
        self.assertFalse(buyer_matches("BARC", "Bharat Heavy Electricals Limited"))
        self.assertFalse(buyer_matches("BARC", "", "BARC is mentioned in an unrelated technical specification"))
        self.assertTrue(buyer_matches("AEES", "Atomic Energy Education Society"))

    def test_exact_pmo_and_atomic_energy_scope_is_required(self):
        self.assertTrue(target_ministry_department("PMO", "Department of Atomic Energy"))
        self.assertTrue(target_ministry_department("Prime Minister's Office", "Department of Atomic Energy"))
        self.assertFalse(target_ministry_department("Ministry of Defence", "Department of Atomic Energy"))
        self.assertFalse(target_ministry_department("PMO", "Department of Telecommunications"))

    def test_categories_are_classified_from_bid_text(self):
        self.assertEqual(category_for("Annual Maintenance Contract for CCTV systems"), "CCTV & Surveillance")
        self.assertEqual(category_for("Comprehensive Maintenance Contract for network equipment"), "Networking")
        self.assertEqual(category_for("Supply of IP CCTV cameras"), "CCTV & Surveillance")
        self.assertEqual(category_for("Supply of LAN Switches"), "Networking")
        self.assertEqual(category_for("Facility Management Service; O&M of Electrical Work; Skilled"), "Electrical")
        self.assertEqual(category_for("Supply of ceiling fans, LED bulbs and MCBs"), "Electrical")
        self.assertEqual(category_for("Fire alarm and smoke detector"), "Fire Safety")
        self.assertEqual(category_for("unrelated stationery"), "")

    def test_geography_uses_consignee_section_not_incidental_pdf_mentions(self):
        source = (
            "General clause mentions Mumbai 400094. "
            "Consignees/Reporting Officer and Quantity "
            "Consignee Address: Tarapur Site, Boisar, Palghar 401504 "
            "Buyer Added Bid Specific Terms and Conditions"
        )
        evidence = location_evidence_text(source)
        self.assertEqual(location_matches(evidence), ["Palghar", "Boisar", "Tarapur"])

    def test_office_name_is_separate_from_buyer_organisation(self):
        self.assertEqual(office_name_for("Organisation Name Bhabha Atomic Research Centre Office Name Nrb Contact details"), "Nrb")

    def test_only_explicit_q3_tier_is_accepted(self):
        self.assertEqual(q_tier_for("Q3"), "Q3")
        self.assertEqual(q_tier_for("Category: Q3 - CCTV"), "Q3")
        self.assertEqual(q_tier_for("Q2"), "rejected")
        self.assertEqual(q_tier_for("Q4"), "rejected")
        self.assertEqual(q_tier_for("CCTV camera supply"), "manual_review")
        self.assertEqual(q_tier_for("Q2 and Q3"), "manual_review")

    def test_location_matching_includes_boisar_and_pin_codes(self):
        self.assertEqual(location_matches("Delivery at Tarapur Site, Boisar, Palghar 401504"),
                         ["Palghar", "Boisar", "Tarapur"])
        self.assertEqual(location_matches("Mumbai 400094"), ["Mumbai"])
        self.assertEqual(location_matches("Navi Mumbai 400703"), ["Navi Mumbai"])
        self.assertEqual(location_matches("Navi Mumbai 410210"), ["Navi Mumbai"])
        self.assertEqual(location_matches("Navi Mumbai 400094"), [])
        self.assertEqual(location_matches("Mumbai 400703"), [])
        self.assertEqual(location_matches("Thane 400601"), [])
        self.assertEqual(location_matches("Chennai 600001"), [])
        self.assertEqual(location_matches("Mumbai 600001"), [])
        self.assertEqual(location_matches("Palghar 400094"), [])
        self.assertEqual(location_matches("Tarapur 400703"), [])
        self.assertEqual(location_matches(location_evidence_text("Consignees/Reporting Officer and Quantity Mumbai 400094 Buyer Added Bid Specific Terms and Conditions Palghar 401504")), ["Mumbai"])


class PdfLinkTests(unittest.TestCase):
    def test_python38_conditional_marked_sections_do_not_crash_text_parser(self):
        parser = TextOnly()
        parser.feed("<![if !IE]><div>Public tender details</div><![endif]>")
        self.assertIn("Public tender details", parser.text())

    def test_python38_conditional_marked_sections_do_not_crash_pdf_link_parser(self):
        parser = TenderLinks("https://bidplus.gem.gov.in/showbidDocument/1")
        parser.feed('<![if !IE]><a href="/download/abc.pdf">Download PDF</a><![endif]>')
        self.assertEqual(parser.links, ["https://bidplus.gem.gov.in/download/abc.pdf"])

    def test_pdf_text_extraction_uses_layout_mode_for_consignee_fields(self):
        class FakePage:
            def extract_text(self, **kwargs):
                if kwargs.get("extraction_mode") != "layout":
                    raise AssertionError("layout extraction mode was not requested")
                return "Consignees/Reporting Officer and Quantity\\nPalghar 401504"

        class FakeReader:
            pages = [FakePage()]

        with patch("pypdf.PdfReader", return_value=FakeReader()):
            extracted = extract_pdf_text(b"%PDF-test")
        self.assertIn("Palghar 401504", extracted)

    def test_pdf_filename_is_safely_mapped_to_bid_number(self):
        self.assertEqual(safe_pdf_filename("GEM/2026/B/12345"), "GEM_2026_B_12345.pdf")

    def test_original_pdf_bytes_are_saved_unchanged_and_bid_mapped(self):
        original = b"%PDF-1.7\\nOriginal GeM document bytes\\n%%EOF"
        with tempfile.TemporaryDirectory() as tmp:
            relative = save_original_pdf(original, "GEM/2026/B/12345", Path(tmp))
            saved = Path(tmp) / relative.replace("data/", "")
            expected_hash = __import__("hashlib").sha256(original).hexdigest()[:12]
            self.assertEqual(relative, "data/pdfs/GEM_2026_B_12345_" + expected_hash + ".pdf")
            self.assertEqual(saved.read_bytes(), original)

    def test_new_pdf_revision_does_not_overwrite_previously_published_pdf(self):
        first = b"%PDF-1.7\\nOriginal version\\n%%EOF"
        second = b"%PDF-1.7\\nRevised version\\n%%EOF"
        with tempfile.TemporaryDirectory() as tmp:
            first_path = save_original_pdf(first, "GEM/2026/B/12345", Path(tmp))
            second_path = save_original_pdf(second, "GEM/2026/B/12345", Path(tmp))
            first_file = Path(tmp) / first_path.replace("data/", "")
            second_file = Path(tmp) / second_path.replace("data/", "")
            self.assertNotEqual(first_path, second_path)
            self.assertEqual(first_file.read_bytes(), first)
            self.assertEqual(second_file.read_bytes(), second)

    def test_non_pdf_and_oversized_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                save_original_pdf(b"<html>not a PDF</html>", "GEM/2026/B/1", Path(tmp))
            with self.assertRaises(ValueError):
                save_original_pdf(b"%PDF" + b"x" * (25 * 1024 * 1024), "GEM/2026/B/2", Path(tmp))

    def test_expired_bid_is_not_active_but_future_bid_is(self):
        self.assertFalse(bid_is_active("2020-01-01"))
        self.assertTrue(bid_is_active("2099-12-31"))

    def test_only_official_gem_links_are_collected(self):
        html = (
            '<a href="/download/abc.pdf">Download PDF</a>'
            '<a href="https://avsar.app/file.pdf">PDF</a>'
        )
        parser = TenderLinks("https://bidplus.gem.gov.in/showbidDocument/1")
        parser.feed(html)
        self.assertEqual(parser.links, ["https://bidplus.gem.gov.in/download/abc.pdf"])


class PublishedPdfIntegrityTests(unittest.TestCase):
    def test_verified_record_requires_matching_original_pdf_hash_and_size(self):
        original = b"%PDF-1.7\\nimmutable tender\\n%%EOF"
        digest = __import__("hashlib").sha256(original).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_dir = root / "data" / "pdfs"
            pdf_dir.mkdir(parents=True)
            path = pdf_dir / "bid_abc.pdf"
            path.write_bytes(original)
            record = {
                "bid_number": "GEM/2026/B/1234567",
                "title": "Verified tender",
                "bid_end_date": "2026-12-20",
                "buyer_code": "BARC",
                "source_type": "Official GeM public listing",
                "pdf_verified": True,
                "pdf_local_path": "data/pdfs/bid_abc.pdf",
                "pdf_sha256": digest,
                "pdf_size_bytes": len(original),
                "pdf_url": "https://bidplus.gem.gov.in/showbidDocument/123",
                "category": "CCTV & Surveillance",
                "gem_category_tier": "Q3",
                "location": "Mumbai",
            }
            with patch.object(scan_module, "ROOT", root):
                self.assertEqual(verified_record_errors(record), [])
                path.write_bytes(b"%PDF-1.7\\nchanged bytes\\n%%EOF")
                errors = verified_record_errors(record)
            self.assertIn("original PDF SHA-256 does not match the saved bytes", errors)
            self.assertIn("original PDF byte size does not match the saved bytes", errors)




class FailClosedPublicationTests(unittest.TestCase):
    def _prepare_state(self, data_dir):
        data_dir.mkdir(parents=True, exist_ok=True)
        previous = [
            {
                "bid_number": "GEM/2026/B/1111111",
                "title": "Previously verified tender",
                "buyer_code": "BARC",
                "source_type": "Official GeM public listing",
                "pdf_verified": True,
                "pdf_local_path": "data/pdfs/GEM_2026_B_1111111.pdf",
            },
            {
                "bid_number": "GEM/2026/B/2222222",
                "title": "Secondary unverified lead",
                "buyer_code": "AEES",
                "source_type": "Secondary listing",
                "pdf_verified": False,
            },
        ]
        (data_dir / "tenders.json").write_text(json.dumps(previous), encoding="utf-8")
        (data_dir / "status.json").write_text(
            json.dumps({"last_success_ist": "04-Dec-2026 10:00:00 AM IST", "last_local_import_success": True, "last_local_import_ist": "04-Dec-2026 09:00:00 AM IST", "local_import_status": "success", "local_imported_count": 2, "local_import_warning": ""}),
            encoding="utf-8",
        )
        return previous

    def test_partial_buyer_challenge_never_replaces_previous_tenders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            previous = self._prepare_state(data_dir)

            class FakeSession:
                def init(self):
                    return None

            with patch.object(scan_module, "ROOT", root), \
                 patch.object(scan_module, "DATA", data_dir), \
                 patch.object(scan_module, "GeMSession", FakeSession), \
                 patch.object(scan_module, "scan_buyer", side_effect=[{}, AccessChallengeError("HTTP 403")]), \
                 patch.object(scan_module.time, "sleep"):
                with self.assertRaises(SystemExit) as raised:
                    scan_module.main()

            self.assertEqual(raised.exception.code, 2)
            after = json.loads((data_dir / "tenders.json").read_text(encoding="utf-8"))
            status = json.loads((data_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(after, previous)
            self.assertEqual(status["scan_status"], "blocked_challenge")
            self.assertEqual(status["buyers_completed"], 1)
            self.assertEqual(status["last_success_ist"], "04-Dec-2026 10:00:00 AM IST")
            self.assertTrue(status["last_local_import_success"])
            self.assertEqual(status["local_imported_count"], 2)

    def test_complete_zero_match_scan_clears_verified_snapshot_but_keeps_unverified_leads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            previous = self._prepare_state(data_dir)

            class FakeSession:
                def init(self):
                    return None

            def empty_buyer(session, buyer_key, counters):
                counters["pages_scanned"] += 1
                return {}

            with patch.object(scan_module, "ROOT", root), \
                 patch.object(scan_module, "DATA", data_dir), \
                 patch.object(scan_module, "GeMSession", FakeSession), \
                 patch.object(scan_module, "scan_buyer", side_effect=empty_buyer), \
                 patch.object(scan_module.time, "sleep"):
                scan_module.main()

            after = json.loads((data_dir / "tenders.json").read_text(encoding="utf-8"))
            status = json.loads((data_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(len(after), 1)
            self.assertEqual(after[0]["bid_number"], "GEM/2026/B/2222222")
            self.assertEqual(status["scan_status"], "success_no_matches")
            self.assertEqual(status["buyers_completed"], 3)
            self.assertTrue(status["last_scan_success"])

    def test_corrupt_existing_tenders_file_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            corrupt = b'{"not":"a tender array"'
            (data_dir / "tenders.json").write_bytes(corrupt)
            (data_dir / "status.json").write_text("{}", encoding="utf-8")
            with patch.object(scan_module, "ROOT", root), patch.object(scan_module, "DATA", data_dir):
                with self.assertRaises(SystemExit) as raised:
                    scan_module.main()
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual((data_dir / "tenders.json").read_bytes(), corrupt)




if __name__ == "__main__":
    unittest.main()
