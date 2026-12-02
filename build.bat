@echo off
rem Build Smart File Organizer into dist\SmartFileOrganizer\ (one-folder build).
setlocal
cd /d "%~dp0"

if not exist venv\Scripts\python.exe (
    echo Creating virtual environment...
    python -m venv venv || goto :error
)
call venv\Scripts\activate.bat || goto :error

python -m pip install --upgrade pip
pip install -r requirements-build.txt || goto :error

python tools\make_icon.py || goto :error
python -m pytest -q || goto :error

pyinstaller app.spec --noconfirm --clean || goto :error

echo.
echo Build finished: dist\SmartFileOrganizer\SmartFileOrganizer.exe
echo Optional installer: compile installer.iss with Inno Setup 6.
exit /b 0

:error
echo.
echo Build FAILED (see messages above).
exit /b 1
