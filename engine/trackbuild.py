"""Everything needed to turn one song into exact audio for the web player:
the driver's write stream, the notes and their channels, the window that
repeats, and the renders."""
import numpy as np

from looplib import (base_stream, find_junction, periodic_from, periodic_stream, read_moments, to_replay)
from seqmodel import Song, mute_channels
from tracelib import (FRAME, K_VOICE, TICK, TICK_FRAMES, Stream, label_notes, segment_notes, vol_owner_channel)

TICK0 = 1924676          # CPU cycle of the driver's first tick; the same for every song (checked per run)
MARGIN_TICKS = 400


class Track:
    def __init__(self, game, n, log=print):
        self.g = game
        self.n = n
        self.log = log
        self.song = Song(game.bank, n)
        s = self.song
        self.looping = s.looping
        if s.looping:
            self.aligned = s.loop % 5 == 0
            self.N = s.loop // 5 if self.aligned else round(s.loop / 5)
            self.T1 = s.pass_start_tick(1)
            self.last_tick = self.T1 + 2 * self.N + 2
        else:
            self.aligned = True
            self.N = 0
            self.T1 = None
            self.last_tick = -(-s.intro // 5) + 1600           # the jingle and 8 s after it
        self.frames = (TICK0 + (self.last_tick + MARGIN_TICKS) * TICK) // FRAME

    # -- the driver's own run ---------------------------------------------
    def run_driver(self):
        """Normal emulation: audio, the write stream, the notes."""
        self.stock, tr = self.g.render(self.n, self.frames, trace=True)
        self.s = Stream(tr)
        if self.s.tick0 != TICK0:
            raise RuntimeError(f'first tick at cycle {self.s.tick0}, expected {TICK0}')
        if not self.s.frame0:
            raise RuntimeError('the trace does not say how long the BIOS boot took')
        self.notes, self.owner = segment_notes(self.s)
        self.setup_at = {nt.setup for nt in self.notes}
        self.vol_ch = np.full(len(self.s), -2, dtype=np.int64)
        is_vol = (self.s.kind == K_VOICE) & np.array([nm in ('VOLL', 'VOLR') for nm in self.s.name])
        self.vol_ch[is_vol] = -1

    def run_probes(self):
        """A second run that also reads the envelope of every voice at each
        tick of the two passes (kept apart: reading makes the emulator render
        in other portions, which can change a sample by a few steps)."""
        self.g.render(self.n, self.frames, probe=(TICK0 + self.T1 * TICK, TICK, 2 * self.N + 3))
        self.env = {int((row[0] - TICK0) // TICK): row[1:] for row in self.g.probes}

    def label_channels(self):
        """Find the channel of every note with one run per channel in which
        all other channels have volume 0."""
        solos = {}
        for c in self.song.channels():
            _, ts = self.g.render(self.n, self.frames, bank_bytes=mute_channels(self.g.bank_bytes, self.song, c), trace=True)
            solos[c] = Stream(ts)
        self.label_report = label_notes(self.s, self.notes, solos)
        voc = vol_owner_channel(self.s, self.notes, self.owner)
        self.vol_ch[voc >= 0] = voc[voc >= 0]
        self._script = None
        # channels that really sound, in order
        self.channels = sorted({nt.channel for nt in self.notes if nt.channel is not None})
        return self.label_report

    # -- the loop -----------------------------------------------------------
    def find_window(self):
        self.j = find_junction(self.s, self.setup_at, self.T1, self.N, lambda t: self.env[t], self.aligned)
        return self.j

    def script(self, repeats, keep=None):
        """Rows for he_render --replay: the driver's writes from its first
        tick to the end of the window, then the window `repeats` times more.
        keep: a channel; the volume writes of every other channel's notes
        become 0."""
        s = self.s
        cache = getattr(self, '_script', None)
        if cache is None or cache[0] != repeats:
            if self.looping:
                bc, br, bv, bch = base_stream(s, self.j.i1, self.vol_ch)
                pc, pr, pv, pch = periodic_stream(s, self.j, self.setup_at, self.vol_ch, repeats)
                cyc, reg, val, ch = (np.concatenate([bc, pc]), np.concatenate([br, pr]),
                                     np.concatenate([bv, pv]), np.concatenate([bch, pch]))
                reads = read_moments(s, self.j, repeats)
            else:
                cyc, reg, val, ch = base_stream(s, len(s), self.vol_ch)
                reads = read_moments(s, None, 0)
            if np.any(np.diff(cyc) < 0):
                raise RuntimeError('script is not in time order')
            self._script = cache = (repeats, cyc, reg, val, ch, reads)
        _, cyc, reg, val, ch, reads = cache
        if keep is not None:
            val = np.where((ch >= 0) & (ch != keep), 0, val)
        return to_replay(cyc, reg, val, reads)

    def render_script(self, rows, frames):
        pcm, _ = self.g.render(self.n, frames, replay=(TICK0, rows))
        return pcm

    def frame(self, tick):
        """Output frame in which driver tick `tick` falls."""
        return self.s.tick_frame(tick)

    def render_loop(self, repeats=4, keep=None):
        """-> audio of the periodic stream up to the end of the last repeat."""
        end = self.frame(self.j.tick + self.N * (repeats + 1))
        return self.render_script(self.script(repeats, keep), end + TICK_FRAMES)

    def window_content(self):
        """Does the window hold the notes of exactly one pass? Compares it with
        the pass the driver itself played next (ticks of pass 2).
        -> (notes in the window, notes in pass 2, notes that are in one but not
        in the other; the pitch register is left out because the driver gives
        some instruments a random detune)."""
        from collections import Counter
        t2, t3 = self.song.pass_start_tick(2), self.song.pass_start_tick(3)

        def bag(a, b):
            return Counter((nt.ssa, nt.voll, nt.volr, nt.adsr1, nt.adsr2) for nt in self.notes if a <= nt.tick < b)
        win, real = bag(self.j.tick, self.j.tick + self.N), bag(t2, t3)
        return sum(win.values()), sum(real.values()), sum(((win - real) + (real - win)).values())

    def junction_region(self, pcm, settle_frames):
        """Right after the junction the replay cannot be compared bit for bit
        with an earlier pass (other notes are still ringing). Compare it with
        what the driver itself went on to play there.
        -> (share of identical frames, largest difference, rms of the
        difference, rms of the driver's audio)."""
        fj = self.frame(self.j.tick + self.N)
        k = min(settle_frames, len(self.stock) - fj)
        if k <= 0:
            return None
        a = pcm[fj:fj + k].astype(np.int64)
        b = self.stock[fj:fj + k].astype(np.int64)
        d = np.abs(a - b)
        return (float(np.mean(d.max(axis=1) == 0)), int(d.max()),
                float(np.sqrt((d.astype(np.float64) ** 2).mean())), float(np.sqrt((b.astype(np.float64) ** 2).mean())))

    def analyse_loop(self, pcm, repeats):
        """-> dict: is the replay equal to the driver's run, from where does it
        repeat exactly, how many periods were checked."""
        j = self.j
        P = self.N * TICK_FRAMES
        fa, fj = self.frame(j.tick), self.frame(j.tick + self.N)
        fend = self.frame(j.tick + self.N * (repeats + 1))
        m = min(len(self.stock), fj)
        f0 = periodic_from(pcm, fa, P, fend)
        return dict(equal_to_driver=bool(np.array_equal(pcm[:m], self.stock[:m])), compared_frames=m,
                    window_start=fa, junction=fj, period=P, periodic_from=f0,
                    periods_checked=(fend - f0) / P - 1)
