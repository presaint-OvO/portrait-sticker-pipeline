@echo off
setlocal
call "%~dp0sticker-pipeline\pipeline.cmd" %*
exit /b %errorlevel%
