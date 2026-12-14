// he_render: render a PSF2 file with Highly Experimental to raw PCM.
//
//   he_render <hebios.bin> <file.psf2> <frames> <out.raw> [options]
//
//   --no-reverb      switch the SPU2 effect (reverb) output off
//   --no-vblank      leave out the emulated 60 Hz video interrupt
//   --trace <file>   write every SPU2 register write ("W cycle addr data mask"),
//                    every SPU2 register read ("R ...") and every IOP
//                    interrupt ("I cycle bits") to <file>. The first line,
//                    "P cycles", is the cycle count after the BIOS boot:
//                    output frame = cycle / 768 - P / 768
//   --replay <cycle> <file>
//                    from <cycle> on the CPU stands still and the SPU2 gets the
//                    register writes listed in <file> ("cycle addr data mask")
//   --probe <first cycle> <step> <count> <file>
//                    write the envelope level (ENVX) of all 48 voices at those
//                    cycles to <file>
//
// Writes <frames> stereo frames of signed 16-bit little-endian PCM at the
// SPU2's native 48000 Hz. The whole render goes into one buffer, so the result
// does not depend on any chunk size. Based on psf2wav (mitsuman), which is
// based on foo_psf (kode54). Built against kode54's highly_experimental and
// psflib (see build.ps1).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

extern "C" {
#include "highly_experimental/Core/psx.h"
#include "highly_experimental/Core/iop.h"
#include "highly_experimental/Core/spu.h"
#include "highly_experimental/Core/bios.h"
#include "psflib/psflib.h"
#include "psflib/psf2fs.h"
extern FILE *he_trace_file;
extern int he_no_vblank;
struct he_replay_write { unsigned long long cycle; unsigned a, d, mask; };
extern unsigned long long he_replay_from;
extern struct he_replay_write *he_replay_writes;
extern unsigned long long he_replay_count, he_replay_pos;
extern FILE *he_probe_file;
extern unsigned long long he_probe_next, he_probe_step, he_probe_left;
}

static void *f_open(void *, const char *uri) { return fopen(uri, "rb"); }
static size_t f_read(void *b, size_t s, size_t c, void *h) { return fread(b, s, c, (FILE *)h); }
static int f_seek(void *h, int64_t o, int w) { return fseek((FILE *)h, (long)o, w); }
static int f_close(void *h) { return fclose((FILE *)h); }
static long f_tell(void *h) { return ftell((FILE *)h); }

static const psf_file_callbacks fs = {"\\/|:", 0, f_open, f_read, f_seek, f_close, f_tell};

static int EMU_CALL readfile(void *ctx, const char *path, int offset, char *buffer, int length) {
  return psf2fs_virtual_readfile(ctx, path, offset, buffer, length);
}

static int info_cb(void *, const char *, const char *) { return 0; }

int main(int argc, char **argv) {
  if (argc < 5) {
    fprintf(stderr, "usage: he_render <hebios.bin> <file.psf2> <frames> <out.raw> "
                    "[--no-reverb] [--no-vblank] [--trace <file>]\n");
    return 2;
  }
  const char *bios_path = argv[1], *psf_path = argv[2], *out_path = argv[4];
  long long frames = atoll(argv[3]);
  int reverb = 1;
  const char *trace_path = 0;
  for (int i = 5; i < argc; i++) {
    if (!strcmp(argv[i], "--no-reverb")) reverb = 0;
    else if (!strcmp(argv[i], "--no-vblank")) he_no_vblank = 1;
    else if (!strcmp(argv[i], "--trace") && i + 1 < argc) trace_path = argv[++i];
    else if (!strcmp(argv[i], "--probe") && i + 4 < argc) {
      // --probe <first cycle> <step> <count> <file>: envelope level of all 48 voices at those cycles
      he_probe_next = strtoull(argv[++i], 0, 10);
      he_probe_step = strtoull(argv[++i], 0, 10);
      he_probe_left = strtoull(argv[++i], 0, 10);
      he_probe_file = fopen(argv[++i], "wb");
      if (!he_probe_file) { fprintf(stderr, "cannot write %s\n", argv[i]); return 1; }
    }
    else if (!strcmp(argv[i], "--replay") && i + 2 < argc) {
      // --replay <from cycle> <file>: lines "cycle addr data mask" (hex except cycle), sorted by cycle
      he_replay_from = strtoull(argv[++i], 0, 10);
      FILE *rf = fopen(argv[++i], "rb");
      if (!rf) { fprintf(stderr, "cannot open %s\n", argv[i]); return 1; }
      size_t cap = 1 << 16;
      he_replay_writes = (struct he_replay_write *)malloc(cap * sizeof(struct he_replay_write));
      unsigned long long c; unsigned a, d, m;
      while (fscanf(rf, "%llu %x %x %x", &c, &a, &d, &m) == 4) {
        if (he_replay_count == cap) {
          cap *= 2;
          he_replay_writes = (struct he_replay_write *)realloc(he_replay_writes, cap * sizeof(struct he_replay_write));
        }
        if (c < he_replay_from || (he_replay_count && c < he_replay_writes[he_replay_count - 1].cycle)) {
          fprintf(stderr, "replay list is not sorted or starts too early\n"); return 1;
        }
        he_replay_writes[he_replay_count].cycle = c;
        he_replay_writes[he_replay_count].a = a;
        he_replay_writes[he_replay_count].d = d;
        he_replay_writes[he_replay_count].mask = m;
        he_replay_count++;
      }
      fclose(rf);
    }
    else { fprintf(stderr, "unknown option %s\n", argv[i]); return 2; }
  }

  FILE *bf = fopen(bios_path, "rb");
  if (!bf) { fprintf(stderr, "cannot open %s\n", bios_path); return 1; }
  fseek(bf, 0, SEEK_END);
  long bsize = ftell(bf);
  fseek(bf, 0, SEEK_SET);
  uint8 *bios = (uint8 *)malloc(bsize);
  if (fread(bios, 1, bsize, bf) != (size_t)bsize) { fprintf(stderr, "short read on bios\n"); return 1; }
  fclose(bf);
  if (bsize & (bsize - 1)) { fprintf(stderr, "bios size must be a power of two\n"); return 1; }
  bios_set_image(bios, (uint32)bsize);
  if (psx_init() != 0) { fprintf(stderr, "psx_init failed\n"); return 1; }

  int ver = psf_load(psf_path, &fs, 0, 0, 0, 0, 0, 0, 0, 0);
  if (ver != 2) { fprintf(stderr, "not a PSF2 file (%d): %s\n", ver, psf_path); return 1; }

  void *state = calloc(1, psx_get_state_size(2));
  psx_clear_state(state, 2);
  void *vfs = psf2fs_create();
  if (psf_load(psf_path, &fs, 2, psf2fs_load_callback, vfs, info_cb, 0, 0, 0, 0) < 0) {
    fprintf(stderr, "invalid PSF2 file: %s\n", psf_path);
    return 1;
  }
  psx_set_readfile(state, readfile, vfs);
  void *iop = psx_get_iop_state(state);
  iop_set_compat(iop, IOP_COMPAT_FRIENDLY);
  spu_enable_reverb(iop_get_spu_state(iop), reverb);

  if (trace_path) {
    he_trace_file = fopen(trace_path, "wb");
    if (!he_trace_file) { fprintf(stderr, "cannot write %s\n", trace_path); return 1; }
    setvbuf(he_trace_file, 0, _IOFBF, 1 << 20);
    // The BIOS has already booted (psx_clear_state) and its sound was thrown
    // away, so the first frame written is not cycle 0. "P cycles": frame f of
    // the output covers cycles [768 * (P / 768 + f), ...).
    fprintf(he_trace_file, "P %llu\n", (unsigned long long)iop_get_odometer(iop));
  }

  int16_t *buf = (int16_t *)calloc((size_t)frames, 4);
  if (!buf) { fprintf(stderr, "out of memory\n"); return 1; }
  long long done = 0;
  while (done < frames) {
    unsigned got = (unsigned)(frames - done);
    int err = psx_execute(state, 0x7fffffff, buf + done * 2, &got, 0);
    if (err < 0) { fprintf(stderr, "psx_execute failed (%d) at frame %lld\n", err, done); return 1; }
    done += got;
  }
  if (he_trace_file) fclose(he_trace_file);
  if (he_probe_file) fclose(he_probe_file);

  FILE *out = fopen(out_path, "wb");
  if (!out) { fprintf(stderr, "cannot write %s\n", out_path); return 1; }
  if (fwrite(buf, 4, (size_t)frames, out) != (size_t)frames) { fprintf(stderr, "short write\n"); return 1; }
  fclose(out);
  return 0;
}
