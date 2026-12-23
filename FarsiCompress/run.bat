@echo off
rem ─────────────────────────────────────────────────────────────
rem  فارسی‌کمپرس — اجرا در ویندوز
rem  نیازمندی‌ها: Python 3.8+ (از python.org نصب شده و در PATH)
rem              ffmpeg در PATH (نسخهٔ BtbN یا gyan.dev، دارای svt-av1 و libvmaf)
rem  ab-av1.exe را کنار همین فایل بگذارید (از GitHub: alexheretic/ab-av1/releases)
rem ─────────────────────────────────────────────────────────────
cd /d "%~dp0"
where ffmpeg >nul 2>nul || (
  echo ffmpeg در PATH پیدا نشد — لطفاً ffmpeg را نصب و در PATH قرار دهید
  pause & exit /b 1
)
python farsicompress_gui.py
if errorlevel 1 pause
