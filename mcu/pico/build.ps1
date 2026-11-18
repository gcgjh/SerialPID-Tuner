<#
SerialPID Pico（RP2040）构建 / 烧录脚本

用法（PowerShell 7）：
  .\build.ps1 build      镜像到纯 ASCII 工作区并编译
  .\build.ps1 rebuild    清理后重新编译
  .\build.ps1 flash      把 build\serialpid_pico.uf2 拖到 RPI-RP2
  .\build.ps1 all        build + flash
  .\build.ps1 clean      删除镜像构建目录与本地产物

首次烧录：按住 BOOTSEL 插 USB，出现 RPI-RP2 盘后执行 flash。
后续烧录：固件实现了 1200 baud touch，上位机以 1200 打开再关闭 COM 口即可进 BOOTSEL。
#>
[CmdletBinding()]
param(
    [ValidateSet("build", "rebuild", "flash", "all", "clean")]
    [string]$Action = "build"
)

$ErrorActionPreference = "Stop"

$PicoSrc = $PSScriptRoot
$RepoRoot = (Resolve-Path (Join-Path $PicoSrc "..\..")).Path
$MirrorRoot = "C:\SerialPID-pico"
$MirrorPico = Join-Path $MirrorRoot "mcu\pico"
$BuildDir = Join-Path $MirrorPico "build"
$OutDir = Join-Path $PicoSrc "build"
$SdkPath = if ($env:PICO_SDK_PATH) { $env:PICO_SDK_PATH } else { "S:\pico_sdk\pico-sdk" }
$ToolchainRoot = "S:\arm_gcc\arm-gnu-toolchain-15.3.rel1-mingw-w64-i686-arm-none-eabi"
$CMake = "S:\CMake\bin\cmake.exe"
$Ninja = "S:\CMake\bin\ninja.exe"

function Sync-Source {
    New-Item -ItemType Directory -Force $MirrorPico | Out-Null
    New-Item -ItemType Directory -Force (Join-Path $MirrorRoot "mcu\Src") | Out-Null
    New-Item -ItemType Directory -Force (Join-Path $MirrorRoot "mcu\Inc") | Out-Null

    Copy-Item -Path (Join-Path $RepoRoot "mcu\Src\*") -Destination (Join-Path $MirrorRoot "mcu\Src") -Recurse -Force
    Copy-Item -Path (Join-Path $RepoRoot "mcu\Inc\*") -Destination (Join-Path $MirrorRoot "mcu\Inc") -Recurse -Force

    # 只镜像 mcu/pico 的源文件，不镜像 build 产物。
    Get-ChildItem -LiteralPath $PicoSrc -File | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $MirrorPico -Force
    }
}

function Invoke-Build {
    if (-not (Test-Path -LiteralPath $SdkPath)) {
        throw "pico-sdk 不存在：$SdkPath"
    }
    if (-not (Test-Path -LiteralPath $CMake)) {
        throw "cmake 不存在：$CMake"
    }
    if (-not (Test-Path -LiteralPath $Ninja)) {
        throw "ninja 不存在：$Ninja"
    }

    $env:PICO_SDK_PATH = $SdkPath
    $env:PICO_TOOLCHAIN_PATH = $ToolchainRoot
    $env:PATH = "$ToolchainRoot\bin;S:\CMake\bin;$env:PATH"

    Sync-Source
    New-Item -ItemType Directory -Force $OutDir | Out-Null

    & $CMake -S $MirrorPico -B $BuildDir -G Ninja `
        -DCMAKE_MAKE_PROGRAM="$Ninja" `
        -DCMAKE_BUILD_TYPE=Release `
        -DPICO_BOARD=pico `
        -DPICO_PLATFORM=rp2040 `
        -DPICO_SDK_PATH="$SdkPath"
    if ($LASTEXITCODE -ne 0) {
        throw "cmake configure failed: $LASTEXITCODE"
    }

    & $CMake --build $BuildDir --parallel
    if ($LASTEXITCODE -ne 0) {
        throw "cmake build failed: $LASTEXITCODE"
    }

    Get-ChildItem -LiteralPath $BuildDir -File |
        Where-Object { $_.Extension -in ".uf2", ".elf", ".bin", ".map" } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $OutDir -Force }

    $uf2 = Join-Path $OutDir "serialpid_pico.uf2"
    if (-not (Test-Path -LiteralPath $uf2)) {
        throw "没有生成 UF2：$uf2"
    }
    Write-Host "BUILD OK: $uf2"
}

function Invoke-Flash {
    $uf2 = Join-Path $OutDir "serialpid_pico.uf2"
    if (-not (Test-Path -LiteralPath $uf2)) {
        throw "UF2 不存在，请先执行 build：$uf2"
    }

    $vol = Get-Volume | Where-Object { $_.FileSystemLabel -eq "RPI-RP2" } | Select-Object -First 1
    if ($null -eq $vol -or $null -eq $vol.DriveLetter) {
        throw "没有检测到 RPI-RP2 盘。请按住 BOOTSEL 再插 USB，等盘符出现后重试。"
    }

    $target = "$($vol.DriveLetter):\"
    Copy-Item -LiteralPath $uf2 -Destination $target -Force
    Write-Host "FLASH OK: $uf2 -> $target"
}

switch ($Action) {
    "build" {
        Invoke-Build
    }
    "rebuild" {
        if (Test-Path -LiteralPath $BuildDir) {
            Remove-Item -LiteralPath $BuildDir -Recurse -Force
        }
        Invoke-Build
    }
    "flash" {
        Invoke-Flash
    }
    "all" {
        Invoke-Build
        Invoke-Flash
    }
    "clean" {
        if (Test-Path -LiteralPath $MirrorRoot) {
            Remove-Item -LiteralPath $MirrorRoot -Recurse -Force
        }
        if (Test-Path -LiteralPath $OutDir) {
            Remove-Item -LiteralPath $OutDir -Recurse -Force
        }
        Write-Host "CLEAN OK"
    }
}
