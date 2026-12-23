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
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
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
        "label": "دورهٔ آموزشی (اسلاید/اسکرین‌کست)",
        "min_vmaf": 95, "min_xpsnr": 38,
        "preset": 6,
        "svt_args": ["enable-tf=0", "tune=0"],
        "samples": 5,
        "audio": "copy",
        "desc": "محتوای ثابت با متن؛ حفظ خوانایی متن اولویت است",
    },
    "anime": {
        "label": "انیمه / انیمیشن",
        "min_vmaf": 93, "min_xpsnr": 36,
        "preset": 6,
        "svt_args": ["tune=0", "film-grain=8"],
        "audio": "copy",
        "desc": "پرش‌های صاف انیمه؛ گِرِین ملایم برای جلوگیری از نوارگذاری",
    },
    "film": {
        "label": "فیلم / سریال",
        "min_vmaf": 93, "min_xpsnr": 36,
        "preset": 6,
        "svt_args": ["tune=0", "enable-variance-boost=1"],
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



def vmaf_available() -> bool:
    """تشخیص وجود فیلتر libvmaf در ffmpeg (برای انتخاب VMAF یا XPSNR)."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                             capture_output=True, text=True, timeout=30)
        return "libvmaf" in out.stdout
    except Exception:
        return False

LOG_RE = re.compile(
    r"crf\s+(?P<crf>[\d.]+).*?sample-mean-vmaf\s+(?P<vmaf>[\d.]+)|"
    r"VMAF\s+(?P<vmaf2>[\d.]+)\s*,?\s*size\s+(?P<sizepct>[\d.]+)%|"
    r"Encoded\s+(?P<size>[\d.]+)\s*(?P<unit>[KMG]i?B?)\s*\((?P<sizepct2>[\d.]+)%\)",
    re.IGNORECASE,
)


def find_ab_av1() -> str:
    """پیدا کردن باینری ab-av1: PATH، کنار اسکریپت، یا AB_AV1_PATH."""
    env = os.environ.get("AB_AV1_PATH")
    if env and Path(env).is_file() and os.access(env, os.X_OK):
        return env
    local = Path(__file__).resolve().parent / "ab-av1"
    if local.is_file() and os.access(str(local), os.X_OK):
        return str(local)
    for cand in ("ab-av1", "ab-av1.exe"):
        p = shutil.which(cand)
        if p:
            return p
    raise FileNotFoundError(
        "ab-av1 پیدا نشد. آن را کنار این اسکریپت بگذارید یا در PATH قرار دهید "
        "یا متغیر AB_AV1_PATH را تنظیم کنید."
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


def build_cmd(input_path: Path, output_path: Path, profile: dict,
              keyint: str = "10s", samples: Optional[int] = None,
              preset: Optional[int] = None, min_vmaf: Optional[float] = None,
              max_pct: int = 80, acodec: str = "copy",
              ab_av1: str = "ab-av1",
              use_xpsnr: bool = False) -> list[str]:
    """ساخت دستور ab-av1 auto-encode بر اساس پروفایل.

    use_xpsnr=True وقتی ffmpeg بدون libvmaf است؛ هدف‌گذاری با --min-xpsnr.
    """
    if use_xpsnr:
        metric_args = ["--min-xpsnr", str(min_vmaf if min_vmaf is not None
                                          else profile.get("min_xpsnr", 38))]
    else:
        metric_args = ["--min-vmaf", str(min_vmaf if min_vmaf is not None
                                         else profile["min_vmaf"])]
    cmd = [ab_av1, "auto-encode", "-i", str(input_path),
           "-o", str(output_path),
           "--preset", str(preset if preset is not None else profile["preset"]),
           *metric_args,
           "--max-encoded-percent", str(max_pct),
           "--keyint", keyint,
           "--acodec", acodec, "--scd", "true", "--verify"]
    for a in profile["svt_args"]:
        cmd += ["--svt", a]
    if samples is None:
        samples = profile.get("samples", 5)
    if samples:
        cmd += ["--samples", str(samples)]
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
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def quality_check(distorted: Path, reference: Path) -> dict:
    """سنجش کیفیت پس از انکود: SSIM و PSNR (جایگزین VMAF در محیط بدون libvmaf)."""
    res = {}
    for metric, flt in (("ssim", "ssim"), ("psnr", "psnr")):
        try:
            out = subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostats", "-i", str(distorted),
                 "-i", str(reference), "-lavfi", f"{flt}=stats_file=-",
                 "-f", "null", "-"],
                capture_output=True, text=True, timeout=1800,
            )
            vals = re.findall(
                metric.upper() + r".*?[Aa]ll:([\d.]+)", out.stderr)
            if vals:
                res[metric] = float(vals[-1])
        except Exception:
            pass
    return res


def compress_one(input_path: Path, output_path: Path, profile_name: str,
                  log_cb: Optional[Callable[[str], None]] = None,
                  progress_cb: Optional[Callable[[dict], None]] = None,
                  preset: Optional[int] = None,
                  min_vmaf: Optional[float] = None,
                  keyint: str = "10s", samples: Optional[int] = None,
                  max_pct: int = 80, acodec: str = "copy",
                  check_quality: bool = True) -> dict:
    """فشرده‌سازی یک فایل. خروجی: دیکشنری نتیجه. اصل فایل دست‌نخورده می‌ماند."""
    profile = PROFILES[profile_name]
    ab = find_ab_av1()
    t0 = time.time()
    log = (log_cb or (lambda s: None))

    if output_path.exists():
        log(f"⚠ خروجی موجود است، رد شد: {output_path.name}")
        return {"status": "skipped", "input": str(input_path)}

    use_x = not vmaf_available()
    cmd = build_cmd(input_path, output_path, profile, keyint=keyint,
                    samples=samples, preset=preset, min_vmaf=min_vmaf,
                    max_pct=max_pct, acodec=acodec, ab_av1=ab,
                    use_xpsnr=use_x)
    log("دستور: " + " ".join(cmd[:8]) + " …")

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            errors="replace", cwd=str(output_path.parent))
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
    result = {
        "input": str(input_path), "output": str(output_path),
        "status": "ok" if rc == 0 and ok else "failed",
        "returncode": rc, "seconds": round(time.time() - t0, 1),
        "in_size": input_path.stat().st_size,
        "out_size": output_path.stat().st_size if ok else 0,
    }
    if ok:
        result["ratio_pct"] = round(100 * result["out_size"] /
                                    result["in_size"], 1)
        result["saved"] = result["in_size"] - result["out_size"]
        if check_quality:
            q = quality_check(output_path, input_path)
            result["ssim"] = q.get("ssim")
            result["psnr"] = q.get("psnr")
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
    ap.add_argument("--max-encoded-percent", type=int, default=80)
    ap.add_argument("--acodec", default="copy")
    ap.add_argument("--no-recursive", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    files = scan_files([Path(p) for p in args.inputs],
                       recursive=not args.no_recursive)
    if not files:
        print("هیچ فایل ویدیویی پیدا نشد.")
        return 1

    print(f"{len(files)} فایل | پروفایل: {PROFILES[args.profile]['label']}")
    results = []
    for f in files:
        outdir = Path(args.outdir) if args.outdir else f.parent
        out = outdir / f"{f.stem}.av1.mkv"
        r = compress_one(f, out, args.profile, log_cb=print,
                         preset=args.preset, min_vmaf=args.min_vmaf,
                         keyint=args.keyint, samples=args.samples,
                         max_pct=args.max_encoded_percent,
                         acodec=args.acodec)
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
