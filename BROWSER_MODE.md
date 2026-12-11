# Supervised visible Chrome mode

This is an opt-in local mode for an operator who is permitted to use GeM's public
portal. It does **not** bypass CAPTCHA or other access controls.

## Run on Windows

1. Fetch this branch and check it out in a clean local clone:
   `git fetch origin`
   `git checkout fix/browser-assisted-gem-scan`
2. Confirm Chrome and Python 3.8 are installed.
3. Put a ChromeDriver version compatible with the installed Chrome at the
   repository root as `chromedriver.exe`, or set `GEM_CHROMEDRIVER` to its path.
4. Run `run_browser_scan.bat`.
5. Chrome opens visibly on the official GeM advance-search page. If GeM shows a
   challenge, solve it yourself in that window and press Enter in the console.
6. The scanner checks that the normal form/CSRF field has returned before
   continuing. If a later request is denied or challenged, it stops. Start a
   fresh run only after confirming GeM permits further access.

The browser session is a new Selenium-launched Chrome window. It is **not**
your existing Chrome profile and does not import its cookies, login state, or
session tokens. Do not copy cookies/tokens into configuration or chat.

If a request returns a visible CAPTCHA/challenge page with a normal HTTP
response, the scanner pauses, opens the official advance-search page in that
same Chrome window, and waits for you to solve it. After you confirm, it checks
that the challenge is gone and refreshes the form token, then retries that
single public request once. If the challenge is not visible in Chrome, remains
after verification, or GeM returns HTTP 401/403/429, scanning stops safely;
denied requests are never retried.

## Scope and safety

- Only official HTTPS endpoints on `bidplus.gem.gov.in` are accepted.
- Browser requests use the visible browser's same-origin context.
- No headless mode, stealth settings, proxy rotation, CAPTCHA solving, cookie
  extraction, login automation, OTP handling, or automatic retry after 401/403/429.
- A challenge on a search/detail/PDF request stops the run; manual verification
  at the initial page is not treated as permission to evade a later block.
- If GeM's terms or response prohibit this automated continuation, do not use
  browser mode. Use the portal manually and import only the official PDFs
  through the existing verified local importer.
- Existing verified tender data is replaced only after all three buyer scans
  complete and publication checks pass. Failed scans preserve the previous
  tender snapshot.
- Browser mode is local-only. It does not push data or deploy the dashboard.

## Verification boundary

Unit tests use a fake browser driver and test pause/resume, denied responses,
same-origin restrictions, and byte-preserving PDF handling. These tests do not
prove that GeM currently permits automated browser requests, nor do they prove
a live tender scan. A live success is only recorded by the scanner after all
three buyer searches and official PDF checks complete.
