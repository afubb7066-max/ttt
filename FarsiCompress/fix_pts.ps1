# fix_pts.ps1 - repair the video timestamp (PTS) offset that Matroska (MKV) muxing
# introduces when the source MP4 has AAC audio: the audio priming packet starts at
# a negative PTS, MKV cannot store negative timestamps, so ffmpeg shifts ALL streams
# forward. Video content is untouched, but the MKV's video PTS grid no longer matches
# the source MP4 (shown as 8.933 (-0.009) vs 8.942 (+0.009) in video-compare's HUD).
#
# This script measures the offset and rewrites the MKV shifting ONLY the video stream
# back onto the source grid. Audio packets are copied untouched, frame content is
# untouched (only timestamps change).
#
# Usage:
#   fix_pts.ps1 <source.mp4> <encoded.mkv> [output.mkv]

param(
  [Parameter(Mandatory = $true, Position = 0)][string]$Src,
  [Parameter(Mandatory = $true, Position = 1)][string]$Enc,
  [Parameter(Mandatory = $false, Position = 2)][string]$Out
)
$ErrorActionPreference = "Stop"
$Inv = [Globalization.CultureInfo]::InvariantCulture

foreach ($tool in @("ffprobe", "ffmpeg")) {
  $cmd = Get-Command $tool -ErrorAction SilentlyContinue
  if ($null -eq $cmd) {
    Write-Host "ERROR: '$tool' not found in PATH. Install ffmpeg (ffprobe ships with it)." -ForegroundColor Red
    exit 1
  }
}
foreach ($f in @($Src, $Enc)) {
  if (-not (Test-Path -LiteralPath $f)) {
    Write-Host "ERROR: file not found: $f" -ForegroundColor Red
    exit 1
  }
}

function First-VideoPts([string]$file) {
  $lines = & ffprobe -v error -select_streams v -show_entries 'packet=pts_time' -of 'csv=p=0' -read_intervals '%+#100' -- $file 2>$null
  $vals = @($lines | Where-Object { $_ -and $_ -ne 'N/A' } | ForEach-Object { [double]::Parse($_, $Inv) })
  if ($vals.Count -eq 0) { return $null }
  return ($vals | Measure-Object -Minimum).Minimum
}

$srcPts = First-VideoPts $Src
$encPts = First-VideoPts $Enc
if ($null -eq $srcPts -or $null -eq $encPts) {
  Write-Host "ERROR: could not read video timestamps from the inputs." -ForegroundColor Red
  exit 1
}

$offset = [math]::Round($encPts - $srcPts, 6)
Write-Host ("source  video first PTS : {0} s" -f $srcPts.ToString('0.######', $Inv))
Write-Host ("encoded video first PTS : {0} s" -f $encPts.ToString('0.######', $Inv))

if ([math]::Abs($offset) -lt 0.002) {
  Write-Host "Already aligned (offset below 2 ms). Nothing to do." -ForegroundColor Green
  exit 0
}
Write-Host ("measured offset         : {0} ms" -f [math]::Round($offset * 1000))

if (-not $Out) {
  $dir = Split-Path -Parent $Enc
  if ([string]::IsNullOrEmpty($dir)) { $dir = (Get-Location).Path }
  $name = [IO.Path]::GetFileNameWithoutExtension($Enc)
  $ext = [IO.Path]::GetExtension($Enc)
  if ([string]::IsNullOrEmpty($ext)) { $ext = '.mkv' }
  $Out = Join-Path $dir ($name + '_ptsfixed' + $ext)
}

# Shift ONLY the video stream (input 0) back by the offset; all other streams
# (audio/subtitles/data/attachments - input 1) are copied untouched. The '?'
# suffix makes each map optional, so audio-less or subtitle-less files work too.
$shiftArg = (-$offset).ToString('0.######', $Inv)
& ffmpeg -y -v error -itsoffset $shiftArg -i $Enc -i $Enc -map '0:v' -map '1:a?' -map '1:s?' -map '1:d?' -map '1:t?' -c copy -- $Out
if ($LASTEXITCODE -ne 0) {
  Write-Host "ERROR: ffmpeg failed." -ForegroundColor Red
  exit 1
}

$outPts = First-VideoPts $Out
if ($null -eq $outPts) {
  Write-Host "ERROR: could not read video timestamps from the output." -ForegroundColor Red
  exit 1
}
Write-Host ("fixed   video first PTS : {0} s" -f $outPts.ToString('0.######', $Inv))

if ([math]::Abs($outPts - $srcPts) -le 0.002) {
  Write-Host "OK - video timestamps now match the source again." -ForegroundColor Green
  Write-Host "Audio packets copied byte-identical; frame content untouched." -ForegroundColor Green
  Write-Host "Output: $Out"
  exit 0
} else {
  $resid = ($outPts - $srcPts).ToString('0.######', $Inv)
  Write-Host "WARNING: still off by $resid s" -ForegroundColor Yellow
  exit 1
}
