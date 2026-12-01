"""The weather tool: the National Weather Service's forecast for a US ZIP code,
for the days asked about.  (xram's ruling, 2026-12-01.)

The model gives a ZIP code, exactly five digits, and one date or two.  The
ZIP is looked up on the box, in the Census Bureau's ZCTA gazetteer
(zcta.tsv.gz, public domain; zcta_build.py remakes it), so it never leaves.
What goes out is the ZIP area's internal point, to 4 decimals, to one fixed
host, api.weather.gov, and nothing the model wrote reaches an address: the
server builds every URL, and an address the NWS hands back is followed only
if it is on that host.

The days pick the shape, because "do I need an umbrella tomorrow" and "which
day next week is best for a kite" are different questions.  One or two days
get the hourly forecast; longer gets the day and night periods.  Alerts come
either way.  A day past the forecast's end says there's no forecast yet,
never a guess.

Everything goes through the egress proxy, like a page read, with the same
User-Agent (the NWS asks for a contact in it).  Grid points are kept a day and
forecasts ten minutes, in memory, by place and never by person.  Nothing
here logs.

Outside the US, and only on a box with an OpenWeather key, a town's name can
stand in for the ZIP (forecast_abroad, at the end of this file).
"""

import datetime as dt
import gzip
import json
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pages

NWS = "https://api.weather.gov"
HOST = "api.weather.gov"
TABLE = Path(__file__).resolve().parent / "zcta.tsv.gz"
BODY_MAX = 4 * 1024 * 1024
FORECAST_SECONDS = 600
POINT_SECONDS = 86400
KEPT = 512
ALERTS_MAX = 5
HOURLY_DAYS = 2           # up to this many days come by the hour
SPAN_MAX = 14             # days in one ask

_ZIP = re.compile(r"^\d{5}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SAY = {
    "zip": "Give a US ZIP code: exactly five digits, such as \"19104\".",
    "date": "Give the dates as YYYY-MM-DD, such as \"2026-12-02\".",
    "order": "The end date is before the start date.",
    "span": f"Ask for at most {SPAN_MAX} days at once.",
    "no-zip": ("{zip} isn't in the Census's table of ZIP areas.  A ZIP that is only PO boxes, "
               "one building, or new has no area of its own: ask for the ZIP code of where "
               "they'll be, or a nearby one."),
    "no-grid": ("The National Weather Service has no forecast for {zip}'s area (it covers the "
                "US and its territories).  Search instead."),
    "down": ("The National Weather Service isn't answering just now ({which}).  Try again in a "
             "few minutes, or search."),
}


class WeatherError(Exception):
    """Words for the reader: why there's no forecast."""


_zips = None
_cache: "OrderedDict[tuple, tuple[float, object]]" = OrderedDict()


def zips():
    """ZIP -> (lat, lon), read once."""
    global _zips
    if _zips is None:
        table = {}
        with gzip.open(TABLE, "rt", encoding="ascii") as f:
            for line in f:
                z, lat, lon = line.rstrip("\n").split("\t")
                table[z] = (float(lat), float(lon))
        _zips = table
    return _zips


def _kept(key):
    got = _cache.get(key)
    return got[1] if got and got[0] > time.time() else None


def _keep(key, value, seconds):
    _cache[key] = (time.time() + seconds, value)
    _cache.move_to_end(key)
    while len(_cache) > KEPT:
        _cache.popitem(last=False)


def dates(start, end=None):
    """(first, last) as dates, or WeatherError."""
    days = []
    for d in (start, end or start):
        d = str(d or "").strip()
        if not _DATE.match(d):
            raise WeatherError(SAY["date"])
        try:
            days.append(dt.date.fromisoformat(d))
        except ValueError:
            raise WeatherError(SAY["date"]) from None
    first, last = days
    if last < first:
        raise WeatherError(SAY["order"])
    if (last - first).days + 1 > SPAN_MAX:
        raise WeatherError(SAY["span"])
    return first, last


def ask(zip_code, start, end=None):
    """The ZIP and the days as they'll be used, or WeatherError.  Nothing is
    sent for an ask that fails here."""
    z = str(zip_code or "").strip()
    if not _ZIP.match(z):
        raise WeatherError(SAY["zip"])
    first, last = dates(start, end)
    if z not in zips():
        raise WeatherError(SAY["no-zip"].format(zip=z))
    return z, first, last


async def _get(client, ua, url, params=None, host=HOST, down="down"):
    """JSON from one fixed host, through the proxy.  Any other host is
    refused, so an address a reply hands back can't lead anywhere else.  The
    errors never quote the address: an OpenWeather one carries the key."""
    import httpx
    full = url + ("?" + urlencode(params) if params else "")
    p = urlsplit(full)
    if p.scheme != "https" or p.hostname != host or p.port not in (None, 443):
        raise WeatherError(SAY[down].format(which="it pointed somewhere else"))
    client.cookies.clear()
    try:
        async with client.stream("GET", full, headers={"User-Agent": ua,
                                                       "Accept": "application/geo+json"}) as r:
            if r.status_code == 404:
                raise LookupError("404")
            if r.status_code != 200:
                raise WeatherError(SAY[down].format(which=f"it answered {r.status_code}"))
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > BODY_MAX:
                    raise WeatherError(SAY[down].format(which="it sent too much"))
    except (WeatherError, LookupError):
        raise
    except httpx.HTTPError:
        raise WeatherError(SAY[down].format(which="it couldn't be reached")) from None
    try:
        return json.loads(bytes(body))
    except ValueError:
        raise WeatherError(SAY[down].format(which="it sent no forecast")) from None



def _line(text, cap):
    t = pages.clean(str(text or "")).replace("\n", " ")
    return t if len(t) <= cap else t[:cap].rsplit(" ", 1)[0] + "…"


def _when(stamp):
    try:
        return dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None


def _issued(stamp, zone_from):
    """An NWS UTC time in the place's local time (the offset its forecast
    carries, so no time zone database is needed)."""
    t, z = _when(stamp), _when(zone_from)
    if not t or not z:
        return "at an unstated time"
    return (t.astimezone(z.tzinfo).strftime("%a %Y-%m-%d %H:%M local time")
            + t.astimezone(dt.timezone.utc).strftime(" (%H:%M UTC)"))


def _rain(p):
    v = (p.get("probabilityOfPrecipitation") or {}).get("value")
    return f"{round(v)}%" if isinstance(v, (int, float)) else "not given"


def _wind(p):
    if str(p.get("windSpeed") or "").strip() == "0 mph":
        return "calm"
    w = " ".join(x for x in (_line(p.get("windDirection"), 5), _line(p.get("windSpeed"), 30)) if x)
    return w or "not given"


async def _place(client, ua, z):
    lat, lon = zips()[z]
    key = ("point", lat, lon)
    got = _kept(key)
    if got is None:
        try:
            point = await _get(client, ua, f"{NWS}/points/{lat:.4f},{lon:.4f}")
        except LookupError:
            raise WeatherError(SAY["no-grid"].format(zip=z)) from None
        props = point.get("properties") or {}
        rel = ((props.get("relativeLocation") or {}).get("properties")) or {}
        near = ", ".join(x for x in (_line(rel.get("city"), 60), _line(rel.get("state"), 4)) if x)
        got = (str(props.get("forecast") or ""), str(props.get("forecastHourly") or ""), near)
        _keep(key, got, POINT_SECONDS)
    return (lat, lon) + got


async def _forecast(client, ua, url):
    if not url:
        raise WeatherError(SAY["down"].format(which="it gave no forecast for this area"))
    got = _kept(("forecast", url))
    if got is None:
        try:
            got = (await _get(client, ua, url)).get("properties") or {}
        except LookupError:
            raise WeatherError(SAY["down"].format(which="its forecast for this area is missing")) from None
        _keep(("forecast", url), got, FORECAST_SECONDS)
    return got


async def _alerts(client, ua, lat, lon):
    key = ("alerts", lat, lon)
    got = _kept(key)
    if got is None:
        try:
            feats = (await _get(client, ua, f"{NWS}/alerts/active", {"point": f"{lat:.4f},{lon:.4f}"})).get("features") or []
        except (WeatherError, LookupError):
            return "The alerts couldn't be checked just now."
        lines = []
        for a in feats[:ALERTS_MAX]:
            ap = a.get("properties") or {}
            lines.append(f"- {_line(ap.get('event'), 80)} ({_line(ap.get('severity'), 20).lower()}): "
                         f"{_line(ap.get('headline'), 300)}"
                         + (f"  What to do: {_line(ap.get('instruction'), 400)}" if ap.get("instruction") else ""))
        if len(feats) > ALERTS_MAX:
            lines.append(f"- and {len(feats) - ALERTS_MAX} more.")
        got = ("Alerts in effect:\n" + "\n".join(lines)) if lines else "No weather alerts in effect."
        _keep(key, got, FORECAST_SECONDS)
    return got


def _days(first, last):
    return first.strftime("%a %Y-%m-%d") + ("" if first == last else " to " + last.strftime("%a %Y-%m-%d"))


def _pick(props, first, last, now):
    """The periods that start on the days asked and haven't ended, and the
    last day the forecast covers."""
    periods = props.get("periods") or []
    kept, ends = [], None
    for p in periods:
        s, e = _when(p.get("startTime")), _when(p.get("endTime"))
        if not s:
            continue
        ends = s if ends is None or s > ends else ends
        if (e and e <= now) or not first <= s.date() <= last:
            continue
        kept.append((s, p))
    return kept, ends


async def forecast(client, zip_code, start, end, user_agent, now=None):
    """The text weather() returns."""
    z, first, last = ask(zip_code, start, end)
    ua = user_agent
    now = now or dt.datetime.now(dt.timezone.utc)
    lat, lon, daily_url, hourly_url, near = await _place(client, ua, z)
    hourly = (last - first).days + 1 <= HOURLY_DAYS
    props = await _forecast(client, ua, hourly_url if hourly else daily_url)
    kept, ends = _pick(props, first, last, now)
    if hourly and ends and last > ends.date():
        # Past the hourly forecast's end; the day and night periods run further.
        hourly = False
        props = await _forecast(client, ua, daily_url)
        kept, ends = _pick(props, first, last, now)
    periods = props.get("periods") or []
    if not periods:
        raise WeatherError(SAY["down"].format(which="it sent no forecast"))
    zone = _when(periods[0].get("startTime"))
    today = now.astimezone(zone.tzinfo).date() if zone else now.date()
    page = f"https://forecast.weather.gov/MapClick.php?lat={lat:.4f}&lon={lon:.4f}"
    head = (f"The National Weather Service's forecast for ZIP {z}" + (f" (near {near})" if near else "")
            + f", {_days(first, last)}, " + ("by the hour" if hourly else "by day and night")
            + f".  Issued {_issued(props.get('updateTime') or props.get('generatedAt'), periods[0].get('startTime'))}."
            + f"  Cite the National Weather Service (weather.gov) and this address: {page}")
    out = [head, await _alerts(client, ua, lat, lon)]
    runs_to = ends.strftime("%a %Y-%m-%d") if ends else "an unstated day"
    if last < today:
        out.append(f"{_days(first, last)} is past: this tool has forecasts, not past weather.")
    elif not kept:
        out.append(f"There's no forecast for {_days(first, last)} yet: this one runs to {runs_to}.")
    else:
        lines = []
        for s, p in kept:
            temp = (f"{p.get('temperature')}°{p.get('temperatureUnit') or 'F'}"
                    if p.get("temperature") is not None else "temperature not given")
            if hourly:
                lines.append(f"- {s.strftime('%a %m-%d %H:%M')}: {_line(p.get('shortForecast'), 80)}, {temp}, "
                             f"chance of precipitation {_rain(p)}, wind {_wind(p)}.")
            else:
                lines.append(f"- {_line(p.get('name'), 40)} ({s.strftime('%a %m-%d')}): {temp}, chance of "
                             f"precipitation {_rain(p)}, wind {_wind(p)}.  "
                             f"{_line(p.get('detailedForecast') or p.get('shortForecast'), 400)}")
        out.append("\n".join(lines))
        if ends and last > ends.date():
            out.append(f"The forecast runs to {runs_to}; there's none yet for the days after.")
    return "\n\n".join(out)


# ---------------------------------------------------------------- outside the US
# OpenWeather's free plan (commercial use permitted under ODbL, 60 calls a
# minute): its geocoder and its 5-day forecast in 3-hour steps.  Only with a
# key (WEB_OPENWEATHER_KEY); without one the path doesn't exist.  Not One Call
# 3.0, which bills past 1,000 calls a day.  What goes out is a town's name,
# held to what a place name looks like (letters, spaces and ,.'- only, no
# digits), and then that town's coordinates.  The key rides in the query, so
# no error or answer here ever quotes an OpenWeather address.

OWM = "https://api.openweathermap.org"
OWM_HOST = "api.openweathermap.org"
PLACE_MAX = 80
CREDIT = "Weather data © OpenWeather"
_PLACE = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ ,.'’-])*$")
_COUNTRY_ALIASES = {"UK": "GB"}
_COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

SAY.update({
    "place": ("Give a town or city and its country's two-letter code, such as \"Lyon, FR\": "
              f"letters only, at most {PLACE_MAX} characters, never a street address."),
    "both": "Give either a US ZIP code or a place outside the US, not both.",
    "neither": "Give a US ZIP code, or a town or city outside the US.",
    "no-owm": "Forecasts outside the US aren't set up here.  Search instead.",
    "no-place": ("OpenWeather found no town or city called \"{place}\".  Ask the person which "
                 "place they mean, with its country."),
    "in-us": ("{label} is in the US: use its ZIP code instead, which gets the National Weather "
              "Service's forecast.  Ask for it, or give one if you are sure of it."),
    "owm-down": "OpenWeather isn't answering just now ({which}).  Try again in a few minutes, or search.",
})


def place_words(place):
    """The place as it will be sent, or WeatherError.  Nothing is sent for a
    place refused here."""
    p = " ".join(str(place or "").split())
    if not p or len(p) > PLACE_MAX or not _PLACE.match(p):
        raise WeatherError(SAY["place"])
    return p


def _owm_matches(rec, qualifier):
    q = qualifier.strip().rstrip(".")
    if not q:
        return True
    if len(q) == 2:
        return _COUNTRY_ALIASES.get(q.upper(), q.upper()) == str(rec.get("country") or "").upper()
    return q.lower() == str(rec.get("state") or "").lower()


def _owm_label(rec):
    bits = []
    for b in (rec.get("name"), rec.get("state"), rec.get("country")):
        b = _line(b, 60)
        if b and b not in bits:
            bits.append(b)
    return ", ".join(bits)


def _compass(deg):
    return _COMPASS[round(deg / 22.5) % 16] if isinstance(deg, (int, float)) else ""


async def _owm_place(client, ua, key, place):
    name, *qualifiers = [s.strip() for s in place.split(",")]
    if not name:
        raise WeatherError(SAY["place"])
    ck = ("owm-place", name.lower())
    found = _kept(ck)
    if found is None:
        got = await _get(client, ua, f"{OWM}/geo/1.0/direct", {"q": name, "limit": 5, "appid": key},
                         host=OWM_HOST, down="owm-down")
        found = [r for r in (got if isinstance(got, list) else [])
                 if isinstance(r.get("lat"), (int, float)) and isinstance(r.get("lon"), (int, float))]
        _keep(ck, found, POINT_SECONDS)
    hits = [r for r in found if all(_owm_matches(r, q) for q in qualifiers)]
    if not hits:
        raise WeatherError(SAY["no-place"].format(place=place))
    others, seen = [], {_owm_label(hits[0])}
    for r in hits[1:]:
        lab = _owm_label(r)
        if lab not in seen:
            seen.add(lab)
            others.append(lab)
    return hits[0], others[:4]


async def forecast_abroad(client, key, place, start, end, user_agent, now=None):
    """The text weather() returns for a place outside the US."""
    if not key:
        raise WeatherError(SAY["no-owm"])
    p = place_words(place)
    first, last = dates(start, end)
    ua = user_agent
    rec, others = await _owm_place(client, ua, key, p)
    if str(rec.get("country") or "").upper() in ("US", "PR", "GU", "VI", "AS", "MP"):
        raise WeatherError(SAY["in-us"].format(label=_owm_label(rec)))
    lat, lon = round(rec["lat"], 4), round(rec["lon"], 4)
    ck = ("owm-forecast", lat, lon)
    body = _kept(ck)
    if body is None:
        body = await _get(client, ua, f"{OWM}/data/2.5/forecast",
                          {"lat": lat, "lon": lon, "units": "metric", "appid": key},
                          host=OWM_HOST, down="owm-down")
        _keep(ck, body, FORECAST_SECONDS)
    city = body.get("city") or {}
    shift = dt.timedelta(seconds=city.get("timezone") or 0)
    zone = dt.timezone(shift)
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(zone).date()
    steps = []
    for it in body.get("list") or []:
        if not isinstance(it.get("dt"), (int, float)):
            continue
        t = dt.datetime.fromtimestamp(it["dt"], dt.timezone.utc).astimezone(zone)
        steps.append((t, it))
    if not steps:
        raise WeatherError(SAY["owm-down"].format(which="it sent no forecast"))
    ends = steps[-1][0]
    kept = [(t, it) for t, it in steps if first <= t.date() <= last and t + dt.timedelta(hours=3) > now]
    by_step = (last - first).days + 1 <= HOURLY_DAYS
    cid = city.get("id")
    page = f"https://openweathermap.org/city/{int(cid)}" if isinstance(cid, int) else "https://openweathermap.org/"
    head = (f"OpenWeather's forecast for {_owm_label(rec)}, {_days(first, last)}, "
            + ("in 3-hour steps" if by_step else "by day")
            + ".  OpenWeather gives no issue time; it was fetched just now."
            + f"  Credit it as \"{CREDIT}\", and cite this address: {page}")
    out = [head]
    if others:
        out.append("Other places with that name: " + "; ".join(others) + ".  If the person may mean "
                   "one of those, ask.")
    out.append("OpenWeather's free forecast carries no weather alerts; the country's own weather "
               "service has any warnings.")

    def sky(it):
        return _line(((it.get("weather") or [{}])[0] or {}).get("description"), 60) or "conditions not given"

    def wet(it):
        return sum(float((it.get(k) or {}).get("3h") or 0) for k in ("rain", "snow"))

    if last < today:
        out.append(f"{_days(first, last)} is past: this tool has forecasts, not past weather.")
    elif not kept:
        out.append(f"There's no forecast for {_days(first, last)} yet: this one runs to "
                   f"{ends.strftime('%a %Y-%m-%d')}.")
    else:
        lines = []
        if by_step:
            for t, it in kept:
                m, w = it.get("main") or {}, it.get("wind") or {}
                bits = [sky(it)]
                if isinstance(m.get("temp"), (int, float)):
                    bits.append(f"{round(m['temp'])}°C")
                bits.append(f"chance of precipitation {round(100 * float(it.get('pop') or 0))}%"
                            + (f", {wet(it):.1f} mm" if wet(it) else ""))
                if isinstance(w.get("speed"), (int, float)):
                    bits.append(f"wind {_compass(w.get('deg'))} {round(w['speed'] * 3.6)} km/h".replace("  ", " ")
                                + (f" (gusts {round(w['gust'] * 3.6)})" if isinstance(w.get("gust"), (int, float)) else ""))
                lines.append(f"- {t.strftime('%a %m-%d %H:%M')}: " + ", ".join(bits) + ".")
        else:
            days = OrderedDict()
            for t, it in kept:
                days.setdefault(t.date(), []).append(it)
            for d, its in days.items():
                temps = [x["main"]["temp"] for x in its if isinstance((x.get("main") or {}).get("temp"), (int, float))]
                winds = [x["wind"] for x in its if isinstance((x.get("wind") or {}).get("speed"), (int, float))]
                skies = []
                for x in its:
                    if sky(x) not in skies:
                        skies.append(sky(x))
                bits = [" then ".join(skies[:3])]
                if temps:
                    bits.append(f"{round(min(temps))} to {round(max(temps))}°C")
                pop = max(float(x.get("pop") or 0) for x in its)
                total = sum(wet(x) for x in its)
                bits.append(f"chance of precipitation up to {round(100 * pop)}%" + (f", {total:.1f} mm" if total else ""))
                if winds:
                    top = max(winds, key=lambda w: w["speed"])
                    bits.append(f"wind up to {round(top['speed'] * 3.6)} km/h" + (f" from {_compass(top.get('deg'))}" if _compass(top.get("deg")) else ""))
                lines.append(f"- {d.strftime('%a %Y-%m-%d')}: " + ", ".join(bits) + ".")
        out.append("\n".join(lines))
        if last > ends.date():
            out.append(f"The forecast runs to {ends.strftime('%a %Y-%m-%d')}; there's none yet for the days after.")
    out.append(CREDIT + ".")
    return "\n\n".join(out)
