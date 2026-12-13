"""Make hebios.bin: the PS2 BIOS image that Highly Experimental needs.

The BIOS is Sony's and is not in this repository. The foobar2000 PSF decoders
(foo_input_psf, and the older foo_psf) carry a stripped copy of it inside their
DLL. This script finds that copy in the plugin you installed yourself, cuts it
out at its ROM directory and pads it with zeros to 512 KiB: the same image the
renders were made with (checked with its SHA-256).

    python bios.py                     look for the plugin in the usual places
    python bios.py path\\to\\foo_input_psf.dll

sr2006_music_render.py runs this by itself when hebios.bin is missing.
"""
import glob
import hashlib
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'hebios.bin')
SIZE = 512 * 1024
# SHA-256 of the image cut from foo_input_psf 2.8.0 and foo_psf: the renders use exactly this one
KNOWN = '3974eecde2e5d2533b8397951626debdaf96e9b7026fd20c97affcd8f3d75589'


def candidates():
    roots = [os.environ.get('APPDATA', ''), os.environ.get('LOCALAPPDATA', ''),
             os.environ.get('ProgramFiles', ''), os.environ.get('ProgramFiles(x86)', '')]
    pats = ['foobar2000*/user-components*/foo_input_psf/foo_input_psf.dll',
            'foobar2000*/user-components*/foo_psf/foo_psf.dll',
            'foobar2000*/components/foo_input_psf.dll',
            'foobar2000*/components/foo_psf.dll',
            'foobar2000*/profile/user-components*/foo_input_psf/foo_input_psf.dll']
    for r in roots:
        if not r:
            continue
        for p in pats:
            yield from sorted(glob.glob(os.path.join(r, p)))


def cut(data):
    """The BIOS image inside a file, from its ROM directory (ROMDIR): entries of
    16 bytes (name, 10 bytes; extended-info size, 2; file size, 4). The first
    entry, RESET, is the code in front of the directory, so the image starts
    that many bytes before it; the files follow each other, 16-byte aligned."""
    pos = data.find(b'RESET\0\0\0\0\0')
    if pos < 0:
        return None
    sizes = []
    p = pos
    while p + 16 <= len(data):
        name = data[p:p + 10].rstrip(b'\0')
        if not name:
            break
        sizes.append(struct.unpack_from('<I', data, p + 12)[0])
        p += 16
    if not sizes:
        return None
    start = pos - sizes[0]
    total = sum((s + 15) & ~15 for s in sizes)
    if start < 0 or total > SIZE or start + total > len(data):
        return None
    return data[start:start + total] + b'\0' * (SIZE - total)


def make(paths=None, log=print):
    """Write hebios.bin from the first plugin that holds a BIOS image.
    -> path of hebios.bin. Raises RuntimeError if there is none."""
    paths = list(paths) if paths else list(candidates())
    if not paths:
        raise RuntimeError('No PSF plugin found. Install foobar2000 with the PSF Decoder component '
                           '(foo_input_psf), or give the path of foo_input_psf.dll.')
    for path in paths:
        with open(path, 'rb') as f:
            img = cut(f.read())
        if img is None:
            log(f'no BIOS image in {path}')
            continue
        digest = hashlib.sha256(img).hexdigest()
        with open(OUT, 'wb') as f:
            f.write(img)
        if digest == KNOWN:
            log(f'BIOS: wrote {OUT} from {path} (the expected image)')
        else:
            log(f'BIOS: wrote {OUT} from {path}, but it is not the image the reference renders used '
                f'(SHA-256 {digest}); the output may differ from them')
        return OUT
    raise RuntimeError('None of the files held a BIOS image.')


def main():
    try:
        make(sys.argv[1:])
    except RuntimeError as err:
        sys.exit(str(err))


if __name__ == '__main__':
    main()
