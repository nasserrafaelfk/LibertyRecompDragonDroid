package com.libertyrecomp;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Calendar;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * Moves GTA IV saves between an Xbox 360 and the game.
 *
 * <p>The console keeps each save slot in an STFS "CON" package
 * ({@code Content/<profile>/545407F2/00000001/SGTA400}). The game keeps the same
 * slot as a loose folder plus a small header, under the per-install player
 * identity (the XUID in {@code saves/liberty_live_identity.bin}):</p>
 * <pre>
 * saves/&lt;XUID&gt;/545407F2/00000001/SGTA400/SGTA400
 * saves/&lt;XUID&gt;/545407F2/Headers/00000001/SGTA400.header
 * </pre>
 * <p>The save data itself is the same file on both sides, so the conversion only
 * repacks it. Export rebuilds a package from a 360 package of the same profile
 * (kept by import in {@code saves/xbox360/}), which keeps the console's profile
 * and console IDs. The result is rehashed but not re-signed: the console accepts
 * it after "Rehash &amp; Resign" in Horizon or Velocity.</p>
 *
 * <p>{@code tools/save_transfer/gta4_save_transfer.py} implements the same steps
 * for a PC; keep the two in sync.</p>
 */
final class SaveTransfer {

    static final int GTA4_TITLE_ID = 0x545407F2;
    private static final int SAVED_GAME = 0x00000001;
    private static final int BLOCK = 0x1000;
    private static final int BPH0 = 0xAA;
    private static final int BPH1 = BPH0 * BPH0;
    private static final int END_OF_CHAIN = 0xFFFFFF;
    private static final int HEADER_SIZE = 0x148;   // XCONTENT_AGGREGATE_DATA
    private static final int DEVICE_HDD = 1;
    /** Largest package accepted; GTA IV saves are under 1 MB. */
    static final int MAX_PACKAGE_BYTES = 16 * 1024 * 1024;

    static final String IDENTITY_FILE = "liberty_live_identity.bin";
    private static final byte[] IDENTITY_MAGIC =
            {'L', 'B', 'R', 'L', 'I', 'V', 'E', 0};
    static final String TEMPLATE_DIR = "xbox360";

    private static final int OFF_HEADER_HASH = 0x32C;
    private static final int OFF_HEADER_SIZE = 0x340;
    private static final int OFF_CONTENT_TYPE = 0x344;
    private static final int OFF_TITLE_ID = 0x360;
    private static final int OFF_PROFILE_ID = 0x371;
    private static final int OFF_VOLUME = 0x379;
    private static final int OFF_DISPLAY_NAME = 0x411;
    private static final int OFF_THUMB_SIZE = 0x1712;
    private static final int OFF_THUMB = 0x171A;

    private SaveTransfer() {
    }

    /** A message for the user. */
    static final class TransferException extends IOException {
        TransferException(String message) {
            super(message);
        }
    }

    static final class ImportResult {
        String slot;
        long xuid;
        File backup;
        int bytes;
    }

    // ------------------------------------------------------------ STFS layout

    private static final class Layout {
        final int base;
        final int perTable;
        final int step0;
        final int step1;

        Layout(int headerSize, boolean readOnly) {
            base = (headerSize + BLOCK - 1) & ~(BLOCK - 1);
            perTable = readOnly ? 1 : 2;
            step0 = BPH0 + perTable;
            step1 = BPH1 + (BPH0 + 1) * perTable;
        }

        long dataBlock(long idx) {
            long base0 = BPH0;
            long block = idx;
            for (int i = 0; i < 3; ++i) {
                block += ((idx + base0) / base0) * perTable;
                if (idx < base0) break;
                base0 *= BPH0;
            }
            return block;
        }

        long hashBlock(long idx, int level) {
            if (level == 0) {
                if (idx < BPH0) return 0;
                long b = (idx / BPH0) * step0 + ((idx / BPH1) + 1) * perTable;
                return idx < BPH1 ? b : b + perTable;
            }
            if (level == 1) {
                if (idx < BPH1) return step0;
                return (idx / BPH1) * step1 + perTable;
            }
            return step1;
        }

        long offset(long physical) {
            return base + physical * BLOCK;
        }
    }

    private static final class Entry {
        String name;
        boolean directory;
        int blocks;
        int start;
        int size;
        /** Last write, as an STFS (FAT) date and time; 0 when unset. */
        int updated;
        byte[] raw;
    }

    /** A parsed Xbox 360 content package. */
    static final class Package {
        final byte[] data;
        final int headerSize;
        final int contentType;
        final int titleId;
        final long profileId;
        final boolean readOnly;
        final boolean rootActive;
        final int tableCount;
        final int tableBlock;
        final long totalBlocks;
        final String displayName;
        final Layout layout;

        Package(byte[] data) throws TransferException {
            this.data = data;
            if (data.length < 0xA000 || !(magic(data, "CON ") || magic(data, "LIVE")
                    || magic(data, "PIRS"))) {
                throw new TransferException("not an Xbox 360 save package");
            }
            headerSize = be32(data, OFF_HEADER_SIZE);
            contentType = be32(data, OFF_CONTENT_TYPE);
            titleId = be32(data, OFF_TITLE_ID);
            profileId = be64(data, OFF_PROFILE_ID);
            if ((data[OFF_VOLUME] & 0xFF) != 0x24) {
                throw new TransferException("unsupported package format (not STFS)");
            }
            int flags = data[OFF_VOLUME + 2] & 0xFF;
            readOnly = (flags & 1) != 0;
            rootActive = (flags & 2) != 0;
            tableCount = (data[OFF_VOLUME + 3] & 0xFF) | ((data[OFF_VOLUME + 4] & 0xFF) << 8);
            tableBlock = u24le(data, OFF_VOLUME + 5);
            totalBlocks = be32(data, OFF_VOLUME + 0x1C) & 0xFFFFFFFFL;
            String name = new String(data, OFF_DISPLAY_NAME, 0x100, StandardCharsets.UTF_16BE);
            int end = name.indexOf('\0');
            displayName = end >= 0 ? name.substring(0, end) : name;
            if (headerSize < 0x971A || headerSize > 0xB000) {
                throw new TransferException("damaged package header");
            }
            layout = new Layout(headerSize, readOnly);
        }

        private long entryOffset(long physical, int record) throws TransferException {
            long o = layout.offset(physical) + record * 0x18L;
            if (o + 0x18 > data.length) throw new TransferException("damaged package (hash table)");
            return o;
        }

        private int info(long physical, int record) throws TransferException {
            return be32(data, (int) entryOffset(physical, record) + 0x14);
        }

        /** Offset of the level-0 hash entry of data block {@code idx}. */
        private int hashEntry(long idx) throws TransferException {
            int second = rootActive && !readOnly ? 1 : 0;
            if (!readOnly && totalBlocks > BPH0) {
                if (totalBlocks > BPH1) {
                    int i = info(layout.hashBlock(idx, 2) + second, (int) ((idx / BPH1) % BPH0));
                    second = (i & 0x40000000) != 0 ? 1 : 0;
                }
                int i = info(layout.hashBlock(idx, 1) + second, (int) ((idx / BPH0) % BPH0));
                second = (i & 0x40000000) != 0 ? 1 : 0;
            }
            return (int) entryOffset(layout.hashBlock(idx, 0) + second, (int) (idx % BPH0));
        }

        private byte[] block(long idx) throws TransferException {
            long o = layout.offset(layout.dataBlock(idx));
            if (o + BLOCK > data.length) throw new TransferException("damaged package (truncated)");
            return Arrays.copyOfRange(data, (int) o, (int) o + BLOCK);
        }

        List<Entry> entries() throws TransferException {
            List<Entry> out = new ArrayList<>();
            int idx = tableBlock;
            for (int n = 0; n < tableCount; ++n) {
                byte[] block = block(idx);
                for (int m = 0; m < BLOCK / 0x40; ++m) {
                    int o = m * 0x40;
                    if (block[o] == 0) break;
                    Entry e = new Entry();
                    e.raw = Arrays.copyOfRange(block, o, o + 0x40);
                    int nameLength = block[o + 0x28] & 0x3F;
                    e.name = new String(block, o, nameLength, StandardCharsets.ISO_8859_1);
                    e.directory = (block[o + 0x28] & 0x80) != 0;
                    e.blocks = u24le(block, o + 0x2C);
                    e.start = u24le(block, o + 0x2F);
                    e.size = be32(block, o + 0x34);
                    e.updated = be32(block, o + 0x38);
                    out.add(e);
                }
                idx = be32(data, hashEntry(idx) + 0x14) & 0xFFFFFF;
                if (idx == END_OF_CHAIN) break;
            }
            return out;
        }

        byte[] read(Entry entry) throws TransferException {
            if (entry.size < 0 || entry.size > MAX_PACKAGE_BYTES) {
                throw new TransferException("damaged package (file size)");
            }
            byte[] out = new byte[entry.size];
            int idx = entry.start;
            int done = 0;
            int seen = 0;
            while (done < entry.size) {
                if (idx == END_OF_CHAIN || seen > entry.blocks) {
                    throw new TransferException("damaged package (broken block chain)");
                }
                int hash = hashEntry(idx);
                byte[] block = block(idx);
                if (!Arrays.equals(sha1(block, 0, BLOCK), Arrays.copyOfRange(data, hash, hash + 20))) {
                    throw new TransferException("damaged package (checksum mismatch)");
                }
                int n = Math.min(BLOCK, entry.size - done);
                System.arraycopy(block, 0, out, done, n);
                done += n;
                ++seen;
                idx = be32(data, hash + 0x14) & 0xFFFFFF;
            }
            return out;
        }

        byte[] thumbnail() {
            int size = be32(data, OFF_THUMB_SIZE);
            if (size <= 0 || size > 0x4000) return null;
            return Arrays.copyOfRange(data, OFF_THUMB, OFF_THUMB + size);
        }

        boolean isGta4Save() {
            return titleId == GTA4_TITLE_ID && contentType == SAVED_GAME;
        }
    }

    // ------------------------------------------------------------ build a package

    /**
     * A new single-file package with the template's header (profile, console,
     * thumbnail) holding {@code payload} as file {@code name}. Rehashed, not
     * re-signed.
     */
    static byte[] buildPackage(Package template, String name, byte[] payload)
            throws TransferException {
        if (name.length() > 40) throw new TransferException("save name too long");
        int fileBlocks = (payload.length + BLOCK - 1) / BLOCK;
        int total = 1 + fileBlocks;               // block 0 = file table
        if (total > BPH1) throw new TransferException("save too large");
        Layout layout = new Layout(template.headerSize, false);
        int groups = (total + BPH0 - 1) / BPH0;

        long physMax = layout.dataBlock(total - 1);
        for (int g = 0; g < groups; ++g) physMax = Math.max(physMax, layout.hashBlock((long) g * BPH0, 0) + 1);
        if (total > BPH0) physMax = Math.max(physMax, layout.hashBlock(0, 1) + 1);
        byte[] out = new byte[(int) layout.offset(physMax + 1)];
        System.arraycopy(template.data, 0, out, 0, layout.base);

        // File table: one entry, based on the template's for its dates.
        byte[] raw = new byte[0x40];
        for (Entry e : template.entries()) {
            if (!e.directory) {
                raw = e.raw.clone();
                break;
            }
        }
        Arrays.fill(raw, 0, 0x28, (byte) 0);
        byte[] nameBytes = name.getBytes(StandardCharsets.ISO_8859_1);
        System.arraycopy(nameBytes, 0, raw, 0, nameBytes.length);
        raw[0x28] = (byte) (0x40 | nameBytes.length);   // contiguous file
        putU24le(raw, 0x29, fileBlocks);
        putU24le(raw, 0x2C, fileBlocks);
        putU24le(raw, 0x2F, 1);
        putBe16(raw, 0x32, 0xFFFF);
        putBe32(raw, 0x34, payload.length);
        System.arraycopy(raw, 0, out, (int) layout.offset(layout.dataBlock(0)), 0x40);
        for (int i = 0; i < fileBlocks; ++i) {
            int n = Math.min(BLOCK, payload.length - i * BLOCK);
            System.arraycopy(payload, i * BLOCK, out, (int) layout.offset(layout.dataBlock(1 + i)), n);
        }

        // Level-0 tables; both copies identical, active index 0.
        byte[][] level0 = new byte[groups][];
        for (int g = 0; g < groups; ++g) {
            byte[] table = new byte[BLOCK];
            for (int r = 0; r < BPH0; ++r) {
                int idx = g * BPH0 + r;
                if (idx >= total) break;
                int o = (int) layout.offset(layout.dataBlock(idx));
                int next = (idx == 0 || idx == total - 1) ? END_OF_CHAIN : idx + 1;
                System.arraycopy(sha1(out, o, BLOCK), 0, table, r * 0x18, 20);
                putBe32(table, r * 0x18 + 0x14, 0xC0000000 | next);
            }
            level0[g] = table;
            long p = layout.hashBlock((long) g * BPH0, 0);
            System.arraycopy(table, 0, out, (int) layout.offset(p), BLOCK);
            System.arraycopy(table, 0, out, (int) layout.offset(p + 1), BLOCK);
        }
        byte[] top = level0[0];
        if (total > BPH0) {
            byte[] table = new byte[BLOCK];
            for (int g = 0; g < groups; ++g) {
                System.arraycopy(sha1(level0[g], 0, BLOCK), 0, table, g * 0x18, 20);
                putBe32(table, g * 0x18 + 0x14, 0x80000000);
            }
            long p = layout.hashBlock(0, 1);
            System.arraycopy(table, 0, out, (int) layout.offset(p), BLOCK);
            System.arraycopy(table, 0, out, (int) layout.offset(p + 1), BLOCK);
            top = table;
        }

        int v = OFF_VOLUME;
        out[v + 2] = 0;                           // writable format, root index 0
        out[v + 3] = 1;
        out[v + 4] = 0;
        putU24le(out, v + 5, 0);
        System.arraycopy(sha1(top, 0, BLOCK), 0, out, v + 8, 20);
        putBe32(out, v + 0x1C, total);
        putBe32(out, v + 0x20, 0);
        System.arraycopy(sha1(out, OFF_CONTENT_TYPE, layout.base - OFF_CONTENT_TYPE), 0,
                out, OFF_HEADER_HASH, 20);
        return out;
    }

    // ------------------------------------------------------------ game side

    static long readXuid(File saves) throws IOException {
        File file = new File(saves, IDENTITY_FILE);
        if (!file.isFile()) {
            throw new TransferException("Start the game once (to the main menu) so it creates "
                    + "its player profile, then import again.");
        }
        byte[] d = readFile(file, 4096);
        if (d.length < 24 || !Arrays.equals(Arrays.copyOf(d, 8), IDENTITY_MAGIC)) {
            throw new TransferException(IDENTITY_FILE + " is damaged");
        }
        return ByteBuffer.wrap(d, 16, 8).order(ByteOrder.LITTLE_ENDIAN).getLong();
    }

    private static File titleDir(File saves, long xuid) {
        return new File(new File(saves, String.format(Locale.ROOT, "%016X", xuid)),
                String.format(Locale.ROOT, "%08X", GTA4_TITLE_ID));
    }

    private static File slotDir(File saves, long xuid, String slot) {
        return new File(new File(titleDir(saves, xuid), String.format(Locale.ROOT, "%08X", SAVED_GAME)), slot);
    }

    private static File headerFile(File saves, long xuid, String slot) {
        return new File(new File(new File(titleDir(saves, xuid), "Headers"),
                String.format(Locale.ROOT, "%08X", SAVED_GAME)), slot + ".header");
    }

    static boolean validSlot(String name) {
        if (name.isEmpty() || name.length() > 40 || name.startsWith(".")) return false;
        for (char c : name.toCharArray()) {
            if (!(Character.isLetterOrDigit(c) || c == '_' || c == '-' || c == '.') || c > 0x7F) {
                return false;
            }
        }
        return true;
    }

    /**
     * The name the game's Load Game menu shows. GTA IV skips a save whose
     * header has no display name, and packages copied off a 360 often have an
     * empty one, so make one in the game's own "name - MM/dd/yy HH:mm:ss" form
     * from the time the 360 wrote the save.
     */
    static String menuName(String displayName, int updated) {
        if (!displayName.trim().isEmpty()) return displayName;
        Calendar when = Calendar.getInstance();
        int date = updated >>> 16, time = updated & 0xFFFF;
        int month = (date >> 5) & 15, day = date & 31;
        if (updated != 0 && month >= 1 && month <= 12 && day >= 1) {
            when.clear();
            when.set(1980 + (date >> 9), month - 1, day,
                    time >> 11, (time >> 5) & 63, (time & 31) * 2);
        }
        return "Xbox 360 save - "
                + new SimpleDateFormat("MM/dd/yy HH:mm:ss", Locale.ROOT).format(when.getTime());
    }

    private static byte[] contentHeader(String slot, String displayName) {
        ByteBuffer h = ByteBuffer.allocate(HEADER_SIZE).order(ByteOrder.BIG_ENDIAN);
        h.putInt(0, DEVICE_HDD);
        h.putInt(4, SAVED_GAME);
        byte[] name = displayName.getBytes(StandardCharsets.UTF_16BE);
        h.position(8);
        h.put(name, 0, Math.min(name.length, 254));
        h.position(0x108);
        h.put(slot.getBytes(StandardCharsets.ISO_8859_1));
        // XCONTENT_DATA is 0x134 bytes; the 8-byte aligned xuid follows at
        // 0x138. The game writes 0 there (the folder already names the
        // player), so do the same.
        h.putLong(0x138, 0);
        h.putInt(0x140, GTA4_TITLE_ID);
        return h.array();
    }

    /** Installs a 360 save package into {@code saves}. The game must not be running. */
    static ImportResult importPackage(byte[] data, File saves) throws IOException {
        Package pkg = new Package(data);
        if (!pkg.isGta4Save()) {
            throw new TransferException(String.format(Locale.ROOT,
                    "this is not a GTA IV save (title %08X, content type %08X)",
                    pkg.titleId, pkg.contentType));
        }
        Entry file = null;
        for (Entry e : pkg.entries()) {
            if (e.directory) continue;
            if (file != null) throw new TransferException("unexpected package contents");
            file = e;
        }
        if (file == null || !validSlot(file.name)) {
            throw new TransferException("unexpected package contents");
        }
        String slot = file.name;
        byte[] payload = pkg.read(file);
        long xuid = readXuid(saves);

        File folder = slotDir(saves, xuid, slot);
        File header = headerFile(saves, xuid, slot);
        ImportResult result = new ImportResult();
        if (folder.exists() || header.exists()) {
            String stamp = new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.ROOT).format(new Date());
            File backup = new File(new File(saves, "backup"), stamp);
            if (!backup.isDirectory() && !backup.mkdirs()) throw new IOException("cannot create " + backup);
            if (folder.exists() && !folder.renameTo(new File(backup, slot))) {
                throw new IOException("cannot back up the existing " + slot);
            }
            if (header.exists() && !header.renameTo(new File(backup, slot + ".header"))) {
                throw new IOException("cannot back up the existing " + slot + ".header");
            }
            result.backup = backup;
        }

        File parent = folder.getParentFile();
        if (!parent.isDirectory() && !parent.mkdirs()) throw new IOException("cannot create " + parent);
        File staging = new File(parent, ".import-" + slot);
        deleteRecursively(staging);
        if (!staging.mkdirs()) throw new IOException("cannot create " + staging);
        writeFile(new File(staging, slot), payload);
        byte[] thumb = pkg.thumbnail();
        if (thumb != null) writeFile(new File(staging, "__thumbnail.png"), thumb);
        if (!staging.renameTo(folder)) {
            deleteRecursively(staging);
            throw new IOException("cannot move the save into place");
        }
        File headerParent = header.getParentFile();
        if (!headerParent.isDirectory() && !headerParent.mkdirs()) {
            throw new IOException("cannot create " + headerParent);
        }
        writeFile(header, contentHeader(slot, menuName(pkg.displayName, file.updated)));

        File templates = new File(saves, TEMPLATE_DIR);
        if (!templates.isDirectory() && !templates.mkdirs()) throw new IOException("cannot create " + templates);
        writeFile(new File(templates, String.format(Locale.ROOT, "%016X_%s.con", pkg.profileId, slot)), data);

        result.slot = slot;
        result.xuid = xuid;
        result.bytes = payload.length;
        return result;
    }

    /** The save slots the game has written, newest first. */
    static List<File> listSlots(File saves) throws IOException {
        File root = new File(titleDir(saves, readXuid(saves)), String.format(Locale.ROOT, "%08X", SAVED_GAME));
        List<File> out = new ArrayList<>();
        File[] dirs = root.listFiles();
        if (dirs == null) return out;
        for (File dir : dirs) {
            if (dir.isDirectory() && validSlot(dir.getName()) && new File(dir, dir.getName()).isFile()) {
                out.add(new File(dir, dir.getName()));
            }
        }
        out.sort((a, b) -> Long.compare(b.lastModified(), a.lastModified()));
        return out;
    }

    /** True once a 360 package was imported, so export has a template. */
    static boolean hasTemplate(File saves) {
        return findTemplate(saves, "") != null;
    }

    private static File findTemplate(File saves, String slot) {
        File[] files = new File(saves, TEMPLATE_DIR).listFiles();
        if (files == null) return null;
        Arrays.sort(files);
        File any = null;
        for (File f : files) {
            if (!f.isFile() || !f.getName().endsWith(".con")) continue;
            if (!slot.isEmpty() && f.getName().endsWith("_" + slot + ".con")) return f;
            if (any == null) any = f;
        }
        return any;
    }

    /** A 360 package holding the game's save {@code slot}, ready for Rehash & Resign. */
    static byte[] exportSlot(File saves, String slot) throws IOException {
        if (!validSlot(slot)) throw new TransferException("bad save name");
        File save = new File(slotDir(saves, readXuid(saves), slot), slot);
        if (!save.isFile()) throw new TransferException("save " + slot + " not found");
        File templateFile = findTemplate(saves, slot);
        if (templateFile == null) {
            throw new TransferException("Import any GTA IV save from your Xbox 360 profile first. "
                    + "Export needs it to know the profile.");
        }
        Package template = new Package(readFile(templateFile, MAX_PACKAGE_BYTES));
        if (!template.isGta4Save()) throw new TransferException("the stored 360 package is not a GTA IV save");
        return buildPackage(template, slot, readFile(save, MAX_PACKAGE_BYTES));
    }

    // ------------------------------------------------------------ helpers

    static byte[] readStream(InputStream in, int limit) throws IOException {
        java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[1 << 16];
        int read;
        while ((read = in.read(buffer)) > 0) {
            if (bytes.size() + read > limit) throw new TransferException("the file is too large to be a save");
            bytes.write(buffer, 0, read);
        }
        return bytes.toByteArray();
    }

    private static byte[] readFile(File file, int limit) throws IOException {
        try (InputStream in = new FileInputStream(file)) {
            return readStream(in, limit);
        }
    }

    private static void writeFile(File file, byte[] data) throws IOException {
        try (FileOutputStream out = new FileOutputStream(file)) {
            out.write(data);
            out.getFD().sync();
        }
    }

    static void write(OutputStream out, byte[] data) throws IOException {
        out.write(data);
        out.flush();
    }

    private static void deleteRecursively(File file) {
        File[] children = file.listFiles();
        if (children != null) for (File child : children) deleteRecursively(child);
        //noinspection ResultOfMethodCallIgnored
        file.delete();
    }

    private static byte[] sha1(byte[] data, int offset, int length) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-1");
            digest.update(data, offset, length);
            return digest.digest();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static boolean magic(byte[] d, String m) {
        for (int i = 0; i < 4; ++i) if (d[i] != (byte) m.charAt(i)) return false;
        return true;
    }

    private static int be32(byte[] d, int o) {
        return ((d[o] & 0xFF) << 24) | ((d[o + 1] & 0xFF) << 16) | ((d[o + 2] & 0xFF) << 8) | (d[o + 3] & 0xFF);
    }

    private static long be64(byte[] d, int o) {
        return ((long) be32(d, o) << 32) | (be32(d, o + 4) & 0xFFFFFFFFL);
    }

    private static int u24le(byte[] d, int o) {
        return (d[o] & 0xFF) | ((d[o + 1] & 0xFF) << 8) | ((d[o + 2] & 0xFF) << 16);
    }

    private static void putU24le(byte[] d, int o, int v) {
        d[o] = (byte) v;
        d[o + 1] = (byte) (v >> 8);
        d[o + 2] = (byte) (v >> 16);
    }

    private static void putBe16(byte[] d, int o, int v) {
        d[o] = (byte) (v >> 8);
        d[o + 1] = (byte) v;
    }

    private static void putBe32(byte[] d, int o, int v) {
        d[o] = (byte) (v >> 24);
        d[o + 1] = (byte) (v >> 16);
        d[o + 2] = (byte) (v >> 8);
        d[o + 3] = (byte) v;
    }
}
