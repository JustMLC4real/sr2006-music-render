# sr2006-music-render

Renders the eleven **sequenced tracks** of **Sega Rally 2006** (PlayStation 2) to **FLAC**, exactly: the menu, Career and results music and the two jingles.

It builds on [sr2006-music-rip](https://github.com/JustMLC4real/sr2006-music-rip), which must sit next to this folder. The ripper makes a PSF2 set for playing in a PSF player; this tool turns the same songs into audio files without a player in between.

> This repository contains no game data, no music and no BIOS. You need your own copy of the game, and the BIOS comes from the PSF player plugin you install yourself.

## What comes out

Per track one FLAC, 48 kHz, 16-bit, stereo, tagged with title, track number, album, artist, year and genre:

- **Looping tracks:** the intro and one pass of the loop. The tags `LOOPSTART` and `LOOPLENGTH` (in samples) mark the loop, so a player that supports them plays the track endlessly and seamlessly, as the game does.
- **Jingles:** once, until the reverb has died away.
- Optionally also a version to listen to straight through, in `extended/`: the intro, the loop twice and a 10-second fade.
- Optionally your own cover image embedded in every file. None comes with the tool.

## How exact

The game's own sound driver plays each song in Highly Experimental, the PS2 sound emulator that the foobar2000 PSF decoders are built on. Nothing sits between the emulated sound chip and the file: no volume, fade, ReplayGain or silence trimming, which a player's convert function may add.

- **Up to the loop point** the file is bit for bit the emulator's normal output.
- **The loop.** The driver never plays two passes exactly alike: it picks other voices and gives some instruments a random detune. So for the loop the sound chip is fed the driver's register writes of exactly one pass again. From `LOOPSTART` on the audio then repeats bit for bit; the tool checks this over at least three passes.
- **Jingles** start on the driver's first tick and end on the first sample from which the output no longer changes (the reverb comes to rest on a constant -1 or -2, never on exactly 0).

## Requirements (Windows)

- The game files in one folder: `DATA.FAI`, `DATA.FAB` and the `IOP` folder. Tested with the Japanese release (SLPM-66212).
- [sr2006-music-rip](https://github.com/JustMLC4real/sr2006-music-rip) next to this folder (or its path in the `SR2006_RIP` environment variable).
- Python 3.8 or newer with numpy: `py -m pip install numpy`.
- The FLAC encoder on `PATH`, for example `winget install Xiph.FLAC`.
- `he_render.exe` next to the script: download it from the [Releases](https://github.com/JustMLC4real/sr2006-music-render/releases) page, or build it yourself (below).
- The PS2 BIOS from a PSF player plugin you installed yourself: [foobar2000](https://www.foobar2000.org/) with the [PSF Decoder component (foo_input_psf)](https://www.foobar2000.org/components/view/foo_input_psf), or the older foo_psf. Only its BIOS is used. The first render finds the plugin in the usual foobar2000 folders and makes `hebios.bin` by itself; if it is somewhere else, run `py bios.py "path\to\foo_input_psf.dll"` once.

## Using the window

1. Double-click `sr2006_music_render.py`, or run `py sr2006_music_render.py` without arguments.
2. Choose the game folder and an output folder.
3. Optionally change the album name and choose a cover image (JPEG or PNG), and tick the versions with two loops and a fade.
4. Press **Start**. All eleven tracks take less than a minute.

## Using the command line

```powershell
py sr2006_music_render.py "path\to\game" -o "path\to\output"
```

Options: `--tracks 1,8` for some tracks only, `--extended` for the versions with two loops and a fade, `--album "name"` for the album tag (default `Sega Rally 2006`), `--cover image.jpg` to embed a front cover.

## Building he_render.exe yourself

Needs [Zig](https://ziglang.org/) (`winget install zig.zig`) and git. The script fetches the emulator core (psf2wav at a fixed commit) and zlib 1.3.1 into `third_party\` the first time:

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

## Files

| File | What it does |
|---|---|
| `sr2006_music_render.py` | Renders the tracks and writes the FLAC files; window and command line. |
| `bios.py` | Cuts the BIOS image out of your PSF player plugin into `hebios.bin` (the render does this by itself when the file is missing). |
| `build.ps1` | Builds `he_render.exe` with Zig. |
| `engine/he_render.cpp` | Command-line renderer around the emulator core, with a register trace and a replay mode. |
| `engine/patch_he.py` | Makes instrumented copies of three core files (the emulation itself is unchanged). |
| `engine/sr2006lab.py` | Builds a PSF2 for one song and runs `he_render`. |
| `engine/trackbuild.py`, `looplib.py`, `tracelib.py`, `seqmodel.py` | One track: the driver's run, the notes, the window that repeats, the replay. |

## The emulator core

Highly Experimental by Neill Corlett, maintained by Christopher Snowhill (kode54), as included in [psf2wav](https://github.com/mitsuman/psf2wav) at a fixed commit: the core as of February 2014 (`kode54/Highly_Experimental` commit `ccffd7b`). kode54's later changes to the emulation (a mute control, 2016, and a workaround for *Dragon Ball: Final Bout*, 2020, that ignores a key-off within one sample of its key-on) do not change these songs: the driver's shortest key-on to key-off is 7.6 samples in all eleven. One operation in the core has undefined behaviour in C (a shift in `render_noise`); `patch_he.py` pins it to what kode54's x86 builds do.

## License

GPL-3.0, because the emulator core it builds on is licensed under the GPL-3.0 (see `LICENSE`). The ripper and the extractor are separate projects under the MIT license. Each release that includes `he_render.exe` also has a source archive with everything it was built from.

The BIOS is Sony's and Sega Rally 2006 and its music are Sega's. Nothing of either is in this repository.
