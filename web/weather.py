"""The weather tool: a forecast for a town or city, from a place name and
nothing else.

The model gives a place name.  The server geocodes it and builds every
address itself, to three fixed hosts, so this tool can't carry a conversation
out any more than read_page can: what leaves is the place name, to the
geocoder, and a town centre's coordinates, to the forecast service.

- The geocoder is Open-Meteo's, for every place.  Only populated places are
  kept (a city, a town, a village), never a park, an airport or a street, and
  a name with a digit in it (a street number, a postcode, coordinates) isn't
  sent at all.
- In the US and its territories the forecast is the National Weather
  Service's (api.weather.gov), with its alerts.  Elsewhere, or when the NWS
  doesn't answer, it is Open-Meteo's, which has no alerts.
- Open-Meteo's free API is for non-commercial use, with attribution, which the
  answer carries.  A box whose use isn't that sets WEB_WEATHER=off, and the
  tool isn't offered.

Everything goes through the egress proxy, like a page read, with the same
User-Agent (NWS asks for a contact in it).  Forecasts are kept ten minutes and
places a day, in memory, by place and never by person.
"""

import datetime as dt
import re
import time
from collections import OrderedDict
from urllib.parse import urlencode, urlsplit

import pages

GEOCODER = "https://geocoding-api.open-meteo.com/v1/search"
NWS = "https://api.weather.gov"
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
HOSTS = {"geocoding-api.open-meteo.com", "api.weather.gov", "api.open-meteo.com"}
NWS_COUNTRIES = {"US", "PR", "GU", "VI", "AS", "MP"}
PLACE_MAX = 100
BODY_MAX = 1024 * 1024
FORECAST_SECONDS = 600
PLACE_SECONDS = 86400
KEPT = 256
ALERTS_MAX = 5

_PLACE_OK = re.compile(r"^[^\W\d_][^\d/\\:@?#&=<>\[\]{}|\"]*$")

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
COUNTRY_ALIASES = {"usa": "US", "u.s.": "US", "u.s.a.": "US", "united states of america": "US",
                   "america": "US", "uk": "GB", "u.k.": "GB", "britain": "GB",
                   "great britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB"}

WMO = {0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog",
       48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
       56: "light freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain",
       65: "heavy rain", 66: "light freezing rain", 67: "freezing rain", 71: "light snow",
       73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
       82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
       95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with heavy hail"}

SAY = {
    "empty": "Say which town or city.",
    "not-a-place": ("Give a town or city with its state or country, such as \"Philadelphia, PA\" "
                    "or \"Lyon, France\".  A street address, a postcode or coordinates aren't sent."),
    "not-found": ("No town or city called \"{place}\" was found.  Ask the person which place "
                  "they mean, with its state or country."),
    "down": "The weather service isn't answering just now ({which}).  Try again in a few minutes.",
}


class WeatherError(Exception):
    """Words for the reader: why there's no forecast."""


_cache: "OrderedDict[tuple, tuple[float, object]]" = OrderedDict()


def _kept(key):
    got = _cache.get(key)
    return got[1] if got and got[0] > time.time() else None


def _keep(key, value, seconds):
    _cache[key] = (time.time() + seconds, value)
    _cache.move_to_end(key)
    while len(_cache) > KEPT:
        _cache.popitem(last=False)


def place_words(place):
    """The place as it will be sent, or WeatherError: letters, spaces and a
    comma or two, never a digit, a slash or anything address-shaped."""
    p = " ".join(str(place or "").split())
    if not p:
        raise WeatherError(SAY["empty"])
    if len(p) > PLACE_MAX or not _PLACE_OK.match(p):
        raise WeatherError(SAY["not-a-place"])
    return p


async def _get(client, url, params, user_agent, accept="application/json"):
    """JSON from one of the fixed hosts, through the proxy."""
    import httpx
    full = url + ("?" + urlencode(params) if params else "")
    p = urlsplit(full)
    if p.scheme != "https" or p.hostname not in HOSTS or p.port not in (None, 443):
        raise WeatherError("That isn't a weather service this tool asks.")
    client.cookies.clear()
    try:
        async with client.stream("GET", full, headers={"User-Agent": user_agent, "Accept": accept}) as r:
            if r.status_code != 200:
                raise WeatherError(SAY["down"].format(which=f"{p.hostname} answered {r.status_code}"))
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > BODY_MAX:
                    raise WeatherError(SAY["down"].format(which=f"{p.hostname} sent too much"))
    except WeatherError:
        raise
    except httpx.HTTPError:
        raise WeatherError(SAY["down"].format(which=f"{p.hostname} couldn't be reached")) from None
    import json
    try:
        return json.loads(bytes(body))
    except ValueError:
        raise WeatherError(SAY["down"].format(which=f"{p.hostname} sent no forecast")) from None


def _matches(rec, qualifier):
    q = qualifier.strip().lower().rstrip(".")
    if not q:
        return True
    cc = (rec.get("country_code") or "").upper()
    names = {(rec.get("admin1") or "").lower(), (rec.get("admin2") or "").lower(),
             (rec.get("country") or "").lower(), cc.lower()}
    if q.upper() in US_STATES and cc == "US":
        return US_STATES[q.upper()].lower() == (rec.get("admin1") or "").lower()
    if q in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[q] == cc
    return q in names


def label(rec):
    bits = [rec.get("name"), rec.get("admin1"), rec.get("country")]
    out = []
    for b in bits:
        b = pages.clean(str(b or "")).replace("\n", " ")[:80]
        if b and b not in out:
            out.append(b)
    return ", ".join(out)


async def geocode(client, place, user_agent):
    """(the place chosen, other places with the name) for 'Town, State, Country'."""
    name, *qualifiers = [s.strip() for s in place.split(",")]
    if not name:
        raise WeatherError(SAY["not-a-place"])
    key = ("place", name.lower())
    found = _kept(key)
    if found is None:
        body = await _get(client, GEOCODER, {"name": name, "count": 20, "language": "en",
                                             "format": "json"}, user_agent)
        found = [r for r in body.get("results") or []
                 if str(r.get("feature_code") or "").startswith("PPL")
                 and isinstance(r.get("latitude"), (int, float))
                 and isinstance(r.get("longitude"), (int, float))]
        _keep(key, found, PLACE_SECONDS)
    hits = [r for r in found if all(_matches(r, q) for q in qualifiers)]
    if not hits:
        raise WeatherError(SAY["not-found"].format(place=place))
    others, seen = [], {label(hits[0])}
    for r in hits[1:]:
        lab = label(r)
        if lab not in seen:
            seen.add(lab)
            others.append(lab)
    return hits[0], others[:4]


def _line(text, cap):
    t = pages.clean(str(text or "")).replace("\n", " ")
    return t if len(t) <= cap else t[:cap].rsplit(" ", 1)[0] + "…"


def _local(stamp, offset_from):
    """An NWS UTC time, in the place's local time (the offset its forecast
    periods carry, so no time zone database is needed)."""
    try:
        t = dt.datetime.fromisoformat(stamp)
        off = dt.datetime.fromisoformat(offset_from).utcoffset()
        return (t.astimezone(dt.timezone(off)).strftime("%a %Y-%m-%d %H:%M local time")
                + t.astimezone(dt.timezone.utc).strftime(" (%H:%M UTC)"))
    except (TypeError, ValueError):
        return str(stamp or "an unstated time")


async def nws(client, rec, user_agent):
    lat, lon = round(rec["latitude"], 4), round(rec["longitude"], 4)
    geo = "application/geo+json"
    point = await _get(client, f"{NWS}/points/{lat},{lon}", None, user_agent, geo)
    url = str(((point.get("properties") or {}).get("forecast")) or "")
    if not url.startswith(NWS + "/"):
        raise WeatherError(SAY["down"].format(which="the National Weather Service gave no forecast here"))
    fc = await _get(client, url, None, user_agent, geo)
    props = fc.get("properties") or {}
    periods = props.get("periods") or []
    if not periods:
        raise WeatherError(SAY["down"].format(which="the National Weather Service sent no periods"))
    try:
        alerts = (await _get(client, f"{NWS}/alerts/active", {"point": f"{lat},{lon}"},
                             user_agent, geo)).get("features") or []
        alert_lines = []
        for a in alerts[:ALERTS_MAX]:
            ap = a.get("properties") or {}
            alert_lines.append(f"- {_line(ap.get('event'), 80)} ({_line(ap.get('severity'), 20).lower()}): "
                               f"{_line(ap.get('headline'), 300)}"
                               + (f"  What to do: {_line(ap.get('instruction'), 400)}" if ap.get("instruction") else ""))
        if len(alerts) > ALERTS_MAX:
            alert_lines.append(f"- and {len(alerts) - ALERTS_MAX} more.")
        alert_text = ("Alerts in effect:\n" + "\n".join(alert_lines)) if alert_lines else "No weather alerts in effect."
    except WeatherError:
        alert_text = "The alerts couldn't be checked just now."
    page = f"https://forecast.weather.gov/MapClick.php?lat={lat}&lon={lon}"
    issued = _local(props.get("updateTime") or props.get("generatedAt"), periods[0].get("startTime"))
    lines = []
    for p in periods[:14]:
        rain = (p.get("probabilityOfPrecipitation") or {}).get("value")
        said = p.get("detailedForecast")    # it gives the chance of rain itself when it matters
        lines.append(f"- {_line(p.get('name'), 40)}: {_line(said or p.get('shortForecast'), 400)}"
                     + (f"  Chance of precipitation {rain}%." if not said and isinstance(rain, (int, float)) and rain else ""))
    return ("the National Weather Service (weather.gov)", page, f"Issued {issued}.", alert_text, lines)


def _day(iso):
    try:
        return dt.date.fromisoformat(iso).strftime("%a %Y-%m-%d")
    except (TypeError, ValueError):
        return str(iso)


async def open_meteo(client, rec, user_agent):
    lat, lon = round(rec["latitude"], 4), round(rec["longitude"], 4)
    body = await _get(client, OPEN_METEO, {
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 7,
        "current": "temperature_2m,weather_code,wind_speed_10m",
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_probability_max,precipitation_sum,wind_speed_10m_max")}, user_agent)
    d, u = body.get("daily") or {}, body.get("daily_units") or {}
    days = d.get("time") or []
    if not days:
        raise WeatherError(SAY["down"].format(which="Open-Meteo sent no forecast"))

    def at(k, i):
        v = d.get(k) or []
        return v[i] if i < len(v) else None
    deg, mm, kmh = u.get("temperature_2m_max", "°C"), u.get("precipitation_sum", "mm"), u.get("wind_speed_10m_max", "km/h")
    lines = []
    for i, day in enumerate(days[:7]):
        lo, hi = at("temperature_2m_min", i), at("temperature_2m_max", i)
        rain, amount, wind = at("precipitation_probability_max", i), at("precipitation_sum", i), at("wind_speed_10m_max", i)
        bits = [WMO.get(at("weather_code", i), "conditions not given")]
        if lo is not None and hi is not None:
            bits.append(f"{round(lo)} to {round(hi)}{deg}")
        if rain:
            bits.append(f"chance of precipitation {round(rain)}%" + (f", {amount} {mm}" if amount else ""))
        if wind is not None:
            bits.append(f"wind up to {round(wind)} {kmh}")
        lines.append(f"- {_day(day)}: " + ", ".join(bits) + ".")
    cur, cu = body.get("current") or {}, body.get("current_units") or {}
    issued = "Open-Meteo gives no issue time; it is a model forecast fetched just now."
    if cur.get("temperature_2m") is not None:
        when = str(cur.get("time") or "").replace("T", " ")
        issued += (f"  Now ({when} local time): {round(cur['temperature_2m'])}{cu.get('temperature_2m', '°C')}, "
                   f"{WMO.get(cur.get('weather_code'), 'conditions not given')}"
                   + (f", wind {round(cur['wind_speed_10m'])} {cu.get('wind_speed_10m', 'km/h')}"
                      if cur.get("wind_speed_10m") is not None else "") + ".")
    return ("Open-Meteo (weather data by Open-Meteo.com, CC BY 4.0)", "https://open-meteo.com/",
            issued, "Open-Meteo carries no weather alerts; the country's own weather service has any warnings.",
            lines)


async def forecast(client, place, user_agent):
    """The text weather() returns."""
    p = place_words(place)
    rec, others = await geocode(client, p, user_agent)
    key = ("forecast", round(rec["latitude"], 2), round(rec["longitude"], 2))
    got = _kept(key)
    fell_back = ""
    if got is None:
        if (rec.get("country_code") or "").upper() in NWS_COUNTRIES:
            try:
                got = await nws(client, rec, user_agent)
            except WeatherError:
                fell_back = "  (The National Weather Service didn't answer, so this is Open-Meteo's forecast.)"
                got = await open_meteo(client, rec, user_agent)
        else:
            got = await open_meteo(client, rec, user_agent)
        _keep(key, got, FORECAST_SECONDS)
    service, page, issued, alerts, lines = got
    head = (f"The weather for {label(rec)} (its centre, {rec['latitude']:.2f}, {rec['longitude']:.2f}), "
            f"from {service}.{fell_back}  {issued}  Cite the service and this address: {page}")
    out = [head]
    if others:
        out.append("Other places with that name: " + "; ".join(others)
                   + ".  If the person may mean one of those, ask.")
    out += [alerts, "\n".join(lines)]
    return "\n\n".join(out)
