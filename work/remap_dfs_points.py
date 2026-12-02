"""Rewrite the forecast/levels snapshots on disk for the 2026-12-02 DFS grid-number correction.

Until 2026-12-02 dfs_xy() returned grid numbers one too large on both axes (see README "DFS 격자 번호 정정").
The documents written with it are wrong in two different ways, and both can be put right offline:

  outputs/jeju_dashboard/data/forecast.json
      Each point's forecast values are what the API returned for that nx,ny, so the values are right for
      their key. What was wrong is which 500 m cells were attached to the key (cells, lon, lat, elev_m);
      upgrade_forecast_doc() moves that description to the right key. Grid points that the corrected
      mapping needs but that were never requested have no values; they are listed in failed_points, and
      their cells show no forecast until the next real fetch (python work/fetch_kma_forecast.py).
      Points that no cell maps to any more are dropped.

  outputs/jeju_dashboard/data/levels.json
      The KIM points were averaged per cell by location, so each average belongs to the place it was
      computed for; only its label was one too large. upgrade_levels_doc() renames every key 'x,y' to
      'x-1,y-1'.

Every reader (the dashboard and the analysis scripts) applies the same two functions to a document that
has no dfs_rev, so running this is not required for correctness; it makes the files on disk say what
they hold. A document that already carries dfs_rev 2 is left alone.

Run with plain Python:  python work/remap_dfs_points.py          (no API call, safe to run twice)
"""
from pathlib import Path
import json, sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_kma_forecast import DFS_REV, GRID_NOTE, ROOT, cell_points, check_dfs_anchors, upgrade_forecast_doc, upgrade_levels_doc

DATA = ROOT / 'outputs/jeju_dashboard/data'
MARK = '2026-12-02 DFS grid numbers corrected (they were one too large on both axes)'


def write(path, doc):
    path.write_bytes(json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def remap_forecast():
    path = DATA / 'forecast.json'
    old = json.loads(path.read_text('utf-8'))
    if old.get('dfs_rev', 1) >= DFS_REV:
        return {'file': path.name, 'changed': False}
    doc = upgrade_forecast_doc(old); points = doc['points']
    needed = cell_points(json.loads((DATA / 'grid.geojson').read_text('utf-8')))
    missing = [{'point': key, 'cells': pt['cells'], 'error': 'not fetched: the request list was built with the old grid numbers'}
               for key, pt in sorted(needed.items(), key=lambda kv: (kv[1]['nx'], kv[1]['ny'])) if key not in points]
    for key, pt in points.items():
        # The description moved from the neighbouring key must be the one the corrected mapping gives. Then write
        # the freshly computed one, as the next fetch would (the old file differs in the last decimal of two longitudes).
        want = needed[key]
        assert pt['cells'] == want['cells'] and abs(pt['lon'] - want['lon']) < 2e-5 and abs(pt['lat'] - want['lat']) < 2e-5 and abs(pt['elev_m'] - want['elev_m']) < 0.05, (key, pt, want)
        pt.update({k: want[k] for k in ('lon', 'lat', 'cells', 'elev_m')})
    totals = {k: round(sum(h['rn1_mm'] for h in v['hours'].values()), 1) for k, v in points.items()}
    doc['failed_points'] = list(doc.get('failed_points') or []) + missing
    doc['grid'] = GRID_NOTE
    doc['summary']['max_6h_total_mm'] = max(totals.values()) if totals else None
    doc['summary']['points_with_rain'] = sum(1 for t in totals.values() if t > 0)
    if isinstance(doc['summary'].get('note'), str):
        doc['summary']['note'] = doc['summary']['note'].replace(f'{len(old["points"])}개', f'{len(points)}개')
    doc['remapped'] = (f'{MARK}: cell-to-point mapping moved to the right keys, forecast values unchanged; '
                       f'{len(missing)} points ({sum(m["cells"] for m in missing)} cells) were never fetched, {len(old["points"]) - len(points)} unused points dropped')
    write(path, doc)
    return {'file': path.name, 'changed': True, 'points': len(points), 'missing_points': len(missing), 'cells_without_forecast': sum(m['cells'] for m in missing), 'dropped_points': len(old['points']) - len(points)}


def remap_levels():
    path = DATA / 'levels.json'
    old = json.loads(path.read_text('utf-8'))
    if old.get('dfs_rev', 1) >= DFS_REV:
        return {'file': path.name, 'changed': False}
    doc = upgrade_levels_doc(old)
    assert len(doc['points']) == len(old['points'])
    doc['remapped'] = f'{MARK}: every key x,y renamed to x-1,y-1, values unchanged'
    write(path, doc)
    return {'file': path.name, 'changed': True, 'points': len(doc['points'])}


def main():
    check_dfs_anchors()
    print('DFS_POINTS_REMAPPED', json.dumps([remap_forecast(), remap_levels()], ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
