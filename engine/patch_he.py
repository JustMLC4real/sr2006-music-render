"""Make instrumented copies of Highly Experimental core files.

The emulation itself is not changed. The copies only add:
  * iop.c       a trace of every SPU2 register write and every IOP interrupt,
                each with the exact CPU cycle (48 kHz frame = cycle // 768);
                and a replay mode: from a given cycle on the CPU stands still
                and the SPU2 gets its register writes from a list instead;
  * ioptimer.c  a switch (he_no_vblank) to leave out the 60 Hz video interrupt
                (only used for experiments);
  * spucore.c   one operation with undefined behaviour pinned down (see below).

Usage: python patch_he.py <Core dir> <output dir>
"""
import os
import sys

core, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)


def patch(name, edits):
    with open(os.path.join(core, name), 'r', newline='') as f:
        src = f.read()
    for old, new in edits:
        if src.count(old) != 1:
            raise SystemExit(f'{name}: expected exactly one match for {old!r}, found {src.count(old)}')
        src = src.replace(old, new)
    with open(os.path.join(out, name), 'w', newline='') as f:
        f.write(src)


patch('iop.c', [
    ('sint32 EMU_CALL iop_init(void) {',
     '#include <stdio.h>\n'
     'FILE *he_trace_file = NULL;\n'
     'struct he_replay_write { unsigned long long cycle; unsigned a, d, mask; };\n'
     'unsigned long long he_replay_from = ~0ULL;\n'
     'struct he_replay_write *he_replay_writes = NULL;\n'
     'unsigned long long he_replay_count = 0, he_replay_pos = 0;\n'
     'FILE *he_probe_file = NULL;\n'
     'unsigned long long he_probe_next = 0, he_probe_step = 0, he_probe_left = 0;\n'
     'sint32 EMU_CALL iop_init(void) {'),
    # replay mode: apply the listed writes at their exact cycles, CPU frozen
    ('    diff = (uint32)((target_odometer) - (IOPSTATE->odometer));',
     '    diff = (uint32)((target_odometer) - (IOPSTATE->odometer));\n'
     # probe: the envelope level (ENVX) of all 48 voices at given cycles
     '    while(he_probe_left && IOPSTATE->odometer >= he_probe_next) {\n'
     '      int pc, pv;\n'
     '      flush_sound(IOPSTATE);\n'
     '      fprintf(he_probe_file, "%llu", he_probe_next);\n'
     '      for(pc = 0; pc < 2; pc++) for(pv = 0; pv < 24; pv++)\n'
     '        fprintf(he_probe_file, " %u", (unsigned)spu_lh(SPUSTATE, 0x1F900000 + (pc ? 0x400 : 0) + pv * 16 + 0xA) & 0xFFFF);\n'
     '      fprintf(he_probe_file, "\\n");\n'
     '      he_probe_next += he_probe_step; he_probe_left--;\n'
     '    }\n'
     '    if(he_probe_left && he_probe_next - IOPSTATE->odometer < diff)\n'
     '      diff = (uint32)(he_probe_next - IOPSTATE->odometer);\n'
     '    if(IOPSTATE->odometer >= he_replay_from) {\n'
     '      if(IOPSTATE->odometer > he_replay_from && he_replay_pos == 0 && he_replay_count &&\n'
     '         he_replay_writes[0].cycle < IOPSTATE->odometer) { r = -2; break; }\n'
     '      while(he_replay_pos < he_replay_count &&\n'
     '            he_replay_writes[he_replay_pos].cycle <= IOPSTATE->odometer) {\n'
     '        struct he_replay_write *w = he_replay_writes + he_replay_pos++;\n'
     '        iop_spu2_sw(IOPSTATE, w->a, w->d, w->mask);\n'
     '      }\n'
     '      if(he_replay_pos < he_replay_count) {\n'
     '        uint64 until = he_replay_writes[he_replay_pos].cycle - IOPSTATE->odometer;\n'
     '        if(until < diff) diff = (uint32)until;\n'
     '      }\n'
     '      IOPSTATE->sound_cycles_pending += diff;\n'
     '      IOPSTATE->odometer += diff;\n'
     '      continue;\n'
     '    }\n'
     '    if(he_replay_from - IOPSTATE->odometer < diff) diff = (uint32)(he_replay_from - IOPSTATE->odometer);'),
    # SPU2 register store: log after the pending samples were rendered
    ('  event(state, IOP_EVENT_REG_STORE, "SPU2 store (%08X,%08X,%08X)", a, d, mask, 0);',
     '  event(state, IOP_EVENT_REG_STORE, "SPU2 store (%08X,%08X,%08X)", a, d, mask, 0);\n'
     '  if(he_trace_file) fprintf(he_trace_file, "W %llu %08X %08X %08X\\n", '
     '(unsigned long long)(IOPSTATE->odometer), a, d, mask);'),
    # SPU2 register load: only its moment matters (the pending samples are
    # rendered up to it)
    ('  event(state, IOP_EVENT_REG_LOAD, "SPU2 load (%08X,%08X)=%08X", a, mask, d, 0);',
     '  event(state, IOP_EVENT_REG_LOAD, "SPU2 load (%08X,%08X)=%08X", a, mask, d, 0);\n'
     '  if(he_trace_file) fprintf(he_trace_file, "R %llu %08X %08X %08X\\n", '
     '(unsigned long long)(IOPSTATE->odometer), a, d, mask);'),
    ('  intr = ioptimer_advance(IOPTIMERSTATE, elapse);',
     '  intr = ioptimer_advance(IOPTIMERSTATE, elapse);\n'
     '  if(intr && he_trace_file) fprintf(he_trace_file, "I %llu %08X\\n", '
     '(unsigned long long)(IOPSTATE->odometer + elapse), intr);'),
])

# Operations whose result the C language leaves undefined. kode54's builds are
# made with MSVC for x86; each one is pinned here to what that build does, so
# the output does not depend on the compiler used.
patch('spucore.c', [
    # x86 shifts use only the low 5 bits of the count; (clock << 6) & 31 == 0.
    ('  uint32 noiseinc = (uint16)(0x8000 >> (state->noiseclock << 6));',
     '  uint32 noiseinc = (uint16)(0x8000 >> ((state->noiseclock << 6) & 31));'),
])

patch('ioptimer.c', [
    ('sint32 EMU_CALL ioptimer_init(void) { return 0; }',
     'int he_no_vblank = 0;\n'
     'sint32 EMU_CALL ioptimer_init(void) { return 0; }'),
    ('      intr |= IOP_INT_VBLANK;',
     '      if(!he_no_vblank) intr |= IOP_INT_VBLANK;'),
])
print('patched', ', '.join(sorted(os.listdir(out))), '->', out)
