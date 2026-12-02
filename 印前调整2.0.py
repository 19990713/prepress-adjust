
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
PDF 拆分工具 - 自动旋转 + 尺寸识别 + 转蓝图 + 加粗细线/细字 + 合并（PyMuPDF版）
功能：
  1. 将多页 PDF 拆分为单页 PDF
  2. 自动旋转横向页面（A3/A4 除外，开关 ENABLE_AUTO_ROTATE，默认开）
  3. 识别标准图纸尺寸（A/B系列，支持加长）
  4. 文件名格式："原文件名_页码_尺寸.pdf"
  5. A3/A4 图纸：可选合并成一个 PDF（输出到来源子目录的上一级），颜色可选原色/转蓝图/转蓝图红章，
     两个开关互相独立（不合并时颜色照样生效，逐页输出）；源文件夹不做任何修改
  6. 非 A3/A4 图纸：拆分输出到 "_拆分后" 目录（按需自动旋转）
  7. 所有文件保留图章/签名外观，去除签名控件（扁平化）
  8. 可加粗过细的线（低于最小宽度的线统一加粗到最小宽度，更粗的线不变）
  9. 可加粗过细的文字（常规体及更细的字统一伪加粗，加粗/黑体保持不变）
 10. 可统一页面尺寸：所有图纸等比缩放居中到同一标准尺寸（A0~A4），多余部分补白边；
     统一后只有目标尺寸是 A3/A4 才合并 PDF，A0/A1/A2 逐页输出；
     旋转也按「统一后的尺寸」判断（目标 A0~A2 不是 A3/A4，缩完照旧转竖版；目标 A3/A4 不转）
使用方法：
  将 PDF 文件或文件夹拖拽到此脚本图标上运行。
"""

import sys
import re
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

# 让 Windows 控制台能正常显示中文/emoji（GBK 控制台会因 emoji 报 UnicodeEncodeError）
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# numpy 是**硬依赖**：位图着色与红章判定都是逐像素的，纯 Python 循环一张 1190x794 的图
# 就要 0.7s、整页扫描件（几千万像素）十几秒；向量化的那份是同一套判据，实测快 12~16 倍。
# PyMuPDF 自己并不依赖 numpy（`md.requires("pymupdf")` 是 None），所以它必须显式安装。
# 前端（印前调整2.0_前端.pyw）启动时会自动用国内镜像补装缺失的依赖；这里是命令行/拖拽
# 路径，装不上只能自己动手——所以给一条能照抄的命令，而不是甩一个 ModuleNotFoundError
# 回溯（拖到 .py 图标上运行时控制台一闪就没，用户看不到回溯里写了什么）。
#
# 用 SystemExit 而不是 raise ImportError：后者会打一整段回溯，把真正有用的那行冲掉。
# 前端加载核心时会把它转成 ImportError 弹对话框（见 load_core）。
try:
    import numpy as _np
except ImportError:
    raise SystemExit(
        "❌ 缺少 numpy 库，本工具需要它。\n"
        "   请任选一条命令安装后重试（前端会自动装，命令行/拖拽需要手动）：\n"
        "     pip install numpy -i https://pypi.tuna.tsinghua.edu.cn/simple\n"
        "     pip install numpy\n"
    )

# ===== 尺寸识别常量 =====
PT_TO_MM = 0.352778
TOLERANCE_MM = 5
EXTEND_THRESHOLD_MM = 20

STANDARD_SIZES = {
    "A0": (841, 1189),
    "A1": (594, 841),
    "A2": (420, 594),
    "A3": (297, 420),
    "A4": (210, 297),
    "A5": (148, 210),
    "B0": (1000, 1414),
    "B1": (707, 1000),
    "B2": (500, 707),
    "B3": (353, 500),
    "B4": (250, 353),
    "B5": (176, 250),
}

def get_standard_size_name(width_mm, height_mm):
    short_side = min(width_mm, height_mm)
    long_side = max(width_mm, height_mm)

    # 第一轮：严格容差匹配（短边偏差 ≤ TOLERANCE_MM）
    candidates = []
    for name, (sw, sl) in STANDARD_SIZES.items():
        short_diff = abs(short_side - sw)
        if short_diff <= TOLERANCE_MM:
            long_diff = long_side - sl
            candidates.append((name, sw, sl, short_diff, long_diff))

    if candidates:
        candidates.sort(key=lambda x: abs(x[4]))
        best_name, best_sw, best_sl, best_short_diff, best_long_diff = candidates[0]
        if best_long_diff <= EXTEND_THRESHOLD_MM and best_long_diff >= -TOLERANCE_MM:
            return best_name, "精确匹配"
        elif best_long_diff > EXTEND_THRESHOLD_MM:
            return f"{best_name}加长", "加长"
        else:
            return best_name, "非标准(长边偏短)"

    # 第二轮：比例容差匹配（短边偏差 ≤ 5%，处理实际打印偏差）
    for name, (sw, sl) in STANDARD_SIZES.items():
        short_diff_pct = abs(short_side - sw) / sw
        if short_diff_pct <= 0.05:
            long_diff = long_side - sl
            if long_diff >= -TOLERANCE_MM:
                if long_diff > EXTEND_THRESHOLD_MM:
                    return f"{name}加长", "加长"
                else:
                    return name, "精确匹配"

    # 第三轮：最近似短边兜底（同样检查加长）
    min_short_diff = float('inf')
    best = None
    for name, (sw, sl) in STANDARD_SIZES.items():
        short_diff = abs(short_side - sw)
        if short_diff < min_short_diff:
            min_short_diff = short_diff
            best = (name, sw, sl, short_diff, long_side - sl)
    if best is None:
        return "其他", "非标准"

    best_name, best_sw, best_sl, best_short_diff, best_long_diff = best
    if best_long_diff > EXTEND_THRESHOLD_MM:
        return f"{best_name}加长", "加长"
    return best_name, "近似匹配"

# ===== 颜色模式（独立开关，与「合并」互不影响）=====
# 两个开关互斥（红章是转蓝图的一种变体，只是多一层「红不刷蓝」）；都不勾就是原色。
# 作用范围仍是 A3/A4 页（开统一尺寸时是所有页）：不合并时这些页按单页输出、该转的蓝照转。
ENABLE_BLUEPRINT = True              # A3/A4 图纸转蓝图（蓝色）
ENABLE_BLUEPRINT_RED_SEAL = False    # 转蓝图红章：和普通转蓝图一样只处理 A3/A4，但保留签名/红章颜色不变
BLUEPRINT_RED_SEAL_KEEP_RED = True   # 红章模式下检测到红色（红章/红笔批注/红版图纸）就保留原色，不刷成蓝

# ===== 合并 =====
# 只决定「A3/A4 页要不要合成一份」，与颜色模式完全独立：合并的页可以是原色/蓝图/蓝图红章，
# 不合并时哪怕是蓝图也逐页输出（文件名不带颜色标记，与统一尺寸下逐页输出的口径一致）。
MERGE_A3A4 = True                    # A3/A4 图纸按文件夹合并成一个 PDF（输出到来源子目录的上一级）
BLUEPRINT_BLUE = (22, 68, 155)       # 蓝图蓝 #16449B
BLUEPRINT_BACKGROUND = (255, 255, 255)  # 背景保持的颜色（通常为白色）
BLUEPRINT_DPI = 300                  # 栅格化回退时的输出分辨率
BLUEPRINT_MERGE_SUFFIX = "蓝图"   # 合并输出文件名的颜色后缀（尺寸 A3/A4/A4+A3 动态生成）
BLUEPRINT_RED_SEAL_SUFFIX = "蓝图红章"  # 转蓝图红章模式合并输出文件名的颜色后缀（尺寸动态生成）
PLAIN_MERGE_PREFIX = "合并"       # 原色合并（不转蓝图）输出文件名的前缀，后接尺寸标签

# ===== 细线加粗配置 =====
# 目标值只取 0.10mm：用户这批竣工图的线条几乎全是 CAD 导出的「零宽线」（0 w 与 0.004mm），
# 而且**文字是转曲矢量**（整页 4.6 万个 l/m 线段算子、无真实文字对象），字粗完全由这里的
# 线宽决定 —— 描边多宽字就多粗。实测同一段正文：0.35mm（原值）笔画粘连、「目」「景」的
# 字腔被填满；0.18 已接近粗体；0.13 明显加粗；0.10 是「极细 → 清晰常规字」的最小一档，
# 既保住可读性又不改变图面轻重。真要更重的线再往上调 0.13/0.18。
ENABLE_THICKEN_LINES = False          # 加粗过细的线（只加粗低于最小宽度的线，更粗的线不变）
THIN_LINE_MIN_MM = 0.10              # 细线最小宽度（mm），低于此宽度的线统一加粗到此宽度

# 界面「加粗强度」下拉的档位：档名 → 细线最小宽度(mm)。
# 刻意只给三档：这批片子是 CAD 零宽线 + 转曲文字，字粗完全跟着线宽走（见上），
# 0.08 已经很轻、0.13 肉眼就是「明显加粗」，中间再细分反而难选。
# 命令行/拖拽模式不做选择，直接用 THIN_LINE_MIN_MM（即「标准」档）。
THIN_LINE_PRESETS = {"轻": 0.08, "标准": 0.10, "明显": 0.13}
THICKEN_LEVEL_DEFAULT = "标准"


def thin_line_min_mm(level=None):
    """按界面档位名取细线最小宽度（mm）；None 或未知档位退回 THIN_LINE_MIN_MM。"""
    if level is None:
        return THIN_LINE_MIN_MM
    return THIN_LINE_PRESETS.get(level, THIN_LINE_MIN_MM)

# ===== 细字加粗配置 =====
ENABLE_THICKEN_TEXT = False           # 加粗过细的文字（常规体及更细的字体统一伪加粗）
THICKEN_TEXT_MAX_WEIGHT = 400        # 粗细等级阈值：usWeightClass <= 400（Regular 及更细）视为「过细」
# 描边宽度 w = 字号 × 比例，描边居中在字形轮廓上，所以笔画总增粗 ≈ 该值。
# 0.05（原值）对 3mm 字就是 0.15mm，笔画近乎翻倍，看着像 Regular 直接跳 Bold；
# 0.025 约等于「Regular → Medium」，只补一点分量，细笔画仍分得清。
# 注意：只对**带真实文字对象**的图纸生效；文字已转曲的图纸靠 THIN_LINE_MIN_MM 控粗细。
THICKEN_TEXT_STROKE_RATIO = 0.025    # 伪加粗描边宽度 = 字号 × 此比例（可调）

# ===== 并行处理配置 =====
MAX_WORKERS = 0   # 并行处理线程数：1 = 串行；2~8 = 并行；0 = 自动（取 CPU 核数）


def is_a3a4(size_name):
    """判断尺寸是否为 A3/A4（含加长）。"""
    return size_name.startswith(("A3", "A4"))


# ===== 自动旋转 =====
# 非 A3/A4 页自动转成竖版（横版左旋 90°、竖版再转 180°）；关掉后保持页面原来的方向，
# 只做拆分/缩放/加粗/转蓝图。界面上「自动旋转图纸」复选框对应的就是这个开关。
ENABLE_AUTO_ROTATE = True

# ===== 对齐标准 A3/A4 尺寸（仅「需要合并」的页）=====
SNAP_A3A4_TO_STANDARD = True   # 合并前把 A3/A4 页缩放并居中到标准尺寸（见 snap_page_to_standard_size）

def should_snap_to_standard(size_name, match_kind):
    """这一页要不要对齐到标准 A3/A4 尺寸。

    只把「加长」放过去：长边超出标准 >20mm，硬缩成标准会把图压变形。
    第三轮「最近似短边兜底」命中的（"近似匹配"）**要**对齐——实测「氦气厂房」的图纸目录
    221.90×305.86mm 就是 A4 带 12mm 出血（约 +5.7%），刚好超过第二轮 5% 的容差，掉进
    兜底那轮；不放行的话合并件里就留一页非标准 A4，用户看到的就是「对齐失效」。
    兜底那轮的短边判定区间很窄（A4 拿 230~273.5mm、A3 拿 273.5~325mm），最坏也就缩
    8~9%，不会把一张图缩没一半。
    """
    return size_name in ("A3", "A4") \
        and match_kind in ("精确匹配", "非标准(长边偏短)", "近似匹配")


# ===== 统一页面尺寸（所有图纸缩放到同一个标准尺寸）=====
UNIFY_PAGE_SIZE = False          # 统一页面尺寸：不分原尺寸，全部等比缩放居中到 UNIFY_TARGET_SIZE
UNIFY_TARGET_SIZE = "A3"         # 目标尺寸（界面下拉框的默认值）
UNIFY_TARGET_CHOICES = ("A0", "A1", "A2", "A3", "A4")   # 界面下拉框的可选项
# 只有目标尺寸是 A3/A4 才合并 PDF；A0/A1/A2 缩好后逐页输出（用户明确要求）
UNIFY_MERGE_SIZES = ("A3", "A4")


def unify_target_name():
    """当前「统一尺寸」目标名，非法值退回 A3（常量可能被界面/命令行写坏）。

    认的是 STANDARD_SIZES 的键，所以 B 系列也能用（界面只列 A0~A4，命令行可自选）。
    """
    t = str(UNIFY_TARGET_SIZE or "").strip().upper()
    return t if t in STANDARD_SIZES else "A3"


def _scale_annot_rects(page, s, dx, dy):
    """把页面上所有注释的 /Rect（与 /QuadPoints）按同一个变换缩放。

    注释外观是「/BBox → /Rect」映射绘制的，所以只改 /Rect 就能让图章、签名、图框
    跟着内容一起缩放——实测 测试01 的 305 个 /Stamp 在 s=0.5 下渲染出来的红章
    归一化 bbox 与缩放前完全一致。凡是有 /Rect 的注释（含 /Link、/Popup、没扁平化
    掉的 /Widget）都得改，否则它们会留在原坐标上、跟缩放后的内容错位。
    /QuadPoints（高亮/下划线这类标记注释的四个角点）与 /Rect 平行，规则相同：偶数位
    是 x、奇数是 y，所以两者能共用一套映射。**/InkList 这类嵌套点数组没管**——图纸
    里基本不出现，真出现了也只是那一处笔迹位置偏一点。

    用 xref 直接读写而不是 page.annots()：后者对每条注释都是 O(n) 的链表查找，
    一页 305 条注释要 146ms（见 _page_annot_xrefs）。
    """
    doc = page.parent
    try:
        xrefs = [it[0] for it in page.annot_xrefs()]
    except Exception:
        # 旧版 PyMuPDF 返回格式不同的退路（本机 1.28 返回 (xref, type, name)）
        xrefs = [a.xref for a in page.annots()]
    for x in xrefs:
        for key in ("Rect", "QuadPoints"):
            kind, val = doc.xref_get_key(x, key)
            if kind != "array":
                continue                # 没有这个键 / 写成了间接引用：宁可不动也不要写坏
            try:
                nums = [float(t) for t in val.strip("[]").split()]
            except ValueError:
                continue
            out = [v * s + (dx if i % 2 == 0 else dy) for i, v in enumerate(nums)]
            doc.xref_set_key(x, key, "[%s]" % " ".join("%.4f" % v for v in out))


def _scale_page_to_box(page, target_w, target_h):
    """把页面内容等比缩放并居中到 target_w×target_h 的新框里。返回是否真的改了。

    这是「对齐标准尺寸」与「统一页面尺寸」共用的底座，只负责几何，不管目标尺寸怎么定。
    做法是把缩放矩阵放进内容流开头（`q s 0 0 s dx dy cm`，**只写这一小段**，见下），
    再按同一个变换改注释的 /Rect——**不能用 page.set_mediabox() 一步搞定**：它只换框、
    内容一动不动（实测内容还留在原坐标上），所以必须自己在内容流里缩放。
    比例保持不变：s = min(目标宽/原宽, 目标高/原高)，两个方向各自居中，既不拉伸也不
    裁切；s 也可以 > 1（统一尺寸时把 A4 放大到 A1），照样只按短边贴合、另一边留白。
    """
    doc = page.parent
    mb = page.mediabox                                       # 不受 /Rotate 影响
    w, h = mb.width, mb.height
    if w <= 0 or h <= 0:
        return False
    s = min(target_w / w, target_h / h)
    if abs(s - 1.0) < 1e-6 and abs(mb.x0) < 1e-6 and abs(mb.y0) < 1e-6 \
            and abs(w - target_w) < 0.05 and abs(h - target_h) < 0.05:
        return False                                         # 已经是目标尺寸：一个字节都不动
    # 目标框的坐标原点在左下，所以先按 s 缩放、再把原 mediabox 的原点（可能不是 0）
    # 归零，最后加上居中留白
    dx = (target_w - w * s) / 2.0 - mb.x0 * s
    dy = (target_h - h * s) / 2.0 - mb.y0 * s
    # 内容平衡时才追加 Q：内容里万一多一个 Q，它会去弹 wrap_contents 加的那一层，
    # 而不是把我们的缩放弹掉（弹掉就会让后面的内容突然不缩放了）
    if not page.is_wrapped:
        page.wrap_contents()                                 # 实测渲染逐像素不变
    xrefs = page.get_contents()
    if xrefs:                                                # 空页（没有内容流）只换框即可
        # 变换写成**两个独立的小流**夹住原内容（/Contents = [q…, 原内容…, Q]），而不是
        # 把原内容拼进一大条流再 update_stream：后者要把整条内容流重新 deflate 一遍，
        # 实测 测试01 一页 1.4MB 单这一步就 240ms（占整个 snap 的 8 成），而原内容
        # 一个字节都不用读、不用写。多段 /Contents 本来就是这套代码的常态——
        # thicken_lines / thicken_text / _recolor_stream_to_blue 都是 read_contents()
        # 拼起来改完再整体写回 xrefs[0]、其余段清空，所以我们的 q… 与 Q 会被一起
        # 拼进去、原样留在新流里，不会被丢掉（尾部那个 \n 是给拼接分隔符兜底的：
        # read_contents() 用的是空格，原内容末字节万一不是空白就会和 Q 粘成一个 token）。
        tf = doc.get_new_xref()
        doc.update_object(tf, "<<>>")
        doc.update_stream(tf, ("q %.8f 0 0 %.8f %.6f %.6f cm\n" % (s, s, dx, dy)).encode("latin-1"))
        end = doc.get_new_xref()
        doc.update_object(end, "<<>>")
        doc.update_stream(end, b"\nQ\n")
        # ⚠️ 引用数组必须写成「N 0 R」：xref_set_key 是按 PDF 语法解析这个字符串的，
        # 写成 "[351 3]" 在 PDF 里是**两个整数**而不是两个对象——实测 get_contents()
        # 会返回 [0, 0]、read_contents() 拿到空内容，整条流水线的内容流全空。
        doc.xref_set_key(page.xref, "Contents",
                         "[%d 0 R %s %d 0 R]" % (tf, " ".join("%d 0 R" % x for x in xrefs), end))
    _scale_annot_rects(page, s, dx, dy)
    target = fitz.Rect(0, 0, target_w, target_h)
    page.set_mediabox(target)
    if doc.xref_get_key(page.xref, "CropBox")[0] != "null":
        page.set_cropbox(target)                             # 有 CropBox 就一起换，免得框不一致
    return True


def snap_page_to_standard_size(page, size_name):
    """把页面的 MediaBox 对齐到标准 A3/A4，内容等比缩放后居中。返回是否真的改了。

    方向跟着原 MediaBox 走：横版缩进横版纸、竖版缩进竖版纸。短边偏小（比如 297×300
    被认成 A3）时 s 会是 1，只把框换成标准尺寸、内容原地居中，不会硬放大——合并文件
    里留一点白边，好过把图硬拉大。
    """
    short_mm, long_mm = STANDARD_SIZES[size_name]           # 表里存的是 (短边, 长边)
    mb = page.mediabox                                       # 不受 /Rotate 影响
    if mb.width >= mb.height:                                # 横版：长边给宽
        return _scale_page_to_box(page, long_mm / PT_TO_MM, short_mm / PT_TO_MM)
    return _scale_page_to_box(page, short_mm / PT_TO_MM, long_mm / PT_TO_MM)


def unify_page_to_size(page, size_name):
    """把页面等比缩放居中到指定标准尺寸（A0~A4），贴合后多出来的地方就是白边。

    与 snap_page_to_standard_size 的差别只有三点：
      ① 目标尺寸由用户选，不看原图是不是 A3/A4；原图比目标大就缩小、比目标小就放大，
         输出页面正好是目标尺寸——「所有图纸都统一」的语义全在这里；
      ② 方向跟着**显示方向**走（考虑 /Rotate）：横版图放进横版纸、竖版图放进竖版纸，
         否则一张横向长边图塞进竖向纸里会被缩成一条。注意旋转是在统一**之后**才做的
         （按目标尺寸决定，见 process_pdf），所以这里看到的永远是页面的原始显示方向；
      ③ 不判断 should_snap_to_standard：连「A1加长」「认不出的尺寸」也一并统一，
         否则合并文件里还会冒出几张尺寸不一样的页。
    """
    short_mm, long_mm = STANDARD_SIZES[size_name]
    mb = page.mediabox
    rot = page.rotation % 360
    if rot in (90, 270):                                     # 显示宽高与 MediaBox 相反
        disp_w, disp_h = mb.height, mb.width
    else:
        disp_w, disp_h = mb.width, mb.height
    if disp_w >= disp_h:                                     # 横版：长边给宽
        target_w, target_h = long_mm / PT_TO_MM, short_mm / PT_TO_MM
    else:
        target_w, target_h = short_mm / PT_TO_MM, long_mm / PT_TO_MM
    if rot in (90, 270):                                     # MediaBox 里要反着写回去
        target_w, target_h = target_h, target_w
    return _scale_page_to_box(page, target_w, target_h)


def merge_size_label(doc):
    """根据合并文档实际包含的图纸尺寸返回标签：只有 A3 -> "A3"；只有 A4 -> "A4"；两者都有 -> "A4+A3"。"""
    has_a3 = has_a4 = False
    for page in doc:
        mb = page.mediabox
        name, _ = get_standard_size_name(mb.width * PT_TO_MM, mb.height * PT_TO_MM)
        if name.startswith("A3"):
            has_a3 = True
        elif name.startswith("A4"):
            has_a4 = True
    if has_a3 and has_a4:
        return "A4+A3"
    if has_a3:
        return "A3"
    if has_a4:
        return "A4"
    return "A3A4"


def is_merge_output_name(stem):
    """判断文件名是否为本脚本生成的合并输出，重复运行时跳过。

    合并产物必然同时带尺寸标记（A3/A4）与模式标记：后缀「蓝图」/「蓝图红章」，
    或前缀「合并」（原色合并）。两个条件缺一不可——只看模式标记的话，
    像「合并说明.pdf」这种正常文件会被误跳过；只看尺寸标记的话，「图纸_A3.pdf」
    会被误跳过。
    """
    if "A3" not in stem and "A4" not in stem:
        return False
    return any(k in stem for k in ("蓝图", "合并"))


def merge_output_name(base_name, merge_doc):
    """按合并实际内容与当前颜色模式生成合并输出文件名（不含目录）。

    尺寸标签由 merge_size_label() 扫实际页面得出：只有 A3 → "A3"、只有 A4 → "A4"、
    两者都有 → "A4+A3"。原色合并拼成 `{名}_合并A3.pdf`（前缀），蓝图/蓝图红章拼成
    `{名}_A4+A3蓝图.pdf`（后缀）。核心 main() 与前端 _process_all() 共用本函数，
    避免两边各写一份命名逻辑而跑偏。
    """
    label = merge_size_label(merge_doc)
    if ENABLE_BLUEPRINT_RED_SEAL:
        return f"{base_name}_{label}{BLUEPRINT_RED_SEAL_SUFFIX}.pdf"
    if ENABLE_BLUEPRINT:
        return f"{base_name}_{label}{BLUEPRINT_MERGE_SUFFIX}.pdf"
    return f"{base_name}_{PLAIN_MERGE_PREFIX}{label}.pdf"


# ===== 文件排序：跟资源管理器一致的自然排序 =====
# 资源管理器用的是自然排序（StrCmpLogicalW），数字段按数值比：_1 在 _10 前面。
# 而 Path.rglob() 给的是 NTFS 目录枚举顺序 —— 纯码点比较，'_' (0x5F) 大于 '0' (0x30)，
# 于是「垃圾厢房-竣工图_10_图框」跑到「_1_图框」前面，合并件第一页就错了位。
# 合并的页面顺序完全由文件顺序决定，所以凡是要按名字排的地方都不能直接用 rglob 的原始顺序。
_NUM_RE = re.compile(r"(\d+)")


def natural_sort_key(name):
    """把字符串拆成「文字段 / 数字段」，数字段按数值比较。

    每段包成 (0, 数值) 或 (1, 小写文本)：首位不同就能区分两类，
    数字段之间比数值、文字段之间比字符串，不会撞出 int 与 str 无法比较的 TypeError。
    """
    parts = []
    for seg in _NUM_RE.split(str(name)):
        if not seg:
            continue
        parts.append((0, int(seg)) if seg.isdigit() else (1, seg.lower()))
    return tuple(parts)


def natural_path_key(path, root=None):
    """按相对路径的每一级做自然排序，子目录里的文件也按资源管理器的顺序。"""
    p = Path(path)
    if root is not None:
        try:
            p = p.relative_to(root)
        except ValueError:
            pass
    return tuple(natural_sort_key(part) for part in p.parts)


def sorted_pdfs(folder):
    """递归收集 folder 下的 PDF，按自然顺序返回（替代直接 for pdf in folder.rglob()）。"""
    return sorted(folder.rglob("*.pdf"), key=lambda p: natural_path_key(p, folder))


# ===== 扁平化签名控件（保留外观，移除控件）=====
_FIELD_ONLY_KEYS = (
    "FT", "T", "TU", "TM", "V", "DV", "DA", "Ff", "Parent",
    "Opt", "MK", "Q", "AA", "DS", "RV", "Lock", "SV", "TI",
)

def flatten_signature_widgets(page):
    """将页面上的签名控件扁平化：保留签名外观（矢量），移除表单控件。

    注意：不能用 page.delete_widget() —— 那会连同签名外观(/AP)一起删除。
    正确做法是把控件注释的子类型从 /Widget 改成 /Stamp，并清空所有表单字段键，
    这样签名外观仍然渲染，但不再是一个可交互的签名控件。

    返回被扁平化的签名控件注释 xref 集合，供「转蓝图红章」模式保留红章颜色。
    """
    doc = page.parent
    sig_xrefs = set()
    for widget in list(page.widgets()):
        if widget.field_type != fitz.PDF_WIDGET_TYPE_SIGNATURE:
            continue
        xref = widget.xref
        sig_xrefs.add(xref)
        # 清空所有表单字段相关键（/FT /T /V /Parent 等），使其不再是表单字段
        for key in _FIELD_ONLY_KEYS:
            doc.xref_set_key(xref, key, "null")
        # 改为普通图章注释，保留 /Rect 与 /AP 外观
        doc.xref_set_key(xref, "Subtype", "/Stamp")
    return sig_xrefs


# ===== /AcroForm 接力 =====
# insert_pdf() 只搬页面，不搬 catalog 里的 /AcroForm，而本工具一页要过好几道
# insert_pdf（源 → 临时单页文档 → 转蓝图输出 → 每文件的合并文档 → 最终合并文档），
# 所以每复制一次就得把「哪些注释是表单字段」重新指认一遍。
# 签名控件扁平化之后字段对象**就是**页面上的注释对象（/Fields 里那一项和 /Annots
# 里那一项是同一个 xref），insert_pdf 又把注释顺序原样保留，因此按注释顺序对齐即可，
# 不需要深拷贝任何对象、也不会留下悬空引用。

def _acroform_fields(doc):
    """返回 doc 的 catalog /AcroForm 里的 (字段 xref 列表, /SigFlags)。

    没有 /AcroForm（或读不出来）时返回 ([], 0)。字段只取 /Fields 直接列出的那些，
    带 /Kids 的父字段不在页面上、无从对齐，跳过（宁可不带也不留悬空引用）。
    """
    try:
        cat = doc.pdf_catalog()
        ref = doc.xref_get_key(cat, "AcroForm")
        if ref[0] == "xref":
            ax = int(ref[1].split()[0])
            body = doc.xref_object(ax, compressed=True)
            sf = doc.xref_get_key(ax, "SigFlags")
        elif ref[0] == "dict":
            body = ref[1]
            m2 = re.search(r"/SigFlags\s+(\d+)", body)
            sf = ("int", m2.group(1)) if m2 else ("null", "0")
        else:
            return [], 0
        m = re.search(r"/Fields\s*\[([^\]]*)\]", body)
        if not m:
            return [], 0
        fields = [int(x) for x in re.findall(r"(\d+)\s+\d+\s+R", m.group(1))]
        return fields, (int(sf[1]) if sf[0] == "int" else 0)
    except Exception:
        return [], 0


def _page_annot_xrefs(page):
    """页面上会被 PyMuPDF 的 `annots()` 迭代到的注释 xref 列表，按 /Annots 顺序。

    **别用 `[a.xref for a in page.annots()]`**：`annots()` 对每条注释都调一次
    `JM_get_annot_by_xref`，而那个函数是从页面注释链的表头开始线性找（`while 1: …
    pdf_next_annot`），一条注释走一遍，合起来是 O(n²)。实测 测试01.pdf 一页 305 个
    /Stamp 注释：`annots()` 要 146ms，`annot_xrefs()` 是 0.1ms——而 _map_fields_across
    在一页的处理流程里要被调 3 次（源→临时→转蓝图→合并），一页就白花掉近一秒。
    annot_xrefs() 是 C 层一趟线性扫描，注释少时两者无差别、注释多时差三个数量级。

    过滤掉 LINK / POPUP / WIDGET 三种类型，口径与 `annots()` **完全一致**（它内部就是
    annot_xrefs() 加同一套过滤，见 pymupdf 源码 Page.annots）。这里刻意保持这个口径：
    它要的是「和 annots() 一样的那个列表」，而不是「/Annots 原样」——换口径会让本来
    能对齐的字段映射失效（宁可两边都跳过链接注释，也不要一侧多一侧少）。
    """
    skip = (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_POPUP, fitz.PDF_ANNOT_WIDGET)
    try:
        return [it[0] for it in page.annot_xrefs() if it[1] not in skip]
    except Exception:
        # 旧版 PyMuPDF 返回格式不同的退路（本机 1.28 返回 (xref, type, name)）
        return [a.xref for a in page.annots()]


def _map_fields_across(src_page, dst_page, field_xrefs):
    """按注释顺序把 src_page 上的字段注释映射成 dst_page 上对应的注释 xref。

    注释数量对不上（insert_pdf 跳过了读不出的注释）就放弃，宁可丢 /AcroForm
    也不能让 /Fields 指到错的或空的对象上。
    """
    want = set(field_xrefs)
    if not want:
        return []
    try:
        src_order = _page_annot_xrefs(src_page)
        dst_order = _page_annot_xrefs(dst_page)
    except Exception:
        return []
    if len(src_order) != len(dst_order):
        return []
    return [dst_order[i] for i, x in enumerate(src_order) if x in want]


def _snapshot_acroform(doc):
    """取 doc 的 (字段 xref 列表, /SigFlags)——**必须在 insert_pdf 之前调用**。

    ⚠️ 这是这套接力里唯一容易踩空的地方：PyMuPDF 复制页面时会按「控件」重建**源文档**
    AcroForm 的字段表，而扁平化后的签名/图章注释已经不是 /Widget，于是源文档的
    /Fields 就地变成空数组——实测 测试04.pdf 的 `/Fields[37 0 R]` 在 insert_pdf 之后
    变成 `/Fields[]`，此后同一个文档再取就永远是空的（多页源文件只需要在循环外取一次）。
    目标文档的 /Fields 不受影响，所以「读源 → insert_pdf → 追加到目标」的顺序是安全的。
    """
    return _acroform_fields(doc)


def _carry_acroform(src_doc, dst_doc, page_map, src_fields):
    """把 _snapshot_acroform() 取到的字段映射成 dst_doc 里的字段 xref。

    page_map 是 [(src 页号, dst 页号), ...]，按调用方刚做完的那次 insert_pdf 给出。
    返回 (dst 字段 xref 列表, /SigFlags)。
    """
    fields, sigflags = src_fields
    if not fields:
        return [], 0
    out = []
    for sp, dp in page_map:
        out.extend(_map_fields_across(src_doc[sp], dst_doc[dp], fields))
    return out, sigflags


def _add_acroform(doc, field_xrefs, sigflags=0):
    """把字段追加到 doc 已有的 /AcroForm 上（没有就新建一个最小 /AcroForm）。"""
    if not field_xrefs:
        return
    old, old_sf = _acroform_fields(doc)
    try:
        body = "<< /Fields [%s]" % " ".join(f"{x} 0 R" for x in old + list(field_xrefs))
        if sigflags or old_sf:
            body += f" /SigFlags {sigflags or old_sf}"
        body += " >>"
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", body)
    except Exception:
        pass

# ===== 矢量转蓝图 =====
# 思路：不栅格化整页，而是改写内容流里的“颜色算子”（rg/RG/g/G/k/K/sc/SC），
# 把非白颜色统一改为蓝图蓝（白→白、其余→蓝，不做灰度插值）。矢量线条与文字（含字体）
# 原样保留，仅颜色改变。内嵌位图（电子章、签名墨水、彩色标等）逐像素着色：白→白、
# 红章模式的红→保留、其余**按墨密度映射成蓝图蓝的深浅**（纯墨 = 蓝图蓝本体、浅灰晕
# 越淡越接近白，见 _blue_by_density），软掩码保持不变；注释（签名图章）的外观
# /AP 与 /DR 表单也会一并递归处理。
# **红章模式下整张就是红章的位图例外**：一个字节都不改，原样盖回蓝图上去
# （见 _is_red_seal_image）——逐像素判色留不住红章自己的淡色边沿，实测会在章外沿
# 镶一圈蓝边。
#
# 注入时机沿用参考脚本 pdf_line_to_blue.py 的做法：在每个 q / BDC / BMC / BT 边界后
# 重申「当前继承色」，抵消 Acrobat/MuPDF 在这些边界把颜色重置为黑的问题；当前色彩空间
# 是自定义空间（Pattern/Separation 等）时跳过注入与 sc/SC 改写，避免破坏图案/专色填充。
# cs/CS 之后也要重申（参考脚本没有这一条）：换色彩空间的算子自身会丢掉当前颜色，
# CAD 导出流常在 `0 0 0 RG … /DeviceGray CS` 之后紧接着画一组线，那些线因此仍是黑的
# ——实测 测试01_1_A3.pdf 会签栏剩的 8 横 2 竖黑线就是这个原因，补上后纯黑像素归零。

_WHITE_MIN = 250        # 三通道都 ≥ 此值视为“白”，保持不变；否则一律变蓝

# 「红」的判据——红章模式下唯一需要保留的颜色，矢量与位图共用这一条。
# 前三条：R 够亮、R 比 G/B 各高出足够多；第四条是「暖色护栏」：橙色(255,153,0)、
# 黄色都满足前三条（b 很低），只有红/品红系才 G≈B，靠护栏把橙黄挡在外面，
# 所以只有「红」在红章模式下保留，橙黄与其余颜色一样转蓝。
# 早先位图在普通转蓝图模式下另有一个「不要护栏」的放宽版 _is_warm（用来把红章
# 栅格里的橙调噪点也刷蓝）。判据统一成「白以外一律蓝」之后不需要了：普通模式
# 没有保留分支，橙点无论认不认得出都会落进 else 转蓝。
_RED_MIN_R = 100        # R 通道下限（过暗的红看起来就是黑，不必保留）
_RED_DOMINANCE = 50     # R 需比 G、B 各高出这么多
_RED_WARM_MAX = 60      # G 可比 B 高出的上限（超过就是橙/黄，不算红）
_RED_TINT_MIN = 200     # 「红白过渡」的亮度下限（三通道都 ≥ 此值才算亮）

# 「墨密度」基准：min 通道 ≤ 此值就算纯墨，落成蓝图蓝本体；min 越大（墨越淡）蓝色越浅。
# 取 32 是为了让黑线、红章的红（min=0）、深绿标（min=34）都落到与图纸线条同一个蓝，
# 而浅灰晕（min≈200）几乎变回白——见 _blue_by_density()。
_INK_MIN_CHANNEL = 32

# 红章模式下「整张位图就是一枚红章」的判据：可见像素里严格判红的占比下限。
# 达到就整张原样保留（见 _is_red_seal_image），不再逐像素着色。
_SEAL_RED_SHARE = 0.25

# 两段判据都以 R 打头的那个下限：r 到不了这个值就一定不是红（见 _is_red 的快速否决）。
_RED_QUICK_MIN = min(_RED_MIN_R, _RED_TINT_MIN)

# numpy 加速路径的分块大小（像素数）。分块只为了压住峰值内存：着色要走 int16 的 RGB
# 副本（3 通道 6 字节/像素），一张 600dpi 的整页扫描是几千万像素，不分块峰值能到几百 MB；
# 4M 像素一块则每块只多占 24MB，而分块的循环开销可以忽略。
_NP_BLOCK_PIXELS = 4 * 1024 * 1024


def _blue_by_density(r, g, b, blue):
    """按「墨密度」把非白的颜色映射成蓝图蓝的深浅（白 ↔ 蓝图蓝插值）。

    密度只看最深的那个通道（min），别看亮度：墨水是「某个通道把纸吃掉」，不是
    「整体变暗」。实测 测试01.pdf 的 AIR PRODUCTS 标：(34,156,83) 按 min 算 34 →
    纯墨 → 蓝图蓝本体；按 Rec.601 亮度算是 111，只有一半浓度，标会发飘发灰。

    为什么不是「非白一律饱和蓝」：位图边缘那圈浅灰晕（min 200 上下）在源图上
    贴着白纸、肉眼看不见，刷成饱和蓝就成了实心墨——实测同一张标有 9079 个这样的
    像素，字形因此胖一圈、`AIR` 与 `PRODUCTS` 糊在一起。按密度映射它们只是极浅的蓝。
    """
    k = (255.0 - min(r, g, b)) / (255.0 - _INK_MIN_CHANNEL)
    if k >= 1.0:
        return blue                    # 纯墨：正好是蓝图蓝本体（黑线、红章的红都走这里）
    if k <= 0.0:
        return (255, 255, 255)         # min=255 即纯白（调用方通常已先拦掉）
    br, bg, bb = blue
    return (int(round(255 + (br - 255) * k)),
            int(round(255 + (bg - 255) * k)),
            int(round(255 + (bb - 255) * k)))


def _density_lut(blue):
    """min 通道 0..255 → 着色结果的查表，避免逐像素算浮点插值（大图能慢一倍）。"""
    return [_blue_by_density(v, v, v, blue) for v in range(256)]


def _is_red(r, g, b, tint=False):
    """是否为「红」（红章、红笔批注、红版图纸）——红章模式下唯一保留的颜色。

    矢量路径（_recolor_rgb）与两条栅格路径（_tint_image、_to_blueprint_raster）
    共用这一条判据，不要再给「转蓝侧」分叉一个放宽版：两边判据一旦不同，
    位图就会把橙调噪点漏过去或留下来，之前踩过这个坑。

    tint=True 额外认「红白过渡」像素（见下），只有栅格路径传 True。

    注意：整张就是红章的位图**不靠这条判据**——那种图会被 _is_red_seal_image() 整张
    豁免着色（见 _tint_image），逐像素判色本来也留不住它自己的淡色边沿。

    判据本体只有一份，写在 _is_red_expr()：传 int 得 bool（矢量路径 _recolor_rgb 走这条），
    传 numpy 数组得布尔数组（位图那两条路走那条）。这里只做两件事：一次 r 的快速否决
    （标量路径的热点，见下），然后套那个共用表达式。
    """
    # 快速否决：两段判据都以 r 打头（严格红要 r ≥ _RED_MIN_R，过渡要 r ≥ g ≥ _RED_TINT_MIN），
    # 所以 r 到不了两者的较小值就一定不是红——图纸上绝大多数像素在这里就被一次比较挡掉了，
    # 不必去算那串共用表达式的四条比较（& 不像 and 会短路）。
    # 判据若改成不以 r 打头，这条否决要跟着改；用 min() 而不是写死 _RED_MIN_R，
    # 就是为了 _RED_TINT_MIN 万一调到 _RED_MIN_R 以下时它自动跟着走。
    if r < _RED_QUICK_MIN:
        return False
    return bool(_is_red_expr(r, g, b, tint))


def _is_red_expr(r, g, b, tint=False):
    """红判据的**唯一**一份表达式：传 int 得 bool，传 numpy 数组得布尔数组。

    刻意写成「一串运算符」而不是两份代码：这条判据以前分叉过一次（位图侧漏了暖色护栏，
    橙调噪点留在了蓝章里），所以让矢量路径（标量）和位图路径（数组）共用同一行表达式，
    从构造上杜绝再跑偏。

    传 numpy 数组时调用方必须先用**有符号且够宽**的 dtype（int16）：uint8 上 `r - g`
    会回绕（0-255 变 1），差值的判据就全废了。返回值是布尔数组，不是 0/1 整数数组，
    可以直接当掩码用，也可以 .sum() 计数。

    两段判据（原文见 _is_red 的 docstring）：
    """
    # ① 严格红：R 够高、比 G/B 各高 _RED_DOMINANCE，再加「暖色护栏」G-B ≤ _RED_WARM_MAX
    #    （橙色 (255,153,0) 满足前两条，只有红/品红系才 G≈B，靠这条把橙黄挡在外面）。
    hard = ((r >= _RED_MIN_R)
            & ((r - g) >= _RED_DOMINANCE)
            & ((r - b) >= _RED_DOMINANCE)
            & ((g - b) <= _RED_WARM_MAX))
    if not tint:
        return hard
    # ② 「红白过渡」：红章栅格与白底之间那半条抗锯齿边缘——红通道 255、G≈B 从 200 平滑升到
    #    255，R 只比 G/B 高 14~50，所以过不了 _RED_DOMINANCE 那一关。它们既不是红也不是别的
    #    颜色，红章模式下若不认，就会被刷成一圈蓝色麻点镶在红章外沿（实测 测试04.pdf 有
    #    8439 个这样的像素，900dpi 看不出、1800dpi 放大就成一圈蓝锯齿）。判据仍是「暖 + G≈B」，
    #    只是不再要求 R 高出 _RED_DOMINANCE——过渡色本来就贴着白。
    #    只给栅格路径开：矢量颜色算子给的是精确值、渲染时才抗锯齿，没有这种过渡像素；
    #    整页栅格化的回退路径有，所以它也传 tint=True。
    #    不用「R ≥ G ≥ B」那种严格排序：过渡像素的红通道是 255，但 G/B 只差 1~2 且**谁大谁小
    #    不定**（实测 测试04.pdf 有 1158 个 (255,226,227) 这类 B 比 G 高 1 的品红调，
    #    写成 R≥G≥B 会把它们漏在蓝点里）。所以照 _RED_WARM_MAX 那条护栏判「暖」，再要求够亮。
    soft = ((r >= g) & (r >= b)
            & (g >= _RED_TINT_MIN) & (b >= _RED_TINT_MIN)
            & ((g - b) <= _RED_WARM_MAX))
    return hard | soft


def _operand_rgb(vals):
    """把颜色算子的操作数按分量个数换算成原始 RGB 0..255（1=灰、3=RGB、4=CMYK）。"""
    if len(vals) == 1:
        v = vals[0] * 255
        return (v, v, v)
    if len(vals) == 3:
        return (vals[0] * 255, vals[1] * 255, vals[2] * 255)
    c, m, y, k = vals
    return (255 * (1 - c) * (1 - k), 255 * (1 - m) * (1 - k), 255 * (1 - y) * (1 - k))


def _recolor_rgb(rgb, blue, white, keep_red=False):
    """算出改写后的 RGB（白→白、其余→蓝，不做灰度插值）。

    返回 None 表示「保持原样不改写」：红章模式下判定为红的颜色走这条路。

    这里**故意**不用位图那条「按墨密度映射深浅」：颜色算子是精确值（`0.8 g` 就是
    0.8 的灰），渲染时才抗锯齿，没有位图那种需要还原的浓淡；保持一律蓝图蓝才与
    改前逐像素一致（图纸里的线、字因此墨色统一）。
    """
    r, g, b = rgb
    if r >= _WHITE_MIN and g >= _WHITE_MIN and b >= _WHITE_MIN:
        return white
    if keep_red and _is_red(r, g, b):
        return None
    return blue


# 需要重写的颜色算子及其操作数个数（这些算子会隐式切换对应色彩空间）
_COLOR_OPS = {"rg": 3, "RG": 3, "g": 1, "G": 1, "k": 4, "K": 4}


def _cs_components(name):
    """把色彩空间名字换算成分量个数；未知返回 None。"""
    nm = name.upper()
    if nm in ("/DEVICEGRAY", "/G", "/CALGRAY"):
        return 1
    if nm in ("/DEVICERGB", "/RGB", "/CALRGB"):
        return 3
    if nm in ("/DEVICECMYK", "/CMYK"):
        return 4
    return None


_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)")

# _tokenize_stream 的扫描正则：一条正则 match 出一个 token，命名组名就是 token 的 kind。
# **分支顺序即优先级**，不能随意调换：
#   - num 必须排在 op 之前：原实现先试 _NUMBER_RE，`12abc` 要切成 num`12` + op`abc`
#     两个 token；让 op 先匹配会把 `12abc` 整段吃掉。
#   - lit 收 `(` `[` `<` 三个「慢路径起点」：它们不能被 op 吃掉（op 的字符类里本来就没有
#     它们），也不该被跳过——匹配上之后由 Python 侧调到 _skip_* 去整段吃掉字符串/数组/
#     字典。`<<` 由 Python 侧用 startswith 分辨，正则不必管。
#   - **不收空白**：空白不是 token，扫描时由 re 引擎在 C 里跳过去（见 _tokenize_stream）。
#   - 注释吸到 `\n` 为止并含换行（原实现用 s.find("\n")），注意不是 `[^\r\n]`：
#     `%\r\n` 结尾的注释也要连换行一起吞掉。注释**必须**收：`%` 不在任何字符类里，
#     不收就没人吃掉它，注释里的 `1 0 0 rg` 会被当成真算子。
#   - **别用 `\s`/`\S`**：str 上的 `\s` 是 Unicode 语义，会连 U+00A0（latin-1 里的字节
#     A0）一起当空白，而原实现只认 `" \t\r\n\f\x00"`。内容流按 latin-1 解码，0x80~0xFF
#     的字节就这么落进 `str` 里——实测二进制流上用 `\s` 会有 35 条流分词结果不一致。
#     所以这里一律写显式字符类。
_NOT_WORD_CLS = r"[^ \t\r\n\f\x00()<>\[\]{}/%]"
_SCAN_TOKEN_RE = re.compile(
    r"(?P<lit>[(\[<])"
    r"|(?P<comment>%[^\n]*\n?)"
    r"|(?P<name>/" + _NOT_WORD_CLS + r"*)"
    r"|(?P<num>" + _NUMBER_RE.pattern + r")"
    r"|(?P<op>" + _NOT_WORD_CLS + r"+)"
)


def _skip_literal_string(s, i):
    n = len(s)
    depth = 0
    j = i
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return n


def _skip_dict(s, i):
    n = len(s)
    j = i + 2
    while j < n:
        if s.startswith(">>", j):
            return j + 2
        c = s[j]
        if c == "(":
            j = _skip_literal_string(s, j)
            continue
        if s.startswith("<<", j):
            j = _skip_dict(s, j)
            continue
        j += 1
    return n


def _skip_array(s, i):
    n = len(s)
    j = i + 1
    while j < n:
        c = s[j]
        if c == "(":
            j = _skip_literal_string(s, j)
            continue
        if s.startswith("<<", j):
            j = _skip_dict(s, j)
            continue
        if c == "]":
            return j + 1
        j += 1
    return n


def _find_keyword(s, kw, start):
    """从 start 起查找独立关键字 kw（前后为空白/分隔符），返回起始下标或 -1。"""
    n = len(s)
    i = start
    while True:
        i = s.find(kw, i)
        if i == -1:
            return -1
        before_ok = i == 0 or s[i - 1] in " \t\r\n\f\x00()<>[]{}/%"
        after = i + len(kw)
        after_ok = after >= n or s[after] in " \t\r\n\f\x00()<>[]{}/%"
        if before_ok and after_ok:
            return i
        i += 1


def _skip_inline_image(s, i):
    """i 指向 'BI'，返回内联图像 'BI ... ID ... EI' 的结束下标。"""
    n = len(s)
    id_idx = _find_keyword(s, "ID", i + 2)
    if id_idx == -1:
        return n
    ei_idx = _find_keyword(s, "EI", id_idx + 2)
    if ei_idx == -1:
        return n
    return ei_idx + 2


def _tokenize_stream(s):
    """把内容流切成 token，返回 (kind, text, start, end) 列表。
    kind ∈ num / name / op / opaque / comment。opaque=字符串/数组/字典/内联图像。

    这是热路径——一张 CAD 图纸的内容流能有几十万 token，实测改成正则扫描后这部分
    耗时降到原来的三分之一左右（测试05 红章模式：0.48s → 0.20s）。

    实现要点：用 `re.search(s, i)` 一次找一个 token，而不是逐字符试 match。
    **空白不是 token**：它没有字符类能匹配，扫描时由 re 引擎在 C 里跳过去。这一条
    很值：实测三个样本文件的内容流里空白正好占 token 总数的一半（817663/1635568、
    443689/888788、220762/441809），逐个 match 出 ws token 等于把一半的时间花在
    根本没人看的东西上。调用方此前只是拿 ws 做「pending 里除了数字没别的」这类判断，
    去掉之后那些判断改成 `t[0] == "num"` 即可（token 之间本来就只可能隔着空白/注释）。

    慢路径（字符串 / 数组 / 字典 / 十六进制串，都要处理嵌套）由 lit 分支捕获起点后
    交给 _skip_* 整段吃掉——它们必须收进 opaque，否则字符串/数组里的 `rg`、括号
    会被当成真算子。` `)` `{` `}` 以及落单的 `>` `]` 任何分支都不匹配，被扫描跳过
    （原实现也是静默跳过它们）。
    """
    tokens = []
    append = tokens.append
    n = len(s)
    i = 0
    while i < n:
        m = _SCAN_TOKEN_RE.search(s, i)
        if m is None:
            break
        start, j = m.start(), m.end()
        kind = m.lastgroup
        if kind == "lit":
            # 慢路径：起点是 `(` `[` `<` 之一
            c = s[start]
            if c == "(":
                j = _skip_literal_string(s, start)
            elif s.startswith("<<", start):
                j = _skip_dict(s, start)
            elif c == "<":
                k = s.find(">", start)
                j = n if k == -1 else k + 1
            else:                       # "["
                j = _skip_array(s, start)
            append(("opaque", s[start:j], start, j))
            i = j
            continue
        if kind == "op" and j - start == 2 and s[start] == "B" and s[start + 1] == "I":
            # 内联图像 BI ... ID ... EI：整段（含二进制数据）算一个 opaque token，
            # 否则里面的内容会被当成算子/数字（原实现也是这个顺序）。
            # 走到这里说明 BI 后面已经是分隔符（裸词正则在那里停了），与原判断等价。
            j = _skip_inline_image(s, start)
            append(("opaque", s[start:j], start, j))
            i = j
            continue
        append((kind, m.group(), start, j))
        i = j
    return tokens


def _rewrite_stream(s, blue, white, keep_red=False):
    """把内容流里的颜色算子改写为蓝图蓝，返回新字符串。仅改动颜色算子，其余原样保留。

    keep_red=True（蓝图红章模式）时，判定为红色的颜色算子原样保留、不刷成蓝，
    红章/红笔批注/红版图纸因此不会被转成蓝色；白色仍然保持白。
    """
    tokens = _tokenize_stream(s)
    edits = []          # (start, end, replacement)
    pending = []        # 当前操作符之前的 operand tokens（含索引），用于定位颜色算子的操作数
    fill_cs = 1         # 当前填充色彩空间分量数（默认 DeviceGray）
    stroke_cs = 1       # 当前描边色彩空间分量数
    fill_custom = False  # 当前填充色彩空间是否「自定义」（Pattern/Separation 等）
    stroke_custom = False  # 当前描边色彩空间是否「自定义」；自定义时不能注入 rg/RG
    # 当前生效的填充/描边色（原始 RGB 0..255；None = 未知）。红章模式靠它判断
    # 每个 q/BDC/BMC/BT 之后该注入什么色：继承到红就注入红，否则注入蓝图蓝。
    fill_rgb = None
    stroke_rgb = None
    color_stack = []    # q/Q 保存的 (fill_rgb, stroke_rgb, fill_custom, stroke_custom)

    def pick(c):
        """注入时该用什么色：把继承到的颜色按「白保持白、红章的红保持红、其余转蓝」映射。

        不能无条件注入蓝图蓝：CAD 导出常在一行文字下面垫一个**白色遮蔽框**（wipeout，
        用来盖住后面的线条），那个白往往是在 q 之前用 `1 1 1 rg` 设好、靠图形状态继承
        下来的。无条件注入蓝会把这个白框整个刷成蓝图蓝，原本的文字位置就被大色块盖住
        （实测 测试1.pdf 的「西步行桥_AL7」整行变成实心蓝块）。继承色未知（流最开头）
        或认不出来时仍是蓝图蓝，维持原有行为。
        """
        if c is None:
            return blue
        new = _recolor_rgb(c, blue, white, keep_red)
        return c if new is None else new    # None = 红且要保留，注入原红

    def rgb_str(c):
        return f"{c[0] / 255:.6g} {c[1] / 255:.6g} {c[2] / 255:.6g}"

    def inject_str(fill, stroke, stroke_follow_fill=False, custom=False):
        """生成「强制 RGB 色彩空间 + 设色」的注入串，红章模式下继承到红就注入红。

        stroke_follow_fill：描边色直接用填充色。只用于 BT 之后——文字对象里不会
        画路径，描边色跟着填充走没有副作用；否则继承到红的文字描边仍是蓝图蓝。

        custom=True：当前填充/描边色彩空间是自定义空间（Pattern/Separation 等），
        不注入——往里注入 rg/RG 会隐式把色彩空间切回 DeviceRGB，破坏图案/专色填充。
        """
        if custom:
            return ""
        f = pick(fill)
        st = f if stroke_follow_fill else pick(stroke)
        return f"/DeviceRGB cs /DeviceRGB CS {rgb_str(st)} RG {rgb_str(f)} rg\n"

    for kind, text, start, end in tokens:
        if kind != "op":
            pending.append((kind, text, start, end))
            continue

        if text in _COLOR_OPS:
            nargs = _COLOR_OPS[text]
            nums = [t for t in pending if t[0] == "num"]
            if len(nums) == nargs and all(t[0] == "num" for t in pending):
                vals = [float(t[1]) for t in nums]
                is_fill = text in ("rg", "g", "k")
                rgb = _operand_rgb(vals)
                new = _recolor_rgb(rgb, blue, white, keep_red)
                if new is not None:
                    op = "rg" if is_fill else "RG"
                    edits.append((nums[0][2], end, f"{rgb_str(new)} {op}"))
                # 记下颜色：即使这个算子被保留不改写，后续 q/BDC/BMC/BT 的注入也要跟着它
                if is_fill:
                    fill_rgb = rgb
                else:
                    stroke_rgb = rgb
            # 无论是否改写成功，算子本身都会切换色彩空间。rg/RG/g/G/k/K 都是标准空间，
            # 会隐式把色彩空间设回 DeviceRGB/DeviceGray/DeviceCMYK，不再是自定义。
            if text == "rg":
                fill_cs = 3
                fill_custom = False
            elif text == "RG":
                stroke_cs = 3
                stroke_custom = False
            elif text == "g":
                fill_cs = 1
                fill_custom = False
            elif text == "G":
                stroke_cs = 1
                stroke_custom = False
            elif text == "k":
                fill_cs = 4
                fill_custom = False
            elif text == "K":
                stroke_cs = 4
                stroke_custom = False

        elif text in ("sc", "SC"):
            is_fill = text == "sc"
            # 自定义色彩空间（Pattern/Separation 等）下 sc/SC 的操作数不是 RGB，
            # 颜色算不出来，不改写（维持参考脚本行为）
            is_custom = fill_custom if is_fill else stroke_custom
            nargs = fill_cs if is_fill else stroke_cs
            nums = [t for t in pending if t[0] == "num"]
            if not is_custom and nargs in (1, 3, 4) and len(nums) == nargs \
                    and all(t[0] == "num" for t in pending):
                vals = [float(t[1]) for t in nums]
                rgb = _operand_rgb(vals)
                new = _recolor_rgb(rgb, blue, white, keep_red)
                if new is not None:
                    op = "rg" if is_fill else "RG"
                    edits.append((nums[0][2], end, f"{rgb_str(new)} {op}"))
                if is_fill:
                    fill_rgb = rgb
                else:
                    stroke_rgb = rgb

        elif text in ("cs", "CS"):
            # 记录当前色彩空间，供后续 sc/SC 判定分量数
            names = [t for t in pending if t[0] == "name"]
            if names:
                last_name = names[-1]
                name = last_name[1]
                comps = _cs_components(name)
                is_fill = text == "cs"
                if comps is not None:
                    # 认得出的标准色彩空间：cs/CS 会把它设为当前空间
                    if is_fill:
                        fill_cs = comps
                        fill_custom = False
                    else:
                        stroke_cs = comps
                        stroke_custom = False
                else:
                    # 认不出的色彩空间（Pattern/ICCBased/Separation 等）：标记为自定义，
                    # 后续 sc/SC 不改写、边界处也不注入 rg/RG（注入会隐式切回 DeviceRGB，
                    # 让图案/专色填充失效）——这也是参考脚本 GState.inject() 的做法
                    if is_fill:
                        fill_custom = True
                    else:
                        stroke_custom = True
                if comps is None:
                    # 认不出的色彩空间（ICCBased/Separation 等）：操作数不是 RGB，
                    # 颜色算不出来，标为未知，注入时按蓝图蓝处理（维持原有行为）
                    if text == "cs":
                        fill_rgb = None
                    else:
                        stroke_rgb = None
                # 关键：/DeviceGray、/DeviceCMYK 等色彩空间会把已改写的蓝色
                # 重新解释成灰/其他颜色，导致线条仍显示为黑灰。这里统一改成
                # /DeviceRGB，保证蓝色原样渲染。
                if name.upper() in ("/DEVICEGRAY", "/G", "/CALGRAY",
                                    "/DEVICECMYK", "/CMYK"):
                    edits.append((last_name[2], last_name[3], "/DeviceRGB"))
                # cs/CS 自身会丢掉当前颜色（渲染器把「换色彩空间」当成换色处理，
                # 之后不重新设色的路径退回默认黑）。CAD 导出流里紧接着就画线，
                # 我们设在它前面的蓝图蓝会被吃掉——标题栏那 8 横 2 竖黑线就是这么来的。
                # 这里照继承色再重申一次：继承到白/红章的红仍是白/红，自定义色彩空间
                # （fill_custom/stroke_custom）照旧不注入（inject_str 返回空串）。
                edits.append((end, end, inject_str(
                    fill_rgb, stroke_rgb, custom=(fill_custom or stroke_custom))))

        elif text == "Tr" and keep_red:
            # 「加粗字体」注入的 `2 Tr`（填充+描边）靠当前描边色描边，而红字的填充色
            # 往往在 BT 之内才设，BT 处注入时还不知道是红——不在这里补一次，保留下来的
            # 红字就会被描上一圈蓝图蓝的边。描边色直接取当前填充色：非红时仍是蓝图蓝，
            # 与注入的行为一致，所以不影响原有输出。
            nums = [t for t in pending if t[0] == "num"]
            if len(nums) == 1 and nums[0][1] in ("2", "2.0") \
                    and all(t[0] == "num" for t in pending):
                edits.append((nums[0][2], nums[0][2], f"{rgb_str(pick(fill_rgb))} RG "))

        elif text in ("q", "BDC", "BMC"):
            # q 只保存图形状态；BDC/BMC（标记内容）不保存状态，只在边界处重申颜色。
            # BDC/BMC 是可选内容（PDF 1.5 图层）的边界，Acrobat/MuPDF 在这里未显式设色的
            # 内容会退回黑色，所以参考脚本在每个 q/BDC/BMC/BT 后都重申当前色，这里同样处理。
            if text == "q":
                color_stack.append((fill_rgb, stroke_rgb, fill_custom, stroke_custom))
            edits.append((end, end, inject_str(fill_rgb, stroke_rgb,
                                               custom=(fill_custom or stroke_custom))))
        elif text == "Q":
            if color_stack:
                fill_rgb, stroke_rgb, fill_custom, stroke_custom = color_stack.pop()
        elif text == "BT":
            # 标题栏等处文字用 BT…Tj…ET 绘制且不设自身颜色，靠继承的填充色显示，
            # 这里同样按继承色注入（继承到红章的红就不刷蓝）
            edits.append((end, end, inject_str(fill_rgb, stroke_rgb,
                                               stroke_follow_fill=keep_red,
                                               custom=(fill_custom or stroke_custom))))

        # 任何操作符都会消费其操作数
        pending.clear()

    # 关键：图纸里大量 b/S（填充+描边/描边）并不自己设颜色，而是继承外层
    # 图形状态的默认色（黑）。这里把填充/描边色彩空间强制为 RGB 并设色。
    #
    # 注意：不能只在流最开头注入一次。内容里有大量 q/Q 嵌套，Adobe 等严格渲染器
    # 不会把“最开头注入的蓝色”可靠地穿透到每个 q 块里继承默认色的 b/S 上，导致
    # LOGO 等区域仍渲染成黑。因此除了开头，还在每个 q 之后都注入一次，保证
    # 每个图形状态块一进来就是蓝图蓝（注入本身只加颜色算子，不影响 q/Q 配平）。
    #
    # 同理，标题栏等处的文字用 BT…Tj…ET 绘制、且不设自身颜色，靠继承的填充色
    # 显示。Adobe 对这类“继承颜色的文字”同样不会可靠应用，会在 q 块里仍渲染成黑。
    # 所以再在每个 BT（文本对象开始）之后也显式注入一次，让文字颜色不依赖继承。
    #
    # cs/CS 之后也注入一次：换色彩空间这一步本身会把当前颜色丢掉（渲染器按默认黑
    # 处理），CAD 导出流常在 `0 0 0 RG … /DeviceGray CS` 之后紧接着画一组线，那些线
    # 就不再是设色后的蓝而是黑。实测 测试01_1_A3.pdf 会签栏剩的 8 横 2 竖黑线就是这个，
    # 在这条注入点补上之后 300dpi 下纯黑像素从 10567 → 0（测试02/测试04 逐像素 0 改动）。
    #
    # 注入的颜色始终跟着「当前继承色」走，且用和颜色算子同一套映射（见 pick）：继承到
    # 白就注入白、继承到红章的红就注入红、其余注入蓝图蓝。这样「自己不设色、靠外层继承」
    # 的内容（红章的红、CAD 文字下的白色遮蔽框）都不会被注入的蓝色覆盖掉。
    # 流最开头的继承状态未知（默认黑），按蓝图蓝注入。
    ops = [(0, 0, inject_str(None, None))]
    ops += edits
    ops.sort(key=lambda e: (e[0], e[1] - e[0]))

    parts = []
    last = 0
    for st, en, rep in ops:
        parts.append(s[last:st])
        parts.append(rep)
        last = en
    parts.append(s[last:])
    return "".join(parts)


def _recolor_content_xref(doc, xref, blue, white, keep_red=False):
    """改写某个内容流对象（页面内容流或 Form XObject）的颜色算子。"""
    try:
        data = doc.xref_stream(xref)
    except Exception:
        return
    if not data:
        return
    s = data.decode("latin-1")
    new_s = _rewrite_stream(s, blue, white, keep_red)
    if new_s != s:
        doc.update_stream(xref, new_s.encode("latin-1"))


def _soft_mask_samples(doc, xref, w, h):
    """取图像独立软掩码 /SMask 的样本（DeviceGray，1 字节/像素）；没有或尺寸不符则 None。

    为什么需要它：PyMuPDF **不会**把 /SMask 并进 `fitz.Pixmap(doc, xref)` 的样本里
    （n 仍是 3、alpha=0），所以逐像素判色/统计时根本看不到哪片区域是被掩码挡掉的——
    红章色占比只好按「可见像素」来算（见 _is_red_seal_image），不把掩码挡掉的那一大片
    算进分母。带 `/Mask`（色彩键）的图反而是 n=4，那条路用解码出的 alpha 通道即可。
    """
    try:
        key = doc.xref_get_key(xref, "SMask")
        if key[0] != "xref":
            return None
        mp = fitz.Pixmap(doc, int(key[1].split()[0]))
        if mp.n == 1 and mp.width == w and mp.height == h:
            return mp.samples
    except Exception:
        pass
    return None


def _visible_red_counts(pix, mask):
    """「可见像素数 / 其中判红的个数」，供 _is_red_seal_image 用。

    可见性两个来源都要认：/SMask（mask 参数——PyMuPDF 不会把它并进解码出的样本里）
    和色彩键 /Mask（解码出来就是第 4 个样本）。判红用的是矢量路径**同一个** _is_red_expr
    （传数组得布尔数组），所以它与 _recolor_rgb 的口径一致——这里比快慢重要的是这个。

    尺寸对不上属于不该发生的情况（`pix.samples` 按构造就是 h*w*n），真出现就返回
    (0, 0) 让调用方按「不是红章」处理：宁可把一张章当普通图刷蓝，也不要在这里抛异常
    把整页带崩。
    """
    h, w, bpp = pix.height, pix.width, pix.n
    try:
        arr = _np.frombuffer(pix.samples, dtype=_np.uint8)
        if arr.size != h * w * bpp:
            return 0, 0
        arr = arr.reshape(h, w, bpp)
        if mask is not None:
            vis = _np.frombuffer(mask, dtype=_np.uint8)
            if vis.size != h * w:
                return 0, 0
            vis = vis.reshape(h, w) != 0
        elif bpp == 4:
            vis = arr[:, :, 3] != 0
        else:
            vis = None                 # 3 通道又没有 /SMask：整张都可见
    except Exception:
        return 0, 0
    visible = reds = 0
    rows = max(1, _NP_BLOCK_PIXELS // w)
    for y in range(0, h, rows):
        rgb = arr[y:y + rows, :, :3].astype(_np.int16)   # int16：uint8 上做 r-g 会回绕
        red = _is_red_expr(rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2])
        block = vis[y:y + rows] if vis is not None else None
        if block is None:
            visible += rgb.shape[0] * rgb.shape[1]
        else:
            red &= block
            visible += int(block.sum())
        reds += int(red.sum())
    return visible, reds


def _is_red_seal_image(pix, mask):
    """整张位图是不是「一枚红章/印章」：可见像素里严格判红（_is_red 默认判据）的占比
    达到 _SEAL_RED_SHARE。

    红章模式下这种图**整张原样保留**、不逐像素着色——就是「先把图纸转成矢量蓝图，
    再把章原样盖上去」。为什么不逐像素判色：红章的淡色边沿留不住。实测 测试01 三枚章
    的色彩图里，除了纯红 (255,0,0)，还存着 (255,156,72)、(255,72,0) 这类橙调边沿和
    (255,255,191) 这类黄调——它们过不了 _is_red（橙黄正是 _RED_WARM_MAX 要挡的），
    于是被按墨密度刷成蓝，300dpi 下变成镶在红章外沿的一圈蓝边（实测 8522 个像素，
    1800dpi 放大是一片片灰蓝色块）。整张保留还顺带解决另一件事：这类图的储备色里有
    一大片被 /SMask 挡掉的黑色背景（测试01 单张 1.8 万像素），它虽然不可见，却会参与
    缩放插值，刷成蓝就会把蓝渗进墨迹边缘。

    判据看的是**占比**而不是「有没有红」：只有红章才会以红为主，彩色标、扫描件、
    彩色照片里即使有一块红也不该整张豁免。阈值 0.25 是照实测留的余量——三枚章分别
    69.6% / 71.0% / 71.4%（按可见像素，纯红口径），而签名、绿标、灰阶扫描件都是 0%。

    计数交给 _visible_red_counts()（向量化的整图统计）。这里以前还有一条纯 Python 的
    计数循环带早退，numpy 变成硬依赖之后一起删了。**要再加早退的话**：分母必须取
    **总像素**（`w*h`）而不是「累计可见的多少」，后者会让一张彩色照片只要开头几千个
    可见像素恰好是红的就被整张豁免——后面的大片非红还没数到。
    """
    bpp = pix.n
    if bpp < 3:                      # 单通道（灰度/掩码）不可能是红章
        return False
    visible, reds = _visible_red_counts(pix, mask)
    return visible > 0 and reds >= _SEAL_RED_SHARE * visible


def _tint_image(doc, xref, blue, white, keep_red=False):
    """把一张位图原地着色为蓝图蓝，保持仍为图像。

    逐像素判断，各分支的**优先级**如下（实现见 _tint_pixmap；alpha 那一步与颜色分类无关）：
      红章模式下整张是红章（_is_red_seal_image）→ 原样保留，一个字节都不改；
      alpha = 0 → 填底色白（理由见 _tint_pixmap 里的注释）；
      三通道 ≥ _WHITE_MIN=250 → 白；
      红章模式下判定为红（_is_red(tint=True)，含「红白过渡」）→ 保留原色；
      其余 → 按「墨密度」着蓝（_blue_by_density：纯墨 = 蓝图蓝本体、越淡越接近白）。

    判据与矢量路径共用（白 / 红章模式的红 / 其余），位图多传一个 tint=True：
    栅格边缘天然有一圈「红白过渡」像素，不认它就会在红章外沿镶一圈蓝点（见 _is_red）。
    着蓝这一步位图与矢量不同：位图有浓淡（扫描件、彩色标、软边），按密度映射；
    矢量颜色算子是精确值，仍是一律蓝图蓝（_recolor_rgb）。
    **代价是彩色位图不再保留原色**：灰度照片、彩色扫描、彩色 logo 的色相都会丢掉，
    只留下浓淡和一片蓝——需要保留原色时只能用原色合并模式。

    直接改写图像流与颜色空间，不依赖页面引用，因此对嵌套在注释外观里的
    签名/电子章位图同样有效。

    原先的软掩码（SMask）不会被改动；但源图用**色彩键 /Mask**（`/Mask [127 127]`
    这种按样本值抠背景的写法）时，解码出来的 alpha 必须转存成 /SMask 才能保住——
    理由见 _set_image_alpha()。
    """
    try:
        pix = fitz.Pixmap(fitz.csRGB, fitz.Pixmap(doc, xref))
    except Exception:
        return
    # 红章模式：整张就是红章的位图原样保留（先转蓝图、再把章盖回去）。
    # 放在最前面：这种图连颜色空间/流都不必重写，渲染结果与源文件逐像素一致。
    if keep_red and _is_red_seal_image(pix, _soft_mask_samples(
            doc, xref, pix.width, pix.height)):
        return
    w, h = pix.width, pix.height
    out, alpha = _tint_pixmap(pix, blue, white, keep_red)
    try:
        doc.update_stream(xref, out, new=False, compress=1)
        doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
        doc.xref_set_key(xref, "BitsPerComponent", "8")
        doc.xref_set_key(xref, "Width", str(w))
        doc.xref_set_key(xref, "Height", str(h))
        # 样本值已是解码后的 RGB，源图若带 /Decode 会被再解释一遍，必须清掉
        doc.xref_set_key(xref, "Decode", "null")
        if alpha is not None:
            _set_image_alpha(doc, xref, alpha, w, h)
    except Exception:
        pass


def _tint_pixmap(pix, blue, white, keep_red):
    """逐像素着色，返回 (RGB 字节, alpha 字节或 None)。规则与优先级见 _tint_image。

    分支：alpha == 0 → 底色白；三通道 ≥ _WHITE_MIN → 白；红章模式判红（含「红白过渡」）
    → 保留原色；其余按墨密度查表着蓝。

    ⭐ **白要压过红，覆盖顺序不能反**：tint=True 那条「红白过渡」判据对近白像素也成立
    （它只要求 R ≥ G/B、G/B ≥ 200，纯白 (255,255,255) 就满足），所以「判红者保留原色」
    必须写在「白→白」**之前**。反过来会把本该变白的近白像素（(255,253,253) 这类）按原样
    留住。这里靠的是掩码覆盖的先后顺序，看一眼改不出感觉——踩过这个坑才注释的。
    「alpha == 0 填白」放在最后统一覆盖：它只看 alpha 通道、不参与 RGB 分类，所以
    与上面两步的先后无所谓——alpha=0 的像素无论 RGB 是什么都填底色白。

    RGB 必须先转 **int16**：判据里有 `r - g`、`g - b` 这类差值，uint8 上做减法会回绕
    （0-255 变 1），判据直接失效。
    分块（_NP_BLOCK_PIXELS）只为压住峰值内存：int16 的 RGB 副本是 6 字节/像素，一张
    600dpi 的整页扫描几千万像素，不分块峰值能到几百 MB；块边界不影响结果。

    `pix.samples` 的长度按 PyMuPDF 的约定就是 h*w*n，reshape 对不上会抛 ValueError，
    由 to_blueprint 接住回退整页栅格化——宁可退化成慢路径，也不要默默产出一张坏图。
    """
    h, w, bpp = pix.height, pix.width, pix.n
    wr, wg, wb = white
    src = _np.frombuffer(pix.samples, dtype=_np.uint8).reshape(h, w, bpp)
    lut = _np.array(_density_lut(blue), dtype=_np.uint8)     # min 通道 → 蓝的深浅
    out = _np.empty((h, w, 3), dtype=_np.uint8)
    rows = max(1, _NP_BLOCK_PIXELS // w)
    for y in range(0, h, rows):
        block = src[y:y + rows]
        rgb = block[:, :, :3].astype(_np.int16)
        dst = out[y:y + rows]
        dst[...] = lut[rgb.min(axis=2)]
        if keep_red:
            # tint=True：栅格边缘的「红白过渡」也要留住（见 _is_red 第 ② 段判据）
            red = _is_red_expr(rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2], tint=True)
            dst[red] = rgb[red].astype(_np.uint8)
        dst[(rgb >= _WHITE_MIN).all(axis=2)] = (wr, wg, wb)   # 白压红，顺序见 docstring
        if bpp == 4:
            # 被抠掉的背景（色彩键 /Mask 落在第 4 个样本上）：填底色白，别按 RGB 分类。
            # 这些像素虽然不可见，颜色仍会参与缩放插值，而图章的定位框带 /BM /Darken
            # （逐通道取较小值），填成蓝图蓝会在章沿留下一圈暗边（实测 1740 个像素从白
            # 变暗红）。这条是渲染插值问题、与颜色分类无关。
            dst[block[:, :, 3] == 0] = (wr, wg, wb)
    alpha = src[:, :, 3].tobytes() if bpp == 4 else None
    return out.tobytes(), alpha


def _set_image_alpha(doc, xref, alpha, w, h):
    """把解码出来的 alpha 通道挂成 /DeviceGray 8 位 /SMask，并清掉色彩键 /Mask。

    色彩键 /Mask 是「按样本值匹配」的：数组长度必须是 2n 个整数（n = 颜色分量数），
    `/Mask [127 127]` 只对 1 分量的 Indexed/DeviceGray 合法，对 /DeviceRGB 就是无效值。
    _tint_image 把 /ColorSpace 改成 /DeviceRGB（分量的解释也跟着变了）之后，这条
    /Mask 要么失效、要么按新空间的数字误判——实测 测试04.pdf 的电子红章就是这样从
    「白底红章」变成一整片实心乱纹的。改成 /SMask 才与解码出来的 alpha 等价，
    而且与颜色空间无关。整张全不透明（没有 alpha=0 的像素）时无需挂掩码。
    """
    if alpha.count(255) == len(alpha):
        return
    smask = doc.get_new_xref()
    doc.update_object(smask, "<<>>")
    doc.update_stream(smask, alpha, new=True, compress=1)
    doc.xref_set_key(smask, "Type", "/XObject")
    doc.xref_set_key(smask, "Subtype", "/Image")
    doc.xref_set_key(smask, "Width", str(w))
    doc.xref_set_key(smask, "Height", str(h))
    doc.xref_set_key(smask, "ColorSpace", "/DeviceGray")
    doc.xref_set_key(smask, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "Mask", "null")
    doc.xref_set_key(xref, "SMask", f"{smask} 0 R")


def _collect_xobject_xrefs(doc, obj_xref):
    """返回 obj_xref 的 /Resources 或 /DR 里 /XObject 字典中所有 (name, target_xref)。"""
    out = []
    for key in ("Resources", "DR"):
        res = doc.xref_get_key(obj_xref, key)
        res_xref = None
        if res[0] == "xref":
            res_xref = int(res[1].split()[0])
        elif res[0] != "dict":
            continue
        if res_xref is not None:
            xo = doc.xref_get_key(res_xref, "XObject")
            if xo[0] == "xref":
                xo_str = doc.xref_object(int(xo[1].split()[0]), compressed=True)
            elif xo[0] == "dict":
                xo_str = xo[1]
            else:
                continue
        else:
            m = re.search(r"/XObject\s*<<(.*?)>>", res[1], re.S)
            if not m:
                continue
            xo_str = "<<" + m.group(1) + ">>"
        for name, xr in re.findall(r"/([^\s/<>]+)\s+(\d+)\s+\d+\s+R", xo_str):
            out.append((name, int(xr)))
    return out


def _collect_tree_images(doc, obj_xref, visited, images, masks):
    """递归收集 obj_xref 资源树里的所有 Image xref（只收集，不改写）。"""
    for _name, xr in _collect_xobject_xrefs(doc, obj_xref):
        st = doc.xref_get_key(xr, "Subtype")
        subtype = st[1] if st[0] != "null" else ""
        if subtype == "/Form":
            if xr in visited:
                continue
            visited.add(xr)
            _collect_tree_images(doc, xr, visited, images, masks)
        elif subtype == "/Image":
            if xr in images:
                continue
            images.add(xr)
            for mk in ("SMask", "Mask"):
                v = doc.xref_get_key(xr, mk)
                if v[0] == "xref":
                    masks.add(int(v[1].split()[0]))


def _recolor_tree(doc, obj_xref, blue, white, visited, images, masks, keep_red=False):
    """递归改写 obj_xref 资源树：改写所有 Form XObject 内容流，并收集位图及其掩码。"""
    for _name, xr in _collect_xobject_xrefs(doc, obj_xref):
        st = doc.xref_get_key(xr, "Subtype")
        subtype = st[1] if st[0] != "null" else ""
        if subtype == "/Form":
            if xr in visited:
                continue
            visited.add(xr)
            _recolor_content_xref(doc, xr, blue, white, keep_red)
            _recolor_tree(doc, xr, blue, white, visited, images, masks, keep_red)
        elif subtype == "/Image":
            if xr in images:
                continue
            images.add(xr)
            for mk in ("SMask", "Mask"):
                v = doc.xref_get_key(xr, mk)
                if v[0] == "xref":
                    masks.add(int(v[1].split()[0]))


def _annot_xrefs(doc, page_xref):
    """返回页面 /Annots 数组里的注释 xref 列表（不依赖 PyMuPDF 的 annots()）。"""
    ann = doc.xref_get_key(page_xref, "Annots")
    ann_str = None
    if ann[0] == "array":
        ann_str = ann[1]
    elif ann[0] == "xref":
        ann_str = doc.xref_object(int(ann[1].split()[0]), compressed=True)
    if not ann_str:
        return []
    return [int(x) for x in re.findall(r"(\d+)\s+\d+\s+R", ann_str)]


def _appearance_xrefs(doc, annot_xref):
    """返回注释 /AP 外观（/N /D /R）里的 Form XObject xref 列表。"""
    ap = doc.xref_get_key(annot_xref, "AP")
    ap_str = None
    if ap[0] == "xref":
        ap_str = doc.xref_object(int(ap[1].split()[0]), compressed=True)
    elif ap[0] == "dict":
        ap_str = ap[1]
    if not ap_str:
        return []
    return [int(x) for x in re.findall(r"/(?:N|D|R)\s+(\d+)\s+\d+\s+R", ap_str)]


def _recolor_stream_to_blue(page, blue, white, preserve_annot_xrefs=None,
                            keep_red=False):
    """把 page 上所有着色内容改为蓝图蓝（白→白、其余→蓝），保留矢量/文字/字体：

    1. 页面内容流本身；
    2. 页面 /Resources 下的 Form XObject（含嵌套）内容流；
    3. 注释（签名图章等）的 /AP 外观与 /DR 表单内容流；
    4. 页面里与注释里的位图（电子章、签名墨水、彩色标等）着色：白→白、
       红章模式的红→保留、其余按墨密度映射成蓝图蓝的深浅，软掩码保持原样；
       红章模式下整张是红章的位图**原样保留、一个字节都不改**（_is_red_seal_image）。

    preserve_annot_xrefs：需要保留原色（如红章）的注释 xref 集合，其外观与内部
    位图不改色。

    keep_red=True（蓝图红章）：除了上面的注释白名单，还会逐处检测颜色/像素，
    凡是红色（红章、红笔批注、红版图纸）一律保留原色不转蓝。
    """
    doc = page.parent
    preserve = set(preserve_annot_xrefs or ())

    # 预先收集「需保留原色」的注释外观里的位图，避免第 4/5 步被一并着色
    preserve_images = set()
    if preserve:
        pv_visited = set()
        for ax in preserve:
            for apx in _appearance_xrefs(doc, ax):
                if apx not in pv_visited:
                    pv_visited.add(apx)
                    _collect_tree_images(doc, apx, pv_visited, preserve_images, set())
            _collect_tree_images(doc, ax, pv_visited, preserve_images, set())

    # 1) 页面内容流
    data = page.read_contents()
    if data:
        s = data.decode("latin-1")
        new_s = _rewrite_stream(s, blue, white, keep_red)
        if new_s != s:
            xrefs = page.get_contents()
            if xrefs:
                doc.update_stream(xrefs[0], new_s.encode("latin-1"))
                for x in xrefs[1:]:
                    doc.update_stream(x, b"")

    visited = set()     # 已处理的 Form XObject xref
    images = set()      # 需要着色的位图 xref
    masks = set()       # 软掩码 xref（保持灰度不变）

    # 2) 页面资源树
    _recolor_tree(doc, page.xref, blue, white, visited, images, masks, keep_red)

    # 3) 注释外观（签名/图章等）；preserve 中的注释跳过，保留红章颜色
    for ax in _annot_xrefs(doc, page.xref):
        if ax in preserve:
            continue
        for apx in _appearance_xrefs(doc, ax):
            if apx not in visited:
                visited.add(apx)
                _recolor_content_xref(doc, apx, blue, white, keep_red)
                _recolor_tree(doc, apx, blue, white, visited, images, masks, keep_red)
        _recolor_tree(doc, ax, blue, white, visited, images, masks, keep_red)

    # 4) 兜底：把 page 已知的位图也纳入（get_images 会带回软掩码信息）
    try:
        for im in page.get_images(full=True):
            images.add(im[0])
            if im[1]:
                masks.add(im[1])
    except Exception:
        pass

    # 5) 给所有非掩码、且非保留的位图着色
    for xr in sorted(images):
        if xr in masks or xr in preserve_images:
            continue
        _tint_image(doc, xr, blue, white, keep_red)


# ===== 细线加粗（矢量，只加粗过细的线）=====
def _thicken_stream(s, min_pt):
    """把内容流里过细的线宽（w 算子）加粗到最小宽度，返回新字符串。

    线宽受当前变换矩阵(CTM)缩放影响，这里跟踪 cm/q/Q 的累计缩放系数，
    用「有效线宽 = w 值 × 缩放系数」判断是否过细；过细则把 w 值改大到使有效
    线宽达到 min_pt。只改 w 的操作数，其余原样保留，不影响 q/Q 配平。
    """
    tokens = _tokenize_stream(s)
    edits = []          # (start, end, replacement)
    pending = []        # 当前操作符之前的 operand tokens
    scale = 1.0         # 当前累计缩放系数
    scale_stack = []    # q/Q 缩放系数栈

    for kind, text, start, end in tokens:
        if kind != "op":
            pending.append((kind, text, start, end))
            continue

        if text == "cm":
            nums = [t for t in pending if t[0] == "num"]
            if len(nums) == 6 and all(t[0] == "num" for t in pending):
                a = float(nums[0][1]); b = float(nums[1][1])
                c = float(nums[2][1]); d = float(nums[3][1])
                det = a * d - b * c
                if det != 0:
                    scale *= abs(det) ** 0.5
        elif text == "q":
            scale_stack.append(scale)
        elif text == "Q":
            if scale_stack:
                scale = scale_stack.pop()
        elif text == "w":
            nums = [t for t in pending if t[0] == "num"]
            if len(nums) == 1 and all(t[0] == "num" for t in pending):
                w_val = float(nums[0][1])
                eff = w_val * scale
                if scale > 0 and eff < min_pt:
                    edits.append((nums[0][2], nums[0][3], f"{min_pt / scale:.6g}"))

        pending.clear()

    if not edits:
        return s

    edits.sort(key=lambda e: e[0])
    parts = []
    last = 0
    for st, en, rep in edits:
        parts.append(s[last:st])
        parts.append(rep)
        last = en
    parts.append(s[last:])
    return "".join(parts)


def _thicken_content_xref(doc, xref, min_pt):
    """把某个内容流对象（页面内容流或 Form XObject）里过细的线加粗。"""
    try:
        data = doc.xref_stream(xref)
    except Exception:
        return
    if not data:
        return
    s = data.decode("latin-1")
    new_s = _thicken_stream(s, min_pt)
    if new_s != s:
        doc.update_stream(xref, new_s.encode("latin-1"))


def _thicken_tree(doc, obj_xref, min_pt, visited):
    """递归加粗 obj_xref 资源树里所有 Form XObject 内容流的细线。"""
    for _name, xr in _collect_xobject_xrefs(doc, obj_xref):
        st = doc.xref_get_key(xr, "Subtype")
        subtype = st[1] if st[0] != "null" else ""
        if subtype == "/Form":
            if xr in visited:
                continue
            visited.add(xr)
            _thicken_content_xref(doc, xr, min_pt)
            _thicken_tree(doc, xr, min_pt, visited)


def thicken_lines(page, min_mm):
    """把 page 上所有过细的矢量线加粗到最小宽度 min_mm（毫米），保留矢量/文字/字体。

    处理：1) 页面内容流本身；2) /Resources 下的 Form XObject（含嵌套）。
    注释外观（签名/图章）与位图不含细线，不处理。
    """
    doc = page.parent
    min_pt = min_mm / PT_TO_MM

    # 1) 页面内容流
    data = page.read_contents()
    if data:
        s = data.decode("latin-1")
        new_s = _thicken_stream(s, min_pt)
        if new_s != s:
            xrefs = page.get_contents()
            if xrefs:
                doc.update_stream(xrefs[0], new_s.encode("latin-1"))
                for x in xrefs[1:]:
                    doc.update_stream(x, b"")

    # 2) 页面资源树里的 Form XObject（含嵌套）
    visited = set()
    _thicken_tree(doc, page.xref, min_pt, visited)


# ===== 细字加粗（检测字体粗细 + 伪加粗过细文字，矢量）=====
# 字重缓存不做模块级全局：font xref 只在单个文档内唯一，不同文档里同一个 xref
# 号指向的字体可能完全不同——process_pdf 每处理一页都会新建一个文档，前端一次
# 运行还要处理很多 PDF 且跨线程并行，用全局缓存会串味拿到别的文件的字重。
# 所以缓存在 thicken_text() 里按「一次调用 = 一个文档」创建，再逐层传下去。

def _os2_weight(buf):
    """从 TrueType/OpenType 字体缓冲区解析 OS/2 表的 usWeightClass。

    100=Thin, 300=Light, 400=Regular, 500=Medium, 700=Bold。解析失败返回 None。
    """
    try:
        if len(buf) < 12:
            return None
        import struct
        num_tables = struct.unpack(">H", buf[4:6])[0]
        for i in range(num_tables):
            off = 12 + i * 16
            if off + 16 > len(buf):
                break
            tag = buf[off:off + 4].decode("latin-1", "replace")
            if tag == "OS/2":
                toff = struct.unpack(">I", buf[off + 8:off + 12])[0]
                if toff + 6 <= len(buf):
                    return struct.unpack(">H", buf[toff + 4:toff + 6])[0]
                return None
    except Exception:
        return None
    return None


def _name_weight(basefont):
    """非内嵌字体：按 BaseFont 名称启发判断粗细等级。"""
    name = (basefont or "").lower()
    for kw in ("black", "heavy", "bold", "demi", "semibold", "semibd"):
        if kw in name:
            return 700
    if "medium" in name:
        return 500
    if "light" in name:
        return 300
    for kw in ("thin", "ultra", "hairline", "extralight"):
        if kw in name:
            return 100
    return 400


def _font_weight(doc, font_xref, cache):
    """读取字体粗细等级：内嵌字体解析 OS/2 表，否则按 BaseFont 名启发。

    cache 是 {font xref: usWeightClass}，用于避免重复解压字体；它必须与 doc
    一一对应（只有同一文档内 xref 才唯一），不可跨文档或跨线程复用。
    """
    if font_xref in cache:
        return cache[font_xref]
    weight = None
    try:
        name, ext, ftype, buf = doc.extract_font(font_xref)
        if buf:
            weight = _os2_weight(buf)
    except Exception:
        weight = None
    if weight is None:
        try:
            bf = doc.xref_get_key(font_xref, "BaseFont")
            bname = bf[1] if bf[0] != "null" else ""
            weight = _name_weight(bname.strip("/"))
        except Exception:
            weight = 400
    cache[font_xref] = weight
    return weight


def _resources_text(doc, obj_xref):
    """返回 obj_xref 的 /Resources 字典源码（内联或间接引用均解析为文本）。"""
    try:
        res = doc.xref_get_key(obj_xref, "Resources")
    except Exception:
        return ""
    if res[0] == "xref":
        try:
            return doc.xref_object(int(res[1].split()[0]))
        except Exception:
            return ""
    return res[1] if res[0] == "dict" else ""


def _parse_font_xrefs(doc, res_text):
    """从 /Resources 字典源码里解析 /Font 的 {资源名: font_xref}（/Font 可内联或间接引用）。"""
    m = re.search(r"/Font\s*(<<.*?>>|\d+\s+\d+\s+R)", res_text, re.S)
    if not m:
        return {}
    font_part = m.group(1)
    if re.fullmatch(r"\d+\s+\d+\s+R", font_part):
        try:
            font_text = doc.xref_object(int(font_part.split()[0]))
        except Exception:
            return {}
    else:
        font_text = font_part
    out = {}
    for mm in re.finditer(r"/(\w+)\s+(\d+)\s+(\d+)\s+R", font_text):
        try:
            out[mm.group(1)] = int(mm.group(2))
        except Exception:
            continue
    return out


def _font_weight_map(doc, obj_xref, cache):
    """把 obj_xref（页面或 Form XObject）资源里 /Font 解析为 {资源名: usWeightClass}。"""
    mapping = {}
    res_text = _resources_text(doc, obj_xref)
    if res_text:
        for name, fx in _parse_font_xrefs(doc, res_text).items():
            mapping[name] = _font_weight(doc, fx, cache)
    return mapping


def _thicken_text_stream(s, weight_map, max_weight, ratio):
    """把内容流里过细（常规体及更细）文字伪加粗，返回新字符串。

    字体选择（Tf）是文本状态，可出现在 BT 之外并跨文本对象持续生效，故这里全局
    跟踪 Tf/Tm/q/Q（字体与字号随 q/Q 存取），遇到文本显示算子 Tj/TJ/'/" 且当前
    字体 weight <= max_weight 时，在其文字串/数组操作数之前注入「2 Tr {w} w」：
    - 2 Tr：文字从「仅填充」改为「填充+描边」，描出字形轮廓实现伪加粗；
    - w：描边线宽（用户空间）= 比例 × 字号 × √|det(Tm)|，随字号缩放。

    描边颜色由后续 to_blueprint 在每个 BT 后注入的蓝色 RG 提供，这里不设色。
    """
    tokens = _tokenize_stream(s)
    edits = []          # (start, end, replacement) 或 (pos, pos, insert)
    pending = []        # 当前操作符之前的 operand tokens
    in_text = False
    font_name = None
    font_size = 1.0
    tm_scale = 1.0
    font_stack = []     # q/Q 保存 (font_name, font_size)

    def cur_stroke_on():
        w = weight_map.get(font_name) if font_name is not None else None
        return w is not None and w <= max_weight

    for kind, text, start, end in tokens:
        if kind != "op":
            pending.append((kind, text, start, end))
            continue

        if text == "q":
            font_stack.append((font_name, font_size))
        elif text == "Q":
            if font_stack:
                font_name, font_size = font_stack.pop()
        elif text == "BT":
            in_text = True
            tm_scale = 1.0          # BT 会把文本矩阵重置为单位阵
        elif text == "ET":
            in_text = False
        elif text == "Tf":
            names = [t for t in pending if t[0] == "name"]
            nums = [t for t in pending if t[0] == "num"]
            if names and len(nums) == 1:
                font_name = names[-1][1].strip("/")
                font_size = float(nums[0][1])
        elif text == "Tm":
            nums = [t for t in pending if t[0] == "num"]
            if len(nums) == 6:
                a = float(nums[0][1]); b = float(nums[1][1])
                c = float(nums[2][1]); d = float(nums[3][1])
                det = a * d - b * c
                if det != 0:
                    tm_scale = abs(det) ** 0.5
        elif text in ("Tj", "TJ", "'", '"') and in_text:
            if cur_stroke_on():
                w_val = ratio * font_size * tm_scale
                # 注入位置 = 文字串/数组操作数（opaque）之前，而不是 Tj 与其操作数之间，
                # 否则会打断文本显示算子的操作数导致文字消失；注入文本带前导空格，
                # 防止与前一个算子（如 Tr）紧贴成「Tr2」之类的非法关键字。
                pos = start
                for t in pending:
                    if t[0] == "opaque":
                        pos = t[2]
                        break
                edits.append((pos, pos, f" 2 Tr {w_val:.6g} w\n"))

        pending.clear()

    if not edits:
        return s

    edits.sort(key=lambda e: (e[0], e[1] - e[0]))
    parts = []
    last = 0
    for st, en, rep in edits:
        parts.append(s[last:st])
        parts.append(rep)
        last = en
    parts.append(s[last:])
    return "".join(parts)


def _thicken_text_tree(doc, obj_xref, fallback_map, max_weight, ratio, visited, cache):
    """递归伪加粗 obj_xref 资源树里所有 Form XObject 内容流的过细文字。"""
    for _name, xr in _collect_xobject_xrefs(doc, obj_xref):
        st = doc.xref_get_key(xr, "Subtype")
        subtype = st[1] if st[0] != "null" else ""
        if subtype != "/Form":
            continue
        if xr in visited:
            continue
        visited.add(xr)
        # Form XObject 用自己的 /Resources，缺失则继承页面 fallback
        weight_map = _font_weight_map(doc, xr, cache) or fallback_map
        data = doc.xref_stream(xr)
        if data:
            s = data.decode("latin-1")
            new_s = _thicken_text_stream(s, weight_map, max_weight, ratio)
            if new_s != s:
                doc.update_stream(xr, new_s.encode("latin-1"))
        _thicken_text_tree(doc, xr, fallback_map, max_weight, ratio, visited, cache)


def thicken_text(page, max_weight=400, ratio=0.05):
    """把 page 上所有过细（常规体及更细）的文字伪加粗，保留矢量/文字/字体。

    处理：1) 页面内容流本身；2) /Resources 下的 Form XObject（含嵌套）。
    注释外观（签名/图章）与位图不含正文文字，不处理。
    """
    doc = page.parent

    # 字重缓存：只在本次调用内有效（此时 doc 唯一，xref 才有意义），跨页/跨文件
    # 不能复用——每页所在文档不同，同样的 xref 号指向的字体也不同。
    weight_cache = {}

    # 页面 /Resources 的字体粗细映射
    fallback_map = _font_weight_map(doc, page.xref, weight_cache)

    # 1) 页面内容流
    data = page.read_contents()
    if data:
        s = data.decode("latin-1")
        new_s = _thicken_text_stream(s, fallback_map, max_weight, ratio)
        if new_s != s:
            xrefs = page.get_contents()
            if xrefs:
                doc.update_stream(xrefs[0], new_s.encode("latin-1"))
                for x in xrefs[1:]:
                    doc.update_stream(x, b"")

    # 2) 页面资源树里的 Form XObject（含嵌套）
    visited = set()
    _thicken_text_tree(doc, page.xref, fallback_map, max_weight, ratio, visited,
                       weight_cache)


def to_blueprint(page, dpi=300, blue=(22, 68, 155), white=(255, 255, 255),
                 preserve_annot_xrefs=None, keep_red=False):
    """把页面转为蓝图，返回一个新的单页 Document。

    优先用矢量方式：改写内容流颜色算子（白→白、其余→蓝），保留矢量线条与文字及其字体；
    位图（白→白、红章模式的红→保留、其余按墨密度映射成蓝图蓝的深浅，见 _blue_by_density；
    红章模式下整张是红章的位图原样保留，见 _is_red_seal_image）。
    preserve_annot_xrefs 传入需保留原色（红章）的注释 xref，其外观不被改色。
    keep_red 传入需保留图纸里红色内容（红章/红笔批注/红版图纸）时不转蓝。
    若矢量改写失败，则回退为 dpi 栅格化。

    注意：矢量改写会原地修改传入的 page（其所在 doc 是临时副本，不影响源文件），
    这样 preserve_annot_xrefs 的 xref 才能与 page 所在文档保持一致。
    """
    src_doc = page.parent
    try:
        _recolor_stream_to_blue(page, blue, white, preserve_annot_xrefs, keep_red)
    except Exception as e:
        print(f"  ⚠️ 矢量转蓝图失败，回退栅格化: {e}")
        return _to_blueprint_raster(page, dpi=dpi, blue=blue, white=white,
                                    keep_red=keep_red)
    af_src = _snapshot_acroform(src_doc)          # 必须在 insert_pdf 之前取
    out_doc = fitz.open()
    out_doc.insert_pdf(src_doc, from_page=page.number, to_page=page.number, annots=True)
    _add_acroform(out_doc, *_carry_acroform(src_doc, out_doc, [(page.number, 0)], af_src))
    return out_doc


def _to_blueprint_raster(page, dpi=300, blue=(22, 68, 155), white=(255, 255, 255),
                         keep_red=False):
    """栅格化转蓝图（回退方案）：整页渲染成图像后逐像素着色，规则与 _tint_image 完全相同
    （白→白、红章模式的红→保留、其余按墨密度着蓝）——着色的活直接交给 _tint_pixmap，
    这里只管渲染与回填。整页栅格化没有「哪张图是红章」这一层信息，
    所以走不了 _is_red_seal_image 那条整张豁免，红章的淡色边沿只能靠 _is_red(tint=True)
    的「红白过渡」那一档兜着。

    必须按 RGB 渲染：灰度图里彩色早被压成灰，红章模式的保红就没了依据。
    """
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB,
                          alpha=False)
    if pix.n < 3:                  # csRGB 渲染照说不该出现，兜个底（着色规则要 3 通道）
        pix = fitz.Pixmap(fitz.csRGB, pix)
    # 着色直接复用 _tint_image 用的那个 _tint_pixmap，不在这里再写一遍循环：规则本来就是
    # 同一套（白 / 红章模式的红 / 其余按墨密度着蓝），复制一份跑偏过一次，别再复制。
    # 整页渲染 alpha=False，所以不会有 alpha 通道要挂。
    out, _ = _tint_pixmap(pix, blue, white, keep_red)
    rgb = fitz.Pixmap(fitz.csRGB, pix.width, pix.height, out, False)
    out_doc = fitz.open()
    # 以页面显示尺寸为准（page.rect 已含旋转），避免像素取整带来的尺寸漂移
    w = page.rect.width
    h = page.rect.height
    out_page = out_doc.new_page(width=w, height=h)
    out_page.insert_image(fitz.Rect(0, 0, w, h), pixmap=rgb)
    return out_doc

# ===== 处理单个PDF（使用 PyMuPDF）=====
def process_pdf(input_pdf, output_dir=None, merge_doc=None, prefix_size=True,
                page_cb=None):
    """处理单个 PDF。

    - 非 A3/A4 页面：拆分 + 自动旋转（可关，ENABLE_AUTO_ROTATE）+ 扁平化签名，
      输出单页 PDF 到 output_dir。
    - A3/A4 页面：转蓝图或原色（不旋转）+ 扁平化签名，逐页追加到 merge_doc（用于最后合并）。

    page_cb() 每处理完一页调用一次（含失败页）。按「页」而不是按「文件」回调，
    所以单个多页文件也能逐页推进进度——用 progress_cb（按文件）时单文件只会跳一次。

    返回 (all_a3a4, all_ok)：
      all_a3a4 = 该文件所有页面都是 A3/A4（决定是否可删除源文件）
      all_ok   = 所有页面都处理成功
    """
    input_path = Path(input_pdf)
    if not input_path.is_file():
        print(f"❌ 文件不存在: {input_pdf}")
        return False, False

    if output_dir is None:
        output_dir = input_path.parent / f"{input_path.stem}_拆分后"
    else:
        output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        doc = fitz.open(input_pdf)
    except Exception as e:
        print(f"❌ 无法读取 PDF: {input_path.name}，错误: {e}")
        return False, False

    total_pages = len(doc)
    if total_pages == 0:
        print(f"⚠️ PDF 文件没有页面: {input_path.name}")
        doc.close()
        return False, False

    digits = len(str(total_pages))
    base_name = input_path.stem
    safe_base = "".join(c for c in base_name if c.isalnum() or c in (' ', '-', '_', '。', '·', '.'))

    all_a3a4 = True
    all_ok = True

    # 源文档的表单字段清单：只能在第一次 insert_pdf 之前取一次（之后源 /Fields 会被清空）
    src_af = _snapshot_acroform(doc)

    for i in range(total_pages):
        try:
            page = doc[i]

            # ----- 获取原始尺寸（不受旋转影响）-----
            mediabox = page.mediabox
            orig_w_pt = mediabox.width
            orig_h_pt = mediabox.height
            size_name, match_kind = get_standard_size_name(orig_w_pt * PT_TO_MM, orig_h_pt * PT_TO_MM)
            this_is_a3a4 = is_a3a4(size_name)
            if not this_is_a3a4:
                all_a3a4 = False

            # ----- 创建新文档并复制页面（保留注释）-----
            new_doc = fitz.open()
            new_doc.insert_pdf(doc, from_page=i, to_page=i, annots=True)
            new_page = new_doc[0]
            # 签名/图章字段就是页面注释本身，insert_pdf 只搬页面不搬 catalog 的 /AcroForm，
            # 这里按注释顺序把本页的字段接力过来（src_af 在循环外取，见 _snapshot_acroform）
            _add_acroform(new_doc, *_carry_acroform(doc, new_doc, [(i, 0)], src_af))

            # ========== 扁平化签名控件（保留外观，删除控件）==========
            # 返回签名注释 xref，供「转蓝图红章」模式保留红章颜色
            sig_xrefs = flatten_signature_widgets(new_page)

            # ========== 统一页面尺寸 / 对齐标准尺寸（都在加粗之前）==========
            # 必须放在加粗之前：thicken_lines 靠内容流里的 CTM 累计算线宽，缩放矩阵前插在
            # 它前面，算出来的有效宽度才是对的（放后面会差一个 s）。
            # 统一尺寸优先：它把所有页面（不论原尺寸）都缩到目标尺寸，已经包含了「对齐
            # 标准 A3/A4」这件事，两个都开着只会缩两遍，所以走统一就不再对齐。
            if UNIFY_PAGE_SIZE:
                unify_page_to_size(new_page, unify_target_name())
            elif SNAP_A3A4_TO_STANDARD and this_is_a3a4 and MERGE_A3A4 \
                    and should_snap_to_standard(size_name, match_kind):
                snap_page_to_standard_size(new_page, size_name)

            # ========== 自动旋转（按「缩放后的尺寸」判断，可关）==========
            # 用户要求：走统一尺寸的页一律先缩到目标尺寸，再拿**目标尺寸**套旋转规则
            # （A3 缩成 A2 就算 A2，A2 不是 A3/A4 → 照旧横版转竖版；缩成 A3/A4 → 一律不转）。
            # 不统一时仍按原始尺寸判断，老行为一字不变。
            # 必须放在统一之后：统一尺寸的目标框方向是跟着「当时的显示方向」定的，缩放先做完
            # 这里拿到的 mb / rotation 才是最终要旋转的那一页。
            # ENABLE_AUTO_ROTATE 关掉时整步跳过，页面保持原方向（尺寸/加粗/转蓝图照旧）。
            effective_is_a3a4 = is_a3a4(unify_target_name()) if UNIFY_PAGE_SIZE else this_is_a3a4
            if ENABLE_AUTO_ROTATE and not effective_is_a3a4:
                mb = new_page.mediabox                          # 不受 /Rotate 影响
                rot = new_page.rotation % 360
                if rot in (90, 270):                            # 显示宽高与 MediaBox 相反
                    effective_w, effective_h = mb.height, mb.width
                else:
                    effective_w, effective_h = mb.width, mb.height

                if effective_w > effective_h:
                    # 视觉横版 → 左旋90转竖版
                    new_page.set_rotation((rot - 90) % 360)
                else:
                    # 视觉竖版 → 旋转180°
                    new_page.set_rotation((rot + 180) % 360)

            # ========== 加粗过细的线（矢量，只加粗低于最小宽度的线）==========
            if ENABLE_THICKEN_LINES:
                thicken_lines(new_page, THIN_LINE_MIN_MM)

            # ========== 加粗过细的文字（矢量，只加粗常规体及更细的字体）==========
            if ENABLE_THICKEN_TEXT:
                thicken_text(new_page, THICKEN_TEXT_MAX_WEIGHT, THICKEN_TEXT_STROKE_RATIO)

            # ========== 合并 / 颜色 ==========
            # 「合并」与「颜色」现在是两个独立开关：合并只管 A3/A4 页要不要收进合并文档，
            # 颜色只管这些页画成什么样。红章模式只是转蓝图多一层「红不刷蓝」，两个颜色的
            # 适用范围完全一致：A3/A4 页（统一尺寸时是所有页），非 A3/A4 一律走下面的
            # 原色单页拆分（除非开了统一尺寸，那时所有页都已是目标尺寸）。
            red_seal = ENABLE_BLUEPRINT_RED_SEAL

            # 合并口径：不开统一尺寸时照旧「只有 A3/A4 进合并文档」；开了统一尺寸后
            # 所有页都已是目标尺寸，「合不合并」只看目标尺寸——A3/A4 合并，A0/A1/A2
            # 不合并、逐页输出（用户明确要求）。
            if UNIFY_PAGE_SIZE:
                will_merge = MERGE_A3A4 and unify_target_name() in UNIFY_MERGE_SIZES
            else:
                will_merge = MERGE_A3A4 and this_is_a3a4

            # 转蓝图的适用范围：A3/A4 页照旧；统一尺寸模式下所有页都按目标尺寸输出，
            # 颜色模式同样生效（目标不是 A3/A4 时只是不合并，蓝该转还是要转）。
            do_blueprint = bool(red_seal or ENABLE_BLUEPRINT) and (this_is_a3a4 or UNIFY_PAGE_SIZE)

            out_doc = new_doc
            if do_blueprint:
                # 转蓝图（红章模式保留签名/红章颜色，并逐处检测红色不转蓝）。
                out_doc = to_blueprint(new_page, dpi=BLUEPRINT_DPI,
                                       blue=BLUEPRINT_BLUE,
                                       white=BLUEPRINT_BACKGROUND,
                                       preserve_annot_xrefs=(sig_xrefs if red_seal else None),
                                       keep_red=(red_seal and BLUEPRINT_RED_SEAL_KEEP_RED))

            if will_merge and merge_doc is not None:
                # 合并：转蓝图 / 原色合并共用这一支，逐页追加到 merge_doc，由调用方按组合并
                af_src = _snapshot_acroform(out_doc)
                merge_doc.insert_pdf(out_doc)
                _add_acroform(merge_doc, *_carry_acroform(
                    out_doc, merge_doc, [(0, len(merge_doc) - 1)], af_src))
            else:
                # 不合并（非 A3/A4、或统一尺寸但目标不是 A3/A4、或没勾任何合并模式）：
                # 输出单页。统一尺寸时文件名里的尺寸写**目标尺寸**——原图尺寸已经对不上
                # 输出文件了，照原样写只会误导。
                page_str = str(i + 1).zfill(digits)
                if prefix_size:
                    if UNIFY_PAGE_SIZE:
                        final_size_name = unify_target_name()
                    else:
                        final_size_name = size_name if size_name != "其他" else "未知"
                    filename = f"{safe_base}_{page_str}_{final_size_name}.pdf"
                else:
                    filename = f"{safe_base}_{page_str}.pdf"
                output_path = output_dir / filename
                # deflate_images=True 压缩未压缩的图像，避免文件过大
                out_doc.save(output_path, garbage=4, deflate=True, deflate_images=True)

            if out_doc is not new_doc:
                out_doc.close()
            new_doc.close()

        except Exception as e:
            print(f"  ❌ 页 {i+1} 处理失败: {e}")
            all_ok = False
        finally:
            # 每页处理完（含失败页）都回调一次，供调用方驱动按页进度条
            if page_cb is not None:
                page_cb()

    doc.close()
    return all_a3a4, all_ok


# ===== 并行处理辅助 =====
def process_files_parallel(files, progress_cb=None, page_cb=None):
    """并行处理 (pdf, out_dir) 列表，返回与输入同序的 per-file A3/A4 merge_doc 列表。

    每个文件在独立线程中打开、处理（单页拆分直接写入 out_dir），
    A3/A4 页累积到各自的 merge_doc；调用方随后按原顺序合并，保证页面顺序不变。
    progress_cb() 在主线程中每完成一个文件调用一次；page_cb() 每完成一页调用一次
    （并行时由各工作线程调用，回调实现必须线程安全——只是计数/投递队列就没问题）。
    """
    n = len(files)
    if n == 0:
        return []

    def _one(item):
        idx, pdf, out_dir = item
        md = fitz.open()
        try:
            process_pdf(pdf, output_dir=out_dir, merge_doc=md, page_cb=page_cb)
        except Exception as e:
            print(f"  ❌ {Path(pdf).name} 处理失败: {e}")
        return idx, md

    workers = MAX_WORKERS if MAX_WORKERS >= 1 else (os.cpu_count() or 4)
    results = [None] * n

    if workers <= 1 or n <= 1:
        for idx, (pdf, out_dir) in enumerate(files):
            _, md = _one((idx, pdf, out_dir))
            results[idx] = md
            if progress_cb:
                progress_cb()
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_one, (idx, pdf, out_dir))
                       for idx, (pdf, out_dir) in enumerate(files)]
            for fut in as_completed(futures):
                idx, md = fut.result()
                results[idx] = md
                if progress_cb:
                    progress_cb()
    return results


# ===== 等待任意按键 =====
def wait_any_key(message="按任意键退出..."):
    """在交互式控制台里暂停等待按键（双击/拖拽运行时便于看清输出）。

    非交互环境直接返回，避免挂死。判据是 stdin 与 stdout 都是终端：
    msvcrt.getch() 读的是控制台、不看 sys.stdin，只看 stdin 不足以判断——输出被
    重定向/捕获时（自动化调用、包装脚本、定时任务）stdin 可能仍是终端，此时暂停
    毫无意义，只会挂住调用方。自动化时也可设环境变量 YQ_NO_PAUSE=1 强制跳过。
    """
    if os.environ.get("YQ_NO_PAUSE"):
        return
    try:
        interactive = (bool(sys.stdin) and sys.stdin.isatty()
                       and bool(sys.stdout) and sys.stdout.isatty())
    except Exception:
        interactive = False
    if not interactive:
        return
    print(message)
    try:
        import msvcrt
        msvcrt.getch()
    except Exception:
        try:
            input("按回车键退出...")
        except Exception:
            pass

# ===== 生成不重复的文件路径 =====
def _unique_path(path):
    """若 path 已存在，则追加 _2、_3… 避免覆盖。"""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    n = 2
    while True:
        p = path.with_name(f"{stem}_{n}{suffix}")
        if not p.exists():
            return p
        n += 1


# ===== 主入口 =====
def main():
    # 依赖检查
    try:
        import fitz
    except ImportError:
        print("❌ 未安装 PyMuPDF 库，请先安装: pip install PyMuPDF")
        wait_any_key()
        sys.exit(1)
    try:
        from tqdm import tqdm
    except ImportError:
        print("❌ 未安装 tqdm 库，请先安装: pip install tqdm")
        wait_any_key()
        sys.exit(1)

    globals()['fitz'] = fitz
    globals()['tqdm'] = tqdm

    args = sys.argv[1:]
    if not args:
        print("❌ 请将 PDF 文件或文件夹拖拽到此脚本图标上运行")
        wait_any_key()
        return

    # ----- 解析拖入路径 -----
    folders = [Path(arg.strip('"').strip("'")) for arg in args if Path(arg.strip('"').strip("'")).is_dir()]
    file_args = [Path(arg.strip('"').strip("'")) for arg in args if Path(arg.strip('"').strip("'")).is_file() and Path(arg.strip('"').strip("'")).suffix.lower() == '.pdf']

    # tasks = (pdf, out_dir, source_dir, merge_target)
    #   source_dir 用于「每个文件夹合并一个」
    #   merge_target 为合并 PDF 的输出目录：放到来源子目录的上一级
    #     （顶层 PDF 的来源目录就是被拖入的文件夹本身，没有上一级，回到 output_root）
    tasks = []
    for folder in folders:
        output_root = folder.parent / f"{folder.name}_拆分后"
        for pdf in sorted_pdfs(folder):
            # 跳过自己生成的合并结果，避免重复合并
            if is_merge_output_name(pdf.stem):
                continue
            rel_path = pdf.relative_to(folder)
            out_dir = output_root / rel_path.parent
            # rel_path.parent 是来源子目录；再取一次 .parent 得上一级。
            # 顶层 PDF 的 rel_path.parent 与它的 .parent 都是 '.'，pathlib 会折叠掉，落回 output_root
            merge_target = output_root / rel_path.parent.parent
            tasks.append((pdf, out_dir, pdf.parent, merge_target))

    for pdf_file in file_args:
        # 拖入单个/多个 PDF：每个 PDF 独立成组，输出到 {PDF名}_拆分后
        out_dir = pdf_file.parent / f"{pdf_file.stem}_拆分后"
        tasks.append((pdf_file, out_dir, pdf_file, out_dir))

    # 去重
    seen = set()
    unique_tasks = []
    for pdf, out_dir, src_dir, merge_target in tasks:
        if pdf not in seen:
            seen.add(pdf)
            unique_tasks.append((pdf, out_dir, src_dir, merge_target))
    tasks = unique_tasks

    if not tasks:
        print("❌ 未找到任何可处理的 PDF 文件。")
        wait_any_key()
        return

    # 按源目录分组（保持顺序）
    groups = {}
    for pdf, out_dir, src_dir, merge_target in tasks:
        groups.setdefault(src_dir, []).append((pdf, out_dir, merge_target))

    print(f"📁 共发现 {len(tasks)} 个 PDF 文件待处理。")
    # 颜色与合并是两条独立的线：颜色说「画成什么样」，合并说「要不要合成一份」
    if ENABLE_BLUEPRINT_RED_SEAL:
        color_desc = "转蓝图红章（红章/红笔保留原色）"
    elif ENABLE_BLUEPRINT:
        color_desc = "转蓝图"
    else:
        color_desc = "原色"
    if UNIFY_PAGE_SIZE:
        tgt = unify_target_name()
        print(f"   · 统一尺寸：所有图纸等比缩放居中到 {tgt}，贴合后多余部分补白边；")
        if tgt not in UNIFY_MERGE_SIZES:
            print(f"   · 合并：目标尺寸不是 {'/'.join(UNIFY_MERGE_SIZES)}，不合并，"
                  f"逐页输出到 '_拆分后' 目录（{color_desc}）；")
        elif MERGE_A3A4:
            print(f"   · 合并：目标尺寸是 {tgt}，缩放后按文件夹合并（{color_desc}），源文件保留；")
        else:
            print(f"   · 合并：未勾合并，缩放后逐页输出到 '_拆分后' 目录（{color_desc}）；")
    elif MERGE_A3A4:
        print(f"   · A3/A4：{color_desc}并按文件夹合并，源文件保留；")
    else:
        print(f"   · A3/A4：{color_desc}，按单页拆分输出；")
    if not UNIFY_PAGE_SIZE and SNAP_A3A4_TO_STANDARD and MERGE_A3A4:
        print("   · 尺寸对齐：要合并的 A3/A4 页等比缩放居中到标准尺寸（加长页保持原样）；")
    if UNIFY_PAGE_SIZE:
        _tgt = unify_target_name()
        if not ENABLE_AUTO_ROTATE:
            print("   · 旋转：已关闭，缩放后页面保持原方向；")
        elif _tgt in UNIFY_MERGE_SIZES:
            print(f"   · 旋转：目标 {_tgt} 属 A3/A4，一律不旋转；")
        else:
            print(f"   · 旋转：按缩放后的 {_tgt} 走旋转规则（横版转竖版、竖版再转 180°）；")
    elif ENABLE_AUTO_ROTATE:
        print("   · 非 A3/A4：仅旋转，拆分输出到 '_拆分后' 目录。")
    else:
        print("   · 非 A3/A4：不旋转（保持原方向），拆分输出到 '_拆分后' 目录。")
    if ENABLE_THICKEN_LINES:
        _presets = " / ".join(f"{k} {v:.2f}mm" for k, v in THIN_LINE_PRESETS.items())
        print(f"   · 细线加粗：低于 {THIN_LINE_MIN_MM:.2f}mm 的线统一加粗到 {THIN_LINE_MIN_MM:.2f}mm"
              f"（界面可选强度：{_presets}）；")
    if ENABLE_THICKEN_TEXT:
        print(f"   · 细字加粗：常规体及更细（≤{THICKEN_TEXT_MAX_WEIGHT}）的文字统一伪加粗；")
    print("⏳ 开始处理...\n")

    with tqdm(total=len(tasks), desc="处理进度", unit="个文件") as pbar:
        for src_dir, files in groups.items():
            merge_target = files[0][2]  # 组内所有文件共享同一合并输出目录
            # 并行处理本组的所有文件（结果按原顺序返回，合并时保持页面顺序）
            file_pairs = [(pdf, out_dir) for pdf, out_dir, _mt in files]
            merge_docs = process_files_parallel(file_pairs, progress_cb=pbar.update)

            merge_doc = fitz.open()
            for md in merge_docs:
                if md is not None and len(md) > 0:
                    base = len(merge_doc)
                    af_src = _snapshot_acroform(md)      # 必须在 insert_pdf 之前取
                    merge_doc.insert_pdf(md)
                    # 再并一层：把每个文件文档里的字段接力到最终合并文档
                    _add_acroform(merge_doc, *_carry_acroform(
                        md, merge_doc, [(k, base + k) for k in range(len(md))], af_src))
                if md is not None:
                    md.close()

            # 合并该目录的 A3/A4：只输出一份，放到来源子目录的上一级（见 tasks 构建处的 merge_target）
            if len(merge_doc) > 0:
                # 文件夹模式按子文件夹命名；拖入 PDF 文件模式按 PDF 文件名命名
                base_name = src_dir.name if src_dir.is_dir() else src_dir.stem
                merge_name = merge_output_name(base_name, merge_doc)
                if merge_target is None:
                    # 兜底：无显式输出目录时放到 {源目录名}_拆分后
                    merge_target = src_dir.parent / f"{src_dir.name}_拆分后"
                merge_target.mkdir(parents=True, exist_ok=True)
                out_path = _unique_path(merge_target / merge_name)
                try:
                    merge_doc.save(out_path, garbage=4, deflate=True, deflate_images=True)
                    print(f"  📘 已合并 {len(merge_doc)} 页 A3/A4 -> {out_path}")
                except Exception as e:
                    print(f"  ❌ 合并失败 {out_path}: {e}")
            merge_doc.close()

    print("\n🎉 全部处理完成！")
    wait_any_key()

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\n❌ 程序发生未捕获的异常: {e}")
        import traceback
        traceback.print_exc()
        wait_any_key()
