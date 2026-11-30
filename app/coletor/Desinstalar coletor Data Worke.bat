@echo off
rem Remove o coletor do relogio de ponto (Data Worke) deste computador.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%ProgramData%\DataWorke\Coletor\coletor.ps1" -Desinstalar
