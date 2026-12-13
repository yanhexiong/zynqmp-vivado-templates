# Cross-platform PowerShell compatibility helpers delegating to Python toolchain discovery.
function Get-Axu4evPython {
    Invoke-Axu4evPython -Arguments @('-c', 'import sys; print(sys.executable)')
}

function Invoke-Axu4evPython {
    param([Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    $repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    & uv run --project $repoRoot python @Arguments
    if ($LASTEXITCODE -ne 0) { throw "uv run failed ($LASTEXITCODE)" }
}

function Enter-Axu4evToolchain {
    param(
        [Parameter(Mandatory)][ValidateSet('Vivado','Vitis')][string]$Product,
        [string]$Version = '',
        [string]$ToolDir = ''
    )
    $pyCode = @'
import sys
from zynqmp_host import select_toolchain
product, directory, version = sys.argv[1:4]
inst = select_toolchain(product, tool_dir=directory or None, tool_version=version or None)
print(inst.root.as_posix())
'@
    $root = Invoke-Axu4evPython -Arguments @('-c', $pyCode, $Product, $ToolDir, $Version) | Select-Object -Last 1
    if ($LASTEXITCODE -ne 0 -or !$root) { throw "Failed to locate $Product toolchain." }
    $var = if ($Product -eq 'Vivado') { 'XILINX_VIVADO' } else { 'XILINX_VITIS' }
    [Environment]::SetEnvironmentVariable($var, $root)
    $binDir = "$root/bin"
    $sep = [IO.Path]::PathSeparator
    $env:Path = "$binDir$sep$env:Path"
    if ($Product -eq 'Vitis') { $env:XILINX_SDK = $root }
    return $root
}
