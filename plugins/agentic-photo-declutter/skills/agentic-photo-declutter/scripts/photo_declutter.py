#!/usr/bin/env python3
"""Find look-alike and accidental shots in an Apple Photos library, and check every step.

This tool never deletes anything and never writes to the Photos library. It reads a copy of the
library's catalog, builds a local review page, and writes an AppleScript that gathers approved
items in an album. A person (or Claude, with their OK) does the deleting in Photos.

Commands, in order:
  doctor       check that the library can be read
  scan         index the library and group look-alikes (resumable)
  sheets       numbered contact sheets of possible accidental shots
  page         build the review page
  batch        turn an export from the page into a checked batch and an AppleScript
  gather       run that AppleScript (macOS only)
  check-album  confirm the album matches the batch, and record the library before deleting
  verify       after deleting, confirm that exactly the album's items went
  discard      forget a batch that was never deleted
  status       show progress

Exit codes: 0 ok, 1 usage or environment problem, 2 a safety check failed (stop), 3 run again to continue.
"""
import argparse, base64, collections, concurrent.futures as cf, datetime, glob, hashlib, json, os
import shutil, sqlite3, subprocess, sys, time

VERSION = "1.1.0"
APPLE_EPOCH = 978307200
HERE = os.path.dirname(os.path.abspath(__file__))
UUID_LEN = 36
# Best-to-worst preview files that Photos keeps next to the originals.
BIG = ("_1_102_o.jpeg", "_1_102_a.jpeg")
MID = ("_1_105_c.jpeg", "_1_106_c.jpeg")
SMALL = ("_4_5005_c.jpeg",)
ORIG = (".heic", ".jpeg", ".jpg", ".png")
# Look-alike rules: differing bits out of 128, and mean color difference out of 255.
NEAR_SECONDS, NEAR_WINDOW = 90, 25
NEAR = ((28, 26), (36, 14))
TICK = (22, 20)
COPY_BITS, COPY_COLOR = 3, 4


class Stop(Exception):
    """A safety check failed."""


class Problem(Exception):
    """Something about the setup or the input is wrong."""


def jload(p, default=None):
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def jsave(p, v):
    with open(p + ".part", "w", encoding="utf-8") as f:
        json.dump(v, f, separators=(",", ":"), sort_keys=True)
    os.replace(p + ".part", p)


def human(b):
    return f"{b/1e9:.2f} GB" if b >= 1e9 else f"{b/1e6:.1f} MB"


# ---------- catalog ----------

def library_path(a):
    p = os.path.expanduser(a.library)
    if not os.path.isfile(os.path.join(p, "database", "Photos.sqlite")):
        raise Problem(f"No readable Photos library at {p}. Pass --library, and check that this app has "
                      "access to it (macOS: System Settings > Privacy & Security).")
    return p


def open_catalog(a):
    """Copy the catalog and open the copy, so Photos' own database is never touched."""
    src = os.path.join(library_path(a), "database", "Photos.sqlite")
    dst = os.path.join(a.work, "catalog.sqlite")
    for attempt in range(4):
        for ext in ("", "-wal", "-shm"):
            if os.path.exists(dst + ext):
                os.remove(dst + ext)
        for ext in ("", "-wal"):
            if os.path.exists(src + ext):
                shutil.copyfile(src + ext, dst + ext)
        try:
            c = sqlite3.connect(dst)
            if c.execute("pragma quick_check").fetchone()[0] == "ok":
                return c
            c.close()
        except sqlite3.DatabaseError:
            pass
        time.sleep(2)
    raise Problem("Photos was writing to its catalog and no clean copy could be made. Try again in a minute.")


def columns(c, table):
    return [r[1] for r in c.execute(f"pragma table_info({table})")]


def assets(c, everything=False):
    """The person's own, visible, untrashed items. Hidden, shared and Messages items are left out."""
    A, B = set(columns(c, "ZASSET")), set(columns(c, "ZADDITIONALASSETATTRIBUTES"))
    missing = {"ZUUID", "ZKIND", "ZDATECREATED", "ZTRASHEDSTATE", "ZFAVORITE"} - A
    if missing:
        raise Problem(f"This macOS version's Photos catalog isn't supported (missing {sorted(missing)}).")

    def col(name, alias="a", default="NULL"):
        return f"{alias}.{name}" if name in (A if alias == "a" else B) else default
    score = ("(select max(k.ZFAILURESCORE) from ZCOMPUTEDASSETATTRIBUTES k where k.ZASSET=a.Z_PK)"
             if "ZFAILURESCORE" in columns(c, "ZCOMPUTEDASSETATTRIBUTES") else "NULL")
    faces = "(select count(*) from ZDETECTEDFACE f where f.ZASSETFORFACE=a.Z_PK)"
    quality = "(select avg(f.ZQUALITY) from ZDETECTEDFACE f where f.ZASSETFORFACE=a.Z_PK)"
    if "ZASSETFORFACE" not in columns(c, "ZDETECTEDFACE"):
        faces = quality = "0"
    live = ("(select max(r.ZDATALENGTH) from ZINTERNALRESOURCE r where r.ZASSET=a.Z_PK and r.ZRESOURCETYPE=3 "
            "and r.ZVERSION=0)" if "ZDATALENGTH" in columns(c, "ZINTERNALRESOURCE") else "0")
    place = ("(select m.ZTITLE from ZMOMENT m where m.Z_PK=a.ZMOMENT)"
             if "ZMOMENT" in A and "ZTITLE" in columns(c, "ZMOMENT") else "NULL")
    q = f"""select a.ZUUID, a.ZKIND, a.ZDATECREATED, a.ZFAVORITE, {col('ZOVERALLAESTHETICSCORE')},
        {col('ZORIGINALFILESIZE','b','0')}, {col('ZDURATION','a','0')}, {col('ZORIGINALFILENAME','b')},
        {col('ZWIDTH','a','0')}, {col('ZHEIGHT','a','0')}, {col('ZISDETECTEDSCREENSHOT','a','0')}, {score},
        {col('ZADJUSTMENTSSTATE','a','0')}, {col('ZIMPORTEDBYBUNDLEIDENTIFIER','b')}, {faces}, {quality}, {live},
        {col('ZBUNDLESCOPE','a','0')}, {col('ZVISIBILITYSTATE','a','0')}, {col('ZHIDDEN','a','0')},
        {col('ZACTIVELIBRARYSCOPEPARTICIPATIONSTATE','a','0')},
        {col('ZLATITUDE')}, {col('ZLONGITUDE')}, {place}
        from ZASSET a left join ZADDITIONALASSETATTRIBUTES b on b.ZASSET=a.Z_PK where a.ZTRASHEDSTATE=0"""
    keys = "uuid kind t fav aes size dur name w h shot fail edited app nf fq live scope vis hidden shared lat lon place".split()
    out = {}
    for r in c.execute(q):
        x = dict(zip(keys, r))
        if not x["uuid"]:
            continue
        ok = not (x["scope"] or x["vis"] or x["hidden"] or x["shared"])
        if everything or ok:
            x["mine"] = ok
            x["bytes"] = (x["size"] or 0) + ((x["live"] or 0) if x["kind"] == 0 else 0)
            for k in ("t", "dur", "nf", "fq", "w", "h"):
                x[k] = x[k] or 0
            out[x["uuid"]] = x
    return out


def location(x):
    """Rounded to about 1 km, which is plenty for the map. Photos stores -180 when there's no location."""
    lat, lon = x["lat"], x["lon"]
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 < lon <= 180) or (lat == 0 and lon == 0):
        return None
    return [round(lat, 2), round(lon, 2)]


def album_members(c, title):
    rows = c.execute("select Z_PK from ZGENERICALBUM where ZTITLE=? and ZTRASHEDSTATE=0", (title,)).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        raise Stop(f'There are {len(rows)} albums called "{title}". Rename or delete the extra one in Photos.')
    # The join table is numbered differently from one macOS version to the next.
    for (t,) in c.execute("select name from sqlite_master where type='table' and name like 'Z~_%ASSETS' escape '~'").fetchall():
        cs = columns(c, t)
        al = [x for x in cs if x.endswith("ALBUMS")]
        it = [x for x in cs if x.endswith("ASSETS") and "FOK" not in x]
        if len(al) == 1 and len(it) == 1:
            return {r[0] for r in c.execute(
                f"select a.ZUUID from {t} m join ZASSET a on a.Z_PK=m.{it[0]} where m.{al[0]}=? and a.ZTRASHEDSTATE=0", rows[0])}
    raise Problem("Couldn't find the album table in this macOS version's Photos catalog.")


# ---------- pictures ----------

def index_files(lib):
    found = collections.defaultdict(dict)
    want = [(s, "big") for s in BIG] + [(s, "mid") for s in MID] + [(s, "small") for s in SMALL]
    for base in ("resources/derivatives", "originals"):
        for d, subs, names in os.walk(os.path.join(lib, base)):
            subs.sort()
            for n in sorted(names):
                tail = n[UUID_LEN:].lower()
                if base == "originals":
                    kind = "orig" if tail in ORIG else None
                else:
                    kind = next((k for s, k in want if tail == s), None)
                if kind:
                    found[n[:UUID_LEN]].setdefault(kind, os.path.join(d, n))
    return dict(found)


def open_image(p):
    from PIL import Image, ImageOps
    if p.lower().endswith(".heic"):
        import pillow_heif
        pillow_heif.register_heif_opener()
    im = Image.open(p)
    icc = im.info.get("icc_profile")
    if im.format == "JPEG":
        im.draft("RGB", (2048, 2048))
    return ImageOps.exif_transpose(im).convert("RGB"), icc


def features(job):
    """Fingerprint of one picture: 128 shape bits, 8x8 colors, sharpness, brightness, contrast."""
    import numpy as np
    from PIL import Image
    uuid, path = job
    try:
        im, _ = open_image(path)
        g = np.asarray(im.convert("L").resize((9, 8), Image.BILINEAR), np.int16)
        v = np.asarray(im.convert("L").resize((8, 9), Image.BILINEAR), np.int16)
        bits = np.packbits(np.concatenate([(g[:, 1:] > g[:, :-1]).ravel(), (v[1:] > v[:-1]).ravel()]))
        color = np.asarray(im.resize((8, 8), Image.BILINEAR), np.uint8)
        s = im.convert("L")
        s.thumbnail((256, 256))
        a = np.asarray(s, np.float64)
        lap = 4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]
        return uuid, [bits.tobytes().hex(), base64.b64encode(color.tobytes()).decode(),
                      round(float(lap.var()) if lap.size else 0.0, 3), round(float(a.mean()), 3), round(float(a.std()), 3)]
    except Exception as e:  # one unreadable file must not stop a scan of thousands
        return uuid, {"error": f"{type(e).__name__}: {e}"}


def render(job):
    uuid, best, fallback, out = job
    for src in (best, fallback):
        if not src:
            continue
        try:
            from PIL import Image
            im, icc = open_image(src)
            extra = {"icc_profile": icc} if icc else {}
            large = src == best
            if large:
                im.thumbnail((2048, 2048), Image.LANCZOS)
                p = os.path.join(out, "large", uuid + ".jpg")
                im.save(p + ".part", format="JPEG", quality=84, **extra)
                os.replace(p + ".part", p)
            im.thumbnail((640, 640), Image.LANCZOS)
            im.save(os.path.join(out, "thumbs", uuid + ".jpg"), quality=80, **extra)
            return uuid, 2 if large else 1
        except Exception:
            continue
    return uuid, 0


def in_parallel(fn, jobs, seconds, done):
    """Run jobs in chunks and stop between chunks once the time is up. True when all are done."""
    start = time.time()
    with cf.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
        for i in range(0, len(jobs), 128):
            if seconds and time.time() - start > seconds:
                return False
            done.update(pool.map(fn, jobs[i:i + 128], chunksize=8))
    return True


# ---------- grouping ----------

def group(items, feats):
    """Look-alike sets, best photo first. The same input always gives the same output."""
    import numpy as np
    L = sorted((x for x in items.values() if isinstance(feats.get(x["uuid"]), list)), key=lambda x: (x["t"], x["uuid"]))
    if not L:
        return []
    F = [feats[x["uuid"]] for x in L]
    H = np.array([np.frombuffer(bytes.fromhex(f[0]), np.uint8) for f in F])
    C = np.array([np.frombuffer(base64.b64decode(f[1]), np.uint8) for f in F]).astype(np.int16)
    ones = np.array([bin(i).count("1") for i in range(256)], np.uint8)
    diff = lambda i, j: (int(ones[H[i] ^ H[j]].sum()), float(np.abs(C[i] - C[j]).mean()))
    parent = list(range(len(L)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        i, j = find(i), find(j)
        if i != j:
            parent[max(i, j)] = min(i, j)
    # Similar photos taken close together.
    for i, x in enumerate(L):
        if x["kind"] != 0 or x["shot"]:
            continue
        for j in range(i + 1, min(i + NEAR_WINDOW, len(L))):
            y = L[j]
            if y["t"] - x["t"] > NEAR_SECONDS:
                break
            if y["kind"] == 0 and not y["shot"]:
                h, d = diff(i, j)
                if any(h <= a and d <= b for a, b in NEAR):
                    join(i, j)
    # Copies of the same picture anywhere in the library. Two fingerprints that differ in at most
    # 3 bits must agree on at least one quarter, so only items sharing a quarter are compared.
    for q in range(4):
        buckets = collections.defaultdict(list)
        for i in range(len(L)):
            if F[i][4] >= 12:  # skip near-blank pictures, which all look alike
                buckets[H[i][q * 4:q * 4 + 4].tobytes()].append(i)
        for b in buckets.values():
            for n, i in enumerate(b[:-1]):
                rest = np.array(b[n + 1:])
                for j in rest[ones[H[rest] ^ H[i]].sum(1) <= COPY_BITS]:
                    x, y = L[i], L[int(j)]
                    if (x["kind"] == y["kind"] and np.abs(C[i] - C[j]).mean() <= COPY_COLOR
                            and abs(x["w"] / max(x["h"], 1) - y["w"] / max(y["h"], 1)) <= .05
                            and (x["kind"] == 0 or abs(x["dur"] - y["dur"]) <= .6)):
                        join(i, int(j))
    sets = collections.defaultdict(list)
    for i in range(len(L)):
        sets[find(i)].append(i)

    def rank(i):
        x = L[i]
        beauty = (x["aes"] or 0) + .8 * x["fq"] + .15 * min(float(np.log1p(F[i][2])) / 8, 1)
        return (-(x["fav"] or 0), -int(bool(x["edited"])), -beauty, -x["bytes"], x["uuid"])
    out = []
    for s in sets.values():
        if len(s) < 2:
            continue
        s.sort(key=rank)
        row = [[L[s[0]]["uuid"], 0]]
        for i in s[1:]:
            h, d = diff(s[0], i)
            row.append([L[i]["uuid"], int(not L[i]["fav"] and not L[i]["edited"] and h <= TICK[0] and d <= TICK[1])])
        out.append(row)
    out.sort(key=lambda r: (-sum(items[u]["bytes"] for u, _ in r[1:]), r[0][0]))
    return out


def junk_score(x, f):
    lap, mean, std = f[2:5]
    fail = x["fail"] or 0
    return (2 * (std < 22) + (std < 32) + 2 * (lap < 120) + (lap < 240) + 2 * (mean < 25) + (mean < 40)
            + (x["aes"] is not None and x["aes"] < .2) + 2 * (fail < -.15) + (fail < -.05))


def accidental_candidates(items, feats):
    photos, videos = [], []
    for u, x in items.items():
        f = feats.get(u)
        if not isinstance(f, list) or x["fav"] or x["shot"] or x["nf"]:
            continue
        s = junk_score(x, f)
        if x["kind"] == 0 and x["app"] in (None, "com.apple.camera"):
            if s >= 3 or (s >= 2 and (x["aes"] or 0) < .25) or (x["aes"] is not None and x["aes"] < .13):
                photos.append((-s, x["t"], u))
        elif x["kind"] == 1 and (x["dur"] < 3 or s >= 3):
            videos.append((-s, x["t"], u))
    return [u for *_, u in sorted(photos)] + [u for *_, u in sorted(videos)]


# ---------- commands ----------

def state(a):
    s = jload(os.path.join(a.work, "state.json"), {})
    for k, v in (("reviewed", []), ("batches", [])):
        s.setdefault(k, v)
    return s


def save_state(a, s):
    jsave(os.path.join(a.work, "state.json"), s)


def scan_data(a):
    s = jload(os.path.join(a.work, "scan.json"))
    if not s:
        raise Problem("Run scan first.")
    return s


def cmd_doctor(a):
    for m, need in (("numpy", True), ("PIL", True), ("pillow_heif", False)):
        try:
            __import__(m)
            print(f"ok       {m}")
        except ImportError:
            print(f"{'MISSING' if need else 'optional'}  {m}" + ("" if need else ": without it, some previews stay small"))
            if need:
                raise Problem("Install the packages in requirements.txt.")
    c = open_catalog(a)
    x = assets(c)
    n = collections.Counter(i["kind"] for i in x.values())
    print(f"ok       catalog: {n[0]} photos and {n[1]} videos, {human(sum(i['bytes'] for i in x.values()))} at full size")
    free = shutil.disk_usage(a.work).free
    print(f"{'ok' if free > 5e9 else 'LOW'}       {human(free)} free where the review page will go")


def cmd_scan(a):
    lib = library_path(a)
    c = open_catalog(a)
    items = assets(c)
    files = index_files(lib)
    cache = jload(os.path.join(a.work, "features.json"), {})
    cache = {u: f for u, f in cache.items() if u in items and isinstance(f, list)}
    jobs = []
    for u in sorted(items):
        p = files.get(u, {})
        src = p.get("small") or p.get("mid") or p.get("big") or (p.get("orig") if items[u]["kind"] == 0 else None)
        if src and u not in cache:
            jobs.append((u, src))
    finished = in_parallel(features, jobs, a.seconds, cache)
    jsave(os.path.join(a.work, "features.json"), cache)
    good = sum(isinstance(cache.get(u), list) for u in items)
    if not finished:
        print(f"{good} of {len(items)} indexed. Run scan again to continue.")
        return 3
    sets = group(items, cache)
    cand = accidental_candidates(items, cache)
    jsave(os.path.join(a.work, "scan.json"), {"version": VERSION, "items": items, "sets": sets, "candidates": cand,
          "sources": {u: files[u] for u in items if u in files}})
    extra = [u for s in sets for u, _ in s[1:]]
    tick = [u for s in sets for u, t in s if t]
    size = lambda L: human(sum(items[u]["bytes"] for u in L))
    print(f"indexed      {good} of {len(items)} items ({len(items) - good} have no local preview)")
    print(f"look-alikes  {len(sets)} sets, {len(extra)} extras ({size(extra)}), {len(tick)} suggested ({size(tick)})")
    print(f"accidental   {len(cand)} candidates to look over")


def cmd_sheets(a):
    from PIL import Image, ImageDraw
    s = scan_data(a)
    out = os.path.join(a.work, "sheets")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    size, cols, rows = 112, 14, 10
    per = cols * rows
    for k in range(0, len(s["candidates"]), per):
        W = Image.new("RGB", (cols * size, rows * (size + 12)), "white")
        d = ImageDraw.Draw(W)
        for i, u in enumerate(s["candidates"][k:k + per]):
            x, p = s["items"][u], s["sources"][u]
            left, top = i % cols * size, i // cols * (size + 12)
            d.text((left, top), f"{k + i}" + (f" {x['dur']:.0f}s" if x["kind"] else ""), fill="red")
            try:
                im, _ = open_image(p.get("small") or p.get("mid") or p.get("big") or p.get("orig"))
                im.thumbnail((size - 3, size - 3))
                W.paste(im, (left, top + 12))
            except Exception:
                d.text((left, top + 40), "no preview", fill="black")
        f = os.path.join(out, f"sheet-{k // per + 1:02d}.jpg")
        W.save(f, quality=82)
        print(f)
    print(f"{len(s['candidates'])} candidates. Pass the numbers of real accidents to page --accidental.")


def numbers(text, limit):
    out = []
    for part in filter(None, (text or "").replace(" ", "").split(",")):
        lo, _, hi = part.partition("-")
        try:
            lo, hi = int(lo), int(hi or lo)
        except ValueError:
            raise Problem(f"--accidental takes numbers and ranges, such as 3,8,12-15 (got {part!r}).")
        if not 0 <= lo <= hi < limit:
            raise Problem(f"--accidental {part} is outside 0-{limit - 1}.")
        out += range(lo, hi + 1)
    return sorted(set(out))


def cmd_page(a):
    s, st = scan_data(a), state(a)
    items, src = s["items"], s["sources"]
    now = assets(open_catalog(a))  # leave out anything deleted since the scan
    reviewed = set(st["reviewed"])
    sets = []
    for g in s["sets"]:
        g = [(u, t) for u, t in g if u in now]
        if len(g) > 1 and not all(u in reviewed for u, _ in g):
            sets.append(g)
    accidental = [s["candidates"][i] for i in numbers(a.accidental, len(s["candidates"]))]
    accidental = [u for u in accidental if u in now and u not in reviewed]
    used = {u for g in sets for u, _ in g} | set(accidental)
    videos = sorted((u for u in now if u in items and now[u]["kind"] == 1 and u not in used and u not in reviewed),
                    key=lambda u: (-now[u]["bytes"], u))[:a.videos]
    out = a.out
    for d in ("", "thumbs", "large"):
        os.makedirs(os.path.join(out, d), exist_ok=True)
    wanted = [u for g in sets for u, _ in g] + accidental + videos
    done = {u: r for u, r in jload(os.path.join(a.work, "rendered.json"), {}).items()
            if os.path.exists(os.path.join(out, "thumbs", u + ".jpg"))}
    jobs = []
    for u in dict.fromkeys(wanted):
        p = src.get(u, {})
        best = p.get("big") or p.get("mid") if now[u]["edited"] or now[u]["kind"] else p.get("big") or p.get("orig") or p.get("mid")
        if u not in done:
            jobs.append((u, best, p.get("small") or p.get("mid"), out))
    finished = in_parallel(render, jobs, a.seconds, done)
    jsave(os.path.join(a.work, "rendered.json"), done)
    if not finished:
        print(f"{len(done)} of {len(set(wanted))} pictures ready. Run page again to continue.")
        return 3

    def row(u, t=0):
        x = now[u]
        when = datetime.datetime.fromtimestamp(x["t"] + APPLE_EPOCH, datetime.timezone.utc).strftime("%d %b %Y")
        return [u, x["bytes"], when, x["kind"], round(x["dur"]), int(bool(t) and not x["fav"]), int(bool(x["fav"])),
                x["name"] or "", int(done.get(u) == 2), location(x),
                (x["place"] or "").replace("\xa0", " ") if location(x) else ""]
    lib = hashlib.sha256(os.path.abspath(library_path(a)).encode()).hexdigest()[:12]
    data = {"id": lib, "sets": [[row(u, t) for u, t in g] for g in sets],
            "accidental": [row(u, now[u]["kind"] == 0) for u in accidental], "videos": [row(u) for u in videos]}
    jsave(os.path.join(a.work, "page.json"), data)
    with open(os.path.join(out, "data.js"), "w", encoding="utf-8") as f:
        f.write("const D=" + json.dumps(data, separators=(",", ":")).replace("</", "<\\/"))
    shutil.copyfile(os.path.join(HERE, "..", "assets", "review.html"), os.path.join(out, "Review photos.html"))
    shutil.copyfile(os.path.join(HERE, "..", "assets", "map.js"), os.path.join(out, "map.js"))
    sharp = sum(r[8] for g in data["sets"] for r in g)
    print(f"{os.path.join(out, 'Review photos.html')}\n{len(sets)} look-alike sets, {len(accidental)} accidental, "
          f"{len(videos)} biggest videos. {sharp} of {sum(map(len, sets))} look-alikes have a sharp preview.")


def key(g):
    return "|".join(sorted(r[0][:13] for r in g))


def newest_export(a):
    if a.export:
        return os.path.expanduser(a.export)
    found = glob.glob(os.path.expanduser("~/Downloads/photo-declutter-committed*.json"))
    if not found:
        raise Problem("No export found in ~/Downloads. Pass its path with --export.")
    return max(found, key=os.path.getmtime)


def cmd_batch(a):
    st, page = state(a), jload(os.path.join(a.work, "page.json"))
    if not page:
        raise Problem("Run page first.")
    path = newest_export(a)
    e = jload(path)
    if not isinstance(e, dict) or e.get("tool") != "agentic-photo-declutter" or not isinstance(e.get("delete"), list):
        raise Problem(f"{path} isn't an export from the review page.")
    if e.get("library") != page["id"]:
        raise Stop("That export belongs to a different Photos library.")
    now = assets(open_catalog(a))
    units = [("set", g) for g in page["sets"]] + [("one", [r]) for k in ("accidental", "videos") for r in page[k]]
    committed = set(e.get("committed", []))
    units = [(k, g) for k, g in units if key(g) in committed]
    marked, before = set(e["delete"]), {u for b in st["batches"] for u in b["asked"]}
    take, skipped, names = [], collections.Counter(), {}
    favorites, whole = [], []
    for kind, g in units:
        ids = [r[0] for r in g]
        names.update({r[0]: (r[7], r[2]) for r in g})
        if kind == "set" and not [u for u in ids if u in now and u not in marked]:
            whole.append(ids)  # never empty a whole set, whatever the export says
            continue
        for u in ids:
            if u not in marked:
                continue
            if u in before:
                skipped["already in an earlier batch"] += 1
            elif u not in now:
                skipped["no longer in the library"] += 1
            elif now[u]["fav"]:
                favorites.append(u)
            else:
                take.append(u)
    known = {r[0] for _, g in units for r in g}
    skipped["not on a committed page"] = len(marked - known)
    take = sorted(set(take))
    print(f"export     {path}")
    for k, v in sorted(skipped.items()):
        if v:
            print(f"skipped    {v} {k}")
    for u in favorites:
        print(f"favorite   {names[u][0]} ({names[u][1]}) is a favorite, so it was left out")
    for ids in whole:
        print(f"whole set  {', '.join(names[u][0] for u in ids)}: every photo was marked, so the set was left alone")
    st["reviewed"] = sorted(set(st["reviewed"]) | {r[0] for k, g in units for r in g if [x[0] for x in g] not in whole})
    save_state(a, st)
    if not take:
        print("Nothing new to delete.")
        return 0
    n = max([b["n"] for b in st["batches"]], default=0) + 1
    title = f"To delete {n} - review first"
    st["batches"].append({"n": n, "album": title, "items": take, "asked": sorted(set(take) | set(favorites)), "done": False})
    script = os.path.join(a.work, f"gather-{n}.applescript")
    ids = ", ".join(f'"{u}/L0/001"' for u in take)
    with open(script, "w", encoding="utf-8") as f:
        f.write(f'''-- Puts {len(take)} items in the album "{title}". It does not delete anything.
set wantedIDs to {{{ids}}}
set albumName to "{title}"
set found to {{}}
set missing to 0
tell application "Photos"
	repeat with i in wantedIDs
		try
			set end of found to media item id (contents of i)
		on error
			set missing to missing + 1
		end try
	end repeat
	if not (exists album albumName) then make new album named albumName
	add found to album albumName
	set n to count of media items of album albumName
end tell
return "In album: " & n & ", not found: " & missing
''')
    save_state(a, st)
    print(f"batch {n}    {len(take)} items, {human(sum(now[u]['bytes'] for u in take))} at full size\nalbum      {title}\nscript     {script}")


def last_batch(a, st):
    todo = [b for b in st["batches"] if not b["done"] and (a.batch is None or b["n"] == a.batch)]
    if not todo:
        raise Problem("There's no open batch" + (f" {a.batch}." if a.batch else "."))
    return todo[-1]


def cmd_gather(a):
    b = last_batch(a, state(a))
    if sys.platform != "darwin" or not shutil.which("osascript"):
        raise Problem(f"Open gather-{b['n']}.applescript in Script Editor on the Mac and click Run.")
    r = subprocess.run(["osascript", os.path.join(a.work, f"gather-{b['n']}.applescript")], capture_output=True, text=True)
    if r.returncode:
        raise Problem(f"Photos didn't run the script: {r.stderr.strip()}")
    print(r.stdout.strip())


def cmd_check_album(a):
    st = state(a)
    b = last_batch(a, st)
    c = open_catalog(a)
    got = album_members(c, b["album"])
    if got is None:
        raise Problem(f'The album "{b["album"]}" doesn\'t exist yet. Run gather first.')
    everything, mine = assets(c, everything=True), assets(c)
    stray = got - set(b["items"])
    favorites = [u for u in got if everything.get(u, {}).get("fav")]
    not_mine = [u for u in got if u not in mine]
    if stray:
        raise Stop(f"{len(stray)} items in the album aren't in the batch. Don't delete; remove them from the album first.")
    if favorites:
        raise Stop(f"{len(favorites)} items in the album are favorites now. Don't delete; remove them from the album first.")
    if not_mine:
        raise Stop(f"{len(not_mine)} items in the album are hidden or shared. Don't delete; remove them from the album first.")
    if not got:
        raise Stop("The album is empty.")
    jsave(os.path.join(a.work, f"before-{b['n']}.json"), {"live": sorted(everything), "album": sorted(got)})
    kept = len(b["items"]) - len(got)
    print(f'ok: "{b["album"]}" holds {len(got)} items, all from batch {b["n"]}' + (f"; {kept} from the batch aren't in it" if kept else "") + ".")
    print(f"Photos should offer to delete exactly {len(got)}.")


def cmd_verify(a):
    st = state(a)
    b = last_batch(a, st)
    before = jload(os.path.join(a.work, f"before-{b['n']}.json"))
    if not before:
        raise Problem("Run check-album before deleting, so there's something to compare with.")
    c = open_catalog(a)
    now = set(assets(c, everything=True))
    gone, album = set(before["live"]) - now, set(before["album"])
    trash = {r[0] for r in c.execute("select ZUUID from ZASSET where ZTRASHEDSTATE=1")}
    if gone - album:
        raise Stop(f"{len(gone - album)} items outside the album also left the library. Check Recently Deleted in Photos now.")
    if album - gone:
        raise Stop(f"{len(album - gone)} of {len(album)} items are still in the library. If you just deleted them, wait a moment and run verify again.")
    b["done"] = True
    save_state(a, st)
    print(f"ok: exactly {len(gone)} items were removed and {len(album & trash)} can be recovered from Recently Deleted.")


def cmd_discard(a):
    st = state(a)
    b = last_batch(a, st)
    st["batches"].remove(b)
    st["reviewed"] = sorted(set(st["reviewed"]) - set(b["asked"]))
    save_state(a, st)
    print(f'Batch {b["n"]} forgotten. If the album "{b["album"]}" exists, delete the album in Photos; its photos stay in the library.')


def cmd_status(a):
    st, page = state(a), jload(os.path.join(a.work, "page.json"))
    if page:
        print(f"page       {len(page['sets'])} sets, {len(page['accidental'])} accidental, {len(page['videos'])} videos")
    for b in st["batches"]:
        print(f"batch {b['n']}    {len(b['items'])} items, {'deleted and verified' if b['done'] else 'open'}")
    if not st["batches"]:
        print("No batches yet.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices="doctor scan sheets page batch gather check-album verify discard status".split())
    p.add_argument("--library", default="~/Pictures/Photos Library.photoslibrary")
    p.add_argument("--work", default="~/.agentic-photo-declutter", help="where the index and progress are kept")
    p.add_argument("--out", default="~/Downloads/Photo declutter review", help="folder for the review page")
    p.add_argument("--seconds", type=float, default=0, help="scan and page: stop after this long and exit 3")
    p.add_argument("--accidental", help="page: sheet numbers of accidental shots, such as 3,8,12-15")
    p.add_argument("--videos", type=int, default=200, help="page: how many of the biggest videos to list")
    p.add_argument("--export", help="batch: the exported file (default: newest in ~/Downloads)")
    p.add_argument("--batch", type=int, help="gather, check-album, verify, discard: batch number")
    a = p.parse_args(argv)
    a.work, a.out = (os.path.abspath(os.path.expanduser(x)) for x in (a.work, a.out))
    os.makedirs(a.work, mode=0o700, exist_ok=True)
    try:
        return globals()["cmd_" + a.command.replace("-", "_")](a) or 0
    except Stop as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 2
    except Problem as e:
        print(f"Problem: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
