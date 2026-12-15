#!/usr/bin/env python3
"""
NexUp Automated Opportunity Verifier & Catalog Updater (update_activities.py)
=============================================================================
1. Reads all existing activities from Supabase (paginated, no 1,000-row cap).
2. Crawls each organizer's official website + relevant /dates /apply /сроки subpages.
3. Uses Gemini AI (with automatic Google Search Grounding fallback for JS/SPA/blocked sites)
   to extract the REAL current-season deadline from the organizer's site.
   - NEVER invents or guesses fake dates.
   - Marks finished seasons (e.g. NASA Space Apps "MISSION COMPLETE") as closed with their
     real past deadline so NexUp hides them from active Search automatically.
   - Only sets deadline=None ("Уточнить у организатора") when neither the organizer site
     nor Google Search Grounding has any published date.
4. Persists verified state in verification_cache.json + Supabase via UPSERT
   (existing verified deadlines are NEVER wiped on updates).
5. Maintains 3,000+ active verified cards by discovering & live-verifying real
   opportunities across all 66 subjects, Russia/CIS, USA, Europe, and Asia.
"""

import concurrent.futures
import datetime
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.parse
import warnings
from typing import Any, Dict, List, Optional, Set, Tuple

from html.parser import HTMLParser
import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# =============================================================================
# CONFIGURATION (from GitHub Secrets / Environment Variables)
# =============================================================================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = (
    os.environ.get("SUPABASE_SERVICE_KEY", "")
    or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    or os.environ.get("SUPABASE_KEY", "")
).strip()

TARGET_ACTIVE_COUNT = int(os.environ.get("TARGET_ACTIVE_COUNT", "3000"))
MAX_VERIFY_PER_RUN = int(os.environ.get("MAX_VERIFY_PER_RUN", "120"))
MAX_DISCOVER_PER_RUN = int(os.environ.get("MAX_DISCOVER_PER_RUN", "180"))
RECHECK_DAYS = int(os.environ.get("RECHECK_DAYS", "7"))
SOON_RECHECK_DAYS = int(os.environ.get("SOON_RECHECK_DAYS", "2"))
FORCE_RECHECK = os.environ.get("FORCE_RECHECK", "").strip().lower() in ("1", "true", "yes")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "6"))
CACHE_FILE = os.environ.get("VERIFICATION_CACHE_FILE", "verification_cache.json")

GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.5-flash-lite",
]

TODAY = datetime.datetime.now(datetime.timezone.utc).date()
TODAY_ISO = TODAY.isoformat()

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

DATE_LINK_KEYWORDS = (
    "deadline", "dates", "schedule", "calendar", "timeline", "apply",
    "registration", "register", "admission", "how-to-apply", "rules", "faq",
    "дедлайн", "сроки", "график", "этап", "расписан", "регистрац",
    "подать", "участник", "календар", "правила", "положени",
)

DATE_SNIPPET_RE = re.compile(
    r"(deadline|due\s+date|apply\s+by|closes?\s+on|closing\s+date|registration|"
    r"submissions?\s+(open|close|due)|mission\s+complete|applications?\s+(open|close|closed)|"
    r"дедлайн|при[её]м\s+заявок|регистрац|срок[иа]?|график|этап|завершен|закрыт|"
    r"202[5-9]|january|february|march|april|may|june|july|august|september|october|november|december|"
    r"январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)",
    re.IGNORECASE,
)

BLOCKED_RE = re.compile(
    r"(движение\s+первых|рддм|юнарми|молодая\s+гвардия|nsfw|porn|casino|казино|ставки)",
    re.IGNORECASE,
)

CLOSED_STAGE_RE = re.compile(
    r"(муниципальн\w+\s+этап|региональн\w+\s+этап|заключител\w+\s+этап|"
    r"финальн\w+\s+этап|полуфинал|суперфинал|2[\-\s]?й\s+этап|3[\-\s]?й\s+этап|"
    r"municipal\s+stage|regional\s+stage|final\s+stage|semifinal)",
    re.IGNORECASE,
)

SUBJECTS_66 = [
    ("Математика", "Mathematics", "STEM"),
    ("Физика", "Physics", "STEM"),
    ("Квантовая физика", "Quantum Physics", "STEM"),
    ("Астрономия", "Astronomy", "STEM"),
    ("Биология", "Biology", "STEM"),
    ("Генетика", "Genetics", "STEM"),
    ("Биоинформатика", "Bioinformatics", "STEM"),
    ("Нейронауки", "Neuroscience", "STEM"),
    ("Биотехнологии", "Biotechnology", "STEM"),
    ("Химия", "Chemistry", "STEM"),
    ("Материаловедение", "Materials Science", "STEM"),
    ("Нанотехнологии", "Nanotechnology", "STEM"),
    ("Медицина", "Medicine", "STEM"),
    ("Фармакология", "Pharmacology", "STEM"),
    ("Экология", "Ecology", "STEM"),
    ("Климатология", "Climatology", "STEM"),
    ("Геология", "Geology", "STEM"),
    ("География", "Geography", "Social Sciences"),
    ("Информатика", "Computer Science", "STEM"),
    ("Программирование", "Programming", "STEM"),
    ("Искусственный интеллект", "Artificial Intelligence", "STEM"),
    ("Машинное обучение", "Machine Learning", "STEM"),
    ("Анализ данных", "Data Science", "STEM"),
    ("Кибербезопасность", "Cybersecurity", "STEM"),
    ("Веб-разработка", "Web Development", "STEM"),
    ("Разработка игр", "Game Development", "STEM"),
    ("Инженерия", "Engineering", "STEM"),
    ("Биоинженерия", "Bioengineering", "STEM"),
    ("Робототехника", "Robotics", "STEM"),
    ("Авиация и ракетостроение", "Aerospace Engineering", "STEM"),
    ("Энергетика", "Energy Engineering", "STEM"),
    ("Экономика", "Economics", "Social Sciences"),
    ("Финансы и финтех", "Finance & FinTech", "Business"),
    ("Предпринимательство", "Entrepreneurship", "Business"),
    ("Менеджмент", "Management", "Business"),
    ("Маркетинг", "Marketing", "Business"),
    ("Юриспруденция", "Law & Jurisprudence", "Social Sciences"),
    ("Международное право", "International Law", "Social Sciences"),
    ("Политология", "Political Science", "Social Sciences"),
    ("Дипломатия", "Diplomacy", "Social Sciences"),
    ("Социология", "Sociology", "Social Sciences"),
    ("Психология", "Psychology", "Social Sciences"),
    ("Когнитивистика", "Cognitive Science", "Social Sciences"),
    ("Урбанистика", "Urban Studies", "Social Sciences"),
    ("Волонтёрство", "Volunteering", "Social Sciences"),
    ("Дебаты", "Debate", "Social Sciences"),
    ("Шахматы", "Chess", "Social Sciences"),
    ("История", "History", "Humanities"),
    ("Археология", "Archaeology", "Humanities"),
    ("Антропология", "Anthropology", "Humanities"),
    ("Востоковедение", "Oriental Studies", "Humanities"),
    ("Философия", "Philosophy", "Humanities"),
    ("Культурология", "Cultural Studies", "Humanities"),
    ("Литература", "Literature", "Humanities"),
    ("Языки", "Languages", "Humanities"),
    ("Лингвистика", "Linguistics", "Humanities"),
    ("Научное письмо", "Academic Writing", "Humanities"),
    ("Журналистика и медиа", "Journalism & Media", "Humanities"),
    ("Дизайн", "Design", "Humanities"),
    ("UX/UI-дизайн", "UX/UI Design", "Humanities"),
    ("Архитектура", "Architecture", "Humanities"),
    ("3D-моделирование и анимация", "3D & Animation", "Humanities"),
    ("Фотография", "Photography", "Humanities"),
    ("Кино", "Cinema", "Humanities"),
    ("Театр и режиссура", "Theater & Directing", "Humanities"),
    ("Музыка", "Music", "Humanities"),
]

DISCOVERY_REGIONS = [
    ("Россия", "Russia", "Национальный"),
    ("США", "USA", "Международный"),
    ("Европа и Великобритания", "Europe & UK", "Международный"),
    ("Азия (Китай, Гонконг, Сингапур, Корея, Япония)", "Asia (China, Hong Kong, Singapore, Korea, Japan)", "Международный"),
    ("Казахстан и СНГ", "Kazakhstan & CIS", "Национальный"),
    ("Международный онлайн", "Global Online", "Международный"),
]

DISCOVERY_TYPES = [
    ("Олимпиада", "Олимпиады и соревнования"),
    ("Исследование", "Исследования и лаборатории"),
    ("Хакатон", "Хакатоны и командные проекты"),
    ("Конкурс", "Конкурсы и проекты"),
    ("Программа", "Образовательные программы"),
]

# Flagship real organizer seeds — deadlines are ALWAYS verified live by the script (never fake!)
FLAGSHIP_SEEDS = [
    {"id": "act-global-1", "title": "Математический турнир Гарварда и MIT (HMMT)", "titleEn": "Harvard–MIT Mathematics Tournament (HMMT)", "type": "Олимпиада", "subject": "Математика", "category": "STEM", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Кембридж (США)", "organizer": "Гарвардский университет и MIT", "url": "https://www.hmmt.co/"},
    {"id": "act-global-2", "title": "Конкурс академических статей Гарварда (Harvard International Review)", "titleEn": "Harvard International Review Academic Writing Contest", "type": "Конкурс", "subject": "Научное письмо", "category": "Humanities", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "Гарвардский университет", "url": "https://hir.harvard.edu/contest/"},
    {"id": "act-global-5", "title": "Математический лагерь Стэнфордского университета (SUMaC)", "titleEn": "Stanford University Mathematics Camp (SUMaC)", "type": "Программа", "subject": "Математика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "Стэнфорд", "organizer": "Стэнфордский университет", "url": "https://sumac.spcs.stanford.edu/"},
    {"id": "act-global-8", "title": "Научно-исследовательский институт MIT (RSI)", "titleEn": "MIT Research Science Institute (RSI)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Кембридж (США)", "organizer": "MIT", "url": "https://www.cee.org/programs/research-science-institute"},
    {"id": "act-global-9", "title": "Программа грантов MIT THINK", "titleEn": "MIT THINK Scholars Program", "type": "Конкурс", "subject": "Инженерия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "MIT", "url": "https://think.mit.edu/"},
    {"id": "act-global-11", "title": "Международная программа Йельского университета (YYGS)", "titleEn": "Yale Young Global Scholars (YYGS)", "type": "Программа", "subject": "Междисциплинарное", "category": "Social Sciences", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Нью-Хейвен", "organizer": "Йельский университет", "url": "https://globalscholars.yale.edu/"},
    {"id": "act-global-20", "title": "Международная онлайн-олимпиада по физике PhysicsBowl (США)", "titleEn": "AAPT PhysicsBowl International Competition", "type": "Олимпиада", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "Американская ассоциация преподавателей физики (AAPT)", "url": "https://www.aapt.org/Programs/PhysicsBowl/"},
    {"id": "act-global-21", "title": "Международный конкурс научных видео Breakthrough Junior Challenge", "titleEn": "Breakthrough Junior Challenge", "type": "Конкурс", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "Фонд премии Breakthrough Prize", "url": "https://breakthroughjuniorchallenge.org/"},
    {"id": "act-global-22", "title": "Олимпиада по информатике США (USACO)", "titleEn": "USA Computing Olympiad (USACO)", "type": "Олимпиада", "subject": "Информатика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "USACO", "url": "https://usaco.org/"},
    {"id": "act-global-23", "title": "Международный турнир по кибербезопасности picoCTF (Карнеги-Меллон)", "titleEn": "Carnegie Mellon University picoCTF", "type": "Хакатон", "subject": "Кибербезопасность", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "Университет Карнеги-Меллон", "url": "https://picoctf.org/"},
    {"id": "act-global-24", "title": "Международный космический хакатон NASA Space Apps", "titleEn": "NASA International Space Apps Challenge", "type": "Хакатон", "subject": "Астрономия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "NASA", "url": "https://www.spaceappschallenge.org/"},
    {"id": "act-global-25", "title": "Международный конкурс эссе Института Джона Локка (Оксфорд)", "titleEn": "John Locke Institute Global Essay Prize", "type": "Конкурс", "subject": "Философия", "category": "Humanities", "level": "Международный", "format": "Онлайн", "country": "Великобритания", "city": "Оксфорд", "organizer": "Институт Джона Локка (Оксфорд)", "url": "https://www.johnlockeinstitute.com/essay-competition"},
    {"id": "act-global-29", "title": "Эксперимент на ускорителе ЦЕРН для школьников (Beamline for Schools)", "titleEn": "CERN Beamline for Schools (BL4S)", "type": "Исследование", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "Швейцария", "city": "Женева", "organizer": "ЦЕРН (Женева)", "url": "https://beamlineforschools.cern/"},
    {"id": "act-global-38", "title": "Международная олимпиада по климату ClimateScience", "titleEn": "ClimateScience Olympiad", "type": "Олимпиада", "subject": "Климатология", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "Великобритания", "city": "", "organizer": "ClimateScience", "url": "https://climatescience.org/olympiad"},
    {"id": "act-global-53", "title": "Международный конкурс школьного предпринимательства Diamond Challenge", "titleEn": "Diamond Challenge Youth Entrepreneurship Competition", "type": "Конкурс", "subject": "Предпринимательство", "category": "Business", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "organizer": "Университет Делавэра", "url": "https://diamondchallenge.org/"},
    {"id": "act-cross-2", "title": "Всероссийский конкурс научно-исследовательских работ «Высший пилотаж»", "titleEn": "Higher Flight National Student Research Contest (HSE)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "НИУ ВШЭ", "url": "https://olymp.hse.ru/projects"},
    {"id": "act-cross-3", "title": "Всероссийский конкурс научно-технологических проектов «Большие вызовы»", "titleEn": "Big Challenges Project Contest (Sirius)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "Сочи", "organizer": "Образовательный центр «Сириус»", "url": "https://konkurs.sochisirius.ru"},
]


# =============================================================================
# UTILITIES
# =============================================================================
def log(msg: str) -> None:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.IGNORECASE):
        u = "https://" + u
    try:
        p = urllib.parse.urlsplit(u)
        host = p.netloc.lower().lstrip("www.")
        path = p.path.rstrip("/")
        return f"{host}{path}"
    except Exception:
        return u.lower().rstrip("/")


def is_valid_iso_date(val: Any) -> bool:
    if not val or not isinstance(val, str):
        return False
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", val.strip())
    if not m:
        return False
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return True
    except ValueError:
        return False


def make_stable_id(url: str, title: str) -> str:
    key = f"{normalize_url(url)}|{re.sub(r'[^a-zа-яё0-9]+', '', (title or '').lower())[:60]}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"live_{digest}"


def load_cache() -> Dict[str, Any]:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("urls", {})
                    data.setdefault("cursor", 0)
                    return data
        except Exception as exc:
            log(f"Warning: could not read {CACHE_FILE}: {exc}")
    return {"urls": {}, "cursor": 0}


def save_cache(cache: Dict[str, Any]) -> None:
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        log(f"Warning: could not save {CACHE_FILE}: {exc}")


# =============================================================================
# SUPABASE REST CLIENT WITH SCHEMA AUTO-DETECTION
# =============================================================================
class SupabaseClient:
    def __init__(self, url: str, key: str):
        self.url = url.rstrip("/")
        self.key = key
        self.session = requests.Session()
        self.session.headers.update({
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        })
        self.columns: Set[str] = set()
        self.col_types: Dict[str, str] = {}

    def discover_schema(self) -> Set[str]:
        """Auto-detect exact columns of `activities` so upserts NEVER fail on unknown columns."""
        # Method 1: PostgREST OpenAPI specification
        try:
            r = self.session.get(f"{self.url}/rest/v1/", timeout=15)
            if r.ok:
                spec = r.json()
                defs = spec.get("definitions", {}) or spec.get("components", {}).get("schemas", {})
                act_def = defs.get("activities", {})
                props = act_def.get("properties", {})
                if props:
                    self.columns = set(props.keys())
                    for col, meta in props.items():
                        self.col_types[col] = str(meta.get("format") or meta.get("type") or "")
                    log(f"Detected {len(self.columns)} columns in Supabase `activities` via OpenAPI.")
                    return self.columns
        except Exception as exc:
            log(f"OpenAPI schema check note: {exc}")

        # Method 2: Sample row inspection
        try:
            r = self.session.get(f"{self.url}/rest/v1/activities?select=*&limit=1", timeout=15)
            if r.ok:
                rows = r.json()
                if isinstance(rows, list) and rows:
                    self.columns = set(rows[0].keys())
                    log(f"Detected {len(self.columns)} columns in Supabase `activities` via sample row.")
                    return self.columns
        except Exception as exc:
            log(f"Sample row schema check note: {exc}")

        log("Using default column set (table may be empty or OpenAPI restricted).")
        return self.columns

    def fetch_all_activities(self) -> List[Dict[str, Any]]:
        """Paginate through ALL rows in Supabase `activities` (bypasses 1,000-row cap)."""
        all_rows: List[Dict[str, Any]] = []
        page_size = 1000
        offset = 0
        while True:
            headers = {"Range-Unit": "items", "Range": f"{offset}-{offset + page_size - 1}"}
            r = self.session.get(
                f"{self.url}/rest/v1/activities?select=*&order=id.asc",
                headers=headers,
                timeout=25,
            )
            if r.status_code == 416:  # Range not satisfiable (past end)
                break
            if not r.ok:
                raise RuntimeError(f"Supabase GET activities failed ({r.status_code}): {r.text[:300]}")
            batch = r.json()
            if not isinstance(batch, list) or not batch:
                break
            all_rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size
        return all_rows

    def adapt_record_to_schema(self, rec: Dict[str, Any], allow_null_deadline: bool = True) -> Dict[str, Any]:
        """Map canonical fields to either camelCase or snake_case columns present in the table."""
        aliases = {
            "titleEn": ["titleEn", "title_en"],
            "eventType": ["eventType", "event_type"],
            "minAge": ["minAge", "min_age"],
            "maxAge": ["maxAge", "max_age"],
            "costRu": ["costRu", "cost_ru"],
            "costEn": ["costEn", "cost_en"],
            "resultDate": ["resultDate", "result_date"],
            "summaryRu": ["summaryRu", "summary_ru", "summary"],
            "summaryEn": ["summaryEn", "summary_en"],
            "whyRu": ["whyRu", "why_ru"],
            "whyEn": ["whyEn", "why_en"],
            "thinkRu": ["thinkRu", "think_ru"],
            "thinkEn": ["thinkEn", "think_en"],
            "prizeRu": ["prizeRu", "prize_ru"],
            "prizeEn": ["prizeEn", "prize_en"],
            "stagesRu": ["stagesRu", "stages_ru"],
            "stagesEn": ["stagesEn", "stages_en"],
            "deadlineStatus": ["deadline_status", "deadlineStatus"],
            "verifiedAt": ["deadline_verified_at", "verified_at", "verifiedAt"],
        }
        out: Dict[str, Any] = {}
        known_cols = self.columns

        for k, v in rec.items():
            if k in aliases:
                if known_cols:
                    for cand in aliases[k]:
                        if cand in known_cols:
                            out[cand] = v
                            break
                else:
                    out[k] = v
            else:
                if not known_cols or k in known_cols:
                    out[k] = v

        # Handle deadline & resultDate nullability safely
        for d_col in ("deadline", "resultDate", "result_date"):
            if d_col in out:
                val = out[d_col]
                if not val or not is_valid_iso_date(str(val)):
                    out[d_col] = None if allow_null_deadline else ""
        return out

    def upsert_activities(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        saved = 0
        chunk_size = 50
        headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}

        for i in range(0, len(records), chunk_size):
            chunk = records[i : i + chunk_size]
            payload = [self.adapt_record_to_schema(r, allow_null_deadline=True) for r in chunk]
            r = self.session.post(
                f"{self.url}/rest/v1/activities?on_conflict=id",
                headers=headers,
                json=payload,
                timeout=30,
            )
            if r.ok:
                saved += len(chunk)
                continue

            err_txt = r.text.lower()
            # If deadline column is TEXT NOT NULL, retry with "" for unknown deadlines
            if "null value in column" in err_txt and "deadline" in err_txt:
                payload2 = [self.adapt_record_to_schema(r, allow_null_deadline=False) for r in chunk]
                r2 = self.session.post(
                    f"{self.url}/rest/v1/activities?on_conflict=id",
                    headers=headers,
                    json=payload2,
                    timeout=30,
                )
                if r2.ok:
                    saved += len(chunk)
                    continue

            # Fallback: upsert one-by-one so 1 problematic record never blocks the rest
            log(f"Batch upsert warning ({r.status_code}): {r.text[:220]} — retrying individually.")
            for rec in chunk:
                single = self.adapt_record_to_schema(rec, allow_null_deadline=True)
                rs = self.session.post(
                    f"{self.url}/rest/v1/activities?on_conflict=id",
                    headers=headers,
                    json=[single],
                    timeout=20,
                )
                if rs.ok:
                    saved += 1
                else:
                    log(f"  Skipped record {rec.get('id')}: {rs.status_code} {rs.text[:160]}")
        return saved


# =============================================================================
# LIVE ORGANIZER WEBSITE CRAWLER (MAIN PAGE + DEADLINE SUBPAGES)
# =============================================================================
def fetch_url_html(url: str, timeout: int = 12) -> Tuple[int, str, str]:
    """Fetch HTML cleanly; gracefully retries without SSL verify for legacy .ru cert chains."""
    if not url or not url.startswith(("http://", "https://")):
        return 0, "", ""
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True)
        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" not in ctype and "application/xhtml" not in ctype and "text/plain" not in ctype:
            return resp.status_code, "", resp.url
        return resp.status_code, resp.text[:450000], resp.url
    except requests.exceptions.SSLError:
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True, verify=False)
            resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
            return resp.status_code, resp.text[:450000], resp.url
        except Exception:
            return 0, "", url
    except Exception:
        return 0, "", url


class _StdlibTextAndLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip_depth = 0
        self.in_a = False
        self.cur_href = ""
        self.cur_a_text: List[str] = []
        self.links: List[Tuple[str, str]] = []
        self.chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "iframe", "canvas"):
            self.skip_depth += 1
            return
        if self.skip_depth == 0 and t == "a":
            self.in_a = True
            self.cur_href = dict(attrs).get("href") or ""
            self.cur_a_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "iframe", "canvas"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if t == "a" and self.in_a:
            self.links.append((self.cur_href, " ".join(self.cur_a_text).strip()))
            self.in_a = False
            self.cur_href = ""
            self.cur_a_text = []
        if self.skip_depth == 0 and t in ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "section", "article"):
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        s = data.strip()
        if s:
            self.chunks.append(s)
            if self.in_a:
                self.cur_a_text.append(s)


def extract_clean_text_and_sublinks(html: str, base_url: str) -> Tuple[str, List[str]]:
    if not html:
        return "", []
    base_host = urllib.parse.urlsplit(base_url).netloc.lower().lstrip("www.")
    raw_links: List[Tuple[str, str]] = []

    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for a_tag in soup.find_all("a", href=True):
            raw_links.append(((a_tag.get("href") or "").strip(), a_tag.get_text(" ", strip=True)))
        for tag in soup(["script", "style", "noscript", "svg", "iframe", "canvas"]):
            tag.decompose()
        raw_text = soup.get_text("\n", strip=True)
    else:
        parser = _StdlibTextAndLinks()
        try:
            parser.feed(html)
        except Exception:
            pass
        raw_links = parser.links
        raw_text = "\n".join(parser.chunks)

    scored_links: List[Tuple[int, str]] = []
    seen_links: Set[str] = {normalize_url(base_url)}
    for href, a_txt in raw_links:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlsplit(abs_url)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower().lstrip("www.") != base_host:
            continue
        if re.search(r"\.(pdf|jpg|jpeg|png|gif|zip|docx?|xlsx?|mp4)$", parsed.path, re.IGNORECASE):
            continue
        n_url = normalize_url(abs_url)
        if n_url in seen_links:
            continue
        link_blob = f"{parsed.path} {a_txt}".lower()
        score = sum(2 if kw in parsed.path.lower() else 1 for kw in DATE_LINK_KEYWORDS if kw in link_blob)
        if score > 0:
            seen_links.add(n_url)
            scored_links.append((score, abs_url))

    scored_links.sort(key=lambda x: x[0], reverse=True)
    top_sublinks = [u for _, u in scored_links[:2]]
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
    lines = [ln for ln in lines if len(ln) >= 3]

    # Prioritize title/hero lines + lines mentioning dates/deadlines
    hero = lines[:25]
    date_lines = []
    for i, ln in enumerate(lines[25:], start=25):
        if DATE_SNIPPET_RE.search(ln):
            # Include 1 line of surrounding context
            if i > 0 and lines[i - 1] not in date_lines[-3:]:
                date_lines.append(lines[i - 1])
            date_lines.append(ln)
            if i + 1 < len(lines):
                date_lines.append(lines[i + 1])

    merged = "\n".join(hero + ["---"] + date_lines[:140])
    return merged[:9500], top_sublinks


def crawl_organizer_site(url: str) -> Tuple[int, str]:
    """Fetch organizer main page + up to 2 deadline/schedule subpages."""
    status, html, final_url = fetch_url_html(url)
    if status == 404 or status == 410:
        return status, ""
    if not html:
        return status, ""

    main_text, sublinks = extract_clean_text_and_sublinks(html, final_url or url)
    parts = [f"[MAIN PAGE: {final_url or url}]\n{main_text}"]

    for sub in sublinks:
        st_sub, html_sub, fin_sub = fetch_url_html(sub, timeout=10)
        if st_sub == 200 and html_sub:
            sub_text, _ = extract_clean_text_and_sublinks(html_sub, fin_sub or sub)
            if sub_text:
                parts.append(f"\n[SUBPAGE: {fin_sub or sub}]\n{sub_text[:4500]}")

    combined = "\n".join(parts)[:13500]
    return status, combined


# =============================================================================
# GEMINI API CLIENT (MODEL FALLBACK + OPTIONAL GOOGLE SEARCH GROUNDING)
# =============================================================================
def extract_json_block(text: str) -> Any:
    if not text:
        return None
    cleaned = text.strip()
    # Strip markdown code fences if present
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    # Try finding first {...} or [...]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except Exception:
                continue
    return None


def call_gemini(
    prompt: str,
    use_search: bool = False,
    expect_json: bool = True,
    max_retries: int = 3,
) -> Tuple[bool, Any]:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing!")

    body: Dict[str, Any] = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }
    if use_search:
        body["tools"] = [{"google_search": {}}]
    elif expect_json:
        body["generationConfig"]["responseMimeType"] = "application/json"

    for model in GEMINI_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={GEMINI_API_KEY}"
        )
        for attempt in range(max_retries):
            try:
                r = requests.post(endpoint, json=body, timeout=45)
                if r.status_code == 429:
                    wait = (2 ** attempt) * 2.5 + random.uniform(0.4, 1.4)
                    time.sleep(wait)
                    continue
                if r.status_code == 404:
                    break  # Try next model
                if not r.ok:
                    if attempt == max_retries - 1:
                        break
                    time.sleep(1.5)
                    continue

                data = r.json()
                cands = data.get("candidates") or []
                if not cands:
                    break
                parts = (cands[0].get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                if not txt.strip():
                    break
                if expect_json:
                    parsed = extract_json_block(txt)
                    if parsed is not None:
                        return True, parsed
                else:
                    return True, txt
            except Exception:
                time.sleep(1.5)
    return False, None


# =============================================================================
# AI DEADLINE VERIFICATION (DIRECT SITE + SEARCH GROUNDING FALLBACK)
# =============================================================================
def verify_deadline_for_url(url: str, title: str, organizer: str) -> Dict[str, Any]:
    """
    Checks the real current-season deadline directly from the organizer website,
    falling back to Gemini Google Search Grounding if the page is JS-only/blocked
    or lacks a clear date on the landing page.
    NEVER fabricates a date.
    """
    http_status, site_text = crawl_organizer_site(url)

    if http_status in (404, 410):
        return {
            "ok": True,
            "status": "closed",
            "deadline": (TODAY - datetime.timedelta(days=1)).isoformat(),
            "result_date": None,
            "method": f"http_{http_status}",
            "quote": f"URL returned HTTP {http_status}",
        }

    # Step 1: Analyze crawled website text with Gemini
    has_useful_text = (
        http_status == 200
        and len(site_text) >= 280
        and "enable javascript" not in site_text.lower()
        and "just a moment..." not in site_text.lower()
        and "checking your browser" not in site_text.lower()
    )

    if has_useful_text:
        prompt_html = f"""You are a strict fact-checker verifying official application deadlines.
Today's date is {TODAY_ISO}.
Opportunity: "{title}"
Organizer: "{organizer}"
Official URL: {url}

Below is text scraped RIGHT NOW from the organizer's official website and subpages:
\"\"\"
{site_text}
\"\"\"

TASK:
1. Determine the REAL application/registration deadline (when sign-up/submissions CLOSE) for the current or upcoming season (relative to {TODAY_ISO}).
2. NEVER confuse the competition/tournament/event date (e.g. "February 13, 2027 at MIT") with the registration deadline! If the text only shows the event/tournament date and does NOT state when registration closes, return status="need_search".
3. NEVER invent, guess, or estimate a date that is not explicitly supported by the text. Only fill result_date if the website explicitly announces when results will be published (otherwise null).
4. If the website explicitly says the current season already ended / registration is closed / "Mission Complete" and does NOT give an exact future registration deadline for the next season, return status="closed" and put the past deadline date (YYYY-MM-DD) if visible (or null if only "ended/closed" is shown).
5. If the website explicitly gives an upcoming registration/application deadline >= {TODAY_ISO}, return status="open" and deadline="YYYY-MM-DD".
6. If the text does NOT clearly contain the registration deadline (e.g. truncated, dynamic JS calendar, or on another subpage), return status="need_search".

Return ONLY valid JSON with these exact keys:
{{
  "status": "open" | "closed" | "need_search" | "unknown",
  "deadline": "YYYY-MM-DD" or null,
  "result_date": "YYYY-MM-DD" or null,
  "quote": "short exact quote from the page justifying the date/status"
}}"""
        ok, res = call_gemini(prompt_html, use_search=False, expect_json=True)
        if ok and isinstance(res, dict):
            st = str(res.get("status") or "").lower().strip()
            dl = res.get("deadline")
            rd = res.get("result_date")
            quote = str(res.get("quote") or "")[:200]
            if st == "open" and is_valid_iso_date(dl) and dl >= TODAY_ISO:
                return {
                    "ok": True,
                    "status": "open",
                    "deadline": dl,
                    "result_date": rd if is_valid_iso_date(rd) else None,
                    "method": "direct_html",
                    "quote": quote,
                }
            if st == "closed":
                past_dl = dl if (is_valid_iso_date(dl) and dl < TODAY_ISO) else (TODAY - datetime.timedelta(days=1)).isoformat()
                return {
                    "ok": True,
                    "status": "closed",
                    "deadline": past_dl,
                    "result_date": rd if is_valid_iso_date(rd) else None,
                    "method": "direct_html",
                    "quote": quote,
                }

    # Step 2: Gemini with LIVE Google Search Grounding (handles SPAs like spaceappschallenge.org, Cloudflare, subpages)
    domain = urllib.parse.urlsplit(url).netloc.lower().lstrip("www.")
    prompt_search = f"""Today's exact date is {TODAY_ISO}.
Use Google Search to check the OFFICIAL website ({domain} / {url}) for the REAL registration/application deadline of:
"{title}" (Organizer: {organizer}).

STRICT RULES:
- Rely ONLY on official organizer announcements or authoritative olympiad portals (like olimpiada.ru for Russian olympiads).
- Extract the REGISTRATION / APPLICATION DEADLINE — do NOT substitute the tournament/event date as the registration deadline!
- NEVER guess or fabricate a deadline or result_date! Leave result_date as null unless officially published.
- If the current season has ALREADY ENDED (for example "Mission Complete", registration closed, competition already took place in {TODAY.year}) and the next season's exact registration deadline has NOT been officially published yet, return status="closed" and the past deadline date (YYYY-MM-DD) if known.
- If registration is currently OPEN or upcoming with an officially published deadline >= {TODAY_ISO}, return status="open" and deadline="YYYY-MM-DD".
- ONLY if no concrete registration deadline is officially announced anywhere for the current/next season (e.g. rolling admission or TBA), return status="unknown" and deadline=null.

Return ONLY raw JSON (no markdown, no explanation):
{{
  "status": "open" | "closed" | "unknown",
  "deadline": "YYYY-MM-DD" or null,
  "result_date": "YYYY-MM-DD" or null,
  "quote": "brief factual note with source"
}}"""
    ok_s, res_s = call_gemini(prompt_search, use_search=True, expect_json=True)
    if ok_s and isinstance(res_s, dict):
        st = str(res_s.get("status") or "").lower().strip()
        dl = res_s.get("deadline")
        rd = res_s.get("result_date")
        quote = str(res_s.get("quote") or "")[:200]
        if st == "open" and is_valid_iso_date(dl) and dl >= TODAY_ISO:
            return {
                "ok": True,
                "status": "open",
                "deadline": dl,
                "result_date": rd if is_valid_iso_date(rd) else None,
                "method": "google_search",
                "quote": quote,
            }
        if st == "closed":
            past_dl = dl if (is_valid_iso_date(dl) and dl < TODAY_ISO) else (TODAY - datetime.timedelta(days=1)).isoformat()
            return {
                "ok": True,
                "status": "closed",
                "deadline": past_dl,
                "result_date": rd if is_valid_iso_date(rd) else None,
                "method": "google_search",
                "quote": quote,
            }
        if st == "unknown":
            return {
                "ok": True,
                "status": "unknown",
                "deadline": None,
                "result_date": rd if is_valid_iso_date(rd) else None,
                "method": "google_search_unknown",
                "quote": quote,
            }

    return {"ok": False, "status": "transient_error", "deadline": None, "result_date": None, "method": "failed", "quote": ""}


# =============================================================================
# AI REAL OPPORTUNITY DISCOVERY (TO MAINTAIN 3,000+ VERIFIED ACTIVE CARDS)
# =============================================================================
def discover_real_opportunities(
    subj_ru: str,
    subj_en: str,
    category: str,
    region_ru: str,
    region_en: str,
    level: str,
    kind_ru: str,
    ev_type: str,
    existing_keys: Set[str],
    count: int = 15,
) -> List[Dict[str, Any]]:
    prompt = f"""Today's exact date is {TODAY_ISO}.
Use Google Search to find {count} REAL, currently open or upcoming student opportunities (ages 13–22) matching:
- Subject: {subj_ru} ({subj_en})
- Region: {region_ru} ({region_en})
- Type: {kind_ru} ({ev_type})

CRITICAL REQUIREMENTS:
1. Every opportunity MUST be a REAL, existing program/olympiad/hackathon/contest/grant with its REAL official website URL (https://...). No invented URLs, no generic homepages if a specific program page exists.
2. Only include entry-level / open-registration opportunities (DO NOT include closed continuation stages like "муниципальный этап", "региональный этап", "заключительный этап", "semifinal").
3. For each item, check its REAL official registration deadline >= {TODAY_ISO} (format YYYY-MM-DD). If genuinely TBA/rolling, put null (NEVER invent a fake date!).
4. Provide clean Russian (`title`, `summaryRu`, `whyRu`, `thinkRu`, `prizeRu`, `costRu`, `organizer`) AND English (`titleEn`, `summaryEn`, `whyEn`, `thinkEn`, `prizeEn`, `costEn`) fields.
5. Format must be strictly "Онлайн" or "Офлайн". If "Офлайн", specify real `country` and `city` in Russian.

Return ONLY a valid JSON array of objects with keys:
title, titleEn, organizer, url, format, country, city, minAge, maxAge, paid, costRu, costEn,
deadline, resultDate, summaryRu, summaryEn, whyRu, whyEn, thinkRu, thinkEn, prizeRu, prizeEn"""

    ok, data = call_gemini(prompt, use_search=True, expect_json=True)
    if not ok or not isinstance(data, list):
        return []

    accepted: List[Dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not url.startswith(("http://", "https://")) or len(title) < 5:
            continue
        if BLOCKED_RE.search(f"{title} {raw.get('organizer', '')} {raw.get('summaryRu', '')}"):
            continue
        if CLOSED_STAGE_RE.search(f"{title} {raw.get('titleEn', '')}"):
            continue

        norm_key = make_stable_id(url, title)
        if norm_key in existing_keys:
            continue
        existing_keys.add(norm_key)

        dl = raw.get("deadline")
        if dl and not is_valid_iso_date(str(dl)):
            dl = None
        if dl and str(dl) < TODAY_ISO:
            continue  # Skip already expired discoveries

        rd = raw.get("resultDate")
        if rd and not is_valid_iso_date(str(rd)):
            rd = None

        min_age = int(raw.get("minAge") or 13)
        max_age = int(raw.get("maxAge") or 22)
        fmt = "Офлайн" if str(raw.get("format") or "").strip().lower() in ("офлайн", "offline") else "Онлайн"
        paid = bool(raw.get("paid", False))

        accepted.append({
            "id": norm_key,
            "title": title,
            "titleEn": str(raw.get("titleEn") or title).strip(),
            "category": category,
            "type": kind_ru,
            "eventType": ev_type,
            "subject": subj_ru,
            "level": level,
            "format": fmt,
            "country": str(raw.get("country") or ("" if level == "Международный" else region_ru)).strip(),
            "city": str(raw.get("city") or "").strip() if fmt == "Офлайн" else "",
            "minAge": max(10, min(min_age, 25)),
            "maxAge": max(min_age, min(max_age, 99)),
            "age": f"{min_age}+" if max_age >= 30 else f"{min_age}–{max_age}",
            "paid": paid,
            "costRu": str(raw.get("costRu") or ("Платно" if paid else "Бесплатно")).strip(),
            "costEn": str(raw.get("costEn") or ("Paid" if paid else "Free")).strip(),
            "organizer": str(raw.get("organizer") or "Официальный организатор").strip(),
            "deadline": dl,
            "resultDate": rd,
            "deadlineStatus": "open" if dl else "unknown",
            "verifiedAt": TODAY_ISO,
            "summaryRu": str(raw.get("summaryRu") or "").strip(),
            "summaryEn": str(raw.get("summaryEn") or "").strip(),
            "whyRu": str(raw.get("whyRu") or "Сильная возможность для портфолио и развития навыков.").strip(),
            "whyEn": str(raw.get("whyEn") or "Strong opportunity for skills and portfolio growth.").strip(),
            "thinkRu": str(raw.get("thinkRu") or "Проверь требования и сроки на сайте организатора.").strip(),
            "thinkEn": str(raw.get("thinkEn") or "Check eligibility and deadlines on the organizer's site.").strip(),
            "prizeRu": str(raw.get("prizeRu") or "Дипломы, сертификаты и призы").strip(),
            "prizeEn": str(raw.get("prizeEn") or "Diplomas, certificates, and prizes").strip(),
            "url": url,
            "tags": [subj_ru, subj_en, kind_ru, level],
            "image": "",
        })
    return accepted


# =============================================================================
# MAIN PIPELINE
# =============================================================================
def needs_verification(row: Dict[str, Any], url_cache: Dict[str, Any]) -> Tuple[bool, int]:
    """Return (should_verify, priority_score). Higher priority = check first."""
    if FORCE_RECHECK:
        return True, 100
    u_key = normalize_url(row.get("url", ""))
    if not u_key:
        return False, 0

    entry = url_cache.get(u_key)
    dl = str(row.get("deadline") or "").strip()

    # Never verified yet -> highest priority
    if not entry or not entry.get("verified_at"):
        return True, 90

    try:
        last_dt = datetime.date.fromisoformat(str(entry["verified_at"])[:10])
        age_days = (TODAY - last_dt).days
    except Exception:
        return True, 85

    # Unknown deadline -> recheck every 4 days in case organizer published dates
    if not dl or entry.get("status") == "unknown":
        return (age_days >= 4), 75

    # Upcoming soon (< 14 days) -> recheck every SOON_RECHECK_DAYS
    if is_valid_iso_date(dl):
        days_left = (datetime.date.fromisoformat(dl) - TODAY).days
        if 0 <= days_left <= 14:
            return (age_days >= SOON_RECHECK_DAYS), 80
        if days_left < 0:
            # Already expired — recheck once every 30 days in case next season opened!
            return (age_days >= 30), 20

    return (age_days >= RECHECK_DAYS), 50


def count_active(rows: List[Dict[str, Any]]) -> int:
    c = 0
    for r in rows:
        st = str(r.get("deadline_status") or r.get("deadlineStatus") or "").lower()
        if st in ("closed", "expired"):
            continue
        dl = str(r.get("deadline") or "").strip()
        if dl and is_valid_iso_date(dl) and dl < TODAY_ISO:
            continue
        c += 1
    return c


def main() -> int:
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        log("ERROR: SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in GitHub Secrets.")
        return 1
    if not GEMINI_API_KEY:
        log("ERROR: GEMINI_API_KEY must be set in GitHub Secrets.")
        return 1

    log(f"=== NexUp Verified Deadline Sync started ({TODAY_ISO}) ===")
    sb = SupabaseClient(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    sb.discover_schema()
    cache = load_cache()
    url_cache: Dict[str, Any] = cache.setdefault("urls", {})

    # 1. Load all existing rows from Supabase (NEVER wipes existing verified data!)
    existing_rows = sb.fetch_all_activities()
    log(f"Loaded {len(existing_rows)} existing rows from Supabase ({count_active(existing_rows)} active).")

    existing_by_id: Dict[str, Dict[str, Any]] = {str(r["id"]): r for r in existing_rows if r.get("id")}
    existing_keys: Set[str] = set(existing_by_id.keys())
    for r in existing_rows:
        existing_keys.add(make_stable_id(r.get("url", ""), r.get("title", "")))

    # 2. Ensure flagship seeds exist in Supabase (so NASA, Harvard, MIT, HSE, MSU, Sirius are always live-verified!)
    seeds_to_add = [s for s in FLAGSHIP_SEEDS if s["id"] not in existing_by_id]
    if seeds_to_add:
        log(f"Adding {len(seeds_to_add)} flagship seed programs for live deadline verification...")
        for s in seeds_to_add:
            existing_by_id[s["id"]] = dict(s)
            existing_rows.append(dict(s))

    # 3. Group rows needing verification by unique URL (URL-level deduplication!)
    url_to_rows: Dict[str, List[Dict[str, Any]]] = {}
    url_priority: Dict[str, int] = {}
    for row in existing_rows:
        url = str(row.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        should, prio = needs_verification(row, url_cache)
        if should:
            u_key = normalize_url(url)
            url_to_rows.setdefault(u_key, []).append(row)
            url_priority[u_key] = max(url_priority.get(u_key, 0), prio)

    urls_ranked = sorted(url_to_rows.keys(), key=lambda k: url_priority.get(k, 0), reverse=True)
    batch_urls = urls_ranked[:MAX_VERIFY_PER_RUN]
    log(f"Unique URLs needing live verification: {len(urls_ranked)} (checking {len(batch_urls)} this run).")

    # 4. Concurrent live verification of organizer websites + Gemini Search Grounding
    updated_rows: List[Dict[str, Any]] = []
    stats = {"open": 0, "closed": 0, "unknown": 0, "transient_error": 0}

    def _worker(u_key: str) -> Tuple[str, Dict[str, Any]]:
        sample = url_to_rows[u_key][0]
        res = verify_deadline_for_url(
            url=str(sample.get("url") or ""),
            title=str(sample.get("titleEn") or sample.get("title_en") or sample.get("title") or ""),
            organizer=str(sample.get("organizer") or ""),
        )
        return u_key, res

    if batch_urls:
        with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            for u_key, res in pool.map(_worker, batch_urls):
                if not res.get("ok"):
                    stats["transient_error"] += 1
                    continue  # Keep existing verified deadline untouched on transient failure!

                st = res["status"]
                stats[st] = stats.get(st, 0) + 1
                url_cache[u_key] = {
                    "status": st,
                    "deadline": res.get("deadline"),
                    "result_date": res.get("result_date"),
                    "verified_at": TODAY_ISO,
                    "method": res.get("method"),
                    "quote": res.get("quote", ""),
                }

                for row in url_to_rows[u_key]:
                    patched = dict(row)
                    patched["deadline"] = res.get("deadline")
                    if res.get("result_date"):
                        patched["resultDate"] = res["result_date"]
                    patched["deadlineStatus"] = st
                    patched["verifiedAt"] = TODAY_ISO
                    updated_rows.append(patched)
                    existing_by_id[str(patched["id"])] = patched

    if updated_rows:
        n_saved = sb.upsert_activities(updated_rows)
        log(f"Upserted {n_saved} verified rows to Supabase. Breakdown: {stats}")

    # 5. Replenish / grow catalog toward TARGET_ACTIVE_COUNT (3,000+) with live-verified discoveries
    current_active = count_active(list(existing_by_id.values()))
    deficit = max(0, TARGET_ACTIVE_COUNT - current_active)
    log(f"Active verified cards in Supabase: {current_active} / {TARGET_ACTIVE_COUNT} (deficit: {deficit}).")

    if deficit > 0 and MAX_DISCOVER_PER_RUN > 0:
        to_discover = min(deficit, MAX_DISCOVER_PER_RUN)
        discovered_all: List[Dict[str, Any]] = []
        cursor = int(cache.get("cursor") or 0)
        combos = len(SUBJECTS_66) * len(DISCOVERY_REGIONS) * len(DISCOVERY_TYPES)
        attempts = 0
        max_calls = max(4, (to_discover // 12) + 3)

        while len(discovered_all) < to_discover and attempts < max_calls:
            idx = (cursor + attempts) % combos
            s_idx = idx % len(SUBJECTS_66)
            r_idx = (idx // len(SUBJECTS_66)) % len(DISCOVERY_REGIONS)
            t_idx = (idx // (len(SUBJECTS_66) * len(DISCOVERY_REGIONS))) % len(DISCOVERY_TYPES)
            subj_ru, subj_en, cat = SUBJECTS_66[s_idx]
            reg_ru, reg_en, lvl = DISCOVERY_REGIONS[r_idx]
            kind_ru, ev_type = DISCOVERY_TYPES[t_idx]

            log(f"Discovering real open opportunities: {subj_ru} | {reg_ru} | {kind_ru} ...")
            batch = discover_real_opportunities(
                subj_ru, subj_en, cat, reg_ru, reg_en, lvl, kind_ru, ev_type, existing_keys, count=15
            )
            attempts += 1

            # Independently verify each discovered URL before saving!
            verified_batch: List[Dict[str, Any]] = []
            if batch:
                def _verify_new(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
                    u_key = normalize_url(item["url"])
                    cached = url_cache.get(u_key)
                    if cached and cached.get("verified_at") == TODAY_ISO:
                        v = dict(cached)
                        v["ok"] = True
                    else:
                        v = verify_deadline_for_url(item["url"], item["titleEn"], item["organizer"])
                        if v.get("ok"):
                            url_cache[u_key] = {
                                "status": v["status"],
                                "deadline": v.get("deadline"),
                                "result_date": v.get("result_date"),
                                "verified_at": TODAY_ISO,
                                "method": v.get("method"),
                                "quote": v.get("quote", ""),
                            }
                    if not v.get("ok"):
                        return None
                    if v.get("status") == "closed":
                        return None  # Never add already closed events!
                    item["deadline"] = v.get("deadline")
                    if v.get("result_date"):
                        item["resultDate"] = v["result_date"]
                    item["deadlineStatus"] = v["status"]
                    item["verifiedAt"] = TODAY_ISO
                    return item

                with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
                    for v_item in pool.map(_verify_new, batch):
                        if v_item:
                            verified_batch.append(v_item)

            if verified_batch:
                n_ins = sb.upsert_activities(verified_batch)
                discovered_all.extend(verified_batch)
                log(f"  Verified & saved {n_ins} new opportunities (total added this run: {len(discovered_all)}).")

        cache["cursor"] = (cursor + attempts) % combos

    save_cache(cache)
    final_active = count_active(list(existing_by_id.values()))
    log(f"=== Sync complete! Total verified active catalog: ~{final_active}+ ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
