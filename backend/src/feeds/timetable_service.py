"""Indian Railways station directory, train catalog, IST/UTC timetable parser, TTL cache, and backup train lookup.

Supports:
  - Station autocomplete for any Indian Railways station (75+ built-in + free-text station code support).
  - Train search by number or name.
  - irctc.dev static timetable endpoint: GET /api/v1/trains/search?from=X&to=Y&date=YYYY-MM-DD (header x-api-key).
  - Exact IST (UTC+05:30) to UTC conversion, overnight fromStationDayOffset/toStationDayOffset handling,
    and runningDays filtering.
  - 30-minute in-memory TTL cache for timetable responses and friendly rate-limit handling.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

IST = timezone(timedelta(hours=5, minutes=30))
TIMETABLE_CACHE_TTL_SEC = 30 * 60  # 30 minutes

_CACHE_LOCK = threading.Lock()
_TIMETABLE_CACHE: dict[str, tuple[float, Any]] = {}


def clear_timetable_cache() -> None:
    with _CACHE_LOCK:
        _TIMETABLE_CACHE.clear()


def _cache_get(key: str) -> Optional[Any]:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _TIMETABLE_CACHE.get(key)
        if not entry:
            return None
        expires_at, val = entry
        if now >= expires_at:
            _TIMETABLE_CACHE.pop(key, None)
            return None
        return val


def _cache_set(key: str, val: Any, ttl_sec: float = TIMETABLE_CACHE_TTL_SEC) -> None:
    with _CACHE_LOCK:
        _TIMETABLE_CACHE[key] = (time.monotonic() + ttl_sec, val)


# 75+ major Indian Railways stations (code, English name, Hindi name, state)
INDIAN_STATIONS: list[dict[str, str]] = [
    {"code": "NDLS", "name": "New Delhi", "hi": "नई दिल्ली", "state": "Delhi"},
    {"code": "DLI", "name": "Old Delhi Junction", "hi": "पुरानी दिल्ली जंक्शन", "state": "Delhi"},
    {"code": "NZM", "name": "Hazrat Nizamuddin", "hi": "हज़रत निज़ामुद्दीन", "state": "Delhi"},
    {"code": "ANVT", "name": "Anand Vihar Terminal", "hi": "आनंद विहार टर्मिनल", "state": "Delhi"},
    {"code": "CNB", "name": "Kanpur Central", "hi": "कानपुर सेंट्रल", "state": "Uttar Pradesh"},
    {"code": "LKO", "name": "Lucknow Charbagh NR", "hi": "लखनऊ चारबाग़", "state": "Uttar Pradesh"},
    {"code": "LJN", "name": "Lucknow Junction NER", "hi": "लखनऊ जंक्शन", "state": "Uttar Pradesh"},
    {"code": "PRYJ", "name": "Prayagraj Junction", "hi": "प्रयागराज जंक्शन", "state": "Uttar Pradesh"},
    {"code": "BSB", "name": "Varanasi Junction", "hi": "वाराणसी जंक्शन", "state": "Uttar Pradesh"},
    {"code": "DDU", "name": "Pt. Deen Dayal Upadhyaya Jn", "hi": "पं. दीन दयाल उपाध्याय जं.", "state": "Uttar Pradesh"},
    {"code": "GKP", "name": "Gorakhpur Junction", "hi": "गोरखपुर जंक्शन", "state": "Uttar Pradesh"},
    {"code": "GD", "name": "Gonda Junction", "hi": "गोंडा जंक्शन", "state": "Uttar Pradesh"},
    {"code": "AGC", "name": "Agra Cantt", "hi": "आगरा कैंट", "state": "Uttar Pradesh"},
    {"code": "AF", "name": "Agra Fort", "hi": "आगरा फोर्ट", "state": "Uttar Pradesh"},
    {"code": "TDL", "name": "Tundla Junction", "hi": "टूंडला जंक्शन", "state": "Uttar Pradesh"},
    {"code": "ETW", "name": "Etawah Junction", "hi": "इटावा जंक्शन", "state": "Uttar Pradesh"},
    {"code": "ALJN", "name": "Aligarh Junction", "hi": "अलीगढ़ जंक्शन", "state": "Uttar Pradesh"},
    {"code": "GZB", "name": "Ghaziabad Junction", "hi": "ग़ाज़ियाबाद जंक्शन", "state": "Uttar Pradesh"},
    {"code": "MB", "name": "Moradabad Junction", "hi": "मुरादाबाद जंक्शन", "state": "Uttar Pradesh"},
    {"code": "BE", "name": "Bareilly Junction", "hi": "बरेली जंक्शन", "state": "Uttar Pradesh"},
    {"code": "VGLJ", "name": "Virangana Lakshmibai Jhansi", "hi": "वीरांगना लक्ष्मीबाई झांसी", "state": "Uttar Pradesh"},
    {"code": "MTJ", "name": "Mathura Junction", "hi": "मथुरा जंक्शन", "state": "Uttar Pradesh"},
    {"code": "AYC", "name": "Ayodhya Cantt", "hi": "अयोध्या कैंट", "state": "Uttar Pradesh"},
    {"code": "AY", "name": "Ayodhya Dham Junction", "hi": "अयोध्या धाम जंक्शन", "state": "Uttar Pradesh"},
    {"code": "BST", "name": "Basti", "hi": "बस्ती", "state": "Uttar Pradesh"},
    {"code": "BBK", "name": "Barabanki Junction", "hi": "बाराबंकी जंक्शन", "state": "Uttar Pradesh"},
    {"code": "PNBE", "name": "Patna Junction", "hi": "पटना जंक्शन", "state": "Bihar"},
    {"code": "RJPB", "name": "Rajendra Nagar Terminal", "hi": "राजेंद्र नगर टर्मिनल", "state": "Bihar"},
    {"code": "GAYA", "name": "Gaya Junction", "hi": "गया जंक्शन", "state": "Bihar"},
    {"code": "MFP", "name": "Muzaffarpur Junction", "hi": "मुजफ्फरपुर जंक्शन", "state": "Bihar"},
    {"code": "BJU", "name": "Barauni Junction", "hi": "बरौनी जंक्शन", "state": "Bihar"},
    {"code": "CPR", "name": "Chhapra Junction", "hi": "छपरा जंक्शन", "state": "Bihar"},
    {"code": "HWH", "name": "Howrah Junction", "hi": "हावड़ा जंक्शन", "state": "West Bengal"},
    {"code": "SDAH", "name": "Sealdah", "hi": "सियालदह", "state": "West Bengal"},
    {"code": "KOAA", "name": "Kolkata Terminal", "hi": "कोलकाता", "state": "West Bengal"},
    {"code": "NJP", "name": "New Jalpaiguri", "hi": "न्यू जलपाईगुड़ी", "state": "West Bengal"},
    {"code": "ASN", "name": "Asansol Junction", "hi": "आसनसोल जंक्शन", "state": "West Bengal"},
    {"code": "DHN", "name": "Dhanbad Junction", "hi": "धनबाद जंक्शन", "state": "Jharkhand"},
    {"code": "TATA", "name": "Tatanagar Junction", "hi": "टाटानगर जंक्शन", "state": "Jharkhand"},
    {"code": "RNC", "name": "Ranchi Junction", "hi": "रांची जंक्शन", "state": "Jharkhand"},
    {"code": "GHY", "name": "Guwahati", "hi": "गुवाहाटी", "state": "Assam"},
    {"code": "CSMT", "name": "Chhatrapati Shivaji Maharaj Terminus", "hi": "सीएसएमटी मुंबई", "state": "Maharashtra"},
    {"code": "MMCT", "name": "Mumbai Central", "hi": "मुंबई सेंट्रल", "state": "Maharashtra"},
    {"code": "LTT", "name": "Lokmanya Tilak Terminus", "hi": "लोकमान्य तिलक टर्मिनल", "state": "Maharashtra"},
    {"code": "BDTS", "name": "Bandra Terminus", "hi": "बांद्रा टर्मिनस", "state": "Maharashtra"},
    {"code": "PUNE", "name": "Pune Junction", "hi": "पुणे जंक्शन", "state": "Maharashtra"},
    {"code": "NGP", "name": "Nagpur Junction", "hi": "नागपुर जंक्शन", "state": "Maharashtra"},
    {"code": "BSL", "name": "Bhusaval Junction", "hi": "भुसावल जंक्शन", "state": "Maharashtra"},
    {"code": "ADI", "name": "Ahmedabad Junction", "hi": "अहमदाबाद जंक्शन", "state": "Gujarat"},
    {"code": "BRC", "name": "Vadodara Junction", "hi": "वडोदरा जंक्शन", "state": "Gujarat"},
    {"code": "ST", "name": "Surat", "hi": "सूरत", "state": "Gujarat"},
    {"code": "JP", "name": "Jaipur Junction", "hi": "जयपुर जंक्शन", "state": "Rajasthan"},
    {"code": "KOTA", "name": "Kota Junction", "hi": "कोटा जंक्शन", "state": "Rajasthan"},
    {"code": "JU", "name": "Jodhpur Junction", "hi": "जोधपुर जंक्शन", "state": "Rajasthan"},
    {"code": "AII", "name": "Ajmer Junction", "hi": "अजमेर जंक्शन", "state": "Rajasthan"},
    {"code": "BPL", "name": "Bhopal Junction", "hi": "भोपाल जंक्शन", "state": "Madhya Pradesh"},
    {"code": "RKMP", "name": "Rani Kamalapati", "hi": "रानी कमलापति", "state": "Madhya Pradesh"},
    {"code": "ET", "name": "Itarsi Junction", "hi": "इटारसी जंक्शन", "state": "Madhya Pradesh"},
    {"code": "JBP", "name": "Jabalpur Junction", "hi": "जबलपुर जंक्शन", "state": "Madhya Pradesh"},
    {"code": "GWL", "name": "Gwalior Junction", "hi": "ग्वालियर जंक्शन", "state": "Madhya Pradesh"},
    {"code": "INDB", "name": "Indore Junction", "hi": "इंदौर जंक्शन", "state": "Madhya Pradesh"},
    {"code": "UMB", "name": "Ambala Cantt Junction", "hi": "अंबाला कैंट", "state": "Haryana"},
    {"code": "CDG", "name": "Chandigarh", "hi": "चंडीगढ़", "state": "Chandigarh"},
    {"code": "ASR", "name": "Amritsar Junction", "hi": "अमृतसर जंक्शन", "state": "Punjab"},
    {"code": "LDH", "name": "Ludhiana Junction", "hi": "लुधियाना जंक्शन", "state": "Punjab"},
    {"code": "JAT", "name": "Jammu Tawi", "hi": "जम्मू तवी", "state": "Jammu & Kashmir"},
    {"code": "DDN", "name": "Dehradun", "hi": "देहरादून", "state": "Uttarakhand"},
    {"code": "HW", "name": "Haridwar Junction", "hi": "हरिद्वार जंक्शन", "state": "Uttarakhand"},
    {"code": "MAS", "name": "MGR Chennai Central", "hi": "चेन्नई सेंट्रल", "state": "Tamil Nadu"},
    {"code": "SBC", "name": "KSR Bengaluru City", "hi": "बेंगलुरु सिटी", "state": "Karnataka"},
    {"code": "YPR", "name": "Yesvantpur Junction", "hi": "यशवंतपुर जंक्शन", "state": "Karnataka"},
    {"code": "SC", "name": "Secunderabad Junction", "hi": "सिकंदराबाद जंक्शन", "state": "Telangana"},
    {"code": "HYB", "name": "Hyderabad Deccan", "hi": "हैदराबाद डेक्कन", "state": "Telangana"},
    {"code": "BZA", "name": "Vijayawada Junction", "hi": "विजयवाड़ा जंक्शन", "state": "Andhra Pradesh"},
    {"code": "VSKP", "name": "Visakhapatnam Junction", "hi": "विशाखापत्तनम", "state": "Andhra Pradesh"},
    {"code": "BBS", "name": "Bhubaneswar", "hi": "भुवनेश्वर", "state": "Odisha"},
    {"code": "ERS", "name": "Ernakulam Junction", "hi": "एर्नाकुलम जंक्शन", "state": "Kerala"},
    {"code": "TVC", "name": "Thiruvananthapuram Central", "hi": "तिरुवनंतपुरम", "state": "Kerala"},
]

# Built-in reference catalog of popular Indian Railways trains (for autocomplete & offline fallback)
POPULAR_TRAINS: list[dict[str, Any]] = [
    {"trainNo": "12004", "trainName": "Lucknow Swarna Shatabdi Express", "from": "NDLS", "to": "LKO", "departure": "06:10", "arrival": "12:55", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12003", "trainName": "New Delhi Swarna Shatabdi Express", "from": "LKO", "to": "NDLS", "departure": "15:30", "arrival": "22:25", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12302", "trainName": "Howrah Rajdhani Express", "from": "NDLS", "to": "HWH", "departure": "16:50", "arrival": "09:55", "runningDays": [True, True, True, True, False, True, True], "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12301", "trainName": "New Delhi Rajdhani Express", "from": "HWH", "to": "NDLS", "departure": "16:50", "arrival": "10:05", "runningDays": [True, True, True, True, True, True, False], "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12556", "trainName": "Gorakhdham Superfast Express", "from": "NDLS", "to": "GKP", "departure": "21:25", "arrival": "09:45", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12555", "trainName": "Gorakhdham Superfast Express", "from": "GKP", "to": "NDLS", "departure": "16:35", "arrival": "05:15", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12566", "trainName": "Bihar Sampark Kranti Express", "from": "NDLS", "to": "DBG", "departure": "13:00", "arrival": "09:30", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12554", "trainName": "Vaishali Superfast Express", "from": "NDLS", "to": "SHC", "departure": "20:40", "arrival": "20:20", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12418", "trainName": "Prayagraj Express", "from": "NDLS", "to": "PRYJ", "departure": "22:10", "arrival": "07:00", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12417", "trainName": "Prayagraj Express", "from": "PRYJ", "to": "NDLS", "departure": "22:10", "arrival": "07:00", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "22436", "trainName": "Varanasi Vande Bharat Express", "from": "NDLS", "to": "BSB", "departure": "06:00", "arrival": "14:00", "runningDays": [True, True, True, False, True, True, True], "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "22435", "trainName": "New Delhi Vande Bharat Express", "from": "BSB", "to": "NDLS", "departure": "15:00", "arrival": "23:00", "runningDays": [True, True, True, False, True, True, True], "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12180", "trainName": "Agra Fort - Lucknow Intercity", "from": "AF", "to": "LJN", "departure": "06:35", "arrival": "12:25", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12380", "trainName": "Jallianwala Bagh Express", "from": "CNB", "to": "LKO", "departure": "19:35", "arrival": "21:10", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "11109", "trainName": "Jhansi - Lucknow Intercity", "from": "VGLJ", "to": "LKO", "departure": "06:15", "arrival": "11:45", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12103", "trainName": "Pune - Lucknow Express", "from": "PUNE", "to": "LJN", "departure": "10:45", "arrival": "13:50", "runningDays": [False, True, False, False, False, False, False], "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "14123", "trainName": "Pratapgarh Intercity Express", "from": "CNB", "to": "LKO", "departure": "17:30", "arrival": "19:05", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12560", "trainName": "Shiv Ganga Express", "from": "NDLS", "to": "BSB", "departure": "20:05", "arrival": "06:10", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12420", "trainName": "Gomti Express", "from": "NDLS", "to": "LKO", "departure": "12:20", "arrival": "21:30", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12226", "trainName": "Kaifiyat Superfast Express", "from": "DLI", "to": "AMH", "departure": "20:25", "arrival": "11:00", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "15708", "trainName": "Amrapali Express", "from": "ASR", "to": "KIR", "departure": "07:10", "arrival": "21:40", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12562", "trainName": "Swatantrata Senani Express", "from": "NDLS", "to": "JYG", "departure": "21:15", "arrival": "18:30", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12310", "trainName": "Tejas Rajdhani Express", "from": "NDLS", "to": "RJPB", "departure": "17:10", "arrival": "04:40", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12394", "trainName": "Sampoorna Kranti Express", "from": "NDLS", "to": "RJPB", "departure": "17:30", "arrival": "06:35", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12952", "trainName": "Mumbai Tejas Rajdhani", "from": "NDLS", "to": "MMCT", "departure": "16:55", "arrival": "08:35", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12002", "trainName": "Bhopal Shatabdi Express", "from": "NDLS", "to": "RKMP", "departure": "06:00", "arrival": "14:25", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "12622", "trainName": "Tamil Nadu Express", "from": "NDLS", "to": "MAS", "departure": "21:05", "arrival": "06:35", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 2},
    {"trainNo": "12724", "trainName": "Telangana Express", "from": "NDLS", "to": "HYB", "departure": "16:00", "arrival": "17:10", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "15010", "trainName": "Mailani - Gorakhpur Express", "from": "LKO", "to": "GKP", "departure": "22:25", "arrival": "06:50", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12532", "trainName": "Lucknow - Gorakhpur Intercity", "from": "LJN", "to": "GKP", "departure": "16:05", "arrival": "21:45", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 0},
    {"trainNo": "15204", "trainName": "Lucknow - Barauni Express", "from": "LJN", "to": "BJU", "departure": "15:15", "arrival": "07:55", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12558", "trainName": "Sapt Kranti Superfast Express", "from": "ANVT", "to": "MFP", "departure": "14:35", "arrival": "11:05", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "14208", "trainName": "Padmavat Express", "from": "DLI", "to": "PBH", "departure": "19:50", "arrival": "08:20", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12230", "trainName": "Lucknow Mail", "from": "NDLS", "to": "LKO", "departure": "22:00", "arrival": "06:55", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
    {"trainNo": "12430", "trainName": "New Delhi - Lucknow AC SF", "from": "NDLS", "to": "LKO", "departure": "23:25", "arrival": "07:25", "runningDays": [True]*7, "fromStationDayOffset": 0, "toStationDayOffset": 1},
]

_DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def extract_station_code(raw: str) -> str:
    """Extract clean uppercase station code from inputs like 'Kanpur Central (CNB)', 'Kanpur Central', or 'cnb'."""
    s = (raw or "").strip()
    if not s:
        return ""
    if "(" in s and ")" in s:
        inside = s.split("(")[-1].split(")")[0].strip()
        if 2 <= len(inside) <= 6:
            return inside.upper()
    upper = s.upper()
    # Direct exact code match in known stations
    for st in INDIAN_STATIONS:
        if st["code"].upper() == upper:
            return st["code"].upper()
    # Resolve full/partial station name (e.g. 'Kanpur Central' -> 'CNB', 'Prayagraj Junction' -> 'PRYJ')
    low = s.lower()
    for st in INDIAN_STATIONS:
        name_l = st["name"].lower()
        if low == name_l or low == st.get("hi", "").lower():
            return st["code"].upper()
    if len(s.split()) > 1:
        for st in INDIAN_STATIONS:
            if low in st["name"].lower() or st["name"].lower() in low:
                return st["code"].upper()
    return s.split()[0].upper()


def _stop_code(stop: dict[str, Any]) -> str:
    """Read station code from heterogeneous railway API stop dicts."""
    for key in ("code", "stationCode", "station_code", "stnCode", "station"):
        val = stop.get(key)
        if val and isinstance(val, str):
            return extract_station_code(val)
    return ""


def _stop_time(stop: dict[str, Any], kind: str) -> str:
    """Read 'arrival' or 'departure' HH:MM string from heterogeneous railway API stop dicts."""
    keys = ("arrival", "arrivalTime", "arr", "scheduledArrival") if kind == "arrival" else ("departure", "departureTime", "dep", "scheduledDeparture")
    for key in keys:
        val = stop.get(key)
        if val:
            text = str(val).strip()
            if ":" in text:
                return text[:5]
    return ""


def search_stations(query: str = "", limit: int = 12) -> list[dict[str, str]]:
    """Autocomplete Indian Railways stations by code, English name, or Hindi name."""
    q = (query or "").strip().lower()
    if not q:
        return INDIAN_STATIONS[:limit]

    exact_code: list[dict[str, str]] = []
    starts_with: list[dict[str, str]] = []
    contains: list[dict[str, str]] = []

    for st in INDIAN_STATIONS:
        code_l = st["code"].lower()
        name_l = st["name"].lower()
        hi_l = st.get("hi", "").lower()
        if code_l == q:
            exact_code.append(st)
        elif code_l.startswith(q) or name_l.startswith(q):
            starts_with.append(st)
        elif q in code_l or q in name_l or q in hi_l or q in st.get("state", "").lower():
            contains.append(st)

    results = (exact_code + starts_with + contains)[:limit]

    # Enrich with full 8,600+ stations from irctc.dev when configured (skip pure non-ASCII queries like Hindi)
    if q and q.isascii() and len(q) >= 2 and os.getenv("IRCTC_API_KEY", "").strip():
        api_matches = _fetch_irctc_stations(q)
        seen_codes = {r["code"].upper() for r in results}
        for st in api_matches:
            code_u = str(st.get("code") or "").upper()
            if code_u and code_u not in seen_codes:
                results.append(
                    {
                        "code": code_u,
                        "name": str(st.get("name") or code_u),
                        "state": str(st.get("state") or ""),
                    }
                )
                seen_codes.add(code_u)
            if len(results) >= limit:
                break

    return results[:limit]


def train_runs_on_date(running_days: Any, travel_date_str: str) -> bool:
    """Check if a train's runningDays schedule includes the given YYYY-MM-DD date.

    Handles:
      - list[bool] of length 7 (Monday=0 .. Sunday=6)
      - list[str] e.g. ["MON", "TUE"] or ["Y", "N", ...]
      - dict[str, bool] e.g. {"Mon": True, "Tue": False, ...}
      - str e.g. "1111111" or "YYYYYNN" or "MTWTFSS"
      - None / empty -> True (assume daily when unspecified)
    """
    if running_days is None:
        return True
    try:
        d = date.fromisoformat(travel_date_str[:10])
    except ValueError:
        return True
    wd = d.weekday()  # 0=Mon .. 6=Sun
    day_abbr = _DAY_NAMES[wd]

    if isinstance(running_days, list):
        if len(running_days) == 7 and all(isinstance(x, bool) for x in running_days):
            return bool(running_days[wd])
        if len(running_days) == 7 and all(isinstance(x, (int, str)) for x in running_days):
            val = str(running_days[wd]).strip().upper()
            if val in ("1", "Y", "YES", "TRUE", "M", "T", "W", "F", "S"):
                return True
            if val in ("0", "N", "NO", "FALSE", "-"):
                return False
        norm = {str(x).strip().lower()[:3] for x in running_days}
        if any(k in _DAY_NAMES for k in norm):
            return day_abbr in norm
        return True

    if isinstance(running_days, dict):
        for k, v in running_days.items():
            if str(k).strip().lower()[:3] == day_abbr:
                if isinstance(v, bool):
                    return v
                return str(v).strip().upper() in ("1", "Y", "YES", "TRUE")
        return True

    if isinstance(running_days, str):
        s = running_days.strip().upper()
        if len(s) == 7:
            ch = s[wd]
            return ch not in ("0", "N", "-", " ", ".")
        if day_abbr in s.lower():
            return True
    return True


def ist_hhmm_to_utc(travel_date_str: str, hhmm: str, day_offset: int = 0) -> datetime:
    """Convert an IST 'HH:MM' time on travel_date (+ day_offset) to a timezone-aware UTC datetime."""
    d = date.fromisoformat(travel_date_str[:10])
    parts = hhmm.strip().split(":")
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    ist_dt = datetime(d.year, d.month, d.day, hour, minute, tzinfo=IST) + timedelta(days=int(day_offset))
    return ist_dt.astimezone(timezone.utc)


def utc_to_ist_hhmm(dt: datetime) -> str:
    """Format a UTC datetime as 'HH:MM IST'."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%H:%M")


def parse_irctc_search_payload(
    payload: Any,
    travel_date_str: str,
    from_code: str = "",
    to_code: str = "",
) -> list[dict[str, Any]]:
    """Parse irctc.dev GET /api/v1/trains/search JSON into normalized timetable entries.

    Handles overnight offsets (fromStationDayOffset / toStationDayOffset) and runningDays filtering.
    """
    raw_list: list[dict[str, Any]] = []
    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            raw_list = data
        elif isinstance(data, dict):
            for key in ("trains", "trainList", "results", "items"):
                if isinstance(data.get(key), list):
                    raw_list = data[key]
                    break
        else:
            for key in ("trains", "trainList", "results", "items"):
                if isinstance(payload.get(key), list):
                    raw_list = payload[key]
                    break

    results: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        train_no = str(item.get("trainNo") or item.get("train_no") or item.get("trainNumber") or "").strip()
        if not train_no:
            continue
        running_days = item.get("runningDays") or item.get("running_days") or item.get("runDays")
        if not train_runs_on_date(running_days, travel_date_str):
            continue

        dep_str = str(item.get("departure") or item.get("departureTime") or item.get("from_std") or "").strip()
        arr_str = str(item.get("arrival") or item.get("arrivalTime") or item.get("to_sta") or "").strip()
        from_offset = int(item.get("fromStationDayOffset") or item.get("from_day_offset") or 0)
        to_offset = int(item.get("toStationDayOffset") or item.get("to_day_offset") or 0)

        # If arrival clock time is earlier than departure clock time and offsets are equal, it's overnight (+1 day)
        if dep_str and arr_str and ":" in dep_str and ":" in arr_str:
            dep_utc = ist_hhmm_to_utc(travel_date_str, dep_str, day_offset=from_offset)
            if to_offset == from_offset:
                dh, dm = [int(x) for x in dep_str.split(":")[:2]]
                ah, am = [int(x) for x in arr_str.split(":")[:2]]
                if (ah * 60 + am) < (dh * 60 + dm):
                    to_offset = from_offset + 1
            arr_utc = ist_hhmm_to_utc(travel_date_str, arr_str, day_offset=to_offset)
        else:
            dep_utc = None
            arr_utc = None

        results.append(
            {
                "train_no": train_no,
                "train_name": str(item.get("trainName") or item.get("train_name") or f"Train {train_no}").strip(),
                "from_station": str(item.get("from") or item.get("fromStation") or from_code).upper(),
                "to_station": str(item.get("to") or item.get("toStation") or to_code).upper(),
                "departure_ist": dep_str,
                "arrival_ist": arr_str,
                "departure_utc": dep_utc.isoformat() if dep_utc else None,
                "arrival_utc": arr_utc.isoformat() if arr_utc else None,
                "from_day_offset": from_offset,
                "to_day_offset": to_offset,
                "running_days": running_days,
                "is_live": bool(item.get("isLive", False)),
                "source": "irctc.dev_timetable",
            }
        )
    return results


def fetch_irctc_trains_between(
    from_station: str,
    to_station: str,
    travel_date_str: str,
) -> dict[str, Any]:
    """Call irctc.dev /api/v1/trains/search with 30-min TTL cache and friendly rate-limit errors."""
    f_code = extract_station_code(from_station)
    t_code = extract_station_code(to_station)
    if not f_code or not t_code:
        return {"trains": [], "source": "none", "is_live": False, "error": None}

    cache_key = f"search:{f_code}:{t_code}:{travel_date_str}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    irctc_key = os.getenv("IRCTC_API_KEY", "").strip()
    if not irctc_key:
        return {
            "trains": [],
            "source": "offline_catalog",
            "is_live": False,
            "error": None,
            "note": "No IRCTC_API_KEY configured; using built-in reference catalog.",
        }

    base_url = os.getenv("IRCTC_API_BASE", "https://api.irctc.dev").rstrip("/")
    qs = urllib.parse.urlencode({"from": f_code, "to": t_code, "date": travel_date_str})
    url = f"{base_url}/api/v1/trains/search?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "x-api-key": irctc_key,
            "User-Agent": "FogMode/3.0",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            trains = parse_irctc_search_payload(payload, travel_date_str, from_code=f_code, to_code=t_code)
            result = {
                "trains": trains,
                "source": "irctc.dev_timetable",
                "is_live": False,
                "error": None,
                "note": "Official timetable timings (static schedule; no live delay or platform).",
            }
            _cache_set(cache_key, result)
            return result
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            return {
                "trains": [],
                "source": "rate_limited",
                "is_live": False,
                "error": "Railway timetable service is temporarily busy (rate limit). Please wait a minute or enter timings manually.",
            }
        return {
            "trains": [],
            "source": "api_error",
            "is_live": False,
            "error": f"Could not reach timetable API (HTTP {exc.code}). You can enter timings manually.",
        }
    except Exception:
        return {
            "trains": [],
            "source": "api_error",
            "is_live": False,
            "error": "Timetable API is currently unreachable. You can enter timings manually.",
        }


def lookup_trains(query: str = "", limit: int = 10) -> list[dict[str, Any]]:
    """Autocomplete trains by number or name from the built-in catalog."""
    q = (query or "").strip().lower()
    if not q:
        return POPULAR_TRAINS[:limit]

    exact: list[dict[str, Any]] = []
    starts: list[dict[str, Any]] = []
    contains: list[dict[str, Any]] = []

    for tr in POPULAR_TRAINS:
        no = tr["trainNo"].lower()
        name = tr["trainName"].lower()
        if no == q:
            exact.append(tr)
        elif no.startswith(q) or name.startswith(q):
            starts.append(tr)
        elif q in no or q in name:
            contains.append(tr)

    results = (exact + starts + contains)[:limit]

    # If user typed a 4-5 digit train number not in the small built-in list, query irctc.dev (11,000+ trains)
    clean_q = "".join(ch for ch in q if ch.isdigit())
    if clean_q and len(clean_q) >= 4 and clean_q == q and os.getenv("IRCTC_API_KEY", "").strip():
        if not any(r.get("trainNo") == clean_q for r in results):
            extra = _fetch_irctc_train_summary(clean_q)
            if extra:
                results.insert(0, extra)

    return results[:limit]


def fetch_irctc_train_detail(train_no: str, timeout_sec: float = 10.0, use_cache: bool = True) -> Optional[dict[str, Any]]:
    """Fetch full train route & exact intermediate stop timings from irctc.dev GET /api/v1/trains/{trainNo}.

    Caches valid responses for 10 minutes and retries once on transient timeout/5xx/429.
    """
    api_key = os.getenv("IRCTC_API_KEY", "").strip()
    if not api_key:
        return None
    clean_no = "".join(ch for ch in str(train_no) if ch.isdigit()) or str(train_no).strip()
    if not clean_no:
        return None
    cache_key = f"trdetail:{clean_no}"
    if use_cache:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
    base_url = os.getenv("IRCTC_API_BASE", "https://api.irctc.dev").rstrip("/")
    url = f"{base_url}/api/v1/trains/{urllib.parse.quote(clean_no)}"
    req = urllib.request.Request(
        url,
        headers={
            "x-api-key": api_key,
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "FogMode/1.0",
        },
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict) and data.get("stations"):
                if use_cache:
                    _cache_set(cache_key, data, 600.0)
                return data
            return None
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code != 429:
                return None
            if attempt == 1:
                return None
        except Exception:
            if attempt == 1:
                return None
    return None


def _hhmm_to_mins(hhmm: Any) -> Optional[int]:
    if not hhmm:
        return None
    s = str(hhmm).strip()
    if ":" not in s:
        return None
    try:
        parts = s.split(":")
        return int(parts[0]) * 60 + int(parts[1][:2])
    except (ValueError, IndexError):
        return None


def _compute_stops_with_day_offsets(stops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate each stop with exact origin-relative arr_day_offset and dep_day_offset.

    Handles APIs (like irctc.dev) where stop['day'] is omitted/null by tracking midnight rollovers
    sequentially from origin (seq 1).
    """
    annotated: list[dict[str, Any]] = []
    cur_day = 0
    prev_mins: Optional[int] = None
    for s in stops:
        raw_day = s.get("day")
        explicit_day: Optional[int] = None
        if raw_day not in (None, "", 0, "0"):
            try:
                d_int = int(raw_day)
                if d_int >= 1:
                    explicit_day = d_int - 1
            except (TypeError, ValueError):
                explicit_day = None

        arr_str = _stop_time(s, "arrival")
        dep_str = _stop_time(s, "departure")
        arr_mins = _hhmm_to_mins(arr_str)
        dep_mins = _hhmm_to_mins(dep_str)

        if explicit_day is not None:
            cur_day = explicit_day
            arr_day = cur_day
            dep_day = cur_day
            if arr_mins is not None and dep_mins is not None and dep_mins < arr_mins - 120:
                cur_day += 1
                dep_day = cur_day
            prev_mins = dep_mins if dep_mins is not None else arr_mins
        else:
            if arr_mins is not None:
                if prev_mins is not None and arr_mins < prev_mins - 120:
                    cur_day += 1
                arr_day = cur_day
                prev_mins = arr_mins
            else:
                arr_day = cur_day

            if dep_mins is not None:
                if prev_mins is not None and dep_mins < prev_mins - 120:
                    cur_day += 1
                dep_day = cur_day
                prev_mins = dep_mins
            else:
                dep_day = arr_day

        annotated.append(
            {
                **s,
                "_arr_day_offset": arr_day,
                "_dep_day_offset": dep_day,
            }
        )
    return annotated


def _shift_date_str(date_str: str, delta_days: int) -> str:
    try:
        d = date.fromisoformat(date_str[:10])
        return (d + timedelta(days=int(delta_days))).isoformat()
    except ValueError:
        return date_str


def get_train_schedule(
    train_no: str,
    travel_date_str: str,
    from_station: Optional[str] = None,
    to_station: Optional[str] = None,
) -> dict[str, Any]:
    """Return scheduled IST & UTC timings for a train on travel_date.

    Validates running_days at the user's actual station (from_station if boarding there, or
    to_station if arriving at an interchange) by subtracting that stop's origin day_offset from
    travel_date. Also filters strictly by exact station code when provided.
    """
    clean_no = "".join(ch for ch in str(train_no) if ch.isdigit()) or str(train_no).strip()
    if not travel_date_str:
        travel_date_str = datetime.now(IST).strftime("%Y-%m-%d")

    from_code = extract_station_code(from_station or "") if from_station else ""
    to_code = extract_station_code(to_station or "") if to_station else ""

    # 1. Try irctc.dev /api/v1/trains/{trainNo} for exact intermediate station timings & full stops list
    if os.getenv("IRCTC_API_KEY", "").strip():
        detail = fetch_irctc_train_detail(clean_no)
        if detail:
            stops = _compute_stops_with_day_offsets(detail.get("stations") or [])
            from_stop = next((s for s in stops if _stop_code(s) == from_code), None) if from_code else None
            to_stop = next((s for s in stops if _stop_code(s) == to_code), None) if to_code else None
            first_stop = stops[0] if stops else {}
            last_stop = stops[-1] if stops else {}

            dep_src = from_stop or first_stop
            arr_src = to_stop or last_stop
            dep_ist = _stop_time(dep_src, "departure") or _stop_time(dep_src, "arrival") or "00:00"
            arr_ist = _stop_time(arr_src, "arrival") or _stop_time(arr_src, "departure") or "00:00"

            dep_origin_offset = int(dep_src.get("_dep_day_offset", 0))
            arr_origin_offset = int(arr_src.get("_arr_day_offset", 0))

            # Determine which station's date the user provided:
            #   - If from_stop matched (e.g. Train 2 boarding at CNB), travel_date is boarding date at from_stop.
            #   - Else if to_stop matched (e.g. Train 1 arriving at interchange CNB), travel_date is arrival date at to_stop.
            #   - Otherwise, travel_date is origin departure date.
            if from_stop is not None:
                ref_origin_offset = dep_origin_offset
                dep_offset = 0
                arr_offset = max(0, arr_origin_offset - dep_origin_offset)
            elif to_stop is not None:
                ref_origin_offset = arr_origin_offset
                dep_offset = dep_origin_offset - arr_origin_offset
                arr_offset = 0
            else:
                ref_origin_offset = 0
                dep_offset = dep_origin_offset
                arr_offset = arr_origin_offset

            if from_stop is not None and arr_offset == dep_offset and arr_ist < dep_ist:
                arr_offset += 1

            origin_departure_date = _shift_date_str(travel_date_str, -ref_origin_offset)
            runs = train_runs_on_date(detail.get("runningDays"), origin_departure_date)
            runs_at_origin = train_runs_on_date(detail.get("runningDays"), travel_date_str)

            return {
                "found": True,
                "runs_on_date": runs,
                "runs_at_origin_on_date": runs_at_origin,
                "origin_departure_date": origin_departure_date,
                "station_day_offset_from_origin": ref_origin_offset,
                "train": {
                    "train_no": str(detail.get("trainNo") or clean_no),
                    "train_name": str(detail.get("trainName") or f"Train {clean_no}"),
                    "from_station": _stop_code(dep_src) or str(detail.get("originCode") or ""),
                    "to_station": _stop_code(arr_src) or str(detail.get("destinationCode") or ""),
                    "origin_station": str(detail.get("originCode") or _stop_code(first_stop)),
                    "destination_station": str(detail.get("destinationCode") or _stop_code(last_stop)),
                    "departure_ist": dep_ist,
                    "arrival_ist": arr_ist,
                    "departure_utc": ist_hhmm_to_utc(travel_date_str, dep_ist, dep_offset).isoformat(),
                    "arrival_utc": ist_hhmm_to_utc(travel_date_str, arr_ist, arr_offset).isoformat(),
                    "from_day_offset": dep_offset,
                    "to_day_offset": arr_offset,
                    "from_origin_day_offset": dep_origin_offset,
                    "to_origin_day_offset": arr_origin_offset,
                    "from_station_matched": (from_stop is not None) if from_code else True,
                    "to_station_matched": (to_stop is not None) if to_code else True,
                    "running_days": detail.get("runningDays"),
                    "total_distance_km": detail.get("totalDistance"),
                    "stops": [
                        {
                            "seq": s.get("seq"),
                            "code": _stop_code(s),
                            "name": s.get("name") or s.get("stationName") or "",
                            "arrival": _stop_time(s, "arrival"),
                            "departure": _stop_time(s, "departure"),
                            "day_offset": s.get("_arr_day_offset", 0),
                            "dep_day_offset": s.get("_dep_day_offset", 0),
                        }
                        for s in stops
                    ],
                    "is_live": False,
                    "source": "irctc.dev_timetable",
                },
                "source": "irctc.dev_timetable",
                "is_live": False,
            }

        # 1b. Fallback to /trains/search if both stations are known
        if from_station and to_station:
            api_res = fetch_irctc_trains_between(from_station, to_station, travel_date_str)
            for tr in api_res.get("trains", []):
                if tr["train_no"] == clean_no:
                    return {"found": True, "train": tr, "source": "irctc.dev_timetable", "is_live": False}

    # 2. Check built-in catalog
    for tr in POPULAR_TRAINS:
        if tr["trainNo"] == clean_no:
            from_matched = (not from_code) or (tr["from"].upper() == from_code)
            to_matched = (not to_code) or (tr["to"].upper() == to_code)
            ref_origin_offset = 0
            dep_offset = tr["fromStationDayOffset"]
            arr_offset = tr["toStationDayOffset"]
            if from_code and tr["from"].upper() == from_code:
                ref_origin_offset = tr["fromStationDayOffset"]
                dep_offset = 0
                arr_offset = max(0, tr["toStationDayOffset"] - tr["fromStationDayOffset"])
            elif to_code and tr["to"].upper() == to_code:
                ref_origin_offset = tr["toStationDayOffset"]
                dep_offset = tr["fromStationDayOffset"] - tr["toStationDayOffset"]
                arr_offset = 0
            origin_departure_date = _shift_date_str(travel_date_str, -ref_origin_offset)
            runs = train_runs_on_date(tr["runningDays"], origin_departure_date)
            runs_at_origin = train_runs_on_date(tr["runningDays"], travel_date_str)
            dep_utc = ist_hhmm_to_utc(travel_date_str, tr["departure"], dep_offset)
            arr_utc = ist_hhmm_to_utc(travel_date_str, tr["arrival"], arr_offset)
            return {
                "found": True,
                "runs_on_date": runs,
                "runs_at_origin_on_date": runs_at_origin,
                "origin_departure_date": origin_departure_date,
                "station_day_offset_from_origin": ref_origin_offset,
                "train": {
                    "train_no": tr["trainNo"],
                    "train_name": tr["trainName"],
                    "from_station": tr["from"],
                    "to_station": tr["to"],
                    "departure_ist": tr["departure"],
                    "arrival_ist": tr["arrival"],
                    "departure_utc": dep_utc.isoformat(),
                    "arrival_utc": arr_utc.isoformat(),
                    "from_day_offset": dep_offset,
                    "to_day_offset": arr_offset,
                    "from_station_matched": from_matched,
                    "to_station_matched": to_matched,
                    "is_live": False,
                    "source": "reference_catalog",
                },
                "source": "reference_catalog",
                "is_live": False,
            }

    return {
        "found": False,
        "train": None,
        "source": "not_found",
        "is_live": False,
        "message": "Timetable not found for this train. Please enter your scheduled time in IST.",
    }


def find_backup_trains(
    from_station: str,
    to_station: str,
    travel_date_str: str,
    after_utc: datetime,
    exclude_train_no: Optional[str] = None,
    limit: int = 3,
) -> dict[str, Any]:
    """Find viable backup trains after after_utc using real timetable API first, then catalog fallback."""
    if after_utc.tzinfo is None:
        after_utc = after_utc.replace(tzinfo=timezone.utc)

    f_code = extract_station_code(from_station)
    t_code = extract_station_code(to_station)

    # 1. Try real irctc.dev timetable API
    api_res = fetch_irctc_trains_between(f_code, t_code, travel_date_str)
    candidates = list(api_res.get("trains", []))
    source = api_res.get("source", "offline_catalog")

    # 2. If API returned nothing (e.g. no key), check built-in catalog matching route
    try:
        base_d = date.fromisoformat(str(travel_date_str)[:10])
    except ValueError:
        base_d = after_utc.astimezone(IST).date()
        travel_date_str = base_d.isoformat()
    dates_to_check = [travel_date_str]
    next_d_str = (base_d + timedelta(days=1)).isoformat()
    if after_utc.astimezone(IST).hour >= 16:
        dates_to_check.append(next_d_str)

    if not candidates:
        for d_str in dates_to_check:
            for tr in POPULAR_TRAINS:
                if tr["from"].upper() == f_code and tr["to"].upper() == t_code:
                    if not train_runs_on_date(tr["runningDays"], d_str):
                        continue
                    dep_utc = ist_hhmm_to_utc(d_str, tr["departure"], tr["fromStationDayOffset"])
                    arr_utc = ist_hhmm_to_utc(d_str, tr["arrival"], tr["toStationDayOffset"])
                    candidates.append(
                        {
                            "train_no": tr["trainNo"],
                            "train_name": tr["trainName"],
                            "from_station": f_code,
                            "to_station": t_code,
                            "departure_ist": tr["departure"],
                            "arrival_ist": tr["arrival"],
                            "departure_utc": dep_utc.isoformat(),
                            "arrival_utc": arr_utc.isoformat(),
                            "is_live": False,
                            "source": "reference_catalog",
                        }
                    )
        if candidates:
            source = "reference_catalog"
    elif len(dates_to_check) > 1:
        next_res = fetch_irctc_trains_between(f_code, t_code, dates_to_check[1])
        candidates.extend(next_res.get("trains", []))

    seen_keys: set[tuple[str, str]] = set()
    backups: list[dict[str, Any]] = []
    for c in candidates:
        if c.get("is_cancelled") or c.get("cancelled"):
            continue
        if exclude_train_no and str(c.get("train_no", "")).strip() == str(exclude_train_no).strip():
            continue
        dep_utc_str = c.get("departure_utc")
        if not dep_utc_str:
            continue
        dedupe_key = (str(c["train_no"]), str(dep_utc_str))
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        try:
            dep_dt = datetime.fromisoformat(str(dep_utc_str).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dep_dt.tzinfo is None:
            dep_dt = dep_dt.replace(tzinfo=timezone.utc)
        wait_min = int(round((dep_dt - after_utc).total_seconds() / 60.0))
        if 5 <= wait_min <= 480:
            backups.append({**c, "wait_minutes": wait_min})

    backups.sort(key=lambda x: x["wait_minutes"])
    return {
        "backups": backups[:limit],
        "source": source,
        "error": api_res.get("error"),
    }


# ---------------------------------------------------------------------------
# Extended Live irctc.dev Helpers (Station Board, Cancelled, Full Search)
# Uses the single thread-safe _TIMETABLE_CACHE / _cache_get / _cache_set above.
# ---------------------------------------------------------------------------


def _irctc_get_json(path_with_query: str, timeout_sec: float = 6.0) -> Optional[dict[str, Any]]:
    api_key = os.getenv("IRCTC_API_KEY", "").strip()
    if not api_key:
        return None
    base_url = os.getenv("IRCTC_API_BASE", "https://api.irctc.dev").rstrip("/")
    url = f"{base_url}/{path_with_query.lstrip('/')}"
    req = urllib.request.Request(
        url,
        headers={
            "x-api-key": api_key,
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "FogMode/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _fetch_irctc_stations(query: str) -> list[dict[str, Any]]:
    key = f"st:{query.lower()}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    payload = _irctc_get_json(f"/api/v1/trains/stations?q={urllib.parse.quote(query)}", timeout_sec=3.0)
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), list) else []
    _cache_set(key, data, 300.0)
    return data


def _fetch_irctc_train_summary(train_no: str) -> Optional[dict[str, Any]]:
    key = f"trsum:{train_no}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    payload = _irctc_get_json(f"/api/v1/trains/number/{urllib.parse.quote(train_no)}", timeout_sec=3.5)
    d = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(d, dict) and d.get("trainNo"):
        summary = {
            "trainNo": str(d.get("trainNo")),
            "trainName": str(d.get("trainName") or f"Train {train_no}"),
            "from": str(d.get("from") or ""),
            "to": str(d.get("to") or ""),
            "trainType": str(d.get("trainType") or ""),
        }
        _cache_set(key, summary, 300.0)
        return summary
    return None


def fetch_live_station_board(
    station_code: str,
    hours: int = 2,
    to_station: Optional[str] = None,
) -> dict[str, Any]:
    """Fetch live upcoming arrivals & departures at any station via irctc.dev /api/v1/live/station/{code}."""
    code = extract_station_code(station_code)
    if not code:
        return {"found": False, "trains": [], "error": "Please enter a valid station code."}
    hrs = max(1, min(8, int(hours or 2)))
    to_code = extract_station_code(to_station or "") if to_station else ""
    key = f"board:{code}:{hrs}:{to_code}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    qs = f"hours={hrs}" + (f"&toStation={urllib.parse.quote(to_code)}" if to_code else "")
    payload = _irctc_get_json(f"/api/v1/live/station/{urllib.parse.quote(code)}?{qs}", timeout_sec=8.0)
    if not payload or not payload.get("success"):
        return {
            "found": False,
            "station_code": code,
            "station_name": code,
            "total_trains": 0,
            "trains": [],
            "source": "unavailable",
            "error": "Live station board is unavailable right now.",
        }

    trains = []
    for t in (payload.get("trains") or []):
        if not isinstance(t, dict):
            continue
        plat = t.get("platform") or {}
        arr = t.get("arrival") or {}
        dep = t.get("departure") or {}
        trains.append(
            {
                "train_no": str(t.get("trainNo") or ""),
                "train_name": str(t.get("trainName") or ""),
                "route": str(t.get("route") or ""),
                "train_type": str(t.get("trainType") or ""),
                "platform": str(plat.get("number") or "TBD"),
                "platform_provisional": bool(plat.get("isProvisional", False)),
                "arr_scheduled": str(arr.get("scheduled") or "—"),
                "arr_actual": str(arr.get("actualOrEstimated") or "—"),
                "arr_delay": str(arr.get("delay") or "On Time"),
                "arr_delay_min": int(arr.get("delayMinutes") or 0),
                "arr_status": str(arr.get("status") or ""),
                "dep_scheduled": str(dep.get("scheduled") or "—"),
                "dep_actual": str(dep.get("actualOrEstimated") or "—"),
                "dep_delay": str(dep.get("delay") or "On Time"),
                "dep_delay_min": int(dep.get("delayMinutes") or 0),
                "dep_status": str(dep.get("status") or ""),
            }
        )

    out = {
        "found": True,
        "station_code": str(payload.get("stationCode") or code),
        "station_name": str(payload.get("stationName") or code),
        "total_trains": int(payload.get("totalTrains") or len(trains)),
        "hours": hrs,
        "trains": trains,
        "source": "irctc.dev_live",
        "error": None,
    }
    _cache_set(key, out, 60.0)
    return out


def fetch_cancelled_trains(query: Optional[str] = None, limit: int = 50) -> dict[str, Any]:
    """Fetch today's fully & partially cancelled trains from irctc.dev /api/v1/trains/cancelled."""
    key = "cancelled:all"
    base_data = _cache_get(key)
    if base_data is None:
        payload = _irctc_get_json("/api/v1/trains/cancelled", timeout_sec=8.0)
        if not payload or not payload.get("success"):
            return {
                "found": False,
                "date": "",
                "total": 0,
                "fully_cancelled_count": 0,
                "partially_cancelled_count": 0,
                "trains": [],
                "source": "unavailable",
            }
        items = []
        for t in (payload.get("trains") or []):
            if not isinstance(t, dict):
                continue
            items.append(
                {
                    "train_no": str(t.get("trainNumber") or ""),
                    "train_name": str(t.get("trainName") or ""),
                    "source": str(t.get("source") or ""),
                    "destination": str(t.get("destination") or ""),
                    "is_partial": bool(t.get("isPartial", False)),
                    "type": str(t.get("cancellationType") or "CANCELLED"),
                    "cancelled_from": str(t.get("cancelledFromStation") or ""),
                    "cancelled_to": str(t.get("cancelledToStation") or ""),
                }
            )
        base_data = {
            "found": True,
            "date": str(payload.get("date") or ""),
            "total": int(payload.get("total") or len(items)),
            "fully_cancelled_count": int(payload.get("fullyCancelledCount") or 0),
            "partially_cancelled_count": int(payload.get("partiallyCancelledCount") or 0),
            "trains": items,
            "source": "irctc.dev_live",
        }
        _cache_set(key, base_data, 300.0)

    q = (query or "").strip().lower()
    if q:
        filtered = [
            t for t in base_data["trains"]
            if q in t["train_no"].lower()
            or q in t["train_name"].lower()
            or q in t["source"].lower()
            or q in t["destination"].lower()
        ]
    else:
        filtered = base_data["trains"]

    return {**base_data, "trains": filtered[:limit], "matched": len(filtered)}
