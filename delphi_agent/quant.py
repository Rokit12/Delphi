"""Quant engine: computes evidence from raw official data, the category the forecaster handles worst.

Adapters (each returns a QuantResult with a probability, a plain-language finding, the working, and a CSV):

* WeatherAdapter  - "station XXXX temperature at HHZ >= / <= T" markets.
    1. Pull every member of several global ensembles (ECMWF IFS, GFS, ICON) from the Open-Meteo
       ensemble API at the station's coordinates (100+ members).
    2. Read the station's latest METARs (aviationweather.gov) and measure the ensemble's current bias
       against observed temperature, then shift every member by it (bias correction).
    3. Dress each member with a Gaussian kernel (sigma grows with lead time) so the raw ensemble's
       under-dispersion does not produce over-confident 0%/100% answers.
    4. METAR reports whole degrees, so ">= 11 C" means "true value >= 10.5 C": apply the 0.5 C
       continuity correction that a forecaster reading the threshold literally would miss.
* ReleaseAdapter  - "will <repo> publish version >= X by <date>" markets.
    Reads GitHub releases, checks whether the target already exists, counts how many releases are still
    needed, and estimates P(k releases within the remaining window) from the repository's own historical
    release cadence (empirical, conditioned on the time already elapsed since the last release).
"""
from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from .markets import Market, parse_ts

Getter = Callable[[str, dict | None], Any]

# Coordinates for common stations; anything else is looked up from aviationweather.gov.
STATIONS = {
    "RJTT": (35.5523, 139.7797), "KORD": (41.9786, -87.9048), "KDEN": (39.8466, -104.6562),
    "KNYC": (40.7790, -73.9693), "KJFK": (40.6398, -73.7789), "KLGA": (40.7769, -73.8740),
    "EGLL": (51.4775, -0.4614), "LFPG": (49.0097, 2.5479), "EDDF": (50.0333, 8.5706),
    "KLAX": (33.9425, -118.4081), "KSFO": (37.6190, -122.3749), "KATL": (33.6367, -84.4281),
    "KMIA": (25.7932, -80.2906), "KSEA": (47.4490, -122.3093), "KDFW": (32.8968, -97.0380),
    "CYYZ": (43.6772, -79.6306), "RKSI": (37.4691, 126.4505), "VIDP": (28.5665, 77.1031),
}
PACKAGES = {"transformers": "huggingface/transformers", "node.js": "nodejs/node", "nodejs": "nodejs/node",
            "pytorch": "pytorch/pytorch", "react": "facebook/react", "rust": "rust-lang/rust",
            "kubernetes": "kubernetes/kubernetes", "vllm": "vllm-project/vllm", "python": "python/cpython"}


@dataclass
class QuantResult:
    adapter: str
    probability_yes: float | None
    finding: str                      # one paragraph, ready to put in a note
    working: list[str]                # the inputs and steps
    sources: list[str]                # URLs of the raw data
    rows: list[dict] = field(default_factory=list)  # the data table for the CSV
    csv_path: Path | None = None

    def as_prompt(self) -> str:
        p = "n/a" if self.probability_yes is None else f"{self.probability_yes:.3f}"
        return (f"[{self.adapter}] model P(YES) = {p}\nFINDING: {self.finding}\nWORKING:\n- "
                + "\n- ".join(self.working) + f"\nRAW DATA: {', '.join(self.sources)}"
                + (f"\nCSV attached with {len(self.rows)} rows" if self.rows else ""))

    def write_csv(self, folder: Path, stem: str) -> Path | None:
        if not self.rows:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(self.rows[0].keys()))
        w.writeheader()
        w.writerows(self.rows)
        head = "".join(f"# {line}\n" for line in [self.finding, *self.working, "sources: " + " ".join(self.sources)])
        self.csv_path = folder / f"{stem}.csv"
        self.csv_path.write_text(head + buf.getvalue(), encoding="utf-8")
        return self.csv_path


def http_getter(user_agent: str, github_token: str = "") -> Getter:
    s = requests.Session()

    def get(url: str, params: dict | None = None) -> Any:
        h = {"User-Agent": user_agent, "Accept": "application/json"}
        if github_token and "api.github.com" in url:
            h["Authorization"] = f"Bearer {github_token}"
        r = s.get(url, params=params, headers=h, timeout=45)
        r.raise_for_status()
        return r.json()

    return get


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


# ============================================================================ weather
@dataclass
class WeatherSpec:
    icao: str
    when: datetime
    threshold_c: float
    op: str  # "ge" or "le"


_OP_GE = r"(?:≥|>=|at least|or (?:higher|above|warmer|more)|above|exceed)"
_OP_LE = r"(?:≤|<=|at most|or (?:lower|below|colder|less)|below)"


def parse_weather(m: Market) -> WeatherSpec | None:
    text = f"{m.question} {m.raw.get('resolutionCriteria', '')}"
    icao = next((c for c in re.findall(r"\b([A-Z]{4})\b", m.question) if c[0] in "KCERLV" or c in STATIONS), None)
    if not icao or not re.search(r"temp", text, re.I):
        return None
    hour = re.search(r"\b(\d{2})(?::?00)?\s*(?:Z\b|UTC)", m.question) or re.search(r"\b(\d{2})(?::?00)?\s*(?:Z\b|UTC)", text)
    num = re.search(r"(-?\d+(?:\.\d+)?)\s*°?\s*([CF])\b", m.question)
    if not hour or not num:
        return None
    window = m.question[max(0, num.start() - 30): num.end() + 25]
    op = "le" if re.search(_OP_LE, window, re.I) else "ge" if re.search(_OP_GE, window, re.I) else None
    if op is None:
        return None
    t = float(num.group(1))
    if num.group(2).upper() == "F":
        t = (t - 32) * 5 / 9
    h = int(hour.group(1))
    date = None
    dm = re.search(r"\b(Dec(?:ember)?|Nov(?:ember)?|Jan(?:uary)?)\s+(\d{1,2}),?\s*(20\d{2})", m.question)
    if dm:
        month = {"dec": 12, "nov": 11, "jan": 1}[dm.group(1)[:3].lower()]
        date = datetime(int(dm.group(3)), month, int(dm.group(2)), h, tzinfo=timezone.utc)
    iso = re.search(r"(20\d{2})-(\d{2})-(\d{2})", m.question)
    if date is None and iso:
        date = datetime(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)), h, tzinfo=timezone.utc)
    if date is None and m.closes:  # latest such hour at or before market close
        c = m.closes
        date = c.replace(hour=h, minute=0, second=0, microsecond=0)
        if date > c:
            date -= timedelta(days=1)
    if date is None:
        return None
    return WeatherSpec(icao, date, t, op)


def weather(spec: WeatherSpec, get: Getter, now: datetime | None = None) -> QuantResult:
    now = now or datetime.now(timezone.utc)
    metar_url = "https://aviationweather.gov/api/data/metar"
    metars = get(metar_url, {"ids": spec.icao, "format": "json", "hours": 6}) or []
    lat, lon = STATIONS.get(spec.icao, (None, None))
    if lat is None and metars:
        lat, lon = metars[0].get("lat"), metars[0].get("lon")
    if lat is None:
        raise ValueError(f"no coordinates for {spec.icao}")

    ens_url = "https://ensemble-api.open-meteo.com/v1/ensemble"
    models = "ecmwf_ifs025,gfs_seamless,icon_seamless"
    data = get(ens_url, {"latitude": lat, "longitude": lon, "hourly": "temperature_2m", "models": models,
                         "timezone": "GMT", "past_days": 1, "forecast_days": 4})
    hourly = data["hourly"]
    times = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly["time"]]
    members = {k: v for k, v in hourly.items() if k.startswith("temperature_2m")}

    def at(series: list, when: datetime) -> float | None:
        if when not in times:
            return None
        v = series[times.index(when)]
        return None if v is None else float(v)

    # Bias: latest METAR temperature vs ensemble mean at that hour (rounded to the hour).
    bias, obs_line = 0.0, "no recent METAR"
    obs = [o for o in metars if o.get("temp") is not None]
    if obs:
        o = max(obs, key=lambda x: str(x.get("reportTime") or x.get("obsTime")))
        ot_raw = o.get("reportTime") or o.get("obsTime")
        ot = datetime.fromtimestamp(ot_raw, timezone.utc) if isinstance(ot_raw, (int, float)) else parse_ts(str(ot_raw).replace(" ", "T"))
        if ot.tzinfo is None:
            ot = ot.replace(tzinfo=timezone.utc)
        hour = (ot + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        vals = [x for x in (at(s, hour) for s in members.values()) if x is not None]
        if vals:
            bias = float(o["temp"]) - sum(vals) / len(vals)
            bias = max(-4.0, min(4.0, bias))
        obs_line = f"latest METAR {o.get('rawOb', '')[:80]} ({hour:%Y-%m-%d %H}Z): {o['temp']} C; ensemble mean then {sum(vals)/len(vals):.2f} C" if vals else f"latest METAR temp {o['temp']} C"

    lead_h = max(0.0, (spec.when - now).total_seconds() / 3600)
    decay = math.exp(-lead_h / 36)           # bias persists for ~1.5 days, then fades
    sigma = 1.0 + 0.02 * lead_h              # kernel width, °C
    edge = spec.threshold_c - 0.5 if spec.op == "ge" else spec.threshold_c + 0.5  # METAR integer rounding

    rows, probs = [], []
    for name, series in members.items():
        v = at(series, spec.when)
        if v is None:
            continue
        adj = v + bias * decay
        p = 1 - phi((edge - adj) / sigma) if spec.op == "ge" else phi((edge - adj) / sigma)
        probs.append(p)
        rows.append({"member": name, "raw_c": round(v, 2), "bias_corrected_c": round(adj, 2),
                     "p_yes_kernel": round(p, 4), "raw_hit": int(v >= edge if spec.op == "ge" else v <= edge)})
    if not probs:
        raise ValueError(f"ensemble has no values for {spec.when:%Y-%m-%d %H}Z")
    p_yes = sum(probs) / len(probs)
    raw_frac = sum(r["raw_hit"] for r in rows) / len(rows)
    mean_adj = sum(r["bias_corrected_c"] for r in rows) / len(rows)
    sym = "≥" if spec.op == "ge" else "≤"
    finding = (f"{len(rows)} ensemble members (ECMWF IFS, GFS, ICON via Open-Meteo, run read {now:%Y-%m-%d %H:%M}Z) "
               f"forecast {spec.icao} 2 m temperature at {spec.when:%Y-%m-%d %H}Z with a bias-corrected mean of "
               f"{mean_adj:.1f} C; {raw_frac:.0%} of raw members reach the METAR-reportable threshold "
               f"({sym}{spec.threshold_c:g} C, i.e. true value {sym}{edge:g} C), and the calibrated estimate is {p_yes:.0%}.")
    working = [obs_line, f"bias applied {bias:+.2f} C x decay {decay:.2f} (lead {lead_h:.0f} h)",
               f"Gaussian kernel sigma {sigma:.2f} C per member", f"threshold edge {edge:g} C (METAR whole-degree rounding)",
               f"P(YES) = mean of member probabilities = {p_yes:.3f}"]
    srcs = [f"{metar_url}?ids={spec.icao}&format=json&hours=6",
            f"{ens_url}?latitude={lat}&longitude={lon}&hourly=temperature_2m&models={models}"]
    return QuantResult("weather-ensemble", p_yes, finding, working, srcs, rows)


# ============================================================================ releases
@dataclass
class ReleaseSpec:
    repo: str
    target: tuple[int, ...]
    deadline: datetime


def vtuple(tag: str) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", tag)
    return tuple(int(x or 0) for x in m.groups()) if m else None


def parse_release(m: Market) -> ReleaseSpec | None:
    text = f"{m.question} {m.raw.get('resolutionCriteria', '')} {' '.join(map(str, m.raw.get('dataSources') or []))}"
    ver = re.search(r"\bv?(\d+\.\d+(?:\.\d+)?)\b", m.question)
    if not ver or not re.search(r"releas|publish|listed|tag", text, re.I):
        return None
    repo = None
    gh = re.search(r"github\.com/([\w.-]+/[\w.-]+?)(?:/|\.git|\b|$)", text)
    if gh:
        repo = gh.group(1)
    else:
        low = m.question.lower()
        repo = next((r for k, r in PACKAGES.items() if k in low), None)
    if not repo or not m.closes:
        return None
    return ReleaseSpec(repo, vtuple(ver.group(1)), m.closes)


def releases(spec: ReleaseSpec, get: Getter, now: datetime | None = None) -> QuantResult:
    now = now or datetime.now(timezone.utc)
    url = f"https://api.github.com/repos/{spec.repo}/releases"
    items = []
    for page in (1, 2):
        batch = get(url, {"per_page": 100, "page": page}) or []
        items += batch
        if len(batch) < 100:
            break
    rel = []
    for r in items:
        v = vtuple(r.get("tag_name", ""))
        if not v or r.get("draft") or r.get("prerelease") or not r.get("published_at"):
            continue
        if len(spec.target) and v[0] != spec.target[0]:
            continue  # same major line only
        rel.append((parse_ts(r["published_at"]), v, r["tag_name"]))
    rel.sort()
    if not rel:
        raise ValueError(f"no releases on the {spec.target[0]}.x line of {spec.repo}")
    last_t, last_v, last_tag = rel[-1]
    done = [x for x in rel if x[1] >= spec.target]
    rows = [{"published_at": t.isoformat(), "tag": tag, "gap_days": ""} for t, _, tag in rel]
    gaps = [(rel[i][0] - rel[i - 1][0]).total_seconds() / 86400 for i in range(1, len(rel))]
    for i, g in enumerate(gaps, start=1):
        rows[i]["gap_days"] = round(g, 2)
    if done:
        t, _, tag = done[0]
        return QuantResult("github-releases", 1.0,
                           f"{spec.repo} already published {tag} on {t:%Y-%m-%d %H:%M}Z (GitHub releases API, read {now:%Y-%m-%d %H:%M}Z), which meets the target.",
                           [f"target {'.'.join(map(str, spec.target))}", f"first qualifying release {tag}"], [url], rows)

    minor_level = len(spec.target) < 3 or spec.target[2] == 0

    def steps(a: tuple, b: tuple) -> int:
        """Release steps from version a to version b on the same major line."""
        if minor_level:
            return b[1] - a[1]
        if b[:2] == a[:2]:
            return b[2] - a[2]
        return 100 if b > a else 0

    need = max(1, steps(last_v, spec.target))
    # Clock starts at the last *step*: for a minor target, when the current minor line first shipped
    # (a later patch release does not reset it).
    step_t = next(t for t, v, _ in rel if (v[:2] == last_v[:2] if minor_level else v == last_v))
    elapsed = (now - step_t).total_seconds() / 86400
    window = max(0.0, (spec.deadline - now).total_seconds() / 86400)
    # Empirical survival on the repo's own history: after each past release, given no new step in the
    # first `elapsed` days, how often did `need` steps arrive by `elapsed + window` days?
    hits = trials = 0
    for i, (t0, v0, _) in enumerate(rel[:-1]):
        horizon = t0 + timedelta(days=elapsed + window)
        if horizon > now:
            continue
        later = [(t, v) for t, v, _ in rel[i + 1:] if steps(v0, v) >= 1]
        if later and (later[0][0] - t0).total_seconds() / 86400 <= elapsed:
            continue
        trials += 1
        hits += any(t <= horizon and steps(v0, v) >= need for t, v in later)
    p = (hits + 0.5) / (trials + 1) if trials else None
    med = sorted(gaps)[len(gaps) // 2] if gaps else float("nan")
    finding = (f"As of {now:%Y-%m-%d %H:%M}Z the latest {spec.repo} release on GitHub is {last_tag} "
               f"(published {last_t:%Y-%m-%d}); the current {'minor line' if minor_level else 'version'} shipped {elapsed:.1f} days ago; reaching {'.'.join(map(str, spec.target))} needs "
               f"{need} more release step(s) within {window:.1f} days. The median gap between its last {len(gaps)} releases "
               f"is {med:.1f} days" + (f"; historically, {hits} of {trials} comparable windows produced that many steps." if trials else "."))
    working = [f"releases on the {spec.target[0]}.x line considered: {len(rel)}", f"step size: {'minor' if minor_level else 'patch'}",
               f"conditioned on no release in the first {elapsed:.1f} days", f"P(YES) ~ (hits+0.5)/(trials+1) = {p:.3f}" if p is not None else "too few windows"]
    return QuantResult("github-releases", p, finding, working, [url], rows)


# ============================================================================ dispatch
def run_quant(m: Market, get: Getter, out_dir: Path) -> QuantResult | None:
    for parse, fn in ((parse_weather, weather), (parse_release, releases)):
        spec = parse(m)
        if spec is not None:
            res = fn(spec, get)
            res.write_csv(out_dir, f"{m.address[:10]}_{res.adapter}")
            return res
    return None
