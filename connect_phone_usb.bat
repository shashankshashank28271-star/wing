@echo off
setlocal
set "ADB="
for /f "delims=" %%A in ('where adb.exe 2^>nul') do if not defined ADB set "ADB=%%A"
if not defined ADB if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB (
    echo ADB not found; USB reverse tunnel will be checked again by WING at startup.
    exit /b 0
)

for /f "skip=1 tokens=1,2" %%A in ('"%ADB%" devices') do (
    if "%%B"=="device" (
        "%ADB%" -s %%A reverse tcp:8000 tcp:8000
    )
)
endlocal
