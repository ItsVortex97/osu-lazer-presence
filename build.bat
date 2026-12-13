@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
cd /d "%ROOT%" || goto failed

REM One normal tray executable. No debug build and no assets folder.

echo.
echo [1/5] Checking project files...
if not exist "%ROOT%main.py" (
    echo ERROR: main.py was not found next to build.bat.
    goto failed
)
if not exist "%ROOT%requirements.txt" (
    echo ERROR: requirements.txt was not found next to build.bat.
    goto failed
)
if not exist "%ROOT%osu_presence.png" (
    echo ERROR: osu_presence.png was not found next to build.bat.
    goto failed
)
if not exist "%ROOT%osu_presence_tray.png" (
    echo ERROR: osu_presence_tray.png was not found next to build.bat.
    goto failed
)

set "PYTHON_LAUNCHER=py"
where py >nul 2>nul
if errorlevel 1 (
    set "PYTHON_LAUNCHER=python"
    where python >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Python was not found. Install Python 3.10 or newer and add it to PATH.
        goto failed
    )
)

echo.
echo [2/5] Checking Python version...
%PYTHON_LAUNCHER% -c "import sys; print('Using Python', sys.version.split()[0]); sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo ERROR: Python 3.10 or newer is required.
    goto failed
)

echo.
echo [3/5] Installing requirements and updating PyInstaller...
%PYTHON_LAUNCHER% -m pip install --disable-pip-version-check --upgrade -r "%ROOT%requirements.txt" pyinstaller
if errorlevel 1 goto failed

REM Make the Windows EXE icon from the PNG in the project root.
echo.
echo [4/5] Preparing the osu! icon...
%PYTHON_LAUNCHER% -c "from PIL import Image; Image.open(r'%ROOT%osu_presence.png').convert('RGBA').save(r'%ROOT%osu_presence.ico', format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
if errorlevel 1 goto failed

REM Remove stale PyInstaller output. Close the app before rebuilding it.
if exist "%ROOT%build" rmdir /s /q "%ROOT%build"
if exist "%ROOT%dist" rmdir /s /q "%ROOT%dist"
if exist "%ROOT%build" (
    echo ERROR: The old build folder could not be removed.
    goto failed
)
if exist "%ROOT%dist" (
    echo ERROR: The old dist folder could not be removed.
    echo Close osu!Lazer Presence.exe if it is still running, then try again.
    goto failed
)
mkdir "%ROOT%build\work"
if errorlevel 1 goto failed
mkdir "%ROOT%build\spec"
if errorlevel 1 goto failed
mkdir "%ROOT%dist"
if errorlevel 1 goto failed

echo.
echo [5/5] Building osu!Lazer Presence.exe...
echo Keep this window open while PyInstaller packages the executable.
echo.

REM Keep this lean. --collect-all caused the old PKG stage to become huge.
%PYTHON_LAUNCHER% -m PyInstaller --noconfirm --onefile --windowed ^
  --name "osu!Lazer Presence" ^
  --icon="%ROOT%osu_presence.ico" ^
  --add-data="%ROOT%osu_presence.png;." ^
  --add-data="%ROOT%osu_presence_tray.png;." ^
  --hidden-import=pystray._win32 ^
  --hidden-import=websocket ^
  --distpath "%ROOT%dist" ^
  --workpath "%ROOT%build\work" ^
  --specpath "%ROOT%build\spec" ^
  --log-level INFO ^
  "%ROOT%main.py"
if errorlevel 1 goto failed

if not exist "%ROOT%dist\osu!Lazer Presence.exe" (
    echo ERROR: PyInstaller finished, but the EXE was not found.
    goto failed
)

echo.
echo ============================================================
echo BUILD FINISHED SUCCESSFULLY!
echo EXE: "%ROOT%dist\osu!Lazer Presence.exe"
echo ============================================================
echo.
echo The app has no main window. Check the ^ arrow near the Windows clock.
echo.
pause
exit /b 0

:failed
echo.
echo ============================================================
echo BUILD FAILED. Read the error message above.
echo ============================================================
echo.
pause
exit /b 1
