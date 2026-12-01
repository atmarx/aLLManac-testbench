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


def ask(zip_code, start, end=None):
    """The ZIP and the days as they'll be used, or WeatherError.  Nothing is
    sent for an ask that fails here."""
    z = str(zip_code or "").strip()
    if not _ZIP.match(z):
        raise WeatherError(SAY["zip"])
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
    if z not in zips():
        raise WeatherError(SAY["no-zip"].format(zip=z))
    return z, first, last


async def _get(client, ua, url, params=None):
    """JSON from the NWS, through the proxy.  Any other host is refused."""
    import httpx
    full = url + ("?" + urlencode(params) if params else "")
    p = urlsplit(full)
    if p.scheme != "https" or p.hostname != HOST or p.port not in (None, 443):
        raise WeatherError(SAY["down"].format(which="it pointed somewhere else"))
    client.cookies.clear()
    try:
        async with client.stream("GET", full, headers={"User-Agent": ua,
                                                       "Accept": "application/geo+json"}) as r:
            if r.status_code == 404:
                raise LookupError("404")
            if r.status_code != 200:
                raise WeatherError(SAY["down"].format(which=f"it answered {r.status_code}"))
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > BODY_MAX:
                    raise WeatherError(SAY["down"].format(which="it sent too much"))
    except (WeatherError, LookupError):
        raise
    except httpx.HTTPError:
        raise WeatherError(SAY["down"].format(which="it couldn't be reached")) from None
    try:
        return json.loads(bytes(body))
    except ValueError:
        raise WeatherError(SAY["down"].format(which="it sent no forecast")) from None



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
