# 작업 스케줄러에 매일 09:00 / 12:00 / 18:00 / 21:00 실행 작업을 등록합니다.
# 사용: PowerShell 에서  powershell -ExecutionPolicy Bypass -File .\register_task.ps1
$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$name = "CJU 승인결재 자동화"

$action = New-ScheduledTaskAction -Execute "$dir\run.bat" -WorkingDirectory $dir
$triggers = @("09:00", "12:00", "18:00", "21:00") | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
# 로그인한 사용자 권한으로 실행 (비밀번호가 자격 증명 관리자에 사용자 단위로 저장되기 때문)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "등록 완료: 작업 스케줄러 > '$name' (09:00, 12:00, 18:00, 21:00)"
Write-Host "지금 한 번 시험하려면:  Start-ScheduledTask -TaskName '$name'"
