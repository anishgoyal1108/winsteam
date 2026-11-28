"""Reader for the Steam client's app cache, so the launcher can name every game
in the signed-in library rather than only the installed ones.

WHY THIS FILE EXISTS
--------------------
Installed games are easy: each has an appmanifest_<id>.acf carrying its name.
Everything else the account owns has no manifest, so a library listing built
from manifests alone shows only what happens to be installed.

The Steam client already holds the answer locally. The app cache is its
metadata for every app it knows about, and it is written whether or not the
game is installed, so nothing has to be fetched and no API key is involved.
It also says which platform each depot of an app is for, which no appmanifest
does.

THE FORMAT: ONE FILE, appcache/appinfo.vdf
------------------------------------------
Binary VDF with a container header. Version 0x07564429 ("v29") moved every key
into a deduplicated string table at the end of the file and replaced the inline
key strings with u32 indices into it, which is why scanning for a literal
"name\\0" finds nothing in a modern file.

  header        u32 magic, u32 universe, i64 string-table offset  (v29+)
  string table  u32 count, then `count` NUL-terminated UTF-8 strings
  app sections  repeated until an appid of 0:
                  u32 appid, u32 size, u32 info_state, u32 last_updated,
                  u64 pics_token, 20-byte text sha1, u32 change_number,
                  20-byte binary sha1 (v28+), then `size`-remainder of
                  binary VDF for that app

  binary VDF    0x00 nested table, 0x01 string, 0x02 int32, 0x03 float,
                0x06 colour, 0x07 uint64, 0x08 end of table, 0x0a int64
                Keys are u32 string-table indices from v29 onward.

THE FORMAT: ONE FILE PER SHARD, appcache/appinfo/appinfo_XX.vdf
---------------------------------------------------------------
The client of 2026-11-26 replaced the single file with a directory of 256
files, magic 0x0756442A, and removed appinfo.vdf. Nothing is published about
the layout; this is what both clients' caches hold (508 shards, 2064 apps
read on 2026-11-27). Each shard is whole in itself:

  header        eleven u32: magic, universe, this shard's number, the number
                of shards, app count, directory size, string count, string
                table size, data size, crc32 of directory and string table,
                crc32 of the forty bytes before it
  directory     one entry per app: u32 appid, u32 offset into the data,
                u32 size, then info_state, change_number, last_updated,
                u64 pics_token, the text sha1, the app's type and its parent
                among fields nothing here needs, and two NUL-terminated
                strings. Those strings make an entry as long as it is: it has
                no length field
  string table  `string count` NUL-terminated UTF-8 strings, for this shard
  data          the apps back to back, each a 20-byte sha1 of what follows
                it and then the same binary VDF as above, keys as indices

An empty shard is the header alone. The checksums are not enforced: a file
that fails one is still more likely to name the library than not.

Only the fields used by the launcher are pulled out. Walking the rest of each
app's tree would cost time for data nothing here uses.
"""
import struct
import sys
from pathlib import Path
from typing import TypedDict


class _NamedApp(TypedDict):
    name: str
    type: str
    release_date: int


class AppMeta(_NamedApp, total=False):
    # Depot id -> the platforms its oslist names, lower case. Only depots the
    # cache ties to a platform are here: one with no oslist is for all of
    # them, and an app with no such depot has no "depots" key at all.
    depots: dict[str, tuple[str, ...]]


MAGIC_V27 = 0x07564427
MAGIC_V28 = 0x07564428
MAGIC_V29 = 0x07564429
MAGIC_V2A = 0x0756442A          # one file per shard

SHARD_DIRECTORY = "appinfo"     # under appcache/, beside the old appinfo.vdf
SHARD_PATTERN = "appinfo_*.vdf"
SHARD_HEADER = struct.Struct("<11I")
# A directory entry up to its two strings. Only the first three fields are
# used; the rest is spelled out because the next entry starts wherever this
# one's strings end.
SHARD_ENTRY = struct.Struct("<3I 3I Q B 20s 3I B 3I")
RECORD_SHA1 = 20                # in front of every app's tree in a shard

# The values taken from each app, by the last two keys of their path.
WANTED = frozenset({
    ("common", "name"),
    ("common", "type"),
    ("common", "steam_release_date"),
    ("common", "original_release_date"),
    # A shard read without its directory has only the tree to name the app.
    ("appinfo", "appid"),
})

BIN_NONE = 0x00
BIN_STRING = 0x01
BIN_INT32 = 0x02
BIN_FLOAT32 = 0x03
BIN_POINTER = 0x04
BIN_WIDESTRING = 0x05
BIN_COLOR = 0x06
BIN_UINT64 = 0x07
BIN_END = 0x08
BIN_INT64 = 0x0A
BIN_END_ALT = 0x0B


class AppInfo:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.magic: int | None = None
        self.strings: list[str] = []
        self.apps: dict[str, AppMeta] = {}

    # -- primitives ---------------------------------------------------------
    @staticmethod
    def _cstr(b, i, end=None):
        """Text up to the next NUL, which must arrive before `end`.

        Bounded because these strings sit inside a record whose length the
        container declares: a final node with no terminator of its own used to
        run on into the next app's section and hand back its value.
        """
        limit = len(b) if end is None else min(end, len(b))
        j = b.find(b"\x00", i, limit)
        if j < 0:
            raise ValueError("string is not terminated inside its record")
        return b[i:j].decode("utf-8", "replace"), j + 1

    def _key(self, b, i, end=None):
        """Key of a node: a string-table index from v29, inline text before."""
        if self.magic in (MAGIC_V29, MAGIC_V2A):
            limit = len(b) if end is None else min(end, len(b))
            if i + 4 > limit:
                raise ValueError("key index runs past the end of the record")
            idx = struct.unpack_from("<I", b, i)[0]
            name = self.strings[idx] if idx < len(self.strings) else ""
            return name, i + 4
        return self._cstr(b, i, end)

    # -- one app's binary VDF ----------------------------------------------
    MAX_DEPTH = 64

    @staticmethod
    def _keep(found, tail, depth, value):
        """Record a value, preferring the shallowest path that named it.

        appinfo/common/name and appinfo/extended/common/name have the same
        tail; the canonical one is the one nearer the root, and taking
        whichever came last let a deeper table shadow it.
        """
        best = found.get(tail)
        if best is None or depth < best[0]:
            found[tail] = (depth, value)

    @staticmethod
    def _skip_widestring(b, i, end):
        # UTF-16, so the terminator is a NUL pair an even number of bytes from
        # the start of the value. Searching for any NUL pair finds the one
        # straddling the last character's high byte and the terminator, which
        # misaligns every type tag after it and costs the whole app.
        j = i
        while j + 2 <= end and b[j:j + 2] != b"\x00\x00":
            j += 2
        if j + 2 > end:
            raise ValueError("widestring is not terminated in its record")
        return j + 2

    @staticmethod
    def _number(b, i, end, fmt, size):
        if i + size > end:
            raise ValueError("value runs past the end of the record")
        return struct.unpack_from(fmt, b, i)[0]

    def _walk(self, b, i, end, want, path=()):
        """Collect the values named in `want`, given as tuples of keys.

        Returns ({tail: (depth, value)}, next_index). Every node of the app is
        visited: the tree has to be walked to its end anyway to find where the
        next one starts.
        """
        if len(path) > self.MAX_DEPTH:
            raise ValueError("binary vdf nested past any sensible depth")
        found = {}
        while i < end:
            t = b[i]
            i += 1
            if t in (BIN_END, BIN_END_ALT):
                return found, i
            name, i = self._key(b, i, end)
            here = path + (name.lower(),)
            # Each app's payload is wrapped in a root "appinfo" table, so the
            # full path is appinfo/common/name. Match on the tail so the
            # wrapper (and any future one) does not have to be spelled out.
            tail = here[-2:]
            if t == BIN_NONE:
                sub, i = self._walk(b, i, end, want, here)
                for key, value in sub.items():
                    self._keep(found, key, value[0], value[1])
            elif t == BIN_STRING:
                val, i = self._cstr(b, i, end)
                if tail in want:
                    self._keep(found, tail, len(here), val)
                elif tail == ("config", "oslist") and here[-4:-3] == ("depots",):
                    # depots/<depot id>/config/oslist: the one place Steam
                    # says which platform a depot's files are for.
                    self._keep(found, ("depots", here[-3]), len(here), val)
            elif t == BIN_WIDESTRING:
                i = self._skip_widestring(b, i, end)
            elif t in (BIN_INT32, BIN_FLOAT32, BIN_POINTER, BIN_COLOR):
                if tail in want:
                    self._keep(found, tail, len(here),
                               self._number(b, i, end, "<i", 4))
                i += 4
            elif t in (BIN_UINT64, BIN_INT64):
                if tail in want:
                    self._keep(found, tail, len(here),
                               self._number(b, i, end, "<q", 8))
                i += 8
            else:
                # Unknown node type: the rest of this app cannot be trusted,
                # so give up on it rather than walking into nonsense.
                raise ValueError(f"unknown binary vdf type 0x{t:02x}")
        return found, i

    # -- the container ------------------------------------------------------
    def load(self) -> "AppInfo":
        """Parse the cache: one appinfo.vdf, or a directory of shards.
        OSError if it cannot be read, ValueError if it can be read but is not
        an app cache this understands.

        struct raises its own error type, which is neither, so a caller
        catching (OSError, ValueError) still crashed on a truncated file.
        """
        try:
            if self.path.is_dir():
                return self._load_shards()
            return self._load()
        except struct.error as e:
            raise ValueError(f"malformed appinfo.vdf: {e}") from e

    def _load(self):
        b = self.path.read_bytes()
        self.magic, _universe = struct.unpack_from("<II", b, 0)
        if self.magic not in (MAGIC_V27, MAGIC_V28, MAGIC_V29):
            raise ValueError(f"unsupported appinfo magic 0x{self.magic:08x}")
        i = 8
        if self.magic == MAGIC_V29:
            i = self._read_string_table(b, i)

        while i + 8 <= len(b):
            appid, size = struct.unpack_from("<II", b, i)
            if appid == 0:
                break
            body = i + 8
            end = body + size
            if end > len(b):
                break
            # fixed per-app header, then the binary VDF payload
            off = body + 4 + 4 + 8 + 20 + 4
            if self.magic >= MAGIC_V28:
                off += 20
            self._read_app(b, appid, off, end)
            i = end
        return self

    def _read_app(self, b, appid, off, end):
        """Store what one app's tree says. Returns where the tree ended, or
        None when it could not be walked: one bad app must not lose the rest.

        With no appid from the container, the tree's own appinfo/appid names
        the app.
        """
        try:
            walked, after = self._walk(b, off, end, WANTED)
            found = {k: v[1] for k, v in walked.items()}
            if appid is None:
                appid = found.get(("appinfo", "appid"))
            meta = self._app_metadata(found)
            if meta is not None and isinstance(appid, int) and appid > 0:
                self.apps[str(appid)] = meta
        except (ValueError, KeyError, IndexError, struct.error):
            return None
        return after

    def _read_string_table(self, b, i):
        table_off = struct.unpack_from("<q", b, i)[0]
        i += 8
        # The offset is signed on the wire, and a negative one would be read
        # from the end of the buffer instead of raising.
        if not 16 <= table_off <= len(b) - 4:
            raise ValueError("string table offset outside the file")
        count = struct.unpack_from("<I", b, table_off)[0]
        self.strings = self._strings(b, table_off + 4, len(b), count)
        return i

    def _strings(self, b, pos, end, count):
        # One byte per string is the floor, so a count larger than the bytes
        # that remain cannot be honest. Without this a declared count of
        # 2^32-1 allocates until it runs out.
        if count > end - pos:
            raise ValueError("string table count exceeds its bytes")
        strings = []
        for _ in range(count):
            sv, pos = self._cstr(b, pos, end)
            strings.append(sv)
        return strings

    # -- the container, one file per shard ---------------------------------
    def _load_shards(self):
        """Read every shard in the directory. A shard that cannot be read or
        understood loses its own apps and no others; with not one usable
        shard there is no cache here.
        """
        usable = 0
        for shard in sorted(self.path.glob(SHARD_PATTERN)):
            try:
                self._load_shard(shard.read_bytes())
                usable += 1
            except (OSError, ValueError, struct.error):
                continue
        if not usable:
            raise ValueError("no appinfo shard in the directory could be read")
        return self

    def _load_shard(self, b):
        (magic, _universe, _number, _shards, count, directory_size,
         string_count, strings_size, data_size, _crc_tables,
         _crc_header) = SHARD_HEADER.unpack_from(b, 0)
        if magic != MAGIC_V2A:
            raise ValueError(f"unsupported appinfo shard magic 0x{magic:08x}")
        directory = SHARD_HEADER.size
        table = directory + directory_size
        data = table + strings_size
        end = data + data_size
        if end > len(b):
            raise ValueError("shard sections run past the end of the file")
        self.magic = magic
        # Keys are indices into this shard's own table, so the table read for
        # the previous shard must not outlive it.
        self.strings = self._strings(b, table, data, string_count)
        entries = self._shard_directory(b, directory, table, count, data_size)
        if entries is None:
            self._read_back_to_back(b, data, end)
            return
        for appid, offset, size in entries:
            start = data + offset
            self._read_app(b, appid, start + RECORD_SHA1, start + size)

    def _shard_directory(self, b, i, end, count, data_size):
        """[(appid, offset, size)] from a shard's directory, or None when the
        directory is not laid out as SHARD_ENTRY says.

        The fields past the first three were named by looking at two caches,
        not from a specification. An entry that does not fit, a record placed
        outside the data, or bytes left over all mean the guess is wrong for
        this file, and then no entry of it can be trusted.
        """
        entries = []
        try:
            for _ in range(count):
                appid, offset, size = SHARD_ENTRY.unpack_from(b, i)[:3]
                i += SHARD_ENTRY.size
                # Bounded by the directory, so an entry that starts too near
                # its end to fit stops here, whatever the count said.
                _text, i = self._cstr(b, i, end)
                _text, i = self._cstr(b, i, end)
                if size < RECORD_SHA1 or offset + size > data_size:
                    return None
                entries.append((appid, offset, size))
        except (ValueError, struct.error):
            return None
        return entries if i == end else None

    def _read_back_to_back(self, b, i, end):
        """Read a shard's apps without its directory. They follow one another
        with nothing between, each tree ends itself, and each names its app,
        so the walk needs nothing else. It stops at the first tree it cannot
        walk: where the next one starts is then unknown.
        """
        while i is not None and i + RECORD_SHA1 < end:
            i = self._read_app(b, None, i + RECORD_SHA1, end)

    @staticmethod
    def _app_metadata(found) -> "AppMeta | None":
        """The stored fields for one app, or None when it has no text name."""
        nm = found.get(("common", "name"))
        # Only text is a name. A number here is the file saying something this
        # reader does not understand, and storing it verbatim handed the
        # launcher an appid mapped to an int.
        if not (isinstance(nm, str) and nm):
            return None
        release_date = (
            found.get(("common", "original_release_date"))
            or found.get(("common", "steam_release_date"))
            or 0
        )
        try:
            release_date = int(release_date)
        except (TypeError, ValueError):
            release_date = 0
        kind = found.get(("common", "type"))
        meta: AppMeta = {
            "name": nm,
            # Anything but text is no type at all. Calling .lower() on it
            # raised, and the blanket handler below then lost the whole app
            # over one odd field.
            "type": kind.lower() if isinstance(kind, str) else "",
            "release_date": release_date,
        }
        depots = {}
        for key, oslist in found.items():
            if key[0] != "depots" or not key[1].isdigit():
                continue
            # "windows", "linux", or a list such as "windows,linux".
            platforms = tuple(
                p for p in (part.strip().lower() for part in oslist.split(","))
                if p)
            if platforms:
                depots[key[1]] = platforms
        if depots:
            meta["depots"] = depots
        return meta

    # -- convenience --------------------------------------------------------
    def names(self, types: tuple[str, ...] = ("game",)) -> dict[str, str]:
        """{appid: name} filtered by app type. Steam marks DLC, demos, tools,
        soundtracks and videos distinctly, and a games list should not be
        padded with them."""
        return {a: v["name"] for a, v in self.apps.items()
                if not types or v["type"] in types}

    def metadata(self, types: tuple[str, ...] = ("game",)) -> dict[str, AppMeta]:
        """Return the cached fields used to present and sort the library."""
        return {
            appid: values.copy() for appid, values in self.apps.items()
            if not types or values["type"] in types
        }


def load_appinfo(steam_root: str | Path) -> "AppInfo | None":
    """Parse the app cache under a Steam installation, or None.

    The directory of shards is tried first: a client that writes it has
    stopped writing appinfo.vdf, so a file still lying beside it is the older
    of the two. The file is read when there is no directory, or none of it
    can be read.
    """
    appcache = Path(steam_root) / "appcache"
    for path, present in ((appcache / SHARD_DIRECTORY, Path.is_dir),
                          (appcache / "appinfo.vdf", Path.is_file)):
        if not present(path):
            continue
        try:
            return AppInfo(path).load()
        except (OSError, ValueError):
            continue  # unreadable, or not a cache this understands
        except Exception as error:
            # A parser bug: the other layout is still tried, and the game
            # list does not crash, but it is said once.
            print(f"winsteam: {path} could not be parsed "
                  f"({type(error).__name__}: {error})", file=sys.stderr)
            continue
    return None


if __name__ == "__main__":
    import os
    import sys
    root = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("WINSTEAM_STEAM_ROOT", "")
    ai = load_appinfo(root)
    if ai is None:
        print("could not read an app cache under", root)
        raise SystemExit(1)
    games = ai.names()
    tagged = sum(len(v.get("depots", ())) for v in ai.apps.values())
    print(f"  {ai.path}\n  magic=0x{ai.magic:08x} apps={len(ai.apps)} "
          f"games={len(games)} depots tied to a platform={tagged}")
    for a, n in list(sorted(games.items(), key=lambda kv: kv[1]))[:10]:
        print(f"   {a:<10} {n}")
