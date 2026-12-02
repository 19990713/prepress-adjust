#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
印前调整 2.0 —— 图形界面（Tkinter 版）
====================================================
双击本文件即可打开窗口，无需拖拽命令行参数。

功能与「印前调整2.0.py」完全一致：
  1. 添加 PDF 文件或文件夹；
  2. A3/A4 页面：合并成一个 PDF（输出到来源子目录的上一级），可选转蓝图 / 转蓝图红章 / 原色；
     不合并时这些页按单页输出，颜色开关照样生效；
  3. 非 A3/A4 页面：拆分输出到 _拆分后 目录，可自动旋转成竖版（默认开，界面可关）；
  4. 所有文件保留签名外观、去除签名控件（扁平化）；
  5. 可加粗过细的线（低于最小宽度的线统一加粗，更粗的线不变）；
  6. 可加粗过细的字（常规体及更细的字体统一伪加粗，加粗/黑体不变）；
  7. 可统一页面尺寸：所有图纸等比缩放居中到同一标准尺寸（A0~A4），多余部分补白边；
     统一后只有目标尺寸是 A3/A4 才合并，A0/A1/A2 逐页输出；
     旋转也按统一后的尺寸判断（目标 A0~A2 不是 A3/A4，缩完照旧转竖版；目标 A3/A4 不转）；
  8. 源文件夹不做任何修改，所有输出（合并 + 拆分）都写入 _拆分后 目录。

依赖：PyMuPDF + numpy（缺了会在启动时用国内镜像自动安装）；tkinter 为 Python 自带；
      tkinterdnd2 可选（同样自动装，装不上只是不能拖拽）。
"""

import importlib.util
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_PATH = SCRIPT_DIR / "印前调整2.0.py"

# ===== 依赖自举 =====
# 首次运行/换台机器时第三方库可能不全。核心要的 PyMuPDF 与 numpy 缺任何一个都跑不起来；
# tkinterdnd2 只影响拖拽，没有它一切照常，只是不能用拖放添加文件。
# 一律走**国内镜像**：默认源在国内下 PyMuPDF（约 20MB）经常几分钟甚至超时。
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"

REQUIRED_PACKAGES = (
    ("fitz", "PyMuPDF"),          # (导入名, pip 名)
    ("numpy", "numpy"),
)
OPTIONAL_PACKAGES = (
    ("tkinterdnd2", "tkinterdnd2"),
)


def _can_import(name):
    """能不能导入这个名字。装完包后重新 import 即可生效：site-packages 已在 sys.path 上。"""
    try:
        __import__(name)
        return True
    except ImportError:
        return False


def _pip_install(package):
    """装一个包：先走国内镜像，失败再退回默认源（镜像抽风时不至于装不上）。

    几个参数都是为了「断网时别像卡死」：pip 默认要重试 5 次、每次连接超时 15s，一个源
    就能磨掉一两分钟，而一次启动最多要装 3 个包 × 2 个源——真断网时界面一动不动好几分钟。
    `--no-input` 是防 pip 弹交互提示：pythonw 下没有控制台，一旦它要问什么就永远等下去。
    """
    for extra in (["-i", PIP_MIRROR], []):
        try:
            subprocess.check_call(
                [sys.executable, "-m", "pip", "install", "-q", "--no-input",
                 "--disable-pip-version-check", "--retries", "1", "--timeout", "20"]
                + extra + [package],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False


class _InstallSplash:
    """装依赖时顶一个极小窗口。

    pythonw 下没有控制台，装 PyMuPDF 这种几十 MB 的包要静默几十秒，看着像卡死。
    纯尽力而为：任何一步失败都吞掉、继续装——有窗口只是锦上添花，把包装上才是正事。
    只在真有东西要装时才建（见 ensure_dependencies），依赖齐全时这窗口压根不出现。
    """

    def __init__(self):
        self.root = None
        try:
            self.root = tk.Tk()
            self.root.title("印前调整 2.0")
            self.root.resizable(False, False)
            self.root.attributes("-topmost", True)
            self.label = tk.Label(self.root, padx=26, pady=20, justify="left")
            self.label.pack()
            self.root.update()
        except Exception:
            self.root = None

    def show(self, text):
        if self.root is None:
            return
        try:
            self.label.config(text=text)
            self.root.update()          # 不泵事件循环的话标签根本画不出来
        except Exception:
            pass

    def close(self):
        if self.root is None:
            return
        try:
            self.root.destroy()
        except Exception:
            pass
        self.root = None


def ensure_dependencies():
    """启动前把关：缺的依赖用国内镜像自动装，返回「必需但没装上」的 [(导入名, pip 名)]。"""
    todo = [(i, p) for i, p in REQUIRED_PACKAGES + OPTIONAL_PACKAGES if not _can_import(i)]
    if not todo:
        return []
    required = {i for i, _ in REQUIRED_PACKAGES}
    failed = []
    splash = _InstallSplash()
    try:
        for idx, (import_name, pip_name) in enumerate(todo, 1):
            splash.show(f"首次运行，正在安装依赖（{idx}/{len(todo)}）：{pip_name}\n"
                        f"走国内镜像，请稍候…")
            if not (_pip_install(pip_name) and _can_import(import_name)):
                if import_name in required:   # 可选的那个装不上不算失败
                    failed.append((import_name, pip_name))
    finally:
        splash.close()
    return failed


def load_core():
    """加载核心逻辑模块（印前调整2.0.py）。所需依赖已由 ensure_dependencies() 备齐。"""
    if not CORE_PATH.exists():
        raise FileNotFoundError(
            f"找不到核心脚本：\n{CORE_PATH}\n\n请把本前端与「印前调整2.0.py」放在同一目录。"
        )
    import fitz                      # 必需依赖，ensure_dependencies() 已确保能导入

    spec = importlib.util.spec_from_file_location("yinqian_core", str(CORE_PATH))
    core = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(core)
    except SystemExit as e:
        # 核心缺依赖时用 SystemExit 报错（这样命令行/拖拽路径不会打一整段回溯，只显示
        # 那几行提示）。这里转成普通异常，好让启动失败对话框把提示原样弹出来。
        raise ImportError(str(e)) from None
    core.fitz = fitz
    return core


def get_dnd():
    """启用拖拽支持（tkinterdnd2）；不可用则返回 None。缺包已由 ensure_dependencies 装过。"""
    try:
        from tkinterdnd2 import TkinterDnD, DND_FILES
        return TkinterDnD, DND_FILES
    except ImportError:
        return None


def make_app_icon(master, size=32):
    """生成一个简洁的『蓝图文档』图标，替代默认的 Tk 羽毛图标。"""
    img = tk.PhotoImage(master=master, width=size, height=size)
    blue = "#16449B"    # 蓝图蓝
    white = "#FFFFFF"
    img.put(blue, to=(0, 0, size, size))        # 全蓝背景
    img.put(white, to=(6, 3, 27, 30))           # 白色页面
    for y in range(3, 11):                      # 右上折角
        for x in range(30 - y, 28):
            img.put(blue, to=(x, y, x + 1, y + 1))
    for x1, y1, x2, y2 in ((10, 13, 21, 15), (10, 18, 23, 20), (10, 23, 16, 25)):
        img.put(blue, to=(x1, y1, x2, y2))      # 文字行
    return img


class QueueLogger:
    """把 print 输出重定向到队列，供界面日志区显示。"""

    def __init__(self, q):
        self.q = q

    def write(self, s):
        if not s:
            return
        # 去掉彩色 emoji（Unicode 补充平面字符），避免 Tk 文本框显示为方框
        s = "".join(c for c in s if ord(c) <= 0xFFFF)
        if s:
            self.q.put(("log", s))

    def flush(self):
        pass


class App:
    def __init__(self, root, core, dnd=None):
        self.root = root
        self.core = core
        self.dnd = dnd  # (TkinterDnD, DND_FILES) 或 None

        # 线程间通信队列 + 输出重定向
        self.q = queue.Queue()
        sys.stdout = QueueLogger(self.q)
        sys.stderr = QueueLogger(self.q)

        self.paths = []       # 已添加的文件/文件夹完整路径
        self.running = False
        self.total_pages = 0  # 进度条：总页数 / 已完成页数（只在主线程累加）
        self.done_pages = 0

        self._set_icon()
        self._build_ui()
        self._setup_dnd()

    def _set_icon(self):
        """设置窗口图标：优先用同目录 icon.ico，否则用内置蓝图文档图标。"""
        try:
            ico = SCRIPT_DIR / "icon.ico"
            if ico.exists():
                self.root.iconbitmap(str(ico))
                return
        except Exception:
            pass
        try:
            self._icon = make_app_icon(self.root)
            self.root.iconphoto(True, self._icon)
        except Exception:
            pass

    # ---------------- UI ----------------
    def _build_ui(self):
        self.root.title("印前调整 2.0")
        # 居中显示。只写 "760x740"（不带 +x+y）时位置交给窗口管理器决定，实测会跑到屏幕
        # 很偏的地方；这里自己按屏幕尺寸算。屏幕矮的时候把高度压下来，别让标题栏顶出屏幕。
        w, h = 760, 740
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        h = min(h, sh - 80)
        self.root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - 20)}")
        self.root.minsize(640, 560)

        tk.Label(
            self.root,
            text="印前调整 2.0 —— PDF 拆分 · 转蓝图 · 合并",
            font=("Microsoft YaHei", 13, "bold"),
        ).pack(anchor="w", padx=10, pady=(10, 5))

        hint = ("支持拖拽文件/文件夹到本窗口，或点击下方按钮选择"
                if self.dnd else "点击下方按钮选择要处理的文件/文件夹")
        tk.Label(self.root, text=hint, font=("Microsoft YaHei", 9), fg="#666").pack(
            anchor="w", padx=10
        )

        # 选项区
        opt = ttk.LabelFrame(self.root, text="处理选项")
        opt.pack(fill="x", padx=10, pady=5)
        # 「合并」与「颜色」是两组独立开关：合并只管 A3/A4 页要不要合成一份，
        # 颜色只管那些页画成什么样（原色 / 蓝图 / 蓝图红章，两个颜色开关互斥）。
        self.var_merge_a3a4 = tk.BooleanVar(value=True)
        self.var_blueprint = tk.BooleanVar(value=False)
        self.var_red_seal = tk.BooleanVar(value=False)
        self.var_thicken_lines = tk.BooleanVar(value=False)
        self.var_thicken_text = tk.BooleanVar(value=False)
        # 加粗强度档位（只作用于「加粗线条」）：轻 0.08 / 标准 0.10 / 明显 0.13 mm
        self.var_thicken_level = tk.StringVar(
            value=getattr(self.core, "THICKEN_LEVEL_DEFAULT", "标准"))
        # 尺寸对齐只对「会被合并」的页生效，默认开（与核心 SNAP_A3A4_TO_STANDARD 一致）；
        # 没勾「合并 A3/A4」时这个复选框会被置灰（见 _update_snap_state）
        self.var_snap_size = tk.BooleanVar(value=True)
        # 统一页面尺寸：所有图纸等比缩放居中到同一个标准尺寸（A0~A4），贴合后多余部分
        # 就是白边。只有目标尺寸是 A3/A4 才合并 PDF，A0/A1/A2 缩好后逐页输出。
        self.var_unify = tk.BooleanVar(value=False)
        self.var_unify_size = tk.StringVar(value=getattr(self.core, "UNIFY_TARGET_SIZE", "A3"))
        # 自动旋转：非 A3/A4 页转竖版（横版左旋 90°、竖版再转 180°），默认开（与核心一致）。
        # 关掉后页面保持原方向，尺寸对齐/加粗/转蓝图照旧。
        self.var_auto_rotate = tk.BooleanVar(
            value=bool(getattr(self.core, "ENABLE_AUTO_ROTATE", True)))

        # 第一行：合并 + 颜色（两组独立开关；颜色内部互斥，红章是蓝图的变体）
        row1 = ttk.Frame(opt)
        row1.pack(fill="x", padx=2, pady=(2, 0))
        self.merge_btn = ttk.Checkbutton(
            row1, text="合并 A3/A4", variable=self.var_merge_a3a4,
            command=self._on_merge_toggle)
        self.merge_btn.pack(side="left", padx=12, pady=6)
        ttk.Checkbutton(row1, text="转蓝图", variable=self.var_blueprint,
                        command=self._on_blueprint_toggle).pack(side="left", padx=12, pady=6)
        ttk.Checkbutton(row1, text="转蓝图红章", variable=self.var_red_seal,
                        command=self._on_red_seal_toggle).pack(side="left", padx=12, pady=6)
        self.color_hint = ttk.Label(row1, text="", font=("Microsoft YaHei", 8),
                                    foreground="#888")
        self.color_hint.pack(side="left", padx=(0, 8), pady=6)


        # 第二行：与颜色/合并模式无关的独立选项（尺寸对齐只对合并的页生效）
        row2 = ttk.Frame(opt)
        row2.pack(fill="x", padx=2, pady=(0, 0))
        self.snap_btn = ttk.Checkbutton(
            row2, text="合并时对齐标准 A3/A4 尺寸", variable=self.var_snap_size)
        self.snap_btn.pack(side="left", padx=12, pady=6)
        self.rotate_btn = ttk.Checkbutton(
            row2, text="自动旋转图纸（横版转竖版）", variable=self.var_auto_rotate,
            command=self._update_unify_hint)
        self.rotate_btn.pack(side="left", padx=12, pady=6)

        # 第三行：统一页面尺寸（所有图纸缩到同一个标准尺寸）
        row3 = ttk.Frame(opt)
        row3.pack(fill="x", padx=2, pady=(0, 0))
        self.unify_btn = ttk.Checkbutton(
            row3, text="统一页面尺寸", variable=self.var_unify,
            command=self._update_unify_state)
        self.unify_btn.pack(side="left", padx=12, pady=6)
        self.unify_combo = ttk.Combobox(
            row3, textvariable=self.var_unify_size, width=5, state="disabled",
            values=getattr(self.core, "UNIFY_TARGET_CHOICES", ("A0", "A1", "A2", "A3", "A4")),
        )
        self.unify_combo.pack(side="left", padx=(0, 8), pady=6)
        self.unify_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_unify_state())
        self.unify_hint = ttk.Label(row3, text="", font=("Microsoft YaHei", 8),
                                    foreground="#888")
        self.unify_hint.pack(side="left", pady=6)
        self._update_unify_state()

        # 第四行：加粗（强度只作用于「加粗线条」，单独占一行免得跟对齐/统一尺寸挤成一团；
        # 用户这批图是 CAD 零宽线 + 转曲文字，这一档同时决定字有多粗，所以要显眼）
        row4 = ttk.Frame(opt)
        row4.pack(fill="x", padx=2, pady=(0, 0))
        ttk.Checkbutton(row4, text="加粗线条（过细的线）", variable=self.var_thicken_lines,
                        command=self._update_thicken_state).pack(side="left", padx=12, pady=6)
        self.thicken_combo = ttk.Combobox(
            row4, textvariable=self.var_thicken_level, width=4, state="disabled",
            values=tuple(getattr(self.core, "THIN_LINE_PRESETS",
                                 {"轻": 0.08, "标准": 0.10, "明显": 0.13})),
        )
        self.thicken_combo.pack(side="left", padx=(0, 4), pady=6)
        self.thicken_combo.bind("<<ComboboxSelected>>",
                                lambda _e: self._update_thicken_state())
        self.thicken_hint = ttk.Label(row4, text="", font=("Microsoft YaHei", 8),
                                      foreground="#888")
        self.thicken_hint.pack(side="left", padx=(0, 14), pady=6)
        ttk.Checkbutton(row4, text="加粗字体（过细的字）", variable=self.var_thicken_text).pack(
            side="left", padx=12, pady=6)

        self._update_snap_state()
        self._update_color_hint()
        self._update_thicken_state()

        # 固定处理说明（旋转已经独立成复选框，不再列在这里，免得看起来是关不掉的）
        default_hint = ("固定处理：扁平化签名（保留外观、移除控件） · "
                        "拆分为单页 · "
                        "尺寸识别与命名")
        ttk.Label(opt, text=default_hint, font=("Microsoft YaHei", 8), foreground="#888").pack(
            anchor="w", padx=14, pady=(0, 4))

        # 按钮区
        btns = ttk.Frame(self.root)
        btns.pack(fill="x", padx=10, pady=5)
        ttk.Button(btns, text="＋ 添加文件", command=self.add_files).pack(side="left", padx=4)
        ttk.Button(btns, text="＋ 添加文件夹", command=self.add_folder).pack(side="left", padx=4)
        ttk.Button(btns, text="移除选中", command=self.remove_selected).pack(side="left", padx=4)
        ttk.Button(btns, text="清空列表", command=self.clear_list).pack(side="left", padx=4)
        self.stat_btn = ttk.Button(btns, text="图纸统计", command=self.show_stats, state="disabled")
        self.stat_btn.pack(side="left", padx=4)

        # 文件列表
        list_frame = ttk.Frame(self.root)
        list_frame.pack(fill="both", expand=True, padx=10, pady=5)
        self.listbox = tk.Listbox(list_frame, selectmode="extended", font=("Microsoft YaHei", 10))
        lsb = ttk.Scrollbar(list_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=lsb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")

        # 进度条
        prog_frame = ttk.Frame(self.root)
        prog_frame.pack(fill="x", padx=10, pady=5)
        self.progress = ttk.Progressbar(prog_frame, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True)
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(prog_frame, textvariable=self.status_var, width=18, anchor="e").pack(
            side="right", padx=6
        )

        # 开始按钮
        self.start_btn = ttk.Button(self.root, text="开始处理", command=self.start)
        self.start_btn.pack(pady=6)

        # 日志区
        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log_text = tk.Text(log_frame, height=10, font=("Microsoft YaHei", 9), wrap="word")
        tsb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=tsb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        tsb.pack(side="right", fill="y")
        self.log_text.config(state="disabled")

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------------- 选项互斥 / 联动 ----------------
    def _refresh_mode_states(self):
        """合并 / 颜色任一变动后，刷新受影响的置灰与灰字。"""
        self._update_snap_state()
        self._update_color_hint()
        self._update_unify_hint()

    def _on_merge_toggle(self):
        self._refresh_mode_states()

    def _on_blueprint_toggle(self):
        # 红章是蓝图的变体，两个不能同时开；这里只跟彼此互斥，不影响「合并」
        if self.var_blueprint.get():
            self.var_red_seal.set(False)
        self._refresh_mode_states()

    def _on_red_seal_toggle(self):
        if self.var_red_seal.get():
            self.var_blueprint.set(False)
        self._refresh_mode_states()

    def _update_color_hint(self):
        """颜色开关右边的灰字：直接说清这批 A3/A4 页会画成什么样。"""
        if self.var_red_seal.get():
            text = "A3/A4 转蓝图，红章/红笔保留原色"
        elif self.var_blueprint.get():
            text = "A3/A4 转蓝图（蓝色）"
        else:
            text = "不勾颜色 = 保留原色"
        self.color_hint.config(text=text)

    def _update_snap_state(self):
        """不勾「合并 A3/A4」时「对齐标准尺寸」无意义（A3/A4 是原样单页输出），置灰。

        只是置灰、**不改勾选值**：回头再勾上合并，用户原来的选择还在。
        开了「统一页面尺寸」也置灰——统一尺寸已经把所有页缩到目标尺寸，对齐是它的
        子集，两个都开着只会缩两遍（核心那边也是走统一就不再对齐）。
        """
        usable = bool(self.var_merge_a3a4.get()) and not self.var_unify.get()
        self.snap_btn.config(state="normal" if usable else "disabled")

    def _update_thicken_state(self):
        """加粗强度下拉只在勾「加粗线条」时可用，旁边标出该档对应的目标线宽。

        强度只作用于细线加粗：用户这批图是 CAD 零宽线 + 转曲文字，字粗完全跟着线宽
        走，所以这一档同时决定了「字有多粗」。不勾加粗时置灰但仍显示数值，
        免得回头勾上才发现选错了档。
        """
        on = bool(self.var_thicken_lines.get())
        mm = self.core.thin_line_min_mm(self.var_thicken_level.get())
        self.thicken_combo.config(state="readonly" if on else "disabled")
        self.thicken_hint.config(text=f"{mm:.2f}mm" if on else f"{mm:.2f}mm（未启用）")

    def _update_rotate_state(self):
        """「统一尺寸 + 目标 A3/A4」时所有页本来就不会转，勾不勾一样，置灰。

        只置灰、不改勾选值（与 _update_snap_state 同一套做法）。没开统一尺寸时旋转按
        原始尺寸判断，非 A3/A4 页照转；目标 A0/A1/A2 时缩完也要转，这两种情况都得能勾。
        """
        no_effect = self.var_unify.get() and self.var_unify_size.get() in getattr(
            self.core, "UNIFY_MERGE_SIZES", ("A3", "A4"))
        self.rotate_btn.config(state="disabled" if no_effect else "normal")

    def _update_unify_state(self):
        """统一尺寸的目标下拉框只在勾选时可用，并把「会不会合并」直接写在旁边。

        目标尺寸与合并选项共同决定合不合并（A3/A4 才合并，A0/A1/A2 一律逐页输出），
        规则在核心 UNIFY_MERGE_SIZES 里，界面上用一句灰字提示出来，免得用户以为勾了
        合并却没合成。
        """
        on = bool(self.var_unify.get())
        self.unify_combo.config(state="readonly" if on else "disabled")
        self._update_unify_hint()
        self._update_snap_state()
        self._update_rotate_state()

    def _update_unify_hint(self):
        """刷新统一尺寸右侧那句灰字：不勾时说明功能、勾上后说明实际会发生什么。"""
        tgt = self.var_unify_size.get()
        mergeable = tgt in getattr(self.core, "UNIFY_MERGE_SIZES", ("A3", "A4"))
        merge_on = bool(self.var_merge_a3a4.get())
        if not self.var_unify.get():
            text = "勾选后：所有图纸缩到同一尺寸（等比缩放、多余补白边）"
        elif mergeable and merge_on:
            text = f"缩放居中补白边；{tgt} 属 A3/A4，不旋转，按文件夹合并"
        elif mergeable:
            text = f"缩放居中补白边；{tgt} 属 A3/A4，不旋转，未勾合并则逐页输出"
        elif self.var_auto_rotate.get():
            text = f"缩放居中补白边；{tgt} 非 A3/A4，缩后按该尺寸规则转竖版、逐页输出"
        else:
            text = f"缩放居中补白边；{tgt} 非 A3/A4，自动旋转已关闭，缩后保持原方向、逐页输出"
        self.unify_hint.config(text=text)

    def _update_stat_btn(self):
        """根据列表是否有内容，启用/禁用图纸统计按钮。"""
        self.stat_btn.config(state="normal" if self.paths else "disabled")

    # ---------------- 图纸统计 ----------------
    def show_stats(self):
        """统计当前导入列表中所有 PDF 的图纸尺寸及数量，弹窗显示。"""
        if not self.paths:
            return

        # 收集所有 PDF 文件路径（展开文件夹）
        pdf_files = []
        for p in self.paths:
            pp = Path(p)
            if pp.is_file() and pp.suffix.lower() == ".pdf":
                pdf_files.append(pp)
            elif pp.is_dir():
                for pdf in self.core.sorted_pdfs(pp):
                    pdf_files.append(pdf)

        # 去重（保留顺序）
        seen = set()
        unique = []
        for f in pdf_files:
            if f not in seen:
                seen.add(f)
                unique.append(f)
        pdf_files = unique

        if not pdf_files:
            messagebox.showinfo("图纸统计", "未找到任何 PDF 文件。")
            return

        # 读取每页尺寸并统计
        core = self.core
        size_stats = {}   # {尺寸名: 页数}
        total_pages = 0
        pdf_count = 0
        errors = 0

        for pdf_path in pdf_files:
            try:
                doc = core.fitz.open(str(pdf_path))
                pdf_count += 1
                for page in doc:
                    mb = page.mediabox
                    w_mm = mb.width * core.PT_TO_MM
                    h_mm = mb.height * core.PT_TO_MM
                    name, _ = core.get_standard_size_name(w_mm, h_mm)
                    size_stats[name] = size_stats.get(name, 0) + 1
                    total_pages += 1
                doc.close()
            except Exception as e:
                errors += 1
                self.append_log(f"统计读取失败 {pdf_path.name}: {e}\n")

        if total_pages == 0:
            messagebox.showinfo("图纸统计", "未能读取到任何页面数据。")
            return

        # 尺寸排序：A4 最前 → 小到大 → 其他
        _SIZE_ORDER = {
            "A4": 0, "A5": 1, "B5": 2, "B4": 3,
            "A3": 4, "B3": 5, "A2": 6, "B2": 7,
            "A1": 8, "B1": 9, "A0": 10, "B0": 11,
        }
        def sort_key(name):
            base = name.replace("加长", "").rstrip("+")
            is_ext = "加长" in name or name.endswith("+")
            return _SIZE_ORDER.get(base, 99) + (0.5 if is_ext else 0)

        sorted_stats = sorted(size_stats.items(), key=lambda x: sort_key(x[0]))

        # 构建统计文本
        lines = [f"PDF 文件数：{pdf_count}    总页数：{total_pages}"]
        if errors:
            lines.append(f"读取失败：{errors} 个文件")
        lines.append("")
        lines.append(f"{'尺寸':<10}{'页数':>6}{'占比':>8}")
        lines.append("─" * 26)
        for name, count in sorted_stats:
            pct = count / total_pages * 100
            lines.append(f"{name:<10}{count:>6}{pct:>7.1f}%")

        # 弹窗显示
        win = tk.Toplevel(self.root)
        win.title("图纸统计")
        win.resizable(False, False)
        win.grab_set()
        # 居中于主窗口
        win.update_idletasks()
        w, h = win.winfo_width(), win.winfo_height()
        x = self.root.winfo_x() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
        win.geometry(f"+{x}+{y}")

        txt = tk.Text(win, font=("Consolas", 11), width=30, height=len(lines) + 2,
                      padx=10, pady=10)
        txt.insert("1.0", "\n".join(lines))
        txt.config(state="disabled")
        txt.pack()

        btn_frame = ttk.Frame(win)
        btn_frame.pack(pady=(0, 10))
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack()

    # ---------------- 列表操作 ----------------
    def add_files(self):
        files = filedialog.askopenfilenames(
            title="选择 PDF 文件", filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")]
        )
        for f in files:
            if f and f not in self.paths:
                self.paths.append(f)
                self.listbox.insert("end", Path(f).name)
        self.status_var.set(f"已添加 {len(self.paths)} 项")
        self._update_stat_btn()

    def add_folder(self):
        folder = filedialog.askdirectory(title="选择文件夹")
        if folder and folder not in self.paths:
            self.paths.append(folder)
            self.listbox.insert("end", f"[文件夹] {Path(folder).name}")
        self.status_var.set(f"已添加 {len(self.paths)} 项")
        self._update_stat_btn()

    def remove_selected(self):
        sel = list(self.listbox.curselection())
        for i in reversed(sel):
            self.listbox.delete(i)
            del self.paths[i]
        self.status_var.set(f"已添加 {len(self.paths)} 项")
        self._update_stat_btn()

    def clear_list(self):
        self.listbox.delete(0, "end")
        self.paths.clear()
        self.status_var.set("就绪")
        self._update_stat_btn()

    # ---------------- 拖拽 ----------------
    def _setup_dnd(self):
        if not self.dnd:
            return
        _, DND_FILES = self.dnd
        for widget in (self.root, self.listbox):
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self.on_drop)
                widget.dnd_bind("<<DropEnter>>", self.on_drop_enter)
                widget.dnd_bind("<<DropLeave>>", self.on_drop_leave)
            except Exception:
                pass

    def on_drop_enter(self, event):
        self.status_var.set("松开鼠标即可添加文件/文件夹...")
        return getattr(event, "action", "copy")

    def on_drop_leave(self, event):
        self.status_var.set(f"已添加 {len(self.paths)} 项")
        return getattr(event, "action", "copy")

    def on_drop(self, event):
        try:
            items = self.root.tk.splitlist(event.data)
        except Exception:
            try:
                items = [event.data]
            except Exception:
                return
        added = 0
        for it in items:
            it = (it or "").strip().strip('"').strip("'")
            if not it:
                continue
            p = Path(it)
            if any(p == Path(x) for x in self.paths):
                continue
            if p.is_dir():
                self.paths.append(it)
                self.listbox.insert("end", f"[文件夹] {p.name}")
                added += 1
            elif p.is_file() and p.suffix.lower() == ".pdf":
                self.paths.append(it)
                self.listbox.insert("end", p.name)
                added += 1
        self.status_var.set(
            f"已添加 {len(self.paths)} 项" + (f"（本次 +{added}）" if added else "")
        )
        self._update_stat_btn()

    # ---------------- 日志 / 进度 ----------------
    def append_log(self, s):
        self.log_text.config(state="normal")
        self.log_text.insert("end", s)
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _refresh_progress(self):
        self.progress.config(maximum=max(1, self.total_pages))
        self.progress["value"] = self.done_pages
        self.status_var.set(f"处理进度：{self.done_pages}/{self.total_pages}")

    def poll_queue(self):
        # 页数只在这里（主线程）累加：工作线程并行回调，若在回调里直接 += 会丢更新。
        # 每轮把本次排空到的页数一次性累加、只刷新一次控件，避免逐页重画。
        advanced = 0
        done_msg = None
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.append_log(item[1])
                elif kind == "total":
                    self.total_pages = item[1]
                    self.done_pages = 0
                    self._refresh_progress()
                elif kind == "page":
                    advanced += 1
                elif kind == "done":
                    done_msg = item[1]
                    break
        except queue.Empty:
            pass

        if advanced:
            self.done_pages += advanced
            self._refresh_progress()

        if done_msg is not None:
            if self.total_pages:
                self.done_pages = self.total_pages   # 结束时进度条落满
                self._refresh_progress()
            self.running = False
            self.start_btn.config(state="normal")
            if done_msg:
                messagebox.showinfo("完成", done_msg)
            return

        if self.running:
            self.root.after(80, self.poll_queue)

    # ---------------- 启动处理 ----------------
    def start(self):
        if self.running:
            return
        if not self.paths:
            messagebox.showwarning("提示", "请先添加要处理的 PDF 文件或文件夹。")
            return

        self.core.ENABLE_BLUEPRINT = bool(self.var_blueprint.get())
        self.core.ENABLE_BLUEPRINT_RED_SEAL = bool(self.var_red_seal.get())
        self.core.MERGE_A3A4 = bool(self.var_merge_a3a4.get())
        self.core.ENABLE_THICKEN_LINES = bool(self.var_thicken_lines.get())
        self.core.ENABLE_THICKEN_TEXT = bool(self.var_thicken_text.get())
        # 强度档位 → 细线加粗目标宽度（核心 thin_line_min_mm 负责映射，未知档位退回默认）
        self.core.THIN_LINE_MIN_MM = self.core.thin_line_min_mm(self.var_thicken_level.get())
        self.core.SNAP_A3A4_TO_STANDARD = bool(self.var_snap_size.get())
        self.core.ENABLE_AUTO_ROTATE = bool(self.var_auto_rotate.get())
        self.core.UNIFY_PAGE_SIZE = bool(self.var_unify.get())
        self.core.UNIFY_TARGET_SIZE = self.var_unify_size.get()

        self.running = True
        self.start_btn.config(state="disabled")
        self.append_log("开始处理...\n")
        threading.Thread(target=self._worker, daemon=True).start()
        self.root.after(80, self.poll_queue)

    def _worker(self):
        try:
            self._process_all()
        except Exception as e:
            self.q.put(("log", f"\n程序发生错误：{e}\n{traceback.format_exc()}\n"))
            self.q.put(("done", f"出错：{e}"))

    def _process_all(self):
        core = self.core
        paths = [Path(p) for p in self.paths]

        folders = [p for p in paths if p.is_dir()]
        file_args = [p for p in paths if p.is_file() and p.suffix.lower() == ".pdf"]

        # 构建任务（与核心脚本 main() 一致）
        tasks = []
        for folder in folders:
            output_root = folder.parent / f"{folder.name}_拆分后"
            for pdf in core.sorted_pdfs(folder):
                if core.is_merge_output_name(pdf.stem):
                    continue
                rel_path = pdf.relative_to(folder)
                out_dir = output_root / rel_path.parent
                # 与核心 main() 一致：合并件放到来源子目录的上一级
                # （顶层 PDF 的 rel_path.parent.parent 折叠成 '.'，落回 output_root）
                merge_target = output_root / rel_path.parent.parent
                tasks.append((pdf, out_dir, pdf.parent, merge_target))
        for pdf_file in file_args:
            # 与核心脚本 main() 一致：每个 PDF 独立成组，输出到 {PDF名}_拆分后
            out_dir = pdf_file.parent / f"{pdf_file.stem}_拆分后"
            tasks.append((pdf_file, out_dir, pdf_file, out_dir))

        seen = set()
        unique = []
        for t in tasks:
            if t[0] not in seen:
                seen.add(t[0])
                unique.append(t)
        tasks = unique

        if not tasks:
            self.q.put(("log", "未找到任何可处理的 PDF 文件。\n"))
            self.q.put(("done", "没有可处理的文件"))
            return

        groups = {}
        for pdf, out_dir, src_dir, merge_target in tasks:
            groups.setdefault(src_dir, []).append((pdf, out_dir, merge_target))

        self.q.put(("log", f"共发现 {len(tasks)} 个 PDF 文件待处理。\n"))
        # 颜色与合并是两条独立的线：颜色说「画成什么样」，合并说「要不要合成一份」
        if core.ENABLE_BLUEPRINT_RED_SEAL:
            color_desc = "转蓝图红章（红章/红笔保留原色）"
        elif core.ENABLE_BLUEPRINT:
            color_desc = "转蓝图"
        else:
            color_desc = "原色"
        if core.UNIFY_PAGE_SIZE:
            tgt = core.unify_target_name()
            self.q.put(("log", f"  · 统一尺寸：所有图纸等比缩放居中到 {tgt}，"
                               f"贴合后多余部分补白边；\n"))
            if tgt not in core.UNIFY_MERGE_SIZES:
                self.q.put(("log", f"  · 合并：目标尺寸不是 {'/'.join(core.UNIFY_MERGE_SIZES)}，"
                                   f"不合并，逐页输出到 '_拆分后' 目录（{color_desc}）；\n"))
            elif core.MERGE_A3A4:
                self.q.put(("log", f"  · 合并：目标尺寸是 {tgt}，缩放后按文件夹合并"
                                   f"（{color_desc}），源文件保留；\n"))
            else:
                self.q.put(("log", f"  · 合并：未勾合并，缩放后逐页输出到 '_拆分后' 目录"
                                   f"（{color_desc}）；\n"))
            # 旋转按「缩放后的尺寸」判断：目标 A3/A4 一律不转，其余缩完照旧转竖版
            if not core.ENABLE_AUTO_ROTATE:
                self.q.put(("log", "  · 旋转：已关闭，缩放后页面保持原方向；\n"))
            elif tgt in core.UNIFY_MERGE_SIZES:
                self.q.put(("log", f"  · 旋转：目标 {tgt} 属 A3/A4，一律不旋转；\n"))
            else:
                self.q.put(("log", f"  · 旋转：按缩放后的 {tgt} 走旋转规则（横版转竖版、竖版再转 180°）；\n"))
        elif core.MERGE_A3A4:
            self.q.put(("log", f"  · A3/A4：{color_desc}并按文件夹合并，源文件保留；\n"))
        else:
            self.q.put(("log", f"  · A3/A4：{color_desc}，按单页拆分输出；\n"))
        if not core.UNIFY_PAGE_SIZE and core.SNAP_A3A4_TO_STANDARD and core.MERGE_A3A4:
            self.q.put(("log", "  · 尺寸对齐：要合并的 A3/A4 页等比缩放居中到标准尺寸"
                               "（加长页保持原样）；\n"))
        if not core.UNIFY_PAGE_SIZE:
            if core.ENABLE_AUTO_ROTATE:
                self.q.put(("log", "  · 非 A3/A4：仅旋转，拆分输出到 '_拆分后' 目录。\n"))
            else:
                self.q.put(("log", "  · 非 A3/A4：不旋转（保持原方向），拆分输出到 '_拆分后' 目录。\n"))
        if core.ENABLE_THICKEN_LINES:
            self.q.put(("log", f"  · 加粗线条：强度「{self.var_thicken_level.get()}」，"
                               f"低于 {core.THIN_LINE_MIN_MM:.2f}mm 的线统一加粗到该宽度；\n"))
        if core.ENABLE_THICKEN_TEXT:
            self.q.put(("log", f"  · 加粗字体：常规体及更细（≤{core.THICKEN_TEXT_MAX_WEIGHT}）的文字统一伪加粗；\n"))
        # 预扫描总页数，只用于确定进度条上限；推进靠核心按「页」回调
        total_pages = 0
        for pdf, _out_dir, _src_dir, _merge_target in tasks:
            try:
                doc = core.fitz.open(str(pdf))
                pc = len(doc)
                doc.close()
            except Exception:
                pc = 1
            total_pages += pc

        self.q.put(("total", total_pages))

        for src_dir, files in groups.items():
            merge_target = files[0][2]  # 组内所有文件共享同一合并输出目录

            # 并行处理本组的所有文件（结果按原顺序返回，合并时保持页面顺序）
            # 用 page_cb 而非 progress_cb：后者按「文件」回调，单个多页文件只会跳一次
            file_pairs = [(pdf, out_dir) for pdf, out_dir, _mt in files]
            merge_docs = core.process_files_parallel(
                file_pairs, page_cb=lambda: self.q.put(("page",)))

            merge_doc = core.fitz.open()
            for md in merge_docs:
                if md is not None and len(md) > 0:
                    base = len(merge_doc)
                    # 与核心 main() 一致：insert_pdf 只搬页面不搬 catalog 的 /AcroForm，
                    # 且会把**源**文档的 /Fields 清空，所以字段清单必须在 insert_pdf 之前取
                    af_src = core._snapshot_acroform(md)
                    merge_doc.insert_pdf(md)
                    core._add_acroform(merge_doc, *core._carry_acroform(
                        md, merge_doc, [(k, base + k) for k in range(len(md))], af_src))
                if md is not None:
                    md.close()

            # 合并该目录的 A3/A4：只输出一份，放到来源子目录的上一级
            if len(merge_doc) > 0:
                # 文件夹模式按子文件夹命名；拖入 PDF 文件模式按 PDF 文件名命名
                # 命名逻辑统一走核心的 merge_output_name()，两边不再各写一份
                base_name = src_dir.name if src_dir.is_dir() else src_dir.stem
                merge_name = core.merge_output_name(base_name, merge_doc)
                if merge_target is None:
                    merge_target = src_dir.parent / f"{src_dir.name}_拆分后"
                merge_target.mkdir(parents=True, exist_ok=True)
                merge_path = core._unique_path(merge_target / merge_name)
                try:
                    merge_doc.save(merge_path, garbage=4, deflate=True, deflate_images=True)
                    self.q.put(("log", f"  已合并 {len(merge_doc)} 页 A3/A4 -> {merge_path}\n"))
                except Exception as e:
                    self.q.put(("log", f"  合并失败 {merge_name}: {e}\n"))
            merge_doc.close()

        self.q.put(("log", "\n全部处理完成！\n"))
        self.q.put(("done", "全部处理完成"))

    # ---------------- 关闭 ----------------
    def on_close(self):
        if self.running:
            if not messagebox.askyesno("提示", "正在处理中，确定要退出吗？"):
                return
        self.root.destroy()


def main():
    missing = ensure_dependencies()
    if missing:
        pip_names = " ".join(p for _, p in missing)
        raise ImportError(
            f"缺少依赖：{'、'.join(p for _, p in missing)}\n\n"
            f"已尝试自动安装但失败，请手动执行下面的命令后重试：\n\n"
            f"    pip install {pip_names} -i {PIP_MIRROR}\n\n"
            f"（注意要用本程序所在的解释器：{sys.executable}）"
        )
    core = load_core()
    dnd = get_dnd()
    if dnd:
        root = dnd[0].Tk()
    else:
        root = tk.Tk()
    App(root, core, dnd)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("印前调整 2.0 启动失败", str(e))
            root.destroy()
        except Exception:
            print(e)
        sys.exit(1)
