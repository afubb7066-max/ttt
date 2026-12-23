#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
farsicompress_gui.py — رابط گرافیکی فارسیِ FarsiCompress
موتور: ab-av1 (SVT-AV1 + VMAF) + پروفایل‌های محتوایی

اجرا:  python farsicompress_gui.py
نیازمندی‌ها: Python 3.8+ ، Tkinter (در ویندوز همراه پایتون است)،
  و باینری ab-av1 در PATH یا کنار همین اسکریپت.

کارها:
  ۱) افزودن فایل/پوشه (چندتایی) به صف
  ۲) انتخاب نوع محتوا برای هر ردیف صف: کلاس حضوری / دوره / انیمه / فیلم / خودکار
  ۳) شروع/توقف صف در نخ جدا (UI قفل نمی‌شود)؛ دکمهٔ توقفِ درست (کشتن فرایند جاری)
  ۴) پاک‌سازی خودکار فایل ناتمام هنگام توقف/خطا
  ۵) گزارش نتیجه: حجم قبل/بعد، نسبت، SSIM/PSNR، نوار پیشرفت کلی
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path
from typing import Optional

from farsicompress_core import (
    PROFILES,
    PRIORITY_LEVELS,
    REDOWNLOAD_LEVELS,
    auto_detect_profile,
    compress_one,
    count_frames,
    effective_settings,
    human_size,
    is_vfr,
    output_container,
    quality_check,
    scan_files,
    video_info,
)

APP_TITLE = "فارسی‌کمپرس — فشرده‌سازی هوشمند ویدیو (ab-av1 + SVT-AV1)"
FILE_TXT = ("فایل", "files")


def rtl(s: str) -> str:
    """درج نویسهٔ LRM برای نمایش درست آمیختن فارسی/انگلیسی در Tk."""
    return "\u200e" + s if any(ord(c) > 127 for c in s) else s


class Job:
    """یک ردیف صف: فایل + پروفایل محتوایی + نتیجه."""

    def __init__(self, path: Path, profile: str):
        self.path = path
        self.profile = profile
        # راست‌کلیک روی ردیف = انتخاب دستی = قفل؛ ردیف‌های قفل‌نشده در
        # لحظهٔ شروع از کمبوی «پیش‌فرض نوع محتوا» پیروی می‌کنند
        self.locked = False
        self.status = "در انتظار"   # در انتظار/در حال اجرا/انجام شد/خطا/رد شد
        self.result: dict = {}
        self.info = video_info(path)

    def output_path(self, acodec: str = "copy") -> Path:
        """خروجی «هم‌پسوند با مبدأ» است (mp4→av1.mp4، mkv→av1.mkv،
        webm→av1.webm و …). اگر پسوند مبدأ AV1 را نپذیرد یا محتوای
        فایل در آن جا نشود، امن‌ترین کانتینر (MP4 یا MKV) با ذکر دلیل
        در گزارش انتخاب می‌شود."""
        ext = output_container(self.path, acodec)
        return self.path.parent / f"{self.path.stem}.av1{ext}"

    @property
    def size_str(self) -> str:
        return human_size(self.info.get("size", 0))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("980x680")
        self.minsize(860, 560)

        self.jobs: list[Job] = []
        self.running = False
        self.stop_flag = False
        self._proc: Optional[subprocess.Popen] = None
        self._msg_q: "queue.Queue[str]" = queue.Queue()
        self._job_q: "queue.Queue[Optional[Job]]" = queue.Queue()

        self._build_style()
        self._build_ui()
        self.after(200, self._poll_queue)

    # ---------- UI ----------

    def _build_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        base_font = ("DejaVu Sans", 11)
        self.option_add("*Font", base_font)
        style.configure("TButton", padding=6)
        style.configure("Treeview", rowheight=30)
        style.configure("Status.TLabel", foreground="#047c63")
        style.configure("Err.TLabel", foreground="#b00020")

    def _build_ui(self):
        # --- نوار بالایی: افزودن ---
        top = ttk.Frame(self, padding=(8, 8))
        top.pack(fill="x")
        ttk.Button(top, text="افزودن فایل‌ها…",
                  command=self.add_files).pack(side="right", padx=(0, 6))
        ttk.Button(top, text="افزودن پوشه…",
                  command=self.add_folder).pack(side="right")
        ttk.Button(top, text="حذف انتخاب‌شده‌ها",
                  command=self.remove_selected).pack(side="left")
        ttk.Button(top, text="پاک‌کردن صف",
                  command=self.clear_queue).pack(side="left", padx=(6, 0))

        # --- جدول صف ---
        cols = ("size", "duration", "profile", "status", "quality", "result")
        heads = {"size": "حجم", "duration": "مدت",
                 "profile": "نوع محتوا", "status": "وضعیت",
                 "quality": "کیفیت", "result": "نتیجه (بعد ← بعدتر)"}
        frm = ttk.Frame(self, padding=(8, 0))
        frm.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frm, columns=cols, show="tree",
                                 selectmode="extended")
        self.tree.heading("#0", text="فایل")
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=110, anchor="center")
        self.tree.column("#0", width=330)
        self.tree.column("result", width=230)
        vsb = ttk.Scrollbar(frm, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="right", fill="both", expand=True)
        vsb.pack(side="left", fill="y")
        # منوی راست‌کلیک برای انتخاب پروفایل ردیف
        self.tree.bind("<Button-3>", self._popup_menu)

        # --- تنظیمات کلی ---
        setfrm = ttk.LabelFrame(self, text="تنظیمات (برای «خودکار» و همهٔ ردیف‌های بدون انتخاب)", padding=8)
        setfrm.pack(fill="x", padx=8, pady=(8, 0))

        row1 = ttk.Frame(setfrm); row1.pack(fill="x")
        ttk.Label(row1, text="پیش‌فرض نوع محتوا:").pack(side="right")
        self.profile_var = tk.StringVar(value="auto")
        self.profile_cb = ttk.Combobox(
            row1, textvariable=self.profile_var, state="readonly",
            values=[f"{k} — {PROFILES[k]['label']}" for k in PROFILES],
            width=36)
        self.profile_cb.pack(side="right", padx=6)
        self.profile_cb.bind("<<ComboboxSelected>>", self._desc_refresh)

        row2 = ttk.Frame(setfrm); row2.pack(fill="x", pady=(6, 0))
        self.desc_lbl = ttk.Label(row2, text="", wraplength=860,
                                  foreground="#333")
        self.desc_lbl.pack(side="right")

        row3 = ttk.Frame(setfrm); row3.pack(fill="x", pady=(6, 0))
        ttk.Label(row3, text="کیفیت هدف (VMAF):").pack(side="right")
        self.vmaf_var = tk.StringVar(value="")
        self.vmaf_cb = ttk.Combobox(row3, textvariable=self.vmaf_var, width=6,
                                    values=("", "92", "93", "94", "95",
                                            "96", "97", "98"),
                                    state="readonly")
        self.vmaf_cb.pack(side="right", padx=(0, 10))
        self.vmaf_cb.bind("<<ComboboxSelected>>", self._desc_refresh)
        ttk.Label(row3, text="پرستیج SVT (0=کند و دقیق تا 12=سریع):").pack(side="right")
        self.preset_var = tk.StringVar(value="")
        self.preset_cb = ttk.Combobox(row3, textvariable=self.preset_var,
                                      width=3,
                                      values=("", "4", "5", "6", "7", "8",
                                              "9", "10"),
                                      state="readonly")
        self.preset_cb.pack(side="right", padx=(0, 10))
        self.preset_cb.bind("<<ComboboxSelected>>", self._desc_refresh)
        self.audio_var = tk.StringVar(value="copy")
        ttk.Label(row3, text="صدا:").pack(side="right")
        ttk.Combobox(row3, textvariable=self.audio_var, width=8,
                     values=("copy", "libopus"), state="readonly").pack(
                         side="right", padx=(0, 10))

        row4 = ttk.Frame(setfrm); row4.pack(fill="x", pady=(6, 0))
        ttk.Label(row4, text="سختی دانلود مجدد:").pack(side="right")
        self.redl_var = tk.StringVar(value="medium — متوسط")
        self.redl_cb = ttk.Combobox(
            row4, textvariable=self.redl_var, width=24,
            values=[f"{k} — {REDOWNLOAD_LEVELS[k]['label']}"
                    for k in REDOWNLOAD_LEVELS],
            state="readonly")
        self.redl_cb.pack(side="right", padx=(0, 10))
        self.redl_cb.bind("<<ComboboxSelected>>", self._desc_refresh)
        ttk.Label(row4, text="سنجش کیفیت پس از انکود (SSIM/PSNR):").pack(
            side="left", padx=(6, 0))
        # پیش‌فرض خاموش: یک پاس دیکودِ کامل روی کل ویدیو اضافه می‌کند؛
        # برای انبوهِ هزارتایی روشنش غیرمنطقی است — برای فایل‌های مهم روشن کنید
        self.quality_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row4, variable=self.quality_var).pack(side="left")

        row5 = ttk.Frame(setfrm); row5.pack(fill="x", pady=(6, 0))
        ttk.Label(row5, text="اولویت انکودر:").pack(side="right")
        self.prio_var = tk.StringVar(value="balanced")
        self.prio_cb = ttk.Combobox(
            row5, textvariable=self.prio_var, width=44,
            values=[f"{k} — {PRIORITY_LEVELS[k]['label']}"
                    for k in PRIORITY_LEVELS],
            state="readonly")
        self.prio_cb.pack(side="right", padx=(0, 10))
        self.prio_cb.bind("<<ComboboxSelected>>", self._desc_refresh)
        ttk.Label(row5, text="معاملهٔ زمان ↔ حجم؛ فقط پریست را جابه‌جا می‌کند").pack(
            side="right")
        # بعد از ساخته‌شدن همهٔ متغیرهای تنظیمات (پروفایل + سختی دانلود)
        self._desc_refresh()

        # --- کنترل و پیشرفت ---
        ctl = ttk.Frame(self, padding=(8, 10))
        ctl.pack(fill="x")
        self.start_btn = ttk.Button(ctl, text="شروع فشرده‌سازی",
                                    command=self.start)
        self.start_btn.pack(side="right")
        self.stop_btn = ttk.Button(ctl, text="توقف",
                                   command=self.request_stop, state="disabled")
        self.stop_btn.pack(side="right", padx=6)
        barfrm = ttk.Frame(ctl)
        barfrm.pack(side="right", padx=10)
        # نوار دو سطحی: کل صف + درصد فایل جاری
        self.file_bar = ttk.Progressbar(barfrm, length=150,
                                       mode="determinate")
        self.file_bar.pack(side="right", fill="x", expand=True)
        self.progress = ttk.Progressbar(barfrm, length=110,
                                         mode="determinate")
        self.progress.pack(side="right", padx=(0, 6))
        self.prog_lbl = ttk.Label(barfrm, text="۰ از ۰", width=34,
                                  anchor="e")
        self.prog_lbl.pack(side="right")

        # --- لاگ ---
        logfrm = ttk.LabelFrame(self, text="گزارش زنده", padding=4)
        logfrm.pack(fill="both", padx=8, pady=(4, 8))
        self.log_txt = tk.Text(logfrm, height=9, wrap="word",
                               font=("DejaVu Sans Mono", 9))
        lsb = ttk.Scrollbar(logfrm, command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=lsb.set)
        self.log_txt.pack(side="right", fill="both", expand=True)
        lsb.pack(side="left", fill="y")
        self.status_lbl = ttk.Label(self, text="آماده.", anchor="e",
                                    style="Status.TLabel", padding=6)
        self.status_lbl.pack(fill="x")

    # ---------- افزودن/حذف ----------

    def add_files(self):
        names = filedialog.askopenfilenames(
            parent=self, title="انتخاب ویدیوها",
            filetypes=[("ویدیو", "*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.ts"),
                       ("همهٔ فایل‌ها", "*.*")])
        for n in names:
            self._add(Path(n))

    def add_folder(self):
        d = filedialog.askdirectory(parent=self, title="انتخاب پوشه")
        if d:
            for f in scan_files([Path(d)]):
                self._add(f)

    def _add(self, p: Path):
        if any(j.path == p for j in self.jobs):
            return
        det = auto_detect_profile(video_info(p)) if \
            self.profile_var.get().startswith("auto") else None
        job = Job(p, det or self._sel_profile())
        self.jobs.append(job)
        self._insert_job(job)
        self._update_totals()
        # هشدار VFR: جابه‌جایی ظاهری در مقایسهٔ کنار‌به‌کنار ممکن است
        try:
            if is_vfr(p):
                self.log(f"⚠ «{p.name}» فریم‌ریت متغیر (VFR) دارد. خروجی "
                         "CFR-مانند بازتولید می‌شود؛ در مقایسهٔ کنار‌به‌کنار "
                         "(مثل video-compare) ممکن است صحنه‌ها کمی جابه‌جا "
                         "دیده شوند — با کلیدهای +/− فریم را هم‌تراز کنید. "
                         "خودِ ویدیو سالم است.")
        except Exception:
            pass

    def _insert_job(self, job: Job):
        dur = job.info.get("duration", 0)
        dur_txt = (f"{int(dur // 60):02d}:{int(dur % 60):02d}"
                   if dur else "—")
        self.tree.insert("", "end", iid=str(id(job)),
                         text=rtl(job.path.name),
                         values=(job.size_str, dur_txt,
                                 PROFILES[job.profile]["label"],
                                 job.status, ""))

    def remove_selected(self):
        for iid in self.tree.selection():
            self.tree.delete(iid)
        keep = set(self.tree.get_children())
        self.jobs = [j for j in self.jobs if str(id(j)) in keep]
        self._update_totals()

    def clear_queue(self):
        if self.running:
            messagebox.showwarning("در حال اجرا", "صف در حال پردازش است.",
                                   parent=self)
            return
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.jobs.clear()
        self._update_totals()

    def _popup_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
        menu = tk.Menu(self, tearoff=0)
        for k, v in PROFILES.items():
            menu.add_command(
                label=f"{v['label']}  ({k})",
                command=lambda k=k: self._set_row_profile(k))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_row_profile(self, key: str):
        for iid in self.tree.selection():
            for j in self.jobs:
                if str(id(j)) == iid:
                    j.profile = key
                    j.locked = True
                    self.tree.set(iid, "profile",
                                  PROFILES[key]["label"])

    def _sel_profile(self) -> str:
        txt = self.profile_var.get()
        return txt.split(" ")[0] if txt else "auto"

    def _redl_key(self) -> str:
        txt = self.redl_var.get()
        return txt.split(" ")[0] if txt else "medium"

    def _prio_key(self) -> str:
        txt = self.prio_var.get()
        return txt.split(" ")[0] if txt else "balanced"

    def _desc_refresh(self, *_):
        # برچسب «تنظیمات مؤثر»: همان اعدادی که واقعاً در دستور می‌روند —
        # شامل انتخاب دستی کاربر، جابه‌جایی سطح سختی و اولویت انکودر
        p = PROFILES[self._sel_profile()]
        eff = effective_settings(
            p, self._redl_key(),
            min_vmaf=self._num(self.vmaf_var.get()),
            preset=self._num(self.preset_var.get()),
            priority=self._prio_key())
        self.desc_lbl.config(
            text=f"{p['label']}: {p['desc']} — هدف VMAF "
                 f"{eff['target']:g} و XPSNR {eff['xpsnr_target']:g} "
                 f"(هر دو روی نمونه‌ها)، پرستیج مؤثر {eff['preset']}، "
                 f"{eff['samples']} نمونهٔ {eff['sample_duration']} "
                 f"| اولویت: {eff['priority_label']}")

    def _update_totals(self):
        n = len(self.jobs)
        total = sum(j.info.get("size", 0) for j in self.jobs)
        self.prog_lbl.config(text=f"{n} فایل | {human_size(total)}")

    # ---------- اجرای صف ----------

    def start(self):
        if self.running:
            return
        if not self.jobs:
            messagebox.showinfo("صف خالی", "اول فایل یا پوشه اضافه کنید.",
                                parent=self)
            return
        # پیش‌پرواز: ab-av1 و ffmpeg قبل از شروعِ صف بررسی شوند
        from farsicompress_core import find_ab_av1
        try:
            ab = find_ab_av1()
        except FileNotFoundError as e:
            messagebox.showerror("ab-av1 پیدا نشد", str(e), parent=self)
            return
        if shutil.which("ffmpeg") is None:
            messagebox.showerror(
                "ffmpeg پیدا نشد",
                "ffmpeg در PATH ویندوز نیست. نسخهٔ BtbN FFmpeg-Builds را نصب کنید "
                "و پوشهٔ bin آن را به PATH اضافه کنید، یا ffmpeg.exe را کنار "
                "برنامه بگذارید.", parent=self)
            return
        if shutil.which("ffprobe") is None:
            messagebox.showwarning(
                "ffprobe پیدا نشد",
                "ffprobe در PATH نیست. انکود انجام می‌شود اما پس‌بررسی‌ها "
                "(VFR/تعداد فریم) و اصلاح خودکار تایم‌استمپ غیرفعال "
                "می‌شوند. بستهٔ کامل ffmpeg (شامل ffprobe.exe) نصب کنید "
                "و پوشهٔ bin آن را به PATH اضافه کنید.", parent=self)
        # فضای دیسک: تقریبیِ لازم = ۳۰٪ حجم ورودی‌ها + ۲۰۰MB
        try:
            need = sum(j.path.stat().st_size for j in self.jobs) * 0.3 \
                + 200 * 1024 * 1024
            free = shutil.disk_usage(self.jobs[0].path.parent).free
            if free < need and not messagebox.askyesno(
                    "فضای دیسک کم",
                    f"فضای آزاد درایو خروجی: {free / 2**30:.1f} GB است؛ "
                    f"برای این صف حدود {need / 2**30:.1f} GB لازم "
                    "می‌شود. ادامه می‌دهید؟", parent=self):
                return
        except OSError:
            pass
        self._skip_existing = False
        if any(j.output_path(self.audio_var.get()).exists()
               for j in self.jobs):
            r = messagebox.askyesnocancel(
                "خروجی موجود",
                "برای بعضی فایل‌ها خروجی از قبل هست.\n\n"
                "بله = آن فایل‌ها رد شوند\n"
                "خیر = دوباره انکود و بازنویسی شوند\n"
                "لغو = کاری انجام نشود", parent=self)
            if r is None:
                return
            self._skip_existing = r
            if r:
                self.log("ℹ فایل‌های دارای خروجیِ قبلی رد می‌شوند "
                         "(برای انکود مجدد، خروجی قبلی را پاک کنید).")
        # اعمال پیش‌فرض نوع محتوا روی ردیف‌های بدون انتخاب دستی — این‌طوری
        # تغییرِ کمبوی پیش‌فرض بعد از افزودن فایل هم روی همان‌ها اثر می‌گذارد
        # و ستون «نوع محتوا» همیشه همان چیزی است که واقعاً استفاده می‌شود
        default_key = self._sel_profile()
        n_upd = 0
        for j in self.jobs:
            if j.locked:
                continue
            new_prof = (auto_detect_profile(j.info)
                        if default_key == "auto" else default_key)
            if new_prof != j.profile:
                j.profile = new_prof
                self.tree.set(str(id(j)), "profile",
                              PROFILES[new_prof]["label"])
                n_upd += 1
        if n_upd:
            self.log(f"پروفایل {n_upd} ردیفِ بدون انتخاب دستی بر اساس "
                     "پیش‌فرض به‌روز شد؛ برای قفل‌کردن یک ردیف روی آن "
                     "راست‌کلیک کنید.")
        self.running = True
        self.stop_flag = False
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.progress.config(maximum=len(self.jobs), value=0)
        threading.Thread(target=self._worker, daemon=True).start()

    def request_stop(self):
        self.stop_flag = True
        self.log("توقف درخواست شد؛ فایل جاری خاتمه می‌یابد…")
        try:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()
        except Exception:
            pass

    def _worker(self):
        try:
            for i, job in enumerate(self.jobs):
                if self.stop_flag:
                    break
                out = job.output_path(self.audio_var.get())
                if getattr(self, "_skip_existing", False) and out.exists():
                    # خروجی از قبل هست و کاربر «رد شدن» را انتخاب کرده است
                    self._msg_q.put(
                        f"↷ [{i+1}/{len(self.jobs)}] {job.path.name} — "
                        "رد شد (خروجی موجود است)")
                    job.status = "رد شد"
                    job.result = {"status": "skipped",
                                  "in_size": job.path.stat().st_size}
                    self._job_q.put(None)
                    continue
                self._msg_q.put(f"▶ [{i+1}/{len(self.jobs)}] {job.path.name}")
                self._job_q.put(job)

                from farsicompress_core import (find_ab_av1, build_cmd,
                                                encode_cmd, search_crf,
                                                dual_metric_search,
                                                effective_settings,
                                                vmaf_available,
                                                parse_line_phase,
                                                fix_video_pts)
                prof = PROFILES[job.profile]
                preset = self._num(self.preset_var.get())
                vmaf = self._num(self.vmaf_var.get())
                use_x = not vmaf_available()
                redl = self._redl_key()
                try:
                    ab = find_ab_av1()
                    eff = effective_settings(prof, redl, min_vmaf=vmaf,
                                             preset=preset,
                                             priority=self._prio_key(),
                                             use_xpsnr=use_x)
                    crf = None
                    if not use_x and dual_metric_search(ab):
                        self._msg_q.put(
                            f"🔬 جست‌وجوی دو-سنجه روی نمونه‌ها — هر کاندید "
                            f"CRF باید VMAF ≥ {eff['target']:g} و XPSNR ≥ "
                            f"{eff['xpsnr_target']:g} را هم‌زمان رد کند")

                        def _relay(line: str):
                            self._msg_q.put(line[-500:])
                            ph = parse_line_phase(line)
                            if ph:
                                self._msg_q.put(("__PHASE__", i, ph))

                        res = search_crf(job.path, prof, eff, ab_av1=ab,
                                         on_line=_relay,
                                         should_stop=lambda: self.stop_flag)
                        if not res:
                            # توقف حین جست‌وجوی نمونه‌ها
                            job.status = "متوقف"
                            job.result = {"status": "stopped"}
                            self._job_q.put(None)
                            continue
                        crf = res.get("crf")
                        if res.get("skip"):
                            # هیچ crf هر دو هدف را رد نکرد ⇒ انکودِ این
                            # منبع بی‌صرفه است (خروجی بزرگ‌تر از مبدأ)؛
                            # فایل رد می‌شود و اصل دست‌نخورده می‌ماند
                            self._msg_q.put(
                                "⛔ هیچ crf هدف‌ها را رد نکرد — فایل رد شد؛ "
                                "مبدأ دست‌نخورده ماند (سطح پایین‌تر را "
                                "امتحان کنید)")
                            job.status = "رد شد"
                            job.result = {"status": "skipped",
                                          "reason": "no_crf_meets_targets",
                                          "in_size": job.path.stat().st_size}
                            self._job_q.put(None)
                            continue
                        if crf is None:
                            self._msg_q.put(
                                "↩ ادامه با جست‌وجوی خودکار ab-av1 "
                                "(تک‌سنجهٔ VMAF)")
                    if crf is not None:
                        cmd = encode_cmd(job.path, out, crf, prof,
                                         preset=eff["preset"],
                                         acodec=self.audio_var.get(),
                                         ab_av1=ab)
                        self._msg_q.put(f"▶ انکود کامل در crf انتخابی {crf:g}")
                    else:
                        cmd = build_cmd(job.path, out, prof,
                                        preset=preset, min_vmaf=vmaf,
                                        acodec=self.audio_var.get(),
                                        ab_av1=ab,
                                        use_xpsnr=use_x,
                                        redownload=redl,
                                        priority=self._prio_key())
                    self._proc = subprocess.Popen(
                        cmd, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True,
                        errors="replace", cwd=str(out.parent))
                    if any(a.startswith("ac-bias=") for a in cmd):
                        self._msg_q.put(
                            "🧩 SVT-AV1 ≥ 4 شناسایی شد: "
                            + next(a for a in cmd if a.startswith("ac-bias="))
                            + " برای حفظ جزئیات فعال است")
                except OSError as e:
                    # مثلاً WinError 193: باینری مخصوص سیستم‌عامل دیگر
                    self._msg_q.put(
                        f"✖ اجرای ab-av1 ممکن نشد ({e}). اگر WinError 193 "
                        "دیدید یعنی فایل «ab-av1» کنار برنامه مخصوص لینوکس "
                        "است؛ فایل بدون پسوند را حذف و ab-av1.exe ویندوزی را "
                        "از github.com/alexheretic/ab-av1/releases بگذارید.")
                    job.status = "خطا"
                    job.result = {"status": "failed",
                                  "error": str(e)}
                    self._job_q.put(None)
                    continue

                for line in self._proc.stdout:
                    line = line.rstrip()
                    if not line:
                        continue
                    self._msg_q.put(line[-500:])
                    ph = parse_line_phase(line)
                    if ph:
                        self._msg_q.put(("__PHASE__", i, ph))
                rc = self._proc.wait()
                self._proc = None

                ok = out.exists() and out.stat().st_size > 0
                if ok and rc == 0:
                    # تراز PTS ویدیوی خروجی با مبدأ (شیفت priming صدای ماتروسکا)
                    try:
                        fix_video_pts(job.path, out,
                                      log_cb=lambda s: self._msg_q.put(s))
                    except Exception:
                        pass
                if self.stop_flag and not ok:
                    _rm(out)
                    job.status = "متوقف"
                    job.result = {"status": "stopped"}
                elif ok and rc == 0:
                    job.result = {
                        "in_size": job.path.stat().st_size,
                        "out_size": out.stat().st_size,
                    }
                    job.result["ratio_pct"] = round(
                        100 * job.result["out_size"] /
                        job.result["in_size"], 1)
                    # گارد حجم: خروجی از سقف سطح سختی گذشت ⇒ حذف؛ مبدأ می‌ماند
                    if (job.result["in_size"] > 0
                            and job.result["out_size"] * 100
                            > job.result["in_size"] * eff["max_pct"]):
                        _rm(out)
                        self._msg_q.put(
                            f"⛔ خروجی {job.result['ratio_pct']:g}٪ مبدأ شد — "
                            f"از سقف {eff['max_pct']}٪ سطح گذشت؛ حذف شد و "
                            "مبدأ دست‌نخورده ماند (این منبع با این تنظیمات "
                            "بی‌صرفه است)")
                        job.status = "رد شد"
                        job.result["status"] = "skipped"
                        job.result["reason"] = "size_cap"
                        self._job_q.put(None)
                        continue
                    job.status = "انجام شد"
                    # پس‌بررسی: VFR مبدأ و تعداد فریم خروجی
                    try:
                        if is_vfr(job.path):
                            job.result["vfr_source"] = True
                            self._msg_q.put(
                                "⚠ منبع VFR: در مقایسهٔ کنار‌به‌کنار "
                                "جابه‌جایی ظاهری طبیعی است؛ خود ویدیو سالم "
                                "است. با +/- در video-compare هم‌تراز کنید.")
                        # شمارش فریم پاس دیکودِ کامل است — فقط با تیک
                        # سنجش کیفیت؛ و مقایسهٔ واقعی با مبدأ
                        if self.quality_var.get():
                            fr = count_frames(out)
                            if fr:
                                job.result["out_frames"] = fr
                                want = round(job.info.get("fps", 0)
                                             * job.info.get("duration", 0))
                                if want and fr < want * 0.98:
                                    self._msg_q.put(
                                        f"⚠ افت فریم: خروجی {fr} فریم در "
                                        f"برابر {want} فریم مبدأ — انکود "
                                        "ناقص بوده است")
                    except Exception:
                        pass
                    # سنجش کیفیت واقعی (SSIM/PSNR/XPSNR) — معیار
                    # امن‌بودنِ حذف اصل
                    if self.quality_var.get():
                        self._msg_q.put(
                            f"… سنجش کیفیت (SSIM/PSNR/XPSNR) "
                            f"{job.path.name} …")
                        try:
                            q = quality_check(out, job.path)
                            if q.get("ssim") is not None:
                                job.result["ssim"] = q["ssim"]
                            if q.get("psnr") is not None:
                                job.result["psnr"] = q["psnr"]
                            if q.get("xpsnr") is not None:
                                job.result["xpsnr"] = q["xpsnr"]
                            self._msg_q.put(
                                f"ℹ کیفیت {job.path.name}: "
                                f"SSIM {q.get('ssim', '؟')}"
                                + (f" / PSNR {q['psnr']:.1f}dB"
                                   if q.get("psnr") is not None else "")
                                + (f" / XPSNR {q['xpsnr']:.1f}"
                                   if q.get("xpsnr") is not None else ""))
                        except Exception:
                            pass
                else:
                    _rm(out)
                    job.status = "خطا"
                    job.result = {"status": "failed", "rc": rc}
                self._job_q.put(None)
        finally:
            self._msg_q.put("__DONE__")

    def _poll_queue(self):
        try:
            while True:
                msg = self._msg_q.get_nowait()
                if msg == "__DONE__":
                    self._finish()
                    self.after(200, self._poll_queue)
                    return
                if isinstance(msg, tuple) and msg and msg[0] == "__PHASE__":
                    self._update_phase(msg[1], msg[2])
                    continue
                if msg.startswith("▶ ["):
                    # شروع فایل جدید: ریست فاز/نوار
                    self._last_phase = {}
                    self.file_bar.config(value=0)
                self.log(msg)
        except queue.Empty:
            pass
        # به‌روزرسانی ردیف‌های تمام‌شده
        try:
            while True:
                job = self._job_q.get_nowait()
                if job is not None:
                    continue
                # None = پایان یک job؛ وضعیت صف را بازخوانی کن
                self._refresh_rows()
                self.progress.step(1)
                self.file_bar.config(value=0)
                self.prog_lbl.config(
                    text=f"{int(self.progress['value'])} از "
                    f"{len(self.jobs)}")
        except queue.Empty:
            pass
        self.after(200, self._poll_queue)

    def _update_phase(self, idx: int, ph: dict):
        """به‌روزرسانی زندهٔ نوار درصد فایل جاری و برچسب مرحله."""
        # فاز/نمونه بدون درصد فقط برچسب را تازه می‌کند، نوار را نه
        self._last_phase = {
            **(getattr(self, "_last_phase", None) or {}), **ph}
        merged = self._last_phase
        pct = merged.get("pct")
        if pct is None:
            pct = self.file_bar["value"]
        self.file_bar.config(value=min(pct, 100))
        n = len(self.jobs)
        txt = f"فایل {idx + 1}/{n} — {pct:.0f}٪"
        if merged.get("phase") == "search":
            sc, st = merged.get("sample_cur"), merged.get("sample_tot")
            txt += f" (جست‌وجوی CRF؛ نمونه {sc}/{st}، CRF {merged.get('crf')})"
        elif merged.get("phase") == "final":
            txt += " (انکود نهایی)"
        elif merged.get("phase") == "vmaf":
            txt += " (سنجش کیفیت نمونه)"
        if merged.get("eta"):
            txt += f" — ~{int(merged['eta'])}s"
        self.prog_lbl.config(text=txt)

    def _refresh_rows(self):
        for j in self.jobs:
            iid = str(id(j))
            res = ""
            if j.result and "ratio_pct" in j.result:
                saved = j.result.get("in_size", 0) - j.result.get("out_size", 0)
                res = (f"{human_size(j.result['in_size'])} ← "
                       f"{human_size(j.result['out_size'])} "
                       f"({j.result['ratio_pct']}٪؛ صرفه‌جویی "
                       f"{human_size(saved)})")
            qtxt = ""
            if j.result.get("ssim") is not None:
                qtxt = f"SSIM {j.result['ssim']:.4f}"
                if j.result.get("psnr") is not None:
                    qtxt += f" / {j.result['psnr']:.1f}dB"
            if j.result.get("xpsnr") is not None:
                qtxt += (" / XPSNR {:.1f}".format(j.result["xpsnr"])
                         if qtxt else
                         f"XPSNR {j.result['xpsnr']:.1f}")
            self.tree.set(iid, "status", j.status)
            self.tree.set(iid, "quality", rtl(qtxt) if qtxt else "")
            self.tree.set(iid, "result", rtl(res) if res else "")

    def _finish(self):
        self.running = False
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        done = sum(1 for j in self.jobs if j.status == "انجام شد")
        self._refresh_rows()
        saved = sum(j.result.get("in_size", 0) - j.result.get("out_size", 0)
                    for j in self.jobs if j.result.get("out_size"))
        self.status_lbl.config(
            text=f"پایان: {done} از {len(self.jobs)} فایل فشرده شد؛ "
                 f"صرفه‌جویی {human_size(saved)}")
        self.log(f"■ پایان کار — {done} فایل، صرفه‌جویی {human_size(saved)}")

    @staticmethod
    def _num(s: str):
        try:
            return float(s) if s else None
        except ValueError:
            return None

    def log(self, s: str):
        self.log_txt.insert("end", s + "\n")
        self.log_txt.see("end")


def _rm(p: Path):
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
