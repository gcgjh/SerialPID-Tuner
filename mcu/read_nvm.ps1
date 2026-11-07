#Requires -Version 7
<#
.SYNOPSIS
  读取 MCU NVM 区并落盘（调试用）。

.DESCRIPTION
  调试用，输出位置：docs/bringup/ocd-nvm-<时间戳>.log（相对仓库根，可用 -OutFile 改）。

  这个脚本是 2026-11-07 那次一次性 OpenOCD 命令的收编版。当时把 Windows 路径直接拼进
  `-c "log_output $env:TEMP\ocd_nvm.log"`，OpenOCD 的 -c 参数是 Tcl 脚本，字符串里的
  反斜杠被 Tcl 当转义符吃掉，`C:\Users\...\Temp\ocd_nvm.log` 退化成一个相对文件名，
  最终落在仓库根目录：`C:UsersshehuAppDataLocalTempocd_nvm.log`。

  本脚本不再把路径交给 Tcl 的 log_output，而是由 PowerShell 把 OpenOCD 的全部输出
  重定向到 `docs/bringup/`；路径全程用 Join-Path / 绝对路径，不再拼字符串。

.PARAMETER Address
  NVM 起始地址，默认 0x0800fc00（STM32F1 最后一页）。

.PARAMETER Words
  读取的字数（32 位），默认 8；16 字节能覆盖 `pid_nvm_t` 28 B。

.PARAMETER Interface
  OpenOCD 接口配置，默认 interface/cmsis-dap.cfg。

.PARAMETER Target
  OpenOCD 目标配置，默认 target/stm32f1x.cfg。

.PARAMETER OutFile
  输出文件；不填则写 docs/bringup/ocd-nvm-<yyyyMMdd-HHmmss>.log。

.PARAMETER DryRun
  只打印将执行的命令与输出路径，不调用 OpenOCD；无板子时用它核对路径。

.EXAMPLE
  pwsh -File mcu\read_nvm.ps1 -DryRun

.EXAMPLE
  pwsh -File mcu\read_nvm.ps1 -Address 0x0800fc00 -Target target/stm32f1x.cfg
#>
[CmdletBinding()]
param(
    [string]$Address = '0x0800fc00',
    [int]$Words = 8,
    [string]$Interface = 'interface/cmsis-dap.cfg',
    [string]$Target = 'target/stm32f1x.cfg',
    [string]$OutFile = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot

if (-not $OutFile) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $OutFile = Join-Path $repo "docs\bringup\ocd-nvm-$stamp.log"
}
$outFull = [IO.Path]::GetFullPath($OutFile)
$outDir = Split-Path -Parent $outFull
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$openocd = (Get-Command openocd -ErrorAction SilentlyContinue)?.Source
if (-not $openocd) {
    $candidate = 'S:\openocd\xpack-openocd-0.12.0-7-win32-x64\xpack-openocd-0.12.0-7\bin\openocd.exe'
    if (Test-Path -LiteralPath $candidate) { $openocd = $candidate }
}
if (-not $openocd) { throw '找不到 openocd.exe；把 -Interface/-Target 指对，或先装 xpack-openocd' }

$argsList = @(
    '-f', $Interface,
    '-f', $Target,
    '-c', 'init',
    '-c', "mdw $Address $Words",
    '-c', 'shutdown'
)

if ($DryRun) {
    "OUT: $outFull"
    "CMD: $openocd $($argsList -join ' ')"
    exit 0
}

& $openocd @argsList 2>&1 | Out-File -LiteralPath $outFull -Encoding utf8
$code = $LASTEXITCODE
if ($code -ne 0) { throw "OpenOCD 读取失败（exit=$code），日志：$outFull" }
"OK: $outFull"
