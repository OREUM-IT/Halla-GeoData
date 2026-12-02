"""Fetch the KMA 초단기예보 (6-hour very-short-range forecast) for every 5 km DFS grid point that covers
the Jeju 500 m cells, and write it for the dashboard.

Run with plain Python:  python work/fetch_kma_forecast.py
API Hub 예특보 > 단기예보 > 4. 동네예보 조회 (VilageFcstInfoService_2.0/getUltraSrtFcst). Issued hourly at
HH:30, available from about HH:45; base_time is the latest HH30 at least 45 minutes old. Each point
returns six forecast hours with RN1 (1 h rainfall text), PTY (precipitation type), T1H, SKY, WSD, REH, VEC, UUU, VVV.
Each point also carries elev_m: the mean DSM elevation of the 500 m cells mapped to it, used by the
dashboard as the point's representative height for the 6.5 degC/km lapse-rate correction.

DFS grid: Lambert conformal conic on a sphere (R=6371.00877 km, lat1=30, lat2=60, origin 126E/38N,
reference point X0=43, Y0=136 at 5 km, rounded with +0.5). Before any forecast request the conversion
is checked against known grid numbers (DFS_ANCHORS: KMA's grid table); the run aborts when they are not
reproduced. The reply of nph-dfs_xy_lonlat for three Jeju points is printed next to our numbers and kept
in the document (converter_check), but it cannot stop a run.

2026-12-02 correction: the conversion used to add 1.5 to X0/Y0 = 43/136, which made nx and ny one too
large, so every cell took the forecast of the grid point 5 km east and 5 km north of its own (the
summit was read from 54,36 instead of 53,35). The old check against the converter only looked for our
numbers anywhere in the reply text, so it could not catch this. Documents written since carry
dfs_rev = 2; upgrade_forecast_doc / upgrade_levels_doc convert older ones when they are read.
See README "DFS 격자 번호 정정".

Outputs
  runtime/kma/forecast/<base>.json                full response per point (never committed)
  runtime/kma/forecast/latest.json                compact document (also the shared-db body)
  outputs/jeju_dashboard/data/forecast.json       the same, for the static site / standalone build
"""
from pathlib import Path
import datetime as dt, json, math, re, sys, time, urllib.parse, urllib.request, urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
from region_config import ROOT

KST = dt.timezone(dt.timedelta(hours=9))
BASE = 'https://apihub.kma.go.kr/api/typ02/openApi/VilageFcstInfoService_2.0/'
XY_API = 'https://apihub.kma.go.kr/api/typ01/cgi-bin/url/nph-dfs_xy_lonlat'
RE, GRID, SLAT1, SLAT2, OLON, OLAT, XO, YO = 6371.00877, 5.0, 30.0, 60.0, 126.0, 38.0, 43, 136
# Revision of the grid numbers in what this pipeline writes (forecast.json, levels.json, local archives):
# 1 = before 2026-12-02 (nx, ny one too large), 2 = corrected. A document without dfs_rev is revision 1.
DFS_REV = 2
GRID_NOTE = 'DFS 5 km LCC (R=6371.00877 km, 30/60, 126E/38N, X0=43, Y0=136, round +0.5); checked against the KMA grid table'


def dfs_xy(lon, lat):
    d = math.pi / 180; re_ = RE / GRID; s1, s2, ol, oa = SLAT1 * d, SLAT2 * d, OLON * d, OLAT * d
    sn = math.tan(math.pi * .25 + s2 * .5) / math.tan(math.pi * .25 + s1 * .5); sn = math.log(math.cos(s1) / math.cos(s2)) / math.log(sn)
    sf = math.tan(math.pi * .25 + s1 * .5); sf = sf ** sn * math.cos(s1) / sn
    ro = math.tan(math.pi * .25 + oa * .5); ro = re_ * sf / ro ** sn
    ra = math.tan(math.pi * .25 + lat * d * .5); ra = re_ * sf / ra ** sn
    th = lon * d - ol
    if th > math.pi: th -= 2 * math.pi
    if th < -math.pi: th += 2 * math.pi
    th *= sn
    # XO/YO = 43/136 are the grid numbers of the origin itself, so rounding is +0.5 (KMA open API guide).
    # KMA's C sample gets the same numbers with xo=42, yo=135 and +1.5 — the two must not be mixed.
    return int(math.floor(ra * math.sin(th) + XO + 0.5)), int(math.floor(ro - ra * math.cos(th) + YO + 0.5))


# Known grid numbers: the projection origin, KMA's published grid table (동네예보 격자 위경도) and the
# Hallasan summit, whose cell is the coldest in the forecast field (checked against live data 2026-12-02).
SUMMIT_LONLAT = (126.5357, 33.3610)
DFS_ANCHORS = [
    ('projection origin 126E 38N', 126.0, 38.0, (43, 136)),
    ('서울 종로구 청운효자동', 126.9706519, 37.5841367, (60, 127)),
    ('제주특별자치도 (도청)', 126.50033, 33.48569, (52, 38)),
    ('제주시 (시청)', 126.5332083, 33.4963111, (53, 38)),
    ('한라산 정상', SUMMIT_LONLAT[0], SUMMIT_LONLAT[1], (53, 35)),
]


def summit_key():
    """'nx,ny' of the 5 km grid point for the Hallasan summit (53,35)."""
    return '%d,%d' % dfs_xy(*SUMMIT_LONLAT)


def check_dfs_anchors():
    """Raise if the conversion does not reproduce the known grid numbers."""
    for name, lon, lat, want in DFS_ANCHORS:
        got = dfs_xy(lon, lat)
        if got != want:
            raise SystemExit(f'DFS conversion is wrong: {name} ({lon}, {lat}) -> {got}, expected {want}')


def parse_converter_xy(text):
    """(x, y) from an nph-dfs_xy_lonlat reply, or None when the data line is not understood.

    The data line holds lon, lat, x, y: the grid numbers are its two integer fields (lon/lat carry decimals).
    """
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        ints = [int(f) for f in re.split(r'[,\s]+', line) if re.fullmatch(r'-?\d+', f)]
        return (ints[0], ints[1]) if len(ints) == 2 else None
    return None


def cell_points(grid):
    """Map the 500 m cells of grid.geojson to their 5 km DFS points: {'nx,ny': {nx, ny, cells, lon, lat, elev_m}}."""
    points = {}
    for f in grid['features']:
        ring = f['geometry']['coordinates'][0]
        lon = sum(p[0] for p in ring[:-1]) / (len(ring) - 1); lat = sum(p[1] for p in ring[:-1]) / (len(ring) - 1)
        x, y = dfs_xy(lon, lat)
        points.setdefault(f'{x},{y}', {'nx': x, 'ny': y, 'cells': 0, 'lon': 0.0, 'lat': 0.0, 'elev': 0.0})
        pt = points[f'{x},{y}']; pt['cells'] += 1; pt['lon'] += lon; pt['lat'] += lat; pt['elev'] += float(f['properties'].get('elev_mean') or 0.0)
    for pt in points.values():
        pt['lon'] = round(pt['lon'] / pt['cells'], 5); pt['lat'] = round(pt['lat'] / pt['cells'], 5); pt['elev_m'] = round(pt.pop('elev') / pt['cells'], 1)
    return points


def upgrade_forecast_doc(doc):
    """Return a forecast document whose points follow the corrected grid numbers (dfs_rev 2).

    A document written before the correction is keyed by real API numbers, so each point's forecast values
    are right for its key. What sits under the wrong key is the description of the cells a point stands for
    (cells, lon, lat, elev_m): every cell was numbered one too large, so the description stored under
    x+1,y+1 belongs to x,y. Points left without a description (no cell maps to them any more) are dropped.
    """
    if not doc or not isinstance(doc.get('points'), dict) or doc.get('dfs_rev', 1) >= DFS_REV:
        return doc
    old = doc['points']; new = {}
    for key, pt in old.items():
        src = old.get('%d,%d' % (pt['nx'] + 1, pt['ny'] + 1))
        if src is not None:
            new[key] = {**pt, **{k: src[k] for k in ('lon', 'lat', 'cells', 'elev_m') if k in src}}
    return {**doc, 'points': new, 'point_count': len(new), 'dfs_rev': DFS_REV}


def upgrade_levels_doc(doc):
    """Return a KIM levels document keyed by the corrected grid numbers (dfs_rev 2).

    The KIM values are averaged by location, so each average belongs to the place it was computed for; a
    document written before the correction only carries labels one too large: 'x,y' becomes 'x-1,y-1'.
    """
    if not doc or not isinstance(doc.get('points'), dict) or doc.get('dfs_rev', 1) >= DFS_REV:
        return doc
    points = {}
    for key, value in doc['points'].items():
        x, y = (int(v) for v in key.split(','))
        points['%d,%d' % (x - 1, y - 1)] = value
    return {**doc, 'points': points, 'dfs_rev': DFS_REV}


def set_aside_old_archives(folder, names=('stationwise.csv', 'features.csv')):
    """Keep rows collected with the old grid numbers out of the accumulating station archives.

    Every archive row pairs a station with a forecast point. Rows written before the correction took the
    neighbouring point and cannot be told apart once new rows follow them, so the first run with the
    corrected numbers renames each archive to <name>.dfs_rev1.csv and a new one starts. The marker file
    DFS_REV in the folder records that this was done. Returns the names the old files were given.
    """
    folder = Path(folder); marker = folder / 'DFS_REV'
    try:
        if int(marker.read_text('utf-8').strip() or 0) >= DFS_REV:
            return []
    except (OSError, ValueError):
        pass
    folder.mkdir(parents=True, exist_ok=True); moved = []
    for name in names:
        src = folder / name
        if not src.exists():
            continue
        dst = src.with_name(f'{src.stem}.dfs_rev1{src.suffix}'); n = 1
        while dst.exists():
            n += 1; dst = src.with_name(f'{src.stem}.dfs_rev1.{n}{src.suffix}')
        src.rename(dst); moved.append(dst.name)
    marker.write_text(f'{DFS_REV}\n', encoding='utf-8')
    return moved


def compare_with_converter(key, fetch=None):
    """Ask nph-dfs_xy_lonlat for three Jeju points (summit, east coast, west coast) and report its grid
    numbers next to ours: ('agrees' | 'differs' | 'not_read', rows).

    Information only. DFS_ANCHORS decide whether the conversion is right, because the forecast API answers
    to the numbers of KMA's grid table; a converter that is down, changes its reply format or counts
    differently must not stop the hourly fetch. 'differs' is printed so that somebody looks at it.
    """
    fetch = fetch or get; rows = []
    for lon, lat in [(126.5312, 33.3617), (126.9300, 33.4600), (126.1800, 33.3000)]:
        row = {'lon': lon, 'lat': lat, 'ours': list(dfs_xy(lon, lat)), 'api': None}
        try:
            code, body = fetch(XY_API, {'lon': lon, 'lat': lat, 'help': '0'}, key)
            text = body.decode('utf-8', 'replace'); api = parse_converter_xy(text)
            row['api'] = list(api) if api else None; row['api_line'] = (text.strip().splitlines() or [''])[-1][:80]
        except Exception as e:
            row['error'] = type(e).__name__ + ': ' + str(e)[:120]
        rows.append(row)
    if any(r['api'] is not None and r['api'] != r['ours'] for r in rows):
        return 'differs', rows
    return ('agrees' if all(r['api'] is not None for r in rows) else 'not_read'), rows


def key_from_env():
    for line in (ROOT / '.env').read_text('utf-8-sig').splitlines():
        if line.strip().startswith('KMA_API_KEY='):
            return line.split('=', 1)[1].strip()
    return ''


def get(url, params, key, timeout=40):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode({**params, 'authKey': key}), headers={'User-Agent': 'Halla-GeoData/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def parse_rn1(text):
    """RN1 text -> mm (lower bound of a range; '1mm 미만' -> 0.5; '강수없음' -> 0)."""
    t = str(text).strip()
    if not t or t in ('강수없음', '-', '0'): return 0.0
    if '미만' in t: return 0.5
    m = re.findall(r'[\d.]+', t)
    return float(m[0]) if m else 0.0


def main():
    key = key_from_env()
    if not key:
        raise SystemExit('.env의 KMA_API_KEY가 비어 있습니다')
    check_dfs_anchors()
    grid = json.loads((ROOT / 'outputs/jeju_dashboard/data/grid.geojson').read_text('utf-8'))
    points = cell_points(grid)
    status, checks = compare_with_converter(key)
    print({'agrees': 'DFS_CONVERTER_AGREES', 'differs': 'DFS_CONVERTER_DIFFERS (not fatal: requests use our numbers, which reproduce the KMA grid table)',
           'not_read': 'DFS_CONVERTER_NOT_READ (compare api_line by eye)'}[status], json.dumps(checks, ensure_ascii=False), flush=True)

    now = dt.datetime.now(KST)
    base = (now - dt.timedelta(minutes=45)).replace(minute=30, second=0, microsecond=0)
    base_date, base_time = base.strftime('%Y%m%d'), base.strftime('%H%M')
    out_dir = ROOT / 'runtime/kma/forecast'; out_dir.mkdir(parents=True, exist_ok=True)
    raw_all = {}; forecast = {}; hours = set(); failures = []
    for k, pt in sorted(points.items()):
        try:
            code, body = get(BASE + 'getUltraSrtFcst', {'pageNo': 1, 'numOfRows': 1000, 'dataType': 'JSON', 'base_date': base_date, 'base_time': base_time, 'nx': pt['nx'], 'ny': pt['ny']}, key)
            data = json.loads(body)
            items = data['response']['body']['items']['item']
        except Exception as e:
            failures.append({'point': k, 'error': type(e).__name__ + ': ' + str(e)[:120]}); continue
        raw_all[k] = items
        per_hour = {}
        for it in items:
            h = it['fcstDate'] + it['fcstTime']; hours.add(h)
            per_hour.setdefault(h, {})[it['category']] = it['fcstValue']
        forecast[k] = {'nx': pt['nx'], 'ny': pt['ny'], 'lon': pt['lon'], 'lat': pt['lat'], 'cells': pt['cells'], 'elev_m': pt['elev_m'],
                       'hours': {h: {'rn1_mm': parse_rn1(v.get('RN1', '')), 'rn1': v.get('RN1', ''), 'pty': v.get('PTY', ''), 't1h': v.get('T1H', ''), 'sky': v.get('SKY', ''), 'wsd': v.get('WSD', ''), 'reh': v.get('REH', ''), 'vec': v.get('VEC', ''), 'uuu': v.get('UUU', ''), 'vvv': v.get('VVV', '')} for h, v in sorted(per_hour.items())}}
        time.sleep(0.15)
    hours = sorted(hours)
    totals = {k: round(sum(h['rn1_mm'] for h in v['hours'].values()), 1) for k, v in forecast.items()}
    doc = {'schema_version': 1, 'source': 'KMA API Hub VilageFcstInfoService_2.0/getUltraSrtFcst (초단기예보)', 'base_time_kst': base.strftime('%Y-%m-%dT%H:%M:00+09:00'),
           'fetched_at': now.isoformat(), 'dfs_rev': DFS_REV, 'grid': GRID_NOTE, 'converter_check': {'status': status, 'points': checks}, 'hours': hours,
           'points': forecast, 'point_count': len(forecast), 'failed_points': failures,
           'summary': {'max_6h_total_mm': max(totals.values()) if totals else None, 'points_with_rain': sum(1 for t in totals.values() if t > 0),
                       'rn1_encoding': "RN1 text to mm: '강수없음'=0, '1mm 미만'=0.5, ranges use the lower bound", 'wind': 'VEC = direction the wind blows from, degrees clockwise from north; WSD m/s; UUU east and VVV north components m/s', 'elev_m': 'mean DSM elevation of the mapped 500 m cells (representative point height)', 'note': f'초단기예보 {base.strftime("%m-%d %H:%M")} KST 발표 · 이후 6시간 · 5 km 격자점 {len(forecast)}개'}}
    (out_dir / f'{base_date}{base_time}.json').write_text(json.dumps(raw_all, ensure_ascii=False), encoding='utf-8')
    text = json.dumps(doc, ensure_ascii=False, separators=(',', ':'))
    (out_dir / 'latest.json').write_text(text, encoding='utf-8')
    (ROOT / 'outputs/jeju_dashboard/data/forecast.json').write_text(text, encoding='utf-8')
    print('FORECAST_WRITTEN', json.dumps({'base': doc['base_time_kst'], 'points': len(forecast), 'failed': len(failures), 'hours': hours, **doc['summary']}, ensure_ascii=False), flush=True)
    return 0 if forecast else 2


if __name__ == '__main__':
    raise SystemExit(main())
