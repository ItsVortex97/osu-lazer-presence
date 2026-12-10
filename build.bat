@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"

REM Build the normal tray app. No console window, no debug build.

echo.
echo Checking project files...
if not exist "%~dp0main.py" (
    echo ERROR: main.py was not found next to build.bat.
    goto failed
)
if not exist "%~dp0requirements.txt" (
    echo ERROR: requirements.txt was not found next to build.bat.
    goto failed
)
if not exist "%~dp0osu_presence.png" (
    echo ERROR: osu_presence.png was not found next to build.bat.
    echo Put the osu! logo PNG next to main.py and build.bat.
    goto failed
)
if not exist "%~dp0osu_presence_tray.png" (
    echo ERROR: osu_presence_tray.png was not found next to build.bat.
    echo Extract the complete project so the tray icon is included.
    goto failed
)

set "PYTHON_LAUNCHER=py"
where py >nul 2>nul
if errorlevel 1 (
    set "PYTHON_LAUNCHER=python"
    where python >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Python was not found.
        echo Install Python 3 and add it to PATH.
        goto failed
    )
)

echo.
echo Installing project requirements and PyInstaller...
%PYTHON_LAUNCHER% -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" pyinstaller
if errorlevel 1 goto failed

REM Recreate the ICO every time so the EXE always gets the right osu! icon.
echo.
echo Creating Windows icon from osu_presence.png...
%PYTHON_LAUNCHER% -c "from PIL import Image; Image.open(r'%~dp0osu_presence.png').convert('RGBA').save(r'%~dp0osu_presence.ico', format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
if errorlevel 1 goto failed

if exist "%~dp0build" rmdir /s /q "%~dp0build"
if exist "%~dp0dist" rmdir /s /q "%~dp0dist"
mkdir "%~dp0build\work"
if errorlevel 1 goto failed
mkdir "%~dp0build\spec"
if errorlevel 1 goto failed

echo.
echo Building osu!Lazer Presence.exe with the osu! icon...
%PYTHON_LAUNCHER% -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "osu!Lazer Presence" ^
  --icon="%~dp0osu_presence.ico" ^
  --add-data="%~dp0osu_presence.png;." ^
  --add-data="%~dp0osu_presence_tray.png;." ^
  --collect-all pystray ^
  --collect-all pypresence ^
  --collect-all websocket ^
  --hidden-import=pystray._win32 ^
  --hidden-import=websocket ^
  --distpath "%~dp0dist" ^
  --workpath "%~dp0build\work" ^
  --specpath "%~dp0build\spec" ^
  "%~dp0main.py"
if errorlevel 1 goto failed

if not exist "%~dp0dist\osu!Lazer Presence.exe" (
    echo ERROR: PyInstaller finished but the EXE was not found in dist.
    goto failed
)

echo.
echo Build finished successfully!
echo EXE: "%~dp0dist\osu!Lazer Presence.exe"
echo.
echo The app has no main window. Check the ^ arrow near the Windows clock for its tray icon.
echo.
pause
exit /b 0

:failed
echo.
echo Build failed. Read the error message above.
echo.
pause
exit /b 1
