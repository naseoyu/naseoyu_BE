# Excel 기준 모델(AIDC_데이터기반_비용예측_대시보드.xlsx)을 여러 입력 조건으로 재계산해
# Python 구현 검증용 기준값(fixture)을 만든다.
#
# - 원본 파일은 읽기만 한다. 임시 폴더에 복사한 사본을 열고, 저장하지 않고 닫는다.
# - Windows + Microsoft Excel(COM) 필요. 결과: tests/fixtures/excel_scenarios.json
#
# 사용: powershell -ExecutionPolicy Bypass -File tools\build_excel_fixtures.ps1 -Workbook "<원본 xlsx 경로>"
param(
    [Parameter(Mandatory = $true)][string]$Workbook,
    [string]$Out = ""
)
$ErrorActionPreference = "Stop"
if (-not $Out) { $Out = Join-Path $PSScriptRoot "..\tests\fixtures\excel_scenarios.json" }
function Get-Sheet($wb, $suffix) {
    foreach ($ws in $wb.Worksheets) { if ($ws.Name.EndsWith($suffix)) { return $ws } }
    throw "sheet not found: $suffix"
}

# id, 가동시점, 사용개월, GPU 종류 번호(Investment_Main!B5), GPU 개수, 스토리지 등급(B6), DIA Gbps, 환율, 가동률
$scenarios = @(
    @{ id = "S1_excel_default";      start = "2026-10-01"; months = 60; gpu = 5;  count = 100; storage = 2; dia = 2;  fx = 1330; util = 1 },
    @{ id = "S2_air_h100_36m";       start = "2027-03-01"; months = 36; gpu = 1;  count = 50;  storage = 1; dia = 5;  fx = 1330; util = 1 },
    @{ id = "S3_oem_gb300_large";    start = "2028-07-01"; months = 60; gpu = 12; count = 300; storage = 3; dia = 10; fx = 1330; util = 1 },
    @{ id = "S4_nvl576_24m_late";    start = "2030-12-01"; months = 24; gpu = 8;  count = 10;  storage = 2; dia = 1;  fx = 1330; util = 1 },
    @{ id = "S5_gb300nvl72_fx1400";  start = "2029-01-01"; months = 48; gpu = 6;  count = 250; storage = 2; dia = 4;  fx = 1400; util = 1 },
    @{ id = "S6_oem_h100_air_large"; start = "2026-12-01"; months = 60; gpu = 9;  count = 400; storage = 3; dia = 3;  fx = 1330; util = 1 }
)

$src = (Resolve-Path $Workbook).Path
$tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("aidc_fixture_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $tmpDir | Out-Null
$copy = Join-Path $tmpDir "model_copy.xlsx"
Copy-Item $src $copy

function To-Iso($serial) { if ($serial -is [double]) { [DateTime]::FromOADate($serial).ToString("yyyy-MM-dd") } else { $null } }

$excel = New-Object -ComObject Excel.Application
$excel.Visible = $false
$excel.DisplayAlerts = $false
$results = @()
try {
    $wb = $excel.Workbooks.Open($copy, 0, $false)
    $io = Get-Sheet $wb "Input_Output"
    $inv = Get-Sheet $wb "Investment_Main"
    $pl = Get-Sheet $wb "PL"
    $dc = Get-Sheet $wb "DC_Cost"
    foreach ($s in $scenarios) {
        $d = [DateTime]::ParseExact($s.start, "yyyy-MM-dd", $null)
        $io.Range("C6").Value2 = [double]$s.fx
        $io.Range("C7").Value2 = [double]$s.util
        $io.Range("C23").Value2 = $d.ToOADate()
        $io.Range("C38").Value2 = [double]$s.months
        $io.Range("C55").Value2 = [double]$s.count
        $io.Range("C66").Value2 = [double]$s.dia
        $inv.Range("B5").Value2 = [double]$s.gpu
        $inv.Range("B6").Value2 = [double]$s.storage
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $excel.CalculateFull()
        $sw.Stop()
        $keys = @("yMinus1", "y0", "yPlus1", "yPlus2", "yPlus3", "yPlus4")
        $cols = @("E", "F", "G", "H", "I", "J")
        $periods = @()
        for ($i = 0; $i -lt 6; $i++) {
            $c = $cols[$i]
            $periods += [ordered]@{
                key = $keys[$i]
                startDate = To-Iso $pl.Range("$($c)9").Value2
                endDate = To-Iso $pl.Range("$($c)10").Value2
                months = $pl.Range("$($c)11").Value2
            }
        }
        $matrix = [ordered]@{}
        for ($item = 1; $item -le 25; $item++) {
            $row = 11 + $item
            $vals = [ordered]@{}
            for ($i = 0; $i -lt 6; $i++) { $vals[$keys[$i]] = [double]$pl.Range("$($cols[$i])$row").Value2 }
            $matrix["$item"] = $vals
        }
        $results += [ordered]@{
            id = $s.id
            inputs = [ordered]@{ commencement_date = $s.start; usage_months = $s.months; gpu_system_index = $s.gpu; gpu_count = $s.count; storage_tier = $s.storage; dia_gbps = $s.dia; fx_krw_per_usd = $s.fx; utilization = $s.util }
            intermediate = [ordered]@{
                it_kw_total = $inv.Range("K8").Value2
                gpu_capex_krw = $inv.Range("X5").Value2
                storage_capex_krw = $inv.Range("X6").Value2
                ainw_capex_krw = $inv.Range("X7").Value2
                land_krw = $inv.Range("X22").Value2
                dc_build_krw = $inv.Range("X23").Value2
                fitout_krw = $inv.Range("X24").Value2
                dlc_krw = $inv.Range("X25").Value2
                center_it_mw = $dc.Range("H31").Value2
                utility_mw = $dc.Range("G31").Value2
                share_a = $dc.Range("F31").Value2
            }
            periods = $periods
            matrix = $matrix
            recalc_ms = $sw.ElapsedMilliseconds
        }
        Write-Host ("{0}: recalculated in {1} ms" -f $s.id, $sw.ElapsedMilliseconds)
    }
    $wb.Close($false)
}
finally {
    $excel.Quit()
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($excel) | Out-Null
    Remove-Item $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
}
$payload = [ordered]@{
    source_file = [IO.Path]::GetFileName($src)
    source_sha256 = (Get-FileHash $src -Algorithm SHA256).Hash.ToLower()
    generated_at = (Get-Date).ToString("s")
    note = "Excel COM CalculateFull 결과(PL 시트 12~36행 = 25개 항목, E~J열 = Y-1~Y+4). 원본 미수정."
    scenarios = $results
}
New-Item -ItemType Directory -Force (Split-Path $Out) | Out-Null
$json = $payload | ConvertTo-Json -Depth 8
[IO.File]::WriteAllText((Join-Path (Resolve-Path (Split-Path $Out)) (Split-Path $Out -Leaf)), $json, (New-Object Text.UTF8Encoding $false))
Write-Host "wrote $Out"
