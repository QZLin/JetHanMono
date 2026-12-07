# win_gate.ps1 - orchestrator: run win_gate_font.ps1 in a child process per font,
# then aggregate PASS/FAIL into a GitHub Step Summary and exit non-zero on any fail.
#
# Child process isolation keeps AddFontResourceExW(FR_PRIVATE) clean per font
# (centered/scaled ship the same family name; registration must never overlap).
#
# Usage:  powershell -File font-build/tools/win_gate/win_gate.ps1 `
#           -FontRoot font-build/output -OutDir win-gate-results
param(
  [string]$FontRoot = 'font-build/output',
  [string]$OutDir = 'win-gate-results'
)
$ErrorActionPreference = 'Continue'
$root = $PWD.Path
$tool = Join-Path $root 'font-build/tools/win_gate/win_gate_font.ps1'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$targets = @()
foreach ($variant in 'centered', 'scaled') {
  $dir = Join-Path $FontRoot $variant
  if (Test-Path $dir) {
    foreach ($f in @(Get-ChildItem $dir -Filter 'JetHanMono-*.ttf' | Sort-Object Name)) {
      $targets += @{ path=$f.FullName; label=("$variant/" + $f.BaseName) }
    }
  } else {
    Write-Host "[win-gate] WARNING: variant dir missing: $dir"
  }
}

if ($targets.Count -eq 0) {
  Write-Host "[win-gate] FAIL: no JetHanMono-*.ttf found under $FontRoot"
  exit 1
}
Write-Host "[win-gate] targets: $($targets.Count)"

$summary = New-Object 'System.Collections.Generic.List[object]'
$failedFonts = 0
foreach ($t in $targets) {
  Write-Host "=== Windows render gate: $($t.label) ==="
  $out = Join-Path $OutDir ($t.label -replace '[/\\]', '__')
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File $tool `
      -FontPath $t.path -Label $t.label -OutDir $out
  $childCode = $LASTEXITCODE
  $rj = Join-Path $out 'result.json'
  $res = $null
  if (Test-Path $rj) {
    try { $res = Get-Content $rj -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
  }
  if ($res) {
    $nChecks = @($res.checks).Count
    $nFailed = @(@($res.checks) | Where-Object { -not $_.pass }).Count
    $summary += [ordered]@{
      label = $res.label; pass = [bool]$res.pass; checks = $nChecks; failed = $nFailed
      tmAve = $(if ($res.gdi_metrics) { $res.gdi_metrics.tmAveCharWidth } else { $null })
      exit = $childCode
    }
  } else {
    $summary += [ordered]@{ label=$t.label; pass=$false; checks=0; failed=0; tmAve=$null; exit=$childCode }
    Write-Host "[win-gate] no result.json for $($t.label) (exit=$childCode)"
  }
  if ($childCode -ne 0) { $failedFonts++ }
}

# ---- console table + GitHub Step Summary ----
Write-Host ""
Write-Host "==== Windows render gate summary ($($targets.Count) fonts) ===="
foreach ($s in $summary) {
  Write-Host ("{0}  {1,-30}  checks={2}/{3}  tmAve={4}  exit={5}" -f `
    $(if ($s.pass) { 'PASS' } else { 'FAIL' }), $s.label, ($s.checks - $s.failed), $s.checks, $s.tmAve, $s.exit)
}

$md = New-Object 'System.Collections.Generic.List[string]'
$md.Add("## Windows native render gate (GDI + DirectWrite)")
$md.Add("")
$md.Add("| result | font | checks | tmAveCharWidth |")
$md.Add("|---|---|---|---|")
foreach ($s in $summary) {
  $md.Add(("| {0} | `{1}` | {2}/{3} | {4} |" -f `
    $(if ($s.pass) { 'PASS' } else { '**FAIL**' }), $s.label, ($s.checks - $s.failed), $s.checks, $s.tmAve))
}
$md.Add("")
$md.Add("Contract asserted: OS/2.xAvgCharWidth=600 -> GDI tmAveCharWidth=600 -> full-width advance = 2 x tmAve = 1200 (2:1 grid). Detail: docs/render-probe/.")
$summaryMd = ($md -join "`n")
if ($env:GITHUB_STEP_SUMMARY) {
  [IO.File]::AppendAllText($env:GITHUB_STEP_SUMMARY, $summaryMd + "`n`n", (New-Object System.Text.UTF8Encoding($false)))
}
Write-Host ""

if ($failedFonts -gt 0) {
  Write-Host "[win-gate] FAIL: $failedFonts/$($targets.Count) fonts failed the Windows render gate"
  exit 1
}
Write-Host "[win-gate] PASS: all $($targets.Count) fonts passed the Windows render gate"
exit 0
