# PostToolUse 훅: .py 파일이 수정되면 pytest를 돌려 결과 요약을 Claude에게 보여준다.
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$path = $payload.tool_input.file_path
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not ($path -like "*.py") -or -not (Test-Path $python)) { exit 0 }

Push-Location $root
$out = & $python -m pytest -q -x 2>&1 | Out-String
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) {
    # exit 2 → stderr 내용이 Claude에게 전달되어 바로 수정하도록 유도
    [Console]::Error.WriteLine("pytest 실패:`n" + (($out -split "`n") | Select-Object -Last 30 | Out-String))
    exit 2
}
exit 0
