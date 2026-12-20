"""Real-time fog & visibility service using Open-Meteo (free, zero API key required).

Maps live visibility (meters) and WMO weather codes to IMD-aligned Indian Railways fog levels:
  - < 200 m   : VERY_DENSE_FOG
  - 200-499 m : DENSE_FOG
  - 500-999 m : MODERATE_FOG
  - 1000-2000 m (or WMO 45/48): LIGHT_FOG
  - > 2000 m  : CLEAR
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

from feeds.timetable_service import extract_station_code

_CACHE_TTL_SEC = 600.0  # 10 minutes
_CACHE_LOCK = threading.Lock()
_WEATHER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

# Coordinates (lat, lon, display_name) for major Indian Railways hubs (especially winter-fog corridor)
STATION_COORDS: dict[str, tuple[float, float, str]] = {
    "CNB": (26.4547, 80.3512, "Kanpur Central"),
    "CPA": (26.4628, 80.3251, "Kanpur Anwarganj"),
    "NDLS": (28.6429, 77.2191, "New Delhi"),
    "DLI": (28.6619, 77.2279, "Old Delhi"),
    "NZM": (28.5877, 77.2508, "Hazrat Nizamuddin"),
    "ANVT": (28.6469, 77.3160, "Anand Vihar Terminal"),
    "GZB": (28.6480, 77.4285, "Ghaziabad"),
    "ALJN": (27.8974, 78.0880, "Aligarh Jn"),
    "TDL": (27.2072, 78.2345, "Tundla Jn"),
    "ETW": (26.7855, 79.0155, "Etawah Jn"),
    "PHD": (26.6223, 79.4613, "Phaphund"),
    "LKO": (26.8318, 80.9191, "Lucknow Charbagh"),
    "LJN": (26.8318, 80.9191, "Lucknow Jn"),
    "ON": (26.5471, 80.4878, "Unnao Jn"),
    "PRYJ": (25.4484, 81.8257, "Prayagraj Jn"),
    "ALD": (25.4484, 81.8257, "Prayagraj Jn"),
    "DDU": (25.2809, 83.1190, "Pt. DD Upadhyaya Jn"),
    "MGS": (25.2809, 83.1190, "Pt. DD Upadhyaya Jn"),
    "BSB": (25.3270, 82.9866, "Varanasi Jn"),
    "GKP": (26.7484, 83.3812, "Gorakhpur Jn"),
    "GD": (27.1338, 81.9619, "Gonda Jn"),
    "BBK": (26.9242, 81.1965, "Barabanki Jn"),
    "RBL": (26.2298, 81.2400, "Rae Bareli Jn"),
    "MBDP": (25.9154, 81.9968, "Pratapgarh Jn"),
    "PBH": (25.9154, 81.9968, "Pratapgarh Jn"),
    "PNBE": (25.6033, 85.1372, "Patna Jn"),
    "GAYA": (24.8037, 84.9994, "Gaya Jn"),
    "DHN": (23.7957, 86.4304, "Dhanbad Jn"),
    "ASN": (23.6889, 86.9661, "Asansol Jn"),
    "HWH": (22.5839, 88.3426, "Howrah Jn"),
    "SDAH": (22.5675, 88.3714, "Sealdah"),
    "KOAA": (22.6019, 88.3840, "Kolkata"),
    "AGC": (27.1586, 77.9897, "Agra Cantt"),
    "AF": (27.1825, 78.0211, "Agra Fort"),
    "MTJ": (27.4765, 77.6743, "Mathura Jn"),
    "GWL": (26.2124, 78.1828, "Gwalior Jn"),
    "VGLJ": (25.4484, 78.5546, "Jhansi Jn"),
    "JHS": (25.4484, 78.5546, "Jhansi Jn"),
    "ORAI": (25.9927, 79.4526, "Orai"),
    "BPL": (23.2673, 77.4126, "Bhopal Jn"),
    "RKMP": (23.2219, 77.4394, "Rani Kamalapati"),
    "BINA": (24.1830, 78.1806, "Bina Jn"),
    "LAR": (24.6912, 78.4190, "Lalitpur"),
    "MB": (28.8319, 78.7697, "Moradabad"),
    "BE": (28.3490, 79.4191, "Bareilly"),
    "ASR": (31.6331, 74.8672, "Amritsar Jn"),
    "LDH": (30.9120, 75.8477, "Ludhiana Jn"),
    "UMB": (30.3398, 76.8277, "Ambala Cantt"),
    "CDG": (30.7016, 76.8211, "Chandigarh"),
    "JP": (26.9196, 75.7878, "Jaipur Jn"),
    "ADI": (23.0266, 72.6010, "Ahmedabad Jn"),
    "CSMT": (18.9398, 72.8355, "Mumbai CSMT"),
    "BCT": (18.9696, 72.8193, "Mumbai Central"),
    "PUNE": (18.5289, 73.8744, "Pune Jn"),
    "NGP": (21.1520, 79.0882, "Nagpur Jn"),
    "MAS": (13.0827, 80.2757, "Chennai Central"),
    "SBC": (12.9781, 77.5696, "KSR Bengaluru"),
    "HYB": (17.3924, 78.4680, "Hyderabad"),
    "SC": (17.4344, 78.5016, "Secunderabad Jn"),
    "BBS": (20.2669, 85.8436, "Bhubaneswar"),
    "PURI": (19.8077, 85.8390, "Puri"),
    "RNC": (23.3514, 85.3204, "Ranchi"),
    "GHY": (26.1818, 91.7503, "Guwahati"),
}

_WMO_LABELS: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Light snow",
    80: "Rain showers",
    95: "Thunderstorm",
}


def classify_fog(visibility_m: Optional[float], weather_code: Optional[int] = None) -> dict[str, Any]:
    """Classify visibility (m) & WMO code into IMD-aligned fog severity."""
    code = int(weather_code) if weather_code is not None else 0
    vis = float(visibility_m) if visibility_m is not None else 10000.0
    is_wmo_fog = code in (45, 48)

    if vis < 200:
        return {
            "fog_level": "VERY_DENSE_FOG",
            "fog_label": "Very Dense Fog",
            "fog_label_hi": "अत्यधिक घना कोहरा",
            "is_fog": True,
            "fog_mode": "FOG",
            "severity": "risk",
            "delay_risk_note": "Severe fog (<200m visibility). Major train delays likely — add extra buffer & keep backup trains ready.",
            "delay_risk_note_hi": "अत्यधिक घना कोहरा (200m से कम दृश्यता)। ट्रेनें काफी लेट हो सकती हैं — वैकल्पिक ट्रेन तैयार रखें।",
        }
    if vis < 500:
        return {
            "fog_level": "DENSE_FOG",
            "fog_label": "Dense Fog",
            "fog_label_hi": "घना कोहरा",
            "is_fog": True,
            "fog_mode": "FOG",
            "severity": "risk",
            "delay_risk_note": "Dense fog (200–500m visibility). Trains typically slow down sharply — monitor delays closely.",
            "delay_risk_note_hi": "घना कोहरा (200–500m दृश्यता)। ट्रेनें धीमी चल सकती हैं — देरी पर लगातार नज़र रखें।",
        }
    if vis < 1000:
        return {
            "fog_level": "MODERATE_FOG",
            "fog_label": "Moderate Fog",
            "fog_label_hi": "मध्यम कोहरा",
            "is_fog": True,
            "fog_mode": "FOG",
            "severity": "watch",
            "delay_risk_note": "Moderate fog (500–1000m visibility). Minor-to-moderate delays possible near this junction.",
            "delay_risk_note_hi": "मध्यम कोहरा (500–1000m दृश्यता)। इस स्टेशन के पास हल्की से मध्यम देरी संभव है।",
        }
    if vis <= 2000 or is_wmo_fog:
        return {
            "fog_level": "LIGHT_FOG",
            "fog_label": "Mist / Light Fog",
            "fog_label_hi": "हल्का कोहरा / धुंध",
            "is_fog": True,
            "fog_mode": "FOG",
            "severity": "watch",
            "delay_risk_note": "Light fog or mist around the station. Watch for slow-downs, especially late night or early morning.",
            "delay_risk_note_hi": "स्टेशन के आसपास हल्की धुंध/कोहरा है। रात या सुबह के समय हल्की देरी हो सकती है।",
        }
    return {
        "fog_level": "CLEAR",
        "fog_label": "Clear Visibility",
        "fog_label_hi": "साफ़ मौसम",
        "is_fog": False,
        "fog_mode": "CLEAR",
        "severity": "safe",
        "delay_risk_note": "Good visibility right now — no fog-related slowdowns expected at this station.",
        "delay_risk_note_hi": "अभी दृश्यता साफ़ है — इस स्टेशन पर कोहरे की वजह से देरी की संभावना कम है।",
    }


def _format_visibility(vis_m: Optional[float]) -> str:
    if vis_m is None:
        return "—"
    v = float(vis_m)
    if v >= 1000:
        return f"{v / 1000.0:.1f} km"
    return f"{int(round(v))} m"


def _resolve_station_coords(raw_station: str) -> Optional[tuple[float, float, str, str]]:
    code = extract_station_code(raw_station)
    if code in STATION_COORDS:
        lat, lon, label = STATION_COORDS[code]
        return lat, lon, code, label

    # Clean query name for Open-Meteo geocoding (e.g. "Kanpur Central (CNB)" -> "Kanpur")
    clean_name = raw_station.split("(")[0].replace("Jn.", "").replace("Jn", "").replace("Central", "").strip()
    if not clean_name:
        clean_name = code
    url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
        {"name": clean_name, "count": 1, "language": "en", "format": "json", "countryCode": "IN"}
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FogMode/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = data.get("results") or []
        if results:
            r = results[0]
            return float(r["latitude"]), float(r["longitude"]), code or clean_name.upper(), str(r.get("name") or clean_name)
    except Exception:
        return None
    return None


def get_station_fog_weather(raw_station: str, use_cache: bool = True) -> dict[str, Any]:
    """Fetch real-time fog, visibility, temperature & humidity for an Indian Railways station."""
    station_str = (raw_station or "CNB").strip()
    code = extract_station_code(station_str) or "CNB"
    cache_key = code.upper()

    if use_cache:
        with _CACHE_LOCK:
            cached = _WEATHER_CACHE.get(cache_key)
            if cached and time.monotonic() < cached[0]:
                return dict(cached[1])

    resolved = _resolve_station_coords(station_str)
    if not resolved:
        return {
            "found": False,
            "station_code": code,
            "station_name": station_str,
            "source": "open-meteo",
            "error": "Could not find coordinates for this station.",
        }

    lat, lon, st_code, st_name = resolved
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
        {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": "temperature_2m,relative_humidity_2m,weather_code,visibility,wind_speed_10m",
            "timezone": "Asia/Kolkata",
        }
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FogMode/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        cur = payload.get("current") or {}
        vis_m = cur.get("visibility")
        wmo_code = cur.get("weather_code")
        fog_info = classify_fog(vis_m, wmo_code)
        result = {
            "found": True,
            "station_code": st_code,
            "station_name": st_name,
            "temperature_c": cur.get("temperature_2m"),
            "humidity_pct": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "visibility_m": vis_m,
            "visibility_label": _format_visibility(vis_m),
            "weather_code": wmo_code,
            "condition": _WMO_LABELS.get(int(wmo_code) if wmo_code is not None else -1, "Current weather"),
            "observed_at": cur.get("time"),
            "source": "open-meteo",
            **fog_info,
        }
        with _CACHE_LOCK:
            _WEATHER_CACHE[cache_key] = (time.monotonic() + _CACHE_TTL_SEC, result)
        return result
    except Exception:
        return {
            "found": False,
            "station_code": st_code,
            "station_name": st_name,
            "source": "open-meteo",
            "error": "Live fog weather service is temporarily unreachable.",
        }
