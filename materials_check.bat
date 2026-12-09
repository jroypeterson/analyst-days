@echo off
rem Due-check for the analyst-day-materials interactive job: exit 10 = an event was held and has no takeaways, 0 = nothing.
cd /d "%~dp0"
"%LOCALAPPDATA%\Programs\Python\Python314\python.exe" scripts\event_materials.py check >nul
exit /b %ERRORLEVEL%
