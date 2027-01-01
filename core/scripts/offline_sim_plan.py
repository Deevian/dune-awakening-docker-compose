#!/usr/bin/env python3
"""Work out how offline_sim.so hooks this game build (offline base catch-up).

Single-player ships an offline base simulation: when a base loads, it runs
forward for the time nobody simulated it (generator fuel, windtrap water,
crafting queues; decay does not advance). On a dedicated server it never runs:

  * three places return early when GetNetMode() == NM_DedicatedServer: the
    "base finished loading" handler (before it fetches the saved data) and the
    two simulation entry points (fuel/water, crafting);
  * the Postgres backend's GetLastFuelUpdateData / SetLastFuelUpdateData are
    empty stubs (single-player keeps that data in SQLite, a backend the
    dedicated server doesn't have). The stub reports "found" with zero
    timestamps, so simply removing the load gate would simulate ~56 years.

offline_sim.so (loaded into every map server with LD_PRELOAD) removes the
three jumps in memory and replaces the two stubs with a real table. This
script finds everything it needs *by meaning*, never by fixed address, and
writes a plan; if anything is not the expected shape it writes nothing and the
maps run stock. Every location is verified again byte for byte by the library.

Usage: offline_sim_plan.py BINARY PLAN_OUT     (exit 0 plan written,
       2 unexpected code shape -> PLAN_OUT removed, 1 error)

How each piece is found:
  cvar flag   the UTF-16 name dw.SingleplayerOfflineSimEnabled -> the
              `lea rsi` that registers it -> the `lea rdx` passing its bool
  sim gates   each `cmp byte ptr [rip+flag], 1` (exactly 2) is preceded by an
              inlined IsNetMode(NM_DedicatedServer) - three exits: driver name
              None, driver name GameNetDriver (both folded to "dedicated" in
              this server-only build), `call GetNetMode; cmp eax,1` - then the
              client test (`cmp eax,2; jg`). All three exits are removed.
  sim entry   the function holding the first check (fuel/water + crafting)
  callback    the caller of the sim entry that first stores the fetched
              timestamps into the base (`mov [r12+0xf58]`, `mov [r12+0xf60]`)
              and reads them from the fetch result (+0x50 found, +0x58, +0x60)
  load gate   the callback is stored (lea) by one function W; W's caller is the
              load handler; the IsNetMode(NM_DedicatedServer) check before the
              call to W (same three exits) is the gate
  hook        in the callback, the 8 bytes that load the task and point rdi at its
              error slot right before the "did the fetch fail?" call (the stub
              fails with "not implemented"); offline_sim.so jumps from there to a
              trampoline that replays them, then clears the error and fills in
              the result when the base has saved data
  stubs       vtable `_ZTV28FTotemDatabaseInterfacePgsql`; the entries whose
              functions reference the ::GetLastFuelUpdateData /
              ::SetLastFuelUpdateData source-location records
"""
from __future__ import annotations

import bisect
import hashlib
import mmap
import os
import re
import struct
import sys
from array import array

CVAR = "dw.SingleplayerOfflineSimEnabled"
VTABLE_SYM = "_ZTV28FTotemDatabaseInterfacePgsql"
PLAN_VERSION = 4


class Shape(Exception):
    """The code does not look like what this was written for."""


class Elf:
    def __init__(self, data: bytes):
        if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
            raise Shape("not a 64-bit little-endian ELF file")
        self.d = data
        shoff, = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
        hdrs = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize) for i in range(shnum)]
        strtab = hdrs[shstrndx][4]
        self.sec = {}
        for h in hdrs:
            name = data[strtab + h[0]:data.find(b"\0", strtab + h[0])].decode()
            self.sec[name] = (h[3], h[4], h[5])  # addr, offset, size
        for need in (".text", ".rodata", ".rela.dyn", ".dynsym", ".dynstr", ".eh_frame_hdr", ".data.rel.ro"):
            if need not in self.sec:
                raise Shape(f"no {need} section")
        self.ta, self.to, self.ts = self.sec[".text"]
        self._starts = None
        self._rel = None

    # -- address <-> file offset ---------------------------------------------
    def off(self, va: int) -> int:
        for a, o, s in self.sec.values():
            if a and a <= va < a + s:
                return va - a + o
        raise Shape(f"address {va:#x} is in no section")

    def va(self, off: int) -> int:
        for a, o, s in self.sec.values():
            if a and o <= off < o + s:
                return off - o + a
        raise Shape(f"offset {off:#x} is in no section")

    def text_bytes(self, va: int, n: int) -> bytes:
        return self.d[self.off(va):self.off(va) + n]

    # -- scanning ------------------------------------------------------------
    def rip_refs(self, prefix: bytes, targets, tail: bytes = b"", lo=None, hi=None):
        """(va, target) for `prefix <disp32> tail` in .text whose RIP operand hits a target.

        prefix is a regex; the operand is relative to the end of the whole match."""
        targets = set(targets)
        lo = self.ta if lo is None else lo
        hi = self.ta + self.ts if hi is None else hi
        pat = re.compile(prefix + b"(....)" + re.escape(tail), re.DOTALL)
        base = self.to - self.ta
        for m in pat.finditer(self.d, lo + base, hi + base):
            at = m.start() - base
            dest = m.end() - base + struct.unpack("<i", m.group(1))[0]
            if dest in targets:
                yield at, dest

    def calls_to(self, target: int, lo=None, hi=None):
        return [at for at, _ in self.rip_refs(b"\xe8", [target], lo=lo, hi=hi)]

    # -- function bounds from .eh_frame_hdr ------------------------------------
    def func(self, va: int) -> tuple[int, int]:
        a, o, _ = self.sec[".eh_frame_hdr"]
        if self._starts is None:
            ver, _, _, tbl_enc = self.d[o:o + 4]
            if ver != 1 or tbl_enc != 0x3B:
                raise Shape("unexpected .eh_frame_hdr encoding")
            count, = struct.unpack_from("<I", self.d, o + 8)
            raw = array("i")
            raw.frombytes(self.d[o + 12:o + 12 + count * 8])
            if sys.byteorder != "little":
                raw.byteswap()
            self._starts = [raw[i] + a for i in range(0, len(raw), 2)]
            self._fdes = [raw[i] + a for i in range(1, len(raw), 2)]
        i = bisect.bisect_right(self._starts, va) - 1
        if i < 0:
            raise Shape(f"no function at {va:#x}")
        fde = self.off(self._fdes[i])
        pc = self.va(fde + 8) + struct.unpack_from("<i", self.d, fde + 8)[0]
        rng, = struct.unpack_from("<I", self.d, fde + 12)
        if not pc <= va < pc + rng:
            raise Shape(f"no function bounds for {va:#x}")
        return pc, pc + rng

    # -- dynamic symbols and relocations -------------------------------------
    def dynsym(self, name: str) -> int:
        _, so, ss = self.sec[".dynsym"]
        _, to, _ = self.sec[".dynstr"]
        want = name.encode()
        for i in range(0, ss, 24):
            st_name, _, _, _, st_value, _ = struct.unpack_from("<IBBHQQ", self.d, so + i)
            if st_name and self.d[to + st_name:to + st_name + len(want) + 1] == want + b"\0":
                return st_value
        raise Shape(f"symbol {name} not exported")

    def relocs(self):
        if self._rel is None:
            _, o, s = self.sec[".rela.dyn"]
            raw = array("Q")
            raw.frombytes(self.d[o:o + s])
            if sys.byteorder != "little":
                raw.byteswap()
            self._rel = raw
        return self._rel

    def reloc_addend_at(self, va: int) -> int | None:
        r = self.relocs()
        for i in range(0, len(r), 3):
            if r[i] == va and (r[i + 1] & 0xFFFFFFFF) == 8:  # R_X86_64_RELATIVE
                return r[i + 2]
        return None

    def slots_pointing_to(self, target: int) -> list[int]:
        r = self.relocs()
        return [r[i] for i in range(0, len(r), 3) if r[i + 2] == target and (r[i + 1] & 0xFFFFFFFF) == 8]

    def find_string(self, s: str, enc: str) -> list[int]:
        a, o, size = self.sec[".rodata"]
        pat = re.compile(re.escape(s.encode(enc)))
        return [a + m.start() - o for m in pat.finditer(self.d, o, o + size)]


# call GetNetMode [; mov reg,reg] ; cmp eax,1 ; je short|near
GATE = re.compile(rb"\xe8(....)(?:[\x48\x4c]\x89.)?\x83\xf8\x01(\x74.|\x0f\x84....)", re.DOTALL)
CLIENT = re.compile(rb"\xe8(....)(?:[\x48\x4c]\x89.)?\x83\xf8\x02(\x7f.|\x0f\x8f....|\x77.|\x0f\x87....)", re.DOTALL)
NOP = {2: bytes.fromhex("6690"), 6: bytes.fromhex("660f1f440000")}
LEA_ANY = rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]"


def gate_before(e: Elf, lo: int, hi: int, getnetmode: int | None = None):
    """Last dedicated-server gate in [lo, hi): (jump va, jump bytes, GetNetMode va, call va)."""
    base = e.to - e.ta
    found = None
    for m in GATE.finditer(e.d, lo + base, hi + base):
        callee = m.start() - base + 5 + struct.unpack("<i", m.group(1))[0]
        if getnetmode is None or callee == getnetmode:
            found = (m.start(2) - base, m.group(2), callee, m.start() - base)
    return found


def jump_target(va: int, jb: bytes) -> int:
    if jb[0] == 0x74:
        return va + 2 + struct.unpack("<b", jb[1:2])[0]
    return va + 6 + struct.unpack("<i", jb[2:6])[0]


def dedicated_check(e: Elf, g) -> list:
    """All three exits of an inlined IsNetMode(NM_DedicatedServer).

    In this server-only build it compiles to
        mov r32, [actor+0x1d0]  ...  je EXIT     ; NetDriverName == None          -> "dedicated"
        ... cmp with FName 0x11a ... je EXIT     ; NetDriverName == GameNetDriver -> "dedicated"
        call GetNetMode ; cmp eax,1 ; je EXIT    ; any other driver
    (IsRunningDedicatedServer() is folded to true), so normal actors always take
    one of the first two. All three jumps must go.
    """
    jva, jb, _, call = g
    exit_ = jump_target(jva, jb)
    base = e.to - e.ta
    read = re.compile(rb"\x8b[\x80-\xbf]\x24?\xd0\x01\x00\x00")
    starts = [m.start() - base for m in read.finditer(e.d, call - 0x50 + base, call + base)]
    if not starts:
        raise Shape(f"dedicated-server check at {jva:#x}: no NetDriverName read in front")
    jumps = []
    for va in range(starts[-1], jva + 1):
        b = e.text_bytes(va, 6)
        if b[0] == 0x74 and jump_target(va, b[:2]) == exit_:
            jumps.append((va, b[:2]))
        elif b[:2] == b"\x0f\x84" and jump_target(va, b) == exit_:
            jumps.append((va, b))
    if len(jumps) != 3 or jumps[-1][0] != jva:
        raise Shape(f"dedicated-server check at {jva:#x}: {len(jumps)} exits, expected 3")
    return jumps


def fetch_sites(e: Elf, fn: int, body: bytes) -> list:
    """`mov task,[frame+d8]; lea rdi,[task+D]; call errcheck` followed by a read of
    byte [task+0x50] (and [task+0x58], [task+0x60]), any registers.

    The first two instructions (8-9 bytes, no RIP addressing) are what the library
    replays in its trampoline before filling in the result."""
    out = []
    mov = re.compile(rb"([\x48\x49\x4c\x4d])\x8b([\x40-\x7f])(.)", re.DOTALL)
    for m in mov.finditer(body):
        rex, modrm = m.group(1)[0], m.group(2)[0]
        if modrm & 7 == 4:
            continue  # SIB frame base: not replayable as-is by this pattern
        task = ((modrm >> 3) & 7) + (8 if rex & 4 else 0)
        lea = bytes([0x49 if task >= 8 else 0x48, 0x8D, 0x78 | (task & 7)]) + (b"\x24" if task & 7 == 4 else b"")
        i = m.end()
        if body[i:i + len(lea)] != lea:
            continue
        j = i + len(lea) + 1  # disp8
        if body[j:j + 1] != b"\xe8":
            continue
        lea_disp = body[j - 1]
        callee = fn + j + 5 + struct.unpack_from("<i", body, j + 1)[0]
        after = body[j + 5:j + 5 + 0x60]
        sib = b"\x24" if task & 7 == 4 else b""
        rexb = b"[\x45\x44]" if task >= 8 else b"[\x40-\x44]?"
        reads = [rexb + b"\x0f\xb6" + b"[" + b"".join(re.escape(bytes([0x40 | (r << 3) | (task & 7)])) for r in range(8)) + b"]" + re.escape(sib) + b"\x50"]
        for off in (0x58, 0x60):
            reads.append(b"[\x48-\x4f]\x8b[" + b"".join(re.escape(bytes([0x40 | (r << 3) | (task & 7)])) for r in range(8)) + b"]" + re.escape(sib) + re.escape(bytes([off])))
        if not all(re.search(r, after, re.DOTALL) for r in reads):
            continue
        out.append({"at": fn + m.start(), "bytes": body[m.start():j], "task_reg": task,
                    "lea_disp": lea_disp, "errcheck": callee})
    return out


def cvar_flag(e: Elf) -> int:
    names = e.find_string(CVAR + "\0", "utf-16-le")
    if len(names) != 1:
        raise Shape(f"{CVAR} name found {len(names)} times")
    regs = list(e.rip_refs(b"\x48\x8d\x35", names))
    if len(regs) != 1:
        raise Shape(f"{CVAR} registration found {len(regs)} times")
    at = regs[0][0] + 7
    window = e.text_bytes(at, 24)
    i = window.find(b"\x48\x8d\x15")
    if i < 0:
        raise Shape(f"{CVAR} registration passes no variable")
    return at + i + 7 + struct.unpack_from("<i", window, i + 3)[0]


def plan(e: Elf) -> dict:
    flag = cvar_flag(e)
    checks = [at for at, _ in e.rip_refs(b"\x80\x3d", [flag], b"\x01")]
    if len(checks) != 2:
        raise Shape(f"{CVAR} is checked {len(checks)} times, expected 2")
    patches, getnetmode = [], None
    for c in checks:
        g = gate_before(e, c - 0x80, c)
        base = e.to - e.ta
        cl = [m for m in CLIENT.finditer(e.d, c - 0x80 + base, c + base)]
        if not g or not cl:
            raise Shape(f"check at {c:#x} has no dedicated-server/client test in front")
        cl_callee = cl[-1].start() - base + 5 + struct.unpack("<i", cl[-1].group(1))[0]
        if g[2] != cl_callee or (getnetmode and g[2] != getnetmode):
            raise Shape(f"check at {c:#x}: net-mode tests call different functions")
        getnetmode = g[2]
        patches += dedicated_check(e, g)

    # sim entry -> callback -> W -> load handler -> load gate
    entry = e.func(min(checks))[0]
    callback = None
    for site in e.calls_to(entry):
        lo, hi = e.func(site)
        body = e.text_bytes(lo, hi - lo)
        if re.search(rb"\x49\x89[\x84\x8c\x94\x9c\xac\xb4\xbc]\x24\x58\x0f\x00\x00", body) and \
           re.search(rb"\x49\x89[\x84\x8c\x94\x9c\xac\xb4\xbc]\x24\x60\x0f\x00\x00", body) and \
           re.search(rb"[\x44\x45]\x0f\xb6.\x50", body) and b"\x58" in body:
            if callback is not None and callback[0] != lo:
                raise Shape("more than one fetch callback")
            callback = (lo, hi, body)
    if callback is None:
        raise Shape("fetch callback not found")
    cb, _, body = callback
    stores = [at for at, _ in e.rip_refs(LEA_ANY, [cb])]
    if len(stores) != 1:
        raise Shape(f"fetch callback stored {len(stores)} times")
    w, w_end = e.func(stores[0])
    # Hook sites: every copy of "load the finished task, check it for an error, read the
    # result". The callback has one (resumed later), and W has an inline copy for a task
    # that is already finished - which the Pgsql stub's always is.
    cb_sites = fetch_sites(e, cb, body)
    if len(cb_sites) != 1:
        raise Shape(f"fetch result read found {len(cb_sites)} times in the callback")
    errcheck = cb_sites[0]["errcheck"]
    w_sites = [s for s in fetch_sites(e, w, e.text_bytes(w, w_end - w)) if s["errcheck"] == errcheck]
    if len(w_sites) != 1:
        raise Shape(f"fetch result read found {len(w_sites)} times in the inline copy")
    hooks = cb_sites + w_sites
    if len({s["lea_disp"] for s in hooks}) != 1:
        raise Shape("the two fetch result reads address the error slot differently")
    lo, hi = e.func(errcheck)
    ebody = e.text_bytes(lo, hi - lo)
    if b"\x4c\x8b\x7f\x20\x4d\x85\xff" not in ebody[:0x20] or \
       b"\x48\x8b\x07\xff\x50\x08\x48\xc7\x43\x28\x00\x00\x00\x00" not in ebody:
        raise Shape("the fetch error check is not the expected shape")
    err_slot, err_extra = hooks[0]["lea_disp"] + 0x20, hooks[0]["lea_disp"] + 0x28
    wcalls = e.calls_to(w)
    if len(wcalls) != 1:
        raise Shape(f"callback registration called {len(wcalls)} times")
    hlo, _ = e.func(wcalls[0])
    g = gate_before(e, hlo, wcalls[0], getnetmode)
    if not g:
        raise Shape("load handler has no dedicated-server gate")
    patches += dedicated_check(e, g)

    # vtable stubs
    vt = e.dynsym(VTABLE_SYM)
    vptr = vt + 0x10
    want = {}
    for key, name in (("get", "::GetLastFuelUpdateData("), ("set", "::SetLastFuelUpdateData(")):
        strs = e.find_string(name, "ascii")
        starts = set()
        for s in strs:
            a, o, _ = e.sec[".rodata"]
            j = e.off(s)
            while j > o and e.d[j - 1] != 0:
                j -= 1
            starts.add(e.va(j))
        recs = [slot for s in starts for slot in e.slots_pointing_to(s)]
        if not recs:
            raise Shape(f"no source-location record for {name}")
        want[key] = recs
    slots = {}
    for i in range(2, 40):
        fn = e.reloc_addend_at(vptr + i * 8)
        if fn is None or not e.ta <= fn < e.ta + e.ts:
            continue
        lo, hi = e.func(fn)
        targets = {r - d for recs in want.values() for r in recs for d in range(0, 0x18, 8)}
        keys = set()
        for _, t in e.rip_refs(LEA_ANY, targets, lo=lo, hi=hi):
            # the function points just before its own record (records sit 0x18 apart;
            # neighbouring methods' records are not in `want`, so require a close hit)
            dist, key = min((r - t, k) for k, recs in want.items() for r in recs if r >= t)
            if dist <= 0x10:
                keys.add(key)
        for key in keys:
            slots.setdefault(key, []).append((i * 8, fn))
    for key in ("get", "set"):
        if len(slots.get(key, [])) != 1:
            raise Shape(f"{key} stub found in {len(slots.get(key, []))} vtable slots")
    (gslot, gfn), (sslot, sfn) = slots["get"][0], slots["set"][0]
    if gslot == sslot:
        raise Shape("get and set share a slot")

    return {
        "version": PLAN_VERSION,
        "vtable": VTABLE_SYM,
        "get_slot": gslot, "get_fn": gfn,
        "set_slot": sslot, "set_fn": sfn,
        "patches": [(va, orig.hex(), NOP[len(orig)].hex()) for va, orig in sorted(patches)],
        "result": (0x50, 0x58, 0x60),
        "hooks": [(h["at"], h["bytes"].hex(), h["task_reg"]) for h in hooks],
        "error": (err_slot, err_extra),
    }


def render(p: dict, build: str) -> str:
    lines = [f"# offline_sim plan v{p['version']} for build {build} (written by offline_sim_plan.py)",
             f"build={build}", f"vtable={p['vtable']}",
             f"get={p['get_slot']:#x}:{p['get_fn']:#x}", f"set={p['set_slot']:#x}:{p['set_fn']:#x}",
             "result=" + ":".join(f"{x:#x}" for x in p["result"]),
             "error={:#x}:{:#x}".format(*p["error"])]
    lines += ["hook={:#x}:{}:{}".format(*h) for h in p["hooks"]]
    lines += [f"patch={va:#x}:{orig}:{new}" for va, orig, new in p["patches"]]
    return "\n".join(lines) + "\n"


def build_id(data: bytes) -> str:
    """The GNU build ID (changes with every build); a hash of the whole file otherwise."""
    try:
        e = Elf(data)
        _, o, s = e.sec.get(".note.gnu.build-id", (0, 0, 0))
        if s:
            namesz, descsz, typ = struct.unpack_from("<III", data, o)
            if typ == 3:
                start = o + 12 + ((namesz + 3) & ~3)
                return data[start:start + descsz].hex()
    except Shape:
        pass
    return hashlib.sha1(data).hexdigest()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: offline_sim_plan.py BINARY PLAN_OUT", file=sys.stderr)
        return 1
    binary, out = argv
    with open(binary, "rb") as fh:  # mapped, not read: the file is ~400 MB
        data = mmap.mmap(fh.fileno(), 0, prot=mmap.PROT_READ)
    build = build_id(data)
    try:
        with open(out) as fh:
            old = fh.read()
            if f"build={build}\n" in old and f"plan v{PLAN_VERSION} " in old:
                print(f"offline base sim: plan for this game build already in place ({os.path.basename(out)})")
                return 0
    except FileNotFoundError:
        pass
    try:
        p = plan(Elf(data))
    except Shape as exc:
        try:
            os.remove(out)
        except FileNotFoundError:
            pass
        print(f"offline base sim: off, this game build is not the shape expected ({exc})", file=sys.stderr)
        return 2
    tmp = out + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(render(p, build))
    os.replace(tmp, out)
    print(f"offline base sim: plan written for build {build[:12]} "
          f"({len(p['patches'])} jumps removed, get slot {p['get_slot']:#x}, set slot {p['set_slot']:#x})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
