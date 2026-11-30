@echo off
rem Instala o coletor do relogio de ponto (Data Worke). Pede permissao de administrador.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0coletor.ps1" -Instalar -Pasta "%~dp0."
