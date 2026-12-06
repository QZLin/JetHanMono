#!/usr/bin/env python3
"""JetHan Mono 字体元数据独立审计 (可脱离构建管线运行).

与 verify.py 的 H 段互补: verify 在构建时校验刚生成的字体 (需上游源),
本脚本针对 *实际分发* 的文件 (Release 资产 / 本地 output 目录) 做全套
元数据审计, 不需要任何上游字体, 因此可以:

  - 由 .github/workflows/metadata-audit.yml 定时审计已发布的 Release
  - 手动 workflow_dispatch 审计任意 tag 的分发资产
  - 本地直接运行: python3 tools/audit_metadata.py font-build/output/

契约常量 (VERSION / RELEASE_DATE / MANUFACTURER / ...) 全部从 rename.py
导入 -- 审计与写入共用同一事实来源, rename 改契约则审计自动跟进.

用法:
  python3 audit_metadata.py <目录或字体文件...> [--report report.json]
      [--expect-variant centered|scaled] [--require-marker]

  --expect-variant: 目录/包内所有字体必须属于该方案 (metadata-audit
      workflow 按压缩包名传入, 抓"包名是 Scaled 里面装的是 Centered"型错装)
  --require-marker: 要求每个字体 nameID 10 末尾携带方案归属句并与几何一致
      (1.005+ 发行应始终携带; 审计更旧版本时不传, 向后兼容)

  输入可以是 ttf、woff2 或两者混合 (自动识别); 仅含 woff2 的输入
  (如 1.004+ 的 Centered_woff/Scaled_woff 包) 直接跑 M2-M12 核心审计,
  M9 (2:1 网格字形级检查) 与 M14 (woff2-ttf 孪生比对) 由同版本 TTF 包
  覆盖, 不在 woff2 包内重复。

检查范围 (M1-M17): 字体修订/日期/命名/厂商标识/RIBBI 位/ulUnicodeRange
按 cmap 重算/ulCodePageRange 按 cmap 重算 (FontForge 算法, GDI charset
声明一致性)/cmap 双子表与 2:1 网格/垂直度量锁/post 等宽位/跨字重一致性/
woff2 与 ttf 元数据一致/OFL 文本完整性/保留字体名清理/方案归属标注
(nameID 10 尾句与 中 字实测几何互证).
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fontTools.ttLib import TTFont  # noqa: E402
from fontTools.ttLib.tables.O_S_2f_2 import calcCodePageRanges  # noqa: E402
from rename import (  # noqa: E402
    FAMILY, VERSION, RELEASE_DATE, MANUFACTURER, VENDOR_URL, VEND_ID,
    WEIGHT_NAMES, compute_unicode_ranges, description_for, detect_variant,
)

# 期望的完整字重集 (目录内 8 个 ttf 齐全时才启用完整性检查)
FULL_WEIGHTS = {100, 200, 300, 400, 500, 600, 700, 800}
RIBBI_WEIGHTS = {400, 700}
RESERVED_STRINGS = ("JetBrains", "Source Han", "Noto")  # RFN/商标, 字体名内禁用

failures = []


def check(prefix, name, ok, detail=""):
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {prefix} {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(f"{prefix} {name}: {detail}")
    return ok


def weight_from_filename(fn):
    stem = os.path.basename(fn).rsplit(".", 1)[0]
    if not stem.startswith("JetHanMono-"):
        return None
    return stem.replace("JetHanMono-", "")


def audit_font(path, prefix):
    """对单个字体执行 M1-M12, 返回供跨字重比对的字段摘要."""
    f = TTFont(path)
    is_woff2 = getattr(f, "flavor", None) == "woff2"
    weight = f["OS/2"].usWeightClass
    sub = WEIGHT_NAMES.get(weight)
    name = f["name"]
    ids = {r.nameID for r in name.names}
    head, os2, post, hhea = f["head"], f["OS/2"], f["post"], f["hhea"]
    hmtx = f["hmtx"]  # M11/M12 也要用, woff2 路径同样需要绑定

    # ---- M2 版本一致性 ----
    # 容差 2e-5 ≥ 16.16 定点步长 1/65536 ≈ 1.53e-5: 三位小数版本号会被量化
    check(prefix, "M2 fontRevision == Version(nameID5)",
          abs(head.fontRevision - float(VERSION)) < 2e-5,
          f"fontRevision={head.fontRevision}")
    check(prefix, "M2b nameID5/3 携带 VERSION",
          (name.getDebugName(5) or "").startswith(f"Version {VERSION}")
          and f";{VERSION};" in (name.getDebugName(3) or ""),
          f"5={name.getDebugName(5)!r} 3={name.getDebugName(3)!r}")

    # ---- M3 日期固定 (可复现构建) ----
    check(prefix, "M3 created/modified == 发布日",
          head.created == head.modified == RELEASE_DATE,
          f"created={head.created} modified={head.modified} expect={RELEASE_DATE}")

    # ---- M4 name ID 完备性 ----
    need = {0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14}
    if weight not in RIBBI_WEIGHTS:
        need |= {16, 17}
    missing = need - ids
    forbidden = {i for i in ids if i in (7, 12) or i >= 250}
    check(prefix, "M4 nameID 集合完整且无遗留",
          not missing and not forbidden,
          f"缺={sorted(missing)} 多余={sorted(forbidden)}")

    # ---- M5 命名契约 ----
    ps = f"JetHanMono-{sub}" if sub else None
    check(prefix, "M5 命名与字重一致",
          sub is not None
          and name.getDebugName(8) == MANUFACTURER
          and name.getDebugName(11) == VENDOR_URL
          and name.getDebugName(6) == ps
          and name.getDebugName(4) == f"{FAMILY} {sub}"
          and (name.getDebugName(17) == sub if weight not in RIBBI_WEIGHTS
               else 17 not in ids)
          and (name.getDebugName(16) == FAMILY if weight not in RIBBI_WEIGHTS
               else 16 not in ids)
          and (name.getDebugName(1) == FAMILY if weight in RIBBI_WEIGHTS
               else name.getDebugName(1) == f"{FAMILY} {sub}")
          and (name.getDebugName(2) == ("Bold" if weight == 700 else "Regular")),
          f"1={name.getDebugName(1)!r} 2={name.getDebugName(2)!r} "
          f"6={name.getDebugName(6)!r} 8={name.getDebugName(8)!r} "
          f"11={name.getDebugName(11)!r}")

    # ---- M6 保留字体名清理 ----
    dirty = []
    for nid in (1, 2, 4, 6, 16, 17):
        v = name.getDebugName(nid) or ""
        if any(rs in v for rs in RESERVED_STRINGS):
            dirty.append(f"{nid}:{v!r}")
    check(prefix, "M6 字体名不含保留字体名/商标", not dirty, f"{dirty}")

    # ---- M7 OS/2 状态位 ----
    fs, mac = os2.fsSelection, head.macStyle
    ribbi_ok = ((weight == 700 and (fs & 0x20) and (mac & 1)) or
                (weight != 700 and (fs & 0x40) and not (fs & 0x20) and not (mac & 1)))
    check(prefix, "M7 fsSelection/macStyle RIBBI 位 + USE_TYPO_METRICS",
          ribbi_ok and bool(fs & 0x80) and os2.version >= 4
          and os2.achVendID == VEND_ID,
          f"fs={fs:#06x} mac={mac:#04x} vend={os2.achVendID!r} os2v={os2.version}")

    # ---- M8 ulUnicodeRange 覆盖全部映射块 ----
    computed = compute_unicode_ranges(f.getBestCmap().keys())
    declared = [os2.ulUnicodeRange1, os2.ulUnicodeRange2,
                os2.ulUnicodeRange3, os2.ulUnicodeRange4]
    miss = [c & ~d for c, d in zip(computed, declared)]
    check(prefix, "M8 ulUnicodeRange ⊇ cmap 实际覆盖",
          not any(miss), f"缺位={[hex(x) for x in miss if x]}")

    # ---- M17 ulCodePageRange == cmap 派生 (GDI charset 声明一致性, 1.006+) ----
    # GDI 依 OS/2 ulCodePageRange (fsCsb) 决定字体对外枚举的 charset; charset
    # 感知链路 (CFontDialog 返回的 lfCharSet / LOGFONT 存档 / A 系文本 API /
    # 按 charset 的字体替换) 都以它为依据。审计不信任 rename 的实现, 直接用
    # fontTools 内置 FontForge 算法从 cmap 重算, 要求声明值与重算值完全一致,
    # 且 cmap 覆盖 CJK 标记码点时对应代码页位已置位
    # (位编号按微软规范: bit17=932 bit18=936 bit19=949 bit20=950 bit21=1361)。
    cp_uni = set()
    for t in f["cmap"].tables:
        if t.isUnicode():
            cp_uni.update(t.cmap.keys())
    want1 = want2 = 0
    for b in calcCodePageRanges(cp_uni):
        if b < 32:
            want1 |= 1 << b
        else:
            want2 |= 1 << (b - 32)
    got1, got2 = os2.ulCodePageRange1, os2.ulCodePageRange2
    cjk_marker = ((17, 0x30A8), (18, 0x3105), (19, 0x3131),
                  (20, 0x5939), (21, 0xACF4))
    miss_cjk = [hex(cp) for bit, cp in cjk_marker
                if cp in cp_uni and not (got1 >> bit) & 1]
    check(prefix, "M17 ulCodePageRange == cmap 派生(FontForge) 且 CJK 位置位",
          (got1, got2) == (want1, want2) and not miss_cjk,
          f"cp1={got1:#010x}/want={want1:#010x} cp2={got2:#010x}/want={want2:#010x}"
          + (f" 缺CJK位(标记码点)={miss_cjk}" if miss_cjk else ""))

    # ---- M18 xAvgCharWidth == 拉丁加权公式 (GDI DBCS 半格宽一致性, 1.007+) ----
    # GDI 把 tmAveCharWidth (= OS/2.xAvgCharWidth) 当 DBCS 半格宽:
    # 全角字符步进 = 2 x tmAveCharWidth。Merger 收尾把它重算为全部非零宽度
    # 字形的算术平均 (现行 spec 写法), CJK 占 96% 的合并字体被拉到 1176,
    # GDI 全角步进因此变成 2352, 每个汉字多出约一格空白 (CI Windows 探针
    # 实锤, fontview/Ditto 异常空白根因)。必须按旧版加权公式落在拉丁格宽;
    # 同时与 Basic Latin 众数 advance 对拍 (等宽字体两者必须一致)。
    # 独立重算, 不信任 rename.py 的实现 (与 M17 同哲学)。
    xw = {
        0x61: 64, 0x62: 14, 0x63: 27, 0x64: 35, 0x65: 100, 0x66: 20,
        0x67: 14, 0x68: 42, 0x69: 63, 0x6A: 3, 0x6B: 6, 0x6C: 35,
        0x6D: 20, 0x6E: 56, 0x6F: 56, 0x70: 17, 0x71: 4, 0x72: 49,
        0x73: 56, 0x74: 71, 0x75: 31, 0x76: 10, 0x77: 18, 0x78: 3,
        0x79: 18, 0x7A: 2, 0x20: 166,
    }
    cm_m18 = f.getBestCmap()
    hm_m18 = f["hmtx"]
    xnum = xden = 0
    for cp, wgt in xw.items():
        g = cm_m18.get(cp)
        if g is None:
            continue
        xnum += wgt * hm_m18[g][0]
        xden += wgt
    want_xavg = int(round(xnum / xden)) if xden else -1
    latin_advs = [hm_m18[cm_m18[c]][0] for c in range(0x21, 0x7F) if c in cm_m18]
    modal = None
    if latin_advs:
        cnt = {}
        for a in latin_advs:
            cnt[a] = cnt.get(a, 0) + 1
        modal = max(cnt, key=lambda k: cnt[k])
    tol = max(2, int((modal or 0) * 0.05))
    check(prefix, "M18 xAvgCharWidth == 拉丁加权公式(=GDI DBCS 半格宽)",
          want_xavg > 0 and os2.xAvgCharWidth == want_xavg
          and (modal is None or abs(os2.xAvgCharWidth - modal) <= tol),
          f"xAvg={os2.xAvgCharWidth} want={want_xavg} modalLatin={modal}")

    # ---- M9 cmap 子表 + 2:1 网格 (仅 ttf; woff2 的字形覆盖由 M14 与 ttf 比对背书) ----
    if not is_woff2:
        subs = {(t.format, t.platformID, t.platEncID) for t in f["cmap"].tables}
        cmap = f.getBestCmap()
        astral = sum(1 for cp in cmap if cp > 0xFFFF)
        hmtx, glyf = f["hmtx"], f["glyf"]
        ok9 = (4, 3, 1) in subs and (12, 3, 10) in subs and astral > 0
        det = f"subs={sorted(subs)} astral={astral}"
        for cp, label in ((0x4E2D, "中"), (0x6587, "文"), (0x6D4B, "测"),
                          (0x3002, "。"), (0xFF0C, "，")):
            g = cmap.get(cp)
            adv = hmtx[g][0] if g else -1
            ok9 = ok9 and adv == 1200
            det += f" {label}={adv}"
        g_a = cmap.get(ord("a"))
        adv_a = hmtx[g_a][0] if g_a else -1
        ok9 = ok9 and adv_a == 600
        gz = glyf[cmap[0x4E2D]] if cmap.get(0x4E2D) else None
        if gz is not None and gz.numberOfContours > 0:
            lsb = hmtx[cmap[0x4E2D]][1]
            ok9 = ok9 and abs(lsb - (1200 - gz.xMax)) <= 6
            det += f" 中lsb/rsb={lsb}/{1200 - gz.xMax}"
        check(prefix, "M9 cmap fmt4+fmt12, 全宽1200=2x拉丁600, 墨迹居中",
              ok9, det + f" a={adv_a}")

    # ---- M10 垂直度量锁 ----
    check(prefix, "M10 垂直度量锁定 JBM (hhea/typo/win)",
          (hhea.ascent, hhea.descent, hhea.lineGap) == (1020, -300, 0)
          and (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap) == (1020, -300, 0)
          and os2.usWinAscent == 1020 and os2.usWinDescent == 300
          and hhea.caretSlopeRise == 1,
          f"hhea={hhea.ascent}/{hhea.descent}/{hhea.lineGap} "
          f"typo={os2.sTypoAscender}/{os2.sTypoDescender}/{os2.sTypoLineGap} "
          f"win={os2.usWinAscent}/{os2.usWinDescent} caret={hhea.caretSlopeRise}")

    # ---- M11/M12 等宽声明 + 字宽上限 ----
    real_max = max(a for a, _lsb in hmtx.metrics.values())
    check(prefix, "M11/M12 isFixedPitch, italicAngle=0, advanceWidthMax==hmtx max",
          post.isFixedPitch == 1 and post.italicAngle == 0
          and hhea.advanceWidthMax == real_max,
          f"fixed={post.isFixedPitch} angle={post.italicAngle} "
          f"declared={hhea.advanceWidthMax} real={real_max}")

    # ---- M16 方案归属标注 (1.005+): nameID 10 尾句与 中 字实测几何互证 ----
    # 两方案共用家族名, 用户/审计只能靠本字段与几何辨识已装方案;
    # 包错装/文件被旧版覆盖/手动调包都会在这里现形。
    # 规则: 几何必须可判定; 归属句一旦携带就必须与几何一致
    # (1.005 之前的字体不携带归属句, 不因此判败 -- 由 --require-marker 控制强度)。
    detected = detect_variant(f)
    desc10 = name.getDebugName(10) or ""
    marked_ok = desc10 == description_for(detected) if detected else False
    if detected is None:
        ok16, det16 = False, f"无法从 中 字几何判定方案 (desc10尾={desc10[-48:]!r})"
    elif "Variant of this file:" in desc10 and not marked_ok:
        ok16, det16 = False, f"几何={detected} 归属句不符: ...{desc10[-72:]!r}"
    else:
        ok16, det16 = True, f"几何={detected} 归属句={'正确' if marked_ok else '未携带(1.005 前正常)'}"
    check(prefix, "M16 方案归属句与几何一致", ok16, det16)
    # 文件名带方案后缀时 (散装资产) 与归属互证
    fn_l = os.path.basename(path).lower()
    if "-centered" in fn_l or "-scaled" in fn_l:
        want = "centered" if "-centered" in fn_l else "scaled"
        check(prefix, "M16b 文件名方案后缀 == 实际几何", detected == want,
              f"文件名={want} 几何={detected}")

    return {
        "weight": weight,
        "variant": detected,
        "marker": bool(detected is not None and desc10 == description_for(detected)),
        "fontRevision": head.fontRevision,
        "created": head.created, "modified": head.modified,
        "vendID": os2.achVendID,
        "ranges": declared,
        "cpRanges": [got1, got2],
        "panose": [os2.panose.bFamilyType, os2.panose.bSerifStyle,
                   os2.panose.bWeight, os2.panose.bProportion,
                   os2.panose.bContrast, os2.panose.bStrokeVariation,
                   os2.panose.bArmStyle, os2.panose.bLetterForm,
                   os2.panose.bMidline, os2.panose.bXHeight],
        "upem": head.unitsPerEm,
        "xHeight": getattr(os2, "sxHeight", None),
        "capHeight": getattr(os2, "sCapHeight", None),
        "vert": (hhea.ascent, hhea.descent, hhea.lineGap),
    }


def audit_cross_weight(summaries, prefix):
    """M13 跨字重共享字段一致性 + 字重集完整性."""
    if len(summaries) < 2:
        return
    fields = ["fontRevision", "created", "modified", "vendID", "ranges",
              "cpRanges", "panose", "upem", "xHeight", "capHeight", "vert"]
    def _h(v):
        return tuple(v) if isinstance(v, list) else v
    for fld in fields:
        vals = {_h(s[fld]) for s in summaries.values()}
        check(prefix, f"M13 跨字重一致 {fld}", len(vals) == 1,
              f"{sorted(map(str, vals))[:3]}{'...' if len(vals) > 3 else ''}")
    weights = {s["weight"] for s in summaries.values()}
    check(prefix, "M13 usWeightClass 互不重复", len(weights) == len(summaries),
          f"{sorted(weights)}")
    if FULL_WEIGHTS <= weights:
        check(prefix, "M13 8 字重齐全 (Thin..ExtraBold)",
              weights == FULL_WEIGHTS, f"{sorted(weights)}")


def audit_ofl(path, prefix):
    """M15 OFL 文本: 三段版权 + OFL 1.1 正文."""
    try:
        text = open(path, encoding="utf-8").read()
    except OSError as e:
        check(prefix, "M15 OFL.txt 可读", False, str(e))
        return
    ok = (text.startswith(FAMILY)
          and "Copyright 2026 The JetHan Mono Project Authors" in text
          and "Copyright 2020 The JetBrains Mono Project Authors" in text
          and "Copyright 2014-2021 Adobe" in text
          and "This Font Software is licensed under the SIL Open Font License" in text)
    check(prefix, "M15 OFL.txt 版权与许可正文完整", ok,
          f"{len(text)} bytes")


def main():
    ap = argparse.ArgumentParser(description="JetHan Mono 元数据审计")
    ap.add_argument("paths", nargs="+", help="字体文件或目录 (ttf/woff2/OFL)")
    ap.add_argument("--report", help="把结果写入 JSON 文件")
    ap.add_argument("--expect-variant", choices=("centered", "scaled"),
                    help="目录/包内所有字体必须属于该方案 (按压缩包名传入)")
    ap.add_argument("--require-marker", action="store_true",
                    help="要求每个字体携带 nameID 10 方案归属句且与几何一致 (1.005+ 发行契约)")
    args = ap.parse_args()

    fonts, woff2s, ofls = {}, {}, None
    for p in args.paths:
        if os.path.isdir(p):
            for fn in sorted(os.listdir(p)):
                fp = os.path.join(p, fn)
                if fn.endswith(".ttf"):
                    fonts[fn] = fp
                elif fn.endswith(".woff2"):
                    woff2s[fn] = fp
                elif "OFL" in fn.upper() and fn.endswith(".txt"):
                    ofls = fp
        elif p.endswith(".ttf"):
            fonts[os.path.basename(p)] = p
        elif p.endswith(".woff2"):
            woff2s[os.path.basename(p)] = p
        elif "OFL" in os.path.basename(p).upper():
            ofls = p

    print(f"== 审计目标: ttf x{len(fonts)}  woff2 x{len(woff2s)}  "
          f"OFL={'有' if ofls else '无'} ==")
    if not fonts and not woff2s:
        sys.exit("ERROR: 未找到任何 .ttf/.woff2 文件")

    # M1: 表结构健全性 + 逐字体 M2-M12
    summaries = {}
    for fn, fp in sorted(fonts.items()):
        prefix = f"[{fn}]"
        f = TTFont(fp)
        need = {"glyf", "head", "hhea", "OS/2", "name", "post", "cmap", "hmtx", "maxp"}
        check(prefix, "M1 关键表齐全", need <= set(f.keys()),
              f"缺={sorted(need - set(f.keys()))}")
        f.close()
        summaries[fn] = audit_font(fp, prefix)

    # M13: 跨字重一致性 (TTF 包按 ttf; 仅 woff2 的包按 woff2; 混合输入
    # 不能取并集 -- 同字重的 ttf/woff2 孪生 usWeightClass 相同, 会误报重复)
    ttf_summaries = {k: v for k, v in summaries.items()
                     if not k.endswith(".woff2")}
    audit_cross_weight(ttf_summaries or summaries, "[cross]")

    # M14: woff2 与同名 ttf 元数据一致 (无 ttf 孪生时退化为独立核心审计)
    for fn, fp in sorted(woff2s.items()):
        twin = fn.replace(".woff2", ".ttf")
        if twin not in fonts:
            summaries[fn] = audit_font(fp, f"[{fn}]")
            continue
        w = audit_font(fp, f"[{fn}]")  # 顺带跑核心检查 (brotli 解码)
        t = summaries[twin]
        same = (w["fontRevision"] == t["fontRevision"]
                and w["created"] == t["created"]
                and w["vendID"] == t["vendID"]
                and w["ranges"] == t["ranges"]
                and w["weight"] == t["weight"])
        check(f"[{fn}]", "M14 woff2 与 ttf 元数据一致", same,
              f"woff2={ {k: w[k] for k in ('fontRevision','vendID')} }")

    # M16 强度增强: 包级方案归属 / 标注强制
    if args.expect_variant:
        bad = sorted(fn for fn, s in summaries.items()
                     if s.get("variant") != args.expect_variant)
        check("[pkg]", f"M16 包内全部字体属于 {args.expect_variant} 方案", not bad,
              f"不符={bad[:5]}")
    if args.require_marker:
        bad = sorted(fn for fn, s in summaries.items() if not s.get("marker"))
        check("[pkg]", "M16 包内全部字体携带方案归属句", not bad,
              f"缺={bad[:5]}")

    if ofls:
        audit_ofl(ofls, "[OFL]")

    print("-" * 70)
    if failures:
        print(f"RESULT: {len(failures)} 项失败")
        for x in failures:
            print(f"  - {x}")
        rc = 1
    else:
        print("RESULT: 全部通过")
        rc = 0
    if args.report:
        json.dump({"failures": failures,
                   "summaries": {k: {f: (v if not isinstance(v, list) else v)
                                     for f, v in s.items()}
                                for k, s in summaries.items()}},
                  open(args.report, "w"), indent=1, default=str)
        print(f"report -> {args.report}")
    sys.exit(rc)


if __name__ == "__main__":
    main()
