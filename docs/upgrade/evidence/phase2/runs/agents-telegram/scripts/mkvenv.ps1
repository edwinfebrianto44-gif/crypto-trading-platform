# Usage: mkvenv.ps1 <name> <pip install args...>
# Creates venvs\<name>, upgrades nothing, installs the given args and logs to evidence\install_<name>.log
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$PipArgs
)
$ErrorActionPreference = "Continue"
$root = "d:\projectIndividu\ctp-research-tmp\agents-telegram"
$py = "C:\Users\DEV ERP\AppData\Local\Programs\Python\Python312\python.exe"
$venv = Join-Path $root "venvs\$Name"
$log = Join-Path $root "evidence\install_$Name.log"
New-Item -ItemType Directory -Force -Path (Join-Path $root "evidence") | Out-Null
"=== $(Get-Date -Format o) create venv $venv" | Out-File -FilePath $log -Encoding utf8
if (-not (Test-Path $venv)) { & $py -m venv $venv 2>&1 | Out-File -FilePath $log -Append -Encoding utf8 }
$vpy = Join-Path $venv "Scripts\python.exe"
"=== pip install $($PipArgs -join ' ')" | Out-File -FilePath $log -Append -Encoding utf8
$t0 = Get-Date
& $vpy -m pip install --disable-pip-version-check @PipArgs 2>&1 | Out-File -FilePath $log -Append -Encoding utf8
$code = $LASTEXITCODE
$secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
"=== exit code $code after $secs s" | Out-File -FilePath $log -Append -Encoding utf8
& $vpy -m pip freeze --all 2>&1 | Out-File -FilePath (Join-Path $root "evidence\freeze_$Name.txt") -Encoding utf8
"done $Name exit=$code secs=$secs"
