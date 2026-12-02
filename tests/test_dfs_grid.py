"""DFS 5 km grid numbers (동네예보 nx, ny) — the conversion, everything that depends on it, and the committed snapshots.

Until 2026-12-02 the numbers were one too large on both axes (X0/Y0 = 43/136 combined with the +1.5 rounding of
KMA's C sample, which uses 42/135), so each cell read the forecast of the grid point 5 km east and 5 km north.
"""
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "work"))

import fetch_kma_forecast as fc  # noqa: E402
import weather_collect  # noqa: E402

DATA = ROOT / "outputs" / "jeju_dashboard" / "data"
JS_SOURCES = [ROOT / "work" / "dashboard_src" / "body.html", ROOT / "outputs" / "jeju_dashboard" / "index.html", ROOT / "outputs" / "jeju_dashboard" / "standalone.template.html"]


def js_dfs(path):
    """Source of the dashboard's dfsXY function."""
    text = path.read_text("utf-8")
    start = text.index("function dfsXY(lon,lat){")
    return text[start:text.index("}", text.index("return Math.floor", start)) + 1]


def js_doc_fixers(path):
    """Source of the dashboard's fixForecastDoc and fixLevelsDoc functions."""
    text = path.read_text("utf-8")
    return text[text.index("function fixForecastDoc(d){"):text.index("function fcKey(")]


# A forecast document as the fetcher wrote it before the correction. Cells of the real grid points 52,35 and 53,35
# were numbered 53,36 and 54,36, so the description of 53,35's cells (the summit, 1400 m) sits under 54,36 while the
# values under 53,35 are what the API returned for 53,35. 54,36 itself stood for no cells of its own in this example.
OLD_FORECAST = {
    "schema_version": 1, "base_time_kst": "2026-10-18T22:30:00+09:00", "hours": ["202610182300"], "point_count": 3,
    "points": {
        "53,35": {"nx": 53, "ny": 35, "lon": 126.49, "lat": 33.32, "cells": 90, "elev_m": 600.0, "hours": {"202610182300": {"t1h": "9"}}},
        "53,36": {"nx": 53, "ny": 36, "lon": 126.49, "lat": 33.36, "cells": 95, "elev_m": 900.0, "hours": {"202610182300": {"t1h": "14"}}},
        "54,36": {"nx": 54, "ny": 36, "lon": 126.545, "lat": 33.364, "cells": 100, "elev_m": 1400.0, "hours": {"202610182300": {"t1h": "17"}}},
    },
}
OLD_LEVELS = {"schema_version": 1, "hours": ["202610182300"], "points": {"54,36": {"202610182300": {"t850": 8.1}}, "47,35": {"202610182300": {"t850": 9.4}}}}


class DfsGridTests(unittest.TestCase):
    def test_known_grid_numbers(self):
        self.assertEqual(fc.dfs_xy(126.0, 38.0), (43, 136), "projection origin")
        self.assertEqual(fc.dfs_xy(126.9706519, 37.5841367), (60, 127), "서울 종로구 청운효자동 (KMA grid table)")
        self.assertEqual(fc.dfs_xy(126.50033, 33.48569), (52, 38), "제주특별자치도 (KMA grid table)")
        self.assertEqual(fc.dfs_xy(126.5332083, 33.4963111), (53, 38), "제주시 (KMA grid table)")
        fc.check_dfs_anchors()

    def test_summit_is_53_35_everywhere(self):
        self.assertEqual(fc.dfs_xy(*fc.SUMMIT_LONLAT), (53, 35))
        self.assertEqual(fc.summit_key(), "53,35")
        self.assertEqual((weather_collect.SUMMIT_NX, weather_collect.SUMMIT_NY), fc.dfs_xy(*fc.SUMMIT_LONLAT))
        for path in [ROOT / "weather_collect.py", ROOT / "work" / "dashboard_src" / "body.html", ROOT / "Geo Data Analyst" / "scripts" / "make_design_figures.py", ROOT / "Geo Data Analyst" / "scripts" / "fetch_kim_levels.py"]:
            text = path.read_text("utf-8")
            self.assertNotRegex(text, r"nx=54|\['54,36'\]|get\('54,36'", f"{path.name} still reads the old summit point")

    def test_neighbouring_cells_are_one_grid_step_apart(self):
        # 5 km east is the next nx, 5 km north the next ny (about 0.054 deg lon, 0.045 deg lat at 33.4N)
        x, y = fc.dfs_xy(126.55, 33.40)
        self.assertEqual(fc.dfs_xy(126.55 + 0.054, 33.40), (x + 1, y))
        self.assertEqual(fc.dfs_xy(126.55, 33.40 + 0.0452), (x, y + 1))

    def test_converter_reply_is_compared_by_value(self):
        self.assertEqual(fc.parse_converter_xy("#START7777\n# LON, LAT, X, Y\n 126.531200,  33.361700,  53,  35\n#7777END\n"), (53, 35))
        self.assertEqual(fc.parse_converter_xy(" 126.531200,  33.361700,  53,  35"), (53, 35))
        # the old check passed whenever our numbers appeared anywhere in the reply: '54' and '36' both occur in this
        # line although the grid point is 53,35
        self.assertEqual(fc.parse_converter_xy(" 126.540000,  33.361700,  53,  35"), (53, 35))
        self.assertIsNone(fc.parse_converter_xy("ERROR: unauthorized"))
        self.assertIsNone(fc.parse_converter_xy(""))

    def test_dashboard_uses_the_same_conversion(self):
        source = js_dfs(JS_SOURCES[0])
        self.assertIn("+43+0.5)", source); self.assertIn("+136+0.5)", source)
        self.assertNotIn("1.5)", source)
        for path in JS_SOURCES[1:]:
            self.assertEqual(js_dfs(path), source, f"{path.name} was not rebuilt (python work/build_dashboard.py)")
            self.assertIn("const SUMMIT_KEY=dfsXY(126.5357,33.3610);", path.read_text("utf-8"))
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed: the JavaScript was compared as text only")
        points = [(lon, lat) for _, lon, lat, _ in fc.DFS_ANCHORS] + [(126.18, 33.30), (126.93, 33.46), (126.3, 33.95), (129.03, 35.10)]
        script = source + ";console.log(JSON.stringify(" + json.dumps(points) + ".map(p=>dfsXY(p[0],p[1]))))"
        got = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, ["%d,%d" % fc.dfs_xy(lon, lat) for lon, lat in points])

    def test_committed_snapshots_follow_the_conversion(self):
        grid = json.loads((DATA / "grid.geojson").read_text("utf-8"))
        mapped = fc.cell_points(grid)
        forecast = json.loads((DATA / "forecast.json").read_text("utf-8"))
        levels = json.loads((DATA / "levels.json").read_text("utf-8"))
        self.assertEqual(sum(p["cells"] for p in mapped.values()), len(grid["features"]))
        for key, point in forecast["points"].items():
            self.assertIn(key, mapped, f"forecast point {key} has no cells")
            for field in ("nx", "ny", "lon", "lat", "cells", "elev_m"):
                self.assertEqual(point[field], mapped[key][field], f"{key}.{field}")
        # every mapped point is either present or listed as not fetched — none silently missing
        listed = {f["point"] for f in forecast["failed_points"]}
        self.assertEqual(set(mapped), set(forecast["points"]) | listed)
        self.assertEqual(forecast["point_count"], len(forecast["points"]))
        self.assertLessEqual(set(mapped), set(levels["points"]), "levels.json lacks a mapped point")
        summit = forecast["points"][fc.summit_key()]
        self.assertGreater(summit["elev_m"], 1200, "the summit point must carry the summit cells")
        self.assertEqual(max(mapped.values(), key=lambda p: p["elev_m"])["nx"], 53)

    def test_converter_comparison_never_stops_a_run(self):
        def reply(shift):
            def fetch(url, params, key):
                x, y = fc.dfs_xy(params["lon"], params["lat"])
                return 200, f"#START7777\n {params['lon']:.6f}, {params['lat']:.6f}, {x + shift}, {y + shift}\n#7777END\n".encode()
            return fetch

        status, rows = fc.compare_with_converter("k", reply(0))
        self.assertEqual(status, "agrees"); self.assertEqual([r["api"] for r in rows], [r["ours"] for r in rows])
        self.assertEqual(rows[0]["ours"], [53, 35])
        status, rows = fc.compare_with_converter("k", reply(1))
        self.assertEqual(status, "differs"); self.assertEqual(rows[0]["api"], [54, 36])
        status, rows = fc.compare_with_converter("k", lambda url, params, key: (200, b"<html>login</html>"))
        self.assertEqual(status, "not_read"); self.assertIsNone(rows[0]["api"])

        def down(url, params, key):
            raise OSError("timed out")
        status, rows = fc.compare_with_converter("k", down)
        self.assertEqual(status, "not_read"); self.assertIn("timed out", rows[0]["error"])
        # the request must not carry the key into what is printed or stored
        self.assertNotIn("authKey", json.dumps(rows))

    def test_documents_carry_the_revision(self):
        self.assertEqual(fc.DFS_REV, 2)
        for name in ("forecast.json", "levels.json"):
            doc = json.loads((DATA / name).read_text("utf-8"))
            self.assertEqual(doc.get("dfs_rev"), 2, name)
            self.assertIs(fc.upgrade_forecast_doc(doc) if name == "forecast.json" else fc.upgrade_levels_doc(doc), doc, f"{name} must be left alone")
        self.assertIn("'dfs_rev': DFS_REV", (ROOT / "work" / "fetch_kma_forecast.py").read_text("utf-8"))
        self.assertIn("'dfs_rev': DFS_REV", (ROOT / "Geo Data Analyst" / "scripts" / "fetch_kim_levels.py").read_text("utf-8"))
        # what is derived from the pairing says so too, and the dashboard shows neither an error band nor a learned
        # layer that was computed with the old numbers
        for path in (ROOT / "Geo Data Analyst" / "data" / "physics_latest.json", ROOT / "Geo Data Analyst" / "data" / "verification_summary.json", DATA / "uncertainty.json"):
            self.assertEqual(json.loads(path.read_text("utf-8")).get("dfs_rev"), 2, path.name)
        scripts = ROOT / "Geo Data Analyst" / "scripts"
        self.assertIn("'dfs_rev': DFS_REV", (scripts / "compute_stage2.py").read_text("utf-8"))
        self.assertEqual((scripts / "verify_stations.py").read_text("utf-8").count("'dfs_rev': DFS_REV"), 2)
        self.assertIn("'dfs_rev': cs.DFS_REV", (scripts / "apply_residual_model.py").read_text("utf-8"))
        for path in JS_SOURCES:
            text = path.read_text("utf-8")
            self.assertIn("(unc.dfs_rev||1)<2) return null;", text, path.name)
            self.assertEqual(text.count("(ml.dfs_rev||1)<2"), 2, path.name)

    def test_old_documents_are_converted_when_read(self):
        new = fc.upgrade_forecast_doc(OLD_FORECAST)
        self.assertEqual(new["dfs_rev"], 2)
        # 53,35 keeps its own values and gets the description of its own cells (stored under 54,36 before)
        self.assertEqual(new["points"]["53,35"], {"nx": 53, "ny": 35, "lon": 126.545, "lat": 33.364, "cells": 100, "elev_m": 1400.0, "hours": {"202610182300": {"t1h": "9"}}})
        # 53,36 and 54,36 have no description (nothing was stored under 54,37 / 55,37): dropped, not guessed
        self.assertEqual(set(new["points"]), {"53,35"}); self.assertEqual(new["point_count"], 1)
        self.assertEqual(OLD_FORECAST["points"]["53,35"]["elev_m"], 600.0, "the input must not be modified")
        levels = fc.upgrade_levels_doc(OLD_LEVELS)
        self.assertEqual(levels["points"], {"53,35": {"202610182300": {"t850": 8.1}}, "46,34": {"202610182300": {"t850": 9.4}}})
        self.assertIs(fc.upgrade_forecast_doc(new), new); self.assertIs(fc.upgrade_levels_doc(levels), levels)
        self.assertIsNone(fc.upgrade_forecast_doc(None)); self.assertIsNone(fc.upgrade_levels_doc(None))

    def test_every_reader_converts_old_documents(self):
        body = (ROOT / "work" / "dashboard_src" / "body.html").read_text("utf-8")
        self.assertEqual(len(re.findall(r"forecast=(?:snap\.exists\?)?fixForecastDoc\(", body)), 3, "db, static polling and embedded data")
        self.assertEqual(len(re.findall(r"levels=fixLevelsDoc\(", body)), 3, "db, static file and embedded data")
        self.assertIsNone(re.search(r"forecast=(?:f|E\.forecast|snap\.data\(\))\b|levels=(?:lv0|E\.levels|snap\.data\(\))\b", body), "a document is taken without the conversion")
        for path in JS_SOURCES[1:]:
            self.assertEqual(js_doc_fixers(path), js_doc_fixers(JS_SOURCES[0]), f"{path.name} was not rebuilt (python work/build_dashboard.py)")
        scripts = ROOT / "Geo Data Analyst" / "scripts"
        for name in ("compute_stage2.py", "verify_obs_vs_forecast.py", "verify_stations.py", "make_design_figures.py"):
            self.assertIn("upgrade_forecast_doc(json.loads(", (scripts / name).read_text("utf-8"), name)
        self.assertIn("upgrade_levels_doc(json.loads(", (scripts / "compute_stage2.py").read_text("utf-8"))
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed: the JavaScript was compared as text only")
        script = (js_doc_fixers(JS_SOURCES[0]) + ";console.log(JSON.stringify([fixForecastDoc(" + json.dumps(OLD_FORECAST) + "),fixLevelsDoc(" + json.dumps(OLD_LEVELS)
                  + "),fixForecastDoc(null),fixLevelsDoc({dfs_rev:2,points:{'1,1':{}}})]))")
        got = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got[0], fc.upgrade_forecast_doc(OLD_FORECAST))
        self.assertEqual(got[1], fc.upgrade_levels_doc(OLD_LEVELS))
        self.assertIsNone(got[2]); self.assertEqual(got[3], {"dfs_rev": 2, "points": {"1,1": {}}})

    def test_rows_archived_with_the_old_numbers_are_set_aside_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "verification"
            self.assertEqual(fc.set_aside_old_archives(folder), [], "nothing to move on a new machine")
            self.assertEqual((folder / "DFS_REV").read_text("utf-8").strip(), "2")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "stationwise.csv").write_text("issue_kst,stn\nold,1\n", "utf-8")
            (folder / "features.csv").write_text("issue_kst,stn\nold,1\n", "utf-8")
            (folder / "features_era5.csv").write_text("reanalysis rows do not use the forecast grid\n", "utf-8")
            (folder / "features.dfs_rev1.csv").write_text("an earlier copy\n", "utf-8")
            self.assertEqual(fc.set_aside_old_archives(folder), ["stationwise.dfs_rev1.csv", "features.dfs_rev1.2.csv"])
            self.assertFalse((folder / "stationwise.csv").exists()); self.assertFalse((folder / "features.csv").exists())
            self.assertEqual((folder / "stationwise.dfs_rev1.csv").read_text("utf-8"), "issue_kst,stn\nold,1\n")
            self.assertEqual((folder / "features.dfs_rev1.csv").read_text("utf-8"), "an earlier copy\n")
            self.assertTrue((folder / "features_era5.csv").exists())
            # rows written from now on stay where they are
            (folder / "stationwise.csv").write_text("issue_kst,stn\nnew,1\n", "utf-8")
            self.assertEqual(fc.set_aside_old_archives(folder), [])
            self.assertEqual((folder / "stationwise.csv").read_text("utf-8"), "issue_kst,stn\nnew,1\n")
        scripts = ROOT / "Geo Data Analyst" / "scripts"
        for name in ("verify_stations.py", "archive_features.py"):
            self.assertIn("set_aside_old_archives(", (scripts / name).read_text("utf-8"), name)

    def test_station_table_from_the_old_numbers_is_not_archived(self):
        sys.path.insert(0, str(ROOT / "Geo Data Analyst" / "scripts"))
        import verify_stations as vs
        real = ROOT / "Geo Data Analyst" / "data"
        table = json.loads((real / "physics_latest.json").read_text("utf-8"))
        old = {k: v for k, v in table.items() if k != "dfs_rev"}
        with tempfile.TemporaryDirectory() as tmp:
            gda = Path(tmp) / "gda"; (gda / "data").mkdir(parents=True)
            shutil.copyfile(real / "kma_stations_jeju.csv", gda / "data" / "kma_stations_jeju.csv")
            saved = (vs.GDA, vs.ARCH); vs.GDA = gda; vs.ARCH = Path(tmp) / "verification" / "stationwise.csv"
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    (gda / "data" / "physics_latest.json").write_text(json.dumps(old), "utf-8")
                    self.assertEqual(vs.append_current(), 0)
                    self.assertFalse(vs.ARCH.exists()); self.assertIn("OLD_GRID_NUMBERS", out.getvalue())
                    (gda / "data" / "physics_latest.json").write_text(json.dumps(table), "utf-8")
                    self.assertEqual(vs.append_current(), len(table["stations"]))
                    self.assertEqual(vs.append_current(), 0, "an issue is archived once")
                self.assertEqual(len(vs.ARCH.read_text("utf-8").splitlines()), len(table["stations"]) + 1)
            finally:
                vs.GDA, vs.ARCH = saved

    def test_old_rounding_is_gone(self):
        text = (ROOT / "work" / "fetch_kma_forecast.py").read_text("utf-8")
        self.assertIsNone(re.search(r"XO \+ 1\.5|YO \+ 1\.5", text))


if __name__ == "__main__":
    unittest.main()
