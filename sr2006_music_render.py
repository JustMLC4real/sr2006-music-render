"""Render the eleven sequenced tracks of Sega Rally 2006 (PS2) to FLAC, exactly.

    python sr2006_music_render.py <game folder> -o <output folder> [--tracks 1,8] [--extended]

The game's own sound driver plays each song in Highly Experimental (he_render).
Nothing sits between the emulated sound chip and the file: no volume, fade or
silence trimming.

  * Looping tracks: the intro and one pass of the loop. Up to the loop point
    this is bit for bit the emulator's normal output. The driver itself never
    plays two passes exactly alike (it picks other voices and gives some
    instruments a random detune), so for the loop the sound chip is fed the
    driver's register writes of exactly one pass again: from LOOPSTART on, the
    audio repeats bit for bit. LOOPSTART and LOOPLENGTH (in samples) are in the
    tags, for players that loop on them.
  * Jingles: from the driver's first tick to the first sample from which the
    output no longer changes (the reverb has died away).
  * --extended also writes a version to listen to straight through: the intro,
    two passes of the loop and a 10-second fade (dithered), into extended/.

Needs: the game files (DATA.FAI, DATA.FAB, IOP), the sr2006-music-rip repository
next to this one (or in SR2006_RIP), he_render.exe (build.ps1), hebios.bin
(bios.py), numpy, and the flac command line encoder on PATH (or in FLAC).
"""
import argparse
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'engine'))

import sr2006lab  # noqa: E402
from sr2006lab import RATE, Game  # noqa: E402
from sr2006rip.psf2 import ORDER, TITLES, track_number  # noqa: E402
from tracelib import TICK_FRAMES  # noqa: E402
from trackbuild import Track  # noqa: E402

FLAC = os.environ.get('FLAC', 'flac')
REPEATS = 3            # passes rendered after the window, to prove the repetition
FADE_S = 10
LOOPS = 2


def render(g, n, log):
    """-> (int16 array (frames, 2), loop start, loop end) for bank song n;
    loop start = loop end = 0 for a jingle."""
    t = Track(g, n, log)
    t.run_driver()
    f_start = t.frame(t.song.first_tick)          # the tick that plays the first moment of the music
    if t.looping:
        t.run_probes()
        j = t.find_window()
        if j.problems:
            raise RuntimeError(f'no clean place to close the loop: {j.problems}')
        P = t.N * TICK_FRAMES
        repeats = REPEATS
        while True:
            pcm = t.render_loop(repeats)
            a = t.analyse_loop(pcm, repeats)
            if not a['equal_to_driver']:
                raise RuntimeError("the replay is not equal to the driver's own run")
            f_end = t.frame(j.tick + t.N * (repeats + 1))
            k = j.tick                              # the loop starts on the first tick from which the mix repeats exactly
            while t.frame(k) < a['periodic_from']:
                k += 1
            f_loop = t.frame(k)
            if f_loop + 3 * P <= f_end:
                break
            if repeats >= 9:
                raise RuntimeError('the audio does not settle into an exact repetition')
            repeats += 2
        mix = pcm[f_start:f_loop + P]
        ls, le = f_loop - f_start, f_loop - f_start + P
        periods = (f_end - f_loop) // P
        played = np.concatenate([mix] + [mix[ls:le]] * (periods - 1))
        if not np.array_equal(played, pcm[f_start:f_start + len(played)]):
            raise RuntimeError('looping the file does not reproduce the render')
        log(f'    loop {ls / RATE:.3f} s + {P / RATE:.3f} s, checked over {periods} passes')
        return mix, ls, le
    rows = t.script(0)
    pcm = t.render_script(rows, len(t.stock))
    if not np.array_equal(pcm, t.stock):
        raise RuntimeError("the replay is not equal to the driver's own run")
    rest = pcm[-1]                                  # the reverb comes to rest on a constant -1 or -2, never 0
    f_last = int(np.nonzero(np.any(pcm != rest, axis=1))[0][-1]) + 1
    if len(pcm) - f_last < 5 * RATE:
        raise RuntimeError('the sound has not come to rest at the end of the render')
    log(f'    plays once, {(f_last - f_start) / RATE:.3f} s')
    return pcm[f_start:f_last], 0, 0


def extended(mix, ls, le, seed):
    """Intro, LOOPS passes of the loop, then a FADE_S raised-cosine fade while
    the loop goes on (TPDF dither in the fade); a jingle stays as it is."""
    if not le:
        return mix
    loop = le - ls
    fs = le + (LOOPS - 1) * loop
    fl = FADE_S * RATE
    idx = np.arange(fs + fl)
    src = mix[np.where(idx < le, idx, ls + (idx - ls) % loop)]
    g = 0.5 * (1 + np.cos(np.pi * np.arange(fl) / fl))
    rng = np.random.default_rng(seed)
    tpdf = rng.random((fl, 2)) - rng.random((fl, 2))
    out = src.copy()
    out[fs:] = np.clip(np.round(src[fs:] * g[:, None] + tpdf), -32768, 32767).astype(np.int16)
    return out


def write_flac(path, pcm, tags, tmp):
    wav = os.path.join(tmp, 'track.wav')
    with wave.open(wav, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype('<i2').tobytes())
    cmd = [FLAC, '--silent', '--best', '-f', '-o', path]
    for k, v in tags.items():
        cmd.append(f'--tag={k}={v}')
    subprocess.run(cmd + [wav], check=True)


def main():
    ap = argparse.ArgumentParser(description='Render the sequenced music of Sega Rally 2006 (PS2) to FLAC.')
    ap.add_argument('game', help='folder with DATA.FAI, DATA.FAB and IOP')
    ap.add_argument('-o', '--output', required=True, help='output folder')
    ap.add_argument('--tracks', help='only these track numbers, e.g. 1,8')
    ap.add_argument('--extended', action='store_true', help='also write intro + 2 loops + fade versions')
    a = ap.parse_args()
    for f, how in ((sr2006lab.HE_RENDER, 'run build.ps1'), (sr2006lab.HEBIOS, 'run bios.py')):
        if not os.path.exists(f):
            sys.exit(f'{f} is missing: {how} first.')
    keep = {int(x) for x in a.tracks.split(',')} if a.tracks else None
    os.makedirs(a.output, exist_ok=True)
    if a.extended:
        os.makedirs(os.path.join(a.output, 'extended'), exist_ok=True)
    g = Game(a.game)
    with tempfile.TemporaryDirectory() as tmp:
        for n in ORDER:
            tn = track_number(n)
            if keep and tn not in keep:
                continue
            name = f'{tn:02d} {TITLES[n]}'
            print(name, flush=True)
            mix, ls, le = render(g, n, lambda s: print(s, flush=True))
            tags = {'TITLE': TITLES[n], 'ALBUM': 'Sega Rally 2006', 'TRACKNUMBER': tn, 'TRACKTOTAL': len(ORDER),
                    'DATE': '2006', 'COPYRIGHT': 'Sega',
                    'COMMENT': f"Sega Rally 2006 (PS2). Bank song {n:02d}, played by the game's own sound driver "
                               f"in Highly Experimental."}
            if le:
                tags.update(LOOPSTART=ls, LOOPLENGTH=le - ls)
            write_flac(os.path.join(a.output, name + '.flac'), mix, tags, tmp)
            if a.extended:
                ext = {k: v for k, v in tags.items() if not k.startswith('LOOP')}
                write_flac(os.path.join(a.output, 'extended', name + '.flac'), extended(mix, ls, le, tn), ext, tmp)
    print('done')


if __name__ == '__main__':
    main()
