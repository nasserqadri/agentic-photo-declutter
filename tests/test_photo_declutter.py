"""End-to-end tests on a small made-up Photos library. No real photos are used."""
import contextlib, io, os, sqlite3, sys, tempfile, unittest, uuid
import numpy as np
from PIL import Image

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "plugins", "agentic-photo-declutter", "skills", "agentic-photo-declutter", "scripts"))
import photo_declutter as pc

NAMES = "a1 a2 a3 b1 b2 far copy1 copy2 black fav1 fav2 hidden shared video".split()
ID = {n: str(uuid.uuid5(uuid.NAMESPACE_DNS, n)).upper() for n in NAMES}


def picture(seed, shift=0):
    r = np.random.default_rng(seed)
    im = Image.fromarray(r.integers(0, 256, (6, 5, 3), np.uint8)).resize((270, 360), Image.BICUBIC)
    return Image.fromarray(np.clip(np.asarray(im).astype(int) + shift, 0, 255).astype(np.uint8))


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.lib, self.work, self.out = (os.path.join(t, x) for x in ("L.photoslibrary", "work", "out"))
        os.makedirs(os.path.join(self.lib, "database"))
        d = os.path.join(self.lib, "resources", "derivatives", "0")
        os.makedirs(d)
        self.db = os.path.join(self.lib, "database", "Photos.sqlite")
        c = sqlite3.connect(self.db)
        c.executescript("""
        create table ZASSET(Z_PK integer primary key,ZUUID,ZKIND,ZDATECREATED,ZTRASHEDSTATE,ZFAVORITE,ZOVERALLAESTHETICSCORE,
          ZDURATION,ZWIDTH,ZHEIGHT,ZISDETECTEDSCREENSHOT,ZADJUSTMENTSSTATE,ZBUNDLESCOPE,ZVISIBILITYSTATE,ZHIDDEN,
          ZACTIVELIBRARYSCOPEPARTICIPATIONSTATE);
        create table ZADDITIONALASSETATTRIBUTES(ZASSET,ZORIGINALFILESIZE,ZORIGINALFILENAME,ZIMPORTEDBYBUNDLEIDENTIFIER);
        create table ZDETECTEDFACE(ZASSETFORFACE,ZQUALITY);
        create table ZCOMPUTEDASSETATTRIBUTES(ZASSET,ZFAILURESCORE);
        create table ZINTERNALRESOURCE(ZASSET,ZRESOURCETYPE,ZVERSION,ZDATALENGTH);
        create table ZGENERICALBUM(Z_PK integer primary key,ZTITLE,ZTRASHEDSTATE);
        create table Z_35ASSETS(Z_35ALBUMS,Z_3ASSETS,Z_FOK_3ASSETS);""")
        spec = {"a1": (1, 0, 100), "a2": (1, 3, 105), "a3": (1, 6, 110), "b1": (2, 0, 5000), "b2": (2, 4, 5005),
                "far": (3, 0, 9000), "copy1": (4, 0, 20000), "copy2": (4, 0, 900000), "black": (None, 0, 30000),
                "fav1": (5, 0, 40000), "fav2": (5, 2, 40003), "hidden": (1, 1, 103), "shared": (1, 2, 104), "video": (6, 0, 50000)}
        for i, n in enumerate(NAMES, 1):
            seed, shift, when = spec[n]
            im = Image.new("RGB", (270, 360), (2, 2, 2)) if seed is None else picture(seed, shift)
            im.save(os.path.join(d, ID[n] + "_4_5005_c.jpeg"), quality=95)
            c.execute("insert into ZASSET values(?,?,?,?,0,?,?,?,?,?,0,0,0,0,?,?)",
                      (i, ID[n], int(n == "video"), when, int(n in ("fav1", "fav2")), .01 if n == "black" else .5 - i / 1000,
                       9 if n == "video" else 0, 3024, 4032, int(n == "hidden"), int(n == "shared")))
            c.execute("insert into ZADDITIONALASSETATTRIBUTES values(?,?,?,'com.apple.camera')", (i, 1000 + i, n + ".HEIC"))
        c.commit()
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *args, code=0):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            r = pc.main([*args, "--library", self.lib, "--work", self.work, "--out", self.out])
        self.assertEqual(r, code, o.getvalue() + e.getvalue())
        return o.getvalue() + e.getvalue()

    def read(self, p):
        with open(p, "rb") as f:
            return f.read()

    def sql(self, q, *p):
        c = sqlite3.connect(self.db)
        c.execute(q, p)
        c.commit()
        c.close()

    def ready(self, accidental=None):
        self.run_tool("scan")
        self.run_tool("page", *(["--accidental", accidental] if accidental else []))
        return pc.jload(os.path.join(self.work, "page.json"))

    def export(self, page, marked, groups, library=None):
        p = os.path.join(self.tmp.name, "export.json")
        pc.jsave(p, {"tool": "agentic-photo-declutter", "version": 1, "library": library or page["id"],
                     "delete": [ID[m] for m in marked], "committed": [pc.key(g) for g in groups]})
        return p

    def set_of(self, page, name):
        return next(g for g in page["sets"] if ID[name] in [r[0] for r in g])

    def fill_album(self, names, title="To delete 1 - review first"):
        self.sql("insert into ZGENERICALBUM values(1,?,0)", title)
        for n in names:
            self.sql("insert into Z_35ASSETS values(1,?,0)", NAMES.index(n) + 1)

    def batch(self, marked, name="a1"):
        page = self.ready()
        return self.run_tool("batch", "--export", self.export(page, marked, [self.set_of(page, name)]))

    def test_groups_look_alikes_and_copies_only(self):
        page = self.ready()
        got = {frozenset(n for n in NAMES if ID[n] in [r[0] for r in g]) for g in page["sets"]}
        self.assertEqual(got, {frozenset(("a1", "a2", "a3")), frozenset(("b1", "b2")), frozenset(("copy1", "copy2")),
                               frozenset(("fav1", "fav2"))})

    def test_same_library_gives_same_result(self):
        self.run_tool("scan")
        first = self.read(os.path.join(self.work, "scan.json"))
        for f in ("scan.json", "features.json"):
            os.remove(os.path.join(self.work, f))
        self.run_tool("scan")
        self.assertEqual(first, self.read(os.path.join(self.work, "scan.json")))

    def test_favorites_are_never_suggested_or_batched(self):
        page = self.ready()
        g = self.set_of(page, "fav1")
        self.assertEqual([r[5] for r in g], [0, 0])
        self.sql("update ZASSET set ZFAVORITE=0 where ZUUID=?", ID["fav2"])
        out = self.run_tool("batch", "--export", self.export(page, ["fav1"], [g]))
        self.assertIn("fav1.HEIC", out)
        self.assertIn("Nothing new", out)

    def test_never_empties_a_whole_set(self):
        self.assertIn("left alone", self.batch(["a1", "a2", "a3"]))
        self.assertEqual(pc.jload(os.path.join(self.work, "state.json"))["batches"], [])

    def test_set_whose_keeper_is_already_gone_is_left_alone(self):
        page = self.ready()
        self.sql("update ZASSET set ZTRASHEDSTATE=1 where ZUUID=?", ID["a1"])
        self.assertIn("left alone", self.run_tool("batch", "--export", self.export(page, ["a2", "a3"], [self.set_of(page, "a1")])))

    def test_uncommitted_marks_are_ignored(self):
        page = self.ready()
        out = self.run_tool("batch", "--export", self.export(page, ["a2", "b2"], [self.set_of(page, "a1")]))
        self.assertIn("1 not on a committed page", out)
        self.assertIn("batch 1    1 items", out)

    def test_export_from_another_library_is_refused(self):
        page = self.ready()
        self.run_tool("batch", "--export", self.export(page, ["a2"], page["sets"], library="other"), code=2)

    def test_second_export_skips_the_first_batch(self):
        page = self.ready()
        p = self.export(page, ["a2"], [self.set_of(page, "a1")])
        self.run_tool("batch", "--export", p)
        self.assertIn("already in an earlier batch", self.run_tool("batch", "--export", p))
        self.run_tool("discard")
        self.assertIn("batch 1    1 items", self.run_tool("batch", "--export", p))

    def test_script_only_gathers(self):
        self.batch(["a2", "a3"])
        s = self.read(os.path.join(self.work, "gather-1.applescript"))
        self.assertEqual(s.count(b"/L0/001"), 2)
        self.assertNotIn(b"\tdelete", s)

    def test_album_with_anything_else_in_it_stops(self):
        self.batch(["a2", "a3"])
        self.run_tool("check-album", code=1)
        self.fill_album(["a2", "far"])
        self.run_tool("check-album", code=2)

    def test_album_item_made_a_favorite_later_stops(self):
        self.batch(["a2", "a3"])
        self.fill_album(["a2", "a3"])
        self.sql("update ZASSET set ZFAVORITE=1 where ZUUID=?", ID["a3"])
        self.run_tool("check-album", code=2)

    def test_verify(self):
        self.batch(["a2", "a3"])
        self.run_tool("verify", code=1)
        self.fill_album(["a2"])  # the person took a3 out
        self.assertIn("holds 1 items", self.run_tool("check-album"))
        self.run_tool("verify", code=2)
        self.sql("update ZASSET set ZTRASHEDSTATE=1 where ZUUID=?", ID["a2"])
        self.assertIn("exactly 1 items", self.run_tool("verify"))
        self.run_tool("scan")
        self.run_tool("page")
        page = pc.jload(os.path.join(self.work, "page.json"))
        self.assertFalse(any(ID["a1"] in [r[0] for r in g] for g in page["sets"]))  # reviewed sets stay done

    def test_verify_catches_anything_extra(self):
        self.batch(["a2"])
        self.fill_album(["a2"])
        self.run_tool("check-album")
        for n in ("a2", "far"):
            self.sql("update ZASSET set ZTRASHEDSTATE=1 where ZUUID=?", ID[n])
        self.assertIn("outside the album", self.run_tool("verify", code=2))

    def test_accidental_numbers(self):
        self.run_tool("scan")
        s = pc.jload(os.path.join(self.work, "scan.json"))
        self.assertIn(ID["black"], s["candidates"])
        self.assertTrue(self.run_tool("sheets"))
        page = self.ready(str(s["candidates"].index(ID["black"])))
        self.assertEqual([r[0] for r in page["accidental"]], [ID["black"]])
        self.run_tool("page", "--accidental", "999", code=1)

    def test_locations_for_the_map(self):
        for q in ("alter table ZASSET add ZLATITUDE", "alter table ZASSET add ZLONGITUDE", "alter table ZASSET add ZMOMENT",
                  "create table ZMOMENT(Z_PK integer primary key,ZTITLE)", "insert into ZMOMENT values(1,'Old\xa0Town')",
                  "update ZASSET set ZLATITUDE=-180,ZLONGITUDE=-180,ZMOMENT=1"):
            self.sql(q)
        self.sql("update ZASSET set ZLATITUDE=48.20849,ZLONGITUDE=16.37208 where ZUUID=?", ID["a1"])
        rows = {r[0]: r[9:] for r in self.set_of(self.ready(), "a1")}
        self.assertEqual(rows[ID["a1"]], [[48.21, 16.37], "Old Town"])
        self.assertEqual(rows[ID["a2"]], [None, ""])  # Photos uses -180 for "no location"
        self.assertTrue(os.path.exists(os.path.join(self.out, "map.js")))

    def test_catalog_without_locations_still_works(self):
        self.assertEqual({tuple(r[9:]) for g in self.ready()["sets"] for r in g}, {(None, "")})

    def test_library_is_not_modified(self):
        before = self.read(self.db)
        self.batch(["a2"])
        self.assertEqual(before, self.read(self.db))


if __name__ == "__main__":
    unittest.main()
