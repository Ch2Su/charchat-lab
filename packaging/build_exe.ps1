# charchat-lab.exe 만들기. 저장소 폴더에서 실행하세요:
#   powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
# 결과: 저장소 폴더의 charchat-lab.exe (옆의 .env, data, prompts를 그대로 씀)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    py -m venv .venv
}
& $python -m pip install -q -r requirements.txt -r packaging\requirements-build.txt
if (-not (Test-Path 'packaging\icon.ico')) { & $python packaging\make_icon.py }

& $python -m PyInstaller packaging\charchat-lab.spec --noconfirm --distpath $root --workpath build\pyinstaller
Write-Host "`n완료: $(Join-Path $root 'charchat-lab.exe')"
