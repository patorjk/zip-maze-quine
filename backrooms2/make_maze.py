#!/usr/bin/env python3
"""
make_maze.py - build a "zip maze": a zip file whose rooms are zip files that
contain each other, cycles included, with one path leading to an image.

    python3 make_maze.py                              # layout.json + exit.jpg -> maze.zip
    python3 make_maze.py my_layout.json -i photo.jpg -o my_maze.zip

Whatever image you pass in, it is named exit.jpg inside the maze (change that
with "image_name" in the layout).

How it works (short version)
----------------------------
Every room file has the form

    Z_room = U + central_directory(room) + end_record(room)

U is one blob shared by ALL rooms.  It holds every "door" as a zip member
(local header + DEFLATE stream).  A room's central directory simply points at
the two doors that belong to it and ignores the rest.

Every door's stream has the form   C + tail(target_room)   where C is the
same bytes everywhere.  C is a Russ-Cox-style quine core that prints U (which
contains many copies of C: the first is printed by the quine trick, the rest
are LZ77 copies of the first).  tail(target) is a final stored block printing
the target room's central directory.  So the stream inflates to
U + directory(target) = Z_target, for any target, cycles or not.

CRC-32 is affine over GF(2), so all the mutually dependent checksums are
found with one Gaussian elimination instead of brute force.
"""
import argparse, json, struct, sys, zlib

WINDOW = 32768
DOS_TIME, DOS_DATE = 0, (1999 - 1980) << 9 | 1 << 5 | 1   # 1999-01-01 00:00


# ---------------------------------------------------------------- DEFLATE bits
class BitWriter:
    def __init__(self):
        self.acc = 0; self.n = 0; self.out = bytearray()
    def bits(self, value, nbits):            # LSB-first (headers, extra bits)
        self.acc |= value << self.n; self.n += nbits
        while self.n >= 8:
            self.out.append(self.acc & 255); self.acc >>= 8; self.n -= 8
    def code(self, code, nbits):             # Huffman codes go MSB-first
        for i in range(nbits - 1, -1, -1):
            self.bits((code >> i) & 1, 1)
    def align(self):
        if self.n: self.bits(0, 8 - self.n)
    def empty_stored(self):                  # also byte-aligns the stream
        self.bits(0, 3); self.align(); self.out += b"\x00\x00\xff\xff"

LEN_BASE = [3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258]
LEN_XTRA = [0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0]
DIST_BASE = [1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577]
DIST_XTRA = [0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13]

def len_sym(n):
    for i in range(28, -1, -1):
        if n >= LEN_BASE[i]:
            return 257 + i, n - LEN_BASE[i], LEN_XTRA[i]
def dist_sym(d):
    for i in range(29, -1, -1):
        if d >= DIST_BASE[i]:
            return i, d - DIST_BASE[i], DIST_XTRA[i]

def match_lengths(n):
    out = []
    while n:
        take = min(258, n)
        if 0 < n - take < 3: take = n - 3
        out.append(take); n -= take
    return out

def hdr(n, final=False):
    """5-byte header of a stored (literal) block announcing n bytes."""
    assert 0 <= n <= 0xFFFF, n
    return struct.pack("<BHH", int(final), n, n ^ 0xFFFF)

def lit(data, final=False):
    return hdr(len(data), final) + data

def _fixed_matches(bw, dist, lens):
    bw.bits(0, 1); bw.bits(1, 2)                         # BFINAL=0, fixed Huffman
    dc, dv, dx = dist_sym(dist)
    for L in lens:
        s, v, x = len_sym(L)
        if s < 280: bw.code(s - 256, 7)
        else:       bw.code(0xC0 + s - 280, 8)
        bw.bits(v, x)
        bw.code(dc, 5); bw.bits(dv, dx)
    bw.code(0, 7)                                        # end of block

def _dynamic_258s(bw, dist, count):
    """`count` matches of length 258 at `dist` in a dynamic-Huffman block whose
    code has just two length-1 literal/length symbols (EOB, len 258) and two
    length-1 distance symbols.  Costs 2 bits + distance extra bits per match."""
    dc, dv, dx = dist_sym(dist)
    other = 0 if dc else 1
    ndist = max(dc, other) + 1
    lens = [0] * 256 + [1] + [0] * 28 + [1] + [0] * ndist
    lens[286 + dc] = 1; lens[286 + other] = 1
    # run-length encode with symbols 0, 1, 17 (3-10 zeros), 18 (11-138 zeros)
    rle = []; i = 0
    while i < len(lens):
        if lens[i]: rle.append((1, 0, 0)); i += 1; continue
        j = i
        while j < len(lens) and lens[j] == 0: j += 1
        run = j - i
        while run:
            if run >= 11:  t = min(run, 138); t -= (0 < run - t < 3) * 3; rle.append((18, t - 11, 7))
            elif run >= 3: t = run; rle.append((17, t - 3, 3))
            else:          t = 1; rle.append((0, 0, 0))
            run -= t
        i = j
    cl_code = {0: 0, 1: 1, 17: 2, 18: 3}                  # four 2-bit codes
    order = [16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15]
    bw.bits(0, 1); bw.bits(2, 2)                         # BFINAL=0, dynamic
    bw.bits(286 - 257, 5); bw.bits(ndist - 1, 5); bw.bits(18 - 4, 4)
    for s in order[:18]: bw.bits(2 if s in cl_code else 0, 3)
    for s, v, x in rle: bw.code(cl_code[s], 2); bw.bits(v, x)
    d_bit = 0 if dc < other else 1
    for _ in range(count):
        bw.code(1, 1)                                    # length 258 (sym 285)
        bw.code(d_bit, 1); bw.bits(dv, dx)
    bw.code(0, 1)                                        # end of block

def rep_min(dist, n):
    """Smallest byte-aligned block sequence copying n bytes from `dist` back."""
    lens = match_lengths(n)
    full = sum(1 for L in lens if L == 258)
    a = BitWriter(); _fixed_matches(a, dist, lens); a.empty_stored()
    best = bytes(a.out)
    if full >= 8:
        b = BitWriter(); _dynamic_258s(b, dist, full)
        rest = [L for L in lens if L != 258]
        if rest: _fixed_matches(b, dist, rest)
        b.empty_stored()
        if len(b.out) < len(best): best = bytes(b.out)
    return best

_NOOP = {}
def noop(nbytes):
    """Byte-aligned blocks that output nothing, exactly nbytes long (or None)."""
    if nbytes not in _NOOP:
        groups = {}
        for k in (0, 1, 2, 3):                           # k empty fixed blocks + empty stored
            bw = BitWriter()
            for _ in range(k): bw.bits(0, 1); bw.bits(1, 2); bw.code(0, 7)
            bw.empty_stored(); groups[len(bw.out)] = bytes(bw.out)   # sizes 5,6,7,9
        best = {0: b""}
        for a in range(1, nbytes + 1):
            for size, blob in groups.items():
                if a - size in best: best[a] = best[a - size] + blob; break
        _NOOP[nbytes] = best.get(nbytes)
    return _NOOP[nbytes]

def rep(dist, n, size=None):
    """Copy n bytes from dist back; optionally padded to exactly `size` bytes."""
    assert 3 <= n and 1 <= dist <= WINDOW, (dist, n)
    base = rep_min(dist, n)
    if size is None: return base
    pad = noop(size - len(base)) if size >= len(base) else None
    return None if pad is None else base + pad


# ------------------------------------------------------------- the quine core
def quine_core(P, S):
    """DEFLATE blocks that print  P + (these blocks) + S,  given that the
    bytes S come right after them in the stream.  Byte-level generalisation of
    Russ Cox's L/R table, with variable-size repeat units."""
    if len(P) + 5 > WINDOW: raise SizeError(len(P) + 5 - WINDOW, "image too large")
    H1 = hdr(len(P) + 5)
    Rp = rep(len(P) + 5, len(P) + 5)
    h3 = hdr(len(Rp) + 5)
    K = 9
    while True:                                           # R = "repeat last 2K+10 bytes", K bytes long
        R  = rep(2 * K + 10, 2 * K + 10, K)
        R2 = rep(len(Rp) + 5, len(Rp) + 5, 2 * K + 5)
        fill = noop(K + 5)
        if R and R2 and fill: break
        K += 1
    Y = hdr(2 * K + 10)
    t = 9
    while True:                                           # Rs repeats itself + S
        if t + len(S) > WINDOW: raise SizeError(t + len(S) - WINDOW, "door table too large")
        Rs = rep(t + len(S), t + len(S), t)
        if Rs: break
        t += 1
    Hs = hdr(len(Rs) + len(S))
    return b"".join([
        H1, P, H1,              # print P and this header
        Rp,                     # print them again   -> output caught up, minus Rp
        h3, Rp, h3,
        R2,
        Y, R2, Y,
        R,
        Y, R, Y, R, Y,
        R,                      # prints itself and predicts the next header
        Y, R, fill, Hs,
        R,
        fill, Hs, Rs, S,        # literal image of what follows
        Rs,                     # prints itself and S; S then runs for real
    ])

class SizeError(Exception):
    def __init__(self, over, what): super().__init__(what); self.over = over; self.what = what


# ------------------------------------------------------------------ zip parts
def local_header(name, crc, csize, usize, method):
    return struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, method, DOS_TIME, DOS_DATE,
                       crc, csize, usize, len(name), 0) + name

def central_entry(name, crc, csize, usize, method, offset, extra=b""):
    return struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, method, DOS_TIME, DOS_DATE,
                       crc, csize, usize, len(name), len(extra), 0, 0, 0, 0, offset) + name + extra

def end_record(count, cd_size, cd_offset):
    return struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, count, count, cd_size, cd_offset, 0)


# ------------------------------------------------------------------- the maze
class Maze:
    def __init__(self, layout, treasure_name, treasure):
        self.rooms = layout["rooms"]; self.start = layout["start"]
        self.names = list(self.rooms)
        self.tname = treasure_name.encode(); self.treasure = treasure
        self.doors = []                                   # distinct (door, target) pairs = zip members in U
        for r, spec in self.rooms.items():
            for door, target in spec.get("doors", {}).items():
                if target not in self.rooms: sys.exit(f"room {r!r}: door {door!r} leads to unknown room {target!r}")
                if (door, target) not in self.doors: self.doors.append((door, target))
        if self.start not in self.rooms: sys.exit("start room not in rooms")
        if not self.doors: sys.exit("maze has no doors")
        self.X = local_header(self.tname, zlib.crc32(treasure), len(treasure), len(treasure), 0) + treasure
        self.W = None; self.c = 0; self.ulen = 0
        self._measure()

    # -- everything below takes x = {room: (crc, fudge)}; sizes never depend on x
    def _tail_data(self, room, x):
        """Bytes a room file has after U: its notes, central directory, end record."""
        spec = self.rooms[room]; crc, fudge = x[room]
        pad = self.pad.get(room, 0)                       # private extra field: CRC fudge bytes,
        extra = struct.pack("<HHI", 0x7A6D, 4 + pad, fudge) + bytes(pad)   # padded so all rooms are the same size
        notes = b""; cd = []
        for door, target in spec.get("doors", {}).items():
            i = self.doors.index((door, target))
            cd.append(central_entry((door + ".zip").encode(), x[target][0], self.csize(target),
                                    self.usize(target), 8, self.off[i]))
        if spec.get("treasure"):
            cd.append(central_entry(self.tname, zlib.crc32(self.treasure), len(self.treasure),
                                    len(self.treasure), 0, 0))
        for fname, text in spec.get("files", {}).items():
            data = text.encode(); n = fname.encode(); c = zlib.crc32(data)
            cd.append(central_entry(n, c, len(data), len(data), 0, self.ulen + len(notes)))
            notes += local_header(n, c, len(data), len(data), 0) + data
        if not cd: sys.exit(f"room {room!r} is empty: give it doors, files or the image")
        cd[0] = cd[0][:30] + struct.pack("<H", len(extra)) + cd[0][32:] + extra
        cd = b"".join(cd)
        return notes + cd + end_record(cd.count(b"PK\x01\x02"), len(cd), self.ulen + len(notes))

    def csize(self, room): return self.c + 5 + self.tlen.get(room, 0)
    def usize(self, room): return self.ulen + self.tlen.get(room, 0)

    def _parts(self, x):
        tails = {r: lit(self._tail_data(r, x), final=True) for r in self.names}
        heads = [local_header((d + ".zip").encode(), x[t][0], self.csize(t), self.usize(t), 8)
                 for d, t in self.doors]
        return tails, heads

    def _measure(self):
        """Fix all sizes: W (bytes per 'copy C' unit), c = len(C), offsets, len(U)."""
        self.tlen = {}; self.pad = {}; self.off = [0] * len(self.doors)
        zero = {r: (0, 0) for r in self.names}
        raw = {r: len(self._tail_data(r, zero)) for r in self.names}
        self.pad = {r: max(raw.values()) - n for r, n in raw.items()}
        self.tlen = {r: max(raw.values()) for r in self.names}
        M = len(self.doors)
        W = 9
        while True:
            self.W = W; self.c = 0
            self.c = len(self._C(zero, dummy=True))
            # offsets and total length
            pos = len(self.X)
            for i, (d, t) in enumerate(self.doors):
                self.off[i] = pos
                pos += 30 + len(d) + 4 + self.csize(t)
            self.ulen = pos
            try:
                gaps = self._gaps(zero)
                far = max(self.c + len(g) for g in gaps[:-1]) if M > 1 else 0
                if far > WINDOW: raise SizeError(far - WINDOW, "rooms too large for the 32 KiB DEFLATE window")
                if all(rep(self.c + len(g), self.c, W) for g in gaps[:-1]): break
            except SizeError: raise
            W += 1
            if W > 4000: raise SizeError(0, "could not size the copy units")
        if max(self.usize(r) for r in self.names) >= 1 << 32: raise SizeError(0, "room exceeds 4 GiB")

    def _gaps(self, x):
        """What sits between consecutive copies of C inside U."""
        tails, heads = self._parts(x)
        M = len(self.doors)
        return [tails[self.doors[i][1]] + (heads[i + 1] if i + 1 < M else b"") for i in range(M)]

    def _C(self, x, dummy=False):
        gaps = self._gaps(x); T = []
        for i, g in enumerate(gaps):
            T.append(lit(g))                                        # tail of door i, header of door i+1
            if i + 1 < len(gaps):                                   # then another copy of C
                T.append(bytes(self.W) if dummy else rep(self.c + len(g), self.c, self.W))
        T = b"".join(T)
        _, heads = self._parts(x)
        return quine_core(self.X + heads[0], T) + T

    def build(self, x):
        """Return (U, {room: bytes after U})."""
        C = self._C(x); assert len(C) == self.c
        tails, heads = self._parts(x)
        U = [self.X]
        for i, (d, t) in enumerate(self.doors):
            U += [heads[i], C, tails[t]]
        U = b"".join(U); assert len(U) == self.ulen
        return U, {r: self._tail_data(r, x) for r in self.names}

    def crcs(self, x):
        U, after = self.build(x); base = zlib.crc32(U)
        return [zlib.crc32(after[r], base) for r in self.names]

    def solve(self):
        """Find crc/fudge values with crc32(Z_room) == crc stored for that room."""
        N = len(self.names)
        def vec(x):                                       # all residuals packed in one int
            v = 0
            for i, (got, r) in enumerate(zip(self.crcs(x), self.names)):
                v |= (got ^ x[r][0]) << (32 * i)
            return v
        zero = {r: (0, 0) for r in self.names}
        const = vec(zero)
        pivots = {}                                       # top bit -> (vector, combination mask)
        nvars = 64 * N
        for j in range(nvars):
            r = self.names[j // 64]; b = j % 64
            x = dict(zero); x[r] = (1 << b, 0) if b < 32 else (0, 1 << (b - 32))
            v, m = vec(x) ^ const, 1 << j
            while v:
                top = v.bit_length()
                if top in pivots: pv, pm = pivots[top]; v ^= pv; m ^= pm
                else: pivots[top] = (v, m); break
            if len(pivots) == 32 * N: break
        v, m = const, 0
        while v:
            top = v.bit_length()
            if top not in pivots: raise RuntimeError("CRC system unsolvable (try renaming a room)")
            pv, pm = pivots[top]; v ^= pv; m ^= pm
        x = {}
        for i, r in enumerate(self.names):
            bits = (m >> (64 * i)) & (2**64 - 1)
            x[r] = (bits & 0xFFFFFFFF, bits >> 32)
        assert vec(x) == 0
        return x

    def files(self):
        x = self.solve()
        U, after = self.build(x)
        return {r: U + after[r] for r in self.names}


def main():
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Build a zip maze.")
    ap.add_argument("layout", nargs="?", default=os.path.join(here, "layout.json"),
                    help="maze layout (default: layout.json next to this script)")
    ap.add_argument("-i", "--image", default=os.path.join(here, "exit.jpg"),
                    help="image hidden at the end of the maze (default: exit.jpg next to this script)")
    ap.add_argument("-o", "--output", default="maze.zip")
    ap.add_argument("--dump-rooms", metavar="DIR", help="also write every room file (for testing)")
    a = ap.parse_args()
    layout = json.load(open(a.layout)); treasure = open(a.image, "rb").read()
    # the image is always called this inside the maze, whatever file was passed in
    tname = layout.get("image_name", layout.get("treasure_name", "exit.jpg"))
    for spec in layout["rooms"].values():                 # "image": true marks the room that holds it
        if spec.get("image"): spec["treasure"] = True
    if not any(spec.get("treasure") for spec in layout["rooms"].values()):
        sys.exit('No room holds the image: add "image": true to one room in the layout.')
    try:
        maze = Maze(layout, tname, treasure)
    except SizeError as e:
        sys.exit(f"Doesn't fit: {e.what} (over by about {e.over} bytes). "
                 f"The image is {len(treasure)} bytes; use a smaller image or fewer doors.")
    rooms = maze.files()
    open(a.output, "wb").write(rooms[maze.start])
    spare = WINDOW - max(maze.c + maze.tlen[t] + 5 + 60 for _, t in maze.doors)
    print(f"{a.output}: {len(rooms[maze.start]):,} bytes, {len(maze.names)} rooms, "
          f"{len(maze.doors)} distinct doors, {tname} is {len(treasure):,} bytes, "
          f"room left for ~{max(spare, 0):,} more image bytes")
    if a.dump_rooms:
        os.makedirs(a.dump_rooms, exist_ok=True)
        for r, data in rooms.items(): open(os.path.join(a.dump_rooms, r + ".zip"), "wb").write(data)

if __name__ == "__main__":
    main()
