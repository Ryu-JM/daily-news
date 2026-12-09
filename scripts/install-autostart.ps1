# Windows 로그인 시 뉴스 서버를 백그라운드로 자동 실행하도록 작업 스케줄러에 등록한다.
# 실행:   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
# 제거:   Unregister-ScheduledTask -TaskName DailyNewsDigest -Confirm:$false
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    Write-Error "먼저 run.bat을 한 번 실행해 가상환경을 만드세요."
    exit 1
}
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m app.main" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "DailyNewsDigest" -Action $action -Trigger $trigger -Settings $settings -Description "IT/보안 뉴스 다이제스트 서버" -Force | Out-Null
Write-Output "등록 완료: 다음 로그인부터 자동 실행됩니다. 지금 바로 시작하려면: Start-ScheduledTask -TaskName DailyNewsDigest"
