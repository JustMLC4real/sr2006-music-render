"""Shared helpers: build a PSF2 for one song, render it with he_render, read
the PCM and the register trace."""
import os
import subprocess
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# the sr2006-music-rip repository: SR2006_RIP, or next to this repository
sys.path.insert(0, os.environ.get('SR2006_RIP') or os.path.join(ROOT, '..', 'sr2006-music-rip'))

from sr2006rip.psf2 import (build_loader, build_player, check_game,  # noqa: E402
                            fix_import_versions, load_bank, patch_sndfi, psf2, song_cfg)

RATE = 48000
CYCLES_PER_FRAME = 768          # 36 864 000 Hz IOP clock / 48 000 Hz
TICK_FRAMES = 240               # the driver's 5 ms timer
HE_RENDER = os.path.join(ROOT, 'he_render.exe' if os.name == 'nt' else 'he_render')
HEBIOS = os.path.join(ROOT, 'hebios.bin')        # made by bios.py from your own PSF player plugin


class Game:
    def __init__(self, game_dir):
        sndfi, libsd = check_game(game_dir)
        self.bank_bytes, self.bank = load_bank(game_dir)
        self.base = {
            'psf2.irx': build_loader(),
            'sr2006.irx': build_player(),
            'sndfi.irx': patch_sndfi(sndfi),
            'libsd.irx': fix_import_versions(libsd),
        }
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def psf2_bytes(self, n, bank_bytes=None):
        files = dict(self.base)
        files['r2k5sngs.dat'] = bank_bytes if bank_bytes is not None else self.bank_bytes
        files['song.cfg'] = song_cfg(n)
        return psf2(files, {})

    def render(self, n, frames, bank_bytes=None, trace=False, no_vblank=False,
               reverb=True, exe=HE_RENDER, psf_path=None, replay=None, probe=None):
        """-> (int16 array (frames, 2), Trace or None).
        replay = (from cycle, array of (cycle, addr, data, mask)): from that
        cycle on the CPU stands still and the SPU2 gets these writes.
        probe = (first cycle, step, count): afterwards self.probes holds an
        array (count, 49): cycle and the envelope level of the 48 voices."""
        if psf_path is None:
            psf_path = os.path.join(self.tmp, 'song.psf2')
            with open(psf_path, 'wb') as f:
                f.write(self.psf2_bytes(n, bank_bytes))
        raw = os.path.join(self.tmp, 'song.raw')
        cmd = [exe, HEBIOS, psf_path, str(int(frames)), raw]
        if not reverb:
            cmd.append('--no-reverb')
        if no_vblank:
            cmd.append('--no-vblank')
        tpath = os.path.join(self.tmp, 'song.trace')
        if trace:
            cmd += ['--trace', tpath]
        if replay is not None:
            rpath = os.path.join(self.tmp, 'song.replay')
            with open(rpath, 'w') as f:
                f.write(''.join(f'{int(c)} {int(a):X} {int(d):X} {int(m):X}\n' for c, a, d, m in replay[1]))
            cmd += ['--replay', str(int(replay[0])), rpath]
        ppath = os.path.join(self.tmp, 'song.probe')
        if probe is not None:
            cmd += ['--probe', str(int(probe[0])), str(int(probe[1])), str(int(probe[2])), ppath]
        subprocess.run(cmd, check=True)
        if probe is not None:
            self.probes = np.loadtxt(ppath, dtype=np.int64, ndmin=2)
        pcm = np.fromfile(raw, dtype='<i2').reshape(-1, 2)
        if len(pcm) != frames:
            raise RuntimeError(f'expected {frames} frames, got {len(pcm)}')
        return pcm, (Trace(tpath) if trace else None)


class Trace:
    """W: SPU2 register writes (cycle, addr, data, mask); I: interrupts (cycle, bits)."""

    def __init__(self, path):
        w, i, r = [], [], []
        self.preboot = 0             # cycles the BIOS boot took; its sound is not in the output
        with open(path, 'r') as f:
            for line in f:
                p = line.split()
                if p[0] == 'W':
                    w.append((int(p[1]), int(p[2], 16), int(p[3], 16), int(p[4], 16)))
                elif p[0] == 'R':
                    r.append((int(p[1]), int(p[2], 16), int(p[3], 16), int(p[4], 16)))
                elif p[0] == 'P':
                    self.preboot = int(p[1])
                else:
                    i.append((int(p[1]), int(p[2], 16)))
        self.w = np.array(w, dtype=np.int64).reshape(-1, 4)
        self.i = np.array(i, dtype=np.int64).reshape(-1, 2)
        self.r = np.array(r, dtype=np.int64).reshape(-1, 4)       # register loads

    def halfwords(self):
        """Register writes split into 16-bit registers:
        -> array of (cycle, reg address 0x000-0x7FE, value)."""
        out = []
        for cyc, a, d, mask in self.w:
            a &= 0x7fc
            if mask & 0x0000ffff:
                out.append((cyc, a, d & 0xffff))
            if mask & 0xffff0000:
                out.append((cyc, a + 2, (d >> 16) & 0xffff))
        return np.array(out, dtype=np.int64).reshape(-1, 3)


def reg_name(a):
    """Name of an SPU2 register address (0x000-0x7FF)."""
    core = 0
    if 0x400 <= a < 0x760:
        core, a = 1, a - 0x400
    if a < 0x180:
        return f'c{core} v{a >> 4:02d} ' + ['VOLL', 'VOLR', 'PITCH', 'ADSR1', 'ADSR2', 'ENVX', 'VOLXL', 'VOLXR'][(a & 0xf) >> 1]
    if 0x1c0 <= a < 0x2e0:
        v, r = divmod(a - 0x1c0, 12)
        return f'c{core} v{v:02d} ' + ['SSAH', 'SSAL', 'LSAXH', 'LSAXL', 'NAXH', 'NAXL'][r >> 1]
    names = {0x180: 'PMON0', 0x182: 'PMON1', 0x184: 'NON0', 0x186: 'NON1', 0x188: 'VMIXL0', 0x18a: 'VMIXL1',
             0x18c: 'VMIXEL0', 0x18e: 'VMIXEL1', 0x190: 'VMIXR0', 0x192: 'VMIXR1', 0x194: 'VMIXER0',
             0x196: 'VMIXER1', 0x198: 'MMIX', 0x19a: 'ATTR', 0x19c: 'IRQAH', 0x19e: 'IRQAL',
             0x1a0: 'KON0', 0x1a2: 'KON1', 0x1a4: 'KOFF0', 0x1a6: 'KOFF1', 0x1a8: 'TSAH', 0x1aa: 'TSAL',
             0x1ac: 'STD', 0x1b0: 'ADMAS', 0x340: 'EAXH', 0x342: 'EAXL', 0x344: 'STATX'}
    if a in names:
        return f'c{core} {names[a]}'
    if 0x760 <= a < 0x7b0:
        c, r = divmod(a - 0x760, 0x28)
        return f'c{c} ' + ['MVOLL', 'MVOLR', 'EVOLL', 'EVOLR', 'AVOLL', 'AVOLR', 'BVOLL', 'BVOLR',
                           'MVOLXL', 'MVOLXR', 'IIR_ALPHA', 'ACC_COEF_A', 'ACC_COEF_B', 'ACC_COEF_C',
                           'ACC_COEF_D', 'IIR_COEF', 'FB_ALPHA', 'FB_X', 'IN_COEF_L', 'IN_COEF_R'][r >> 1]
    return f'c{core} reg{a:03X}'
