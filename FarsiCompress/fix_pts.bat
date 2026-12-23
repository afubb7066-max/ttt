@echo off
rem Fix the video PTS offset that MKV muxing introduces (AAC priming shift).
rem Usage (double-click-friendly):
rem   fix_pts.bat source.mp4 encoded.mkv [output.mkv]
if "%~2"=="" (
  echo Usage: fix_pts.bat source.mp4 encoded.mkv [output.mkv]
  echo.
  echo Measures the video PTS offset between your source MP4 and the encoded
  echo MKV and rewrites the MKV so the video timestamps match the source
  echo again. Audio packets are copied untouched. Frame content is not
  echo touched at all - only timestamps.
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0fix_pts.ps1" "%~1" "%~2" "%~3"
pause
