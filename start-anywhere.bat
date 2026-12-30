@echo off
cd /d "%~dp0"
title PhonePC Remote (Anywhere Tunnel Mode)
echo ===================================================
echo     PhonePC Remote - Anywhere Tunnel Server
echo ===================================================
echo.
call start.bat --cli --tunnel
