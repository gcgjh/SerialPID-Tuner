# card38：顺序跑"白天 4h + 过夜 8h"两档长稳压测。
#
# 为什么顺序跑而不是并行：两个实例同时抢 CPU，渲染耗时与内存数字互相污染，
# 报告里就说不清是谁的账。顺序跑总耗时约 12 h，建议下班前启动、第二天看报告。
#
# 用法（仓库根目录）：
#     .\scripts\soak_night.ps1                 # 默认 4 h + 8 h
#     .\scripts\soak_night.ps1 -Hours4 2 -Hours8 6   # 缩短时长做演练
#
# 产物：
#     docs/soak/soak-4h-<日期>.csv / .md
#     docs/soak/soak-8h-<日期>.csv / .md
#     docs/soak/soak-night.log              # 两档的控制台输出
#
# 注意：脚本内部会调用 SetThreadExecutionState 阻止睡眠，跑完自动恢复；
# 若用本脚本挂机，请不要同时跑 pytest / PyInstaller，否则指标不作数。
param(
    [double]$Hours4 = 4,
    [double]$Hours8 = 8
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = "C:\Users\shehu\Desktop\串口PID\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "找不到项目解释器：$python"
}

$log = Join-Path $root "docs\soak\soak-night.log"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmm"

function Invoke-Soak([string]$label, [double]$hours) {
    $csv = Join-Path $root "docs\soak\$label-$stamp.csv"
    "=== $label 开始 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')（$hours h）$csv" | Out-File -FilePath $log -Append -Encoding utf8
    & $python "tools/soak_test.py" --hours $hours --out $csv *>> $log
    $code = $LASTEXITCODE
    "=== $label 结束 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')，退出码 $code" | Out-File -FilePath $log -Append -Encoding utf8
    return $code
}

# 4 h 档在前（人还在工位时能看一眼中途数据），8 h 档接着过夜。
$code4 = Invoke-Soak "soak-4h" $Hours4
if ($code4 -eq 0) {
    $code8 = Invoke-Soak "soak-8h" $Hours8
} else {
    "4 h 档退出码 $code4，跳过 8 h 档（先看 docs/soak/soak-night.log）" | Out-File -FilePath $log -Append -Encoding utf8
    exit $code4
}
exit $code8
