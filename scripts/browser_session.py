"""Visible Selenium session for GeM public search.

This is an opt-in, user-supervised browser workflow. It never imports cookies,
reads browser profiles, solves challenges, or retries denied requests. When a
challenge is detected, it pauses for the operator to solve it in this window.
"""
from __future__ import print_function

import base64
import json
import os
import re
import sys
from urllib.parse import urlparse

BASE = "https://bidplus.gem.gov.in"
ADVANCE_SEARCH = BASE + "/advance-search"
SEARCH_API = BASE + "/search-bids"
CHALLENGE_MARKERS = (
    "captcha", "access denied", "verify you are human",
    "unusual traffic", "security check",
)


class BrowserAccessChallenge(RuntimeError):
    pass


def looks_like_challenge(value):
    value = (value or "").lower()
    return any(marker in value for marker in CHALLENGE_MARKERS)


class BrowserGeMSession:
    """Implements the scanner's session interface using a visible Chrome window."""

    def __init__(self, driver=None, input_func=None, output_func=None):
        self.driver = driver
        self._input = input_func or input
        self._print = output_func or print
        self.csrf = ""
        self._owns_driver = driver is None

    def _start(self):
        if self.driver is not None:
            return
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.chrome.service import Service
        except ImportError as exc:
            raise RuntimeError(
                "Browser mode requires Selenium. Install requirements-browser.txt."
            ) from exc

        options = Options()
        # Deliberately visible: the operator must be able to see and solve GeM's
        # own challenge. Do not add headless, stealth, proxy or profile flags.
        options.add_argument("--start-maximized")
        options.add_argument("--disable-notifications")
        driver_path = os.environ.get("GEM_CHROMEDRIVER", "").strip()
        service = Service(executable_path=driver_path) if driver_path else Service()
        self.driver = webdriver.Chrome(service=service, options=options)
        self.driver.set_page_load_timeout(60)

    def _pause_for_manual_verification(self):
        html = self.driver.page_source or ""
        if not looks_like_challenge(html):
            self.driver.get(ADVANCE_SEARCH)
            html = self.driver.page_source or ""
        if not looks_like_challenge(html):
            raise BrowserAccessChallenge(
                "A request was challenged, but GeM did not expose a solvable challenge page in Chrome."
            )
        self._print("\\nGeM access challenge detected in the visible Chrome window.")
        self._print("Solve it manually in that same window. Do not share cookies or tokens.")
        self._input("After GeM shows the normal advance-search page, press Enter here...")
        self.driver.get(ADVANCE_SEARCH)
        html = self.driver.page_source or ""
        if looks_like_challenge(html):
            raise BrowserAccessChallenge(
                "GeM challenge remained after manual verification; scan stopped safely."
            )
        token_patterns = (
            r'name="csrf_bd_gem_nk"\s+value="([^"]+)',
            r'value="([^"]+)"\s+name="csrf_bd_gem_nk"',
            r"name='csrf_bd_gem_nk'\s+value='([^']+)'",
        )
        for pattern in token_patterns:
            match = re.search(pattern, html, re.I)
            if match:
                self.csrf = match.group(1)
                break
        if not self.csrf:
            raise BrowserAccessChallenge(
                "GeM page returned but fresh CSRF field was missing after manual verification."
            )

    def _open_search_page(self):
        self._start()
        self.driver.get(ADVANCE_SEARCH)
        html = self.driver.page_source or ""
        if looks_like_challenge(html):
            self._pause_for_manual_verification()
            html = self.driver.page_source or ""
        if looks_like_challenge(html):
            raise BrowserAccessChallenge("GeM still displays an access challenge.")
        if "csrf_bd_gem_nk" not in html:
            raise RuntimeError(
                "GeM advance-search form/CSRF field was not found. Portal markup may have changed."
            )
        patterns = (
            r'name="csrf_bd_gem_nk"\s+value="([^"]+)',
            r'value="([^"]+)"\s+name="csrf_bd_gem_nk"',
            r"name='csrf_bd_gem_nk'\s+value='([^']+)'",
        )
        for pattern in patterns:
            match = re.search(pattern, html, re.I)
            if match:
                self.csrf = match.group(1)
                break
        if not self.csrf:
            # Diagnostic only: expose page metadata and field names, never values.
            title = getattr(self.driver, "title", "")
            current_url = getattr(self.driver, "current_url", "")
            try:
                field_names = self.driver.execute_script(
                    "return Array.from(document.querySelectorAll('input')).map("
                    "e => ({name:e.name || '', id:e.id || '', type:e.type || ''}));"
                )
            except Exception:
                field_names = []
            self._print("GeM page title: %s" % title)
            self._print("GeM page URL: %s" % current_url)
            self._print("Visible form field names (values hidden): %s" % field_names)
            self._print("Browser will remain open for inspection. Do not share credentials or tokens.")
            self._input("Press Enter in this Command Prompt to close the browser...")
            raise RuntimeError("Fresh GeM CSRF field could not be parsed; diagnostic details printed.")

    def init(self):
        self._open_search_page()

    def _same_origin_fetch(self, url, method="GET", body=None, headers=None):
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "bidplus.gem.gov.in":
            raise ValueError("Browser session only permits official GeM HTTPS endpoints.")
        script = """
            const done = arguments[arguments.length - 1];
            const url = arguments[0], method = arguments[1], body = arguments[2], headers = arguments[3];
            fetch(url, {method, body, headers, credentials: 'same-origin'})
              .then(async r => done({status:r.status, contentType:r.headers.get('content-type') || '',
                                     text: await r.text()}))
              .catch(e => done({error:String(e)}));
        """
        safe_headers = {
            key: value for key, value in (headers or {}).items()
            if key.lower() not in ("origin", "referer", "cookie", "host", "content-length")
        }
        result = self.driver.execute_async_script(
            script, url, method, body, safe_headers
        )
        if result.get("error"):
            raise RuntimeError("GeM browser request failed: " + result["error"])
        if result.get("status") in (401, 403, 429):
            raise BrowserAccessChallenge(
                "GeM returned HTTP %s in the browser; stopped without retry." % result["status"]
            )
        if looks_like_challenge(result.get("text", "")):
            # A 200 challenge page is different from an HTTP access denial.
            # Pause for the operator, refresh the form/CSRF in this same window,
            # then allow exactly one retry of this public request.
            self._pause_for_manual_verification()
            if method == "POST" and body:
                from urllib.parse import parse_qs, urlencode
                form = parse_qs(body, keep_blank_values=True)
                if "csrf_bd_gem_nk" in form:
                    form["csrf_bd_gem_nk"] = [self.csrf]
                    body = urlencode(form, doseq=True)
            result = self.driver.execute_async_script(
                script, url, method, body, safe_headers
            )
            if result.get("error"):
                raise RuntimeError("GeM browser request failed after manual verification: " + result["error"])
            if result.get("status") in (401, 403, 429) or looks_like_challenge(result.get("text", "")):
                raise BrowserAccessChallenge(
                    "GeM did not permit the request after manual verification; scan stopped."
                )
        return result

    def request(self, url, data=None, headers=None, attempts=1):
        result = self._same_origin_fetch(url, "POST" if data is not None else "GET",
                                         data.decode("utf-8") if isinstance(data, bytes) else data,
                                         headers)
        if result["status"] >= 400:
            raise RuntimeError("GeM returned HTTP %s." % result["status"])
        return result.get("text", "")

    def request_bytes(self, url, data=None, headers=None, attempts=1):
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "bidplus.gem.gov.in":
            raise ValueError("Browser session only permits official GeM HTTPS endpoints.")
        script = """
            const done = arguments[arguments.length - 1];
            fetch(arguments[0], {credentials:'same-origin', headers:arguments[1] || {}})
              .then(async r => {
                const contentType = r.headers.get('content-type') || '';
                const b = new Uint8Array(await r.arrayBuffer());
                let binary = '';
                for (let i=0; i<b.length; i+=0x8000)
                  binary += String.fromCharCode(...b.subarray(i, i+0x8000));
                done({status:r.status, contentType, base64:btoa(binary)});
              }).catch(e => done({error:String(e)}));
        """
        result = self.driver.execute_async_script(script, url, headers or {})
        if result.get("error"):
            raise RuntimeError("GeM PDF request failed: " + result["error"])
        if result.get("status") in (401, 403, 429):
            raise BrowserAccessChallenge("GeM denied the PDF request; scan stopped.")
        raw = base64.b64decode(result.get("base64", ""))
        if looks_like_challenge(raw[:30000].decode("utf-8", "ignore")):
            self._pause_for_manual_verification()
            result = self.driver.execute_async_script(script, url, headers or {})
            if result.get("error") or result.get("status") in (401, 403, 429):
                raise BrowserAccessChallenge("GeM did not permit the PDF request after manual verification.")
            raw = base64.b64decode(result.get("base64", ""))
            if looks_like_challenge(raw[:30000].decode("utf-8", "ignore")):
                raise BrowserAccessChallenge("GeM continued to challenge the PDF request; scan stopped.")
        return raw

    def search(self, buyer_key, page):
        if not self.csrf:
            self.init()
        from urllib.parse import urlencode
        try:
            from scripts.scan_gem import GeMSession, SEARCH_API, ADVANCE_SEARCH
        except ModuleNotFoundError:
            from scan_gem import GeMSession, SEARCH_API, ADVANCE_SEARCH
        payload = GeMSession.build_advance_payload(buyer_key, page)
        form = urlencode({
            "payload": json.dumps(payload, separators=(",", ":")),
            "csrf_bd_gem_nk": self.csrf,
        })
        raw = self.request(
            SEARCH_API, data=form.encode("utf-8"),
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
            raise RuntimeError("GeM Advance Search returned unexpected response code.")
        response = data.get("response", {}).get("response", {})
        docs = response.get("docs")
        if not isinstance(docs, list):
            raise RuntimeError("GeM Advance Search response did not contain docs.")
        return {
            "total": int(response.get("numFound", 0)),
            "start": int(response.get("start", 0)),
            "current_page": data.get("current_page"),
            "docs": docs,
        }

    def detail(self, bid_id):
        return self.request_bytes(
            BASE + "/showbidDocument/" + str(bid_id),
            headers={"Accept": "application/pdf,*/*",
                     "Referer": BASE + "/all-bids"},
        )

    def close(self):
        if self.driver is not None and self._owns_driver:
            try:
                self.driver.quit()
            finally:
                self.driver = None
