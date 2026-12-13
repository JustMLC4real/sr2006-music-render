"""Render the eleven sequenced tracks of Sega Rally 2006 (PS2) to FLAC, exactly.

Run without arguments to open the window, or:

    python sr2006_music_render.py <game folder> -o <output folder>
        [--tracks 1,8] [--extended] [--album NAME] [--cover IMAGE]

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
next to this one (or in SR2006_RIP), he_render.exe (from the Releases page, or
build.ps1), a PSF player plugin for the BIOS (see bios.py; used by itself when
hebios.bin is missing), numpy, and the flac command line encoder on PATH (or in
the FLAC environment variable).
"""
import argparse
import os
import subprocess
import sys
import tempfile
import threading
import wave

import numpy as np

__version__ = '1.1.0'

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'engine'))

import bios  # noqa: E402
import sr2006lab  # noqa: E402
from sr2006lab import RATE, Game  # noqa: E402
from sr2006rip.psf2 import ORDER, TITLES, track_number  # noqa: E402
from tracelib import TICK_FRAMES  # noqa: E402
from trackbuild import Track  # noqa: E402

FLAC = os.environ.get('FLAC', 'flac')
REPEATS = 3            # passes rendered after the window, to prove the repetition
FADE_S = 10
LOOPS = 2
ALBUM = 'Sega Rally 2006'


class RenderError(Exception):
    pass


class Cancelled(Exception):
    pass


# ----------------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------------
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
            raise RenderError(f'no clean place to close the loop: {j.problems}')
        P = t.N * TICK_FRAMES
        repeats = REPEATS
        while True:
            pcm = t.render_loop(repeats)
            a = t.analyse_loop(pcm, repeats)
            if not a['equal_to_driver']:
                raise RenderError("the replay is not equal to the driver's own run")
            f_end = t.frame(j.tick + t.N * (repeats + 1))
            k = j.tick                              # the loop starts on the first tick from which the mix repeats exactly
            while t.frame(k) < a['periodic_from']:
                k += 1
            f_loop = t.frame(k)
            if f_loop + 3 * P <= f_end:
                break
            if repeats >= 9:
                raise RenderError('the audio does not settle into an exact repetition')
            repeats += 2
        mix = pcm[f_start:f_loop + P]
        ls, le = f_loop - f_start, f_loop - f_start + P
        periods = (f_end - f_loop) // P
        played = np.concatenate([mix] + [mix[ls:le]] * (periods - 1))
        if not np.array_equal(played, pcm[f_start:f_start + len(played)]):
            raise RenderError('looping the file does not reproduce the render')
        log(f'    loop {ls / RATE:.3f} s + {P / RATE:.3f} s, checked over {periods} passes')
        return mix, ls, le
    rows = t.script(0)
    pcm = t.render_script(rows, len(t.stock))
    if not np.array_equal(pcm, t.stock):
        raise RenderError("the replay is not equal to the driver's own run")
    rest = pcm[-1]                                  # the reverb comes to rest on a constant -1 or -2, never 0
    f_last = int(np.nonzero(np.any(pcm != rest, axis=1))[0][-1]) + 1
    if len(pcm) - f_last < 5 * RATE:
        raise RenderError('the sound has not come to rest at the end of the render')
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


def write_flac(path, pcm, tags, cover, tmp):
    wav = os.path.join(tmp, 'track.wav')
    with wave.open(wav, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype('<i2').tobytes())
    cmd = [FLAC, '--silent', '--best', '-f', '-o', path]
    for k, v in tags.items():
        cmd.append(f'--tag={k}={v}')
    if cover:
        cmd.append(f'--picture=3||Front cover||{cover}')
    try:
        subprocess.run(cmd + [wav], check=True, capture_output=True, text=True)
    except FileNotFoundError:
        raise RenderError(f'the flac encoder ({FLAC}) was not found: install it (winget install Xiph.FLAC) '
                          'or set the FLAC environment variable')
    except subprocess.CalledProcessError as err:
        raise RenderError(f'flac failed: {err.stderr.strip() or err}')


def check_setup(log):
    if not os.path.exists(sr2006lab.HE_RENDER):
        raise RenderError(f'{sr2006lab.HE_RENDER} is missing: download he_render.exe from the Releases page '
                          'and put it next to this script, or build it with build.ps1.')
    if not os.path.exists(sr2006lab.HEBIOS):
        log('hebios.bin is missing; looking for a PSF player plugin...')
        try:
            bios.make(log=log)
        except RuntimeError as err:
            raise RenderError(str(err))


def run(game_dir, outdir, tracks=None, ext=False, album=ALBUM, cover=None, log=print, cancel=None):
    """Render the tracks (all, or the track numbers in `tracks`) into outdir."""
    check_setup(log)
    if cover:
        cover = os.path.abspath(cover)
        if not os.path.isfile(cover):
            raise RenderError(f'cover image not found: {cover}')
        if os.path.splitext(cover)[1].lower() not in ('.jpg', '.jpeg', '.png'):
            raise RenderError('the cover must be a JPEG or PNG image')
    os.makedirs(outdir, exist_ok=True)
    if ext:
        os.makedirs(os.path.join(outdir, 'extended'), exist_ok=True)
    try:
        g = Game(game_dir)
    except Exception as err:            # the ripper's own checks of the game files
        raise RenderError(f'game folder: {err}')
    album = album or ALBUM
    with tempfile.TemporaryDirectory() as tmp:
        for n in ORDER:
            tn = track_number(n)
            if tracks and tn not in tracks:
                continue
            if cancel and cancel():
                raise Cancelled()
            name = f'{tn:02d} {TITLES[n]}'
            log(name)
            mix, ls, le = render(g, n, log)
            tags = {'TITLE': TITLES[n], 'ALBUM': album, 'ARTIST': 'Sega', 'ALBUMARTIST': 'Sega',
                    'TRACKNUMBER': tn, 'TRACKTOTAL': len(ORDER), 'DATE': '2006', 'GENRE': 'Video Game',
                    'COPYRIGHT': 'Sega',
                    'COMMENT': f"Sega Rally 2006 (PS2). Bank song {n:02d}, played by the game's own sound driver "
                               f"in Highly Experimental."}
            if le:
                tags.update(LOOPSTART=ls, LOOPLENGTH=le - ls)
            write_flac(os.path.join(outdir, name + '.flac'), mix, tags, cover, tmp)
            if ext:
                plain = {k: v for k, v in tags.items() if not k.startswith('LOOP')}
                write_flac(os.path.join(outdir, 'extended', name + '.flac'), extended(mix, ls, le, tn), plain, cover, tmp)
    log(f'Done: {outdir}')


# ----------------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------------
def cli(argv):
    p = argparse.ArgumentParser(
        prog='sr2006_music_render.py',
        description='Render the sequenced music of Sega Rally 2006 (PS2) to FLAC. '
                    'Run without arguments to open the window.')
    p.add_argument('game', help='game folder (with DATA.FAI, DATA.FAB and the IOP folder)')
    p.add_argument('-o', '--output', required=True, help='output folder')
    p.add_argument('--tracks', help='only these track numbers, e.g. 1,8')
    p.add_argument('--extended', action='store_true', help='also write versions with two loops and a fade')
    p.add_argument('--album', default=ALBUM, help=f'album tag (default: {ALBUM})')
    p.add_argument('--cover', help='JPEG or PNG image to embed as the front cover')
    p.add_argument('--version', action='version', version=__version__)
    a = p.parse_args(argv)
    try:
        tracks = {int(x) for x in a.tracks.split(',')} if a.tracks else None
    except ValueError:
        p.error('--tracks takes track numbers, e.g. 1,8')
    try:
        run(a.game, a.output, tracks, a.extended, a.album, a.cover, log=lambda line: print(line, flush=True))
        return 0
    except (RenderError, OSError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 1


# ----------------------------------------------------------------------------
# Window
# ----------------------------------------------------------------------------
def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f'sr2006-music-render {__version__} - Sega Rally 2006 sequenced music to FLAC')
    root.geometry('760x600')
    root.minsize(600, 460)

    game_var, out_var = tk.StringVar(), tk.StringVar()
    album_var, cover_var = tk.StringVar(value=ALBUM), tk.StringVar()
    ext_var = tk.BooleanVar(value=False)
    state = {'busy': False, 'cancel': False}

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill='both', expand=True)
    frm.columnconfigure(1, weight=1)

    def browse_game():
        d = filedialog.askdirectory(title='Game folder (with DATA.FAI, DATA.FAB and IOP)')
        if d:
            game_var.set(d)
            if not out_var.get():
                out_var.set(os.path.join(d, 'sr2006_flac'))

    def browse_out():
        d = filedialog.askdirectory(title='Output folder')
        if d:
            out_var.set(d)

    def browse_cover():
        f = filedialog.askopenfilename(title='Cover image', filetypes=[('Images', '*.jpg *.jpeg *.png')])
        if f:
            cover_var.set(f)

    rows = [('Game folder', game_var, browse_game), ('Output folder', out_var, browse_out),
            ('Album', album_var, None), ('Cover (optional)', cover_var, browse_cover)]
    for r, (label, var, cmd) in enumerate(rows):
        pad = (0 if r == 0 else 6, 0)
        ttk.Label(frm, text=label).grid(row=r, column=0, sticky='w', pady=pad)
        ttk.Entry(frm, textvariable=var).grid(row=r, column=1, sticky='ew', padx=6, pady=pad)
        if cmd:
            ttk.Button(frm, text='Browse...', command=cmd).grid(row=r, column=2, pady=pad)

    box = ttk.LabelFrame(frm, text='Make', padding=8)
    box.grid(row=4, column=0, columnspan=3, sticky='ew', pady=10)
    ttk.Label(box, text='FLAC per track: the intro and one exact pass of the loop, with LOOPSTART / LOOPLENGTH tags').pack(anchor='w')
    ttk.Checkbutton(box, text='Also versions to listen to straight through (two loops and a fade, in extended\\)',
                    variable=ext_var).pack(anchor='w', pady=(4, 0))

    log_frame = ttk.Frame(frm)
    log_frame.grid(row=5, column=0, columnspan=3, sticky='nsew')
    frm.rowconfigure(5, weight=1)
    text = tk.Text(log_frame, height=12, wrap='none', state='disabled')
    sb = ttk.Scrollbar(log_frame, orient='vertical', command=text.yview)
    text.configure(yscrollcommand=sb.set)
    text.pack(side='left', fill='both', expand=True)
    sb.pack(side='right', fill='y')

    bar = ttk.Progressbar(frm, mode='indeterminate')
    bar.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(8, 0))
    btns = ttk.Frame(frm)
    btns.grid(row=7, column=0, columnspan=3, sticky='e', pady=(8, 0))
    b_open = ttk.Button(btns, text='Open output folder')
    b_stop = ttk.Button(btns, text='Stop')
    b_start = ttk.Button(btns, text='Start')
    for b in (b_open, b_stop, b_start):
        b.pack(side='left', padx=(6, 0))

    def write(line):
        text.configure(state='normal')
        text.insert('end', line + '\n')
        text.see('end')
        text.configure(state='disabled')

    def log(line):
        root.after(0, write, line)

    def set_busy(busy):
        state['busy'] = busy
        b_start.state(['disabled'] if busy else ['!disabled'])
        b_stop.state(['!disabled'] if busy else ['disabled'])
        if busy:
            bar.start(12)
        else:
            bar.stop()

    def start():
        if state['busy']:
            return
        game, out = game_var.get().strip(), out_var.get().strip()
        if not game or not out:
            messagebox.showwarning('Folders', 'Choose the game folder and an output folder first.')
            return
        state['cancel'] = False
        set_busy(True)
        text.configure(state='normal')
        text.delete('1.0', 'end')
        text.configure(state='disabled')

        def work():
            try:
                run(game, out, None, ext_var.get(), album_var.get().strip(), cover_var.get().strip() or None,
                    log, lambda: state['cancel'])
            except Cancelled:
                log('Stopped.')
            except (RenderError, OSError) as err:
                log(f'Error: {err}')
            root.after(0, set_busy, False)

        threading.Thread(target=work, daemon=True).start()

    def open_out():
        out = out_var.get().strip()
        if out and os.path.isdir(out):
            if sys.platform.startswith('win'):
                os.startfile(out)
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', out])
        else:
            messagebox.showinfo('Output folder', 'The output folder does not exist yet.')

    b_start.configure(command=start)
    b_stop.configure(command=lambda: state.update(cancel=True))
    b_open.configure(command=open_out)
    set_busy(False)
    write('Choose the game folder (a copy of the disc: DATA.FAI, DATA.FAB, IOP) and press Start.')
    write('Stop takes effect after the track that is being rendered.')
    root.mainloop()
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        try:
            return gui()
        except ImportError:
            print('tkinter is not available; use the command line (see --help).', file=sys.stderr)
            return 1
    return cli(argv)


if __name__ == '__main__':
    sys.exit(main())
