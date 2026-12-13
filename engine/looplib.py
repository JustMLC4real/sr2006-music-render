"""Build an exactly periodic stream of SPU2 register writes from the stream the
driver produced, and find the point from which the rendered audio repeats bit
for bit.

The idea. The driver plays the same notes on the same 5 ms ticks in every
pass, but it does not use the same voices and it does not always hit the same
48 kHz sample, so its output never repeats exactly. Here one pass of its
writes - a window of exactly N ticks of the stream - is given to the SPU2
again and again. The voices are renumbered at each repeat so that every voice
that still sounds keeps the note it has; voices are equal, so this changes
nothing in the sound.
"""
import bisect

import numpy as np

from tracelib import (FRAME, K_SWITCH, K_VOICE, LEVEL_SWITCHES, TICK, switch_reg, voice_reg)

NEVER = -(10 ** 9)


# ----------------------------------------------------------------------------
# What every voice holds at the start of a tick
# ----------------------------------------------------------------------------
def scan_states(s, setup_at, wanted):
    """-> {tick: (roles, masks)} for every tick in wanted: the state before the
    first write of that tick. roles[core * 24 + voice] = (base, pitch) with
    base = (sample, ADSR1, ADSR2, VOLL, VOLR, ticks since set-up, ticks since
    key-off or -1, switch bits). masks[core][switch] = 24-bit value."""
    wanted = sorted(set(wanted))
    out = {}
    regs = [dict(VOLL=0, VOLR=0, PITCH=0, ADSR1=0, ADSR2=0, SSAH=0, SSAL=0) for _ in range(48)]
    setup = [NEVER] * 48
    koff = [NEVER] * 48
    masks = [{nm: 0 for nm in LEVEL_SWITCHES} for _ in range(2)]

    def snap(tick):
        roles = []
        for vi in range(48):
            r = regs[vi]
            core, v = divmod(vi, 24)
            bits = tuple(masks[core][nm] >> v & 1 for nm in LEVEL_SWITCHES)
            base = ((r['SSAH'] << 16) | r['SSAL'], r['ADSR1'], r['ADSR2'], r['VOLL'], r['VOLR'],
                    tick - setup[vi] if setup[vi] != NEVER else None,
                    tick - koff[vi] if koff[vi] != NEVER else -1, bits)
            roles.append((base, r['PITCH']))
        out[tick] = (roles, [dict(m) for m in masks])

    j = 0
    name = s.name
    for i in range(len(s)):
        t = int(s.tick[i])
        while j < len(wanted) and wanted[j] <= t:
            snap(wanted[j])
            j += 1
        if j == len(wanted):
            break
        kind = s.kind[i]
        core = int(s.core[i])
        if kind == K_VOICE:
            vi = core * 24 + int(s.idx[i])
            if name[i] in regs[vi]:
                regs[vi][name[i]] = int(s.val[i])
            if i in setup_at:
                setup[vi] = t
                koff[vi] = NEVER
        elif kind == K_SWITCH:
            half, val = int(s.idx[i]), int(s.val[i])
            if name[i] == 'KON':
                for b in range(16):
                    if val >> b & 1 and half * 16 + b < 24:
                        koff[core * 24 + half * 16 + b] = NEVER
            elif name[i] == 'KOFF':
                for b in range(16):
                    if val >> b & 1 and half * 16 + b < 24:
                        vi = core * 24 + half * 16 + b
                        if koff[vi] == NEVER:
                            koff[vi] = t
            else:
                m = masks[core][name[i]]
                masks[core][name[i]] = (m & ~0xffff) | val if half == 0 else (m & 0xffff) | ((val & 0xff) << 16)
    while j < len(wanted):
        snap(wanted[j])
        j += 1
    return out


def voice_events(s, setup_at):
    """-> per voice (core * 24 + n) the sorted write indices that touch it,
    and for each whether it starts a set-up."""
    idx = [[] for _ in range(48)]
    is_setup = [[] for _ in range(48)]
    name = s.name
    for i in range(len(s)):
        kind = s.kind[i]
        if kind == K_VOICE:
            vi = int(s.core[i]) * 24 + int(s.idx[i])
            idx[vi].append(i)
            is_setup[vi].append(i in setup_at)
        elif kind == K_SWITCH and name[i] in ('KON', 'KOFF'):
            core, half, val = int(s.core[i]), int(s.idx[i]), int(s.val[i])
            for b in range(16):
                if val >> b & 1 and half * 16 + b < 24:
                    vi = core * 24 + half * 16 + b
                    idx[vi].append(i)
                    is_setup[vi].append(False)
    return idx, is_setup


# ----------------------------------------------------------------------------
# Matching the voices at the two ends of the window
# ----------------------------------------------------------------------------
def match_voices(start, end, live_s, live_e, open_s, reuse_rank, aligned):
    """start, end: 24 (base, pitch) roles of one core at the window start and
    one period later. -> (sigma, matched, problems) where sigma[v] is the
    voice at the end that holds what voice v held at the start."""
    sigma = [None] * 24
    free_e = set(range(24))

    def take(keyf):
        table = {}
        for w in sorted(free_e):
            table.setdefault(keyf(end[w]), []).append(w)
        for v in range(24):
            if sigma[v] is None:
                lst = table.get(keyf(start[v]))
                if lst:
                    w = lst.pop(0)
                    sigma[v] = w
                    free_e.discard(w)

    take(lambda r: r)                    # same note, same pitch register
    take(lambda r: r[0])                 # same note (pitch may hold a random detune)
    if not aligned:
        # the same note may sit one tick earlier or later in the other pass
        for v in range(24):
            if sigma[v] is not None:
                continue
            b = start[v][0]
            for w in sorted(free_e):
                e = end[w][0]
                if (b[:5] == e[:5] and b[7] == e[7] and b[5] is not None and e[5] is not None
                        and abs(b[5] - e[5]) <= 1 and (b[6] < 0) == (e[6] < 0)
                        and (b[6] < 0 or abs(b[6] - e[6]) <= 1)):
                    sigma[v] = w
                    free_e.discard(w)
                    break
    matched = [x is not None for x in sigma]
    problems = []
    for v in range(24):
        if not matched[v] and live_s[v]:
            problems.append(('sounding at start, no partner', v))
        if not matched[v] and open_s[v]:
            problems.append(('gets writes before its next note, no partner', v))
    for w in free_e:
        if live_e[w]:
            problems.append(('sounding at end, no partner', w))
    # voices that hold nothing audible are interchangeable: the one the driver
    # re-uses first gets the one that has been silent longest
    left_s = sorted((v for v in range(24) if not matched[v]), key=lambda v: reuse_rank[v])
    left_e = sorted(free_e, key=lambda w: (live_e[w], -(end[w][0][5] if end[w][0][5] is not None else 10 ** 9)))
    for v, w in zip(left_s, left_e):
        sigma[v] = w
    return sigma, matched, problems


class Junction:
    pass


def find_junction(s, setup_at, first_tick, n_ticks, probe, aligned, search_ticks=None):
    """Find the first tick >= first_tick + 1 at which the window of n_ticks can
    be closed on itself. probe(tick) -> envelope levels of the 48 voices at the
    start of that tick. -> Junction or None, plus a list of what was tried."""
    used_ticks = set(int(t) for t in np.unique(s.tick))
    ev_idx, ev_setup = voice_events(s, setup_at)
    cand = list(range(first_tick + 1, first_tick + 1 + (search_ticks or n_ticks)))
    if not aligned:
        cand = [t for t in cand if t not in used_ticks and (t - 1) not in used_ticks]
    states = scan_states(s, setup_at, cand + [t + n_ticks for t in cand])
    tried = 0
    best = None
    for t in cand:
        tried += 1
        i0 = int(np.searchsorted(s.tick, t, side='left'))
        rs, ms = states[t]
        re_, me = states[t + n_ticks]
        env_s, env_e = probe(t), probe(t + n_ticks)
        sig, mat, problems = [], [], []
        for core in range(2):
            open_s = []
            rank = []
            for v in range(24):
                vi = core * 24 + v
                k = bisect.bisect_left(ev_idx[vi], i0)
                open_s.append(k < len(ev_idx[vi]) and not ev_setup[vi][k])
                rank.append(ev_idx[vi][k] if k < len(ev_idx[vi]) else 10 ** 12)
            sg, mt, pr = match_voices(rs[core * 24:core * 24 + 24], re_[core * 24:core * 24 + 24],
                                      [e > 0 for e in env_s[core * 24:core * 24 + 24]],
                                      [e > 0 for e in env_e[core * 24:core * 24 + 24]], open_s, rank, aligned)
            sig.append(sg)
            mat.append(mt)
            problems += [(core,) + p for p in pr]
        if best is None or len(problems) < len(best.problems):
            j = Junction()
            j.tick, j.n_ticks, j.sigma, j.matched, j.problems = t, n_ticks, sig, mat, problems
            j.masks_start, j.masks_end = ms, me
            j.i0 = i0
            j.i1 = int(np.searchsorted(s.tick, t + n_ticks, side='left'))
            j.live_start = int(sum(e > 0 for e in env_s))
            j.tried = tried
            best = j
        if not problems:
            break
    return best


# ----------------------------------------------------------------------------
# The periodic stream
# ----------------------------------------------------------------------------
def base_stream(s, upto_index, vol_channel):
    """The driver's own writes from its first tick up to (not including) write
    upto_index. -> (cyc, reg, val, ch) arrays; ch is the channel for volume
    writes of labelled notes, -1 for other volume writes, -2 otherwise."""
    a = int(np.searchsorted(s.tick, 0, side='left'))
    return (s.cyc[a:upto_index].copy(), s.reg[a:upto_index].copy(), s.val[a:upto_index].copy(),
            vol_channel[a:upto_index].copy())


def periodic_stream(s, j, setup_at, vol_channel, repeats):
    """The window [j.i0, j.i1) repeated `repeats` times after itself, with the
    voices renumbered at every repeat. -> (cyc, reg, val, ch)."""
    period = j.n_ticks * TICK
    oc, orr, ov, och = [], [], [], []
    name = s.name
    perm = [list(range(24)), list(range(24))]                    # window numbering -> actual voice
    actual = [dict(m) for m in j.masks_end]                      # what the SPU2 holds now
    for k in range(1, repeats + 1):
        perm = [[perm[c][j.sigma[c][v]] for v in range(24)] for c in range(2)]
        valid = [[False] * 24, [False] * 24]
        for c in range(2):
            for v in range(24):
                if j.matched[c][v]:
                    valid[c][perm[c][v]] = True
        stock = [dict(m) for m in j.masks_start]
        shift = k * period
        for i in range(j.i0, j.i1):
            t = int(s.cyc[i]) + shift
            kind = s.kind[i]
            c = int(s.core[i])
            val = int(s.val[i])
            if kind == K_VOICE:
                x = perm[c][int(s.idx[i])]
                if i in setup_at:
                    valid[c][x] = True
                oc.append(t)
                orr.append(voice_reg(c, x, name[i]))
                ov.append(val)
                och.append(int(vol_channel[i]))
            elif kind == K_SWITCH:
                half = int(s.idx[i])
                nm = name[i]
                if nm in ('KON', 'KOFF'):
                    lo = hi = 0
                    for b in range(16):
                        if val >> b & 1 and half * 16 + b < 24:
                            x = perm[c][half * 16 + b]
                            if x < 16:
                                lo |= 1 << x
                            else:
                                hi |= 1 << (x - 16)
                    # always at least one write at this moment, as the driver had
                    for h, bits in ((0, lo), (1, hi)):
                        if bits or (h == half and not (lo if half else hi)):
                            oc.append(t)
                            orr.append(switch_reg(c, nm, h))
                            ov.append(bits)
                            och.append(-2)
                else:
                    m = stock[c][nm]
                    stock[c][nm] = m = (m & ~0xffff) | val if half == 0 else (m & 0xffff) | ((val & 0xff) << 16)
                    new = actual[c][nm]
                    for v in range(24):
                        x = perm[c][v]
                        if valid[c][x]:
                            new = (new & ~(1 << x)) | ((m >> v & 1) << x)
                    old = actual[c][nm]
                    # the half the driver wrote, always; the other half if a bit moved into it
                    if half == 0 or (new ^ old) & 0xffff:
                        oc.append(t)
                        orr.append(switch_reg(c, nm, 0))
                        ov.append(new & 0xffff)
                        och.append(-2)
                    if half == 1 or (new ^ old) >> 16:
                        oc.append(t)
                        orr.append(switch_reg(c, nm, 1))
                        ov.append(new >> 16)
                        och.append(-2)
                    actual[c][nm] = new
            else:
                oc.append(t)
                orr.append(int(s.reg[i]))
                ov.append(val)
                och.append(-2)
    return (np.array(oc, dtype=np.int64), np.array(orr, dtype=np.int64), np.array(ov, dtype=np.int64),
            np.array(och, dtype=np.int64))


def read_moments(s, j, repeats):
    """Cycles at which the driver read a register: its own from the first tick
    to the end of the window, then those of the window again per repeat."""
    r = s.read_cyc
    base = r[(r >= s.tick0) & (r < s.tick_cycle(j.tick + j.n_ticks))] if j is not None else r[r >= s.tick0]
    if j is None:
        return base
    win = r[(r >= s.tick_cycle(j.tick)) & (r < s.tick_cycle(j.tick + j.n_ticks))]
    period = j.n_ticks * TICK
    return np.concatenate([base] + [win + k * period for k in range(1, repeats + 1)])


def to_replay(cyc, reg, val, reads=None):
    """16-bit register writes -> rows (cycle, bus address, data, mask) for
    he_render --replay, in time order. reads: cycles of register reads; each
    becomes a row with mask 0, which writes nothing but makes the emulator
    render up to that moment, exactly as the read did."""
    hi = (reg & 2) != 0
    out = np.empty((len(cyc), 4), dtype=np.int64)
    out[:, 0] = cyc
    out[:, 1] = 0x1F900000 | (reg & 0x7fc)
    out[:, 2] = np.where(hi, val << 16, val)
    out[:, 3] = np.where(hi, 0xFFFF0000, 0x0000FFFF)
    if reads is not None and len(reads):
        mark = np.zeros((len(reads), 4), dtype=np.int64)
        mark[:, 0] = reads
        mark[:, 1] = 0x1F900000
        out = np.concatenate([out, mark])
        out = out[np.argsort(out[:, 0], kind='stable')]
    return out


def periodic_from(pcm, start, period, end):
    """Smallest frame f0 >= start with pcm[f] == pcm[f + period] for every f in
    [f0, end - period)."""
    a = pcm[start:end - period]
    b = pcm[start + period:end]
    ne = np.nonzero(np.any(a != b, axis=1))[0]
    return start if len(ne) == 0 else start + int(ne[-1]) + 1
