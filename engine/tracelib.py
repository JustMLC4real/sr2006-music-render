"""Read a register trace as a stream of 16-bit SPU2 register writes on the
driver's tick grid, split it into notes, and label the notes with their
sequence channel."""
from collections import Counter, defaultdict

import numpy as np

MS = 36864                      # CPU cycles per millisecond
TICK = 5 * MS                   # the driver's timer period
FRAME = 768                     # CPU cycles per 48 kHz sample frame
TICK_FRAMES = 240

VOICE_REGS = ['VOLL', 'VOLR', 'PITCH', 'ADSR1', 'ADSR2', 'ENVX', 'VOLXL', 'VOLXR']
ADDR_REGS = ['SSAH', 'SSAL', 'LSAXH', 'LSAXL', 'NAXH', 'NAXL']
SWITCHES = {0x180: ('PMON', 0), 0x182: ('PMON', 1), 0x184: ('NON', 0), 0x186: ('NON', 1),
            0x188: ('VMIXL', 0), 0x18a: ('VMIXL', 1), 0x18c: ('VMIXEL', 0), 0x18e: ('VMIXEL', 1),
            0x190: ('VMIXR', 0), 0x192: ('VMIXR', 1), 0x194: ('VMIXER', 0), 0x196: ('VMIXER', 1),
            0x1a0: ('KON', 0), 0x1a2: ('KON', 1), 0x1a4: ('KOFF', 0), 0x1a6: ('KOFF', 1)}
SWITCH_ADDR = {v: k for k, v in SWITCHES.items()}
LEVEL_SWITCHES = ('PMON', 'NON', 'VMIXL', 'VMIXEL', 'VMIXR', 'VMIXER')
SETUP = ('VOLL', 'VOLR', 'ADSR1', 'ADSR2', 'SSAH', 'SSAL', 'PITCH')      # the driver's note set-up, in this order

K_VOICE, K_SWITCH, K_OTHER = 0, 1, 2


def decode(reg):
    """-> (kind, core, name, voice or half)"""
    core = 0
    b = reg
    if 0x400 <= reg < 0x760:
        core, b = 1, reg - 0x400
    elif reg >= 0x760:
        return K_OTHER, (1 if reg >= 0x788 else 0), f'reg{reg:03X}', 0
    if b < 0x180:
        return K_VOICE, core, VOICE_REGS[(b & 0xf) >> 1], b >> 4
    if 0x1c0 <= b < 0x2e0:
        v, r = divmod(b - 0x1c0, 12)
        return K_VOICE, core, ADDR_REGS[r >> 1], v
    if b in SWITCHES:
        name, half = SWITCHES[b]
        return K_SWITCH, core, name, half
    return K_OTHER, core, f'reg{b:03X}', 0


def voice_reg(core, voice, name):
    base = 0x400 if core else 0
    if name in VOICE_REGS:
        return base + voice * 16 + VOICE_REGS.index(name) * 2
    return base + 0x1c0 + voice * 12 + ADDR_REGS.index(name) * 2


def switch_reg(core, name, half):
    return (0x400 if core else 0) + SWITCH_ADDR[(name, half)]


class Stream:
    """All 16-bit register writes of a trace: arrays cyc, reg, val; per write
    the decoded kind/core/name/index; and the tick grid."""

    def __init__(self, trace):
        hw = trace.halfwords()
        self.cyc = hw[:, 0].copy()
        self.reg = hw[:, 1].copy()
        self.val = hw[:, 2].copy()
        t4 = trace.i[trace.i[:, 1] & 0x8000 != 0][:, 0]
        self.tick0 = int(t4[0])
        # output frame of a cycle = cycle // 768 - frame0 (the BIOS boot is not in the output)
        self.frame0 = trace.preboot // FRAME
        # the log may stamp an interrupt a cycle late when the CPU is busy
        dev = (t4 - self.tick0) - np.round((t4 - self.tick0) / TICK).astype(np.int64) * TICK
        if dev.min() < 0 or dev.max() > 2:
            raise RuntimeError(f'timer ticks are not on a {TICK}-cycle grid')
        dec = [decode(int(r)) for r in self.reg]
        self.kind = np.array([d[0] for d in dec], dtype=np.int8)
        self.core = np.array([d[1] for d in dec], dtype=np.int8)
        self.name = [d[2] for d in dec]
        self.idx = np.array([d[3] for d in dec], dtype=np.int16)
        self.tick = (self.cyc - self.tick0) // TICK         # negative before the first tick
        # moments at which the driver read an SPU2 register: nothing changes
        # there, but the emulator renders its pending samples up to each one
        self.read_cyc = np.unique(trace.r[:, 0]) if len(trace.r) else np.zeros(0, dtype=np.int64)

    def __len__(self):
        return len(self.cyc)

    def tick_cycle(self, k):
        return self.tick0 + k * TICK

    def tick_frame(self, k):
        """Output frame in which tick k falls."""
        return self.tick_cycle(k) // FRAME - self.frame0

    def frame_of(self, cycle):
        return cycle // FRAME - self.frame0


class Note:
    __slots__ = ('core', 'voice', 'setup', 'kon', 'vol_writes', 'other_writes', 'koff', 'tick',
                 'ssa', 'pitch', 'voll', 'volr', 'adsr1', 'adsr2', 'channel', 'end')

    def key(self):
        return (self.tick, self.ssa, self.pitch, self.adsr1, self.adsr2, self.voll, self.volr)


def segment_notes(s, from_tick=0):
    """Split the stream into notes. A note starts with the driver's set-up of
    a voice (VOLL VOLR ADSR1 ADSR2 SSAH SSAL PITCH in a row) and owns every
    later write to that voice up to the next set-up of the same voice.
    -> (notes, owner) where owner[i] is the index of the note that write i
    belongs to (-1: none; switch and other registers always -1)."""
    n = len(s)
    owner = np.full(n, -1, dtype=np.int64)
    notes = []
    cur = {}                       # (core, voice) -> note index
    i = 0
    name = s.name
    while i < n:
        if s.kind[i] == K_VOICE and s.tick[i] >= from_tick:
            cv = (int(s.core[i]), int(s.idx[i]))
            if name[i] == 'VOLL' and i + 7 <= n and all(
                    s.kind[i + j] == K_VOICE and name[i + j] == SETUP[j] and
                    (int(s.core[i + j]), int(s.idx[i + j])) == cv for j in range(7)):
                nt = Note()
                nt.core, nt.voice = cv
                nt.setup = i
                nt.kon = None
                nt.koff = None
                nt.end = n
                nt.tick = int(s.tick[i])
                v = [int(x) for x in s.val[i:i + 7]]
                nt.voll, nt.volr, nt.adsr1, nt.adsr2 = v[0], v[1], v[2], v[3]
                nt.ssa = (v[4] << 16) | v[5]
                nt.pitch = v[6]
                nt.vol_writes = [i, i + 1]
                nt.other_writes = list(range(i + 2, i + 7))
                nt.channel = None
                if cv in cur:
                    notes[cur[cv]].end = i
                cur[cv] = len(notes)
                owner[i:i + 7] = len(notes)
                notes.append(nt)
                i += 7
                continue
            if cv in cur:
                owner[i] = cur[cv]
                (notes[cur[cv]].vol_writes if name[i] in ('VOLL', 'VOLR') else notes[cur[cv]].other_writes).append(i)
        elif s.kind[i] == K_SWITCH and name[i] in ('KON', 'KOFF') and s.tick[i] >= from_tick:
            core, half, bits = int(s.core[i]), int(s.idx[i]), int(s.val[i])
            for b in range(16):
                if bits >> b & 1:
                    cv = (core, half * 16 + b)
                    if cv in cur:
                        nt = notes[cur[cv]]
                        if name[i] == 'KON':
                            if nt.kon is None:
                                nt.kon = i
                        elif nt.koff is None and nt.kon is not None:
                            nt.koff = i
        i += 1
    return notes, owner


def label_notes(full, notes, solo_streams):
    """Give every note of the full run its channel. solo_streams: {channel:
    Stream of the run in which all other channels have volume 0}. A note of the
    full run belongs to the channel in whose solo run a note with the same
    tick, sample, pitch, envelope and volumes sounds.
    -> report dict; sets note.channel."""
    def audible(st, nt):
        return bool(nt.voll or nt.volr or any(st.val[w] for w in nt.vol_writes))

    report = dict(notes=len(notes), audible=sum(audible(full, nt) for nt in notes), per_channel={},
                  unmatched_solo={}, conflicts=0, by_position=[], by_key=[])
    buckets = None
    for ch, st in solo_streams.items():
        got = miss = 0
        if len(st) == len(full) and np.array_equal(st.reg, full.reg):
            # the driver wrote the same registers in the same order: note i of
            # the solo run is note i of the full run
            report['by_position'].append(ch)
            for nt in notes:
                if any(st.val[w] for w in nt.vol_writes):
                    if nt.channel is not None and nt.channel != ch:
                        report['conflicts'] += 1
                    nt.channel = ch
                    got += 1
        else:
            # other voices were used: find the same note by what it plays
            report['by_key'].append(ch)
            if buckets is None:
                buckets = defaultdict(list)
                for i, nt in enumerate(notes):
                    if audible(full, nt):
                        buckets[nt.key()].append(i)
            sn, _ = segment_notes(st)
            for nt in sn:
                if not audible(st, nt):
                    continue
                lst = buckets.get(nt.key())
                if lst:
                    j = lst.pop(0)
                    if notes[j].channel is not None and notes[j].channel != ch:
                        report['conflicts'] += 1
                    notes[j].channel = ch
                    got += 1
                else:
                    miss += 1
        report['per_channel'][ch] = got
        if miss:
            report['unmatched_solo'][ch] = miss
    report['unlabelled'] = sum(1 for nt in notes if nt.channel is None and audible(full, nt))
    return report


def vol_owner_channel(full, notes, owner):
    """-> array: for every write, the channel of the note it belongs to if it
    is a VOLL/VOLR write (-1: not a volume write of a labelled note)."""
    out = np.full(len(full), -1, dtype=np.int64)
    for nt in notes:
        if nt.channel is not None:
            out[nt.vol_writes] = nt.channel
    return out
