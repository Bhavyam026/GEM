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

    def test_cctv_without_explicit_q3_is_rejected(self):
        with patch.object(import_local, "extract_pdf_text", return_value=self.pdf_text.replace("Q3", "Q2")):
            with self.assertRaisesRegex(ValueError, "Q3"):
                import_local.validate_manifest_record(self.record, self.inbox)

    def test_wrong_buyer_is_rejected(self):
        bad = dict(self.record, buyer_code="NPCIL")
        with self.assertRaisesRegex(ValueError, "buyer name"):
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


if __name__ == "__main__":
    unittest.main()
