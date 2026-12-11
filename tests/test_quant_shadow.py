"""Quant engine and shadow forecaster, on sample data in the documented API formats."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from delphi_agent import quant, shadow
from delphi_agent.guard import check_draft
from delphi_agent.markets import Market

NOW = datetime(2026, 12, 11, 12, 30, tzinfo=timezone.utc)


def mk(question, closes="2026-12-12T03:30:00Z", criteria="", sources=None):
    return Market({"address": "0x" + "ab" * 20, "question": question, "closesAt": closes, "status": "open",
                   "odds": {"yes": 0.43}, "resolutionCriteria": criteria, "dataSources": sources or []})


# ------------------------------------------------------------------ weather parsing
def test_parse_weather_variants():
    s = quant.parse_weather(mk("Will the RJTT METAR at 03Z on Dec 12, 2026 report a temperature ≥11°C?"))
    assert (s.icao, s.op, s.threshold_c, s.when) == ("RJTT", "ge", 11.0, datetime(2026, 12, 12, 3, tzinfo=timezone.utc))
    s = quant.parse_weather(mk("Will KDEN's 12Z temperature be -8°C or lower on 2026-12-12?"))
    assert (s.icao, s.op, s.threshold_c) == ("KDEN", "le", -8.0)
    s = quant.parse_weather(mk("Will KORD report temp at least 35.6°F at 12Z?", closes="2026-12-12T13:00:00Z"))
    assert s.op == "ge" and abs(s.threshold_c - 2.0) < 1e-9 and s.when.day == 12 and s.when.hour == 12
    assert quant.parse_weather(mk("Will Norway win the mass start?")) is None


def fake_weather_get(members_at_target, metar_temp=9.0, mean_at_obs=8.0):
    target = datetime(2026, 12, 12, 3, tzinfo=timezone.utc)
    obs_hour = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    times = [obs_hour + timedelta(hours=h) for h in range(0, 24)]

    def get(url, params=None):
        if "metar" in url:
            return [{"icaoId": "RJTT", "temp": metar_temp, "reportTime": "2026-12-11 12:00:00",
                     "rawOb": "RJTT 111200Z 34005KT 9999 FEW030 09/M02 Q1020", "lat": 35.55, "lon": 139.78}]
        hourly = {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in times]}
        for i, v in enumerate(members_at_target):
            series = [mean_at_obs] * len(times)
            series[times.index(target)] = v
            hourly[f"temperature_2m_member{i:02d}_ecmwf_ifs025"] = series
        return {"hourly": hourly}
    return get


def test_weather_bias_and_rounding():
    spec = quant.WeatherSpec("RJTT", datetime(2026, 12, 12, 3, tzinfo=timezone.utc), 11.0, "ge")
    # every member at 10.0 C raw; METAR is 1 C warmer than the ensemble now -> corrected ~10.7 C
    res = quant.weather(spec, fake_weather_get([10.0] * 20), now=NOW)
    assert 0.5 < res.probability_yes < 0.75          # above the 10.5 C edge, kernel-dressed
    assert all(r["raw_hit"] == 0 for r in res.rows)   # raw members all miss the edge
    assert "+1.00" in res.working[1] and "10.5" in res.finding
    # with no bias the same ensemble sits below the edge
    res2 = quant.weather(spec, fake_weather_get([10.0] * 20, metar_temp=8.0), now=NOW)
    assert res2.probability_yes < 0.4 < res.probability_yes


def test_weather_csv(tmp_path):
    spec = quant.WeatherSpec("RJTT", datetime(2026, 12, 12, 3, tzinfo=timezone.utc), 11.0, "ge")
    res = quant.weather(spec, fake_weather_get([9.0, 11.0, 12.0]), now=NOW)
    path = res.write_csv(tmp_path, "x")
    text = path.read_text()
    assert text.startswith("# ") and "member,raw_c,bias_corrected_c" in text and text.count("\n") >= 4


# ------------------------------------------------------------------ releases
def gh(tags_days):
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)
    return [{"tag_name": t, "published_at": (base + timedelta(days=d)).isoformat().replace("+00:00", "Z"),
             "draft": False, "prerelease": False} for t, d in reversed(tags_days)]


def test_parse_release():
    s = quant.parse_release(mk("Will transformers v5.28.0 or later be released on GitHub by Dec 12, 2026?"))
    assert s.repo == "huggingface/transformers" and s.target == (5, 28, 0)
    s = quant.parse_release(mk("Will v26.14.0 be listed?", sources=["https://github.com/nodejs/node/releases"]))
    assert s.repo == "nodejs/node"


def test_release_cadence_and_already_done():
    hist = [(f"v5.{i}.0", 7 * i) for i in range(10, 27)]         # weekly minor releases up to 5.26
    hist += [("v5.26.1", 7 * 26 + 2)]
    get = lambda url, params=None: gh(hist) if params.get("page") == 1 else []
    now = datetime(2026, 6, 1, tzinfo=timezone.utc) + timedelta(days=7 * 26 + 5)
    spec = quant.ReleaseSpec("huggingface/transformers", (5, 27, 0), now + timedelta(days=3))
    r = quant.releases(spec, get, now=now)
    assert r.probability_yes > 0.8 and "1 more release step" in r.finding
    spec2 = quant.ReleaseSpec("huggingface/transformers", (5, 30, 0), now + timedelta(days=3))
    assert quant.releases(spec2, get, now=now).probability_yes < 0.2
    spec3 = quant.ReleaseSpec("huggingface/transformers", (5, 20, 0), now + timedelta(days=3))
    done = quant.releases(spec3, get, now=now)
    assert done.probability_yes == 1.0 and "already published v5.20.0" in done.finding


# ------------------------------------------------------------------ shadow
def test_shadow_score():
    s = shadow.score([0.40, 0.42, 0.41], [0.60, 0.58, 0.62], "yes", 0.03)
    assert s.worth_it and s.direction_ok and s.gain_nats > 0.3 and s.shift_logit > 0
    assert not shadow.score([0.40] * 3, [0.41] * 3, "yes", 0.03).worth_it          # too small
    assert not shadow.score([0.40] * 3, [0.60] * 3, "no", 0.03).worth_it           # wrong way
    assert not shadow.score([0.2, 0.6, 0.4], [0.3, 0.7, 0.5], "yes", 0.03).worth_it  # inside the noise
    s = shadow.score([0.7] * 3, [0.5] * 3, "no", 0.03)
    assert s.worth_it and math.isclose(s.gain_nats, math.log(0.5 / 0.3))


def test_guard_counts_files():
    d = {"note": "Fact dated 2026-12-11 from the attached CSV.", "direction": "yes",
         "links": ["https://a.org"], "files": ["x.csv"]}
    assert check_draft(d, set()).ok
    d["links"].append("https://b.org")
    assert not check_draft(d, set()).ok
    assert check_draft({"note": "Fact dated 2026-12-11.", "direction": "no", "links": [], "files": ["x.csv"]}, set()).ok
