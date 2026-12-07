# win_gate_font.ps1 - per-font Windows native rendering gate (GDI + DirectWrite).
# Runs in its own powershell.exe process: AddFontResourceExW(FR_PRIVATE) keeps
# registration isolated per font (centered/scaled share the same family name).
#
# Asserts the v1.007 GDI contract (root cause: OS/2.xAvgCharWidth drives
# tmAveCharWidth, which GDI consumes as the DBCS half-cell width:
# full-width advance == 2 x tmAve; see docs/render-probe/ root-cause note):
#
#   GDI  (private load, em=1000 so 1px == 1 design unit, upem=1000):
#     G1  font registers and enumerates under a non-@ JetHan family
#     G2  GetGlyphIndicesW(U+4E2D) maps to a real glyph (not .notdef)
#     G3  GetTextMetricsW.tmAveCharWidth == 600 +-1   (= latin cell width)
#     G4  GetCharWidth32W(U+4E2D) == 1200 +-2         (must NOT be ~2 x broken tmAve)
#     G5  GetTextExtentPoint32W @em1000 (tol = 2 per char):
#           "AB"=1200+-2  U+4E2D=1200+-2  "U+4E2DU+6587"=2400+-4  "AU+4E2DB"=2400+-4
#           "A U+4E2D B"=3600+-6  "A U+3000U+4E2D U+3000B"=4800+-6
#     G6  GetTextExtentPoint32W @em64: "AB"=77+-2, "U+4E2DU+6587"=154+-3,
#         "AU+4E2DB"=154+-3   (practical-size advance check)
#     G7  GetGlyphOutlineW(U+4E2D) rasterizes ink > 0 bytes
#     G8b TextOutW render "U+4E2DU+6587" @em64: no internal ink-column gap
#         wider than 0.35em (blank-cell symptom was ~1.1-1.2 cell = 83-94px)
#     G8c TextOutW render "AU+4E2DB" @em64: same gap bound
#   DWrite (GlyphTypeface reads the file directly; no registration involved):
#     D1  CharacterToGlyphMap has U+4E2D
#     D2  AdvanceWidths(U+4E2D) == 1200 design units
#     D3  AdvanceWidths(U+0041) == 600
#     D4  AdvanceWidths(U+3000) == 1200
#     D5  FormattedText "U+4E2DU+6587" @em1000 == 2400 (full WPF/DWrite shaping)
#     D6  FormattedText "AU+4E2DB" @em1000 == 2400
#
# Emits result.json (checks + metrics) and exits 0/1.
# All source is ASCII: CJK test chars are built from [char] codepoints.
#
# Tolerances (CI run 47721904543 evidence): at the pathological ppem=1000, GDI's
# TrueType interpreter grid-fits JBM hinting so the EFFECTIVE advance of thin
# weights (Thin/ExtraLight) inflates by +0.5/char (latin 600 -> 600.5, full-width
# = 2 x 600.5 = 1201); every practical size (em=64, G6/G8) stays exact and
# DWrite design metrics are exact for all 16 fonts. The v1.007 bug signature is
# +1152/char (width 2352, extent 4704, gap ~1 cell) - the +-1/char tolerance
# keeps the regression lock while tolerating that interpreter rounding.
param(
  [Parameter(Mandatory=$true)][string]$FontPath,
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$Label = ''
)
$ErrorActionPreference = 'Continue'
if ([string]::IsNullOrEmpty($Label)) { $Label = [IO.Path]::GetFileNameWithoutExtension($FontPath) }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$checks = New-Object 'System.Collections.Generic.List[object]'
$errors = New-Object 'System.Collections.Generic.List[string]'

function Add-Check([string]$id, [string]$desc, $expect, $actual, [bool]$pass) {
  $script:checks.Add([ordered]@{ id=$id; desc=$desc; expect=$expect; actual=$actual; pass=[bool]$pass })
}

# ---- GDI P/Invoke (trimmed from probe; ASCII-safe) ----
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class GateG {
  [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
  public struct LOGFONTW {
    public int lfHeight; public int lfWidth; public int lfEscapement; public int lfOrientation;
    public int lfWeight; public byte lfItalic; public byte lfUnderline; public byte lfStrikeOut;
    public byte lfCharSet; public byte lfOutPrecision; public byte lfClipPrecision;
    public byte lfQuality; public byte lfPitchAndFamily;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst=32)] public string lfFaceName;
  }
  [StructLayout(LayoutKind.Sequential)] public struct SIZE { public int cx; public int cy; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int x; public int y; }
  [StructLayout(LayoutKind.Sequential)]
  public struct GLYPHMETRICS {
    public uint gmBlackBoxX; public uint gmBlackBoxY; public POINT gmptGlyphOrigin;
    public short gmCellIncX; public short gmCellIncY;
  }
  [StructLayout(LayoutKind.Sequential)] public struct FIXED { public ushort fract; public ushort value; }
  [StructLayout(LayoutKind.Sequential)] public struct MAT2 { public FIXED eM11; public FIXED eM12; public FIXED eM21; public FIXED eM22; }
  [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
  public struct TEXTMETRICW {
    public int tmHeight, tmAscent, tmDescent, tmInternalLeading, tmExternalLeading,
      tmAveCharWidth, tmMaxCharWidth, tmWeight, tmOverhang, tmDigitizedAspectX,
      tmDigitizedAspectY;
    public char tmFirstChar, tmLastChar, tmDefaultChar, tmBreakChar;
    public byte tmItalic, tmUnderlined, tmStruckOut, tmPitchAndFamily, tmCharSet;
  }

  public delegate int EnumFontFamExProc(ref LOGFONTW lf, IntPtr ntm, uint fontType, IntPtr lParam);

  [DllImport("gdi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
  public static extern int AddFontResourceExW(string lpszFilename, uint fl, IntPtr pdv);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
  public static extern int RemoveFontResourceExW(string lpszFilename, uint fl, IntPtr pdv);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern IntPtr CreateFontIndirectW(ref LOGFONTW lf);
  [DllImport("gdi32.dll")] public static extern IntPtr SelectObject(IntPtr hdc, IntPtr h);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr h);
  [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr h, IntPtr hdc);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern bool GetTextMetricsW(IntPtr hdc, out TEXTMETRICW lptm);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern uint GetGlyphIndicesW(IntPtr hdc, string lpstr, int c, ushort[] pgi, uint fl);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern bool GetCharWidth32W(IntPtr hdc, uint first, uint last, int[] buffer);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern bool GetTextExtentPoint32W(IntPtr hdc, string s, int c, out SIZE size);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern bool TextOutW(IntPtr hdc, int x, int y, string s, int c);
  [DllImport("gdi32.dll")] public static extern uint SetTextColor(IntPtr hdc, uint color);
  [DllImport("gdi32.dll")] public static extern int SetBkMode(IntPtr hdc, int mode);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern int GetTextFaceW(IntPtr hdc, int c, StringBuilder face);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern uint GetGlyphOutlineW(IntPtr hdc, uint uChar, uint fuFormat, ref GLYPHMETRICS lpgm, uint cbBuffer, byte[] lpvBuffer, ref MAT2 lpmat2);
  [DllImport("gdi32.dll", CharSet=CharSet.Unicode)]
  public static extern int EnumFontFamiliesExW(IntPtr hdc, ref LOGFONTW lpLogfont, EnumFontFamExProc lpProc, IntPtr lParam, uint dwFlags);

  public static System.Collections.Generic.List<string> LastEnum = new System.Collections.Generic.List<string>();
  private static int EnumProc(ref LOGFONTW lf, IntPtr ntm, uint t, IntPtr lp) {
    LastEnum.Add(lf.lfFaceName + "|" + lf.lfCharSet);
    return 1;
  }
  public static string[] Enumerate(IntPtr hdc) {
    LastEnum.Clear();
    LOGFONTW elf = new LOGFONTW();
    elf.lfCharSet = 1; elf.lfFaceName = "";
    EnumFontFamExProc proc = new EnumFontFamExProc(EnumProc);
    EnumFontFamiliesExW(hdc, ref elf, proc, IntPtr.Zero, 0);
    return LastEnum.ToArray();
  }
  public static MAT2 IdentityMat() {
    MAT2 m = new MAT2();
    m.eM11.value = 1; m.eM22.value = 1;
    return m;
  }
}
"@

function New-GateFont([string]$face, [int]$cs, [int]$em) {
  $lf = New-Object 'GateG+LOGFONTW'
  $lf.lfHeight = -1 * $em
  $lf.lfWeight = 400
  $lf.lfCharSet = $cs
  $lf.lfOutPrecision = 4   # OUT_TT_ONLY_PRECIS
  $lf.lfQuality = 5        # CLEARTYPE_QUALITY
  $lf.lfPitchAndFamily = 0
  $lf.lfFaceName = $face
  return $lf
}

function Analyze-Bitmap([System.Drawing.Bitmap]$bmp, [int]$em) {
  $w = $bmp.Width; $h = $bmp.Height
  $rect = New-Object System.Drawing.Rectangle(0, 0, $w, $h)
  $data = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
  $stride = $data.Stride
  $buf = New-Object byte[] ($stride * $h)
  [System.Runtime.InteropServices.Marshal]::Copy($data.Scan0, $buf, 0, $buf.Length)
  $bmp.UnlockBits($data)
  $cols = New-Object bool[] $w
  for ($x = 0; $x -lt $w; $x++) {
    for ($y = 0; $y -lt $h; $y++) {
      $o = $y * $stride + $x * 3
      if ($buf[$o] -lt 128 -or $buf[$o+1] -lt 128 -or $buf[$o+2] -lt 128) { $cols[$x] = $true; break }
    }
  }
  $runs = New-Object 'System.Collections.Generic.List[object]'
  $x = 0
  while ($x -lt $w) {
    if ($cols[$x]) {
      $s = $x
      while ($x -lt $w -and $cols[$x]) { $x++ }
      $runs.Add([ordered]@{ start=$s; end=($x-1) })
    } else { $x++ }
  }
  $maxGap = 0
  for ($i = 1; $i -lt $runs.Count; $i++) {
    $g0 = $runs[$i-1].end + 1; $g1 = $runs[$i].start - 1
    $gw = $g1 - $g0 + 1
    if ($gw -gt $maxGap) { $maxGap = $gw }
  }
  $first = -1; $last = -1
  if ($runs.Count -gt 0) { $first = $runs[0].start; $last = $runs[$runs.Count-1].end }
  return @{ max_gap_px=$maxGap; max_gap_design=[Math]::Round($maxGap * 1000.0 / $em, 1); ink_runs=$runs.Count; first_ink=$first; last_ink=$last }
}

# ---- CJK/Latin test chars (codepoint-built; ASCII-only source) ----
$cA = [char]0x41; $cB = [char]0x42; $cSp = [char]0x20
$cZh = [char]0x4E2D; $cWen = [char]0x6587; $cIsp = [char]0x3000
$sAB = "$cA$cB"; $sZh = "$cZh"; $sZhWen = "$cZh$cWen"; $sAZB = "$cA$cZh$cB"
$sASZB = "$cA$cSp$cZh$cSp$cB"; $sAIZB = "$cA$cIsp$cZh$cIsp$cB"

$gdiMetrics = $null
$dwriteMap = $null
$renders = New-Object 'System.Collections.Generic.List[object]'
$familyUsed = $null
$overallPass = $true
$added = -1

try {
  Add-Type -AssemblyName System.Drawing | Out-Null
} catch {
  $errors.Add("System.Drawing: " + $_.Exception.Message)
}

try {
  $added = [GateG]::AddFontResourceExW($FontPath, 0x10, [IntPtr]::Zero)   # FR_PRIVATE
  Add-Check 'G1a' 'AddFontResourceExW(FR_PRIVATE) registered' '>=1' $added ($added -ge 1)
  if ($added -lt 1) { throw "font failed to register" }

  $hdc = [GateG]::GetDC([IntPtr]::Zero)

  # ---- family discovery (non-@ face matching jethan) ----
  $enum = [GateG]::Enumerate($hdc)
  $familyUsed = $null
  foreach ($e in $enum) {
    $fam = ($e -split '\|')[0]
    if (-not $fam.StartsWith('@') -and $fam -match 'jethan') { $familyUsed = $fam; break }
  }
  if (-not $familyUsed) { throw "no JetHan family enumerated; got: $($enum -join ', ')" }
  Add-Check 'G1' 'GDI enumerates a non-@ JetHan family' 'JetHan*' $familyUsed $true

  # ---- em=1000: 1px == 1 design unit (upem=1000) ----
  $lf = New-GateFont $familyUsed 1 1000
  $h = [GateG]::CreateFontIndirectW([ref]$lf)
  $old = [GateG]::SelectObject($hdc, $h)

  $sb = New-Object System.Text.StringBuilder 64
  [void][GateG]::GetTextFaceW($hdc, 64, $sb)
  $faceNow = $sb.ToString()

  $gi = New-Object 'uint16[]' 1
  [void][GateG]::GetGlyphIndicesW($hdc, $sZh, 1, $gi, 1)   # GGI_MARK_NONEXISTING_GLYPHS
  $gidZh = $gi[0]
  Add-Check 'G2' 'GDI maps U+4E2D to a real glyph (not .notdef)' 'valid gid' $gidZh ($gidZh -gt 0 -and $gidZh -ne 65535)

  $tm = New-Object 'GateG+TEXTMETRICW'
  [void][GateG]::GetTextMetricsW($hdc, [ref]$tm)
  $gdiMetrics = [ordered]@{ face_now=$faceNow; tmAveCharWidth=$tm.tmAveCharWidth; tmMaxCharWidth=$tm.tmMaxCharWidth; tmHeight=$tm.tmHeight; tmCharSet=$tm.tmCharSet }
  Add-Check 'G3' 'GDI tmAveCharWidth == 600 +-1 (xAvgCharWidth contract)' '600+-1' $tm.tmAveCharWidth ([Math]::Abs($tm.tmAveCharWidth - 600) -le 1)

  $wid = New-Object 'int[]' 1
  $okW = [GateG]::GetCharWidth32W($hdc, 0x4E2D, 0x4E2D, $wid)
  Add-Check 'G4' 'GDI GetCharWidth32W(U+4E2D) == 1200 +-2' '1200+-2' $(if ($okW) { $wid[0] } else { $null }) ($okW -and [Math]::Abs($wid[0] - 1200) -le 2)

  foreach ($t in @(
    @{ id='G5a'; label='AB';                 s=$sAB;    want=1200; tol=2 },
    @{ id='G5b'; label='U+4E2D';             s=$sZh;    want=1200; tol=2 },
    @{ id='G5c'; label='U+4E2DU+6587';       s=$sZhWen; want=2400; tol=4 },
    @{ id='G5d'; label='AU+4E2DB';           s=$sAZB;   want=2400; tol=4 },
    @{ id='G5e'; label='A_sp_U+4E2D_sp_B';   s=$sASZB;  want=3600; tol=6 },
    @{ id='G5f'; label='A_isp_U+4E2D_isp_B'; s=$sAIZB;  want=4800; tol=6 }
  )) {
    $sz = New-Object 'GateG+SIZE'
    [void][GateG]::GetTextExtentPoint32W($hdc, $t.s, $t.s.Length, [ref]$sz)
    Add-Check $t.id ("GDI extent @em1000 '" + $t.label + "'") ("$($t.want)+-$($t.tol)") $sz.cx ([Math]::Abs($sz.cx - $t.want) -le $t.tol)
  }

  # ---- ink: GetGlyphOutlineW GGO_GRAY8_BITMAP ----
  $gm = New-Object 'GateG+GLYPHMETRICS'
  $mat = [GateG]::IdentityMat()
  $need = [GateG]::GetGlyphOutlineW($hdc, 0x4E2D, 4, [ref]$gm, 0, $null, [ref]$mat)
  $ink = -1
  if ($need -ne 0xFFFFFFFF -and $need -gt 0 -and $need -lt 4194304) {
    $buf = New-Object 'byte[]' $need
    $mat2 = [GateG]::IdentityMat()
    [void][GateG]::GetGlyphOutlineW($hdc, 0x4E2D, 4, [ref]$gm, $need, $buf, [ref]$mat2)
    $ink = 0
    for ($i = 0; $i -lt $need; $i++) { if ($buf[$i] -ne 0) { $ink++ } }
  }
  Add-Check 'G7' 'GDI rasterizes U+4E2D with ink (GGO_GRAY8_BITMAP)' '>0 bytes' $ink ($ink -gt 0)

  [void][GateG]::SelectObject($hdc, $old)
  [void][GateG]::DeleteObject($h)

  # ---- em=64 practical-size extents + render gap analysis ----
  foreach ($t in @(
    @{ id='G6a'; label='AB';           s=$sAB;    want=77;  tol=2; kind='extent' },
    @{ id='G6b'; label='U+4E2DU+6587'; s=$sZhWen; want=154; tol=3; kind='extent' },
    @{ id='G6c'; label='AU+4E2DB';     s=$sAZB;   want=154; tol=3; kind='extent' }
  )) {
    $lf64 = New-GateFont $familyUsed 1 64
    $h64 = [GateG]::CreateFontIndirectW([ref]$lf64)
    $old64 = [GateG]::SelectObject($hdc, $h64)
    $sz = New-Object 'GateG+SIZE'
    [void][GateG]::GetTextExtentPoint32W($hdc, $t.s, $t.s.Length, [ref]$sz)
    Add-Check $t.id ("GDI extent @em64 '" + $t.label + "'") "$($t.want)+-$($t.tol)" $sz.cx ([Math]::Abs($sz.cx - $t.want) -le $t.tol)
    [void][GateG]::SelectObject($hdc, $old64)
    [void][GateG]::DeleteObject($h64)

    # render + gap analysis (only for the two CJK-bearing strings)
    if ($t.id -ne 'G6a') {
      $w = [Math]::Max($sz.cx + 16, 32); $hh = 128
      $bmp = New-Object System.Drawing.Bitmap($w, $hh)
      $g = [System.Drawing.Graphics]::FromImage($bmp)
      $g.Clear([System.Drawing.Color]::White)
      $bdc = $g.GetHdc()
      $hf = [GateG]::CreateFontIndirectW([ref]$lf64)
      $bOld = [GateG]::SelectObject($bdc, $hf)
      [void][GateG]::SetBkMode($bdc, 1)   # TRANSPARENT
      [void][GateG]::SetTextColor($bdc, 0)
      [void][GateG]::TextOutW($bdc, 4, 24, $t.s, $t.s.Length)
      [void][GateG]::SelectObject($bdc, $bOld)
      [void][GateG]::DeleteObject($hf)
      $g.ReleaseHdc($bdc)
      $g.Dispose()
      $an = Analyze-Bitmap $bmp 64
      $png = Join-Path $OutDir ("render_{0}.png" -f $t.id)
      $bmp.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
      $bmp.Dispose()
      $renders.Add([ordered]@{ label=$t.label; png=$png; max_gap_px=$an.max_gap_px; max_gap_design=$an.max_gap_design; ink_runs=$an.ink_runs })
      $maxAllowed = [Math]::Round(0.35 * 64)   # 22px; blank-cell symptom was 83-94px
      Add-Check ('G8' + $t.id.Substring(2)) ("GDI render gap '" + $t.label + "' @em64") "<= ${maxAllowed}px" ("$($an.max_gap_px)px ($($an.max_gap_design)u)") ($an.max_gap_px -le $maxAllowed)
    }
  }

  [void][GateG]::ReleaseDC([IntPtr]::Zero, $hdc)
} catch {
  $errors.Add("gdi: " + $_.Exception.Message)
}

# ---- DirectWrite layer (GlyphTypeface reads file directly; WPF shaping) ----
try {
  Add-Type -AssemblyName PresentationCore | Out-Null
  $uri = New-Object System.Uri($FontPath)
  $gtf = New-Object System.Windows.Media.GlyphTypeface($uri)

  $gid = -1
  try { $gid = [int]$gtf.CharacterToGlyphMap[0x4E2D] } catch { $gid = -1 }
  Add-Check 'D1' 'DWrite CharacterToGlyphMap has U+4E2D' '>=0' $gid ($gid -ge 0)

  $advZh = $null; $advA = $null; $advIsp = $null
  if ($gid -ge 0) { try { $advZh = [Math]::Round([double]$gtf.AdvanceWidths[$gid] * 1000.0, 1) } catch { $advZh = $null } }
  try { $gA = [int]$gtf.CharacterToGlyphMap[0x41]; $advA = [Math]::Round([double]$gtf.AdvanceWidths[$gA] * 1000.0, 1) } catch { $advA = $null }
  try { $gI = [int]$gtf.CharacterToGlyphMap[0x3000]; $advIsp = [Math]::Round([double]$gtf.AdvanceWidths[$gI] * 1000.0, 1) } catch { $advIsp = $null }
  $dwriteMap = [ordered]@{ gid_U4E2D=$gid; adv_U4E2D=$advZh; adv_U0041=$advA; adv_U3000=$advIsp }
  Add-Check 'D2' 'DWrite advance(U+4E2D) design units' 1200 $advZh ($advZh -ne $null -and [Math]::Abs($advZh - 1200.0) -le 2)
  Add-Check 'D3' 'DWrite advance(U+0041) design units' 600 $advA ($advA -ne $null -and [Math]::Abs($advA - 600.0) -le 2)
  Add-Check 'D4' 'DWrite advance(U+3000) design units' 1200 $advIsp ($advIsp -ne $null -and [Math]::Abs($advIsp - 1200.0) -le 2)

  # FormattedText via uri#family (full WPF/DWrite shaping path)
  $famName = $null
  foreach ($kv in $gtf.FamilyNames.GetEnumerator()) { if (-not $famName) { $famName = $kv.Value } }
  if (-not $famName) { $famName = 'JetHan Mono' }
  $tf = $null
  try {
    $ff = New-Object System.Windows.Media.FontFamily($uri.AbsoluteUri + '#' + $famName)
    $tf = New-Object System.Windows.Media.Typeface($ff)
  } catch { $tf = $null }

  if ($tf) {
    $script:FT_TF = $tf
    function Get-FtWidth([string]$s, [double]$em) {
      try {
        $ft = New-Object System.Windows.Media.FormattedText($s, [System.Globalization.CultureInfo]::InvariantCulture, [System.Windows.FlowDirection]::LeftToRight, $script:FT_TF, $em, [System.Windows.Media.Brushes]::Black, [System.Windows.Media.TextFormattingMode]::Ideal, 1.0)
        return $ft.Width
      } catch {
        $ft = New-Object System.Windows.Media.FormattedText($s, [System.Globalization.CultureInfo]::InvariantCulture, [System.Windows.FlowDirection]::LeftToRight, $script:FT_TF, $em, [System.Windows.Media.Brushes]::Black)
        return $ft.Width
      }
    }
    $wZhWen = [Math]::Round((Get-FtWidth $sZhWen 1000.0), 1)
    $wAZB = [Math]::Round((Get-FtWidth $sAZB 1000.0), 1)
    Add-Check 'D5' 'DWrite FormattedText "U+4E2DU+6587" @em1000' 2400 $wZhWen ([Math]::Abs($wZhWen - 2400.0) -le 2)
    Add-Check 'D6' 'DWrite FormattedText "AU+4E2DB" @em1000' 2400 $wAZB ([Math]::Abs($wAZB - 2400.0) -le 2)
  } else {
    $errors.Add("DWrite Typeface resolution failed for family '$famName'")
  }
} catch {
  $errors.Add("dwrite: " + $_.Exception.Message)
}

try {
  if ($added -ge 1) { [void][GateG]::RemoveFontResourceExW($FontPath, 0x10, [IntPtr]::Zero) }
} catch { }

foreach ($c in $checks) { if (-not $c.pass) { $overallPass = $false } }
if ($errors.Count -gt 0) { $overallPass = $false }

$result = [ordered]@{
  gate = 'win-render-gate'
  label = $Label
  font = $FontPath
  family_used = $familyUsed
  pass = $overallPass
  checks = $checks
  gdi_metrics = $gdiMetrics
  dwrite_map = $dwriteMap
  renders = $renders
  errors = $errors
}
$json = $result | ConvertTo-Json -Depth 6
$outJson = Join-Path $OutDir 'result.json'
[IO.File]::WriteAllText($outJson, $json, (New-Object System.Text.UTF8Encoding($false)))

$failed = @($checks | Where-Object { -not $_.pass })
if ($overallPass) {
  Write-Host "[gate] PASS  $Label  ($($checks.Count) checks)"
} else {
  Write-Host "[gate] FAIL  $Label  ($($failed.Count)/$($checks.Count) checks failed)"
  foreach ($c in $failed) { Write-Host ("[gate]   - {0} {1}: expect={2} actual={3}" -f $c.id, $c.desc, $c.expect, $c.actual) }
  foreach ($e in $errors) { Write-Host "[gate]   - error: $e" }
}
exit $(if ($overallPass) { 0 } else { 1 })
