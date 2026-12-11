@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo ============================================================
echo GeM Tracker - visible Chrome scan (manual verification only)
echo ============================================================
set "CURRENT_BRANCH="
for /f "delims=" %%B in ('git rev-parse --abbrev-ref HEAD') do set "CURRENT_BRANCH=%%B"
if not "%CURRENT_BRANCH%"=="fix/browser-assisted-gem-scan" (
  echo ERROR: Checkout branch fix/browser-assisted-gem-scan first.
  echo This runner will not switch branches or overwrite local work.
  exit /b 20
)
where py >nul 2>&1
if errorlevel 1 (
  echo ERROR: Python Launcher was not found.
  exit /b 21
)
py -3.8 --version
if errorlevel 1 (
  echo ERROR: Python 3.8 is required by this project runner.
  exit /b 22
)
if exist "%~dp0chromedriver.exe" set "GEM_CHROMEDRIVER=%~dp0chromedriver.exe"
echo Installing optional Selenium dependency...
py -3.8 -m pip install -r requirements-browser.txt
if errorlevel 1 exit /b 23
set "GEM_BROWSER_MODE=1"
echo.
echo Chrome will open visibly. If GeM presents CAPTCHA, solve it manually.
echo Do not copy or share cookies, tokens, passwords or OTPs.
echo If GeM refuses continuation, the scan stops and preserves old data.
echo.
py -3.8 scripts\scan_gem.py
set "RESULT=%ERRORLEVEL%"
echo.
echo Browser scan finished with exit code %RESULT%.
echo Check data\status.json. Success requires all 3 buyers and PDF verification.
exit /b %RESULT%
