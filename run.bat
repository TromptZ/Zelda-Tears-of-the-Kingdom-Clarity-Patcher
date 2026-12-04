@echo off
rem TotK Clarity Patcher - opens the window without a console.
rem The Python runtime lives next to this file (python\pythonw.exe) once
rem package.ps1 has been run; until then the system Python is tried.
setlocal
set "HERE=%~dp0"
set "APP=%HERE%src\clarity_patcher.py"
set "PYW=%HERE%python\pythonw.exe"

if exist "%PYW%" goto portable
where pythonw.exe >nul 2>&1
if errorlevel 1 goto nopython
start "" pythonw.exe "%APP%" %*
goto :eof

:portable
start "" "%PYW%" "%APP%" %*
goto :eof

:nopython
echo O Python portatil nao esta aqui. Rode o package.ps1 primeiro.
echo The portable Python is not here. Run package.ps1 first.
pause
