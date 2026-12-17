# Starter orchestratorens faelles webside (alle projekter), naar du logger ind i Windows.
#   .\autostart.ps1          laeg genvejen i Startup-mappen
#   .\autostart.ps1 -Remove  fjern den igen
param([switch]$Remove)
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Orchestrator webside.lnk'
if ($Remove) {
    Remove-Item $lnk -ErrorAction SilentlyContinue
    Write-Host "Fjernet: $lnk"
    return
}
$py = (Get-Command python -ErrorAction Stop).Source
$pyw = Join-Path (Split-Path $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { throw "Fandt ikke pythonw.exe ved siden af $py" }
$orch = Join-Path $PSScriptRoot 'orchestrator.py'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$orch`" web --wait"
$s.WorkingDirectory = $PSScriptRoot
$s.Description = 'Orchestrator: faelles webside for alle projekter'
$s.Save()
Write-Host "Genvej lagt: $lnk"
Write-Host "Starter: $pyw `"$orch`" web --wait"
