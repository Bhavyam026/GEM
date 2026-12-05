@echo off
setlocal EnableExtensions
set "PYTHONDONTWRITEBYTECODE=1"
for %%I in ("%~dp0.") do set "REPO_DIR=%%~fI"
cd /d "%REPO_DIR%"
if not exist ".git" goto no_repo
if not exist "%USERPROFILE%\GeM-Logs" mkdir "%USERPROFILE%\GeM-Logs"
set "LOG_FILE=%USERPROFILE%\GeM-Logs\local-scan.log"
call :main >> "%LOG_FILE%" 2>&1
set "RESULT=%ERRORLEVEL%"
echo.
echo GeM scan runner finished with exit code %RESULT%.
echo Log: "%LOG_FILE%"
exit /b %RESULT%

:no_repo
echo ERROR: Run this file from the root of the Bhavyam026/GEM repository.
exit /b 10

:main
echo ============================================================
echo Starting local GeM scan
echo ============================================================
echo Repository: "%REPO_DIR%"

echo Registering the daily 11:00 AM GeM scan in Windows Task Scheduler...
where schtasks >nul 2>&1
if errorlevel 1 goto scheduler_unavailable
schtasks /Create /SC DAILY /ST 11:00 /TN "GeM Tender Tracker Scan" /TR "\"%REPO_DIR%\run_local_scan.bat\"" /F
if errorlevel 1 goto scheduler_failed
echo Daily 11:00 AM task is registered for the current Windows user.
goto scheduler_done

:scheduler_unavailable
echo WARNING: schtasks.exe was not found; automatic daily scheduling was not configured.
goto scheduler_done

:scheduler_failed
echo WARNING: Windows did not allow task registration. Scan will continue manually.

:scheduler_done
where py >nul 2>&1
if errorlevel 1 goto no_python
py -3.8 -c "import sys; print(sys.version); sys.exit(0 if sys.version_info[0]==3 and sys.version_info[1]==8 else 1)"
if errorlevel 1 goto wrong_python

where git >nul 2>&1
if errorlevel 1 goto no_git

echo Repository folder verified by .git marker. Git commands below will report any repository errors.

set "WORKTREE_STATUS=%TEMP%\gem_worktree_status.txt"
git -C "%REPO_DIR%" status --porcelain --untracked-files=no > "%WORKTREE_STATUS%" 2>&1
if errorlevel 1 goto git_check_failed
for %%A in ("%WORKTREE_STATUS%") do if %%~zA GTR 0 goto dirty_worktree

echo Updating repository from GitHub...
git -C "%REPO_DIR%" pull --rebase origin main
if errorlevel 1 goto pull_failed

py -3.8 -c "import pypdf" >nul 2>&1
if errorlevel 1 goto install_requirements

goto run_scan

:no_python
echo ERROR: Python Launcher py.exe was not found in PATH.
exit /b 11

:wrong_python
echo ERROR: Python 3.8.x was not found through py -3.8.
exit /b 12

:no_git
echo ERROR: Git was not found in PATH.
exit /b 13

:no_git_repo
echo ERROR: Git could not identify the repository at "%REPO_DIR%".
exit /b 19

:git_check_failed
echo ERROR: Git could not check the repository state. No scan was started.
exit /b 20

:dirty_worktree
echo ERROR: Tracked repository files have local changes. Commit or stash them before scanning.
exit /b 14

:staged_worktree
echo ERROR: Tracked repository files are staged locally. Commit or unstage them before scanning.
exit /b 14

:pull_failed
echo ERROR: git pull failed. Check internet and saved GitHub authentication.
exit /b 15

:install_requirements
echo Installing scanner dependency...
py -3.8 -m pip install -r "%REPO_DIR%\requirements.txt"
if errorlevel 1 goto install_failed

:run_scan
echo Running official GeM Advance Search collector...
py -3.8 "%REPO_DIR%\scripts\scan_gem.py"
set "SCAN_RESULT=%ERRORLEVEL%"

echo Running local GeM PDF import from inbox...
py -3.8 "%REPO_DIR%\scripts\import_local.py" --input-dir "%REPO_DIR%\inbox"
set "IMPORT_RESULT=%ERRORLEVEL%"
if not "%IMPORT_RESULT%"=="0" echo WARNING: Local PDF import failed verification; existing tender data was preserved.

echo Staging tender data and scan status...
git -C "%REPO_DIR%" add -A data
if errorlevel 1 goto add_failed
set "DATA_STATUS=%TEMP%\gem_data_status.txt"
git -C "%REPO_DIR%" status --porcelain -- data > "%DATA_STATUS%" 2>&1
if errorlevel 1 goto git_check_failed
for %%A in ("%DATA_STATUS%") do if %%~zA EQU 0 goto no_changes

git -C "%REPO_DIR%" config user.name >nul 2>&1
if errorlevel 1 git -C "%REPO_DIR%" config user.name "GeM Local Auto Scanner"
git -C "%REPO_DIR%" config user.email >nul 2>&1
if errorlevel 1 git -C "%REPO_DIR%" config user.email "gem-local-scanner@users.noreply.github.com"

git -C "%REPO_DIR%" commit -m "Update GeM tender scan data (local PC)"
if errorlevel 1 goto commit_failed

echo Publishing scan data and status to GitHub...
git -C "%REPO_DIR%" push origin main
if errorlevel 1 goto push_failed

echo GitHub updated. The dashboard can now receive the published scan status and data.
if not "%SCAN_RESULT%"=="0" echo WARNING: Online GeM scan was incomplete. Existing tender data was preserved.
if not "%SCAN_RESULT%"=="0" exit /b %SCAN_RESULT%
if not "%IMPORT_RESULT%"=="0" exit /b %IMPORT_RESULT%
exit /b 0

:no_changes
echo No tender/status changes to publish.
if not "%SCAN_RESULT%"=="0" exit /b %SCAN_RESULT%
exit /b %IMPORT_RESULT%

:add_failed
echo ERROR: Could not stage tender data.
exit /b 21

:install_failed
echo ERROR: Could not install requirements.
exit /b 16

:commit_failed
echo ERROR: Could not create data commit.
exit /b 17

:push_failed
echo ERROR: Push failed. Local commit is retained for a later retry.
exit /b 18
