@echo off
rem check_video.bat -- FarsiCompress video diagnostic
rem Prints frame rates (r vs avg) and real frame count for 1 or 2 files.
rem Read the numbers with the guide at the end of the output.

setlocal
where ffprobe >nul 2>&1
if errorlevel 1 (
  echo [ERROR] ffprobe not found in PATH.
  echo Install ffmpeg and add its "bin" folder to PATH first.
  pause
  exit /b 1
)

if "%~1"=="" (
  echo Usage:
  echo   check_video.bat FILE1 [FILE2]
  echo Or drag one or two video files onto this .bat icon.
  echo TIP: run it on BOTH the original and the compressed file.
  pause
  exit /b 0
)

:loop
if "%~1"=="" goto verdict
echo ================================================
echo FILE: %~nx1
echo ---- frame rates ----
ffprobe -v error -select_streams v -show_entries stream=r_frame_rate,avg_frame_rate -of default=noprint_wrappers=1 "%~1"
echo ---- frame count (takes a few seconds) ----
ffprobe -v error -select_streams v -count_frames -show_entries stream=nb_read_frames -of default=noprint_wrappers=1 "%~1"
shift
goto loop

:verdict
echo ================================================
echo HOW TO READ the numbers above:
echo 1. r_frame_rate and avg_frame_rate:
echo    - equal values   (e.g. 60/1 and 60/1) = CFR, fixed frame rate
echo    - different values (e.g. 60/1 and 1123/19) = VFR, variable
echo 2. Compare nb_read_frames between your two files:
echo    - same count  = no frame was lost or added by encoding
echo    - different  = frame count changed, re-check the encode
echo RESULT for a perfect encode: both CFR (or both VFR alike)
echo AND equal frame counts - the encode is frame-exact.
echo If both files match but a comparison tool still shows
echo small scene shifts, it is a timestamp (PTS) alignment
echo artifact, NOT your video.
echo Typical cause: MKV output made from an MP4 with AAC
echo audio. The audio priming packet starts at a negative PTS
echo (e.g. -0.009s) and the MKV muxer shifts ALL timestamps
echo forward by that amount: video PTS of the MKV = MP4 PTS
echo plus the offset. Frame content is untouched.
echo In video-compare the HUD shows it: 8.933 (-0.009) vs
echo 8.942 (+0.009) means exactly this 9 ms offset.
echo FIX: run  video-compare -t 0.009 orig.mp4 enc.mkv
echo (positive -t shifts the RIGHT video's target position;
echo flip the sign if the two files are swapped).
echo Frame keys + and - move a FULL frame each, so they
echo cannot fix sub-frame offsets like this one
echo (Ctrl = 10 frames, Alt = 100 frames).
echo To permanently fix an existing MKV file, run:
echo   fix_pts.bat source.mp4 encoded.mkv
echo (it measures the offset itself and rewrites only the
echo video timestamps; audio and frames stay byte-identical).
echo Best prevention: encode straight to .mp4 output - the
echo MP4 container stores audio priming via its edit list,
echo so the video PTS grid stays identical to the source.
echo Note: percentages like (150%%) in ab-av1 logs are
echo PREDICTED SIZE ratios, not progress - normal when
echo testing low crf values.
pause
