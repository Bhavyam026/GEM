import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import import_local


class LocalPdfImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inbox = self.root / "inbox"
        self.data = self.root / "data"
        self.inbox.mkdir()
        self.data.mkdir()
        self.pdf_bytes = b"%PDF-1.7\noriginal GeM PDF bytes\n%%EOF"
        (self.inbox / "bid.pdf").write_bytes(self.pdf_bytes)
        self.pdf_text = (
            "Bid Number GEM/2026/B/1234567\n"
            "Organisation Name: Bhabha Atomic Research Centre\n"
            "Bhabha Atomic Research Centre\n"
            "Ministry: PMO\nDepartment: Department of Atomic Energy\n"
            "Supply of CCTV cameras Q3\n"
            "Bid End Date: 20-12-2026\n"
            "Consignees/Reporting Officer and Quantity\n"
            "Delivery Address: BARC Hospital, Mumbai 400094\n"
            "Buyer Added Bid Specific Terms and Conditions"
        )
        self.record = {
            "bid_number": "GEM/2026/B/1234567",
            "downloaded_from_official_gem": True,
            "title": "Supply of CCTV cameras",
            "buyer_code": "BARC",
            "category": "CCTV & Surveillance",
            "bid_end_date": "2026-12-20T17:00:00+05:30",
            "pdf_file": "bid.pdf",
            "official_listing_url": "https://bidplus.gem.gov.in/advance-search",
            "official_pdf_url": "https://bidplus.gem.gov.in/showbidDocument/12345678",
        }
        self.patches = [
            patch.object(import_local, "ROOT", self.root),
            patch.object(import_local, "DATA", self.data),
            patch.object(import_local, "extract_pdf_text", return_value=self.pdf_text),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_valid_pdf_manifest_creates_manual_import_record_and_preserves_bytes(self):
        result = import_local.validate_manifest_record(self.record, self.inbox)
        self.assertEqual(result["source_type"], "Official GeM PDF (manual download)")
        self.assertTrue(result["source_attested"])
        self.assertTrue(result["pdf_verified"])
        self.assertEqual(result["gem_category_tier"], "Q3")
        self.assertEqual(result["location"], "Mumbai")
        self.assertEqual(result["pdf_sha256"], hashlib.sha256(self.pdf_bytes).hexdigest())
        saved = self.root / result["pdf_local_path"]
        self.assertEqual(saved.read_bytes(), self.pdf_bytes)


    def test_explicit_official_download_attestation_is_required(self):
        bad = dict(self.record)
        bad.pop("downloaded_from_official_gem")
        with self.assertRaisesRegex(ValueError, "downloaded_from_official_gem"):
            import_local.validate_manifest_record(bad, self.inbox)

    def test_cctv_without_explicit_q3_is_rejected(self):
        with patch.object(import_local, "extract_pdf_text", return_value=self.pdf_text.replace("Q3", "Q2")):
            with self.assertRaisesRegex(ValueError, "Q3"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_buyer_acronym_in_delivery_text_cannot_override_buyer_field(self):
        text = self.pdf_text.replace(
            "Organisation Name: Bhabha Atomic Research Centre",
            "Organisation Name: Nuclear Power Corporation of India Limited",
        )
        with patch.object(import_local, "extract_pdf_text", return_value=text):
            with self.assertRaisesRegex(ValueError, "buyer organisation field"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_tender_title_must_be_present_in_pdf(self):
        bad = dict(self.record, title="Supply of unrelated office furniture")
        with self.assertRaisesRegex(ValueError, "tender title"):
            import_local.validate_manifest_record(bad, self.inbox)

    def test_ministry_and_department_must_match_their_labelled_fields(self):
        text = self.pdf_text.replace(
            "Department: Department of Atomic Energy",
            "Department: Ministry of Defence",
        ).replace(
            "Buyer Added Bid Specific Terms and Conditions",
            "Buyer Added Bid Specific Terms and Conditions mention Department of Atomic Energy",
        )
        with patch.object(import_local, "extract_pdf_text", return_value=text):
            with self.assertRaisesRegex(ValueError, "labelled Ministry / Department"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_wrong_buyer_is_rejected(self):
        bad = dict(self.record, buyer_code="NPCIL")
        with self.assertRaisesRegex(ValueError, "buyer organisation field"):
            import_local.validate_manifest_record(bad, self.inbox)

    def test_pdf_missing_target_delivery_location_is_rejected(self):
        text = self.pdf_text.replace(
            "Consignees/Reporting Officer and Quantity\nDelivery Address: BARC Hospital, Mumbai 400094",
            "General conditions mention Mumbai 400094"
        )
        with patch.object(import_local, "extract_pdf_text", return_value=text):
            with self.assertRaisesRegex(ValueError, "geography"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_deadline_not_in_pdf_is_rejected(self):
        text = self.pdf_text.replace("20-12-2026", "19-12-2026")
        with patch.object(import_local, "extract_pdf_text", return_value=text):
            with self.assertRaisesRegex(ValueError, "end date"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_pdf_outside_inbox_is_rejected(self):
        bad = dict(self.record, pdf_file="../outside.pdf")
        with self.assertRaisesRegex(ValueError, "filename"):
            import_local.validate_manifest_record(bad, self.inbox)

    def test_pdf_bid_number_must_match_manifest(self):
        text = self.pdf_text.replace("GEM/2026/B/1234567", "GEM/2026/B/7654321")
        with patch.object(import_local, "extract_pdf_text", return_value=text):
            with self.assertRaisesRegex(ValueError, "Bid Number"):
                import_local.validate_manifest_record(self.record, self.inbox)


    def test_invalid_manifest_does_not_overwrite_existing_tenders(self):
        existing = [{"bid_number": "GEM/2026/B/7654321", "source_type": "Secondary listing"}]
        (self.data / "tenders.json").write_text(
            __import__("json").dumps(existing), encoding="utf-8"
        )
        (self.data / "status.json").write_text(
            __import__("json").dumps({"last_scan_success": False, "scan_status": "blocked_challenge"}),
            encoding="utf-8"
        )
        (self.inbox / "bad.json").write_text(
            '{"records":[{}]}', encoding="utf-8"
        )
        with patch("sys.argv", ["import_local.py", "--input-dir", str(self.inbox)]):
            result = import_local.main()
        self.assertEqual(result, 2)
        after = __import__("json").loads((self.data / "tenders.json").read_text(encoding="utf-8"))
        status = __import__("json").loads((self.data / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(after, existing)
        self.assertFalse(status["last_scan_success"])
        self.assertFalse(status["last_local_import_success"])

    def test_successful_import_merges_without_deleting_unverified_leads(self):
        existing = [{
            "bid_number": "GEM/2026/B/7654321",
            "title": "Old secondary lead",
            "source_type": "Secondary listing",
        }]
        (self.data / "tenders.json").write_text(
            __import__("json").dumps(existing), encoding="utf-8"
        )
        (self.data / "status.json").write_text(
            __import__("json").dumps({"last_scan_success": False, "scan_status": "blocked_challenge"}),
            encoding="utf-8"
        )
        (self.inbox / "valid.json").write_text(
            '{"records":[{"bid_number":"GEM/2026/B/1234567"}]}', encoding="utf-8"
        )
        imported = {
            "bid_number": "GEM/2026/B/1234567",
            "title": "New verified manual PDF",
            "buyer_code": "BARC",
            "source_type": "Official GeM PDF (manual download)",
            "pdf_verified": True,
            "source_attested": True,
            "bid_end_date": "2026-12-20",
            "first_seen": "2026-12-05",
        }
        with patch.object(import_local, "validate_manifest_record", return_value=imported):
            with patch("sys.argv", ["import_local.py", "--input-dir", str(self.inbox)]):
                result = import_local.main()
        self.assertEqual(result, 0)
        after = __import__("json").loads((self.data / "tenders.json").read_text(encoding="utf-8"))
        status = __import__("json").loads((self.data / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(len(after), 2)
        self.assertTrue(any(item.get("source_type") == "Secondary listing" for item in after))
        self.assertTrue(any(item.get("source_type") == "Official GeM PDF (manual download)" for item in after))
        self.assertFalse(status["last_scan_success"])
        self.assertTrue(status["last_local_import_success"])


    def test_corrupt_status_json_prevents_any_import_publication(self):
        existing = [{"bid_number": "GEM/2026/B/7654321", "source_type": "Secondary listing"}]
        (self.data / "tenders.json").write_text(
            __import__("json").dumps(existing), encoding="utf-8"
        )
        corrupt_status = b'{"last_scan_success":'
        (self.data / "status.json").write_bytes(corrupt_status)
        (self.inbox / "valid.json").write_text(
            '{"records":[{"bid_number":"GEM/2026/B/1234567"}]}', encoding="utf-8"
        )
        with patch.object(import_local, "validate_manifest_record", return_value={
            "bid_number": "GEM/2026/B/1234567",
            "title": "Test import",
            "source_type": "Official GeM PDF (manual download)",
            "pdf_verified": True,
            "source_attested": True,
            "bid_end_date": "2026-12-20",
            "first_seen": "2026-12-05",
        }):
            with patch("sys.argv", ["import_local.py", "--input-dir", str(self.inbox)]):
                result = import_local.main()
        self.assertEqual(result, 2)
        after = __import__("json").loads((self.data / "tenders.json").read_text(encoding="utf-8"))
        self.assertEqual(after, existing)
        self.assertEqual((self.data / "status.json").read_bytes(), corrupt_status)


if __name__ == "__main__":
    unittest.main()
