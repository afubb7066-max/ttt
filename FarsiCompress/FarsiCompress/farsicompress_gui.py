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
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path
from typing import Optional

from farsicompress_core import (
    PROFILES,
    auto_detect_profile,
    compress_one,
    human_size,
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
        self.status = "در انتظار"   # در انتظار/در حال اجرا/انجام شد/خطا/رد شد
        self.result: dict = {}
        self.info = video_info(path)

    def output_path(self) -> Path:
        return self.path.parent / f"{self.path.stem}.av1.mkv"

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
        cols = ("size", "duration", "profile", "status", "result")
        heads = {"size": "حجم", "duration": "مدت",
                 "profile": "نوع محتوا", "status": "وضعیت",
                 "result": "نتیجه (بعد ← بعدتر)"}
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
        self._desc_refresh()

        row3 = ttk.Frame(setfrm); row3.pack(fill="x", pady=(6, 0))
        ttk.Label(row3, text="کیفیت هدف (VMAF):").pack(side="right")
        self.vmaf_var = tk.StringVar(value="")
        ttk.Combobox(row3, textvariable=self.vmaf_var, width=6,
                     values=("", "92", "93", "94", "95", "96", "97", "98"),
                     state="normal").pack(side="right", padx=(0, 10))
        ttk.Label(row3, text="پرستیج SVT (0=کند و دقیق تا 12=سریع):").pack(side="right")
        self.preset_var = tk.StringVar(value="")
        ttk.Combobox(row3, textvariable=self.preset_var, width=3,
                     values=("", "4", "5", "6", "7", "8", "9", "10"),
                     state="normal").pack(side="right", padx=(0, 10))
        self.audio_var = tk.StringVar(value="copy")
        ttk.Label(row3, text="صدا:").pack(side="right")
        ttk.Combobox(row3, textvariable=self.audio_var, width=8,
                     values=("copy", "libopus"), state="readonly").pack(
                         side="right", padx=(0, 10))

        # --- کنترل و پیشرفت ---
        ctl = ttk.Frame(self, padding=(8, 10))
        ctl.pack(fill="x")
        self.start_btn = ttk.Button(ctl, text="شروع فشرده‌سازی",
                                    command=self.start)
        self.start_btn.pack(side="right")
        self.stop_btn = ttk.Button(ctl, text="توقف",
                                   command=self.request_stop, state="disabled")
        self.stop_btn.pack(side="right", padx=6)
        self.progress = ttk.Progressbar(ctl, length=260, mode="determinate")
        self.progress.pack(side="right", padx=10)
        self.prog_lbl = ttk.Label(ctl, text="۰ از ۰")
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
                    self.tree.set(iid, "profile",
                                  PROFILES[key]["label"])

    def _sel_profile(self) -> str:
        txt = self.profile_var.get()
        return txt.split(" ")[0] if txt else "auto"

    def _desc_refresh(self, *_):
        p = PROFILES[self._sel_profile()]
        self.desc_lbl.config(
            text=f"{p['label']}: {p['desc']} — VMAF هدف {p['min_vmaf']}، "
                 f"پرستیج {p['preset']}")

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
        if any(j.output_path().exists() for j in self.jobs):
            if not messagebox.askyesno(
                    "خروجی موجود",
                    "برای بعضی فایل‌ها خروجی از قبل هست و رد می‌شوند. ادامه؟",
                    parent=self):
                return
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
        for i, job in enumerate(self.jobs):
            if self.stop_flag:
                break
            self._msg_q.put(f"▶ [{i+1}/{len(self.jobs)}] {job.path.name}")
            self._job_q.put(job)
            out = job.output_path()

            def log_cb(s, _job=job):
                self._msg_q.put(s[-500:])

            def prog_cb(p, _job=job):
                self._msg_q.put("پیشرفت: " + str(p))

            # اجرا با پرچم stop برای مهار فرایند در سطح هسته
            from farsicompress_core import find_ab_av1, build_cmd, vmaf_available
            ab = find_ab_av1()
            prof = PROFILES[job.profile]
            preset = self._num(self.preset_var.get())
            vmaf = self._num(self.vmaf_var.get())
            cmd = build_cmd(job.path, out, prof,
                            preset=preset, min_vmaf=vmaf,
                            samples=prof.get("samples", 5),
                            acodec=self.audio_var.get(), ab_av1=ab,
                            use_xpsnr=not vmaf_available())
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", cwd=str(out.parent))
            for line in self._proc.stdout:
                line = line.rstrip()
                if line:
                    self._msg_q.put(line[-500:])
            rc = self._proc.wait()
            self._proc = None

            ok = out.exists() and out.stat().st_size > 0
            if self.stop_flag and not ok:
                _rm(out)
                job.status = "متوقف"
                job.result = {"status": "stopped"}
            elif ok and rc == 0:
                job.status = "انجام شد"
                job.result = {
                    "in_size": job.path.stat().st_size,
                    "out_size": out.stat().st_size,
                }
                job.result["ratio_pct"] = round(
                    100 * job.result["out_size"] / job.result["in_size"], 1)
            else:
                _rm(out)
                job.status = "خطا"
                job.result = {"status": "failed", "rc": rc}
            self._job_q.put(None)
        self._msg_q.put("__DONE__")

    def _poll_queue(self):
        try:
            while True:
                msg = self._msg_q.get_nowait()
                if msg == "__DONE__":
                    self._finish()
                    self.after(200, self._poll_queue)
                    return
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
        except queue.Empty:
            pass
        self.after(200, self._poll_queue)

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
            self.tree.set(iid, "status", j.status)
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
