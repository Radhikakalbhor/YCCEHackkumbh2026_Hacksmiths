@echo off
rem Windows task runner (replaces Makefile). Usage: run.bat <setup|run|train|eval|test|smoke|frontend|rag-fetch|rag-index>
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
