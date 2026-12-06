#!/usr/bin/env python3
"""Rename the merged font family to 'JetHan Mono' (all weights).

Why a rename at all:
  Source Han Mono / Noto Sans Mono CJK OFL declares "Source"/"Noto" as
  Reserved Font Name, so a derivative must not carry those names.
  "JetHan Mono" avoids every reserved string (and JetBrains Mono's OFL
  has no Reserved Font Name clause at all).

This script REBUILDS the name table instead of patching a few IDs, so no
leftover metadata from either upstream survives:

  - deleted leftovers: 7 (trademark - described JetBrains Mono, wrong font),
    12 (designer URL - JetBrains only), 250+ (JetBrains variable-font axis
    names like "Broken equals ligatures")
  - nameID 0/9/10 now credit BOTH upstream projects (OFL requires the
    copyright notices of the original fonts be preserved)
  - nameID 5 gets its own version, not JetBrains' 2.304

Metadata completeness audit (why certain fields are (re)written here):
  - fontTools Merger behavior that produced WRONG metadata in the merged
    font: head.fontRevision = max(2.304, 2.004) -> contradicted nameID 5
    "Version 1.000"; head.created/modified = current_time -> build date
    instead of a meaningful, reproducible date.  Both are pinned here.
  - nameID 11 (vendor URL) pointed to JetBrains only, so the merger's
    value was wrong - but the DERIVATIVE has its own home, so instead of
    leaving the field absent we now set it to the JetHan Mono repo
    (nameID 8 manufacturer filled the same way; nameID 7 trademark and
    12 designer URL stay intentionally absent: no reserved names may be
    used, and the designers are already credited in nameID 9).
  - OS/2.achVendID: Merger keeps the first font's 'JB' - a merged
    derivative claiming JetBrains' vendor ID is misleading; set 'JHM '.
  - OS/2 ulUnicodeRange1-4: Merger ORs the two sources' declarations,
    but a mapping can exist in the merged cmap WITHOUT either source
    declaring its bit (real case: bit34 U+20DD combining enclosing,
    bit62 U+FB01 latin ligature - both from JetBrains cmap, neither
    declared by JetBrains).  Bits are now RECOMPUTED from the merged
    cmap using the authoritative OS/2 range table (os2_ranges.py,
    generated from HarfBuzz) and OR'd in - never cleared.

Multi-weight naming follows the Microsoft legacy family/subfamily model:
  - RIBBI styles (Regular/Bold):  nameID 1 = "JetHan Mono",
    nameID 2 = "Regular"/"Bold"  -> apps can style-link them
  - other weights (Thin .. ExtraBold/Black): nameID 1 = "JetHan Mono <Weight>"
    (legacy family), nameID 2 = "Regular" (legacy subfamily), and the
    typographic pair nameID 16 = "JetHan Mono" / 17 = "<Weight>" carries the
    real grouping.  This is exactly how Noto/JetBrains ship their statics.
  - fsSelection REGULAR(0x40)/BOLD(0x20) bits and head.macStyle bold bit are
    enforced per weight so apps don't mis-detect RIBBI status.

Also writes output/JetHanMono-OFL.txt (both copyright headers + OFL 1.1
body) for distribution compliance.

Usage: rename.py <font.ttf> [more.ttf ...]
"""
import os
import sys
from bisect import bisect_right
from datetime import datetime

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from os2_ranges import OS2_RANGES  # noqa: E402  (generated, same dir)

FAMILY = "JetHan Mono"
VERSION = "1.007"   # 1.007: OS/2.xAvgCharWidth 按旧版加权公式重算为拉丁格宽 600。
                    #        根因: Merger 收尾把 xAvgCharWidth 重算为全部非零宽度
                    #        字形的算术平均 (现行 spec 写法), CJK 占 96% 的合并
                    #        字体被拉到 1176; 而 GDI 无视微软"勿依赖此值排版"的
                    #        警告, 把 tmAveCharWidth 当 DBCS 半格宽 -> 全角步进
                    #        = 2x1176 = 2352, 每个汉字多出约一个格宽的空白
                    #        (fontview/Ditto 异常空白的根因, CI Windows 探针
                    #        run 47643849616 实锤)。Sarasa Gothic 显式设
                    #        xAvgCharWidth=拉丁格宽 (500), JetBrains Mono 上游
                    #        也是 600, 使 2x tmAve == CJK 步进, 两套规则下都正确。
                    #        审计 M18 锁定。
                    # 1.006: OS/2 ulCodePageRange 按合并后 cmap 重算 (fontTools 内置
                    #        FontForge 算法 recalcCodePageRanges): 补齐 Big5(950) 位,
                    #        清理上游遗留的 reserved 位, 使 GDI charset 声明与 cmap
                    #        完全一致 (Sarasa/Maple/ufo2ft 同款做法, 审计 M17 锁定)。
                    #        fontview.exe/Ditto 中文空白全量取证见 probe 分支报告:
                    #        cmap f4 二分查找 42798 码点零失败/maxp 实算精确/
                    #        FreeType 全字形加载零错误/bbox 与 lsb 全局一致。
                    # 1.005: nameID 10 标注方案归属 (Variant: Centered/Scaled),
                    #        解决"两方案同名无法辨识已装哪个"的排查难题
                    #        (不改家族名/PS 名, 双方案照旧同名共存);
                    # 1.004: 发行重构 -- 4 压缩包 (居中/缩放 x ttf/woff2, 包内无后缀)
                    #        + 32 个散装字体资产 (文件名带 -Centered/-Scaled 后缀);
                    # 1.003: 居中/缩放双变体分包发布 (字体内名不变); 1.002: v3 几何定版
                    # (CJK 不缩放+水平居中, 回退 v2 x1.2); 1.001: 补齐元数据
BUILDER = "fontbuild"

# fontRevision/nameID 5 一致性 + 构建可复现: 固定为当前版发布日.
# (fontTools Merger 会把 fontRevision 取 max(2.304, 2.004); 而
#  head.created/modified 除了被 Merger 写成构建时刻, TTFont.save 还会因
#  recalcTimestamp=True 再次用当前时间覆盖 modified -- 所以除固定值外
#  还必须关掉 recalcTimestamp, 见 rename_font 内)
# fontTools 内部把这两个字段存为 Mac 纪元 (1904-01-01) 整秒
RELEASE_DATE_STR = "2026-12-06 00:00:00"
RELEASE_DATE = int(
    (datetime.fromisoformat(RELEASE_DATE_STR) - datetime(1904, 1, 1)).total_seconds()
)

# 厂商/元数据标识 (不再沿用 JetBrains 的 'JB')
VEND_ID = "JHM "
MANUFACTURER = "The JetHan Mono Project Authors"
VENDOR_URL = "https://github.com/QZLin/JetHanMono"

# usWeightClass -> subfamily/weight name (Microsoft + Google Fonts naming)
WEIGHT_NAMES = {
    100: "Thin",
    200: "ExtraLight",
    300: "Light",
    400: "Regular",
    500: "Medium",
    600: "SemiBold",
    700: "Bold",
    800: "ExtraBold",
    900: "Black",
}
RIBBI = ("Regular", "Bold")

# JetBrains Mono's vertical metrics (upm=1000): hhea 1020/-300/0 and
# OS/2 win/typo identical.  The merged font must copy these EXACTLY so the
# editor line height is indistinguishable from plain JetBrains Mono.
JB_V_ASCENT = 1020
JB_V_DESCENT = -300

# fsSelection bits
FS_ITALIC = 0x0001
FS_BOLD = 0x0020
FS_REGULAR = 0x0040
# head.macStyle bits
MAC_BOLD = 0x0001
MAC_ITALIC = 0x0002

COPYRIGHT = (
    "Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)\n"
    "Copyright 2014-2021 Adobe (http://www.adobe.com/)\n"
    "JetHan Mono is a merged derivative of JetBrains Mono and Source Han Mono "
    "(via Noto Sans Mono CJK SC), licensed under the SIL Open Font License 1.1."
)
DESIGNER = (
    "Philipp Nurullin, Konstantin Bulenkov (JetBrains Mono); "
    "Ryoko NISHIZUKA, Paul D. Hunt (Source Han Mono)"
)
DESCRIPTION_BASE = (
    "Merged monospace font: JetBrains Mono glyphs (Latin, code, programming "
    "ligatures) take priority; Source Han Mono glyphs fill Chinese/CJK. "
    "Ligatures via JetBrains GSUB (calt) preserved; CJK advances snapped to "
    "1200/1000em = exactly 2x the Latin 600u advance (terminal 2:1). "
    "Two CJK geometry variants ship per release under the same family name: "
    "Centered (unscaled outlines, centered in the 1200u cell) and Scaled "
    "(outlines x1.2 to fill the cell)."
)

# 方案归属句 (追加在 DESCRIPTION_BASE 之后, 随每个字体文件落盘):
# 两方案共用家族名 "JetHan Mono" (设计使然), 因此从字体属性里无从分辨
# 装的是哪套 -- 1.005 起在描述字段末尾写死本文件所属方案, 供用户/审计辨识。
VARIANT_TEXT = {
    "centered": "Variant of this file: Centered.",
    "scaled": "Variant of this file: Scaled.",
}


def description_for(variant):
    return f"{DESCRIPTION_BASE} {VARIANT_TEXT[variant]}"


# 变体几何检测 (判据与 scale_cjk.py 的 probe 同源, 以 中 字墨高为准):
# centered = 上游未缩放 (中 墨高 ~919u <= 1000); scaled = 双轴 x1.2 (~1103u).
# 两者墨高区间 (<=1000 与 (1000,1200]) 无重叠, 不会互相误判;
# > 1200 说明被缩放了两次, 视为未知并拒绝。
V2_INK_TELL = 1000
SCALED_INK_MAX = 1200


def detect_variant(font):
    """按 中 字实际几何判定变体: 'centered' / 'scaled' / None(无法判定)."""
    g = font.getBestCmap().get(0x4E2D)
    if g is None:
        return None
    glyph = font["glyf"][g]
    if glyph.numberOfContours <= 0:
        return None
    if font["hmtx"][g][0] != 1200:
        return None
    coords, _ends, _flags = glyph.getCoordinates(font["glyf"])
    ys = [p[1] for p in coords]
    ink = max(ys) - min(ys)
    if ink <= V2_INK_TELL:
        return "centered"
    if ink <= SCALED_INK_MAX:
        return "scaled"
    return None


# IDs we fully control (rebuilt from scratch below); 8/11 vendor identity
# + 16/17 typographic pair added per weight.  7 (trademark) and 12
# (designer URL) stay absent ON PURPOSE (see module docstring).
SET_IDS = (0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14, 16, 17)


def set_name(font, nameID, value):
    """Set one record on Windows(3,1,en-US) + Macintosh(1,0,Roman/English).

    Mac Roman cannot encode arbitrary text (e.g. CJK) - skip the Mac record
    for non-ASCII values rather than risking a save-time encode error.
    """
    name = font["name"]
    name.names = [r for r in name.names if r.nameID != nameID]
    name.setName(value, nameID, 3, 1, 0x409)  # Windows, Unicode BMP, en-US
    if value.isascii():
        name.setName(value, nameID, 1, 0, 0)  # Macintosh, Roman, English


def compute_unicode_ranges(cmap):
    """从 cmap 精确计算 ulUnicodeRange1-4 应置位 (权威位表 OS2_RANGES).

    位表区间彼此重叠 (同一块可同时属于多个位), 所以先做一次扫线,
    把所有区间切成互斥的基本区间并为每段预计算覆盖位掩码; 之后每个
    码点一次 bisect 即得全部命中位 -- 精确且 O(n log n).
    """
    spans = sorted((s, e, b)
                   for b, rs in OS2_RANGES.items() for s, e in rs)
    bounds = sorted({x for s, _e, _b in spans for x in (s, _e + 1)}
                    | {0x110000})
    elem, estarts = [], []
    for a, b in zip(bounds, bounds[1:]):
        mask = 0
        mid = (a + b) // 2
        for s, e, bit in spans:
            if s <= mid <= e:
                mask |= 1 << bit
        # mask=0 的基本区间必须保留: 否则落在"无覆盖间隙"里的码点会
        # bisect 到上一个非空区间, 继承到错误的掩码 (假阳性)
        elem.append(mask)
        estarts.append(a)
    r = [0, 0, 0, 0]
    for cp in cmap:
        i = bisect_right(estarts, cp) - 1
        if i >= 0:
            mask = elem[i]
            r[0] |= mask & 0xFFFFFFFF
            r[1] |= (mask >> 32) & 0xFFFFFFFF
            r[2] |= (mask >> 64) & 0xFFFFFFFF
            r[3] |= (mask >> 96) & 0xFFFFFFFF
    return r


def make_license_text():
    """Both upstream copyright headers + the standard OFL 1.1 body."""
    jb_path = os.path.join(HERE, "..", "downloads", "JetBrainsMono-OFL.txt")
    body = ""
    if os.path.exists(jb_path):
        lines = open(jb_path, encoding="utf-8").read().splitlines()
        # drop JetBrains' own copyright header (first non-empty line(s));
        # the OFL body starts at "This Font Software is licensed..."
        start = next(i for i, l in enumerate(lines) if l.startswith("This Font Software"))
        body = "\n".join(lines[start:]).strip()
    header = (
        "JetHan Mono\n"
        "Copyright 2026 The JetHan Mono Project Authors (https://github.com/QZLin/JetHanMono)\n"
        "Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)\n"
        "Copyright 2014-2021 Adobe (http://www.adobe.com/)\n"
        "\n"
        "This Font Software is a merged derivative of JetBrains Mono and\n"
        "Source Han Mono (distributed by Google as Noto Sans Mono CJK SC),\n"
        "renamed to comply with the Reserved Font Names of the original fonts.\n"
    )
    return header + "\n" + body + "\n"


def compute_x_avg_char_width(f):
    """OS/2.xAvgCharWidth 旧版 (v0-2) 加权公式重算.

    现行 spec 改成了"全部非零宽度字形的算术平均", 但 GDI 依旧把它当
    tmAveCharWidth / DBCS 半格宽 (全角步进 = 2 x 该值), CJK 占绝对多数的
    合并字体按现行 spec 算会污染 GDI 全角步进 (实测 2352)。旧版公式
    (a-z=64, space=166 等加权, 权重合计 1000, 除以 1000) 落在拉丁格宽,
    与 JetBrains Mono 上游 (600) 和 Sarasa Gothic (显式设拉丁格宽 500)
    的实践一致, 使 2 x tmAve == CJK 步进 1200 恒成立。
    对缺字字符按现存权重归一化 (不因缺字而压低均值)。
    """
    weights = {
        0x61: 64, 0x62: 14, 0x63: 27, 0x64: 35, 0x65: 100, 0x66: 20,
        0x67: 14, 0x68: 42, 0x69: 63, 0x6A: 3, 0x6B: 6, 0x6C: 35,
        0x6D: 20, 0x6E: 56, 0x6F: 56, 0x70: 17, 0x71: 4, 0x72: 49,
        0x73: 56, 0x74: 71, 0x75: 31, 0x76: 10, 0x77: 18, 0x78: 3,
        0x79: 18, 0x7A: 2, 0x20: 166,
    }
    cm = f.getBestCmap()
    hm = f["hmtx"]
    num = den = 0
    for cp, w in weights.items():
        g = cm.get(cp)
        if g is None:
            continue
        adv = hm[g][0]
        num += w * adv
        den += w
    if den == 0:
        raise SystemExit("ERROR: 加权字符全部缺字, 无法重算 xAvgCharWidth")
    return int(round(num / den))


def rename_font(path, expect_variant=None):
    f = TTFont(path, recalcTimestamp=False)  # 固定 modified, 不让 save 写入当前时间

    # 方案归属: 以实际几何为准 (中 字墨高), --variant 仅作断言防呆
    variant = detect_variant(f)
    if expect_variant and variant != expect_variant:
        sys.exit(f"ERROR: {path}: 实际几何判定为 {variant!r}, 与 --variant "
                 f"{expect_variant!r} 不符 -- 输入不是预期方案的产物,"
                 f"拒绝命名 (防止方案标错/产物串线)")
    if variant is None:
        sys.exit(f"ERROR: {path}: 无法从 中 字几何判定变体"
                 f"(缺 中 / adv!=1200 / 双重缩放) -- 拒绝命名")

    name = f["name"]
    weight = f["OS/2"].usWeightClass
    if weight not in WEIGHT_NAMES:
        sys.exit(f"ERROR: {path}: unknown usWeightClass {weight} - "
                 f"expected one of {sorted(WEIGHT_NAMES)}")
    sub = WEIGHT_NAMES[weight]
    ps = FAMILY.replace(" ", "") + "-" + sub
    full = f"{FAMILY} {sub}"

    # 1) wipe everything: leftovers (trademark/vendor/axis names) and the
    #    IDs we are about to set
    name.names = [r for r in name.names if r.nameID in SET_IDS]

    # 2) write the full, clean set
    set_name(f, 0, COPYRIGHT)
    set_name(f, 3, f"{ps};{VERSION};{BUILDER}")             # unique ID
    set_name(f, 4, full)                                    # full name
    set_name(f, 5, f"Version {VERSION};{BUILDER}")          # version (was JetBrains' 2.304)
    set_name(f, 6, ps)                                      # PostScript name
    set_name(f, 8, MANUFACTURER)                            # manufacturer
    set_name(f, 9, DESIGNER)                                # designer
    set_name(f, 10, description_for(variant))              # description (含方案归属)
    set_name(f, 11, VENDOR_URL)                             # vendor URL (本项目的家)
    set_name(f, 13, ("This Font Software is licensed under the SIL Open Font License, "
                     "Version 1.1. This license is available with a FAQ at: "
                     "https://scripts.sil.org/OFL"))
    set_name(f, 14, "https://scripts.sil.org/OFL")

    # legacy family/subfamily (1/2) + typographic family/subfamily (16/17)
    if sub in RIBBI:
        set_name(f, 1, FAMILY)            # family
        set_name(f, 2, sub)               # subfamily
    else:
        # non-RIBBI: legacy family must be unique per weight, legacy
        # subfamily folds to "Regular"; 16/17 carry the real grouping
        set_name(f, 1, f"{FAMILY} {sub}")  # legacy family
        set_name(f, 2, "Regular")          # legacy subfamily
        set_name(f, 16, FAMILY)            # typographic family
        set_name(f, 17, sub)               # typographic subfamily

    # NOTE: nameID 7 (trademark), 12 (designer URL) and 256+ (fvar axis
    # labels) are intentionally absent.

    # 3) fsSelection / macStyle: enforce RIBBI bits per weight so apps
    #    (Windows font picker, LibreOffice, macOS font book) classify right
    #    非 RIBBI 字重的 legacy subfamily 是 "Regular", 同样置 REGULAR 位
    #    (只有 Bold 例外 -> BOLD 位); 保留 USE_TYPO_METRICS(0x80) 等其它位
    fs = f["OS/2"].fsSelection
    fs &= ~(FS_REGULAR | FS_BOLD | FS_ITALIC)
    if weight == 700:
        fs |= FS_BOLD
    else:
        fs |= FS_REGULAR
    f["OS/2"].fsSelection = fs

    mac = f["head"].macStyle
    mac &= ~(MAC_BOLD | MAC_ITALIC)
    if weight == 700:
        mac |= MAC_BOLD
    f["head"].macStyle = mac

    # head.fontRevision 必须与 nameID 5 一致 (Merger 取 max(2.304, 2.004)
    # -> 输出曾携带 JetBrains 的 2.304, 与 "Version 1.000" 自相矛盾)
    f["head"].fontRevision = float(VERSION)

    # created/modified: Merger 写入的是构建时刻 (且 TTFont.save 的
    # recalcTimestamp 还会再次覆盖 modified), 既不可复现也误导;
    # 固定为 1.000 版发布日, 使同输入的构建字节级可复现
    f["head"].created = RELEASE_DATE
    f["head"].modified = RELEASE_DATE

    # OS/2.achVendID: Merger 保留首字体 (JetBrains 'JB'), 派生字体
    # 声明自己的 vendor 标识
    f["OS/2"].achVendID = VEND_ID

    # ulUnicodeRange1-4: Merger 只对上游声明做按位或, 但存在 cmap 已有
    # 映射而两家上游都没声明对应位的码点 (bit34 U+20DD / bit62 U+FB01).
    # 从合并后 cmap 按权威位表重算, 与现有声明取或 -- 只增不清.
    r = compute_unicode_ranges(f.getBestCmap().keys())
    o2 = f["OS/2"]
    o2.ulUnicodeRange1 |= r[0]
    o2.ulUnicodeRange2 |= r[1]
    o2.ulUnicodeRange3 |= r[2]
    o2.ulUnicodeRange4 |= r[3]

    # ulCodePageRange1/2: GDI 依这两个字段 (FONTSIGNATURE.fsCsb) 决定字体对外
    # 枚举的 charset, charset 感知链路 (CFontDialog 返回的 lfCharSet、LOGFONT
    # 存档、A 系文本 API、按 charset 的字体替换) 都拿它当依据。Merger 对这两
    # 个字段只做 bitwise_or, 上游声明什么就留什么 -- 上游遗留值含无用 reserved
    # 位且缺 Big5(950)。这里按同款哲学从合并后 cmap 重算并整体替换 (声明值与
    # cmap 完全一致, 不再保留来历不明的位)。算法用 fontTools 内置
    # recalcCodePageRanges (FontForge OS2FigureCodePages 的直译), 即 ufo2ft/
    # fontmake 出厂默认; Sarasa Gothic (metadata.mjs |= CP936) 与 maple-font
    # (cjk/presets.py 显式 1<<0|1<<18) 也显式补 CJK 位 -- 纯 Merger 管线不改
    # 这两个字段就与标准 CJK 字体 (微软字体目录 YaHei/SimSun 均含 936 位) 不齐。
    # 审计 M17 锁定 "声明 == FontForge 算法从 cmap 算出的值"。
    o2.recalcCodePageRanges(f)

    # OS/2.xAvgCharWidth: Merger 收尾把它重算为"全部非零宽度字形的算术平均"
    # (现行 spec 的 Average weighted escapement 写法, fontTools merge 的注释:
    # "Will be recalculated at the end on the merged font"), CJK 占 96% 的合并
    # 字体被拉到 1176。而 GDI 无视微软规范"强烈建议实现者勿依赖此值排版"的
    # 警告, 把 tmAveCharWidth 当 DBCS 半格宽使用: 全角字符步进 =
    # 2 x tmAveCharWidth (CI Windows 探针实测: xAvg=1176 -> tmAve=1176 ->
    # GetCharWidth32W(中)=2352, 中文串渲染间隙 ~1469u ≈ 一格空白, 即
    # fontview/Ditto 异常空白的根因)。旧版 (OS/2 v0-2) 规范的加权公式
    # (a-z=64, space=166 等, 权重合计 1000) 落在拉丁格宽上, JetBrains Mono
    # 上游 = 600, Sarasa Gothic 显式设 500 (= 其拉丁格宽), 均使
    # 2 x tmAve == CJK 步进, 在 GDI 的任何度量路径下都正确。
    # 这里按旧版加权公式重算; 审计 M18 锁定。
    xavg = compute_x_avg_char_width(f)
    o2.xAvgCharWidth = xavg

    # metric fixup: CJK glyphs are 1200u wide; JetBrains' hhea.advanceWidthMax
    # was 600, which no longer describes the merged font
    amax = max(a for a, _lsb in f["hmtx"].metrics.values())
    f["hhea"].advanceWidthMax = amax

    # vertical metrics: LOCK to the exact JetBrains Mono values.
    # The Merger merges numeric fields with max(), so hhea.ascent picked up
    # the CJK source's 1160 (vs JetBrains' 1020) and usWinAscent likewise,
    # making the editor line height ~10% taller than plain JetBrains Mono.
    # Renderers disagree on WHICH table they honour: engines that respect
    # OS/2 fsSelection USE_TYPO_METRICS(0x80) read sTypo* (already 1020/-300),
    # but Windows DirectWrite inside the JetBrains Runtime and several other
    # stacks read hhea/usWin* directly.  Setting ALL three metric sources to
    # the same JetBrains values makes the line height identical to plain
    # JetBrains Mono no matter which table the engine reads.
    # Safety: CJK ink tops out around y=880-920 and bottoms at ~-140, well
    # inside the 1020/-300 box, so no glyph gets clipped by this.
    os2 = f["OS/2"]
    f["hhea"].ascent = JB_V_ASCENT
    f["hhea"].descent = JB_V_DESCENT
    f["hhea"].lineGap = 0
    os2.sTypoAscender = JB_V_ASCENT
    os2.sTypoDescender = JB_V_DESCENT
    os2.sTypoLineGap = 0
    os2.usWinAscent = JB_V_ASCENT
    os2.usWinDescent = -JB_V_DESCENT
    # keep the USE_TYPO_METRICS bit so typo-metric engines stay consistent

    # fontTools Merger 将 isFixedPitch 清零; 恢复上游 JBM 的 1 (等宽声明,
    # Windows 命令提示符 / gVim / 部分检测器会读取; JetBrains IDE 不读它)
    f["post"].isFixedPitch = 1

    f.save(path)
    n16 = name.getDebugName(16)
    print(f"{path}: variant={variant} family(1)='{name.getDebugName(1)}' "
          f"sub(2)='{name.getDebugName(2)}' "
          f"typo16={n16!r} typo17={name.getDebugName(17)!r} ps='{ps}' v={VERSION} "
          f"weightClass={weight} fsSelection={fs:#06x} macStyle={mac:#04x} "
          f"nameRecords={len(name.names)} advanceWidthMax={amax} "
          f"hheaAsc={f['hhea'].ascent} hheaDesc={f['hhea'].descent} "
          f"winAsc={os2.usWinAscent} winDesc={os2.usWinDescent} "
          f"fontRev={f['head'].fontRevision} vend={f['OS/2'].achVendID!r} "
          f"ranges=({o2.ulUnicodeRange1:#x},{o2.ulUnicodeRange2:#x},"
          f"{o2.ulUnicodeRange3:#x},{o2.ulUnicodeRange4:#x}) "
          f"cp=({o2.ulCodePageRange1:#010x},{o2.ulCodePageRange2:#010x}) "
          f"xAvgCharWidth={os2.xAvgCharWidth}")


def main():
    argv = sys.argv[1:]
    if not argv:
        sys.exit("usage: rename.py [--variant centered|scaled] <font.ttf> [more.ttf ...]"
                 "  |  --license-only <output_dir>")

    # --license-only: just (re)write JetHanMono-OFL.txt, no font touched.
    # Used by build.sh's incremental OFL step so the license has its own
    # dependency fingerprint (JetBrains OFL text + this script) independent
    # of the per-weight rename steps.
    if argv[0] == "--license-only":
        if len(argv) != 2:
            sys.exit("usage: rename.py --license-only <output_dir>")
        out_dir = argv[1]
        if not os.path.isdir(out_dir):
            sys.exit(f"ERROR: output dir not found: {out_dir}")
        lic = make_license_text()
        lic_path = os.path.join(out_dir, "JetHanMono-OFL.txt")
        with open(lic_path, "w", encoding="utf-8") as fh:
            fh.write(lic)
        print(f"license file written: {lic_path} ({len(lic)} bytes)")
        return

    expect_variant = None
    if argv and argv[0] == "--variant":
        if len(argv) < 2 or argv[1] not in VARIANT_TEXT:
            sys.exit("usage: rename.py [--variant centered|scaled] <font.ttf> [more.ttf ...]")
        expect_variant = argv[1]
        argv = argv[2:]
    if not argv:
        sys.exit("usage: rename.py [--variant centered|scaled] <font.ttf> [more.ttf ...]")

    for p in argv:
        rename_font(p, expect_variant)

    lic = make_license_text()
    lic_path = os.path.join(os.path.dirname(argv[0]) or ".", "JetHanMono-OFL.txt")
    with open(lic_path, "w", encoding="utf-8") as fh:
        fh.write(lic)
    print(f"license file written: {lic_path} ({len(lic)} bytes)")


if __name__ == "__main__":
    main()
