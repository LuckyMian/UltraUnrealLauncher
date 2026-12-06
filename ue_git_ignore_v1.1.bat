@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion

rem ================================================================
rem  ue_git_ignore_v1.1.bat - UE ?? Git ?????????
rem
rem  ???
rem    ue_git_ignore_v1.1.bat
rem    ue_git_ignore_v1.1.bat /path "D:\Repo" /ignore
rem    ue_git_ignore_v1.1.bat /path "D:\Repo" /fix
rem    /ignore ??? .gitignore?????????
rem    /fix    ?? .gitignore??? git rm --cached ??????
rem ================================================================

set "REPO=%CD%"
set "MODE=ask"
set "HELP=0"

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="/?" set "HELP=1"&shift&goto parse_args
if /I "%~1"=="/help" set "HELP=1"&shift&goto parse_args
if /I "%~1"=="/ignore" set "MODE=ignore"&shift&goto parse_args
if /I "%~1"=="/fix" set "MODE=fix"&shift&goto parse_args
if /I "%~1"=="/path" (
    if "%~2"=="" (
        echo /path ??????????
        exit /b 2
    )
    set "REPO=%~2"
    shift
    shift
    goto parse_args
)
echo ?????%~1
set "HELP=1"
shift
goto parse_args

:args_done
if "%HELP%"=="1" (
    echo.
    echo ???
    echo   %~nx0 [/path "D:\Repo"] [/ignore^|/fix]
    echo.
    echo   /ignore  ?????? .gitignore??????????
    echo   /fix     ?? .gitignore???????????????????????
    echo   ???   ??????????????
    exit /b 0
)

if not exist "%REPO%\NUL" (
    echo ????????%REPO%
    exit /b 2
)
if not exist "%REPO%\.git" (
    echo ??? Git ???%REPO%
    exit /b 2
)

if /I "%MODE%"=="ask" (
    echo ?????%REPO%
    choice /c FI /n /m "?????F=?????(/fix)?I=?????(/ignore)?"
    if errorlevel 2 set "MODE=ignore"
    if errorlevel 1 if not errorlevel 2 set "MODE=fix"
)

call :write_rules
if errorlevel 1 exit /b 1
if /I "%MODE%"=="fix" call :remove_tracked_targets

echo.
echo Git UE ????????%REPO%\.gitignore
if /I "%MODE%"=="fix" echo ?????????????????????
exit /b 0

:write_rules
set "GITIGNORE=%REPO%\.gitignore"
set "TEMP_IGNORE=%REPO%\.gitignore.ue_git_ignore.tmp"
set "IN_BLOCK=0"
if exist "%TEMP_IGNORE%" del /q /f "%TEMP_IGNORE%" >nul 2>&1
if exist "%GITIGNORE%" (
    for /f "usebackq delims=" %%L in ("%GITIGNORE%") do (
        set "LINE=%%L"
        if "!LINE!"=="# >>> UE_GIT_IGNORE_START >>>" (
            set "IN_BLOCK=1"
        ) else if "!LINE!"=="# <<< UE_GIT_IGNORE_END <<<" (
            set "IN_BLOCK=0"
        ) else if "!IN_BLOCK!"=="0" (
            >>"%TEMP_IGNORE%" echo(!LINE!
        )
    )
)
>>"%TEMP_IGNORE%" echo(
>>"%TEMP_IGNORE%" echo(# >>> UE_GIT_IGNORE_START ^>>^>
>>"%TEMP_IGNORE%" echo(Binaries/
>>"%TEMP_IGNORE%" echo(DerivedDataCache/
>>"%TEMP_IGNORE%" echo(Intermediate/
>>"%TEMP_IGNORE%" echo(Saved/
>>"%TEMP_IGNORE%" echo(.vs/
>>"%TEMP_IGNORE%" echo(.vsconfig
>>"%TEMP_IGNORE%" echo(*.sln
>>"%TEMP_IGNORE%" echo(/Windows/
>>"%TEMP_IGNORE%" echo(/Release/*
>>"%TEMP_IGNORE%" echo(!/Release/PakManifest.json
>>"%TEMP_IGNORE%" echo(/release/*
>>"%TEMP_IGNORE%" echo(!/release/PakManifest.json
>>"%TEMP_IGNORE%" echo(
>>"%TEMP_IGNORE%" echo(# UE Git ?????????? DLL
>>"%TEMP_IGNORE%" echo(!/Plugins/
>>"%TEMP_IGNORE%" echo(!/Plugins/UnrealPackTimeVerification/
>>"%TEMP_IGNORE%" echo(!/Plugins/UnrealPackTimeVerification/Binaries/
>>"%TEMP_IGNORE%" echo(!/Plugins/UnrealPackTimeVerification/Binaries/ThirdParty/
>>"%TEMP_IGNORE%" echo(!/Plugins/UnrealPackTimeVerification/Binaries/ThirdParty/Win64/
>>"%TEMP_IGNORE%" echo(!/Plugins/UnrealPackTimeVerification/Binaries/ThirdParty/Win64/TimeVerificationCrypto.dll
>>"%TEMP_IGNORE%" echo(# <<< UE_GIT_IGNORE_END ^<^<^<
move /y "%TEMP_IGNORE%" "%GITIGNORE%" >nul
if errorlevel 1 (
    echo ?? .gitignore ???
    exit /b 1
)
exit /b 0

:remove_tracked_targets
pushd "%REPO%" >nul
for %%P in (".vsconfig" "*.sln" "Binaries" "DerivedDataCache" "Intermediate" "Saved" ".vs") do git rm -r --cached --ignore-unmatch -- "%%~P" >nul 2>&1
for %%P in (":(glob)**/Binaries/**" ":(glob)**/DerivedDataCache/**" ":(glob)**/Intermediate/**" ":(glob)**/Saved/**" ":(glob)**/.vs/**" ":(top)Windows/**" ":(top)Release/**" ":(top)release/**") do git rm -r --cached --ignore-unmatch -- "%%~P" >nul 2>&1
git add -f -- "Plugins/UnrealPackTimeVerification/Binaries/ThirdParty/Win64/TimeVerificationCrypto.dll" >nul 2>&1
if exist "%REPO%\Release\PakManifest.json" git add -f -- "Release/PakManifest.json" >nul 2>&1
popd >nul
exit /b 0
