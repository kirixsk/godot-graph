@echo off
rem Windows launcher (cmd and PowerShell). The check skips the Microsoft Store stub.
for %%P in (py python python3) do (
  %%P -c "import sys; sys.exit(sys.version_info < (3, 11, 5))" >nul 2>&1 && (set "GG_PY=%%P" & goto run)
)
echo godot-graph needs Python 3.11.5 or newer on PATH 1>&2
exit /b 1
:run
%GG_PY% "%~dp0gg.py" %*
exit /b %ERRORLEVEL%
