# Build he_render.exe with Zig (as the C/C++ compiler). Run from this folder:
#   powershell -ExecutionPolicy Bypass -File .\build.ps1
# Fetches the sources it needs into third_party\ the first time:
#   psf2wav (Highly Experimental core + psflib) at a fixed commit, and zlib 1.3.1.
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
Get-Source 'https://github.com/mitsuman/psf2wav.git' 'psf2wav' 'e07e01a816ae74ba9c7eeaffcd6d9bf7fb294afc'
Get-Source 'https://github.com/madler/zlib.git' 'zlib' 'v1.3.1'

$he = Join-Path $tp 'psf2wav\highly_experimental'
$core = Join-Path $he 'Highly_Experimental\Core'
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
$c += @("$he\psflib\psflib.c", "$he\psflib\psf2fs.c")
$c += (Get-ChildItem $z -Filter *.c | Where-Object { $_.Name -notmatch '^(example|minigzip)' } | ForEach-Object { $_.FullName })

# The core is old C written for MSVC: keep signed overflow and aliasing defined.
$flags = @("-$Opt", '-fwrapv', '-fno-strict-aliasing', '-DEMU_COMPILE', '-DEMU_LITTLE_ENDIAN',
           "-I$he", "-I$core", "-I$z", '-w', '-fno-sanitize=undefined')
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
