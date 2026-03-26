# Batch-loop scraper orchestration
# Runs the scraper in batches of 50 profiles with automatic browser restart between batches
# The CSV-based resume mechanism ensures no duplicate work

param(
    [int]$BatchSize = 50,
    [int]$MaxBatches = 20,  # Safety limit: 50 * 20 = 1000 profiles max
    [int]$WaitBetweenBatches = 5,  # Seconds to wait between batches
    [string]$ProxyFile = $null,
    [int]$Concurrency = 8
)

$ScriptPath = Join-Path $PSScriptRoot "boss.py"
$OutputDir = Join-Path $PSScriptRoot "jameda_data_fast_fixed"

if (-not (Test-Path $ScriptPath)) {
    Write-Host "[ERROR] boss.py not found at $ScriptPath" -ForegroundColor Red
    exit 1
}

Write-Host ("=" * 80) -ForegroundColor Cyan
Write-Host "Batch Scraper - Batch-Loop Restart Strategy" -ForegroundColor Cyan
Write-Host ("=" * 80) -ForegroundColor Cyan
Write-Host "Batch Size: $BatchSize profiles per run" -ForegroundColor Yellow
Write-Host "Max Batches: $MaxBatches" -ForegroundColor Yellow
Write-Host "Wait Between Batches: $WaitBetweenBatches seconds" -ForegroundColor Yellow
if ($ProxyFile) {
    Write-Host "Proxies: $ProxyFile" -ForegroundColor Yellow
}
Write-Host "Concurrency: $Concurrency" -ForegroundColor Yellow
Write-Host ""

$batchNum = 0
$totalCompleted = 0

for ($i = 1; $i -le $MaxBatches; $i++) {
    $batchNum = $i
    Write-Host ("[BATCH {0:D2}] Starting..." -f $batchNum) -ForegroundColor Green
    
    # Build command
    $cmd = @(
        "python",
        $ScriptPath,
        "--batch-size", $BatchSize.ToString(),
        "--concurrency", $Concurrency.ToString(),
        "--outdir", $OutputDir
    )
    
    if ($ProxyFile) {
        $cmd += @("--proxy-file", $ProxyFile)
    }
    
    # Run batch
    & python $ScriptPath `
        --batch-size $BatchSize `
        --concurrency $Concurrency `
        --outdir $OutputDir `
        $(if ($ProxyFile) { @("--proxy-file", $ProxyFile) })
    
    $exitCode = $LASTEXITCODE
    
    if ($exitCode -eq 0) {
        Write-Host ("[BATCH {0:D2}] ✓ Completed (Browser restarted)" -f $batchNum) -ForegroundColor Green
        
        # Check if there are more URLs to process
        $doctorsCSV = Join-Path $OutputDir "doctors.csv"
        if (Test-Path $doctorsCSV) {
            $docCount = @(Import-Csv $doctorsCSV).Count
            Write-Host "  Total doctors scraped: $docCount" -ForegroundColor Gray
        }
        
        if ($i -lt $MaxBatches) {
            Write-Host "  Waiting $WaitBetweenBatches seconds before next batch..." -ForegroundColor Yellow
            Start-Sleep -Seconds $WaitBetweenBatches
        }
    } else {
        Write-Host ("[BATCH {0:D2}] ✗ Failed with exit code $exitCode" -f $batchNum) -ForegroundColor Red
        break
    }
}

Write-Host ""
Write-Host ("=" * 80) -ForegroundColor Cyan
Write-Host "Batch scraping completed!" -ForegroundColor Green
Write-Host ("=" * 80) -ForegroundColor Cyan

# Show final stats
$doctorsCSV = Join-Path $OutputDir "doctors.csv"
$reviewsCSV = Join-Path $OutputDir "reviews.csv"
if (Test-Path $doctorsCSV) {
    $docCount = @(Import-Csv $doctorsCSV).Count
    $revCount = 0
    if (Test-Path $reviewsCSV) {
        $revCount = @(Import-Csv $reviewsCSV).Count
    }
    Write-Host "Total doctors: $docCount" -ForegroundColor Cyan
    Write-Host "Total reviews: $revCount" -ForegroundColor Cyan
}
