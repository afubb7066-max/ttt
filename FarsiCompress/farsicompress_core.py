#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
farsicompress_core.py — هستهٔ FarsiCompress (بدون GUI)
فشرده‌سازی ویدیو با ab-av1 (موتور SVT-AV1 + VMAF) + پروفایل‌های محتوایی فارسی.

پروفایل‌ها:
  classroom : دورهٔ ضبط‌شده در کلاس حضوری — متن تخته مهم
  course     : دورهٔ آموزشی (اسلاید/اسکرین‌کست) — متن مهم
  anime      : انیمه/انیمیشن
  film       : فیلم و سریال
  auto       : خودکار (میانگین امن + تشخیص موشن)

هر پروفایل: min-vmaf هدف، پرستیج SVT، و svt-args (enable-tf، tune، film-grain، …)
موتور ab-av1 همان پایه‌ای است که کاربر قبلاً با آن به ۱۹٪ حجم رسیده
(بدون پارامترهای متنی؛ اینجا enable-tf=0 برای مهار محو شدن جزئیات/متن اضافه شده).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

# ---------------- پروفایل‌های محتوا ----------------

PROFILES: dict[str, dict] = {
    "classroom": {
        "label": "کلاس حضوری (متن تخته)",
        "min_vmaf": 96, "min_xpsnr": 40,
        "preset": 6,
        "svt_args": ["enable-tf=0", "tune=0"],
        "samples": 6,
        "audio": "copy",
        "desc": "بیشترین حساسیت به متن؛ فیلتر زمانی خاموش، کیفیت هدف بالا",
    },
    "course": {
        "label": "دورهٔ آموزشی (اسلاید/اسکرین‌کاست)",
        # VMAF روی کل فریم میانگین می‌گیرد و متنِ ریزِ اسلاید را کم‌وزن
        # می‌دهد؛ برای همین هدف این پروفایل بالاتر از بقیه است
        "min_vmaf": 96, "min_xpsnr": 39,
        "preset": 6,
        "svt_args": ["enable-tf=0", "tune=0"],
        "samples": 5,
        "audio": "copy",
        "desc": "محتوای ثابت با متن؛ حفظ خوانایی متن اولویت است",
    },
    "anime": {
        "label": "انیمه دوبعدی (گِرین‌دار)",
        "min_vmaf": 93, "min_xpsnr": 36,
        "preset": 6,
        "svt_args": ["tune=0", "film-grain=8"],
        "ac_bias": 4,
        "audio": "copy",
        "desc": "انیمهٔ دستی‌کشیده با گِرین؛ سنتز گِرین جلوی نوارگذاری را می‌گیرد",
    },
    "anime3d": {
        "label": "انیمه سه‌بعدی / انیمیشن سه‌بعدی",
        # VMAF روی CG صاف خوش‌بینانه نمره می‌دهد؛ هدف بالاتر از انیمهٔ
        # دوبعدی لازم است (سطح «متوسط» → ۹۶، «غیرقابل‌جایگزین» → سقف ۹۸)
        "min_vmaf": 96, "min_xpsnr": 38,
        "preset": 6,
        "svt_args": ["enable-tf=0", "tune=0", "enable-variance-boost=1"],
        "ac_bias": 4,
        "samples": 5,
        "audio": "copy",
        "desc": "سطح‌های صافِ رندر CG؛ بدون گِرین، واریانس‌بوست برای گرادیان‌ها",
    },
    "film": {
        "label": "فیلم / سریال",
        "min_vmaf": 93, "min_xpsnr": 36,
        "preset": 6,
        "svt_args": ["tune=0", "enable-variance-boost=1"],
        "ac_bias": 4,
        "audio": "copy",
        "desc": "نوسان تیره/روشن زیاد؛ واریانس‌بوست برای سایه‌ها",
    },
    "auto": {
        "label": "خودکار (میانگین امن)",
        "min_vmaf": 95, "min_xpsnr": 38,
        "preset": 6,
        "svt_args": ["enable-tf=0", "tune=0"],
        "samples": 5,
        "audio": "copy",
        "desc": "بدون تشخیص محتوا؛ تنظیمات امن برای هر دو سناریوی متنی و عادی",
    },
}

VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts", ".mpg",
             ".mpeg", ".flv", ".wmv", ".3gp", ".m2ts", ".mts", ".vob"}

# سطوح «سختی دانلود مجدد» — بُعدی مستقل از دستهٔ محتوا؛ هم‌زمان «شدتِ
# پردازش» را هم تعیین می‌کند: هرچه جایگزینی سخت‌تر، پریست دقیق‌تر (عدد
# کمتر)، نمونه‌های بیشتر و طولانی‌تر و هدف کیفیت بالاتر؛ هرچه راحت‌تر،
# سریع‌ترین تنظیم برای پردازش انبوه. preset_add روی پریستِ پروفایل
# اضافه می‌شود؛ samples=None و sample_duration=None یعنی مقدار پروفایل
# (رفتار کاملِ قدیمی). این تنظیم «روی» پروفایل اعمال می‌شود (حتی وقتی
# VMAF دستی داده شده).
REDOWNLOAD_LEVELS: dict[str, dict] = {
    "easy":   {"label": "راحت (سریع‌ترین — قابل دانلود مجدد)",
               "vmaf_adj": -2.0, "max_pct": 80,
               "preset_add": 2, "samples": 3, "sample_duration": "10s"},
    "medium": {"label": "متوسط",
               "vmaf_adj": 0.0, "max_pct": 80,
               "preset_add": 1, "samples": 4, "sample_duration": "15s"},
    "hard":   {"label": "سخت",
               "vmaf_adj": 1.5, "max_pct": 90,
               "preset_add": 0, "samples": 5, "sample_duration": None},
    "unique": {"label": "غیرقابل‌جایگزین",
               "vmaf_adj": 3.0, "max_pct": 95,
               "preset_add": -1, "samples": 6, "sample_duration": "25s"},
}

# اولویت انکودر: معاملهٔ زمان و حجم. فقط پریست مؤثر را جابه‌جا می‌کند —
# «سختی دانلود مجدد» معیار کیفیت را سخت‌گیرانه‌تر می‌کند (هدف بالاتر،
# سنجش دقیق‌تر)، «اولویت» تعیین می‌کند برای رسیدن به همان کیفیت چقدر
# وقت بگذاریم (پریست پایین‌تر = انکودر هوشمندتر = فایل کوچک‌تر).
PRIORITY_LEVELS: dict[str, dict] = {
    "speed":    {"label": "سرعت بیشتر (زمان کمتر، حجم بیشتر)",
                 "preset_add": 1},
    "balanced": {"label": "متعادل",
                 "preset_add": 0},
    "size":     {"label": "حجم کمتر (زمان بیشتر، حجم کمتر)",
                 "preset_add": -1},
    "size_max": {"label": "حداکثر فشرده‌سازی (کندترین، کوچک‌ترین)",
                 "preset_add": -2},
}

# پسوندهایی که کانتینرشان کدک AV1 را می‌پذیرد؛ برای بقیه (avi، ts،
# flv، wmv، mpg، …) خروجی به MP4/MKV برمی‌گردد چون AV1 در آن‌ها جا نمی‌شود
AV1_EXT_OK = (".mp4", ".mkv", ".webm", ".mov", ".m4v")

# کدک‌های صدایی که در MP4 به‌درستی نگه داشته می‌شوند
MP4_AUDIO_OK = {"aac", "mp3", "ac3", "eac3", "alac"}
# MOV همان خانواده است + FLAC (PCM هم پذیرفته می‌شود — با پیشوند pcm_)
MOV_AUDIO_OK = MP4_AUDIO_OK | {"flac"}
# WEBM فقط Opus/Vorbis و ویدیوی VP8/VP9/AV1 می‌پذیرد
WEBM_AUDIO_OK = {"opus", "vorbis"}
WEBM_VIDEO_OK = {"av1", "vp9", "vp8"}


def output_container(source: Path, acodec: str = "copy",
                     log_cb: Optional[Callable[[str], None]] = None) -> str:
    """انتخاب پسوند کانتینر خروجی: «هم‌پسوند با مبدأ» تا جای ممکن.

    قاعدهٔ اصلی: پسوند مبدأ حفظ می‌شود (X.mp4 → X.av1.mp4،
    X.mkv → X.av1.mkv، X.webm → X.av1.webm و …) تا در آرشیو و
    پخش‌کنندهٔ کاربر هیچ تفاوتی حس نشود. دو شرط برای امن‌بودن:
      ۱) کانتینر مبدأ اصلاً AV1 را بپذیرد (mp4/mkv/webm/mov/m4v)؛
      ۲) محتوای مبدأ در همان کانتینر جا شود (زیرنویس، پیوست، کدک صدا).

    وگرنه برگشت امن: MP4 برای محتوای سازگار، MKV برای زیرنویس/پیوست/
    صدای ناسازگار. دلیل هر برگشتی در گزارش چاپ می‌شود.
    """
    log = log_cb or (lambda s: None)
    j = ffprobe_json(source) or {}
    streams = j.get("streams", [])
    # کدک صدای «مؤثر»: انتخاب کاربر (libopus) یا کدک مبدأ در حالت copy
    if acodec == "libopus":
        eff_audio = "opus"
    else:
        eff_audio = next((s.get("codec_name", "") for s in streams
                          if s.get("codec_type") == "audio"), "")
    subs = [s.get("codec_name", "") for s in streams
            if s.get("codec_type") == "subtitle"]
    has_attach = any(s.get("codec_type") == "attachment"
                     or s.get("codec_name") in ("ttf", "otf")
                     for s in streams)

    def _fits(ext: str) -> bool:
        """آیا محتوای مؤثر مبدأ در کانتینر «ext» جا می‌شود؟"""
        if has_attach:
            return False
        if ext in (".mp4", ".m4v"):
            return ((not subs or all(x == "mov_text" for x in subs))
                    and (not eff_audio or eff_audio in MP4_AUDIO_OK))
        if ext == ".mov":
            return ((not subs or all(x == "mov_text" for x in subs))
                    and (not eff_audio or eff_audio in MOV_AUDIO_OK
                         or eff_audio.startswith("pcm_")))
        if ext == ".webm":
            return ((not subs or all(x == "webvtt" for x in subs))
                    and (not eff_audio or eff_audio in WEBM_AUDIO_OK)
                    and all(s.get("codec_name", "") in WEBM_VIDEO_OK
                            for s in streams
                            if s.get("codec_type") == "video"))
        return True                      # mkv همه‌چیز را می‌پذیرد

    src_ext = source.suffix.lower()
    if src_ext in AV1_EXT_OK and _fits(src_ext):
        return src_ext

    # برگشت امن با توضیح شفاف در گزارش
    if has_attach:
        log("ℹ پیوست/فونت در مبدأ هست → خروجی MKV می‌شود.")
        return ".mkv"
    bad_sub = next((x for x in subs if x != "mov_text"), None)
    if bad_sub:
        log(f"ℹ زیرنویس {bad_sub} در مبدأ هست → خروجی MKV می‌شود "
            "(MP4 فقط زیرنویس متنی mov_text را نگه می‌دارد).")
        return ".mkv"
    if eff_audio and eff_audio not in MP4_AUDIO_OK:
        log(f"ℹ کدک صدای {eff_audio} در MP4 نگه‌داشتنی نیست → "
            "خروجی MKV می‌شود.")
        return ".mkv"
    if src_ext not in AV1_EXT_OK and src_ext in VIDEO_EXT:
        log(f"ℹ کانتینر {src_ext} کدک AV1 را نمی‌پذیرد → خروجی MP4 "
            "می‌شود (سازگارترین گزینه).")
    elif src_ext in AV1_EXT_OK:
        log(f"ℹ محتوای مبدأ در کانتینرِ هم‌پسوند ({src_ext}) جا نمی‌شود "
            "→ خروجی MP4 می‌شود.")
    return ".mp4"



def vmaf_available() -> bool:
    """تشخیص وجود فیلتر libvmaf در ffmpeg (برای انتخاب VMAF یا XPSNR)."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                             capture_output=True, text=True, timeout=30)
        return "libvmaf" in out.stdout
    except Exception:
        return False


_SVT_PROBE_CACHE: dict = {}


def svt_param_supported(param: str) -> bool:
    """آیا libsvtav1 این پارامتر svtav1-params را می‌شناسد؟ (کش می‌شود)

    یک انکود میکروی ۳-فریمی با همان سازوکار واقعیِ ab-av1 یعنی
    «-svtav1-params key=val» می‌زند. نکته: پارسر SVT پارامتر ناشناخته را
    بی‌سروصدا نادیده می‌گیرد (کد خروج صفر می‌ماند)؛ تنها نشانهٔ قابل
    اتکا هشدار «Error parsing option …» است که ffmpeg در سطح warning
    چاپ می‌کند — پس stderr با همان سطح بررسی می‌شود. نبودنِ هشدار یعنی
    پارامتر واقعاً اعمال شده (مثلاً ac-bias که فقط SVT-AV1 ≥ 4 دارد).
    """
    if param in _SVT_PROBE_CACHE:
        return _SVT_PROBE_CACHE[param]
    try:
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-v", "warning",
             "-f", "lavfi", "-i", "color=c=gray:s=128x128:r=12:d=0.3",
             "-frames:v", "3", "-c:v", "libsvtav1", "-preset", "10",
             "-svtav1-params", param, "-f", "null", "-"],
            capture_output=True, text=True, timeout=60)
        ok = (p.returncode == 0
              and "Error parsing option" not in p.stderr)
    except Exception:
        ok = False
    _SVT_PROBE_CACHE[param] = ok
    return ok

LOG_RE = re.compile(
    r"crf\s+(?P<crf>[\d.]+).*?sample-mean-vmaf\s+(?P<vmaf>[\d.]+)|"
    r"VMAF\s+(?P<vmaf2>[\d.]+)\s*,?\s*size\s+(?P<sizepct>[\d.]+)%|"
    r"Encoded\s+(?P<size>[\d.]+)\s*(?P<unit>[KMG]i?B?)\s*\((?P<sizepct2>[\d.]+)%\)",
    re.IGNORECASE,
)

# خطوط درصد پیشرفت ffmpeg/ab-av1: "... 36%, 27 fps, eta 29 seconds"
# درصد در هر جای خط؛ eta جداگانه (خطوط بدون eta هم درصد دارند)
PROG_RE = re.compile(r"(?<![\d.])(?P<pct>\d{1,3})(?:\.\d+)?%", re.IGNORECASE)
ETA_RE = re.compile(r"eta\s+(?P<eta>\d+)\s*(?P<etaunit>second|minute|hour)s?", re.IGNORECASE)
# شمارهٔ نمونهٔ در حال انکود: "encoding sample 2/5 crf 18"
SAMPLE_RE = re.compile(r"encoding sample\s+(?P<cur>\d+)/(?P<tot>\d+)\s+crf\s+(?P<crf>[\d.]+)", re.IGNORECASE)
# فازها: sample-encode در جست‌وجوی crf است یا انکود نهایی در جریان است
PHASE_RE = re.compile(r"(sample_encode|command::encode|command::encode\]|vmaf)", re.IGNORECASE)


def parse_line_phase(line: str) -> dict:
    """تفکیک فاز و درصد پیشرفت از یک خط لاگ ab-av1.

    خروجی: dict با کلیدهای اختیاری:
      pct: درصد فاز جاری (0-100)
      eta: ثانیهٔ باقی‌ماندهٔ تقریبی فاز جاری
      sample_cur/sample_tot/crf: در جست‌وجوی CRF
      phase: 'search' | 'final' | 'vmaf'
    """
    d: dict = {}
    # درصدِ پیشرفت فقط از خطوط واقعی پیشرفت («… %, N fps, eta …»)؛
    # درصدهای داخل خطوط نتیجه، نسبتِ «حجم پیش‌بینی‌شده» هستند (مثل «(3%)»)
    # و پیشرفت نیستند — با این تفکیک، نوار پیشرفت فاز جست‌وجوی CRF
    # دیگر عدد حجم را به‌عنوان درصد نشان نمی‌دهد.
    m = PROG_RE.search(line)
    if m and ("fps" in line.lower() or "eta" in line.lower()):
        d["pct"] = float(m.group("pct"))
        e = ETA_RE.search(line)
        if e:
            eta = float(e.group("eta"))
            unit = (e.group("etaunit") or "").lower()
            if unit.startswith("minute"):
                eta *= 60
            elif unit.startswith("hour"):
                eta *= 3600
            d["eta"] = eta
    s = SAMPLE_RE.search(line)
    if s:
        d["sample_cur"] = int(s.group("cur"))
        d["sample_tot"] = int(s.group("tot"))
        d["crf"] = float(s.group("crf"))
        d["phase"] = "search"
    if "command::encode]" in line and "%" in line:
        d.setdefault("phase", "final")
    if "ab_av1::vmaf" in line and "%" in line:
        d.setdefault("phase", "vmaf")
    return d


_IS_WINDOWS = os.name == "nt"
# روی ویندوز فقط ab-av1.exe معتبر است؛ فایل بدون پسوندِ «ab-av1»
# باینری لینوکس است و اجرای آن خطای WinError 193 می‌دهد.
_LOCAL_NAMES = ("ab-av1.exe",) if _IS_WINDOWS else ("ab-av1", "ab-av1.exe")


def find_ab_av1() -> str:
    """پیدا کردن باینری ab-av1: کنار اسکریپت، PATH، یا AB_AV1_PATH.

    ترتیب جست‌وجو:
      ۱. متغیر محیطی AB_AV1_PATH (مسیر کامل)
      ۲. باینری کنار همین اسکریپت (ab-av1.exe در ویندوز / ab-av1 در لینوکس)
      ۳. جست‌وجو در PATH
    """
    env = os.environ.get("AB_AV1_PATH")
    if env and Path(env).is_file():
        return env

    here = Path(__file__).resolve().parent
    for name in _LOCAL_NAMES:
        local = here / name
        if local.is_file() and local.stat().st_size > 0:
            # بررسی سادهٔ امضای فایل: PE روی ویندوز، ELF روی لینوکس
            try:
                magic = local.open("rb").read(2)
                want = b"MZ" if _IS_WINDOWS else b"\x7f\x45"
                if magic == want:
                    return str(local)
            except OSError:
                pass

    for cand in _LOCAL_NAMES:
        p = shutil.which(cand)
        if p:
            return p

    raise FileNotFoundError(
        f"ab-av1 برای این سیستم پیدا نشد ({'ویندوز: ab-av1.exe' if _IS_WINDOWS else 'لینوکس: ab-av1'}). "
        "باینری درست را کنار این اسکریپت بگذارید، در PATH قرار دهید، "
        "یا متغیر AB_AV1_PATH را به مسیر کامل آن تنظیم کنید. "
        "دانلود از: https://github.com/alexheretic/ab-av1/releases"
    )


def ffprobe_json(path: Path) -> Optional[dict]:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=120,
        )
        if out.returncode == 0 and out.stdout.strip():
            return json.loads(out.stdout)
    except Exception:
        pass
    return None


def video_info(path: Path) -> dict:
    """جمع‌آوری اطلاعات فایل (اندازه، مدت، کدک، ابعاد، فریم‌ریت، بیت‌ریت)."""
    j = ffprobe_json(path) or {}
    fmt = j.get("format", {})
    vstream = next((s for s in j.get("streams", [])
                    if s.get("codec_type") == "video"), None)
    dur = float(fmt.get("duration") or (vstream or {}).get("duration") or 0)
    return {
        "path": str(path),
        "size": path.stat().st_size,
        "duration": dur,
        "vcodec": (vstream or {}).get("codec_name", "?"),
        "width": int((vstream or {}).get("width", 0) or 0),
        "height": int((vstream or {}).get("height", 0) or 0),
        "fps": _fps(vstream),
        "bitrate": int(float(fmt.get("bit_rate", 0) or 0)),
    }


def _fps(vstream: Optional[dict]) -> float:
    if not vstream:
        return 0.0
    for expr in (vstream.get("avg_frame_rate"), vstream.get("r_frame_rate")):
        if expr and "/" in expr:
            try:
                num, den = expr.split("/")
                if int(den):
                    return round(int(num) / int(den), 3)
            except Exception:
                pass
    return 0.0


def is_vfr(path: Path, vstream: Optional[dict] = None) -> bool:
    """تشخیص فریم‌ریت متغیر (VFR): r_frame_rate ≠ avg_frame_rate.

    چنین منابعی پس از انکود با SVT-AV1 ممکن است جابه‌جایی ظاهری در
    مقایسهٔ کنار‌به‌کنار (video-compare) نشان دهند چون تایم‌استمپ‌ها
    بازتولید می‌شوند؛ هشدار به کاربر لازم است.
    """
    if vstream is None:
        j = ffprobe_json(path) or {}
        vstream = next((s for s in j.get("streams", [])
                        if s.get("codec_type") == "video"), None)
    if not vstream:
        return False
    r, avg = vstream.get("r_frame_rate"), vstream.get("avg_frame_rate")
    try:
        rn, rd = map(int, r.split("/"))
        an, ad = map(int, avg.split("/"))
        if rd == 0 or ad == 0:
            return False
        # نسبت‌های مخالف (مثل 7200/239 در برابر 30/1) نشانهٔ VFR است
        return abs(rn / rd - an / ad) > 0.05
    except Exception:
        return False


def count_frames(path: Path) -> int:
    """تعداد واقعی فریم‌های ویدیو (برای پس‌بررسی سلامت)."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v",
             "-count_frames", "-show_entries", "stream=nb_read_frames",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=600)
        return int(out.stdout.strip() or 0)
    except Exception:
        return 0


def _parse_pts(lines: list) -> list:
    """تبدیل خطوط csv پکت به لیست float (مقادیر N/A رد می‌شوند)."""
    vals = []
    for line in lines:
        for tok in line.split(","):
            tok = tok.strip()
            if tok and tok != "N/A":
                vals.append(float(tok))
    return vals


def _probe_video_pts(path: Path, head: int = 100,
                     tail_from: Optional[float] = None) -> list:
    """PTSهای ویدیو مرتب‌شده (ثانیه): «head» پکت اول فایل، و اگر
    «tail_from» داده شود همهٔ پکت‌های از آن ثانیه تا انتهای فایل.

    پنجرهٔ ابتدایی ۱۰۰ پکتی خوانده می‌شود تا ۵۰ فریمِ نمایشِ اول کامل
    به دست آید (ترتیب دیکودِ B-frame پکت‌ها را جابه‌جا می‌کند)؛ مرتب‌سازی
    + جفت‌کردن اندیس‌به‌اندیس مستقل از تفاوت GOP مبدأ/خروجی است.
    پنجرهٔ انتهایی «تا EOF» خوانده می‌شود تا آخرین فریمِ واقعی گرفته شود
    (seek به نقطهٔ ثانیه‌ای به کی‌فریمِ قبل از آن نقطه می‌پرد و بین دو
    فایل ناهم‌تراز می‌شود) — برای کشف دریفت تایم‌استمپ در طول فایل
    (بازمهر VFR→CFR).
    بعضی بیلدهای ffprobe پنجرهٔ سادهٔ «شروع تا EOF» را خالی برمی‌گردانند؛
    برای همین پنجرهٔ انتهایی با سه استراتژی خوانده می‌شود: فرم صریحِ
    «شروع+مدت»، فرم ساده، و در آخر خواندن کل فایل.
    """
    def _pts(intervals: Optional[str]) -> list:
        cmd = ["ffprobe", "-v", "error", "-select_streams", "v",
               "-show_entries", "packet=pts_time", "-of", "csv=p=0"]
        if intervals:
            cmd += ["-read_intervals", intervals]
        cmd.append(str(path))
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=180)
        if out.returncode != 0:
            raise RuntimeError((out.stderr or "ffprobe error").strip()[:200])
        return [ln for ln in out.stdout.splitlines() if ln.strip()]

    head_vals = sorted(_parse_pts(_pts(f"%+#{head}")))
    tail_vals = []
    if tail_from is not None and tail_from > 1:
        tail_lines: list = []
        for spec in (f"{tail_from:.3f}%+60", f"{tail_from:.3f}", None):
            try:
                tail_lines = _pts(spec)
            except Exception:
                tail_lines = []
            if tail_lines:
                break
        if tail_lines:
            # مقادیر تکراری/هم‌پوشان با پنجرهٔ اول (برگشت seek به کی‌فریمِ
            # قبل) جفت‌سازی اندیس‌به‌اندیس را خراب می‌کنند؛ فقط مقادیر
            # «بعد از» پنجرهٔ اول نگه داشته می‌شوند
            tail_vals = _parse_pts(tail_lines)
            cut = head_vals[-1] if head_vals else float("-inf")
            tail_vals = sorted(v for v in tail_vals if v > cut + 1e-9)
    return head_vals + tail_vals


def _pts_offset_stats(src: list, enc: list) -> tuple:
    """میانه و پراکندگی اختلاف PTS جفت‌شدهٔ مبدأ/خروجی (ثانیه)."""
    diffs = sorted(e - s for s, e in zip(src, enc))
    if not diffs:
        return 0.0, 0.0
    return diffs[len(diffs) // 2], diffs[-1] - diffs[0]


def fix_video_pts(source: Path, output: Path,
                  log_cb: Optional[Callable[[str], None]] = None) -> bool:
    """تراز کردن گرید PTS ویدیوی خروجی با مبدأ (برای همهٔ کانتینرها).

    muxer ماتروسکا (mkv/webm) اگر اولین پکت صدا PTS منفی داشته باشد
    (priming AAC)، همهٔ تایم‌استمپ‌ها را به جلو می‌برد؛ فریم‌ها
    دست‌نخورده می‌مانند ولی گرید ویدیو نسبت به مبدأ شیفت می‌خورد و
    ابزارهای مقایسهٔ PTS-محور (مثل video-compare) جابه‌جایی صحنه
    نشان می‌دهند.

    آفست = میانهٔ (PTS خروجی − PTS مبدأ) روی ۵۰ فریم اول؛ میانه در برابر
    کوانتیزاسیون میلی‌ثانیه‌ای MKV و ترتیب متفاوت پکت‌ها مقاوم است.
    یک پنجرهٔ ۵۰-فریمی هم از انتهای هر فایل خوانده می‌شود تا دریفتِ
    تایم‌استمپ در طول ویدیو کشف شود (SVT-AV1 فقط CFR می‌سازد؛ روی مبدأ
    VFR تایم‌استمپ‌ها به گرید یکنواخت بازمهر می‌خورند و شیفت ثابت
    نمی‌تواند کامل تراز کند — در آن صورت هشدار داده می‌شود).
    همهٔ مسیرها (حتی «لا-op») لاگ می‌شوند تا در گزارش دیده شوند.
    """
    log = log_cb or (lambda s: None)
    try:
        try:
            def _dur(j):
                try:
                    return float((j or {}).get("format", {})
                                 .get("duration") or 0)
                except (TypeError, ValueError):
                    return 0.0
            ds = _dur(ffprobe_json(source))
            de = _dur(ffprobe_json(output))
            if ds <= 0 or de <= 0:
                log("⚠ مدت مبدأ/خروجی از ffprobe خوانده نشد؛ پنجرهٔ "
                    "انتهایی نادیده گرفته شد (فقط ۵۰ فریم اول بررسی شد).")
            # پنجرهٔ ۶ ثانیه‌ای: در ۲۵/۳۰fps دست‌کم ~۱۵۰ پکت می‌دهد؛
            # پنجرهٔ کوتاه‌تر زیرِ آستانهٔ ۱۰۰ پکت می‌افتد و بررسی
            # دریفت انتهای فایل اجرا نمی‌شود («؟» در گزارش)
            tail_s = ds - 6.0
            tail_e = de - 6.0
            src = _probe_video_pts(
                source, tail_from=tail_s if tail_s > 1 else None)
            enc = _probe_video_pts(
                output, tail_from=tail_e if tail_e > 1 else None)
        except FileNotFoundError:
            log("❌ ffprobe در PATH نیست؛ پس‌بررسی‌ها و اصلاح PTS غیرفعال "
                "شد. بستهٔ کامل ffmpeg (شامل ffprobe.exe) نصب کنید.")
            return False
        except Exception as e:
            log(f"⚠ خواندن PTS ممکن نشد ({e})؛ اصلاح PTS انجام نشد.")
            return False
        if not src or not enc:
            log("⚠ جریان ویدیوی مبدأ یا خروجی قابل خواندن نبود؛ "
                "اصلاح PTS انجام نشد.")
            return False
        # آفستِ شیفتِ ثابت از ۵۰ فریم اول سنجیده می‌شود (ابتدای تایم‌لاین)
        med, spread = _pts_offset_stats(src[:50], enc[:50])
        # دریفت انتهای فایل: «آفست انتها منهای آفست ابتدا» (اگر آفست
        # ثابت باشد دریفت صفر است؛ غیرصفر یعنی تایم‌استمپ‌ها در طول
        # ویدیو بازمهر/بازتولید شده‌اند — کشفِ VFR→CFR)
        late_drift = None
        if len(src) > 100 and len(enc) > 100:
            late_drift = (enc[-1] - src[-1]) - med
        late_txt = (f"{late_drift * 1000:+.1f}ms"
                    if late_drift is not None else "؟")
        log(f"ℹ PTS: مبدأ {src[0]:.3f}s، خروجی {enc[0]:.3f}s — "
            f"میانهٔ اختلاف ابتدای فایل {med * 1000:+.1f}ms "
            f"(پراکندگی {spread * 1000:.1f}ms؛ انتهای فایل {late_txt})")
        if late_drift is not None and abs(late_drift) > 0.003:
            log(f"⚠ انتهای فایل {late_drift * 1000:+.0f}ms اختلاف دارد: "
                "تایم‌استمپ‌های خروجی در طول ویدیو ثابت نیستند (SVT-AV1 "
                "فقط CFR می‌سازد؛ مبدأ VFR است و تایم‌استمپ‌ها به گرید "
                "یکنواخت بازمهر خورده‌اند). شیفت ثابت نمی‌تواند این را "
                "کامل تراز کند؛ در video-compare جابه‌جایی جزئیِ متغیر "
                "در طول ویدیو طبیعی است.")
        if abs(med) < 0.002:
            log("✓ ابتدای تایم‌لاین با مبدأ تراز است؛ اصلاح لازم نبود.")
            return False
        log(f"↧ اصلاح تایم‌استمپ: ویدیوی خروجی {med * 1000:+.1f}ms از مبدأ "
            "جلو است؛ بازنویسی PTS ویدیو…")
        # فایل موقت باید «هم‌کانتینر» خروجی باشد؛ وگرنه بعد از
        # os.replace بایت‌های mkv با پسوند webm/mp4 می‌ماند!
        tmp = output.parent / f".{output.stem}.ptsfix.tmp{output.suffix or '.mkv'}"
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-itsoffset", f"{-med:.6f}", "-i", str(output),
               "-i", str(output),
               "-map", "0:v", "-map", "1:a?", "-map", "1:s?",
               "-map", "1:d?", "-map", "1:t?", "-c", "copy", str(tmp)]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=600)
        if proc.returncode != 0 or not tmp.exists() \
                or tmp.stat().st_size == 0:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            log(f"⚠ اصلاح PTS ناموفق بود "
                f"({(proc.stderr or '').strip()[:200]})؛ خروجی بدون تغییر ماند.")
            return False
        try:
            enc2 = _probe_video_pts(
                tmp, tail_from=tail_e if tail_e > 1 else None)
            med2, _ = _pts_offset_stats(src[:50], enc2[:50])
        except Exception:
            tmp.unlink(missing_ok=True)
            log("⚠ وریفای پس از اصلاح ممکن نشد؛ خروجی بدون تغییر ماند.")
            return False
        if abs(med2) > 0.002:
            tmp.unlink(missing_ok=True)
            log(f"⚠ پس از اصلاح هنوز {med2 * 1000:+.1f}ms اختلاف بود؛ "
                "خروجی بدون تغییر ماند.")
            return False
        os.replace(tmp, output)
        log("✓ گرید PTS ویدیو با مبدأ تراز شد (صدا و فریم‌ها دست‌نخورده).")
        return True
    except Exception as e:
        log(f"⚠ اصلاح PTS رد شد ({e}).")
        return False


def scan_files(paths: Iterable[Path], recursive: bool = True) -> list[Path]:
    """جمع‌آوری ویدیوها از فایل/پوشه‌های داده‌شده."""
    files: list[Path] = []
    for p in map(Path, paths):
        if p.is_file() and p.suffix.lower() in VIDEO_EXT:
            files.append(p)
        elif p.is_dir():
            it = p.rglob("*") if recursive else p.glob("*")
            files.extend(f for f in it
                         if f.is_file() and f.suffix.lower() in VIDEO_EXT)
    # حذف فایل‌های خروجی قبلی خودمان
    return [f for f in files if ".av1." not in f.name]


def auto_detect_profile(info: dict) -> str:
    """تشخیص خودکار نوع محتوا بر پایهٔ فریم‌ریت/ابعاد (نسخهٔ سادهٔ اکتشافی)."""
    fps, h = info.get("fps", 0), info.get("height", 0)
    if fps and fps < 12:          # اسکرین‌کست/اسلاید با فریم‌ریت پایین
        return "course"
    if h and h <= 480:            # ضبط کلاس قدیمی‌تر اغلب ۴۸۰p است
        return "classroom"
    return "auto"


def effective_settings(profile: dict, redownload: str,
                       min_vmaf: Optional[float] = None,
                       preset: Optional[int] = None,
                       priority: str = "balanced",
                       use_xpsnr: bool = False) -> dict:
    """تنظیمات مؤثرِ نهایی یک فایل — منبع واحدِ حقیقت برای build_cmd،
    برچسب تنظیمات GUI و لاگ هر ردیف.

    هدف = انتخاب دستیِ کاربر یا پیش‌فرض پروفایل + جابه‌جایی سطح سختی
    (سقف ۹۸ برای VMAF و ۴۶ برای XPSNR). پریست مؤثر = پروفایل + سطح
    سختی + اولویت انکودر؛ اگر پریست دستی بدهید همهٔ جابه‌جایی‌ها بی‌اثر
    می‌شوند. سنجش هرچه سطح سخت‌تر، دقیق‌تر: نمونه‌های بیشتر و طولانی‌تر
    (۳×۱۰ث ← ۴×۱۵ث ← ۵×۲۰ث ← ۶×۲۵ث). هدف XPSNR فقط از پروفایل و سطح
    می‌آید (انتخاب دستی کاربر فقط برای VMAF است).
    """
    lvl = REDOWNLOAD_LEVELS.get(redownload, REDOWNLOAD_LEVELS["medium"])
    prio = PRIORITY_LEVELS.get(priority, PRIORITY_LEVELS["balanced"])
    if use_xpsnr:
        base = min_vmaf if min_vmaf is not None \
            else profile.get("min_xpsnr", 38)
        target = round(min(base + lvl["vmaf_adj"], 46.0), 2)
        metric = "xpsnr"
    else:
        base = min_vmaf if min_vmaf is not None else profile["min_vmaf"]
        target = round(min(base + lvl["vmaf_adj"], 98.0), 2)
        metric = "vmaf"
    preset_eff = preset if preset is not None else max(
        profile["preset"] + lvl.get("preset_add", 0) + prio["preset_add"], 0)
    return {
        "metric": metric, "target": target, "preset": preset_eff,
        "samples": lvl.get("samples") or profile.get("samples", 5),
        "sample_duration": lvl.get("sample_duration") or "20s",
        "max_pct": lvl["max_pct"],
        "xpsnr_target": round(min(profile.get("min_xpsnr", 38)
                                  + lvl["vmaf_adj"], 46.0), 2),
        "level_label": lvl["label"], "priority_label": prio["label"],
    }


# پرچم پشتیبانی جست‌وجوی دو-سنجه در باینری ab-av1 (کش می‌شود)
_DUAL_PROBE: dict[str, bool] = {}


def dual_metric_search(ab_av1: str = "ab-av1") -> bool:
    """آیا ab-av1 این بیلد از نمونه‌انکود دو-سنجه پشتیبانی می‌کند؟

    جست‌وجوی دو-سنجه یعنی هر کاندید CRF در لحظهٔ نمونه‌برداری هم VMAF و
    هم XPSNR می‌گیرد (--xpsnr --and-vmaf) و خروجی json می‌دهد. توجه:
    خودِ auto-encode فقط تک‌سنجه تصمیم می‌گیرد (single_score در سورس
    ab-av1 = vmaf.or(xpsnr)) و --and-vmaf آنجا فقط محاسبهٔ موازی است؛
    پس تصمیمِ ترکیبی را حلقهٔ خودمان می‌سازد.
    """
    if ab_av1 in _DUAL_PROBE:
        return _DUAL_PROBE[ab_av1]
    try:
        p = subprocess.run([ab_av1, "sample-encode", "--help"],
                           capture_output=True, text=True, timeout=30)
        txt = (p.stdout or "") + (p.stderr or "")
        ok = ("--and-vmaf" in txt and "--xpsnr" in txt
              and "stdout-format" in txt)
    except Exception:
        ok = False
    _DUAL_PROBE[ab_av1] = ok
    return ok


def _probe_passes(probe: dict, eff: dict) -> bool:
    """دروازهٔ تصمیم هر کاندید CRF: ردِ هم‌زمان هر دو هدف ادراکی + سقف حجم.

    VMAF و XPSNR هر دو باید از هدف عبور کنند (هرکدام که نبود، همان‌جا
    رد می‌شود)؛ پیش‌بینی حجم هم نباید از سقفِ سطح سختی بگذرد. سنجهٔ
    غایب (None) در محاسبه لحاظ نمی‌شود تا نبودِ یک فیلتر همه‌چیز را
    خراب نکند.
    """
    v, x, pct = probe.get("vmaf"), probe.get("xpsnr"), probe.get("sizepct")
    if v is not None and v < eff["target"]:
        return False
    if x is not None and x < eff["xpsnr_target"]:
        return False
    if pct is not None and pct > eff["max_pct"]:
        return False
    return v is not None or x is not None


def _probe_scores(input_path: Path, crf: float, profile: dict, eff: dict,
                  keyint: str, ab_av1: str,
                  on_line: Optional[Callable[[str], None]] = None) -> dict:
    """یک نمونه‌انکود در crf مشخص: VMAF و XPSNR هم‌زمان (خروجی json).

    با ab-av1 sample-encode --xpsnr --and-vmaf: یک پاس دیکود، دو سنجه.
    خطوط پیشرفت sample-encode (stderr) خط‌به‌خط رله می‌شود تا نوار
    پیشرفت و لاگ GUI در جریان بماند.
    """
    log = on_line or (lambda s: None)
    cmd = [ab_av1, "sample-encode", "-i", str(input_path),
           "--crf", f"{crf:g}", "--preset", str(eff["preset"]),
           # --and-vmaf در این بیلد مقدار بولی true/false می‌گیرد (نه عدد)
           # و معنایش فقط «VMAF هم محاسبه شود» است؛ دروازهٔ هر دو هدف را
           # خودِ حلقهٔ جست‌وجو (_probe_passes) اعمال می‌کند
           "--xpsnr", "--and-vmaf", "true", "--stdout-format", "json",
           "--keyint", keyint, "--samples", str(eff["samples"]),
           "--sample-duration", eff["sample_duration"]]
    for a in profile["svt_args"]:
        cmd += ["--svt", a]
    acb = profile.get("ac_bias")
    if acb is not None and svt_param_supported(f"ac-bias={acb}"):
        cmd += ["--svt", f"ac-bias={acb}"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                errors="replace",
                                cwd=str(Path(input_path).parent))
    except OSError as e:
        log(f"✖ اجرای sample-encode ممکن نشد: {e}")
        return {}
    out_lines: list[str] = []
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        if line.startswith("{"):
            out_lines.append(line)          # json در stdout می‌آید
        else:
            log(line[-500:])                # بقیه: لاگ/پیشرفت
    rc = proc.wait()
    raw = "\n".join(out_lines).strip()
    try:
        d = json.loads(raw.splitlines()[-1]) if raw else {}
    except Exception:
        d = {}
    # نرمال‌سازی فیلدهای json بیلدهای مختلف
    r = {"crf": d.get("crf", crf)}
    if d.get("vmaf_score") is not None:
        r["vmaf"] = round(float(d["vmaf_score"]), 2)
    if d.get("xpsnr_score") is not None:
        r["xpsnr"] = round(float(d["xpsnr_score"]), 2)
    if rc != 0 or ("vmaf" not in r and "xpsnr" not in r):
        # خطای ابزار (مثل آرگومان نامعتبر) ≠ «رد شدن کیفیت»؛ بدون امتیاز،
        # ادامه دادن جست‌وجو یعنی سقوط تا crf ۵ — پس {} برمی‌گردد
        log(f"✖ sample-encode در crf {crf:g} امتیازی نداد (rc={rc}) — "
            "خطای ابزار، نه کیفیت")
        return {}
    pct = d.get("predicted_encode_percent", d.get("size_percent"))
    if pct is not None:
        r["sizepct"] = round(float(pct), 2)
    if d.get("predicted_encode_size") is not None:
        r["size"] = float(d["predicted_encode_size"])
    return r


def search_crf(input_path: Path, profile: dict, eff: dict,
               keyint: str = "10s", ab_av1: str = "ab-av1",
               on_line: Optional[Callable[[str], None]] = None,
               should_stop: Optional[Callable[[], bool]] = None,
               probe_fn: Optional[Callable[[float], dict]] = None) -> dict:
    """جست‌وجوی دودویی CRF با دو دروازهٔ هم‌زمان VMAF و XPSNR.

    برخلاف auto-encode که تک‌سنجه تصمیم می‌گیرد، اینجا هر کاندید باید
    «هر دو» هدف را رد کند — دقیقاً همان چیزی که سنجش هم‌زمان روی
    نمونه‌ها می‌دهد. بزرگ‌ترین crf (کوچک‌ترین حجم) که هر دو دروازه را
    رد کند برمی‌گردد. دو حالتِ خطا با «رد شدن کیفیت» فرق دارند:
    - probe بی‌امتیاز (خطای ابزار/آرگومان): اگر هنوز نتیجه‌ای نداریم →
      crf=None با fallback=True (مسیر امنِ تک‌سنجهٔ auto-encode)؛ اگر
      نتیجهٔ قبلی داریم → جست‌وجو همان‌جا با بهترین نتیجه تمام می‌شود.
    - هیچ crf هر دو هدف را رد نکرد: crf=None با skip=True — انکود در
      crf پایین یعنی خروجی بزرگ‌تر از مبدأ، پس فایل رد می‌شود نه اینکه
      بی‌صرفه انکود شود.
    """
    log = on_line or (lambda s: None)
    lo, hi = 5.0, 62.0
    best_crf, best_probe, passed = None, None, False
    for _ in range(10):
        if should_stop and should_stop():
            return {}
        mid = round((lo + hi) / 2, 2)
        probe = (probe_fn(mid) if probe_fn
                 else _probe_scores(input_path, mid, profile, eff, keyint,
                                    ab_av1, on_line=log))
        if not probe or ("vmaf" not in probe and "xpsnr" not in probe):
            # خطای ابزار، نه شکست کیفیت — هرگز به‌عنوان «رد» تفسیر نشود
            if best_crf is not None:
                log(f"⚠ sample-encode در crf {mid:g} بی‌امتیاز شد — "
                    f"جست‌وجو با بهترین نتیجهٔ فعلی ({best_crf:g}) بسته شد")
                break
            log("✖ sample-encode هیچ امتیازی نداد (خطای ابزار/آرگومان) — "
                "بازگشت به جست‌وجوی تک‌سنجهٔ auto-encode")
            return {"crf": None, "passed": False, "probe": {},
                    "fallback": True, "skip": False}
        ok = _probe_passes(probe, eff)
        parts = []
        if probe.get("vmaf") is not None:
            parts.append(f"VMAF {probe['vmaf']:g}")
        if probe.get("xpsnr") is not None:
            parts.append(f"XPSNR {probe['xpsnr']:g}")
        sz = (f" — پیش‌بینی {probe['sizepct']:g}٪ حجم"
              if probe.get("sizepct") is not None else "")
        log(f"🧪 crf {mid:g} — {' / '.join(parts)} — "
            f"{'✓ هر دو هدف رد شد' if ok else '✗ رد'}{sz}")
        if ok:
            best_crf, best_probe, passed = mid, probe, True
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1.0:
            break
    if best_crf is None:
        # هیچ crf حتی ۵٫۹ رد نشد ⇒ هدف برای این منبع بی‌صرفه است؛
        # انکود در crf ۵ یعنی خروجی چند برابرِ مبدأ — پس ردش کن
        log("⛔ هیچ crf حتی ۵٫۹ هر دو هدف را رد نکرد — فایل رد می‌شود؛ "
            "انکودِ این منبع بی‌صرفه است (سطح پایین‌تر یا انصراف)")
        return {"crf": None, "passed": False, "probe": {},
                "fallback": False, "skip": True}
    return {"crf": best_crf, "passed": passed, "probe": best_probe}


def encode_cmd(input_path: Path, output_path: Path, crf: float,
               profile: dict, preset: int, keyint: str = "10s",
               acodec: str = "copy", ab_av1: str = "ab-av1") -> list[str]:
    """دستور انکود نهایی با crf انتخاب‌شدهٔ جست‌وجوی دو-سنجه."""
    cmd = [ab_av1, "encode", "-i", str(input_path), "-o", str(output_path),
           "--crf", f"{crf:g}", "--preset", str(preset),
           "--keyint", keyint, "--acodec", acodec]
    for a in profile["svt_args"]:
        cmd += ["--svt", a]
    acb = profile.get("ac_bias")
    if acb is not None and svt_param_supported(f"ac-bias={acb}"):
        cmd += ["--svt", f"ac-bias={acb}"]
    return cmd


def build_cmd(input_path: Path, output_path: Path, profile: dict,
              keyint: str = "10s", samples: Optional[int] = None,
              preset: Optional[int] = None, min_vmaf: Optional[float] = None,
              max_pct: Optional[int] = None, acodec: str = "copy",
              ab_av1: str = "ab-av1",
              use_xpsnr: bool = False,
              redownload: str = "medium",
              priority: str = "balanced") -> list[str]:
    """ساخت دستور ab-av1 auto-encode بر اساس پروفایل.

    use_xpsnr=True وقتی ffmpeg بدون libvmaf است؛ هدف‌گذاری با --min-xpsnr.
    redownload: سطح «سختی دانلود مجدد» — علاوه بر هدف کیفیت و سقف حجم،
    شدتِ پردازش را هم تعیین می‌کند: سطح سخت‌تر = پریست دقیق‌تر، نمونه‌های
    بیشتر/طولانی‌تر. priority: اولویت انکودر —
    فقط پریست مؤثر را جابه‌جا می‌کند (سرعت در برابر حجم).
    این تابع مسیر «پشتیبان» است؛ وقتی باینری ab-av1 از جست‌وجوی دو-سنجه
    پشتیبانی کند، compress_one با search_crf + encode_cmd تصمیمِ ترکیبی
    VMAF+XPSNR را در لحظهٔ نمونه‌برداری می‌گیرد.
    """
    lvl = REDOWNLOAD_LEVELS.get(redownload, REDOWNLOAD_LEVELS["medium"])
    eff = effective_settings(profile, redownload, min_vmaf=min_vmaf,
                             preset=preset, priority=priority,
                             use_xpsnr=use_xpsnr)
    metric_args = (["--min-xpsnr", f"{eff['target']:g}"] if use_xpsnr
                   else ["--min-vmaf", f"{eff['target']:g}"])
    if max_pct is None:
        max_pct = eff["max_pct"]
    cmd = [ab_av1, "auto-encode", "-i", str(input_path),
           "-o", str(output_path),
           "--preset", str(eff["preset"]),
           *metric_args,
           "--max-encoded-percent", str(max_pct),
           "--keyint", keyint,
           "--acodec", acodec, "--scd", "true", "--verify"]
    for a in profile["svt_args"]:
        cmd += ["--svt", a]
    # AC Bias (SVT-AV1 ≥ 4): انرژی فرکانس‌بالای جزئیات را در نرخ-اعوجاج
    # حفظ می‌کند — دقیقاً ضدِ «نرم‌شدن جزئیات» در انیمه/فیلم. روی بیلد
    # قدیمی (بدون این پارامتر) با همان انکود میکرو تشخیص داده می‌شود و
    # خودکار خاموش می‌ماند.
    acb = profile.get("ac_bias")
    if acb is not None and svt_param_supported(f"ac-bias={acb}"):
        cmd += ["--svt", f"ac-bias={acb}"]
    if samples is None:
        samples = lvl.get("samples") or profile.get("samples", 5)
    if samples:
        cmd += ["--samples", str(samples)]
    sd = lvl.get("sample_duration")
    if sd:
        cmd += ["--sample-duration", sd]
    return cmd


def parse_progress(line: str) -> dict:
    """استخراج crf/vmaf/size از لاگ ab-av1."""
    m = LOG_RE.search(line)
    if not m:
        return {}
    d = {}
    if m.group("crf"):
        d["crf"] = float(m.group("crf"))
    v = m.group("vmaf") or m.group("vmaf2")
    if v:
        d["vmaf"] = float(v)
    sp = m.group("sizepct") or m.group("sizepct2")
    if sp:
        d["sizepct"] = float(sp)
    return d


def human_size(n: float) -> str:
    sign = "-" if n < 0 else ""
    n = abs(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{sign}{n:.1f} {unit}"
        n /= 1024
    return f"{sign}{n:.1f} TB"


def quality_check(distorted: Path, reference: Path) -> dict:
    """سنجش کیفیت پس از انکود: SSIM، PSNR و XPSNR در «یک» پاس دیکود.

    زنجیرهٔ [dis][ref]ssim[d];[d][ref]psnr[d2];[d2][ref]xpsnr هر سه متریک
    را با یک بار خواندنِ هر دو فایل محاسبه می‌کند (هر فیلتر ویدیو را
    عبور می‌دهد). XPSNR (ffmpeg ≥ 6.1) وزن‌دهی ادراکی دارد و برای
    انیمه/CG معیار قابل‌اعتمادتری از PSNR خام است — VMAF مدلِ v0 روی
    محتوای CG نمرهٔ خوش‌بینانه می‌دهد. اگر فیلتر xpsnr در ffmpeg موجود
    نباشد، همان زنجیرهٔ SSIM+PSNR اجرا می‌شود.
    خروجی SSIM به‌صورت «All:0.99…»، PSNR به‌صورت «average:45.7…» و
    XPSNR به‌صورت «y: 43.8…» در stderr چاپ می‌شود.
    """
    res = {}

    def _run(chain: str):
        return subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats",
             "-i", str(distorted), "-i", str(reference),
             "-lavfi", chain, "-f", "null", "-"],
            capture_output=True, text=True, timeout=3600).stderr

    base = "[0:v][1:v]ssim[d];[d][1:v]psnr"
    chain3 = "[0:v][1:v]ssim[d];[d][1:v]psnr[d2];[d2][1:v]xpsnr"
    try:
        err = _run(chain3)
        if "No such filter" in err or "Filter not found" in err:
            err = _run(base)
    except Exception:
        return res
    try:
        m = re.search(r"SSIM.*?All:([\d.]+)", err)
        if m:
            res["ssim"] = float(m.group(1))
        m = re.search(r"PSNR.*?average:([\d.]+)", err)
        if m:
            res["psnr"] = float(m.group(1))
        # XPSNR فقط y (روشنایی) گزارش می‌شود — وزن اصلی ادراک
        m = re.search(r"XPSNR\s+y:\s*([\d.]+)", err)
        if m:
            res["xpsnr"] = float(m.group(1))
    except Exception:
        pass
    return res


def over_size_cap(in_size: int, out_size: int, max_pct: int) -> bool:
    """آیا خروجی از سقف حجمِ سطح سختی گذشت؟ (مبدأ باید حفظ شود)

    سقف حجم فقط در جست‌وجوی نمونه‌ها اعمال نمی‌شود؛ خروجیِ نهایی هم
    بررسی می‌شود چون پیش‌بینیِ نمونه‌ها می‌تواند کمی انحراف داشته باشد.
    """
    return in_size > 0 and out_size * 100 > in_size * max_pct


def compress_one(input_path: Path, output_path: Path, profile_name: str,
                  log_cb: Optional[Callable[[str], None]] = None,
                  progress_cb: Optional[Callable[[dict], None]] = None,
                  preset: Optional[int] = None,
                  min_vmaf: Optional[float] = None,
                  keyint: str = "10s", samples: Optional[int] = None,
                  max_pct: Optional[int] = None, acodec: str = "copy",
                  check_quality: bool = True,
                  redownload: str = "medium",
                  priority: str = "balanced") -> dict:
    """فشرده‌سازی یک فایل. خروجی: دیکشنری نتیجه. اصل فایل دست‌نخورده می‌ماند.

    وقتی باینری ab-av1 پشتیبانی کند، جست‌وجوی CRF با «دو-سنجهٔ هم‌زمان»
    انجام می‌شود: هر کاندید در همان نمونه‌برداری هم VMAF و هم XPSNR
    می‌گیرد و فقط با ردِ هر دو هدف + سقف حجم قبول است. هیچ سنجش یا
    تکرارِ اضافه‌ای بعد از انکودِ کامل انجام نمی‌شود.
    """
    profile = PROFILES[profile_name]
    ab = find_ab_av1()
    t0 = time.time()
    log = (log_cb or (lambda s: None))

    if output_path.exists():
        log(f"⚠ خروجی موجود است، رد شد: {output_path.name}")
        return {"status": "skipped", "input": str(input_path)}

    use_x = not vmaf_available()
    eff = effective_settings(profile, redownload, min_vmaf=min_vmaf,
                             preset=preset, priority=priority, use_xpsnr=use_x)
    cap_pct = max_pct if max_pct is not None else eff["max_pct"]
    crf = None
    dual = (not use_x) and dual_metric_search(ab)
    if dual:
        log(f"🔬 جست‌وجوی دو-سنجه روی نمونه‌ها — هر کاندید باید "
            f"VMAF ≥ {eff['target']:g} و XPSNR ≥ {eff['xpsnr_target']:g} "
            "را هم‌زمان رد کند")
        res = search_crf(input_path, profile, eff, keyint=keyint,
                         ab_av1=ab, on_line=log)
        if res.get("skip"):
            log("ℹ مبدأ دست‌نخورده ماند — هیچ خروجی ساخته نشد")
            return {"input": str(input_path), "status": "skipped",
                    "reason": "no_crf_meets_targets",
                    "seconds": round(time.time() - t0, 1)}
        crf = res.get("crf")
        if crf is None:
            log("↩ ادامه با جست‌وجوی خودکار ab-av1 (تک‌سنجهٔ VMAF)")
        elif res.get("passed"):
            eff["metric"] = "vmaf+xpsnr"
    if crf is not None:
        cmd = encode_cmd(input_path, output_path, crf, profile,
                         preset=eff["preset"], keyint=keyint,
                         acodec=acodec, ab_av1=ab)
        log(f"▶ انکود کامل در crf انتخابی {crf:g}")
    else:
        cmd = build_cmd(input_path, output_path, profile, keyint=keyint,
                        samples=samples, preset=preset, min_vmaf=min_vmaf,
                        max_pct=max_pct, acodec=acodec, ab_av1=ab,
                        use_xpsnr=use_x, redownload=redownload,
                        priority=priority)
    metric_txt = (f"VMAF ≥ {eff['target']:g} و XPSNR ≥ "
                  f"{eff['xpsnr_target']:g} (دو-سنجهٔ نمونه‌ها)"
                  if dual else f"{eff['metric'].upper()} {eff['target']:g}")
    log("دستور: " + " ".join(cmd[:8]) + " …")
    log(f"⚙ پروفایل «{profile['label']}» | سطح «{eff['level_label']}» | "
        f"هدف {metric_txt} | پرستیج {eff['preset']} | "
        f"{eff['samples']} نمونهٔ {eff['sample_duration']} | "
        f"اولویت: {eff['priority_label']}")
    if any(a.startswith("ac-bias=") for a in cmd):
        log(f"🧩 SVT-AV1 ≥ 4 شناسایی شد: {next(a for a in cmd if a.startswith('ac-bias='))} "
            "برای حفظ جزئیات فعال است")

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                errors="replace", cwd=str(output_path.parent))
    except OSError as e:
        log(f"✖ اجرای ab-av1 ممکن نشد ({e}). اگر خطای WinError 193 دیدید، "
            "یعنی باینری لینوکسی کنار اسکریپت است؛ فایل ab-av1.exe ویندوزی را "
            "از github.com/alexheretic/ab-av1/releases در پوشهٔ برنامه بگذارید "
            "و فایل بدون پسوندِ «ab-av1» را حذف کنید.")
        return {"input": str(input_path), "status": "failed",
                "error": f"نمی‌توان ab-av1 را اجرا کرد: {e}"}

    tail: list[str] = []
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        tail = (tail + [line])[-60:]
        if progress_cb:
            p = parse_progress(line)
            if p:
                progress_cb(p)
        if log:
            log(line)
    rc = proc.wait()

    ok = output_path.exists() and output_path.stat().st_size > 0
    if ok:
        # تراز PTS: muxerهای ماتروسکا (mkv/webm) با priming صدای مبدأ
        # تایم‌استمپ‌ها را جلو می‌برند؛ اینجا فقط PTS ویدیو به گرید
        # مبدأ برمی‌گردد (سریع و بی‌ضرر)
        fix_video_pts(input_path, output_path, log_cb=log)
    result = {
        "input": str(input_path), "output": str(output_path),
        "status": "ok" if rc == 0 and ok else "failed",
        "returncode": rc, "seconds": round(time.time() - t0, 1),
        "in_size": input_path.stat().st_size,
        "out_size": output_path.stat().st_size if ok else 0,
        "search": ("dual" if dual else ("xpsnr" if use_x else "vmaf")),
    }
    if crf is not None:
        result["crf"] = crf
    if ok:
        result["ratio_pct"] = round(100 * result["out_size"] /
                                    result["in_size"], 1)
        result["saved"] = result["in_size"] - result["out_size"]
        # گارد حجم: خروجیِ نهایی از سقف سطح گذشت ⇒ حذف؛ مبدأ می‌ماند
        if over_size_cap(result["in_size"], result["out_size"], cap_pct):
            log(f"⛔ خروجی {result['ratio_pct']:g}٪ مبدأ شد — از سقف "
                f"{cap_pct}٪ سطح گذشت؛ حذف شد و مبدأ دست‌نخورده ماند "
                "(این منبع با این تنظیمات بی‌صرفه است)")
            try:
                output_path.unlink()
            except OSError:
                log(f"⚠ حذف خروجی بی‌صرفه ناموفق: {output_path.name}")
            result["status"] = "skipped"
            result["reason"] = "size_cap"
            return result
        # پس‌بررسی تایم‌استمپ: VFR مبدأ و تعداد فریم خروجی
        try:
            src_vfr = is_vfr(input_path)
            if src_vfr:
                result["vfr_source"] = True
                log("⚠ منبع VFR است؛ در مقایسهٔ کنار‌به‌کنار ممکن است "
                    "جابه‌جایی ظاهری بین مبدأ و خروجی ببینید (خروجی CFR-مانند "
                    "بازتولید می‌شود). با کلیدهای +/- در video-compare می‌توانید "
                    "فریم‌ها را دستی هم‌تراز کنید.")
        except Exception:
            pass
        # شمارش فریم فقط با تیک سنجش کیفیت (پاس دیکودِ کامل است) — و
        # مقایسهٔ واقعی: کمتر از ~۹۸٪ فریم مبدأ یعنی افت فریم در انکود
        if check_quality:
            try:
                out_fr = count_frames(output_path)
                if out_fr:
                    result["out_frames"] = out_fr
                    info = video_info(input_path)
                    want = round(info["fps"] * info["duration"]) \
                        if info.get("fps") and info.get("duration") else 0
                    if want and out_fr < want * 0.98:
                        log(f"⚠ افت فریم: خروجی {out_fr} فریم در برابر "
                            f"{want} فریم مبدأ — انکود ناقص بوده است")
            except Exception:
                pass
        if check_quality:
            q = quality_check(output_path, input_path)
            result["ssim"] = q.get("ssim")
            result["psnr"] = q.get("psnr")
            result["xpsnr"] = q.get("xpsnr")
            # فقط یادآوری — بدون پاس اضافه و بدون تکرار انکود
            if isinstance(result.get("xpsnr"), (int, float)) \
                    and result["xpsnr"] < 42:
                log(f"ℹ XPSNR کلِ خروجی {result['xpsnr']:.2f} است — "
                    "پایین‌تر از حد معمول؛ جزئیات ستون کیفیت را ببینید")
    if result["status"] != "ok" and output_path.exists():
        # خروجی ناقص را پاک کن تا اجرای بعدی به‌اشتباه «موجود/انجام‌شده»
        # تلقی‌اش نکند (هم‌ارز رفتار _rm در GUI)
        try:
            output_path.unlink()
            log(f"🗑 خروجی ناقص پاک شد: {output_path.name}")
        except OSError:
            log(f"⚠ خروجی ناقص پاک نشد: {output_path.name}")
    return result


# ---------------- CLI ----------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="فشرده‌سازی ویدیو با ab-av1 — هستهٔ FarsiCompress")
    ap.add_argument("inputs", nargs="+", help="فایل یا پوشه‌های ورودی")
    ap.add_argument("-p", "--profile", choices=list(PROFILES), default="auto")
    ap.add_argument("-o", "--outdir", default=None,
                    help="پوشهٔ خروجی (پیش‌فرض: کنار فایل اصلی)")
    ap.add_argument("--preset", type=int, default=None)
    ap.add_argument("--min-vmaf", type=float, default=None)
    ap.add_argument("--keyint", default="10s")
    ap.add_argument("--samples", type=int, default=None)
    ap.add_argument("--max-encoded-percent", type=int, default=None,
                    help="سقف نسبت حجم خروجی (پیش‌فرض: بر اساس سطح "
                         "سختی دانلود مجدد)")
    ap.add_argument("--acodec", default="copy")
    ap.add_argument("--redownload", choices=list(REDOWNLOAD_LEVELS),
                    default="medium",
                    help="سختی دانلود مجدد: هدف کیفیت و سقف حجم را "
                         "مستقل از پروفایل تنظیم می‌کند")
    ap.add_argument("--priority", choices=list(PRIORITY_LEVELS),
                    default="balanced",
                    help="اولویت انکودر: سرعت در برابر حجم (فقط پریست را "
                         "جابه‌جا می‌کند)")
    ap.add_argument("--no-recursive", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    files = scan_files([Path(p) for p in args.inputs],
                       recursive=not args.no_recursive)
    if not files:
        print("هیچ فایل ویدیویی پیدا نشد.")
        return 1

    if shutil.which("ffprobe") is None:
        print("⚠ ffprobe در PATH نیست: پس‌بررسی‌ها (VFR/تعداد فریم/کیفیت) "
              "و اصلاح خودکار PTS غیرفعال می‌شوند. بستهٔ کامل ffmpeg "
              "(شامل ffprobe) را نصب کنید.")

    print(f"{len(files)} فایل | پروفایل: {PROFILES[args.profile]['label']} | "
          f"سختی دانلود مجدد: {REDOWNLOAD_LEVELS[args.redownload]['label']}")
    results = []
    for f in files:
        outdir = Path(args.outdir) if args.outdir else f.parent
        out = outdir / f"{f.stem}.av1{output_container(f, args.acodec)}"
        r = compress_one(f, out, args.profile, log_cb=print,
                         preset=args.preset, min_vmaf=args.min_vmaf,
                         keyint=args.keyint, samples=args.samples,
                         max_pct=args.max_encoded_percent,
                         acodec=args.acodec,
                         priority=args.priority,
                         redownload=args.redownload)
        results.append(r)
        print(json.dumps(r, ensure_ascii=False))

    print("\nخلاصه: " + json.dumps(
        {k: sum(r.get(k, 0) or 0 for r in results)
         for k in ("in_size", "out_size", "saved")}, ensure_ascii=False))
    if args.json:
        (Path("results.json")).write_text(
            json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
