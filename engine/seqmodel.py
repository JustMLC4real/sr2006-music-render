"""The song as the sequence data describes it, and the driver's timing model.

The driver's timer ticks every 5 ms. Each tick the sequencer plays every event
that is due and then advances its time by 5 ms; the time counter runs on across
the end of a sequence, so a loop never drifts. An event at sequence time T ms
(counted from the start of the song, the 250 ms pre-roll included) is therefore
played on tick ceil(T / 5), where tick 0 is the first timer tick after the song
request. experiments/exp13.py compares this with what the driver really did.
"""
import sr2006lab  # noqa: F401  (puts the sr2006-music-rip repository on the path)
from sr2006rip.bank import DATA_BYTES, parse_seq, song_timeline, u16

PREROLL_MS = 250


def tick_of(T):
    """Tick on which an event at sequence time T ms is played."""
    return -(-T // 5)


class Song:
    def __init__(self, bank, n):
        self.bank = bank
        self.n = n
        self.song = bank.songs[n]
        self.intro, self.loop, _ = song_timeline(bank, self.song)
        self.parsed = [parse_seq(bank.d, p) for p in self.song['seqs']]
        self.looping = self.loop is not None
        # sequence time at which the music proper starts (after the pre-roll)
        self.t0 = PREROLL_MS if self.looping else 0
        self.loop_seq = self.song['loop_seq']

    @property
    def first_tick(self):
        """Tick that plays the first moment of the music."""
        return tick_of(self.t0)

    def pass_start_tick(self, p):
        """Tick that plays the first moment of loop pass p (1 = first)."""
        return tick_of(self.t0 + self.intro + (p - 1) * self.loop)

    def events(self, until_ms):
        """All events in playing order up to sequence time until_ms:
        yields (T ms, status, data)."""
        t0 = 0
        i = 0
        while True:
            ev, ln = self.parsed[i]
            for t, st, dt in ev:
                if t0 + t > until_ms:
                    return
                yield t0 + t, st, dt
            t0 += ln
            i += 1
            if i == len(self.parsed):
                if self.loop_seq is None:
                    return
                i = self.loop_seq
            if t0 > until_ms:
                return

    def note_on_ticks(self, until_ms):
        """-> {tick: number of note-ons (velocity > 0)}"""
        out = {}
        for T, st, dt in self.events(until_ms):
            if st & 0xf0 == 0x90 and dt[1] > 0:
                k = tick_of(T)
                out[k] = out.get(k, 0) + 1
        return out

    def channels(self):
        """Channels that play notes, in order."""
        used = set()
        for ev, _ in self.parsed:
            for _, st, dt in ev:
                if st & 0xf0 == 0x90 and dt[1] > 0:
                    used.add(st & 0x0f)
        return sorted(used)

    def program_entries(self):
        """-> [(offset of the 16-byte program entry, channel, tone)]"""
        d = self.bank.d
        P = self.bank.prog_tbl
        p = P + u16(d, P + 2 + 2 * self.song['program'])
        return [(p + 8 + 16 * k, d[p + 8 + 16 * k + 1], d[p + 8 + 16 * k + 3]) for k in range(d[p] + 1)]


def event_offsets(d, p):
    """Walk a sequence like bank.parse_seq; yield (status, [offsets of its data
    bytes]) for every channel event."""
    st = None
    while True:
        b = d[p]
        if b >= 0x80:
            st = b
            p += 1
        if st == 0xff:
            typ, ln = d[p], d[p + 1]
            p += 2 + ln
            if typ == 0x2f:
                return
            continue
        nb = DATA_BYTES[st & 0xf0]
        yield st, list(range(p, p + nb))
        last = d[p + nb - 1]
        p += nb
        if not last & 0x80:
            while d[p] & 0x80:
                p += 1
            p += 1


def mute_channels(bank_bytes, song, keep):
    """Copy of the bank in which every channel of this song except `keep` has
    volume 0: the channel volume in the program table and every volume
    controller (CC7) in the sequences. Notes, timing and voice use stay as they
    are; only the volumes the driver computes become 0."""
    d = bytearray(bank_bytes)
    for q, ch, _tone in song.program_entries():
        if ch != keep:
            d[q + 6] = 0
    seen = set()
    for sp in song.song['seqs']:
        if sp in seen:
            continue
        seen.add(sp)
        for st, offs in event_offsets(bank_bytes, sp):
            if st & 0xf0 == 0xb0 and (st & 0x0f) != keep and bank_bytes[offs[0]] == 7:
                d[offs[1]] &= 0x80          # value 0, keep the "no delta follows" flag
    return bytes(d)
