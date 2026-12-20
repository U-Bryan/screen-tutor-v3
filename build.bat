@echo off
setlocal
taskkill /F /IM ScreenTutor.exe >nul 2>&1

.venv\Scripts\python.exe -m PyInstaller --onefile --windowed --name ScreenTutor --clean ^
  --add-data "assets;assets" ^
  --collect-all webview ^
  --hidden-import clr ^
  --hidden-import pystray._win32 ^
  --hidden-import sympy ^
  --exclude-module tkinter ^
  --exclude-module matplotlib ^
  --exclude-module scipy ^
  --exclude-module numpy ^
  main.py

echo.
echo Built dist\ScreenTutor.exe successfully.
endlocal
