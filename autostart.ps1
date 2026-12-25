# Starter orchestratorens faelles webside (alle projekter), naar du logger ind i Windows, og holder den i gang:
# en opgave i Windows' Opgavestyring starter den igen inden for et minut, hvis den bliver lukket.
#   .\autostart.ps1          laeg genvejen i Startup-mappen, og slaa vagten til
#   .\autostart.ps1 -Remove  fjern begge dele igen
param([switch]$Remove)
$task = 'Orchestrator webside'   # the same name as WEB_TASK in orchestrator.py
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Orchestrator webside.lnk'
if ($Remove) {
    Remove-Item $lnk -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Fjernet: $lnk og vagten '$task'"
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
# The task runs the page itself, so nothing starts every minute while it is up (IgnoreNew). Priority 5 is the normal one:
# a task gets a lower one by default, and the projects started from the page would inherit it.
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$orch`" web --wait --auto" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 5 `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Force -ErrorAction Stop `
    -Description 'Orchestrator: starter websiden igen, hvis den bliver lukket' | Out-Null
Start-ScheduledTask -TaskName $task   # the first look would else be a minute away; does nothing when the page is up
Write-Host "Vagten '$task' er slaaet til: bliver siden lukket, starter den igen inden for et minut."
