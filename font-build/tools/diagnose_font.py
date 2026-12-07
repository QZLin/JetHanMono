#!/usr/bin/env python3
"""diagnose_font.py — 字体渲染兼容性表级诊断 (GDI / DirectWrite 敏感表)

不修改字体, 只生成诊断报告 (md + json)。供 windows-render-probe workflow
在构建后立即对产物做表级取证, 与 Windows runner 上的 GDI/DWrite 实测对照。

覆盖检查:
  1. 基本参数: upem / numGlyphs / numberOfHMetrics / head.flags / fontRevision / post / gasp
  2. cmap: 全部子表 (platform/encoding/format) + 测试码位映射
     + format4 与 format12 全 BMP 交叉一致性扫描
     + CJK 覆盖率抽样 (URO / 假名 / 谚文) 与 advance 均一性
  3. 测试码位: gid / advance / lsb / 轮廓 bbox (空轮廓 = 空白渲染嫌疑)
  4. 测试串期望宽度 (hmtx 真值, 供 Windows 实测对照)
  5. name 记录 (1/2/4/6/16/17)
  6. OS/2: 版本/字重/宽度类/fsSelection/panose + ulCodePageRange 位解码
     (按现行 OpenType 规范: bit16=874, bit17=932, bit18=936, bit19=949,
      bit20=950, bit21=1361; 与 fontTools/FontForge/Noto CJK/Sarasa 实测一致)
  7. GSUB/GPOS lookup 概况 + 是否覆盖 CJK 字形 (潜在字距/替换干扰源)

用法:
  python diagnose_font.py FONT [-o OUTDIR] [--label LABEL]
"""

import argparse
import json
import os
import sys

from fontTools.ttLib import TTFont
from fontTools.pens.boundsPen import BoundsPen

TEST_CPS = [
    (0x0041, "A"), (0x0042, "B"), (0x0020, "SPACE"),
    (0x3000, "U+3000 ideographic space"),
    (0x4E2D, "U+4E2D zhong"), (0x6C49, "U+6C49 han"), (0x6587, "U+6587 wen"),
    (0xFF0C, "U+FF0C fullwidth comma"),
]
TEST_STRINGS = {
    "AB": [0x41, 0x42],
    "zhong": [0x4E2D],
    "zhongwen": [0x4E2D, 0x6587],
    "zhong-zhong": [0x4E2D, 0x4E2D],
    "A-zhong-B": [0x41, 0x4E2D, 0x42],
    "A-sp-zhong-sp-B": [0x41, 0x20, 0x4E2D, 0x20, 0x42],
    "A-isp-zhong-isp-B": [0x41, 0x3000, 0x4E2D, 0x3000, 0x42],
}
CP_BITS_1 = {
    0: "1252 Latin-1", 1: "1250 Latin-2", 2: "1251 Cyrillic", 3: "1253 Greek",
    4: "1254 Turkish", 5: "1255 Hebrew", 6: "1256 Arabic", 7: "1257 Baltic",
    8: "1258 Vietnamese",
    16: "874 Thai", 17: "932 JIS/Japan", 18: "936 Chinese-Simplified",
    19: "949 Korean Wansung", 20: "950 Chinese-Traditional", 21: "1361 Korean Johab",
    29: "Macintosh", 30: "OEM", 31: "Symbol",
}
CJK_CP_BITS = {17, 18, 19, 20, 21}
UNI_BIT59 = 59  # CJK Unified Ideographs (ulUnicodeRange2 的 bit27)


def decode_cp1(value):
    return {str(bit): name for bit, name in sorted(CP_BITS_1.items()) if (value >> bit) & 1}


def glyph_bbox(font, gname):
    """轮廓 bbox (含 composite); 空轮廓返回 None"""
    gs = font.getGlyphSet()
    try:
        pen = BoundsPen(gs)
        gs[gname].draw(pen)
        return pen.bounds  # (xMin,yMin,xMax,yMax) or None
    except Exception:
        return "error"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("font")
    ap.add_argument("-o", "--outdir", default=".")
    ap.add_argument("--label", default=None)
    args = ap.parse_args()
    label = args.label or os.path.splitext(os.path.basename(args.font))[0]
    os.makedirs(args.outdir, exist_ok=True)

    f = TTFont(args.font, lazy=True)
    r = {"font": args.font, "label": label}
    issues = []

    # ---- 1. 基本参数 ----
    head, hhea, maxp, post = f["head"], f["hhea"], f["maxp"], f["post"]
    upm = head.unitsPerEm
    n_glyphs = maxp.numGlyphs
    n_hmtx = hhea.numberOfHMetrics
    r["meta"] = {
        "upem": upm, "numGlyphs": n_glyphs, "numberOfHMetrics": n_hmtx,
        "advanceWidthMax": hhea.advanceWidthMax,
        "head_flags": head.flags, "fontRevision": float(head.fontRevision),
        "post_isFixedPitch": post.isFixedPitch, "post_italicAngle": post.italicAngle,
        "gasp": sorted((ppem, beh) for ppem, beh in getattr(f.get("gasp"), "gaspRange", {}).items()),
        "sfntVersion": f.sfntVersion,
    }
    if n_hmtx != n_glyphs:
        issues.append(f"hhea.numberOfHMetrics={n_hmtx} != numGlyphs={n_glyphs} (共享度量段, 需复核)")

    # ---- 2. cmap ----
    cmap = f["cmap"]
    subtables = []
    sub_maps = {}
    for t in cmap.tables:
        key = f"({t.platformID},{t.platEncID}) fmt{t.format}"
        sub_maps[key] = dict(t.cmap)
        subtables.append({
            "platform": t.platformID, "encoding": t.platEncID, "format": t.format,
            "language": t.language, "entries": len(sub_maps[key]), "key": key,
        })
    r["cmap_subtables"] = subtables

    windows_f4 = sub_maps.get("(3,1) fmt4")
    windows_f12 = sub_maps.get("(3,10) fmt12")
    if windows_f4 is None:
        issues.append("缺少 (3,1) format 4 子表: 部分 GDI 应用无法映射 BMP 字符 (头号嫌疑)")
    if windows_f12 is None and not any(st["format"] == 12 for st in subtables):
        issues.append("缺少任何 format 12 子表: 非 BMP 码位不可映射")

    # format4 vs format12 全 BMP 交叉一致性
    if windows_f4 is not None and windows_f12 is not None:
        mismatch = [(cp, gid, windows_f12.get(cp)) for cp, gid in windows_f4.items()
                    if windows_f12.get(cp) != gid]
        r["cmap_f4_vs_f12"] = {
            "f4_entries": len(windows_f4),
            "f12_bmp_entries": sum(1 for c in windows_f12 if c <= 0xFFFF),
            "mismatches": len(mismatch),
            "mismatch_samples": [{"cp": f"U+{c:04X}", "f4": a, "f12": b}
                                 for c, a, b in mismatch[:12]],
        }
        if mismatch:
            issues.append(f"(3,1)fmt4 与 (3,10)fmt12 在 BMP 上有 {len(mismatch)} 处映射不一致!")

    # CJK 覆盖抽样 (对每个 Windows 子表)
    samples = {
        "URO_sample": list(range(0x4E00, 0xA000, 113)),
        "kana_sample": list(range(0x3041, 0x30FB, 7)),
        "hangul_sample": list(range(0xAC00, 0xD7A4, 601)),
        "latin_sample": list(range(0x21, 0x7F)),
    }
    cov = {}
    for st in subtables:
        if st["platform"] != 3:
            continue
        m = sub_maps[st["key"]]
        cov[st["key"]] = {k: sum(1 for c in v if c in m) for k, v in samples.items()}
    r["cmap_coverage_samples"] = cov

    # 字形真值映射 (优先 f12) 与 URO advance 均一性
    best_map = windows_f12 if windows_f12 else (windows_f4 or {})
    hmtx = f["hmtx"]
    if best_map:
        advs = {hmtx[best_map[cp]][0] for cp in samples["URO_sample"] if cp in best_map}
        r["uro_advance_values"] = sorted(advs)
        if len(advs) > 1:
            issues.append(f"URO 抽样 advance 不均一: {sorted(advs)}")

    # ---- 3. 测试码位明细 ----
    detail = []
    for cp, name in TEST_CPS:
        entry = {"cp": f"U+{cp:04X}", "name": name}
        for st in subtables:
            entry[st["key"]] = sub_maps[st["key"]].get(cp)
        gname = best_map.get(cp)
        if gname is not None:
            adv, lsb = hmtx[gname]
            bb = glyph_bbox(f, gname)
            entry.update({"glyph": gname, "advance": adv, "lsb": lsb,
                          "bbox": list(bb) if isinstance(bb, tuple) else bb,
                          "empty_outline": bb is None})
            if bb is None and cp not in (0x0020, 0x3000):
                issues.append(f"U+{cp:04X} {name}: 映射字形 {gname} 轮廓为空!")
        detail.append(entry)
    r["test_codepoints"] = detail

    # ---- 4. 测试串期望宽度 (hmtx 真值) ----
    expected = {}
    for s, cps in TEST_STRINGS.items():
        total, ok = 0, True
        for cp in cps:
            g = best_map.get(cp)
            if g is None:
                ok = False
                break
            total += hmtx[g][0]
        expected[s] = total if ok else None
    r["expected_extents_from_hmtx"] = expected

    # ---- 5. name ----
    names = {}
    for nid in (1, 2, 4, 6, 16, 17):
        vals = sorted({n.toUnicode() for n in f["name"].names if n.nameID == nid})
        if vals:
            names[str(nid)] = vals
    r["name_records"] = names

    # ---- 6. OS/2 ----
    o2 = f["OS/2"]
    cp1_bits = decode_cp1(o2.ulCodePageRange1)
    has_cjk_bits = bool(CJK_CP_BITS & {int(k) for k in cp1_bits})
    r["os2"] = {
        "version": o2.version,
        "usWeightClass": o2.usWeightClass,
        "usWidthClass": o2.usWidthClass,
        "fsSelection": f"0x{o2.fsSelection:04X}",
        "xAvgCharWidth": o2.xAvgCharWidth,
        "usMaxContext": getattr(o2, "usMaxContext", None),
        "panose": [o2.panose.bFamilyType, o2.panose.bSerifStyle, o2.panose.bProportion],
        "cp1_raw": f"0x{o2.ulCodePageRange1:08X}",
        "cp2_raw": f"0x{o2.ulCodePageRange2:08X}",
        "ur1_raw": f"0x{o2.ulUnicodeRange1:08X}",
        "ur2_raw": f"0x{o2.ulUnicodeRange2:08X}",
        "cp1_decoded": cp1_bits,
        "cp1_has_cjk_bits": has_cjk_bits,
        "ur_bit59_CJK_URO": bool((o2.ulUnicodeRange2 >> (UNI_BIT59 - 32)) & 1),
    }
    if not has_cjk_bits:
        issues.append("OS/2 ulCodePageRange1 无任何 CJK 代码页位 (17-21): charset 感知的 GDI 应用"
                      "将无法按 CJK charset 枚举/选择本字体")

    # ---- 7. GSUB/GPOS 覆盖 ----
    otl = {}
    cjk_glyphs = {best_map[cp] for cp in samples["URO_sample"] if cp in best_map}
    for tag in ("GSUB", "GPOS"):
        if tag not in f:
            otl[tag] = "absent"
            continue
        tbl = f[tag]
        lookups = tbl.table.LookupList.Lookup
        types, cjk_hit = {}, 0
        for lk in lookups:
            types[lk.LookupType] = types.get(lk.LookupType, 0) + 1
            for st in lk.SubTable:
                cov_obj = getattr(st, "Coverage", None)
                if cov_obj is None:
                    continue
                try:
                    if cov_obj.glyphs and set(cov_obj.glyphs) & cjk_glyphs:
                        cjk_hit += 1
                        break
                except Exception:
                    pass
        otl[tag] = {"lookups": len(lookups), "types": types, "cover_cjk_glyphs": cjk_hit}
    r["opentype_layout"] = otl

    r["issues"] = issues

    # ---- 输出 ----
    jpath = os.path.join(args.outdir, f"{label}.json")
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(r, fh, ensure_ascii=False, indent=2, default=str)

    def fmt(v):
        return "-" if v is None else str(v)

    lines = [f"# 表级诊断: {label}", "", f"文件: `{args.font}`", ""]
    m = r["meta"]
    lines += [
        "| 项 | 值 |", "|---|---|",
        f"| upem | {m['upem']} |", f"| numGlyphs | {m['numGlyphs']} |",
        f"| numberOfHMetrics | {m['numberOfHMetrics']} |",
        f"| head.flags | 0x{m['head_flags']:04X} |",
        f"| fontRevision | {m['fontRevision']} |",
        f"| post.isFixedPitch | {m['post_isFixedPitch']} |",
        f"| gasp | {m['gasp']} |", "",
    ]
    lines += ["## cmap 子表", "", "| 子表 | entries |", "|---|---|"]
    for st in subtables:
        lines.append(f"| {st['key']} (lang={st['language']}) | {st['entries']} |")
    if "cmap_f4_vs_f12" in r:
        v = r["cmap_f4_vs_f12"]
        lines += ["", f"f4/f12 BMP 一致性: {v['f4_entries']} vs {v['f12_bmp_entries']}, "
                      f"mismatch={v['mismatches']} (样本: {v['mismatch_samples'][:4]})"]
    lines += ["", "## 覆盖抽样 (Windows 子表)", "",
              "| 子表 | 拉丁 | URO | 假名 | 谚文 |", "|---|---|---|---|---|"]
    for key, c in cov.items():
        lines.append(f"| {key} | {c['latin_sample']}/{len(samples['latin_sample'])} "
                     f"| {c['URO_sample']}/{len(samples['URO_sample'])} "
                     f"| {c['kana_sample']}/{len(samples['kana_sample'])} "
                     f"| {c['hangul_sample']}/{len(samples['hangul_sample'])} |")
    lines += ["", "## 测试码位", "", "| 码位 | glyph | advance | lsb | bbox | 空? |",
              "|---|---|---|---|---|---|"]
    for d in detail:
        lines.append(f"| {d['cp']} {d['name']} | {fmt(d.get('glyph'))} | {fmt(d.get('advance'))} "
                     f"| {fmt(d.get('lsb'))} | {fmt(d.get('bbox'))} | {fmt(d.get('empty_outline'))} |")
    lines += ["", "## 测试串期望宽度 (hmtx 真值)", "", "| 串 | 宽度 (design units) |", "|---|---|"]
    for s, w in expected.items():
        lines.append(f"| {s} | {fmt(w)} |")
    lines += ["", "## OS/2", "",
              f"- version={r['os2']['version']} weight={r['os2']['usWeightClass']} "
              f"widthClass={r['os2']['usWidthClass']} fsSelection={r['os2']['fsSelection']}",
              f"- ulCodePageRange1 = {r['os2']['cp1_raw']}",
              f"- 解码: {cp1_bits}",
              f"- 含 CJK 代码页位 (17-21): {has_cjk_bits}",
              f"- ulUnicodeRange bit59 (CJK URO): {r['os2']['ur_bit59_CJK_URO']}", ""]
    lines += ["## OTL", "", f"- GSUB: {otl.get('GSUB')}", f"- GPOS: {otl.get('GPOS')}", ""]
    if issues:
        lines += ["## 发现的问题", ""]
        lines += [f"- {i}" for i in issues]
    else:
        lines += ["## 未发现表级问题", ""]
    mpath = os.path.join(args.outdir, f"{label}.md")
    with open(mpath, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print(f"[diagnose] {label}: issues={len(issues)} -> {jpath}")
    for i in issues:
        print(f"  ! {i}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
