# Umbra - one command to get demo-ready.
#
#   Right-click this file -> Run with PowerShell
#   or:  powershell -ExecutionPolicy Bypass -File START_DEMO.ps1
#
# Starts the service, checks the demo state is intact, and opens the four tabs
# in order. Safe to run repeatedly - it reuses a service that is already up and
# will not re-seed over good data.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Say($msg, $colour = "Gray") { Write-Host $msg -ForegroundColor $colour }

Say ""
Say "  UMBRA - demo startup" "Yellow"
Say "  ---------------------------------------------" "DarkGray"

# --- 1. service ------------------------------------------------------------

$up = $false
try {
    $h = Invoke-RestMethod "http://127.0.0.1:8000/health" -TimeoutSec 2
    $up = $true
    Say "  [1/5] service already running ($($h.tenants) tenants)" "Green"
} catch {
    Say "  [1/5] starting service..." "Gray"
    Start-Process powershell -ArgumentList @(
        "-NoExit", "-Command",
        "Set-Location '$PSScriptRoot'; python -m uvicorn umbra_service:app --port 8000"
    ) -WindowStyle Minimized

    foreach ($i in 1..20) {
        Start-Sleep -Milliseconds 700
        try { $h = Invoke-RestMethod "http://127.0.0.1:8000/health" -TimeoutSec 2
              $up = $true; break } catch { }
    }
    if ($up) { Say "        service up" "Green" }
    else { Say "        FAILED to start. Run uvicorn by hand and check the error." "Red"; exit 1 }
}

# --- 2. evidence harness ---------------------------------------------------

if (Test-Path "demo.html") {
    Say "  [2/5] demo.html present" "Green"
} else {
    Say "  [2/5] building demo.html..." "Gray"
    python run.py | Out-Null
    Say "        built" "Green"
}

# --- 3. demo data ----------------------------------------------------------

$tenants = Invoke-RestMethod "http://127.0.0.1:8000/v1/tenants"
$seeded  = @($tenants | Where-Object { $_.name -in @("Meridian Health","Northwind Freight","Cortex Logistics") })

if ($seeded.Count -lt 3) {
    Say "  [3/5] only $($seeded.Count)/3 tenants - seeding (takes ~4 min)..." "Yellow"
    python seed_demo.py
    $tenants = Invoke-RestMethod "http://127.0.0.1:8000/v1/tenants"
} else {
    Say "  [3/5] three tenants present" "Green"
}

# --- 4. pre-flight the numbers you will say out loud -----------------------

Say "  [4/5] pre-flight" "Gray"
$ok = $true
foreach ($n in @("Meridian Health","Northwind Freight","Cortex Logistics")) {
    $t = $tenants | Where-Object { $_.name -eq $n } | Select-Object -First 1
    if ($null -eq $t) { Say "        MISSING: $n" "Red"; $ok = $false; continue }
    $loss = "{0:N0}" -f $t.loss
    Say ("        {0,-18} signals {1,-6} outcomes {2,-5} loss Rs {3}" -f $t.name, $t.signals, $t.outcomes, $loss)
}

$cortex = $tenants | Where-Object { $_.name -eq "Cortex Logistics" } | Select-Object -First 1
if ($cortex -and $cortex.signals -gt 0) {
    Say "        WARNING: Cortex has data - the cold-start beat will not land." "Red"
    Say "                 Fix: python reset_cortex.py" "Red"
    $ok = $false
}
if ($ok) { Say "        all three look right" "Green" }

if (Test-Path "demo_keys.txt") {
    Say ""
    Say "  keys (paste these into the console):" "Yellow"
    Get-Content demo_keys.txt | ForEach-Object { Say "        $_" }
}

# --- 5. tabs, in order -----------------------------------------------------

Say ""
Say "  [5/5] opening four tabs, left to right" "Gray"
$tabs = @(
    "http://127.0.0.1:8000/",
    "http://127.0.0.1:8000/evidence",
    "http://127.0.0.1:8000/docs",
    "http://127.0.0.1:8000/board"
)
foreach ($t in $tabs) { Start-Process $t; Start-Sleep -Milliseconds 900 }

Say ""
Say "  ready." "Green"
Say "    tab 1  console          paste a key, hit load" "DarkGray"
Say "    tab 2  evidence         click 'jump to the miss'" "DarkGray"
Say "    tab 3  API docs         only if asked" "DarkGray"
Say "    tab 4  architecture     the 4:20 beat" "DarkGray"
Say ""
Say "  the live integration beat, when you get to it:" "Yellow"
Say "    python demo_live.py" "White"
Say ""
