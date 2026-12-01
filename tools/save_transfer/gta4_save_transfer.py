#!/usr/bin/env python3
"""
Move GTA IV saves between an Xbox 360 and Liberty Recompiled (Android or PC).

The Xbox 360 keeps every save slot in an STFS "CON" package, e.g.
    Content/E0000XXXXXXXXXXX/545407F2/00000001/SGTA400
The recomp keeps the same slot as a loose folder plus a small header file:
    saves/<XUID>/545407F2/00000001/SGTA400/SGTA400
    saves/<XUID>/545407F2/Headers/00000001/SGTA400.header
where <XUID> is the per-install identity stored in saves/liberty_live_identity.bin.

The save data inside is the same file on both sides (the recomp runs the console
game's own code), so the conversion only repacks it.

  info    <package>                       show what a CON package holds
  import  <package> <saves_dir>           install a 360 save slot into the recomp
  export  <saves_dir> <slot> <out>        build a CON package from a recomp slot
  achievements <profile> <saves_dir> <out>
                                          copy the recomp's unlocked achievements
                                          into a 360 profile package

The profile package is Content/<profile>/FFFE07D1/00010000/<profile>. Each
achievement unlocked in the recomp (saves/achievements/545407F2.toml) that the
profile lacks is marked unlocked the way the console records an offline unlock,
with the recomp's unlock time, and the GTA IV and profile gamerscore totals are
updated. Like export, the result is rehashed but must be Rehash & Resigned.

Export reuses a 360 package of the same profile as a template (kept automatically
by import in saves/xbox360/), so the profile ID, console ID and thumbnail stay
the console's. The package is rehashed but NOT re-signed: the console only
accepts it after "Rehash & Resign" in Horizon / Velocity (or on a console that
skips signature checks). This tool never needs or handles console keys.

The Android launcher (SaveTransfer.java) implements the same steps; keep the two
in sync.
"""

import argparse
import datetime
import hashlib
import os
import shutil
import struct
import sys
import tempfile

GTA4_TITLE_ID = 0x545407F2
SAVED_GAME = 0x00000001
BLOCK = 0x1000
BPH0 = 0xAA            # hashes per table
BPH1 = BPH0 * BPH0
END_OF_CHAIN = 0xFFFFFF
IDENTITY_FILE = "liberty_live_identity.bin"
IDENTITY_MAGIC = b"LBRLIVE\0"
TEMPLATE_DIR = "xbox360"
HEADER_SIZE = 0x148    # XCONTENT_AGGREGATE_DATA
DEVICE_HDD = 1

# CON header offsets
OFF_HEADER_HASH = 0x32C
OFF_HEADER_SIZE = 0x340
OFF_CONTENT_TYPE = 0x344
OFF_TITLE_ID = 0x360
OFF_CONSOLE_ID = 0x36C
OFF_PROFILE_ID = 0x371
OFF_VOLUME = 0x379
OFF_DISPLAY_NAME = 0x411
OFF_THUMB_SIZE = 0x1712
OFF_THUMB = 0x171A


class StfsError(Exception):
    pass


def u24le(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16)


def put_u24le(b, o, v):
    b[o:o + 3] = bytes((v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF))


class Layout:
    """Block placement of an STFS volume (same math as rexglue / Xenia)."""

    def __init__(self, header_size, read_only):
        self.base = (header_size + BLOCK - 1) & ~(BLOCK - 1)
        self.per_table = 1 if read_only else 2
        self.step0 = BPH0 + self.per_table
        self.step1 = BPH1 + (BPH0 + 1) * self.per_table

    def data_block(self, idx):
        base, block = BPH0, idx
        for _ in range(3):
            block += ((idx + base) // base) * self.per_table
            if idx < base:
                break
            base *= BPH0
        return block

    def hash_block(self, idx, level):
        if level == 0:
            if idx < BPH0:
                return 0
            b = (idx // BPH0) * self.step0 + ((idx // BPH1) + 1) * self.per_table
            return b if idx < BPH1 else b + self.per_table
        if level == 1:
            if idx < BPH1:
                return self.step0
            return (idx // BPH1) * self.step1 + self.per_table
        return self.step1

    def offset(self, physical_block):
        return self.base + physical_block * BLOCK


class ConPackage:
    def __init__(self, data):
        self.data = bytes(data)
        d = self.data
        if len(d) < 0xA000 or d[0:4] not in (b"CON ", b"LIVE", b"PIRS"):
            raise StfsError("not an Xbox 360 content package")
        self.magic = d[0:4]
        self.header_size = struct.unpack_from(">I", d, OFF_HEADER_SIZE)[0]
        self.content_type = struct.unpack_from(">I", d, OFF_CONTENT_TYPE)[0]
        self.title_id = struct.unpack_from(">I", d, OFF_TITLE_ID)[0]
        self.console_id = d[OFF_CONSOLE_ID:OFF_CONSOLE_ID + 5]
        self.profile_id = struct.unpack_from(">Q", d, OFF_PROFILE_ID)[0]
        v = OFF_VOLUME
        if d[v] != 0x24:
            raise StfsError("package is not STFS")
        self.flags = d[v + 2]
        self.read_only = bool(self.flags & 1)
        self.root_active = bool(self.flags & 2)
        self.table_count = struct.unpack_from("<H", d, v + 3)[0]
        self.table_block = u24le(d, v + 5)
        self.total_blocks, self.free_blocks = struct.unpack_from(">II", d, v + 0x1C)
        self.display_name = d[OFF_DISPLAY_NAME:OFF_DISPLAY_NAME + 0x100].decode(
            "utf-16-be", "replace").split("\0")[0]
        self.layout = Layout(self.header_size, self.read_only)

    # -- reading
    def _entry(self, physical, record):
        o = self.layout.offset(physical) + record * 0x18
        if o + 0x18 > len(self.data):
            raise StfsError("hash table beyond end of package")
        return self.data[o:o + 0x14], struct.unpack_from(">I", self.data, o + 0x14)[0]

    def block_hash(self, idx):
        L = self.layout
        second = 1 if (self.root_active and not self.read_only) else 0
        if not self.read_only and self.total_blocks > BPH0:
            if self.total_blocks > BPH1:
                _, info = self._entry(L.hash_block(idx, 2) + second, (idx // BPH1) % BPH0)
                second = 1 if info & 0x40000000 else 0
            _, info = self._entry(L.hash_block(idx, 1) + second, (idx // BPH0) % BPH0)
            second = 1 if info & 0x40000000 else 0
        return self._entry(L.hash_block(idx, 0) + second, idx % BPH0)

    def _block(self, idx):
        o = self.layout.offset(self.layout.data_block(idx))
        return self.data[o:o + BLOCK]

    def entries(self):
        out, idx = [], self.table_block
        for _ in range(self.table_count):
            block = self._block(idx)
            for m in range(BLOCK // 0x40):
                raw = block[m * 0x40:(m + 1) * 0x40]
                if len(raw) < 0x40 or raw[0] == 0:
                    break
                out.append({
                    "name": raw[:raw[0x28] & 0x3F].decode("latin-1"),
                    "dir": bool(raw[0x28] & 0x80),
                    "blocks": u24le(raw, 0x2C),
                    "start": u24le(raw, 0x2F),
                    "parent": struct.unpack_from(">H", raw, 0x32)[0],
                    "size": struct.unpack_from(">I", raw, 0x34)[0],
                    "updated": struct.unpack_from(">I", raw, 0x38)[0],
                    "raw": raw,
                })
            _, info = self.block_hash(idx)
            idx = info & 0xFFFFFF
            if idx == END_OF_CHAIN:
                break
        return out

    def read(self, entry):
        out = bytearray()
        idx, left, seen = entry["start"], entry["size"], 0
        while left > 0:
            if idx == END_OF_CHAIN or seen > entry["blocks"]:
                raise StfsError("broken block chain for " + entry["name"])
            sha, info = self.block_hash(idx)
            block = self._block(idx)
            if hashlib.sha1(block).digest() != sha:
                raise StfsError("hash mismatch in " + entry["name"] + " (damaged package)")
            n = min(BLOCK, left)
            out += block[:n]
            left -= n
            seen += 1
            idx = info & 0xFFFFFF
        return bytes(out)

    # -- in-place rewrite (same size), rehashed; mirrors Package.rewrite
    def _top_level(self):
        return 2 if self.total_blocks > BPH1 else 1 if self.total_blocks > BPH0 else 0

    def _active_table(self, idx, level, data):
        L = self.layout
        second = 1 if (self.root_active and not self.read_only) else 0
        for lv in range(self._top_level(), level, -1):
            record = ((idx // BPH1) if lv == 2 else (idx // BPH0)) % BPH0
            o = L.offset(L.hash_block(idx, lv) + second) + record * 0x18
            info = struct.unpack_from(">I", data, o + 0x14)[0]
            second = 1 if (not self.read_only and info & 0x40000000) else 0
        return L.hash_block(idx, level) + second

    def rewrite(self, entry, payload):
        """A copy of the package with entry's contents replaced (same size), rehashed."""
        if len(payload) != entry["size"]:
            raise StfsError("internal error: size change")
        L, d = self.layout, bytearray(self.data)

        def put(table, record, src_off):
            o = L.offset(table) + record * 0x18
            d[o:o + 20] = hashlib.sha1(d[src_off:src_off + BLOCK]).digest()

        idx, done, seen = entry["start"], 0, 0
        while done < entry["size"]:
            if idx == END_OF_CHAIN or seen > entry["blocks"]:
                raise StfsError("broken block chain for " + entry["name"])
            _, info = self.block_hash(idx)
            o = L.offset(L.data_block(idx))
            n = min(BLOCK, entry["size"] - done)
            d[o:o + n] = payload[done:done + n]
            t0 = self._active_table(idx, 0, d)
            put(t0, idx % BPH0, o)
            if self._top_level() >= 1:
                t1 = self._active_table(idx, 1, d)
                put(t1, (idx // BPH0) % BPH0, L.offset(t0))
                if self._top_level() >= 2:
                    put(self._active_table(idx, 2, d), (idx // BPH1) % BPH0, L.offset(t1))
            done += n
            seen += 1
            idx = info & 0xFFFFFF
        top = L.offset(self._active_table(0, self._top_level(), d))
        d[OFF_VOLUME + 8:OFF_VOLUME + 28] = hashlib.sha1(d[top:top + BLOCK]).digest()
        d[OFF_HEADER_HASH:OFF_HEADER_HASH + 20] = hashlib.sha1(d[OFF_CONTENT_TYPE:L.base]).digest()
        return bytes(d)

    def thumbnail(self):
        size = struct.unpack_from(">I", self.data, OFF_THUMB_SIZE)[0]
        if 0 < size <= 0x4000:
            return self.data[OFF_THUMB:OFF_THUMB + size]
        return b""


def build_con(template, name, payload):
    """A new single-file CON package with the template's header (profile, console,
    thumbnail, title) holding `payload` as file `name`. Rehashed, not re-signed."""
    if len(name) > 40:
        raise StfsError("file name too long")
    file_blocks = (len(payload) + BLOCK - 1) // BLOCK
    total = 1 + file_blocks                  # block 0 = file table
    if total > BPH1:
        raise StfsError("save too large")
    header_size = template.header_size
    layout = Layout(header_size, read_only=False)

    phys_max = layout.data_block(total - 1)
    for g in range((total + BPH0 - 1) // BPH0):
        phys_max = max(phys_max, layout.hash_block(g * BPH0, 0) + 1)
    if total > BPH0:
        phys_max = max(phys_max, layout.hash_block(0, 1) + 1)
    out = bytearray(layout.offset(phys_max + 1))
    out[:layout.base] = template.data[:layout.base]

    def put_block(idx, data):
        o = layout.offset(layout.data_block(idx))
        out[o:o + len(data)] = data

    # file table (block 0): one entry, copied from the template for its dates
    tmpl_entry = next((e for e in template.entries() if not e["dir"]), None)
    raw = bytearray(tmpl_entry["raw"] if tmpl_entry else bytes(0x40))
    raw[0:0x28] = name.encode("latin-1").ljust(0x28, b"\0")
    raw[0x28] = 0x40 | len(name)             # contiguous file
    put_u24le(raw, 0x29, file_blocks)
    put_u24le(raw, 0x2C, file_blocks)
    put_u24le(raw, 0x2F, 1)
    struct.pack_into(">H", raw, 0x32, 0xFFFF)
    struct.pack_into(">I", raw, 0x34, len(payload))
    table = bytearray(BLOCK)
    table[0:0x40] = raw
    put_block(0, table)
    for i in range(file_blocks):
        put_block(1 + i, payload[i * BLOCK:(i + 1) * BLOCK])

    # level 0 tables (both copies identical, active index 0)
    l0_tables = []
    for g in range((total + BPH0 - 1) // BPH0):
        t = bytearray(BLOCK)
        for r in range(BPH0):
            idx = g * BPH0 + r
            if idx >= total:
                break
            o = layout.offset(layout.data_block(idx))
            nxt = END_OF_CHAIN if idx in (0, total - 1) else idx + 1
            t[r * 0x18:r * 0x18 + 0x14] = hashlib.sha1(out[o:o + BLOCK]).digest()
            struct.pack_into(">I", t, r * 0x18 + 0x14, 0xC0000000 | nxt)
        l0_tables.append(bytes(t))
        p = layout.hash_block(g * BPH0, 0)
        for copy in range(2):
            o = layout.offset(p + copy)
            out[o:o + BLOCK] = t
    top = l0_tables[0]
    if total > BPH0:
        t = bytearray(BLOCK)
        for g, l0 in enumerate(l0_tables):
            t[g * 0x18:g * 0x18 + 0x14] = hashlib.sha1(l0).digest()
            struct.pack_into(">I", t, g * 0x18 + 0x14, 0x80000000)
        p = layout.hash_block(0, 1)
        for copy in range(2):
            o = layout.offset(p + copy)
            out[o:o + BLOCK] = t
        top = bytes(t)

    v = OFF_VOLUME
    out[v + 2] = 0                           # writable format, root index 0
    struct.pack_into("<H", out, v + 3, 1)
    put_u24le(out, v + 5, 0)
    out[v + 8:v + 0x1C] = hashlib.sha1(top).digest()
    struct.pack_into(">II", out, v + 0x1C, total, 0)
    out[OFF_HEADER_HASH:OFF_HEADER_HASH + 0x14] = hashlib.sha1(
        out[OFF_CONTENT_TYPE:layout.base]).digest()
    return bytes(out)


# ---------------------------------------------------------------- recomp side

def read_identity_xuid(saves_dir):
    path = os.path.join(saves_dir, IDENTITY_FILE)
    try:
        with open(path, "rb") as f:
            d = f.read()
    except OSError:
        raise SystemExit(
            f"{path} not found. Start the game once (to the main menu) so it creates "
            "its player identity, then import again.")
    if len(d) < 24 or d[:8] != IDENTITY_MAGIC:
        raise SystemExit(f"{path} is not a Liberty Recompiled identity file")
    return struct.unpack_from("<Q", d, 16)[0]


def slot_paths(saves_dir, xuid, slot):
    title = os.path.join(saves_dir, f"{xuid:016X}", f"{GTA4_TITLE_ID:08X}")
    return (os.path.join(title, f"{SAVED_GAME:08X}", slot),
            os.path.join(title, "Headers", f"{SAVED_GAME:08X}", slot + ".header"))


def menu_name(display_name, updated):
    """The name the game's Load Game menu shows.

    GTA IV skips a save whose header has no display name, and packages copied
    off a 360 often have an empty one, so make one in the game's own
    "name - MM/dd/yy HH:mm:ss" form from the time the 360 wrote the save.
    """
    if display_name.strip():
        return display_name
    when = datetime.datetime.now()
    date, time = updated >> 16, updated & 0xFFFF
    try:
        if updated:
            when = datetime.datetime(1980 + (date >> 9), (date >> 5) & 15, date & 31,
                                     time >> 11, (time >> 5) & 63, (time & 31) * 2)
    except ValueError:
        pass
    return "Xbox 360 save - " + when.strftime("%m/%d/%y %H:%M:%S")


def content_header(slot, display_name):
    h = bytearray(HEADER_SIZE)
    struct.pack_into(">II", h, 0, DEVICE_HDD, SAVED_GAME)
    name16 = display_name[:127].encode("utf-16-be")
    h[8:8 + len(name16)] = name16
    h[0x108:0x108 + len(slot)] = slot.encode("latin-1")
    # XCONTENT_DATA is 0x134 bytes; the 8-byte aligned xuid follows at 0x138.
    # The game writes 0 there (the folder already names the player); so do we.
    struct.pack_into(">Q", h, 0x138, 0)
    struct.pack_into(">I", h, 0x140, GTA4_TITLE_ID)
    return bytes(h)


def valid_slot(name):
    return 0 < len(name) <= 40 and all(c.isalnum() or c in "_-." for c in name) \
        and not name.startswith(".")


def cmd_info(args):
    pkg = ConPackage(open(args.package, "rb").read())
    print(f"type {pkg.magic.decode()}  content {pkg.content_type:08X}  title {pkg.title_id:08X}")
    print(f"profile {pkg.profile_id:016X}  console {pkg.console_id.hex().upper()}")
    print(f"display name {pkg.display_name!r}  blocks {pkg.total_blocks} (+{pkg.free_blocks} free)")
    for e in pkg.entries():
        kind = "dir " if e["dir"] else "file"
        print(f"  {kind} {e['name']:<24} {e['size']:>10} bytes")
    for e in pkg.entries():
        if not e["dir"]:
            pkg.read(e)
    print("all block hashes OK")


def cmd_import(args):
    data = open(args.package, "rb").read()
    pkg = ConPackage(data)
    if pkg.title_id != GTA4_TITLE_ID or pkg.content_type != SAVED_GAME:
        raise SystemExit(f"not a GTA IV save (title {pkg.title_id:08X}, "
                         f"content {pkg.content_type:08X})")
    files = [e for e in pkg.entries() if not e["dir"]]
    if len(files) != 1 or not valid_slot(files[0]["name"]):
        raise SystemExit("unexpected package contents: " + ", ".join(e["name"] for e in files))
    slot = files[0]["name"]
    payload = pkg.read(files[0])
    xuid = int(args.xuid, 16) if args.xuid else read_identity_xuid(args.saves_dir)
    folder, header = slot_paths(args.saves_dir, xuid, slot)

    if os.path.exists(folder) or os.path.exists(header):
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = os.path.join(args.saves_dir, "backup", stamp)
        os.makedirs(backup, exist_ok=True)
        if os.path.exists(folder):
            shutil.move(folder, os.path.join(backup, slot))
        if os.path.exists(header):
            shutil.move(header, os.path.join(backup, slot + ".header"))
        print(f"previous {slot} moved to {backup}")

    os.makedirs(os.path.dirname(folder), exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".import-", dir=os.path.dirname(folder))
    with open(os.path.join(staging, slot), "wb") as f:
        f.write(payload)
    thumb = pkg.thumbnail()
    if thumb:
        with open(os.path.join(staging, "__thumbnail.png"), "wb") as f:
            f.write(thumb)
    os.replace(staging, folder)
    os.makedirs(os.path.dirname(header), exist_ok=True)
    with open(header, "wb") as f:
        f.write(content_header(slot, menu_name(pkg.display_name, files[0]["updated"])))

    templates = os.path.join(args.saves_dir, TEMPLATE_DIR)
    os.makedirs(templates, exist_ok=True)
    with open(os.path.join(templates, f"{pkg.profile_id:016X}_{slot}.con"), "wb") as f:
        f.write(data)
    print(f"imported {slot} ({len(payload)} bytes) for player {xuid:016X}")


# Profile packages and their XDBF ("GPD") records
PROFILE = 0x00010000
DASHBOARD_TITLE_ID = 0xFFFE07D1
GPD_ACHIEVEMENT, GPD_SETTING, GPD_TITLE = 1, 3, 4
ACHIEVEMENT_UNLOCKED = 0x00020000
ACHIEVEMENT_EDITED = 0x00100000
SETTING_GAMERCARD_CRED = 0x10040006
SETTING_TITLE_CRED_EARNED = 0x10040038
SETTING_TITLE_ACHIEVEMENTS_EARNED = 0x10040039


def gpd_entries(gpd, name):
    if len(gpd) < 0x18 or gpd[:4] != b"XDBF":
        raise StfsError(name + " is damaged")
    _, _, table_len, count, free_len, _ = struct.unpack_from(">6I", gpd, 0)
    start = 0x18 + table_len * 18 + free_len * 8
    if count > table_len or start > len(gpd):
        raise StfsError(name + " is damaged")
    out = []
    for i in range(count):
        ns, id_, off, ln = struct.unpack_from(">HQII", gpd, 0x18 + i * 18)
        if start + off + ln > len(gpd):
            raise StfsError(name + " is damaged")
        out.append((ns, id_, start + off, ln))
    return out


def int_setting(gpd, entries, setting):
    for ns, id_, off, ln in entries:
        if (ns == GPD_SETTING and id_ == setting and ln >= 0x14
                and struct.unpack_from(">I", gpd, off)[0] == setting and gpd[off + 8] == 1):
            return off + 0x10
    return -1


def read_unlocked_achievements(saves_dir):
    path = os.path.join(saves_dir, "achievements", f"{GTA4_TITLE_ID:08X}.toml")
    out, current = {}, None
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line.startswith("[unlocked.") and line.endswith("]"):
            try:
                current = int(line[10:-1])
                out[current] = 0
            except ValueError:
                current = None
        elif current is not None and line.startswith("filetime"):
            try:
                out[current] = int(line.split("=", 1)[1])
            except (IndexError, ValueError):
                pass
    return out


def _add32(buf, off, delta):
    struct.pack_into(">I", buf, off, (struct.unpack_from(">I", buf, off)[0] + delta) & 0xFFFFFFFF)


def export_profile(pkg, unlocked):
    """(data or None, added, gamerscore, already_there); mirrors SaveTransfer.exportProfile."""
    if pkg.title_id != DASHBOARD_TITLE_ID or pkg.content_type != PROFILE:
        raise StfsError("not a profile package")
    files = {e["name"].upper(): e for e in pkg.entries() if not e["dir"]}
    t_entry = files.get(f"{GTA4_TITLE_ID:08X}.GPD")
    d_entry = files.get(f"{DASHBOARD_TITLE_ID:08X}.GPD")
    if not t_entry or not d_entry:
        raise StfsError("this profile has never played GTA IV on the 360")
    title, dash = bytearray(pkg.read(t_entry)), bytearray(pkg.read(d_entry))
    t_list, d_list = gpd_entries(title, "545407F2.gpd"), gpd_entries(dash, "FFFE07D1.gpd")
    added = score = already = 0
    for aid, when in sorted(unlocked.items()):
        for ns, id_, off, ln in t_list:
            if ns != GPD_ACHIEVEMENT or id_ != aid or ln < 0x1C:
                continue
            if struct.unpack_from(">I", title, off + 4)[0] != aid:
                raise StfsError("545407F2.gpd is damaged")
            flags = struct.unpack_from(">I", title, off + 0x10)[0]
            if flags & ACHIEVEMENT_UNLOCKED:
                already += 1
                continue
            if not when:
                now = datetime.datetime.now(datetime.timezone.utc).timestamp()
                when = int(now * 10**7) + 116444736000000000
            struct.pack_into(">IQ", title, off + 0x10,
                             flags | ACHIEVEMENT_UNLOCKED | ACHIEVEMENT_EDITED, when)
            added += 1
            score += struct.unpack_from(">I", title, off + 0x0C)[0]
    if not added:
        return None, 0, 0, already
    t_cred = int_setting(title, t_list, SETTING_TITLE_CRED_EARNED)
    t_count = int_setting(title, t_list, SETTING_TITLE_ACHIEVEMENTS_EARNED)
    cred = int_setting(dash, d_list, SETTING_GAMERCARD_CRED)
    if min(t_cred, t_count, cred) < 0:
        raise StfsError("unexpected profile layout (gamerscore settings missing)")
    _add32(title, t_cred, score)
    _add32(title, t_count, added)
    _add32(dash, cred, score)
    rec = [off for ns, id_, off, ln in d_list
           if ns == GPD_TITLE and ln >= 0x28 and struct.unpack_from(">I", dash, off)[0] == GTA4_TITLE_ID]
    if not rec:
        raise StfsError("this profile has never played GTA IV on the 360")
    r = rec[-1]
    _add32(dash, r + 0x08, added)
    _add32(dash, r + 0x10, score)
    struct.pack_into(">H", dash, r + 0x14,
                     (struct.unpack_from(">H", dash, r + 0x14)[0] + added) & 0xFFFF)
    out = pkg.rewrite(t_entry, bytes(title))
    out = ConPackage(out).rewrite(d_entry, bytes(dash))
    return out, added, score, already


def cmd_achievements(args):
    pkg = ConPackage(open(args.profile, "rb").read())
    data, added, score, already = export_profile(pkg, read_unlocked_achievements(args.saves_dir))
    if data is None:
        print(f"nothing to add: the profile already has the {already} achievement(s) unlocked here")
        return
    with open(args.out, "wb") as f:
        f.write(data)
    print(f"wrote {args.out}: {added} achievement(s), +{score} gamerscore "
          f"({already} already on the profile). Rehash & Resign it before copying it to the 360.")


def find_template(saves_dir, slot):
    d = os.path.join(saves_dir, TEMPLATE_DIR)
    names = sorted(os.listdir(d)) if os.path.isdir(d) else []
    exact = [n for n in names if n.endswith("_" + slot + ".con")]
    pick = exact or [n for n in names if n.endswith(".con") and not n.startswith("PROFILE_")]
    return os.path.join(d, pick[0]) if pick else None


def cmd_export(args):
    slot = args.slot
    if not valid_slot(slot):
        raise SystemExit("bad slot name")
    xuid = int(args.xuid, 16) if args.xuid else read_identity_xuid(args.saves_dir)
    folder, _ = slot_paths(args.saves_dir, xuid, slot)
    path = os.path.join(folder, slot)
    if not os.path.isfile(path):
        raise SystemExit(f"no save {slot} at {path}")
    template_path = args.template or find_template(args.saves_dir, slot)
    if not template_path:
        raise SystemExit("no Xbox 360 template package. Pass --template with any GTA IV "
                         "save package from the same 360 profile.")
    template = ConPackage(open(template_path, "rb").read())
    if template.title_id != GTA4_TITLE_ID or template.content_type != SAVED_GAME:
        raise SystemExit("template is not a GTA IV save package")
    out = build_con(template, slot, open(path, "rb").read())
    with open(args.out, "wb") as f:
        f.write(out)
    print(f"wrote {args.out} for profile {template.profile_id:016X}. "
          "Rehash & Resign it in Horizon/Velocity before copying it to the 360.")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("info"); a.add_argument("package"); a.set_defaults(fn=cmd_info)
    a = sub.add_parser("import"); a.add_argument("package"); a.add_argument("saves_dir")
    a.add_argument("--xuid", help="override the player XUID (hex)"); a.set_defaults(fn=cmd_import)
    a = sub.add_parser("export"); a.add_argument("saves_dir"); a.add_argument("slot")
    a.add_argument("out"); a.add_argument("--template"); a.add_argument("--xuid")
    a.set_defaults(fn=cmd_export)
    a = sub.add_parser("achievements"); a.add_argument("profile"); a.add_argument("saves_dir")
    a.add_argument("out"); a.set_defaults(fn=cmd_achievements)
    args = p.parse_args()
    try:
        args.fn(args)
    except StfsError as e:
        raise SystemExit("error: " + str(e))


if __name__ == "__main__":
    main()
