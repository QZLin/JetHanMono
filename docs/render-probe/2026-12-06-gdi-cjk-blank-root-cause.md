# fontview.exe / Ditto 中文异常空白 — 根因定案与修复记录

- 日期：2026-12-06（Asia/Shanghai）
- 症状：构建出的字体在 fontview.exe、Windows 原生字体选择（DirectWrite 之外的
  GDI 度量路径）、Ditto（GDI）上，中文字符之间出现约**一个字宽**的异常空白；
  PyCharm（JBR/DWrite 系）与浏览器正常。
- 适用版本：v1.003 – v1.006 全部受影响（v1.003 与 v1.004 除 name/head 外逐字节
  一致，症状与版本无关）；**v1.007 修复**。
- 本文是 probe 分支三份排查报告（v1 全量取证 → v2 复核勘误 → v3 根因实锤）的
  最终整理版；完整取证过程见该分支的原始报告（分支已于根因闭环后清理）。

## TL;DR

**根因：`OS/2.xAvgCharWidth` 被 fontTools Merger 收尾重算为全部字形宽度的算术
平均（1176），而 Windows GDI 无视微软"勿依赖此值排版"的警告，把
`tmAveCharWidth`（= 该字段）当作 DBCS 半格宽参与步进计算：全角步进
= 2 × 1176 = 2352，每个汉字凭空多出约一个全角格的空白。**

- fontTools 的 `Merger._postMerge()` 会自动执行 `recalcAvgCharWidth`，按合并后
  hmtx 的算术平均重算该字段。本字体 43449 个 1200u CJK 字形 + 1757 个 600u
  拉丁字形 → 平均 1176。
- GDI 在 charset 感知的 DBCS 排版路径上直接消费该字段（实测 `GetTextMetrics`
  返回 `tmAveCharWidth = 1176`，`GetCharWidth32W(中) = 2352 = 2 × 1176`）。
- DWrite 全链路正常（字形面映射/advance/文本栈塑形全对）——这解释了
  PyCharm/浏览器正常而 GDI 系应用异常的"撕裂"现象。
- **修复（v1.007）**：按 OS/2 v0–2 旧版加权公式（a–z=64、space=166 等权重合计
  1000）重算 `xAvgCharWidth`，落在拉丁格宽 **600** → 全角步进恢复
  2 × 600 = 1200 的 2:1 网格。

## 取证方法：真实 Windows runner 上的原生渲染探针

沙盒无法执行 Windows 二进制，全部结论来自 CI workflow 在 **windows-latest
runner** 上的逐字体独立进程探测：

- **GDI 探针**：`AddFontResourceExW(FR_PRIVATE)` 私有加载 →
  `EnumFontFamiliesExW` 枚举 → `GetGlyphIndicesW` / `GetCharWidth32W` /
  `GetTextExtentPoint32W`（映射与步进）→ `GetGlyphOutlineW`（栅格化墨迹）→
  `TextOutW` 位图渲染 + 列级墨迹间隙分析（直接复现"异常空格"并量化）。
- **DWrite 探针**：WPF `GlyphTypeface`（DWrite 字形面视图，无回退）+
  `FormattedText`（完整文本栈塑形）+ `RenderTargetBitmap` 渲染。
- 对照组：JetBrains Mono 上游、拼合前 Noto 子集、仅改目标字段的受控实验变体。

三轮探针运行：v1（工具缺陷修正）→ **v2 复现症状** → **v3 归因矩阵闭环**。

## v2：干净 Windows 上精确复现用户症状

| 测量 | 修复前构建（v1.006） | 期望 |
|---|---|---|
| `GetGlyphIndicesW(中)` | 10019，映射正确 | 10019 |
| `GetGlyphOutlineW(中)` 墨迹 | 327795 非零字节，有墨 | >0 |
| **`GetCharWidth32W(中)`** | **2352** | **1200** |
| **`GetTextExtentPoint32W("中文")`** | **4704** | **2400** |
| **TextOut 渲染墨迹间隙** | **1297–1469u ≈ 1.1–1.2 个全角格** | ≤203u |
| DWrite 字形面 gid/advance(中) | 10019 / 1200，正常 | 1200 |
| DWrite 文本栈塑形 "中文" | 2400，正常 | 2400 |

`tmAveCharWidth = 1176`、`tmMaxCharWidth = 4148`，且 2352 = 2 × 1176 精确成立
——GDI 把 `tmAveCharWidth` 当 **DBCS 半格宽**，全角步进 = 2 × tmAveCharWidth。
字体映射/轮廓完全正常，缺陷只在**度量驱动步进**这一层，与用户看到的
"有字形但间距多一格"完全吻合。

## v3：归因矩阵（xAvgCharWidth × hinting 2×2）

| 变体 | xAvgCharWidth | cvt/fpgm/prep | GDI width(中) | 渲染间隙 | 判定 |
|---|---|---|---|---|---|
| 修复后构建 (centered/scaled) | **600** | 有 | **1200（全部 6 档字号）** | ≤203u | **PASS** |
| var-ctl-fullavg（对照） | 1181 | 有 | 2362 | 1328–1391u | FAIL（复现） |
| var-ctl-fullavg-nohint | 1181 | **无** | 2362 | 同上 | FAIL（复现） |
| var-xavg600-nohint | **600** | **无** | **1200** | ≤203u | **PASS** |

→ **hinting 表无关；xAvgCharWidth 是唯一决定因素**。

## 排查史中的勘误（防再犯）

1. **codepage 位编号误判**：初版探针把 CJK 代码页位错标在 bit10–14 且只解码
   bit0–14，导致"字体无 CJK 代码页位"的误判。现行规范位表：bit17=932、
   bit18=936、bit19=949、bit20=950、bit21=1361。v1.006 已按 fontTools 内置
   `recalcCodePageRanges`（FontForge 算法）重算并补齐。
2. **codepage 位实验收尾**（受控变体实测）：GDI 实际消费 **bit17–21**（现行
   规范位表）；再叠加老 spec 位 10–14 完全无效；清掉 bit17–21 会被替换为
   SimSun。v1.006 的修复方向被操作系统行为直接证实。
3. **环境因素排查**（同名族多版本文件残留 + GDI/DWrite 缓存撕裂）在根因
   定案前曾是第一嫌疑——它们真实存在且能制造"部分应用旧文件、部分应用
   新文件"的撕裂，但仍按 §升级注意 执行为准。

## 业界对照

- **Sarasa Gothic** 显式设 `xAvgCharWidth = 500` = 其拉丁格宽（upm 1000）→
  2 × tmAve = 1000 = CJK 步进，两套规则下都正确。
- **JetBrains Mono 上游** xAvgCharWidth = 600 = 拉丁格宽，天然免疫。
- **Nerd Fonts #522**（D2Coding）：Notepad/Eclipse 韩文间距异常、Linux 正常，
  根因同为 xAvgCharWidth，Notepad 按双倍宽度处理谚文且无视 OS/2 表版本；
  Nerd Fonts 以 `--xavgcharwidth` 保留原值解决。
- **FontForge #5896/#5936**：与本项目同模型的 duospaced 字体（拉丁 500/
  全角 1000）被 FontForge 重生成后 `xAvgCharWidth` 500→944、
  `post.isFixedPitch` 1→0，Windows 记事本同样出现异常间距；修复 =
  `isFixedPitch=true` + `xAvgCharWidth=单宽字符宽度`。
- 现行 spec 的"全字形平均"公式与 GDI 的 DBCS 半格宽假设**不相容**——任何
  "CJK 字形数 ≫ 拉丁"的 fontTools Merger 管线字体都会中招。

## 修复落点（v1.007）

1. `font-build/tools/rename.py`：`compute_x_avg_char_width()` 按 OS/2 旧版
   加权公式重算（1176 → 600），与 `post.isFixedPitch = 1`（已有）配套。
2. `font-build/tools/audit_metadata.py`：**M18** 独立重算对拍 + Basic Latin
   众数 advance 一致性，防回归。
3. CI（build-font.yml）新增 **win-gate** job（windows-latest）：对双变体 ×
   8 字重全 16 个 ttf 逐字体独立进程断言 GDI 契约
   （tmAveCharWidth==600±1、全角步进 1200±2、混排 extent 全套 ±2/字符、
   TextOut 渲染无全格空白）与 DWrite 塑形（GlyphTypeface/FormattedText），
   作为发布质量门槛（release job `needs` 该 job）。门禁脚本在
   `font-build/tools/win_gate/`。
   首轮门禁运行（run 47721904543）顺带发现一个无害现象并纳入容差：
   在病理字号 ppem=1000 下，GDI TrueType 解释器对细字重（Thin/ExtraLight）
   的网格拟合使有效步进 +0.5/字符（拉丁 600→600.5、全角=2×→1201），
   实用字号（em=64）与 DWrite 设计度量（无 hinting）对全部 16 款字体
   精确无误；v1.007 缺陷签名是 +1152/字符（2352/4704），±1/字符容差
   不削弱回归锁。

## 升级注意与排障（如升级后仍见空白）

1. **确认实际生效的文件**：字体属性 → 详细信息 → 版本应为 1.007+。Windows
   对同名族字体的覆盖安装常残留 `JetHanM_1.ttf` 等旧文件，GDI 与 DWrite
   各有独立缓存，"A 应用旧文件、B 应用新文件"是现实组合。
2. 彻底重装：卸载全部 JetHan Mono → 重启（或重启 Windows Font Cache 服务）
   → 只装一个方案 → 完全退出并重启 IDE。
3. Ditto 需在选项里**重新选择一次字体**（其 INI 存档的 LOGFONT/charset 是
   旧值时不会自动跟随字体文件更新）。

## 附件

- 门禁脚本：`font-build/tools/win_gate/win_gate.ps1`（汇总）+
  `win_gate_font.ps1`（单字体 GDI+DWrite 断言）
- 表级诊断工具：`font-build/tools/diagnose_font.py`（GDI/DWrite 敏感表取证，
  本地即可跑，无需 Windows）
- 元数据审计：`font-build/tools/audit_metadata.py`（M1–M18）
- 关键 CI 运行（归因链）：main 构建 run 47643849616（症状复现）、probe 分支
  run 47645807957（v2 探针修正）、run 47646767101（v3 归因矩阵闭环）
