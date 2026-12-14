# Build he_render.exe with Zig (as the C/C++ compiler). Run from this folder:
#   powershell -ExecutionPolicy Bypass -File .\build.ps1
# Fetches the sources it needs into third_party\ the first time:
#   kode54's Highly Experimental core and psflib at fixed commits, and zlib 1.3.1.
param([string]$Opt = 'O2')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$tp = Join-Path $root 'third_party'
New-Item -ItemType Directory -Force $tp | Out-Null

function Get-Source($url, $dir, $ref) {
  if (Test-Path (Join-Path $tp $dir)) { return }
  git clone --quiet $url (Join-Path $tp $dir)
  if ($LASTEXITCODE) { throw "git clone $url failed" }
  git -C (Join-Path $tp $dir) checkout --quiet $ref
  if ($LASTEXITCODE) { throw "git checkout $ref failed" }
}
Get-Source 'https://bitbucket.org/losnoco/highly_experimental.git' 'highly_experimental' 'b6ba47f27d8d7cb82508fcf9ca2ad5177c9e261f'
Get-Source 'https://bitbucket.org/losnoco/psflib.git' 'psflib' '8c7d5fb1c3f31c233c46b6a3938f8d9535c09ad3'
Get-Source 'https://github.com/madler/zlib.git' 'zlib' 'v1.3.1'

$core = Join-Path $tp 'highly_experimental\Core'
$psflib = Join-Path $tp 'psflib'
$z = Join-Path $tp 'zlib'
$objdir = Join-Path $root "obj\$Opt"
$patched = Join-Path $root 'obj\patched'
New-Item -ItemType Directory -Force $objdir | Out-Null

# Instrumented copies of three core files (trace and replay; the emulation is unchanged).
$py = if (Get-Command py -ErrorAction SilentlyContinue) { @('py', '-3') } else { @('python') }
Get-ChildItem $patched -Filter *.c -ErrorAction SilentlyContinue | Remove-Item -Confirm:$false
& $py[0] $py[1..9] (Join-Path $root 'engine\patch_he.py') $core $patched | Out-Null
if ($LASTEXITCODE) { throw 'patch_he.py failed' }
$c = @('bios.c', 'iop.c', 'ioptimer.c', 'psx.c', 'r3000.c', 'spu.c', 'spucore.c', 'vfs.c') | ForEach-Object {
  if (Test-Path "$patched\$_") { "$patched\$_" } else { "$core\$_" }
}
$c += @("$psflib\psflib.c", "$psflib\psf2fs.c")
$c += (Get-ChildItem $z -Filter *.c | Where-Object { $_.Name -notmatch '^(example|minigzip)' } | ForEach-Object { $_.FullName })

# The core is old C written for MSVC: keep signed overflow and aliasing defined.
$flags = @("-$Opt", '-fwrapv', '-fno-strict-aliasing', '-DEMU_COMPILE', '-DEMU_LITTLE_ENDIAN',
           "-I$tp", "-I$core", "-I$z", '-w', '-fno-sanitize=undefined')
$objs = @()
foreach ($f in $c) {
  $o = Join-Path $objdir (([IO.Path]::GetFileNameWithoutExtension($f)) + '.o')
  & zig cc @flags -std=gnu99 -c $f -o $o
  if ($LASTEXITCODE) { throw "compile failed: $f" }
  $objs += $o
}
& zig c++ @flags -c (Join-Path $root 'engine\he_render.cpp') -o (Join-Path $objdir 'he_render.o')
if ($LASTEXITCODE) { throw 'compile failed: he_render.cpp' }
& zig c++ "-$Opt" @objs (Join-Path $objdir 'he_render.o') -o (Join-Path $root 'he_render.exe')
if ($LASTEXITCODE) { throw 'link failed' }
Write-Host 'built he_render.exe'
