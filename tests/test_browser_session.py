import base64
import unittest

from scripts.browser_session import (
    BrowserGeMSession, BrowserAccessChallenge, looks_like_challenge,
    ADVANCE_SEARCH,
)


class FakeDriver:
    def __init__(self, pages=None, async_results=None):
        self.pages = list(pages or [])
        self.page_source = ""
        self.visited = []
        self.async_results = list(async_results or [])
        self.async_calls = []
        self.quit_called = False

    def get(self, url):
        self.visited.append(url)
        self.page_source = self.pages.pop(0) if self.pages else ""

    def execute_async_script(self, *args):
        self.async_calls.append(args)
        return self.async_results.pop(0)

    def quit(self):
        self.quit_called = True


class VisibleBrowserSessionTests(unittest.TestCase):
    def test_detects_common_ge_m_challenge_text(self):
        self.assertTrue(looks_like_challenge("<title>Verify you are human</title>"))
        self.assertTrue(looks_like_challenge("CAPTCHA required"))
        self.assertFalse(looks_like_challenge("<form>csrf_bd_gem_nk</form>"))

    def test_manual_verification_pauses_then_reloads_same_ge_m_page(self):
        token = "a" * 32
        normal = '<input type="hidden" name="csrf_bd_gem_nk" value="%s">' % token
        driver = FakeDriver([
            "<html>CAPTCHA verify you are human</html>",
            normal,
        ])
        prompts = []
        session = BrowserGeMSession(
            driver=driver,
            input_func=lambda prompt: prompts.append(prompt),
            output_func=lambda message: None,
        )
        session.init()
        self.assertEqual(session.csrf, token)
        self.assertEqual(driver.visited, [ADVANCE_SEARCH, ADVANCE_SEARCH])
        self.assertEqual(len(prompts), 1)

    def test_challenge_still_present_after_manual_review_stops_scan(self):
        driver = FakeDriver([
            "<html>CAPTCHA</html>",
            "<html>Access denied</html>",
        ])
        session = BrowserGeMSession(
            driver=driver, input_func=lambda prompt: None,
            output_func=lambda message: None,
        )
        with self.assertRaises(BrowserAccessChallenge):
            session.init()
        self.assertEqual(len(driver.visited), 2)

    def test_in_page_access_denial_is_not_retried_or_bypassed(self):
        driver = FakeDriver(async_results=[{"status": 403, "text": "Forbidden"}])
        session = BrowserGeMSession(driver=driver)
        with self.assertRaises(BrowserAccessChallenge):
            session.request("https://bidplus.gem.gov.in/search-bids")
        self.assertEqual(len(driver.async_results), 0)

    def test_api_challenge_pauses_then_retries_once_with_refreshed_csrf(self):
        from urllib.parse import parse_qs
        token = "b" * 32
        normal = '<input type="hidden" name="csrf_bd_gem_nk" value="%s">' % token
        driver = FakeDriver(
            pages=["<html>CAPTCHA</html>", normal],
            async_results=[
                {"status": 200, "text": "<html>CAPTCHA</html>"},
                {"status": 200, "text": '{"code":200}'},
            ],
        )
        prompts = []
        session = BrowserGeMSession(
            driver=driver, input_func=lambda prompt: prompts.append(prompt),
            output_func=lambda message: None,
        )
        session.csrf = "old-token"
        result = session.request(
            "https://bidplus.gem.gov.in/search-bids",
            data=b"payload=x&csrf_bd_gem_nk=old-token",
        )
        self.assertEqual(result, '{"code":200}')
        self.assertEqual(len(prompts), 1)
        self.assertEqual(len(driver.async_calls), 2)
        self.assertIn("csrf_bd_gem_nk=bbbb", driver.async_calls[1][3] if False else str(driver.async_calls[1]))
        self.assertEqual(session.csrf, token)

    def test_pdf_challenge_pauses_then_retries_once(self):
        import base64
        token = "c" * 32
        normal = '<input type="hidden" name="csrf_bd_gem_nk" value="%s">' % token
        pdf = b"%PDF-1.7\\nverified\\n%%EOF"
        driver = FakeDriver(
            pages=["<html>Verify you are human</html>", normal],
            async_results=[
                {"status": 200, "base64": base64.b64encode(b"<html>CAPTCHA</html>").decode("ascii")},
                {"status": 200, "base64": base64.b64encode(pdf).decode("ascii")},
            ],
        )
        prompts = []
        session = BrowserGeMSession(
            driver=driver, input_func=lambda prompt: prompts.append(prompt),
            output_func=lambda message: None,
        )
        self.assertEqual(
            session.request_bytes("https://bidplus.gem.gov.in/showbidDocument/123"),
            pdf,
        )
        self.assertEqual(len(prompts), 1)
        self.assertEqual(len(driver.async_calls), 2)

    def test_non_gem_origin_is_rejected_before_browser_request(self):
        driver = FakeDriver()
        session = BrowserGeMSession(driver=driver)
        with self.assertRaises(ValueError):
            session.request("https://example.com/")
        self.assertEqual(driver.async_results, [])

    def test_pdf_response_is_returned_byte_for_byte(self):
        original = b"%PDF-1.7\\nOriginal official PDF\\n%%EOF"
        encoded = base64.b64encode(original).decode("ascii")
        driver = FakeDriver(async_results=[{
            "status": 200, "contentType": "application/pdf", "base64": encoded
        }])
        session = BrowserGeMSession(driver=driver)
        self.assertEqual(
            session.request_bytes("https://bidplus.gem.gov.in/showbidDocument/123"),
            original,
        )

    def test_browser_owned_driver_is_closed(self):
        driver = FakeDriver()
        session = BrowserGeMSession()
        session.driver = driver
        session.close()
        self.assertTrue(driver.quit_called)


if __name__ == "__main__":
    unittest.main()
