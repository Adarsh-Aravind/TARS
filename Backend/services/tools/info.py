"""Live information: weather and news, from sources built for apps to read.

Weather comes from Open-Meteo (free, no key, no account) and its geocoder.
News comes from Google News' public RSS feeds. Both are stable, documented
endpoints rather than scraped pages, so they don't break or hit bot checks the
way scraping a search engine does.

Wikipedia search lives here too; `web_search` falls back to it (and to news
search) when the general web search is unavailable.
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

import httpx

from config import settings

from .registry import tool

# Wikipedia asks API clients for a descriptive User-Agent. Generic on purpose:
# nothing about the user goes in it.
_API_UA = "TARS-desktop-assistant/1.0 (personal desktop assistant)"
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# Weather
# ---------------------------------------------------------------------------
# WMO weather interpretation codes, as Open-Meteo reports them.
_WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "heavy freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "heavy freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers",
    85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "severe thunderstorm with hail",
}


async def _geocode(client: httpx.AsyncClient, place: str) -> Optional[Dict[str, Any]]:
    """'Kochi, India' -> the best matching place, or None."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    if not parts:
        return None
    resp = await client.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": parts[0], "count": 10, "language": "en", "format": "json"},
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results:
        return None
    # "Paris, Texas": prefer a match on the qualifier (country or state).
    if len(parts) > 1:
        want = " ".join(parts[1:]).lower()
        for r in results:
            if want in f"{r.get('country', '')} {r.get('admin1', '')} {r.get('country_code', '')}".lower():
                return r
    # A bare name ("Kochi", "Paris"): the biggest place of that name is almost
    # always the one meant, not the first one the geocoder lists.
    return max(results, key=lambda r: r.get("population") or 0)


@tool(
    name="get_weather",
    description=(
        "Current weather and today's/tomorrow's forecast. Use for any weather, "
        "temperature, rain or 'should I take an umbrella' question. Pass location ONLY "
        "if the user named a place; otherwise leave it out and the user's home city is "
        "used. Never make a location up."
    ),
    parameters={
        "type": "object",
        "properties": {
            "location": {"type": "string", "description": "The place the user named, with country if they said it."},
        },
    },
)
async def get_weather(location: str = "") -> Dict[str, Any]:
    place_name = (location or settings.HOME_LOCATION or "").strip()
    if not place_name:
        return {
            "status": "error",
            "message": "No location given and no home city is set. Ask the user which city.",
        }
    imperial = settings.WEATHER_UNITS.lower().startswith("imp")
    result = await _weather_once(place_name, imperial)
    if result.get("retry"):
        # One retry: a cold connection occasionally times out on the first try.
        result = await _weather_once(place_name, imperial)
    result.pop("retry", None)
    return result


async def _weather_once(place_name: str, imperial: bool) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": _API_UA}) as client:
            place = await _geocode(client, place_name)
            if not place:
                return {"status": "error", "message": f"Couldn't find a place called '{place_name}'."}
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": place["latitude"],
                    "longitude": place["longitude"],
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                               "precipitation,weather_code,wind_speed_10m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                             "precipitation_probability_max,sunrise,sunset",
                    "timezone": "auto",
                    "forecast_days": 2,
                    "temperature_unit": "fahrenheit" if imperial else "celsius",
                    "wind_speed_unit": "mph" if imperial else "kmh",
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPError as e:
        return {"status": "error", "retry": True, "message": f"Weather service unreachable: {e}"}

    t_unit = "°F" if imperial else "°C"
    w_unit = "mph" if imperial else "km/h"

    def deg(v) -> str:
        # Whole degrees: it's spoken, and nobody says "twenty-six point nine".
        return f"{round(v)}{t_unit}" if isinstance(v, (int, float)) else "unknown"
    cur = data.get("current", {})
    daily = data.get("daily", {})

    def day(i: int) -> Dict[str, Any]:
        return {
            "conditions": _WMO.get((daily.get("weather_code") or [None] * 2)[i], "unknown"),
            "high": deg(daily["temperature_2m_max"][i]),
            "low": deg(daily["temperature_2m_min"][i]),
            "chance_of_rain": f"{daily['precipitation_probability_max'][i]}%",
            "sunrise": daily["sunrise"][i][-5:],
            "sunset": daily["sunset"][i][-5:],
        }

    where = ", ".join(p for p in [place.get("name"), place.get("admin1"), place.get("country")] if p)
    today = day(0)
    summary = (
        f"{deg(cur.get('temperature_2m'))} and {_WMO.get(cur.get('weather_code'), 'unknown')}, "
        f"feels like {deg(cur.get('apparent_temperature'))}; today {today['low']} to "
        f"{today['high']}, {today['chance_of_rain']} chance of rain."
    )
    return {
        "status": "success",
        "location": where,
        "summary": summary,
        "how_to_answer": "One short spoken sentence with just what the user asked. "
                         "Don't name the place unless they asked about somewhere else.",
        "local_time": cur.get("time", "").replace("T", " "),
        "now": {
            "conditions": _WMO.get(cur.get("weather_code"), "unknown"),
            "temperature": deg(cur.get("temperature_2m")),
            "feels_like": deg(cur.get("apparent_temperature")),
            "humidity": f"{cur.get('relative_humidity_2m')}%",
            "wind": f"{round(cur.get('wind_speed_10m') or 0)} {w_unit}",
            "precipitation_now": f"{cur.get('precipitation')} mm",
        },
        "today": day(0),
        "tomorrow": day(1),
        "source": "Open-Meteo",
    }


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------
_TOPICS = {
    "world": "WORLD", "national": "NATION", "nation": "NATION", "business": "BUSINESS",
    "technology": "TECHNOLOGY", "tech": "TECHNOLOGY", "entertainment": "ENTERTAINMENT",
    "sports": "SPORTS", "sport": "SPORTS", "science": "SCIENCE", "health": "HEALTH",
}


def _edition() -> Dict[str, str]:
    """Google News edition for the configured country, e.g. US -> en-US."""
    cc = (settings.NEWS_REGION or "US").strip().upper()[:2] or "US"
    return {"hl": f"en-{cc}", "gl": cc, "ceid": f"{cc}:en"}


def _age(pub: str) -> str:
    try:
        then = parsedate_to_datetime(pub)
    except (TypeError, ValueError):
        return ""
    mins = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    if mins < 60:
        return f"{max(mins, 1)} min ago"
    if mins < 48 * 60:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def _parse_feed(xml_text: str, limit: int) -> List[Dict[str, str]]:
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        source = item.findtext("source") or ""
        # Titles end in " - Source"; drop it, the source is its own field.
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        items.append({
            "headline": title.strip(),
            "source": source.strip(),
            "published": _age(item.findtext("pubDate") or ""),
            "link": item.findtext("link") or "",
        })
        if len(items) >= limit:
            break
    return items


async def _fetch_feed(url: str, params: Dict[str, str]) -> str:
    """GET a feed, retrying once: the occasional request just fails."""
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True,
                                 headers={"User-Agent": _BROWSER_UA}) as client:
        for attempt in range(2):
            try:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                ET.fromstring(resp.text)  # a broken or HTML reply counts as a failure
                return resp.text
            except (httpx.HTTPError, ET.ParseError):
                if attempt == 1:
                    raise
    raise RuntimeError("unreachable")


async def news_search(query: str, limit: int = 6) -> List[Dict[str, str]]:
    text = await _fetch_feed("https://news.google.com/rss/search", {"q": query, **_edition()})
    return _parse_feed(text, limit)


@tool(
    name="get_news",
    description=(
        "Today's headlines. No arguments: top stories. Set topic when the user names a "
        "category (tech news -> technology, sports news -> sports). Set query for news "
        "about a specific subject (a company, person, team, event). Tell the user the "
        "three biggest stories, one short spoken sentence each, unless they ask for "
        "more. No numbered lists, no links."
    ),
    parameters={
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "enum": ["world", "national", "business", "technology", "entertainment",
                         "sports", "science", "health"],
                "description": "News category, if the user asked for one.",
            },
            "query": {"type": "string", "description": "Search the news for this."},
            "count": {"type": "integer", "description": "Leave out (3 stories). Set only if the user asks for more."},
        },
    },
)
async def get_news(topic: str = "", query: str = "", count: int = 3) -> Dict[str, Any]:
    count = max(1, min(10, int(count or 3)))
    edition = _edition()
    try:
        if query.strip():
            stories = await news_search(query.strip(), count)
            label = f"news about '{query.strip()}'"
        else:
            section = _TOPICS.get(topic.strip().lower()) if topic else None
            url = (
                f"https://news.google.com/rss/headlines/section/topic/{section}"
                if section else "https://news.google.com/rss"
            )
            stories = _parse_feed(await _fetch_feed(url, edition), count)
            label = f"{topic.lower()} headlines" if section else "top headlines"
    except (httpx.HTTPError, ET.ParseError) as e:
        return {"status": "error", "message": f"News feed unavailable: {e}"}

    if not stories:
        return {"status": "error", "message": f"No {label} found."}
    return {
        "status": "success",
        "edition": edition["gl"],
        "stories": stories,
        "message": f"{len(stories)} {label} from Google News ({edition['gl']} edition).",
    }


# ---------------------------------------------------------------------------
# Wikipedia (general knowledge; used by web_search's fallback)
# ---------------------------------------------------------------------------
_TAG_RE = re.compile(r"<[^>]+>")


async def wikipedia_search(query: str, limit: int = 3) -> List[Dict[str, str]]:
    async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": _API_UA}) as client:
        resp = await client.get(
            "https://en.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": query,
                    "srlimit": limit, "format": "json"},
        )
        resp.raise_for_status()
        hits = resp.json().get("query", {}).get("search", [])
        titles = [h.get("title", "") for h in hits if h.get("title")]
        # The whole lead section, not the one-paragraph summary: the fact
        # asked about (who won, when it ended) is often in its second or third
        # paragraph, and a model handed a snippet without it guesses instead.
        intros: Dict[str, str] = {}
        if titles:
            try:
                x = await client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={"action": "query", "prop": "extracts", "exintro": 1,
                            "explaintext": 1, "titles": "|".join(titles),
                            "format": "json", "redirects": 1},
                )
                if x.status_code == 200:
                    for page in x.json().get("query", {}).get("pages", {}).values():
                        intros[page.get("title", "")] = page.get("extract") or ""
            except httpx.HTTPError:
                pass
        results = []
        for hit in hits:
            title = hit.get("title", "")
            summary = intros.get(title) or _TAG_RE.sub("", hit.get("snippet", ""))
            results.append({
                "title": title,
                "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
                "snippet": summary[:1500],
            })
        return results
