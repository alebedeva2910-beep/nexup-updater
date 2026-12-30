#!/usr/bin/env python3
"""
NexUp v7 (100% FREE / $0 Edition) — Zero-Budget Verifier, Discovery & Covers
============================================================================
Runs completely free ($0/month) with ZERO paid Runware API dependency:
1. ZERO-TOKEN LOCAL VERIFIER FIRST: resolves HTTP 404/410, parked domains,
   rolling/year-round programs, and explicit registration deadlines via fast
   RU+EN regex before spending a single LLM token.
2. MULTI-PROVIDER FREE LLM CASCADE: automatically rotates across free-tier
   providers (no credit card needed):
     - Google AI Studio / Gemini Free Tier (GEMINI_API_KEY)
     - Groq Free Tier (GROQ_API_KEY)
     - OpenRouter Free Models Router `openrouter/free` (OPENROUTER_API_KEY)
     - GitHub Models Free Tier (built-in GITHUB_TOKEN with `models: read`)
     - Optional custom OpenAI-compatible endpoint (CUSTOM_LLM_*)
   If all LLM quotas are exhausted or no keys are set, gracefully falls back
   to local regex + cyclic deadline projection without crashing.
3. 100% FREE UNIQUE COVERS:
     - Reuses existing permanent Supabase Storage covers
     - Downloads & deduplicates official organizer og:image / twitter:image
     - Free Pexels API (PEXELS_API_KEY, 200 req/hr)
     - Optional free Pixabay API (PIXABAY_API_KEY)
     - Zero paid Runware image generation!
"""

import concurrent.futures
import datetime
import hashlib
import io
import ipaddress
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import uuid
import warnings
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    from PIL import Image as PILImage, ImageOps as PILImageOps
except ImportError:
    PILImage = None
    PILImageOps = None

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# =============================================================================
# CONFIGURATION (100% FREE TIER — GitHub Secrets / Environment Variables)
# =============================================================================
RUN_START_TS = time.time()
CACHE_SCHEMA_VER = 5

# Free LLM providers (add any 1 or more to GitHub Secrets — all have $0 free tiers!)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
SAMBANOVA_API_KEY = os.environ.get("SAMBANOVA_API_KEY", "").strip()
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
CUSTOM_LLM_BASE_URL = os.environ.get("CUSTOM_LLM_BASE_URL", "").strip().rstrip("/")
CUSTOM_LLM_API_KEY = os.environ.get("CUSTOM_LLM_API_KEY", "").strip()
CUSTOM_LLM_MODEL = os.environ.get("CUSTOM_LLM_MODEL", "").strip()

# Free Cover APIs (zero paid Runware!)
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "").strip()

# Supabase (Free Tier)
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = (
    os.environ.get("SUPABASE_SERVICE_KEY", "")
    or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    or os.environ.get("SUPABASE_KEY", "")
).strip()

COVERS_BUCKET = os.environ.get("COVERS_BUCKET", "covers").strip()
TARGET_ACTIVE_COUNT = int(os.environ.get("TARGET_ACTIVE_COUNT", "3000"))
MAX_VERIFY_PER_RUN = int(os.environ.get("MAX_VERIFY_PER_RUN", "250"))
MAX_DISCOVER_PER_RUN = int(os.environ.get("MAX_DISCOVER_PER_RUN", "120"))
MAX_COVERS_PER_RUN = int(os.environ.get("MAX_COVERS_PER_RUN", "600"))
MAX_RUN_MINUTES = int(os.environ.get("MAX_RUN_MINUTES", "45"))
VERIFY_BATCH_SIZE = int(os.environ.get("VERIFY_BATCH_SIZE", "15"))
RECHECK_DAYS = int(os.environ.get("RECHECK_DAYS", "21"))
CYCLIC_RECHECK_DAYS = int(os.environ.get("CYCLIC_RECHECK_DAYS", "90"))
SOON_RECHECK_DAYS = int(os.environ.get("SOON_RECHECK_DAYS", "7"))
FORCE_RECHECK = os.environ.get("FORCE_RECHECK", "").strip().lower() in ("1", "true", "yes")
FORCE_REGEN_COVERS = os.environ.get("FORCE_REGEN_COVERS", "").strip().lower() in ("1", "true", "yes")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "14"))
LLM_CONCURRENCY = int(os.environ.get("LLM_CONCURRENCY", "1"))
COVER_CONCURRENCY = int(os.environ.get("COVER_CONCURRENCY", "8"))
LLM_MIN_INTERVAL = float(os.environ.get("LLM_MIN_INTERVAL", "2.2"))
CACHE_FILE = os.environ.get("VERIFICATION_CACHE_FILE", "verification_cache.json")


def build_free_llm_endpoints() -> List[Dict[str, Any]]:
    """Build prioritized list of 100% free OpenAI-compatible LLM endpoints."""
    specs: List[Dict[str, Any]] = []
    if GEMINI_API_KEY:
        for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite"):
            specs.append({
                "id": f"gemini:{m}",
                "provider": "gemini",
                "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                "api_key": GEMINI_API_KEY,
                "model": m,
                "extra_headers": {},
            })
    if GROQ_API_KEY:
        for m in ("llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"):
            specs.append({
                "id": f"groq:{m}",
                "provider": "groq",
                "url": "https://api.groq.com/openai/v1/chat/completions",
                "api_key": GROQ_API_KEY,
                "model": m,
                "extra_headers": {},
            })
    if SAMBANOVA_API_KEY:
        for m in ("Meta-Llama-3.3-70B-Instruct", "gpt-oss-120b"):
            specs.append({
                "id": f"sambanova:{m}",
                "provider": "sambanova",
                "url": "https://api.sambanova.ai/v1/chat/completions",
                "api_key": SAMBANOVA_API_KEY,
                "model": m,
                "extra_headers": {},
            })
    if NVIDIA_API_KEY:
        for m in ("meta/llama-3.3-70b-instruct", "qwen/qwen2.5-72b-instruct"):
            specs.append({
                "id": f"nvidia:{m}",
                "provider": "nvidia",
                "url": "https://integrate.api.nvidia.com/v1/chat/completions",
                "api_key": NVIDIA_API_KEY,
                "model": m,
                "extra_headers": {},
            })
    if OPENROUTER_API_KEY:
        specs.append({
            "id": "openrouter:openrouter/free",
            "provider": "openrouter",
            "url": "https://openrouter.ai/api/v1/chat/completions",
            "api_key": OPENROUTER_API_KEY,
            "model": "openrouter/free",
            "extra_headers": {
                "HTTP-Referer": "https://nexup.tech",
                "X-Title": "NexUp Free Sync",
            },
        })
    if GITHUB_TOKEN:
        specs.append({
            "id": "github:openai/gpt-4o-mini",
            "provider": "github",
            "url": "https://models.github.ai/inference/chat/completions",
            "api_key": GITHUB_TOKEN,
            "model": "openai/gpt-4o-mini",
            "extra_headers": {},
        })
    if CUSTOM_LLM_BASE_URL and CUSTOM_LLM_API_KEY and CUSTOM_LLM_MODEL:
        ep = CUSTOM_LLM_BASE_URL if CUSTOM_LLM_BASE_URL.endswith("/chat/completions") else f"{CUSTOM_LLM_BASE_URL}/chat/completions"
        specs.append({
            "id": f"custom:{CUSTOM_LLM_MODEL}",
            "provider": "custom",
            "url": ep,
            "api_key": CUSTOM_LLM_API_KEY,
            "model": CUSTOM_LLM_MODEL,
            "extra_headers": {},
        })
    return specs


FREE_LLM_ENDPOINTS = build_free_llm_endpoints()

_LLM_LOCK = threading.Lock()
_LLM_SEM = threading.Semaphore(LLM_CONCURRENCY)
_LLM_LOCAL = threading.local()
_LAST_LLM_TS = 0.0
_LLM_COOLDOWN_UNTIL: Dict[str, float] = {}
_LLM_DISABLED: Set[str] = set()
_ALL_LLM_EXHAUSTED = False
_COVER_LOCK = threading.Lock()
_PEXELS_POOL_CACHE: Dict[str, List[Tuple[str, str]]] = {}
_PIXABAY_POOL_CACHE: Dict[str, List[Tuple[str, str]]] = {}
_COMMONS_POOL_CACHE: Dict[str, List[Tuple[str, str]]] = {}
_BING_IMG_POOL_CACHE: Dict[str, List[str]] = {}
_OPENVERSE_POOL_CACHE: Dict[str, List[Tuple[str, str]]] = {}
_BING_IMG_LOCK = threading.Lock()
_LAST_BING_IMG_TS = 0.0
_OPENVERSE_LOCK = threading.Lock()
_LAST_OPENVERSE_TS = 0.0
_SEARCH_LOCK = threading.Lock()
_LAST_SEARCH_TS = 0.0

TODAY = datetime.datetime.now(datetime.timezone.utc).date()
TODAY_ISO = TODAY.isoformat()

RU_MONTHS_SHORT = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]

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
    r"submissions?\s+(open|close|due)|applications?\s+(open|close|closed)|"
    r"дедлайн|при[её]м\s+заявок|регистрац|срок[иа]?|график|этап|завершен|закрыт|"
    r"202[5-9]|january|february|march|april|may|june|july|august|september|october|november|december|"
    r"январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)",
    re.IGNORECASE,
)

BLOCKED_RE = re.compile(
    r"(движение\s+первых|рддм|юнарми|молодая\s+гвардия|nsfw|porn|casino|казино|ставки)",
    re.IGNORECASE,
)

DEAD_OR_PARKED_RE = re.compile(
    r"(domain\s+(name\s+)?is\s+for\s+sale|is\s+for\s+sale|godaddy,\s*llc|"
    r"page\s+not\s+found|404\s+not\s+found|error\s+code\s+52[0-9]|"
    r"online\s+pokies|real\s+money\s+casino|under\s+construction|"
    r"website\s+expired|buy\s+this\s+domain)",
    re.IGNORECASE,
)

CLOSED_STAGE_RE = re.compile(
    r"(муниципальн\w+\s+этап|региональн\w+\s+этап|заключител\w+\s+этап|"
    r"финальн\w+\s+этап|полуфинал|суперфинал|второй\s+(тур|этап)|"
    r"2[\-\s]?(й|ой)?\s*(этап|тур)|3[\-\s]?(й|ий)?\s*(этап|тур)|"
    r"municipal\s+stage|regional\s+stage|final\s+stage|semifinal|stage\s*2|round\s*2)",
    re.IGNORECASE,
)

BAD_IMAGE_URL_RE = re.compile(
    r"(wikimedia\.org|wikipedia\.org|wp\.com/mshots|wordpress\.com|thum\.io|"
    r"1x1|spacer|pixel|blank\.gif|mc\.yandex|doubleclick|googletagmanager|gravatar|"
    r"cookie|consent|gdpr|spinner|loader|placeholder|"
    r"apple-touch|site-icon|cropped-|favicon|logo|emblem|crest|seal|brand|symbol|"
    r"avatar|badge|icon|default-og|og-logo|social-share|share-img|no-image|noimage|"
    r"\.svg(\?|$)|\.ico(\?|$)|\.gif(\?|$))",
    re.IGNORECASE,
)

WATERMARK_STOCK_RE = re.compile(
    r"(shutterstock|istockphoto|gettyimages|dreamstime|123rf|alamy|depositphotos|"
    r"vecteezy|freepik|stock\.adobe|bigstockphoto|canstockphoto|pond5|agefotostock|"
    r"colourbox|megapixl|yayimages|featurepics|clipart|vectorstock|pngtree|pngwing|"
    r"cleanpng|kissclipart|kindpng|vhv\.rs|pngitem|pinpng|favpng|seekpng|"
    r"ytimg\.com|twimg\.com/profile|googleusercontent\.com/a/|gravatar\.com|"
    r"tiktokcdn|fbcdn\.net.*_n\.jpg.*stp=c)",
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

# Balanced regions — rotated on EVERY single discovery call (no Moscow overload!)
DISCOVERY_REGIONS = [
    ("Международный онлайн", "Global Online (Open Worldwide)", "Международный"),
    ("Россия — регионы (Казань, Новосибирск, Екатеринбург, Нижний Новгород, Томск, Сочи, Самара, Уфа, Владивосток)", "Russia Regional Cities (NOT Moscow)", "Городской"),
    ("Казахстан", "Kazakhstan (Astana, Almaty, Shymkent & National)", "Национальный"),
    ("Украина", "Ukraine (Kyiv, Lviv, Kharkiv, Odesa & National)", "Национальный"),
    ("США и Европа (международные)", "USA & Europe International Programs Open Worldwide", "Международный"),
    ("Россия", "Russia All-Russian & University Online Programs", "Национальный"),
    ("Россия — Санкт-Петербург и Москва", "Saint Petersburg & Moscow Offline/Hybrid", "Городской"),
]

DISCOVERY_TYPES = [
    ("Олимпиада", "Олимпиады и соревнования"),
    ("Исследование", "Исследования и лаборатории"),
    ("Хакатон", "Хакатоны и командные проекты"),
    ("Конкурс", "Конкурсы и проекты"),
    ("Программа", "Образовательные программы"),
]

# Flagship Real Seeds (online events cleanly have city="" so they don't skew Moscow)
FLAGSHIP_SEEDS = [
    {"id": "act-global-1", "title": "Математический турнир Гарварда и MIT (HMMT)", "titleEn": "Harvard-MIT Mathematics Tournament (HMMT)", "type": "Олимпиада", "subject": "Математика", "category": "STEM", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Кембридж (США)", "organizer": "Гарвардский университет и MIT", "url": "https://www.hmmt.co/"},
    {"id": "act-global-2", "title": "Конкурс академических статей Гарварда (Harvard International Review)", "titleEn": "Harvard International Review Academic Writing Contest", "type": "Конкурс", "subject": "Научное письмо", "category": "Humanities", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Гарвардский университет", "url": "https://hir.harvard.edu/contest/"},
    {"id": "act-global-5", "title": "Математический лагерь Стэнфордского университета (SUMaC)", "titleEn": "Stanford University Mathematics Camp (SUMaC)", "type": "Программа", "subject": "Математика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Стэнфордский университет", "url": "https://sumac.spcs.stanford.edu/"},
    {"id": "act-global-8", "title": "Научно-исследовательский институт MIT (RSI)", "titleEn": "MIT Research Science Institute (RSI)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Кембридж (США)", "organizer": "MIT", "url": "https://www.cee.org/programs/research-science-institute"},
    {"id": "act-global-9", "title": "Программа грантов MIT THINK", "titleEn": "MIT THINK Scholars Program", "type": "Конкурс", "subject": "Инженерия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "MIT", "url": "https://think.mit.edu/"},
    {"id": "act-global-11", "title": "Международная программа Йельского университета (YYGS)", "titleEn": "Yale Young Global Scholars (YYGS)", "type": "Программа", "subject": "Междисциплинарное", "category": "Social Sciences", "level": "Международный", "format": "Офлайн", "country": "США", "city": "Нью-Хейвен", "organizer": "Йельский университет", "url": "https://globalscholars.yale.edu/"},
    {"id": "act-global-20", "title": "Международная онлайн-олимпиада по физике PhysicsBowl (США)", "titleEn": "AAPT PhysicsBowl International Competition", "type": "Олимпиада", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "AAPT", "url": "https://www.aapt.org/Programs/PhysicsBowl/"},
    {"id": "act-global-21", "title": "Международный конкурс научных видео Breakthrough Junior Challenge", "titleEn": "Breakthrough Junior Challenge", "type": "Конкурс", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Breakthrough Prize Foundation", "url": "https://breakthroughjuniorchallenge.org/"},
    {"id": "act-global-22", "title": "Олимпиада по информатике США (USACO)", "titleEn": "USA Computing Olympiad (USACO)", "type": "Олимпиада", "subject": "Информатика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "USACO", "url": "https://usaco.org/"},
    {"id": "act-global-23", "title": "Международный турнир по кибербезопасности picoCTF (Карнеги-Меллон)", "titleEn": "Carnegie Mellon University picoCTF", "type": "Хакатон", "subject": "Кибербезопасность", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Университет Карнеги-Меллон", "url": "https://picoctf.org/"},
    {"id": "act-global-24", "title": "Международный космический хакатон NASA Space Apps", "titleEn": "NASA International Space Apps Challenge", "type": "Хакатон", "subject": "Астрономия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "NASA", "url": "https://www.spaceappschallenge.org/"},
    {"id": "act-global-25", "title": "Международный конкурс эссе Института Джона Локка (Оксфорд)", "titleEn": "John Locke Institute Global Essay Prize", "type": "Конкурс", "subject": "Философия", "category": "Humanities", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "John Locke Institute", "url": "https://www.johnlockeinstitute.com/essay-competition"},
    {"id": "act-global-29", "title": "Эксперимент на ускорителе ЦЕРН для школьников (Beamline for Schools)", "titleEn": "CERN Beamline for Schools (BL4S)", "type": "Исследование", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "CERN", "url": "https://beamlineforschools.cern/"},
    {"id": "act-global-38", "title": "Международная олимпиада по климату ClimateScience", "titleEn": "ClimateScience Olympiad", "type": "Олимпиада", "subject": "Климатология", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "ClimateScience", "url": "https://climatescience.org/olympiad"},
    {"id": "act-global-53", "title": "Международный конкурс школьного предпринимательства Diamond Challenge", "titleEn": "Diamond Challenge Youth Entrepreneurship Competition", "type": "Конкурс", "subject": "Предпринимательство", "category": "Business", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "University of Delaware", "url": "https://diamondchallenge.org/"},
    {"id": "act-global-60", "title": "Международный математический вызов IYMC", "titleEn": "International Youth Math Challenge (IYMC)", "type": "Олимпиада", "subject": "Математика", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "IYMC", "url": "https://iymc.info/en/"},
    {"id": "act-global-61", "title": "Международный конкурс по астрономии и астрофизике IAAC", "titleEn": "International Astronomy and Astrophysics Competition (IAAC)", "type": "Олимпиада", "subject": "Астрономия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "IAAC", "url": "https://iaac.space/en/"},
    {"id": "act-global-62", "title": "Международный IT-конкурс для девушек Technovation Girls", "titleEn": "Technovation Girls Global Tech Challenge", "type": "Хакатон", "subject": "Программирование", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Technovation", "url": "https://technovationchallenge.org/"},
    {"id": "act-global-63", "title": "Международный инженерно-предпринимательский конкурс Conrad Challenge", "titleEn": "Conrad Challenge Innovation Competition", "type": "Конкурс", "subject": "Инженерия", "category": "STEM", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "organizer": "Conrad Foundation", "url": "https://www.conradchallenge.org/"},
    {"id": "act-cross-2", "title": "Всероссийский конкурс научно-исследовательских работ «Высший пилотаж»", "titleEn": "Higher Flight National Student Research Contest (HSE)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "НИУ ВШЭ", "url": "https://olymp.hse.ru/projects"},
    {"id": "act-cross-3", "title": "Всероссийский конкурс научно-технологических проектов «Большие вызовы»", "titleEn": "Big Challenges Project Contest (Sirius)", "type": "Исследование", "subject": "Междисциплинарное", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "Образовательный центр «Сириус»", "url": "https://konkurs.sochisirius.ru"},
    {"id": "act-ru-1", "title": "Всероссийская олимпиада школьников «Высшая проба»", "titleEn": "HSE Higher Probe Olympiad", "type": "Олимпиада", "subject": "Экономика", "category": "Social Sciences", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "НИУ ВШЭ", "url": "https://olymp.hse.ru/mmo/"},
    {"id": "act-ru-2", "title": "Олимпиада школьников «Ломоносов» (МГУ)", "titleEn": "Lomonosov Olympiad (MSU)", "type": "Олимпиада", "subject": "Физика", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "МГУ имени М.В. Ломоносова", "url": "https://olymp.msu.ru/"},
    {"id": "act-ru-3", "title": "Олимпиада школьников «Покори Воробьёвы горы!»", "titleEn": "Conquer Sparrow Hills Olympiad (MSU)", "type": "Олимпиада", "subject": "История", "category": "Humanities", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "МГУ имени М.В. Ломоносова", "url": "https://pvg.mk.ru/"},
    {"id": "act-ru-4", "title": "Олимпиада «Физтех» по физике и математике (МФТИ)", "titleEn": "Phystech Olympiad (MIPT)", "type": "Олимпиада", "subject": "Математика", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "МФТИ", "url": "https://olymp-online.mipt.ru/"},
    {"id": "act-ru-5", "title": "Национальная технологическая олимпиада (НТО)", "titleEn": "National Technological Olympiad (NTO)", "type": "Хакатон", "subject": "Искусственный интеллект", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "НТО", "url": "https://ntcontest.ru/"},
    {"id": "act-ru-6", "title": "Открытая олимпиада школьников ИТМО", "titleEn": "ITMO Open Olympiad", "type": "Олимпиада", "subject": "Информатика", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "Университет ИТМО", "url": "https://olymp.itmo.ru/"},
    {"id": "act-ru-7", "title": "Олимпиада школьников СПбГУ", "titleEn": "SPbU School Olympiad", "type": "Олимпиада", "subject": "Юриспруденция", "category": "Social Sciences", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "СПбГУ", "url": "https://olympiada.spbu.ru/"},
    {"id": "act-ru-8", "title": "Всесибирская открытая олимпиада школьников (НГУ)", "titleEn": "All-Siberian Open Olympiad (NSU)", "type": "Олимпиада", "subject": "Химия", "category": "STEM", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Новосибирск", "organizer": "НГУ", "url": "https://sesc.nsu.ru/olymp-vsesib/"},
    {"id": "act-ru-9", "title": "Московская олимпиада школьников (МОШ)", "titleEn": "Moscow School Olympiad", "type": "Олимпиада", "subject": "Астрономия", "category": "STEM", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Москва", "organizer": "ЦПМ Москвы", "url": "https://mos.olimpiada.ru/"},
    {"id": "act-ru-10", "title": "Олимпиада по программированию «Технокубок»", "titleEn": "Technocup Programming Olympiad", "type": "Олимпиада", "subject": "Программирование", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "VK / МГТУ / МФТИ", "url": "https://technocup.mail.ru/"},
    {"id": "act-ru-11", "title": "Олимпиада школьников «Шаг в будущее» (МГТУ им. Баумана)", "titleEn": "Step into the Future Engineering Olympiad", "type": "Исследование", "subject": "Инженерия", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "organizer": "МГТУ им. Н.Э. Баумана", "url": "https://olymp.bmstu.ru/"},
    {"id": "act-kz-1", "title": "Республиканские олимпиады и конкурсы РНПЦ «Дарын»", "titleEn": "Daryn Republican Olympiads (Kazakhstan)", "type": "Олимпиада", "subject": "Математика", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Казахстан", "city": "", "organizer": "РНПЦ «Дарын»", "url": "https://daryn.kz/"},
    {"id": "act-kz-2", "title": "Международная Жаутыковская олимпиада (IZhO, Алматы)", "titleEn": "International Zhautykov Olympiad (IZhO)", "type": "Олимпиада", "subject": "Физика", "category": "STEM", "level": "Международный", "format": "Офлайн", "country": "Казахстан", "city": "Алматы", "organizer": "РФМШ / Дарын", "url": "https://izho.kz/"},
    {"id": "act-kz-3", "title": "Олимпиады и хакатоны Astana Hub", "titleEn": "Astana Hub Tech Contests & Hackathons", "type": "Хакатон", "subject": "Предпринимательство", "category": "Business", "level": "Национальный", "format": "Онлайн", "country": "Казахстан", "city": "", "organizer": "Astana Hub", "url": "https://astanahub.com/ru/"},
    {"id": "act-ua-1", "title": "Всеукраинский конкурс-защита научных работ МАН Украины", "titleEn": "Junior Academy of Sciences of Ukraine Research Contest", "type": "Исследование", "subject": "Биология", "category": "STEM", "level": "Национальный", "format": "Онлайн", "country": "Украина", "city": "", "organizer": "МАН Украины", "url": "https://man.gov.ua/competitions"},
]


# =============================================================================
# UTILITIES & TIME BUDGET
# =============================================================================
def elapsed_minutes() -> float:
    return (time.time() - RUN_START_TS) / 60.0


def time_budget_exceeded(reserve_minutes: float = 4.0) -> bool:
    return elapsed_minutes() >= max(5.0, MAX_RUN_MINUTES - reserve_minutes)


def log(msg: str) -> None:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")
    el = int(time.time() - RUN_START_TS)
    print(f"[{ts} | {el // 60}m{el % 60:02d}s] {msg}", flush=True)


def is_safe_public_url(url: str) -> bool:
    """Prevent SSRF: allow only http/https URLs pointing to public, non-private hosts."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")) or len(u) > 2048:
        return False
    try:
        parsed = urllib.parse.urlsplit(u)
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith((".local", ".internal")):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def strip_www(netloc: str) -> str:
    return re.sub(r"^www\.", "", (netloc or "").lower())


def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.IGNORECASE):
        u = "https://" + u
    try:
        p = urllib.parse.urlsplit(u)
        host = strip_www(p.netloc)
        path = p.path.rstrip("/")
        return f"{host}{path}"
    except Exception:
        return u.lower().rstrip("/")


def normalize_title_key(title: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", str(title or "").lower())[:70]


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


def shift_date_to_upcoming_cycle(iso_date: str) -> Optional[str]:
    """Shift a past ISO date forward by whole years until >= TODAY_ISO (handles Feb 29 safely)."""
    if not is_valid_iso_date(iso_date):
        return None
    try:
        d = datetime.date.fromisoformat(iso_date[:10])
        while d < TODAY:
            next_y = d.year + 1
            try:
                d = d.replace(year=next_y)
            except ValueError:
                d = datetime.date(next_y, 2, 28)
        return d.isoformat()
    except Exception:
        return None


def format_ru_projected_label(iso_date: Optional[str]) -> str:
    if iso_date and is_valid_iso_date(iso_date):
        try:
            d = datetime.date.fromisoformat(iso_date[:10])
            return f"~{d.day} {RU_MONTHS_SHORT[d.month - 1]} (ожидается)"
        except Exception:
            pass
    return "Ежегодно (ожидается)"


def make_stable_id(url: str, title: str) -> str:
    key = f"{normalize_url(url)}|{normalize_title_key(title)[:60]}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"live_{digest}"


def safe_storage_filename(act_id: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(act_id or "card"))[:80]
    return f"{clean}.webp"


def is_permanent_nexup_cover(url: str) -> bool:
    u = (url or "").strip()
    if not u:
        return False
    return f"/storage/v1/object/public/{COVERS_BUCKET}/" in u


def is_good_official_image_url(url: str) -> bool:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    if BAD_IMAGE_URL_RE.search(u):
        return False
    return True


def load_cache() -> Dict[str, Any]:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("urls", {})
                    data.setdefault("covers", {})
                    data.setdefault("used_og_urls", [])
                    data.setdefault("used_pexels_ids", [])
                    data.setdefault("used_pixabay_ids", [])
                    data.setdefault("used_commons_ids", [])
                    data.setdefault("used_bing_urls", [])
                    data.setdefault("used_openverse_ids", [])
                    data.setdefault("used_img_hashes", [])
                    data.setdefault("cursor", 0)
                    return data
        except Exception as exc:
            log(f"Warning: could not read {CACHE_FILE}: {exc}")
    return {
        "urls": {}, "covers": {}, "used_og_urls": [], "used_pexels_ids": [],
        "used_pixabay_ids": [], "used_commons_ids": [], "used_bing_urls": [],
        "used_openverse_ids": [], "used_img_hashes": [], "cursor": 0,
    }


def save_cache(cache: Dict[str, Any]) -> None:
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        log(f"Warning: could not save {CACHE_FILE}: {exc}")


# =============================================================================
# SUPABASE REST & STORAGE CLIENT (ZERO FTP REQUIRED!)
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
        self.storage_ready: bool = False

    def discover_schema(self) -> Set[str]:
        """Auto-detect exact columns of `activities` so upserts NEVER fail on unknown columns."""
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

    def ensure_covers_bucket(self) -> bool:
        """Auto-create public Supabase Storage bucket `covers` if it doesn't exist yet."""
        try:
            r_get = self.session.get(f"{self.url}/storage/v1/bucket/{COVERS_BUCKET}", timeout=15)
            if r_get.ok:
                self.storage_ready = True
                log(f"Supabase Storage bucket `{COVERS_BUCKET}` is ready.")
                return True
            r_create = self.session.post(
                f"{self.url}/storage/v1/bucket",
                json={
                    "id": COVERS_BUCKET,
                    "name": COVERS_BUCKET,
                    "public": True,
                    "allowed_mime_types": ["image/webp", "image/jpeg", "image/png"],
                    "file_size_limit": 2097152,
                },
                timeout=15,
            )
            if r_create.ok or r_create.status_code in (400, 409):
                self.storage_ready = True
                log(f"Supabase Storage bucket `{COVERS_BUCKET}` initialized (HTTP {r_create.status_code}).")
                return True
            log(f"Warning: could not initialize Storage bucket `{COVERS_BUCKET}` ({r_create.status_code}): {r_create.text[:160]}")
        except Exception as exc:
            log(f"Warning: Storage bucket check error: {exc}")
        return False

    def upload_cover_bytes(self, filename: str, data: bytes, content_type: str = "image/webp") -> Optional[str]:
        """Upload image bytes to Supabase Storage and return the permanent public URL."""
        if not self.storage_ready or not data:
            return None
        upload_url = f"{self.url}/storage/v1/object/{COVERS_BUCKET}/{filename}"
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": content_type,
            "x-upsert": "true",
            "cache-control": "31536000",
        }
        try:
            r = requests.post(upload_url, headers=headers, data=data, timeout=25)
            if r.ok:
                return f"{self.url}/storage/v1/object/public/{COVERS_BUCKET}/{filename}"
            log(f"Storage upload failed for {filename} ({r.status_code}): {r.text[:140]}")
        except Exception as exc:
            log(f"Storage upload error for {filename}: {exc}")
        return None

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
            if r.status_code == 416:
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

    def adapt_record_to_schema(
        self,
        rec: Dict[str, Any],
        allow_null_deadline: bool = True,
        chunk_keys: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Map canonical fields to schema columns and guarantee uniform keys across a batch (fixes PGRST102)."""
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
            "deadlineMode": ["deadline_type", "deadline_mode", "deadlineMode"],
            "deadline_type": ["deadline_type", "deadline_mode", "deadlineMode"],
            "deadline_label": ["deadline_label", "deadlineLabel", "approxDeadlineRu"],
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

        img_val = rec.get("image") or rec.get("cover_url") or rec.get("og_image")
        if img_val:
            for col_name in ("image", "cover_url", "og_image"):
                if not known_cols or col_name in known_cols:
                    out[col_name] = img_val

        for d_col in ("deadline", "resultDate", "result_date"):
            if d_col in out:
                val = out[d_col]
                if not val or not is_valid_iso_date(str(val)):
                    out[d_col] = None if allow_null_deadline else ""

        if chunk_keys:
            for ck in chunk_keys:
                out.setdefault(ck, None)
        return out

    def check_existing_cover(self, filename: str) -> Optional[str]:
        """Fast HEAD check to reuse an already-uploaded cover in Supabase Storage without re-generating."""
        if not self.storage_ready or not filename:
            return None
        pub_url = f"{self.url}/storage/v1/object/public/{COVERS_BUCKET}/{filename}"
        try:
            r = requests.head(pub_url, timeout=8)
            if r.ok:
                return pub_url
        except Exception:
            pass
        return None

    def _reset_session(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass
        self.session = requests.Session()
        self.session.headers.update({
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        })

    def _post_with_retry(self, url: str, headers: Dict[str, str], payload: Any, timeout: int = 45) -> Optional[requests.Response]:
        for attempt in range(3):
            try:
                return self.session.post(url, headers=headers, json=payload, timeout=timeout)
            except requests.RequestException as exc:
                log(f"Supabase POST connection error (attempt {attempt + 1}/3): {exc} -> resetting connection...")
                self._reset_session()
                time.sleep(1.5 * (attempt + 1))
        return None

    def upsert_activities(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        saved = 0
        chunk_size = 20
        headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
        endpoint = f"{self.url}/rest/v1/activities?on_conflict=id"

        for i in range(0, len(records), chunk_size):
            chunk = records[i : i + chunk_size]
            raw_adapted = [self.adapt_record_to_schema(r, allow_null_deadline=True) for r in chunk]
            union_keys: Set[str] = set()
            for item in raw_adapted:
                union_keys.update(item.keys())
            payload = [
                {k: item.get(k, None) for k in union_keys}
                for item in raw_adapted
            ]
            r = self._post_with_retry(endpoint, headers, payload, timeout=45)
            if r is not None and r.ok:
                saved += len(chunk)
                continue

            err_txt = (r.text if r is not None else "").lower()
            if "null value in column" in err_txt and "deadline" in err_txt:
                payload2 = [self.adapt_record_to_schema(r, allow_null_deadline=False) for r in chunk]
                r2 = self._post_with_retry(endpoint, headers, payload2, timeout=45)
                if r2 is not None and r2.ok:
                    saved += len(chunk)
                    continue

            status_info = f"{r.status_code}: {r.text[:200]}" if r is not None else "connection timeout"
            log(f"Batch upsert warning ({status_info}) — retrying individually.")
            for rec in chunk:
                single = self.adapt_record_to_schema(rec, allow_null_deadline=True)
                rs = self._post_with_retry(endpoint, headers, [single], timeout=30)
                if rs is not None and rs.ok:
                    saved += 1
                else:
                    s_err = f"{rs.status_code} {rs.text[:140]}" if rs is not None else "connection failed"
                    log(f"  Skipped record {rec.get('id')}: {s_err}")
        return saved


# =============================================================================
# RUNWARE AI PHOTOREALISTIC COVER GENERATOR + OFFICIAL EVENT PHOTO EXTRACTOR
# =============================================================================
SUBJECT_PHOTO_SCENES = [
    (re.compile(r"археол|раскопк|archaeolog", re.I),
     "young archaeologists and students excavating ancient ceramic artifacts at a sunlit outdoor archaeological dig site with brushes and field notebooks"),
    (re.compile(r"шахмат|chess", re.I),
     "focused young chess players competing over wooden chessboards in a bright tournament hall"),
    (re.compile(r"медиц|фарма|врач|хирург|medic|pharma", re.I),
     "medical students in clean white coats practicing clinical diagnostics and examining lab samples in a modern university medical center"),
    (re.compile(r"робот|robot", re.I),
     "teenage robotics engineers testing and programming an autonomous wheeled robot on a competition arena floor"),
    (re.compile(r"авиац|ракет|космос|астро|space|astro|rocket|aerospace|nasa", re.I),
     "young astronomers and aerospace students operating a professional telescope outdoors at twilight near a real observatory dome under a starry sky"),
    (re.compile(r"кибер|cyber|ctf|безопасн", re.I),
     "focused student cybersecurity team analyzing code on laptops together in a modern university tech arena"),
    (re.compile(r"искусствен|машинн|анализ данн|нейросет|\bai\b|\bml\b|data\s*science", re.I),
     "students collaborating around laptops and monitors with neural network visualizations at an AI research lab and hackathon"),
    (re.compile(r"информат|программ|хакатон|веб|игр|алгоритм|code|software|hackathon", re.I),
     "energetic team of young programmers coding together on laptops at a bustling student hackathon hall"),
    (re.compile(r"инжен|энергет|engineer|energy", re.I),
     "young engineering students building and testing a mechanical prototype with tools at a bright university workshop"),
    (re.compile(r"физик|квант|physics|cern", re.I),
     "students conducting a real optics and electronics experiment on an optical table in a modern university physics laboratory"),
    (re.compile(r"матем|алгебр|геометр|math|hmmt", re.I),
     "high school and university students solving challenging equations together at a large blackboard during a math olympiad"),
    (re.compile(r"био|генет|нейро|brain|igem|bio", re.I),
     "students in lab coats using optical microscopes and micropipettes in a sunlit university biology research laboratory"),
    (re.compile(r"хими|материал|нано|chem|material|nano", re.I),
     "students wearing safety goggles performing a titration experiment with glass flasks in a modern chemistry laboratory"),
    (re.compile(r"эколог|климат|геолог|географ|природ|волонт|eco|climate|geolog", re.I),
     "young environmental researchers collecting water and geological field samples along a scenic mountain river valley during a field expedition"),
    (re.compile(r"эконом|финанс|предприн|менедж|маркет|бизнес|стартап|econ|business|startup|finance", re.I),
     "confident young student entrepreneur pitching a business project on stage in front of an engaged audience at a youth innovation conference"),
    (re.compile(r"прав|юрис|полит|диплом|дебат|модель оон|law|policy|diplom|debate|mun", re.I),
     "young student delegates speaking into table microphones during a debate and diplomacy conference in a formal university hall"),
    (re.compile(r"социол|психол|когнит|урбан|наставн|sociol|psych|urban", re.I),
     "university students discussing urban design maps and research notes around a table in a bright modern seminar room"),
    (re.compile(r"истори|антропол|востоков|филос|культур|history|philos|anthrop", re.I),
     "students examining historical archives and ancient books inside a grand sunlit historic library and museum hall"),
    (re.compile(r"литер|язык|лингв|письм|журн|медиа|эссе|lit|lang|lingu|writing|essay|journal", re.I),
     "young writers and students reading and writing essays at wooden tables in a classic sunlit university library"),
    (re.compile(r"кино|музык|театр|режисс|cinema|film|music|theater", re.I),
     "young filmmakers and artists operating a cinema camera and lighting gear on a real creative production set"),
    (re.compile(r"дизайн|ux|ui|архит|3d|фото|рисов|иллюстр|design|archit|art|photo", re.I),
     "young designers and architecture students sketching concepts and assembling scale models in a bright creative studio"),
    (re.compile(r"спорт|футбол|баскет|плаван|теннис|бег|туризм|лыж|sport", re.I),
     "young student athletes competing energetically on a sunlit outdoor stadium track during a youth championship"),
]


PHOTO_VARIATIONS = [
    "wide editorial shot, warm morning sunlight",
    "medium candid shot, bright natural daylight",
    "documentary over-the-shoulder angle, soft indoor window light",
    "dynamic three-quarter perspective, crisp natural colors",
    "environmental portrait angle, authentic documentary lighting",
    "eye-level photojournalism framing, clean modern background",
]

PEXELS_SUBJECT_QUERIES = [
    (re.compile(r"археол|раскопк|archaeolog", re.I), ["ancient stone ruins architecture", "archaeological excavation pottery", "ancient greek temple ruins"]),
    (re.compile(r"шахмат|chess", re.I), ["wooden chess board pieces", "chess king queen macro", "chess game wooden table"]),
    (re.compile(r"медиц|фарма|врач|хирург|medic|pharma", re.I), ["medical laboratory microscope", "stethoscope medical desk", "pharmacy glass bottles lab"]),
    (re.compile(r"робот|robot", re.I), ["robotic arm laboratory", "electronic circuit board soldering", "mechanical robot engineering"]),
    (re.compile(r"авиац|ракет|космос|астро|space|astro|rocket|aerospace|nasa", re.I), ["milky way night sky stars", "astronomical observatory telescope", "deep space nebula galaxy", "space rocket launch"]),
    (re.compile(r"кибер|cyber|ctf|безопасн", re.I), ["server room blue lights", "computer code screen dark", "cybersecurity circuit board"]),
    (re.compile(r"искусствен|машинн|анализ данн|нейросет|\bai\b|\bml\b|data\s*science", re.I), ["data visualization monitor screen", "microchip processor glowing", "server racks technology"]),
    (re.compile(r"информат|программ|хакатон|веб|игр|алгоритм|code|software|hackathon", re.I), ["programming code laptop screen", "developer workstation monitors", "computer keyboard glowing code"]),
    (re.compile(r"инжен|энергет|engineer|energy", re.I), ["electronics circuit board macro", "wind turbines renewable energy", "solar panels engineering", "mechanical gears blueprint"]),
    (re.compile(r"физик|квант|physics|cern", re.I), ["glass prism light spectrum", "physics optics laser lab", "electricity plasma science", "pendulum physics laboratory"]),
    (re.compile(r"матем|алгебр|геометр|math|hmmt", re.I), ["mathematics blackboard formulas", "geometry polyhedron compass", "calculus equations notebook"]),
    (re.compile(r"био|генет|нейро|ботан|растен|brain|igem|bio", re.I), ["green fern plant leaves macro", "botanical green leaves sunlight", "biology microscope petri dish", "greenhouse plants botany", "dna science laboratory"]),
    (re.compile(r"хими|материал|нано|chem|material|nano", re.I), ["chemistry test tubes laboratory", "glass flasks colorful liquid lab", "chemistry beaker experiment", "laboratory glassware science"]),
    (re.compile(r"эколог|климат|геолог|географ|природ|волонт|eco|climate|geolog", re.I), ["green mountain forest river", "mineral crystals geology rocks", "glacier ice landscape", "earth globe vintage map"]),
    (re.compile(r"эконом|финанс|предприн|менедж|маркет|бизнес|стартап|econ|business|startup|finance", re.I), ["stock market chart screen", "modern glass skyscrapers city", "business notebook coffee desk"]),
    (re.compile(r"прав|юрис|полит|диплом|дебат|модель оон|law|policy|diplom|debate|mun", re.I), ["courthouse marble columns", "law library books gavel", "conference hall microphone"]),
    (re.compile(r"социол|психол|когнит|урбан|наставн|sociol|psych|urban", re.I), ["modern urban city architecture", "university lecture hall interior", "library study desk books"]),
    (re.compile(r"истори|антропол|востоков|филос|культур|history|philos|anthrop", re.I), ["historic classical library books", "ancient museum marble sculpture", "vintage parchment manuscript"]),
    (re.compile(r"литер|язык|лингв|письм|журн|медиа|эссе|lit|lang|lingu|writing|essay|journal", re.I), ["open vintage books aesthetic", "fountain pen notebook desk", "library bookshelves warm light"]),
    (re.compile(r"кино|музык|театр|режисс|cinema|film|music|theater", re.I), ["grand piano concert hall", "cinema camera lens studio", "theater stage spotlight"]),
    (re.compile(r"дизайн|ux|ui|архит|3d|фото|рисов|иллюстр|design|archit|art|photo", re.I), ["modern minimalist architecture", "artist paint brushes palette", "camera lens photography macro", "architectural blueprint sketch"]),
    (re.compile(r"спорт|футбол|баскет|плаван|теннис|бег|туризм|лыж|скалолаз|sport", re.I), ["athletic running track stadium", "indoor rock climbing wall", "swimming pool lanes water"]),
]

OFFTOPIC_MEDIA_RE = re.compile(
    r"\b(truck|kamaz|lorry|van|tractor|bulldozer|forklift|excavator|semi|freight|"
    r"dog|puppy|cat|kitten|horse|cow|pig|sheep|goat|chicken|duck|goose|pet|poodle|bulldog|"
    r"selfie|bikini|lingerie|wedding|bride|groom|baby|toddler|meme|cartoon|clipart|"
    r"gun|rifle|weapon|soldier|tank|military|war|flag|politician|election|rally|"
    r"камаз|грузовик|фура|трактор|собака|кошка|кот|лошадь|корова|свинья)\b",
    re.IGNORECASE,
)


def is_ontopic_media_meta(text_meta: str) -> bool:
    if not text_meta:
        return True
    return not bool(OFFTOPIC_MEDIA_RE.search(text_meta))


def build_photo_prompt(row: Dict[str, Any]) -> Tuple[str, int]:
    """Create a rich, unique photorealistic documentary prompt tailored to the specific event."""
    subject = str(row.get("subject") or "")
    title_en = str(row.get("titleEn") or row.get("title_en") or "")
    title_ru = str(row.get("title") or "")
    ev_type = str(row.get("type") or "")
    blob = f"{subject} {title_en} {title_ru}"

    scene = "motivated high school and university students collaborating on a scientific competition project in a bright modern university hall"
    for pat, desc in SUBJECT_PHOTO_SCENES:
        if pat.search(blob):
            scene = desc
            break

    setting_hint = ""
    if "Хакатон" in ev_type:
        setting_hint = "dynamic team sprint atmosphere, "
    elif "Исследование" in ev_type:
        setting_hint = "authentic hands-on research atmosphere, "
    elif "Олимпиада" in ev_type:
        setting_hint = "academic olympiad competition atmosphere, "
    elif "Программа" in ev_type:
        setting_hint = "inspiring university campus summer school atmosphere, "

    clean_ctx = re.sub(r"[^A-Za-z\s\-]", " ", title_en)
    clean_ctx = re.sub(
        r"\b(the|and|for|of|in|on|at|to|open|annual|international|national|all|russian|olympiad|contest|competition|program|challenge)\b",
        "",
        clean_ctx,
        flags=re.I,
    )
    clean_ctx = re.sub(r"\s+", " ", clean_ctx).strip()[:65]
    ctx_clause = f"related to {clean_ctx}, " if len(clean_ctx) >= 5 else ""

    seed_hash = int(hashlib.sha1(str(row.get("id") or title_ru).encode("utf-8")).hexdigest()[:8], 16)
    variation = PHOTO_VARIATIONS[seed_hash % len(PHOTO_VARIATIONS)]

    prompt = (
        f"Candid documentary photojournalism photograph of {scene}, "
        f"{setting_hint}{ctx_clause}{variation}, "
        "real people with natural expressions, authentic environment, "
        "shot on 35mm DSLR camera, shallow depth of field, crisp photorealistic detail, "
        "editorial reportage photography, no text, no letters, no logos, no watermarks, no illustration, no cartoon"
    )
    return prompt, seed_hash


def fetch_unique_pexels_photo(row: Dict[str, Any], used_pexels_ids: Set[str]) -> Tuple[Optional[bytes], str, str]:
    """Fetch a unique, never-before-used landscape photo from Pexels API matching the event subject."""
    if not PEXELS_API_KEY:
        return None, "", ""
    blob = f"{row.get('subject') or ''} {row.get('titleEn') or row.get('title_en') or ''} {row.get('title') or ''}"
    queries = ["university students science competition", "students studying classroom", "academic conference"]
    for pat, q_list in PEXELS_SUBJECT_QUERIES:
        if pat.search(blob):
            queries = q_list
            break

    headers = {"Authorization": PEXELS_API_KEY}
    for q in queries:
        for page in (1, 2, 3, 4, 5):
            cache_key = f"{q}|p{page}"
            with _COVER_LOCK:
                pool = _PEXELS_POOL_CACHE.get(cache_key)
            if pool is None:
                try:
                    r = requests.get(
                        "https://api.pexels.com/v1/search",
                        headers=headers,
                        params={"query": q, "orientation": "landscape", "per_page": 80, "page": page},
                        timeout=15,
                    )
                    if not r.ok:
                        break
                    photos = (r.json() or {}).get("photos") or []
                    pool = []
                    for ph in photos:
                        pid = str(ph.get("id") or "")
                        alt = str(ph.get("alt") or "")
                        src = (ph.get("src") or {}).get("large") or (ph.get("src") or {}).get("medium") or ""
                        if pid and src and is_ontopic_media_meta(alt):
                            pool.append((pid, src))
                    with _COVER_LOCK:
                        _PEXELS_POOL_CACHE[cache_key] = pool
                except Exception:
                    break
            if not pool:
                break

            chosen_pid = ""
            chosen_url = ""
            with _COVER_LOCK:
                for pid, url in pool:
                    if pid not in used_pexels_ids:
                        used_pexels_ids.add(pid)
                        chosen_pid = pid
                        chosen_url = url
                        break
            if chosen_url:
                try:
                    ir = requests.get(chosen_url, timeout=18)
                    if ir.ok and len(ir.content) > 10000:
                        return ir.content, "image/jpeg", chosen_pid
                except Exception:
                    continue
    return None, "", ""


def extract_og_image_from_html(html: str, base_url: str) -> str:
    """Try to extract a genuine event photo (og:image / twitter:image) from the organizer HTML."""
    if not html:
        return ""
    candidates: List[str] = []
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for attr_key, attr_val in (
            ("property", "og:image"),
            ("name", "twitter:image"),
            ("property", "og:image:secure_url"),
        ):
            tag = soup.find("meta", attrs={attr_key: attr_val})
            if tag and tag.get("content"):
                candidates.append(str(tag.get("content")).strip())
    else:
        for m in re.finditer(
            r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
            html,
            re.IGNORECASE,
        ):
            candidates.append(m.group(1).strip())

    for raw in candidates:
        abs_url = urllib.parse.urljoin(base_url, raw)
        if is_good_official_image_url(abs_url):
            return abs_url
    return ""


def normalize_and_dedup_cover_bytes(
    raw_bytes: bytes,
    raw_ctype: str,
    used_img_hashes: Optional[Set[str]] = None,
) -> Tuple[Optional[bytes], str]:
    """
    Validate, center-crop to crisp 768x448 WEBP (if Pillow installed), and deduplicate by SHA-1 hash
    so NO two cards ever receive the exact same photo!
    """
    if not raw_bytes or len(raw_bytes) < 5000 or len(raw_bytes) > 8000000:
        return None, ""

    # Deduplicate raw bytes first
    raw_hash = hashlib.sha1(raw_bytes).hexdigest()[:16]
    if used_img_hashes is not None:
        with _COVER_LOCK:
            if raw_hash in used_img_hashes:
                return None, ""

    if PILImage is not None and PILImageOps is not None:
        try:
            with PILImage.open(io.BytesIO(raw_bytes)) as im:
                w, h = im.size
                if w < 320 or h < 180:
                    return None, ""
                ratio = w / max(1, h)
                if ratio < 0.72 or ratio > 3.6:
                    return None, ""
                # Compute perceptual 8x8 grayscale dHash to catch visually identical resized duplicates!
                small = im.convert("L").resize((9, 8))
                px = list(small.getdata())
                bits = 0
                for row_i in range(8):
                    base_i = row_i * 9
                    for col_i in range(8):
                        bits = (bits << 1) | (1 if px[base_i + col_i] > px[base_i + col_i + 1] else 0)
                dhash = f"d:{bits:016x}"
                if used_img_hashes is not None:
                    with _COVER_LOCK:
                        if dhash in used_img_hashes:
                            return None, ""
                rgb = im.convert("RGB")
                fitted = PILImageOps.fit(rgb, (768, 448), method=PILImage.Resampling.LANCZOS)
                buf = io.BytesIO()
                fitted.save(buf, format="WEBP", quality=82, method=4)
                out_bytes = buf.getvalue()
                if len(out_bytes) < 2500:
                    return None, ""
                if used_img_hashes is not None:
                    with _COVER_LOCK:
                        used_img_hashes.add(raw_hash)
                        used_img_hashes.add(dhash)
                return out_bytes, "image/webp"
        except Exception:
            return None, ""

    # Fallback without Pillow
    if used_img_hashes is not None:
        with _COVER_LOCK:
            used_img_hashes.add(raw_hash)
    out_ct = "image/jpeg" if raw_ctype in ("image/jpg", "") else raw_ctype
    return raw_bytes, out_ct


def download_valid_official_photo(
    img_url: str,
    used_img_hashes: Optional[Set[str]] = None,
) -> Tuple[Optional[bytes], str]:
    """Download an image URL only if it is a clean, non-watermarked real raster photo."""
    if not is_good_official_image_url(img_url) or not is_safe_public_url(img_url):
        return None, ""
    if WATERMARK_STOCK_RE.search(img_url):
        return None, ""
    try:
        r = requests.get(img_url, headers=HTTP_HEADERS, timeout=10, allow_redirects=True)
        if not r.ok:
            return None, ""
        ctype = (r.headers.get("Content-Type") or "").lower().split(";")[0].strip()
        if ctype not in ("image/jpeg", "image/jpg", "image/png", "image/webp"):
            return None, ""
        return normalize_and_dedup_cover_bytes(r.content, ctype, used_img_hashes=used_img_hashes)
    except Exception:
        return None, ""


def _build_event_search_queries(row: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """
    Return (exact_event_queries, topic_queries) so we first try to find a real photo
    specifically matching this exact olympiad/contest/hackathon, then fall back to subject queries.
    """
    title_ru = str(row.get("title") or "").strip()
    title_en = str(row.get("titleEn") or row.get("title_en") or "").strip()
    subj = str(row.get("subject") or "").strip()
    ev_type = str(row.get("type") or "").strip()

    exact_qs: List[str] = []
    # Clean brackets/quotes from titles for sharper web image search
    clean_en = re.sub(r"[«»\"'()]", " ", title_en)
    clean_en = re.sub(r"\s+", " ", clean_en).strip()
    clean_ru = re.sub(r"[«»\"'()]", " ", title_ru)
    clean_ru = re.sub(r"\s+", " ", clean_ru).strip()

    if len(clean_en) >= 6 and clean_en.lower() != clean_ru.lower():
        exact_qs.append(f"{clean_en[:70]} competition photo")
    if len(clean_ru) >= 6:
        exact_qs.append(f"{clean_ru[:70]} фото")

    blob = f"{subj} {title_en} {title_ru} {ev_type}"
    topic_qs = ["university students science competition", "students studying classroom", "academic conference students"]
    for pat, q_list in PEXELS_SUBJECT_QUERIES:
        if pat.search(blob):
            topic_qs = list(q_list)
            break
    # Add subject-specific English query if available
    if subj:
        topic_qs.append(f"{subj} олимпиада студенты фото")
    return exact_qs, topic_qs


def _parse_bing_image_urls(html: str) -> List[str]:
    """Extract direct high-res photo URLs (murl) from Bing Images search HTML (no API key needed)."""
    if not html:
        return []
    found: List[str] = []
    seen: Set[str] = set()
    # Bing embeds JSON metadata with HTML-escaped or raw "murl":"https://..."
    for pat in (
        r'&quot;murl&quot;:&quot;(https?://[^&]+?)&quot;',
        r'"murl"\s*:\s*"(https?://[^"]+)"',
    ):
        for m in re.finditer(pat, html):
            raw_u = m.group(1).replace("\/", "/").replace("&amp;", "&").strip()
            if not raw_u or raw_u in seen:
                continue
            if BAD_IMAGE_URL_RE.search(raw_u) or WATERMARK_STOCK_RE.search(raw_u):
                continue
            if not is_safe_public_url(raw_u):
                continue
            seen.add(raw_u)
            found.append(raw_u)
    return found


def _bing_image_search_page(query: str, first: int = 1) -> List[str]:
    """Rate-limited Bing Image Search returning wide, large real photographs."""
    global _LAST_BING_IMG_TS
    cache_key = f"{query}|f{first}"
    with _COVER_LOCK:
        cached = _BING_IMG_POOL_CACHE.get(cache_key)
    if cached is not None:
        return cached

    with _BING_IMG_LOCK:
        gap = 0.38 - (time.time() - _LAST_BING_IMG_TS)
        if gap > 0:
            time.sleep(gap)
        _LAST_BING_IMG_TS = time.time()

    urls: List[str] = []
    try:
        r = requests.get(
            "https://www.bing.com/images/search",
            headers={
                **HTTP_HEADERS,
                "Referer": "https://www.bing.com/",
            },
            params={
                "q": query,
                "qft": "+filterui:aspect-wide+filterui:imagesize-large+filterui:photo-photo",
                "first": str(first),
                "count": "35",
                "adlt": "strict",
            },
            timeout=10,
        )
        if r.ok and r.text:
            urls = _parse_bing_image_urls(r.text)
    except Exception:
        urls = []

    with _COVER_LOCK:
        _BING_IMG_POOL_CACHE[cache_key] = urls
    return urls


def fetch_unique_bing_event_photo(
    row: Dict[str, Any],
    used_bing_urls: Set[str],
    used_img_hashes: Set[str],
) -> Tuple[Optional[bytes], str, str]:
    """
    100% FREE, NO API KEY web image search (Bing Images):
    1. Searches for the EXACT event name first so the photo directly relates to the event.
    2. Falls back to paginated subject queries (up to 6 pages x 35 = 210+ unique photos per query).
    Strictly deduplicated by URL + perceptual hash!
    """
    exact_qs, topic_qs = _build_event_search_queries(row)

    # Pass A: Exact event title search (try top 4 candidate images)
    for eq in exact_qs[:2]:
        urls = _bing_image_search_page(eq, first=1)
        tried = 0
        for img_u in urls:
            if tried >= 4:
                break
            norm_u = normalize_url(img_u)
            with _COVER_LOCK:
                if not norm_u or norm_u in used_bing_urls:
                    continue
                used_bing_urls.add(norm_u)
            tried += 1
            img_bytes, ctype = download_valid_official_photo(img_u, used_img_hashes=used_img_hashes)
            if img_bytes:
                return img_bytes, ctype, norm_u

    # Pass B: Paginated subject/topic search so we NEVER run out of unique photos
    for tq in topic_qs:
        for first_off in (1, 36, 71, 106, 141, 176):
            urls = _bing_image_search_page(tq, first=first_off)
            if not urls:
                break
            tried = 0
            for img_u in urls:
                if tried >= 5:
                    break
                norm_u = normalize_url(img_u)
                with _COVER_LOCK:
                    if not norm_u or norm_u in used_bing_urls:
                        continue
                    used_bing_urls.add(norm_u)
                tried += 1
                img_bytes, ctype = download_valid_official_photo(img_u, used_img_hashes=used_img_hashes)
                if img_bytes:
                    return img_bytes, ctype, norm_u
    return None, "", ""


def fetch_unique_openverse_photo(
    row: Dict[str, Any],
    used_openverse_ids: Set[str],
    used_img_hashes: Set[str],
) -> Tuple[Optional[bytes], str, str]:
    """100% FREE, NO API KEY Creative Commons wide photo API (Openverse)."""
    global _LAST_OPENVERSE_TS
    _, topic_qs = _build_event_search_queries(row)
    en_qs = [q for q in topic_qs if re.search(r"[a-zA-Z]", q)] or ["university students science"]

    for q in en_qs[:2]:
        for page in (1, 2, 3, 4):
            cache_key = f"ov|{q}|p{page}"
            with _COVER_LOCK:
                pool = _OPENVERSE_POOL_CACHE.get(cache_key)
            if pool is None:
                pool = []
                with _OPENVERSE_LOCK:
                    gap = 0.65 - (time.time() - _LAST_OPENVERSE_TS)
                    if gap > 0:
                        time.sleep(gap)
                    _LAST_OPENVERSE_TS = time.time()
                try:
                    r = requests.get(
                        "https://api.openverse.org/v1/images/",
                        headers={"User-Agent": "NexUpCatalogBot/1.0 (https://nexup.tech)"},
                        params={
                            "q": q,
                            "aspect_ratio": "wide",
                            "size": "large,medium",
                            "category": "photograph",
                            "mature": "false",
                            "page_size": 20,
                            "page": page,
                        },
                        timeout=12,
                    )
                    if r.ok:
                        for item in (r.json() or {}).get("results") or []:
                            oid = str(item.get("id") or "")
                            otitle = str(item.get("title") or "") + " " + " ".join(str(t.get("name") or "") for t in (item.get("tags") or []) if isinstance(t, dict))
                            u = str(item.get("url") or item.get("thumbnail") or "").strip()
                            if oid and u and not WATERMARK_STOCK_RE.search(u) and is_ontopic_media_meta(otitle):
                                pool.append((oid, u))
                except Exception:
                    pass
                with _COVER_LOCK:
                    _OPENVERSE_POOL_CACHE[cache_key] = pool
            if not pool:
                break

            tried = 0
            while tried < 4:
                chosen_id, chosen_u = "", ""
                with _COVER_LOCK:
                    for oid, u in pool:
                        if oid not in used_openverse_ids:
                            used_openverse_ids.add(oid)
                            chosen_id, chosen_u = oid, u
                            break
                if not chosen_u:
                    break
                tried += 1
                b, ct = download_valid_official_photo(chosen_u, used_img_hashes=used_img_hashes)
                if b:
                    return b, ct, chosen_id
    return None, "", ""


def fetch_unique_pixabay_photo(
    row: Dict[str, Any],
    used_pixabay_ids: Set[str],
    used_img_hashes: Optional[Set[str]] = None,
) -> Tuple[Optional[bytes], str, str]:
    """100% FREE high-quality landscape photos via Pixabay API (paginated up to 500/query)."""
    if not PIXABAY_API_KEY:
        return None, "", ""
    blob = f"{row.get('subject') or ''} {row.get('titleEn') or row.get('title_en') or ''} {row.get('title') or ''}"
    queries = ["university students science", "students studying", "technology laboratory"]
    for pat, q_list in PEXELS_SUBJECT_QUERIES:
        if pat.search(blob):
            queries = q_list
            break

    for q in queries:
        for page in range(1, 10):
            cache_key = f"{q}|p{page}"
            with _COVER_LOCK:
                pool = _PIXABAY_POOL_CACHE.get(cache_key)
            if pool is None:
                try:
                    r = requests.get(
                        "https://pixabay.com/api/",
                        params={
                            "key": PIXABAY_API_KEY,
                            "q": q,
                            "image_type": "photo",
                            "orientation": "horizontal",
                            "safesearch": "true",
                            "per_page": 50,
                            "page": page,
                        },
                        timeout=15,
                    )
                    if not r.ok:
                        break
                    hits = (r.json() or {}).get("hits") or []
                    pool = []
                    for h in hits:
                        pid = str(h.get("id") or "")
                        tags = str(h.get("tags") or "")
                        src = h.get("webformatURL") or h.get("largeImageURL") or ""
                        if pid and src and is_ontopic_media_meta(tags):
                            pool.append((pid, src))
                    with _COVER_LOCK:
                        _PIXABAY_POOL_CACHE[cache_key] = pool
                except Exception:
                    break
            if not pool:
                break

            chosen_pid = ""
            chosen_url = ""
            with _COVER_LOCK:
                for pid, url in pool:
                    if pid not in used_pixabay_ids:
                        used_pixabay_ids.add(pid)
                        chosen_pid = pid
                        chosen_url = url
                        break
            if chosen_url:
                try:
                    ir = requests.get(chosen_url, timeout=15)
                    if ir.ok and len(ir.content) > 10000:
                        norm_b, norm_ct = normalize_and_dedup_cover_bytes(ir.content, "image/jpeg", used_img_hashes=used_img_hashes)
                        if norm_b:
                            return norm_b, norm_ct, chosen_pid
                except Exception:
                    continue
    return None, "", ""


def fetch_unique_commons_photo(
    row: Dict[str, Any],
    used_commons_ids: Set[str],
    used_img_hashes: Optional[Set[str]] = None,
) -> Tuple[Optional[bytes], str, str]:
    """100% FREE, NO API KEY landscape photo fallback via Wikimedia Commons API (with offset pagination!)."""
    blob = f"{row.get('subject') or ''} {row.get('titleEn') or row.get('title_en') or ''} {row.get('title') or ''}"
    queries = ["university students science competition", "students studying classroom", "science laboratory"]
    for pat, q_list in PEXELS_SUBJECT_QUERIES:
        if pat.search(blob):
            queries = q_list
            break

    wm_headers = {
        "User-Agent": "NexUpCatalogBot/1.0 (https://nexup.tech; nexup1off@gmail.com)",
        "Accept": "application/json",
    }
    for q in queries:
        for offset in (0, 40, 80, 120, 160):
            cache_key = f"wm|{q}|o{offset}"
            with _COVER_LOCK:
                pool = _COMMONS_POOL_CACHE.get(cache_key)
            if pool is None:
                pool = []
                try:
                    r = requests.get(
                        "https://commons.wikimedia.org/w/api.php",
                        headers=wm_headers,
                        params={
                            "action": "query",
                            "generator": "search",
                            "gsrsearch": f"filetype:bitmap {q}",
                            "gsrnamespace": 6,
                            "gsrlimit": 40,
                            "gsroffset": offset,
                            "prop": "imageinfo",
                            "iiprop": "url|size|mime",
                            "iiurlwidth": 900,
                            "format": "json",
                        },
                        timeout=15,
                    )
                    if r.ok:
                        pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
                        for pid, pdata in pages.items():
                            infos = pdata.get("imageinfo") or []
                            if not infos:
                                continue
                            ii = infos[0]
                            mime = str(ii.get("mime") or "").lower()
                            w = int(ii.get("width") or 0)
                            h = int(ii.get("height") or 0)
                            ftitle = str(pdata.get("title") or "")
                            thumb = str(ii.get("thumburl") or ii.get("url") or "").strip()
                            if mime in ("image/jpeg", "image/png") and w >= 640 and h >= 360 and (w / max(1, h)) >= 1.1 and thumb and is_ontopic_media_meta(ftitle):
                                pool.append((str(pid), thumb))
                except Exception:
                    pass
                with _COVER_LOCK:
                    _COMMONS_POOL_CACHE[cache_key] = pool

            if not pool:
                break

            chosen_pid = ""
            chosen_url = ""
            with _COVER_LOCK:
                for pid, url in pool:
                    if pid not in used_commons_ids:
                        used_commons_ids.add(pid)
                        chosen_pid = pid
                        chosen_url = url
                        break
            if chosen_url:
                try:
                    ir = requests.get(chosen_url, headers=wm_headers, timeout=15)
                    if ir.ok and len(ir.content) > 15000:
                        ctype = (ir.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
                        norm_b, norm_ct = normalize_and_dedup_cover_bytes(ir.content, ctype, used_img_hashes=used_img_hashes)
                        if norm_b:
                            return norm_b, norm_ct, chosen_pid
                except Exception:
                    continue
    return None, "", ""


def ensure_cover_for_row(
    row: Dict[str, Any],
    sb: SupabaseClient,
    cover_cache: Dict[str, str],
    used_og_urls: Set[str],
    used_pexels_ids: Set[str],
    used_pixabay_ids: Optional[Set[str]] = None,
    used_commons_ids: Optional[Set[str]] = None,
    used_bing_urls: Optional[Set[str]] = None,
    used_openverse_ids: Optional[Set[str]] = None,
    used_img_hashes: Optional[Set[str]] = None,
    og_hint_url: str = "",
) -> Optional[str]:
    """
    100% FREE Event-Relevant Unique Cover Pipeline (v8 — ZERO duplicates, ZERO paid APIs):
    0. Reuse existing permanent Supabase cover (including already uploaded Storage file).
    1. Real photo from organizer's website (og:image / twitter:image — fetched live if missing!).
    2. Pixabay API (if key configured — clean, fast, 500+ unique photos per topic).
    3. Bing Image Search by EXACT event title -> paginated topic fallback ($0, zero API key!).
    4. Openverse Creative Commons wide photo API ($0, zero API key!).
    5. Pexels API (if key configured).
    6. Wikimedia Commons API (paginated, $0, zero API key!).
    All images are normalized to crisp 768x448 WEBP and deduplicated by perceptual hash!
    """
    act_id = str(row.get("id") or "").strip()
    if not act_id:
        return None

    existing_img = str(row.get("image") or row.get("cover_url") or row.get("og_image") or "").strip()
    if not FORCE_REGEN_COVERS:
        if is_permanent_nexup_cover(existing_img):
            cover_cache[act_id] = existing_img
            return existing_img
        cached_url = cover_cache.get(act_id, "")
        if is_permanent_nexup_cover(cached_url):
            return cached_url

    if not sb.storage_ready:
        return None

    clean_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", act_id)[:80]

    # Step 0: Reuse already-uploaded file in Supabase Storage
    if not FORCE_REGEN_COVERS:
        existing_remote = sb.check_existing_cover(safe_storage_filename(act_id))
        if existing_remote:
            cover_cache[act_id] = existing_remote
            return existing_remote

    def _upload_clean(raw_b: Optional[bytes], ct: str, suffix: str) -> Optional[str]:
        if not raw_b:
            return None
        ext = "webp" if ct == "image/webp" else ("png" if ct == "image/png" else "jpg")
        fname = f"{clean_id}.webp" if ext == "webp" else f"{clean_id}_{suffix}.{ext}"
        pub_url = sb.upload_cover_bytes(fname, raw_b, ct or "image/webp")
        if pub_url:
            cover_cache[act_id] = pub_url
            return pub_url
        return None

    # Step 1: Pixabay API (clean curated subject photos: plants for bio, flasks for chem, etc.)
    if used_pixabay_ids is not None:
        pb_bytes, pb_ctype, _ = fetch_unique_pixabay_photo(row, used_pixabay_ids, used_img_hashes=used_img_hashes)
        res_u = _upload_clean(pb_bytes, pb_ctype, "pb")
        if res_u:
            return res_u

    # Step 2: Pexels API (clean editorial subject photos, strictly filtered against off-topic)
    px_bytes, px_ctype, _ = fetch_unique_pexels_photo(row, used_pexels_ids)
    if px_bytes:
        px_norm, px_nct = normalize_and_dedup_cover_bytes(px_bytes, px_ctype or "image/jpeg", used_img_hashes=used_img_hashes)
        res_u = _upload_clean(px_norm, px_nct, "px")
        if res_u:
            return res_u

    # Step 3: Openverse Creative Commons wide photos ($0, ZERO API key, strictly topic-filtered!)
    if used_openverse_ids is not None:
        ov_bytes, ov_ctype, _ = fetch_unique_openverse_photo(
            row, used_openverse_ids, used_img_hashes if used_img_hashes is not None else set()
        )
        res_u = _upload_clean(ov_bytes, ov_ctype, "ov")
        if res_u:
            return res_u

    # Step 4: Wikimedia Commons API ($0, ZERO API key, paginated & strictly topic-filtered!)
    if used_commons_ids is not None:
        wm_bytes, wm_ctype, _ = fetch_unique_commons_photo(row, used_commons_ids, used_img_hashes=used_img_hashes)
        res_u = _upload_clean(wm_bytes, wm_ctype, "wm")
        if res_u:
            return res_u

    return None


# =============================================================================
# LIVE ORGANIZER WEBSITE CRAWLER (MAIN PAGE + UP TO 4 DEADLINE SUBPAGES)
# =============================================================================
def fetch_url_html(url: str, timeout: int = 8) -> Tuple[int, str, str]:
    """Fetch HTML cleanly; gracefully retries without SSL verify for legacy .ru cert chains."""
    if not is_safe_public_url(url):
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
    base_host = strip_www(urllib.parse.urlsplit(base_url).netloc)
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
        if strip_www(parsed.netloc) != base_host:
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

    hero = lines[:25]
    date_lines = []
    for i, ln in enumerate(lines[25:], start=25):
        if DATE_SNIPPET_RE.search(ln):
            if i > 0 and lines[i - 1] not in date_lines[-3:]:
                date_lines.append(lines[i - 1])
            date_lines.append(ln)
            if i + 1 < len(lines):
                date_lines.append(lines[i + 1])

    merged = "\n".join(hero + ["---"] + date_lines[:140])
    return merged[:9500], top_sublinks


def crawl_organizer_site(url: str) -> Tuple[int, str, str]:
    """Fetch organizer main page + up to 4 deadline/schedule subpages + og:image URL."""
    status, html, final_url = fetch_url_html(url)
    if status in (404, 410):
        return status, "", ""
    if not html:
        return status, "", ""

    og_img = extract_og_image_from_html(html, final_url or url)
    main_text, sublinks = extract_clean_text_and_sublinks(html, final_url or url)
    parts = [f"[MAIN PAGE: {final_url or url}]\n{main_text}"]

    for sub in sublinks:
        st_sub, html_sub, fin_sub = fetch_url_html(sub, timeout=7)
        if st_sub == 200 and html_sub:
            if not og_img:
                og_img = extract_og_image_from_html(html_sub, fin_sub or sub)
            sub_text, _ = extract_clean_text_and_sublinks(html_sub, fin_sub or sub)
            if sub_text:
                parts.append(f"\n[SUBPAGE: {fin_sub or sub}]\n{sub_text[:3500]}")

    combined = "\n".join(parts)[:8000]
    return status, combined, og_img



# =============================================================================
# RUNWARE LLM CLIENT + LIVE WEB SEARCH (100% RUNWARE, ZERO GEMINI API CALLS)
# =============================================================================
def extract_json_block(text: str) -> Any:
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except Exception:
                continue
    return None


def _search_bing_rss(query: str, max_results: int = 8) -> List[Dict[str, str]]:
    """Fetch clean web search results from Bing RSS feed (fast, reliable, no API key)."""
    out: List[Dict[str, str]] = []
    try:
        r = requests.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss", "count": str(max_results)},
            headers=HTTP_HEADERS,
            timeout=8,
        )
        if not r.ok or "<item>" not in r.text:
            return out
        root = ET.fromstring(r.content)
        for item in root.findall(".//item")[:max_results]:
            t = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            if link.startswith(("http://", "https://")) and t:
                out.append({"title": t[:180], "url": link, "snippet": desc[:320]})
    except Exception:
        pass
    return out


def _search_ddg_html(query: str, max_results: int = 8) -> List[Dict[str, str]]:
    """Fallback web search via DuckDuckGo HTML endpoint (no API key)."""
    out: List[Dict[str, str]] = []
    try:
        r = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers={**HTTP_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
            timeout=8,
        )
        if not r.ok or not r.text:
            return out
        if BeautifulSoup is not None:
            soup = BeautifulSoup(r.text, "html.parser")
            for res in soup.select(".result")[:max_results]:
                a = res.select_one("a.result__a")
                sn = res.select_one(".result__snippet")
                if not a:
                    continue
                href = str(a.get("href") or "").strip()
                if "uddg=" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
                    if qs.get("uddg"):
                        href = qs["uddg"][0]
                if href.startswith(("http://", "https://")):
                    out.append({
                        "title": a.get_text(" ", strip=True)[:180],
                        "url": href,
                        "snippet": (sn.get_text(" ", strip=True) if sn else "")[:320],
                    })
    except Exception:
        pass
    return out


def web_search_snippets(query: str, max_results: int = 8) -> List[Dict[str, str]]:
    """Polite rate-limited free web search (Bing RSS primary, DuckDuckGo HTML fallback)."""
    global _LAST_SEARCH_TS
    with _SEARCH_LOCK:
        gap = 0.35 - (time.time() - _LAST_SEARCH_TS)
        if gap > 0:
            time.sleep(gap)
        _LAST_SEARCH_TS = time.time()

    results = _search_bing_rss(query, max_results=max_results)
    if len(results) < 3:
        ddg = _search_ddg_html(query, max_results=max_results)
        seen = {normalize_url(x["url"]) for x in results}
        for item in ddg:
            nu = normalize_url(item["url"])
            if nu not in seen:
                seen.add(nu)
                results.append(item)
    return results[:max_results]


def format_search_results(results: List[Dict[str, str]]) -> str:
    lines = []
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title']}\n   URL: {item['url']}\n   Snippet: {item['snippet']}")
    return "\n".join(lines)


def call_free_llm(
    prompt: str,
    expect_json: bool = True,
    max_tokens: int = 2400,
    max_retries: int = 2,
) -> Tuple[bool, Any]:
    """
    100% FREE multi-provider LLM cascade (Gemini Free -> Groq Free -> OpenRouter :free -> GitHub Models -> Custom).
    Automatically rotates on 429/503 and disables broken/unauthenticated models for the run.
    """
    global _ALL_LLM_EXHAUSTED, _LAST_LLM_TS
    if not FREE_LLM_ENDPOINTS or _ALL_LLM_EXHAUSTED:
        return False, None

    for _outer_round in range(2):
        now = time.time()
        with _LLM_LOCK:
            candidates = [ep for ep in FREE_LLM_ENDPOINTS if ep["id"] not in _LLM_DISABLED]
            ready = [ep for ep in candidates if now >= _LLM_COOLDOWN_UNTIL.get(ep["id"], 0.0)]
            cooling = [ep for ep in candidates if now < _LLM_COOLDOWN_UNTIL.get(ep["id"], 0.0)]
            cooling.sort(key=lambda ep: _LLM_COOLDOWN_UNTIL.get(ep["id"], 0.0))

        if not candidates:
            _ALL_LLM_EXHAUSTED = True
            return False, None

        if not ready and cooling:
            earliest = cooling[0]
            with _LLM_LOCK:
                wait_cd = max(1.0, _LLM_COOLDOWN_UNTIL.get(earliest["id"], now) - time.time() + 0.5)
            sleep_s = min(35.0, wait_cd)
            log(f"All free LLM providers cooling down -> waiting {sleep_s:.1f}s for {earliest['id']}...")
            time.sleep(sleep_s)
            ordered = cooling
        else:
            ordered = ready + cooling

        for ep in ordered:
            ep_id = ep["id"]
            now = time.time()
            with _LLM_LOCK:
                if ep_id in _LLM_DISABLED:
                    continue
                cd_until = _LLM_COOLDOWN_UNTIL.get(ep_id, 0.0)
            if now < cd_until:
                continue

            headers = {
                "Authorization": f"Bearer {ep['api_key']}",
                "Content-Type": "application/json",
            }
            headers.update(ep.get("extra_headers") or {})

            body: Dict[str, Any] = {
                "model": ep["model"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.15,
                "max_tokens": max_tokens,
            }

            for attempt in range(max_retries):
                with _LLM_SEM:
                    with _LLM_LOCK:
                        wait_s = LLM_MIN_INTERVAL - (time.time() - _LAST_LLM_TS)
                        if wait_s > 0:
                            time.sleep(wait_s)
                        _LAST_LLM_TS = time.time()
                    try:
                        r = requests.post(ep["url"], headers=headers, json=body, timeout=65)
                    except Exception:
                        time.sleep(1.5)
                        continue

                if r.status_code in (401, 402, 403):
                    with _LLM_LOCK:
                        for other in FREE_LLM_ENDPOINTS:
                            if other["provider"] == ep["provider"]:
                                _LLM_DISABLED.add(other["id"])
                    log(f"Free LLM {ep_id} HTTP {r.status_code} -> disabling provider '{ep['provider']}' for this run.")
                    break

                if r.status_code in (400, 404):
                    with _LLM_LOCK:
                        _LLM_DISABLED.add(ep_id)
                    log(f"Free LLM {ep_id} HTTP {r.status_code} ({r.text[:110]}) -> skipping model")
                    break

                if r.status_code in (429, 503):
                    low_txt = r.text.lower()
                    # Daily quota exhausted -> disable for this run so we move straight to next free provider
                    if any(w in low_txt for w in ("daily", "per day", "quota exceeded", "rpd", "tpd")):
                        with _LLM_LOCK:
                            _LLM_DISABLED.add(ep_id)
                        log(f"Free LLM {ep_id} daily quota reached -> switching to next free provider")
                        break
                    with _LLM_LOCK:
                        now_ts = time.time()
                        should_log = now_ts >= _LLM_COOLDOWN_UNTIL.get(ep_id, 0.0)
                        _LLM_COOLDOWN_UNTIL[ep_id] = now_ts + 45.0
                    if should_log:
                        log(f"Free LLM {ep_id} HTTP {r.status_code} -> cooldown 45s")
                    break

                if not r.ok:
                    if attempt == max_retries - 1:
                        log(f"Free LLM {ep_id} HTTP {r.status_code}: {r.text[:130]}")
                        break
                    time.sleep(1.5)
                    continue

                try:
                    data = r.json()
                    choices = data.get("choices") or []
                    if not choices:
                        break
                    msg = choices[0].get("message") or {}
                    txt = str(msg.get("content") or "").strip()
                    if not txt:
                        break
                    _LLM_LOCAL.last_model = ep_id
                    if expect_json:
                        parsed = extract_json_block(txt)
                        if parsed is not None:
                            return True, parsed
                    else:
                        return True, txt
                except Exception:
                    time.sleep(1.0)
    return False, None


# Backwards-compatible alias
call_runware_llm = call_free_llm


# =============================================================================
# ZERO-TOKEN LOCAL REGEX/HTML DEADLINE EXTRACTOR (SAVES FREE API QUOTA!)
# =============================================================================
_ROLLING_LOCAL_RE = re.compile(
    r"(круглогодичн|круглый\s+год|постоянн\w+\s+набор|при[её]м\s+заявок\s+открыт\s+постоянно|"
    r"year[\-\s]?round|rolling\s+(admissions?|basis|applications?|deadlines?)|"
    r"applications?\s+(are\s+)?accepted\s+(year[\-\s]?round|ongoing|continuously))",
    re.IGNORECASE,
)

_REG_LINE_RE = re.compile(
    r"(при[её]м\s+заявок|регистрац|подач[аеи]\s+заявок|дедлайн|заявки\s+принима|"
    r"registration\s+(closes?|deadline|ends?|until|by)|application\s+deadline|"
    r"apply\s+by|submit\s+by|submissions?\s+(close|due)|deadline\s*:?)",
    re.IGNORECASE,
)

_NON_REG_STAGE_RE = re.compile(
    r"(заключител\w+|финальн\w+|финал|2[\-\s]?й\s*(тур|этап)|второй\s+(тур|этап)|"
    r"полуфинал|награжден|подведени[ея]\s+итогов|объявлени[ея]\s+результат|"
    r"final\s+round|stage\s*2|round\s*2|semifinal|award\s+ceremony|results?\s+announced)",
    re.IGNORECASE,
)

_RU_MONTH_MAP = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
_EN_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _extract_dates_from_text_segment(seg: str) -> List[str]:
    found: List[str] = []
    # ISO YYYY-MM-DD
    for m in re.finditer(r"\b(202[5-9])-(\d{2})-(\d{2})\b", seg):
        iso = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if is_valid_iso_date(iso):
            found.append(iso)
    # DD.MM.YYYY
    for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})\.(202[5-9])\b", seg):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            iso = f"{y:04d}-{mo:02d}-{d:02d}"
            if is_valid_iso_date(iso):
                found.append(iso)
    # Russian: "до 15 марта 2027" or "15 марта"
    for m in re.finditer(
        r"\b(\d{1,2})\s+(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йя]|июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)(?:\s+(202[5-9]))?\b",
        seg,
        re.IGNORECASE,
    ):
        d = int(m.group(1))
        m_raw = m.group(2).lower()
        mo = next((num for pref, num in _RU_MONTH_MAP.items() if m_raw.startswith(pref)), 0)
        if not mo or not (1 <= d <= 31):
            continue
        y = int(m.group(3)) if m.group(3) else TODAY.year
        try:
            dt = datetime.date(y, mo, d)
            if not m.group(3) and dt < TODAY:
                dt = datetime.date(y + 1, mo, d)
            found.append(dt.isoformat())
        except ValueError:
            continue
    # English: "March 15, 2027" or "15 March 2027"
    for m in re.finditer(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(202[5-9])\b",
        seg,
        re.IGNORECASE,
    ):
        mo = _EN_MONTH_MAP.get(m.group(1).lower()[:3], 0)
        d, y = int(m.group(2)), int(m.group(3))
        if mo and 1 <= d <= 31:
            iso = f"{y:04d}-{mo:02d}-{d:02d}"
            if is_valid_iso_date(iso):
                found.append(iso)
    return found


def try_local_regex_verify(c: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Resolve clear deadlines locally with 0 LLM tokens:
    - Year-round / rolling text -> rolling
    - Explicit registration deadline line (excluding Stage 2 / final / exam dates) -> exact
    """
    snippet = str(c.get("snippet") or "").strip()
    if not snippet:
        return None

    if _ROLLING_LOCAL_RE.search(snippet):
        return {
            "ok": True, "status": "rolling", "deadline_type": "rolling",
            "deadline_label": "Круглогодично", "deadline": None,
            "result_date": None, "og_image": c.get("og_image", ""),
            "method": "local:rolling", "quote": "Detected rolling/year-round text locally",
        }

    horizon = (TODAY + datetime.timedelta(days=365)).isoformat()
    upcoming_reg_dates: List[str] = []
    for seg in snippet.split(" | "):
        if not _REG_LINE_RE.search(seg):
            continue
        if _NON_REG_STAGE_RE.search(seg):
            continue
        for dt_iso in _extract_dates_from_text_segment(seg):
            if TODAY_ISO <= dt_iso <= horizon:
                upcoming_reg_dates.append(dt_iso)

    if upcoming_reg_dates:
        best_dl = min(upcoming_reg_dates)
        return {
            "ok": True, "status": "open", "deadline_type": "exact",
            "deadline_label": "", "deadline": best_dl,
            "result_date": None, "og_image": c.get("og_image", ""),
            "method": "local:regex", "quote": f"Extracted open registration date {best_dl} locally",
        }
    return None


# =============================================================================
# BATCH CYCLIC DEADLINE VERIFIER (15 URLS PER 1 LLM CALL!)
# =============================================================================
def normalize_deadline_mode(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in ("rolling", "year_round", "year-round", "always", "ongoing", "круглогодично"):
        return "rolling"
    if s in ("approx", "approximate", "period", "season", "примерно", "приблизительно"):
        return "approx"
    if s in ("projected", "estimated", "expected", "cyclic", "annual", "ожидается", "предполагаемый"):
        return "projected"
    if s in ("exact", "open", "dated"):
        return "exact"
    if s in ("closed", "expired", "ended"):
        return "expired"
    return "unknown"


def _parse_verified_llm_result(
    res: Dict[str, Any],
    og_img: str,
    method: str,
    fallback_old_dl: str = "",
) -> Dict[str, Any]:
    st = str(res.get("status") or "").lower().strip()
    dtype = normalize_deadline_mode(res.get("deadline_type") or res.get("deadlineMode") or st)
    dl_raw = str(res.get("deadline") or "").strip()
    dl = dl_raw[:10] if is_valid_iso_date(dl_raw[:10]) else None
    rd_raw = str(res.get("result_date") or "").strip()
    valid_rd = rd_raw[:10] if is_valid_iso_date(rd_raw[:10]) else None
    label = str(res.get("deadline_label") or res.get("approxDeadlineRu") or "").strip()[:80]
    quote = str(res.get("quote") or "")[:200]
    one_time_flag = any(w in quote.lower() for w in ("discontinued", "one-time", "permanently closed", "cancelled forever"))

    if st == "rolling" or dtype == "rolling":
        return {
            "ok": True, "status": "rolling", "deadline_type": "rolling",
            "deadline_label": label or "Круглогодично", "deadline": None,
            "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
        }

    if st == "approx" or dtype == "approx":
        fut_dl = dl if (dl and dl >= TODAY_ISO) else (shift_date_to_upcoming_cycle(dl) if dl else None)
        return {
            "ok": True, "status": "approx", "deadline_type": "approx",
            "deadline_label": label or format_ru_projected_label(fut_dl), "deadline": fut_dl,
            "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
        }

    if st == "projected" or dtype == "projected":
        src_dl = dl or (fallback_old_dl[:10] if is_valid_iso_date(fallback_old_dl[:10]) else None)
        proj_dl = src_dl if (src_dl and src_dl >= TODAY_ISO) else (shift_date_to_upcoming_cycle(src_dl) if src_dl else None)
        return {
            "ok": True, "status": "projected", "deadline_type": "projected",
            "deadline_label": label or format_ru_projected_label(proj_dl), "deadline": proj_dl,
            "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
        }

    if st == "open" or dtype == "exact":
        if dl and dl >= TODAY_ISO:
            return {
                "ok": True, "status": "open", "deadline_type": "exact",
                "deadline_label": label, "deadline": dl,
                "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
            }
        proj_dl = shift_date_to_upcoming_cycle(dl or fallback_old_dl)
        if proj_dl:
            return {
                "ok": True, "status": "projected", "deadline_type": "projected",
                "deadline_label": label or format_ru_projected_label(proj_dl), "deadline": proj_dl,
                "result_date": valid_rd, "og_image": og_img, "method": f"{method}+auto_proj", "quote": quote,
            }

    if st in ("closed", "expired") or dtype == "expired":
        if not one_time_flag:
            proj_dl = shift_date_to_upcoming_cycle(dl or fallback_old_dl)
            if proj_dl:
                return {
                    "ok": True, "status": "projected", "deadline_type": "projected",
                    "deadline_label": format_ru_projected_label(proj_dl), "deadline": proj_dl,
                    "result_date": valid_rd, "og_image": og_img, "method": f"{method}+cyclic_proj", "quote": quote,
                }
        past_dl = dl if (dl and dl < TODAY_ISO) else (TODAY - datetime.timedelta(days=1)).isoformat()
        return {
            "ok": True, "status": "closed", "deadline_type": "expired",
            "deadline_label": "", "deadline": past_dl,
            "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
        }

    if fallback_old_dl and is_valid_iso_date(fallback_old_dl[:10]):
        proj_dl = shift_date_to_upcoming_cycle(fallback_old_dl[:10])
        if proj_dl:
            return {
                "ok": True, "status": "projected", "deadline_type": "projected",
                "deadline_label": format_ru_projected_label(proj_dl), "deadline": proj_dl,
                "result_date": valid_rd, "og_image": og_img, "method": f"{method}+prev_dl_proj", "quote": "Projected from previous cycle",
            }

    return {
        "ok": True, "status": "unknown", "deadline_type": "unknown",
        "deadline_label": "", "deadline": None,
        "result_date": valid_rd, "og_image": og_img, "method": method, "quote": quote,
    }


def _crawl_one_for_batch(item: Tuple[str, Dict[str, Any]]) -> Dict[str, Any]:
    u_key, sample = item
    url = str(sample.get("url") or "").strip()
    status, site_text, og_img = crawl_organizer_site(url)
    compact_text = ""
    if status == 200 and site_text:
        low = site_text.lower()
        if "enable javascript" not in low and "just a moment..." not in low and "checking your browser" not in low:
            lines = [ln.strip() for ln in site_text.splitlines() if ln.strip()]
            date_lines = [ln for ln in lines if DATE_SNIPPET_RE.search(ln)]
            picked = lines[:4] + date_lines[:10]
            compact_text = " | ".join(picked)[:650]
    return {
        "u_key": u_key,
        "url": url,
        "title": str(sample.get("title") or sample.get("titleEn") or "")[:110],
        "title_en": str(sample.get("titleEn") or sample.get("title_en") or "")[:110],
        "organizer": str(sample.get("organizer") or "")[:70],
        "type": str(sample.get("type") or "Олимпиада"),
        "country": str(sample.get("country") or ""),
        "old_deadline": str(sample.get("deadline") or "")[:10],
        "http_status": status,
        "dead_parked": bool(site_text and DEAD_OR_PARKED_RE.search(site_text[:3000])),
        "snippet": compact_text,
        "og_image": og_img,
    }


def verify_url_batch(batch_items: List[Tuple[str, Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    """
    Crawl up to VERIFY_BATCH_SIZE (15) organizer sites concurrently, resolve obvious 404/parked
    locally, and classify all remaining sites in ONE single Runware LLM request!
    """
    results: Dict[str, Dict[str, Any]] = {}
    crawled: List[Dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        for c in pool.map(_crawl_one_for_batch, batch_items):
            crawled.append(c)

    need_llm: List[Dict[str, Any]] = []
    for c in crawled:
        if c["http_status"] in (404, 410):
            results[c["u_key"]] = {
                "ok": True, "status": "closed", "deadline_type": "expired",
                "deadline_label": "", "deadline": (TODAY - datetime.timedelta(days=1)).isoformat(),
                "result_date": None, "og_image": "", "method": f"http_{c['http_status']}",
                "quote": f"HTTP {c['http_status']}",
            }
        elif c["dead_parked"]:
            results[c["u_key"]] = {
                "ok": True, "status": "closed", "deadline_type": "expired",
                "deadline_label": "", "deadline": (TODAY - datetime.timedelta(days=1)).isoformat(),
                "result_date": None, "og_image": "", "method": "dead_or_parked",
                "quote": "Dead or parked domain",
            }
        else:
            local_res = try_local_regex_verify(c)
            if local_res:
                results[c["u_key"]] = local_res
            else:
                need_llm.append(c)

    if not need_llm:
        return results

    compact_payload = []
    for idx, c in enumerate(need_llm):
        compact_payload.append({
            "idx": idx,
            "title": c["title"],
            "title_en": c["title_en"],
            "organizer": c["organizer"],
            "type": c["type"],
            "url": c["url"],
            "old_dl": c["old_deadline"],
            "site_text": c["snippet"] or "(JS/empty page — use known annual/cyclic schedule if recognized)",
        })

    prompt = (
        f"You are an expert student-opportunities deadline analyst. Today's exact date is {TODAY_ISO}.\n"
        f"Below is a batch of {len(compact_payload)} student olympiads, hackathons, grants, research programs, and contests.\n"
        f"IMPORTANT: Cyclic / annual projected dates and approximate/rolling schedules ARE ENCOURAGED and MUCH better than 'unknown'!\n\n"
                f"CLASSIFICATION RULES for each item (STRICTLY ABOUT OPEN INITIAL REGISTRATION):\n"
        f'CRITICAL: NEVER use the date of Stage 2 / Final / Заключительный этап (which requires passing Stage 1) and NEVER use the competition/exam date itself as the registration deadline! Only use the OPEN INITIAL REGISTRATION deadline (отборочный / 1-й этап, дедлайн подачи заявки). If Stage 1 registration for the current season has already closed and only Stage 2/Final remains, classify as "projected" for NEXT season\'s Stage 1 registration!\n'
        f'1. "open" (deadline_type="exact"): site_text clearly states an upcoming OPEN INITIAL REGISTRATION deadline >= {TODAY_ISO} (NOT an exam date, NOT Stage 2/Final). Normalize ANY date format (US/EU/RU) to YYYY-MM-DD.\n'
        f'2. "projected" (deadline_type="projected"): recurring/annual event (e.g., Физтех, Высшая проба, Ломоносов, Технокубок, IYMC, USACO, etc.) where Stage 1 registration is closed/past or site_text is JS-protected/empty. Shift the typical annual OPEN REGISTRATION deadline to the NEXT cycle >= {TODAY_ISO} and write a short Russian label like "~15 ноя (ожидается)" or "~28 фев (ожидается)".\n'
        f'3. "approx" (deadline_type="approx"): seasonal/approximate timeframe (e.g. "весной 2027", "в конце февраля", "осенью 2027") — set deadline_label in Russian and optional approximate YYYY-MM-DD >= {TODAY_ISO}.\n'
        f'4. "rolling" (deadline_type="rolling"): year-round / continuous / ongoing / multiple monthly rounds (deadline=null, deadline_label="Круглогодично").\n'
        f'5. "closed": ONLY if explicitly a one-time past event that will never repeat (set quote="one-time discontinued").\n'
        f'6. "unknown": ONLY if completely unrecognizable AND zero date clues.\n\n'
        f"ITEMS:\n{json.dumps(compact_payload, ensure_ascii=False)}\n\n"
        f"Return ONLY a valid JSON array with one object per idx:\n"
        f'[{{"idx":0,"status":"open"|"projected"|"approx"|"rolling"|"closed"|"unknown",'
        f'"deadline_type":"exact"|"projected"|"approx"|"rolling"|"expired"|"unknown",'
        f'"deadline":"YYYY-MM-DD"|null,"deadline_label":"short Russian label","result_date":"YYYY-MM-DD"|null,"quote":"brief reason"}}]'
    )

    ok, parsed_arr = call_free_llm(prompt, expect_json=True, max_tokens=2800)
    used_model = getattr(_LLM_LOCAL, "last_model", "free-llm")
    by_idx: Dict[int, Dict[str, Any]] = {}
    if ok and isinstance(parsed_arr, list):
        for entry in parsed_arr:
            if isinstance(entry, dict) and entry.get("idx") is not None:
                try:
                    by_idx[int(entry["idx"])] = entry
                except Exception:
                    continue

    for idx, c in enumerate(need_llm):
        raw_res = by_idx.get(idx)
        if raw_res:
            method_tag = f"batch:{used_model}"
            results[c["u_key"]] = _parse_verified_llm_result(raw_res, c["og_image"], method_tag, fallback_old_dl=c["old_deadline"])
        else:
            if c["old_deadline"] and is_valid_iso_date(c["old_deadline"]):
                proj_dl = shift_date_to_upcoming_cycle(c["old_deadline"])
                results[c["u_key"]] = {
                    "ok": True, "status": "projected", "deadline_type": "projected",
                    "deadline_label": format_ru_projected_label(proj_dl), "deadline": proj_dl,
                    "result_date": None, "og_image": c["og_image"], "method": "fallback_prev_dl",
                    "quote": "Projected from previous cycle",
                }
            else:
                results[c["u_key"]] = {
                    "ok": False, "status": "transient_error", "deadline_type": "unknown",
                    "deadline_label": "", "deadline": None, "result_date": None,
                    "og_image": c["og_image"], "method": "batch_miss", "quote": "",
                }

    return results


# =============================================================================
# AI REAL OPPORTUNITY DISCOVERY (CYCLIC + ROLLING + EXACT, BALANCED REGIONS)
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
    existing_titles: Set[str],
    existing_urls: Set[str],
    count: int = 22,
) -> List[Dict[str, Any]]:
    horizon_iso = (TODAY + datetime.timedelta(days=300)).isoformat()
    yr2 = TODAY.year + 1

    is_cis = any(k in region_ru for k in ("Россия", "Казахстан", "Украина"))
    if is_cis:
        country_kw = "Казахстан" if "Казахстан" in region_ru else ("Украина" if "Украина" in region_ru else "Россия")
        q = f"{kind_ru} по {subj_ru} {country_kw} {yr2} регистрация олимпиада конкурс"
    else:
        q = f"international student {subj_en} {kind_ru} competition grant {yr2} deadline"

    snippets = web_search_snippets(q, max_results=7)
    search_context = format_search_results(snippets) if snippets else "(No search snippets — use well-known real official recurring programs.)"

    city_rule = (
        'For "Онлайн" format, ALWAYS set city="". Only set a real city for "Офлайн" events.'
        if "Москва" not in region_ru
        else 'For "Онлайн" format, ALWAYS set city="". For "Офлайн" events, prefer Saint Petersburg and regional hubs, not only Moscow.'
    )

    prompt = (
        f"Today's exact date is {TODAY_ISO}.\n"
        f"Generate up to {count} REAL, well-known student opportunities (ages 13–25) matching:\n"
        f"- Subject: {subj_ru} ({subj_en})\n"
        f"- Region: {region_ru} ({region_en})\n"
        f"- Type: {kind_ru} ({ev_type})\n\n"
        f"WEB CONTEXT:\n---\n{search_context}\n---\n\n"
        f"RULES:\n"
        f"1. Mix of EXACT open deadlines (deadline between {TODAY_ISO} and {horizon_iso}, deadlineMode='exact'), "
        f"CYCLIC/ANNUAL recurring events (deadlineMode='projected', next cycle date >= {TODAY_ISO}, approxDeadlineRu='~15 окт (ожидается)'), "
        f"APPROXIMATE windows (deadlineMode='approx', approxDeadlineRu='весной 2027' / 'в конце февраля'), "
        f"and ROLLING year-round programs/contests (deadlineMode='rolling', deadline=null, approxDeadlineRu='Круглогодично').\n"
        f"2. Every event MUST have a real official organizer URL (never invent fake domains).\n"
        f"3. Do NOT include blocked organizations, closed continuation stages (2-й тур/заключительный/финальный этап), or duplicate sub-tracks of the same event (e.g. only ONE entry per olympiad/URL). ALWAYS use the OPEN INITIAL REGISTRATION deadline, NEVER the competition/exam date!\n"
        f"4. {city_rule}\n"
        f'5. Format must be "Онлайн" or "Офлайн". Return ONLY a valid JSON array.\n\n'
        f"Keys: title, titleEn, organizer, url, format, country, city, minAge, maxAge, paid, costRu, costEn, "
        f"deadline, deadlineMode, approxDeadlineRu, approxDeadlineEn, resultDate, "
        f"summaryRu, summaryEn, whyRu, whyEn, thinkRu, thinkEn, prizeRu, prizeEn"
    )

    ok, data = call_free_llm(prompt, expect_json=True, max_tokens=4096)
    if not ok or not isinstance(data, list):
        return []

    accepted: List[Dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not is_safe_public_url(url) or len(title) < 5:
            continue
        if BLOCKED_RE.search(f"{title} {raw.get('organizer', '')} {raw.get('summaryRu', '')}"):
            continue
        if CLOSED_STAGE_RE.search(f"{title} {raw.get('titleEn', '')}"):
            continue

        norm_key = make_stable_id(url, title)
        t_key = normalize_title_key(title)
        u_norm = normalize_url(url)
        if norm_key in existing_keys or (t_key and t_key in existing_titles) or (u_norm and u_norm in existing_urls):
            continue
        existing_keys.add(norm_key)
        if t_key:
            existing_titles.add(t_key)
        if u_norm:
            existing_urls.add(u_norm)

        mode = normalize_deadline_mode(raw.get("deadlineMode"))
        dl_raw = str(raw.get("deadline") or "").strip()[:10]
        dl = dl_raw if is_valid_iso_date(dl_raw) else None

        if mode == "rolling":
            dl = None
            approx_ru = str(raw.get("approxDeadlineRu") or "Круглогодично").strip()
            approx_en = str(raw.get("approxDeadlineEn") or "Year-round").strip()
            status_val = "rolling"
        elif mode == "approx":
            if dl and dl < TODAY_ISO:
                dl = shift_date_to_upcoming_cycle(dl)
            approx_ru = str(raw.get("approxDeadlineRu") or format_ru_projected_label(dl)).strip()
            approx_en = str(raw.get("approxDeadlineEn") or "Approx. upcoming season").strip()
            status_val = "approx"
        elif mode == "projected" or (mode == "exact" and (not dl or dl < TODAY_ISO)):
            mode = "projected"
            dl = shift_date_to_upcoming_cycle(dl) if dl else (TODAY + datetime.timedelta(days=75)).isoformat()
            approx_ru = str(raw.get("approxDeadlineRu") or format_ru_projected_label(dl)).strip()
            approx_en = str(raw.get("approxDeadlineEn") or f"~{dl} (est.)").strip()
            status_val = "projected"
        elif mode == "exact" and dl and dl >= TODAY_ISO:
            approx_ru = ""
            approx_en = ""
            status_val = "open"
        else:
            mode = "projected"
            dl = (TODAY + datetime.timedelta(days=90)).isoformat()
            approx_ru = format_ru_projected_label(dl)
            approx_en = f"~{dl} (est.)"
            status_val = "projected"

        rd_raw = str(raw.get("resultDate") or "").strip()[:10]
        rd = rd_raw if is_valid_iso_date(rd_raw) else None

        min_age = int(raw.get("minAge") or 13)
        max_age = int(raw.get("maxAge") or 22)
        fmt = "Офлайн" if str(raw.get("format") or "").strip().lower() in ("офлайн", "offline") else "Онлайн"
        paid = bool(raw.get("paid", False))

        raw_country = str(raw.get("country") or "").strip()
        if not raw_country and level != "Международный":
            if "Казахстан" in region_ru:
                raw_country = "Казахстан"
            elif "Украина" in region_ru:
                raw_country = "Украина"
            elif "Россия" in region_ru:
                raw_country = "Россия"

        clean_city = str(raw.get("city") or "").strip() if fmt == "Офлайн" else ""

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
            "country": raw_country,
            "city": clean_city,
            "minAge": max(10, min(min_age, 25)),
            "maxAge": max(min_age, min(max_age, 99)),
            "age": f"{min_age}+" if max_age >= 30 else f"{min_age}–{max_age}",
            "paid": paid,
            "costRu": str(raw.get("costRu") or ("Платно" if paid else "Бесплатно")).strip(),
            "costEn": str(raw.get("costEn") or ("Paid" if paid else "Free")).strip(),
            "organizer": str(raw.get("organizer") or "Официальный организатор").strip(),
            "deadline": dl,
            "deadlineMode": mode,
            "deadline_type": mode,
            "deadline_label": approx_ru,
            "approxDeadlineRu": approx_ru,
            "approxDeadlineEn": approx_en,
            "resultDate": rd,
            "deadlineStatus": status_val,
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
            "tags": [subj_ru, subj_en, kind_ru, level, mode],
            "image": "",
        })
    return accepted


# =============================================================================
# MAIN PIPELINE
# =============================================================================
def needs_verification(row: Dict[str, Any], url_cache: Dict[str, Any]) -> Tuple[bool, int]:
    """
    Verify each deadline ONCE and do not re-check on every run:
    - Trusts Supabase's own verified_at / deadline_type even if local cache is empty.
    - Exact upcoming deadlines: recheck at most once per RECHECK_DAYS (14d), or if expired.
    - Rolling / projected / approx deadlines: recheck only once per CYCLIC_RECHECK_DAYS (90d).
    - Never-verified or unknown rows: check with high priority.
    """
    if FORCE_RECHECK:
        return True, 100
    u_key = normalize_url(row.get("url", ""))
    if not u_key:
        return False, 0

    entry = url_cache.get(u_key) or {}
    dl = str(row.get("deadline") or "").strip()[:10]
    row_mode = normalize_deadline_mode(row.get("deadline_type") or row.get("deadline_mode") or row.get("deadlineMode"))
    row_st = str(row.get("deadline_status") or row.get("deadlineStatus") or "").lower()

    # Take the most recent verified_at from either Supabase row or local cache
    row_ver_at = str(row.get("deadline_verified_at") or row.get("verified_at") or row.get("verifiedAt") or "")[:10]
    cache_ver_at = str(entry.get("verified_at") or "")[:10]
    last_ver_str = max(row_ver_at, cache_ver_at) if (is_valid_iso_date(row_ver_at) or is_valid_iso_date(cache_ver_at)) else ""

    # Never verified at all -> check now
    if not last_ver_str:
        return True, 95

    try:
        age_days = (TODAY - datetime.date.fromisoformat(last_ver_str)).days
    except Exception:
        return True, 90

    # Permanently dead (404/410/parked) -> never recheck for 180 days
    entry_method = str(entry.get("method") or "")
    if (row_st in ("closed", "expired") or row_mode == "expired") and entry_method.startswith(("http_404", "http_410", "dead_or_parked")):
        return (age_days >= 180), 10

    # Already has a valid rolling / projected / approx deadline -> do NOT re-check for 90 days!
    if row_mode in ("rolling", "projected", "approx") or row_st in ("rolling", "projected", "approx"):
        return (age_days >= CYCLIC_RECHECK_DAYS), 25

    # Already has a valid future exact deadline -> do NOT re-check for RECHECK_DAYS (14 days)
    if is_valid_iso_date(dl) and dl >= TODAY_ISO:
        return (age_days >= RECHECK_DAYS), 40

    # Exact deadline has passed -> re-check to shift to next annual cycle
    if is_valid_iso_date(dl) and dl < TODAY_ISO:
        return (age_days >= SOON_RECHECK_DAYS), 80

    # Unknown status -> re-check only if older than 7 days (avoid burning calls every single day)
    return (age_days >= SOON_RECHECK_DAYS), 70

def is_active_dated(r: Dict[str, Any]) -> bool:
    st = str(r.get("deadline_status") or r.get("deadlineStatus") or "").lower()
    mode = normalize_deadline_mode(r.get("deadline_type") or r.get("deadline_mode") or r.get("deadlineMode"))
    if mode == "expired" or st in ("closed", "expired"):
        return False
    if mode in ("rolling", "projected", "approx") or st in ("rolling", "projected", "approx"):
        return True
    dl = str(r.get("deadline") or "").strip()
    if dl and is_valid_iso_date(dl) and dl >= TODAY_ISO:
        return True
    return False


def count_active(rows: List[Dict[str, Any]]) -> int:
    return sum(1 for r in rows if is_active_dated(r))


def summarize_catalog(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    c = {"active": 0, "exact": 0, "projected": 0, "approx": 0, "rolling": 0, "expired": 0, "unknown": 0}
    for r in rows:
        st = str(r.get("deadline_status") or r.get("deadlineStatus") or "").lower()
        mode = normalize_deadline_mode(r.get("deadline_type") or r.get("deadline_mode") or r.get("deadlineMode"))
        dl = str(r.get("deadline") or "").strip()
        if mode == "expired" or st in ("closed", "expired"):
            c["expired"] += 1
        elif mode == "rolling" or st == "rolling":
            c["rolling"] += 1
            c["active"] += 1
        elif mode == "projected" or st == "projected":
            c["projected"] += 1
            c["active"] += 1
        elif mode == "approx" or st == "approx":
            c["approx"] += 1
            c["active"] += 1
        elif dl and is_valid_iso_date(dl) and dl >= TODAY_ISO:
            c["exact"] += 1
            c["active"] += 1
        else:
            c["unknown"] += 1
    return c


def main() -> int:
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        log("ERROR: SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in GitHub Secrets.")
        return 1

    log(f"=== NexUp v9 (100% FREE / Clean Subject-Locked Photos + Zero Off-Topic) started ({TODAY_ISO}) ===")
    log(
        f"Limits: verify={MAX_VERIFY_PER_RUN} (batch={VERIFY_BATCH_SIZE}) | "
        f"discover={MAX_DISCOVER_PER_RUN} | covers={MAX_COVERS_PER_RUN} | time_budget={MAX_RUN_MINUTES}m"
    )
    active_llm_ids = [ep["id"] for ep in FREE_LLM_ENDPOINTS]
    if active_llm_ids:
        log(f"Free LLM cascade ({len(active_llm_ids)}): {active_llm_ids} | pacing={LLM_MIN_INTERVAL}s")
    else:
        log("No LLM keys configured -> running in 100% zero-token local HTML/regex + cyclic mode!")
    log(
        f"Free Clean Subject Covers: Pixabay/Pexels + Openverse=ON + Wikimedia=ON (strict off-topic filter) + Pixabay={'ON' if PIXABAY_API_KEY else 'OFF'} + Openverse=ON + Wikimedia=ON | Pillow={'ON' if PILImage else 'OFF'}"
    )

    sb = SupabaseClient(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    sb.discover_schema()
    sb.ensure_covers_bucket()

    cache = load_cache()
    url_cache: Dict[str, Any] = cache.setdefault("urls", {})
    cover_cache: Dict[str, str] = cache.setdefault("covers", {})
    used_og_urls: Set[str] = set(cache.get("used_og_urls") or [])
    used_pexels_ids: Set[str] = set(cache.get("used_pexels_ids") or [])
    used_pixabay_ids: Set[str] = set(cache.get("used_pixabay_ids") or [])
    used_commons_ids: Set[str] = set(cache.get("used_commons_ids") or [])
    used_bing_urls: Set[str] = set(cache.get("used_bing_urls") or [])
    used_openverse_ids: Set[str] = set(cache.get("used_openverse_ids") or [])
    used_img_hashes: Set[str] = set(cache.get("used_img_hashes") or [])

    existing_rows = sb.fetch_all_activities()
    start_summary = summarize_catalog(existing_rows)
    log(f"Loaded {len(existing_rows)} rows from Supabase. Breakdown: {start_summary}")

    existing_by_id: Dict[str, Dict[str, Any]] = {str(r["id"]): r for r in existing_rows if r.get("id")}
    existing_keys: Set[str] = set(existing_by_id.keys())
    existing_titles: Set[str] = set()
    existing_urls: Set[str] = set()
    for r in existing_rows:
        existing_keys.add(make_stable_id(r.get("url", ""), r.get("title", "")))
        tk = normalize_title_key(r.get("title", ""))
        if tk:
            existing_titles.add(tk)
        un = normalize_url(r.get("url", ""))
        if un:
            existing_urls.add(un)

    seeds_to_add = [s for s in FLAGSHIP_SEEDS if s["id"] not in existing_by_id]
    if seeds_to_add:
        log(f"Adding {len(seeds_to_add)} flagship seed programs...")
        for s in seeds_to_add:
            existing_by_id[s["id"]] = dict(s)
            existing_rows.append(dict(s))

    og_hints_by_id: Dict[str, str] = {}
    covers_done_total = 0

    # Track all permanent covers already assigned in Supabase to prevent any duplicate cover URLs
    cover_url_owners: Dict[str, str] = {}
    for _r in existing_rows:
        _rid = str(_r.get("id") or "")
        _img = str(_r.get("image") or _r.get("cover_url") or _r.get("og_image") or "").strip()
        if _rid and is_permanent_nexup_cover(_img):
            if _img not in cover_url_owners:
                cover_url_owners[_img] = _rid
                cover_cache[_rid] = _img

    def _run_cover_generation(limit_count: int, label: str) -> int:
        if limit_count <= 0 or not sb.storage_ready or time_budget_exceeded(reserve_minutes=3.0):
            return 0
        # Wikimedia Commons + official og:image work even with 0 image API keys!
        cover_candidates: List[Dict[str, Any]] = []
        for row in existing_by_id.values():
            if not is_active_dated(row):
                continue
            rid_c = str(row.get("id") or "")
            cur_img = str(row.get("image") or row.get("cover_url") or row.get("og_image") or "").strip()
            if not FORCE_REGEN_COVERS and is_permanent_nexup_cover(cur_img) and cover_url_owners.get(cur_img, rid_c) == rid_c:
                continue
            cover_candidates.append(row)

        cover_candidates.sort(key=lambda r: str(r.get("deadline") or "9999-12-31"))
        cover_batch = cover_candidates[:limit_count]
        log(f"[{label}] Active cards needing unique photo covers: {len(cover_candidates)} (processing {len(cover_batch)}).")
        if not cover_batch:
            return 0

        pending_flush: List[Dict[str, Any]] = []
        total_saved = 0

        def _cover_worker(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            rid = str(row.get("id") or "")
            u_key = normalize_url(str(row.get("url") or ""))
            og_hint = og_hints_by_id.get(rid) or (url_cache.get(u_key) or {}).get("og_image", "")
            new_url = ensure_cover_for_row(row, sb, cover_cache, used_og_urls, used_pexels_ids, used_pixabay_ids=used_pixabay_ids, used_commons_ids=used_commons_ids, used_bing_urls=used_bing_urls, used_openverse_ids=used_openverse_ids, used_img_hashes=used_img_hashes, og_hint_url=og_hint)
            if not new_url:
                return None
            with _COVER_LOCK:
                cover_url_owners[new_url] = rid
            patched = dict(row)
            patched["image"] = new_url
            patched["cover_url"] = new_url
            patched["og_image"] = new_url
            if patched.get("format") == "Онлайн":
                patched["city"] = ""
            return patched

        for c_off in range(0, len(cover_batch), 24):
            if time_budget_exceeded(reserve_minutes=3.0):
                log(f"[{label}] Time budget reached — stopping covers cleanly.")
                break
            sub_chunk = cover_batch[c_off : c_off + 24]
            with concurrent.futures.ThreadPoolExecutor(max_workers=COVER_CONCURRENCY) as pool:
                for res_row in pool.map(_cover_worker, sub_chunk):
                    if res_row:
                        pending_flush.append(res_row)
                        existing_by_id[str(res_row["id"])] = res_row
            if pending_flush:
                total_saved += sb.upsert_activities(pending_flush)
                pending_flush.clear()
                log(f"[{label}] Progress: saved {total_saved}/{len(cover_batch)} covers to Supabase...")
                cache["used_og_urls"] = sorted(used_og_urls)
                cache["used_pexels_ids"] = sorted(used_pexels_ids)
                cache["used_pixabay_ids"] = sorted(used_pixabay_ids)
                cache["used_commons_ids"] = sorted(used_commons_ids)
                cache["used_bing_urls"] = sorted(used_bing_urls)
                cache["used_openverse_ids"] = sorted(used_openverse_ids)
                cache["used_img_hashes"] = sorted(used_img_hashes)
                save_cache(cache)

        return total_saved

    # STEP 0 (FAST): Covers for top active cards (if verify & discover are 0, run ALL covers right away!)
    fast_cover_lim = MAX_COVERS_PER_RUN if (MAX_VERIFY_PER_RUN <= 0 and MAX_DISCOVER_PER_RUN <= 0) else min(300, MAX_COVERS_PER_RUN)
    covers_done_total += _run_cover_generation(fast_cover_lim, "COVERS-FAST")

    # STEP 1: BATCH LIVE + CYCLIC DEADLINE VERIFICATION (15 URLs / 1 LLM call)
    url_to_rows: Dict[str, List[Dict[str, Any]]] = {}
    url_priority: Dict[str, int] = {}
    for row in existing_rows:
        url = str(row.get("url") or "").strip()
        if not is_safe_public_url(url):
            continue
        should, prio = needs_verification(row, url_cache)
        if should:
            u_key = normalize_url(url)
            url_to_rows.setdefault(u_key, []).append(row)
            url_priority[u_key] = max(url_priority.get(u_key, 0), prio)

    urls_ranked = sorted(url_to_rows.keys(), key=lambda k: url_priority.get(k, 0), reverse=True)
    batch_urls = urls_ranked[:MAX_VERIFY_PER_RUN]
    log(f"Unique URLs needing verification: {len(urls_ranked)} (checking {len(batch_urls)} in batches of {VERIFY_BATCH_SIZE}).")

    stats = {"open": 0, "projected": 0, "approx": 0, "rolling": 0, "closed": 0, "unknown": 0, "transient_error": 0}
    done_v = 0
    total_verified_upserted = 0

    for b_start in range(0, len(batch_urls), VERIFY_BATCH_SIZE):
        if time_budget_exceeded(reserve_minutes=10.0):
            log("Time budget / credit limit reached during Step 1 — moving to next step cleanly.")
            break
        chunk_keys = batch_urls[b_start : b_start + VERIFY_BATCH_SIZE]
        chunk_items = [(uk, url_to_rows[uk][0]) for uk in chunk_keys]
        batch_res = verify_url_batch(chunk_items)

        batch_rows_to_save: List[Dict[str, Any]] = []
        for u_key in chunk_keys:
            done_v += 1
            res = batch_res.get(u_key)
            if not res or not res.get("ok"):
                stats["transient_error"] += 1
                continue

            st = res["status"]
            stats[st] = stats.get(st, 0) + 1
            sample_t = str(url_to_rows[u_key][0].get("title") or u_key)[:46]
            dl_show = res.get("deadline_label") or res.get("deadline") or "—"
            log(f"  [VERIFY {done_v}/{len(batch_urls)} | {res.get('method', '')}] {sample_t} -> {res.get('deadline_type', st)}: {dl_show}")

            url_cache[u_key] = {
                "v": CACHE_SCHEMA_VER,
                "status": st,
                "deadline_type": res.get("deadline_type", "unknown"),
                "deadline_label": res.get("deadline_label", ""),
                "deadline": res.get("deadline"),
                "result_date": res.get("result_date"),
                "og_image": res.get("og_image", ""),
                "verified_at": TODAY_ISO,
                "method": res.get("method"),
                "quote": res.get("quote", ""),
            }

            for row in url_to_rows[u_key]:
                patched = dict(row)
                patched["deadline"] = res.get("deadline")
                if res.get("result_date"):
                    patched["resultDate"] = res["result_date"]
                d_type = res.get("deadline_type") or ("exact" if (st == "open" and res.get("deadline")) else (st if st in ("rolling", "projected", "approx") else "unknown"))
                patched["deadline_type"] = d_type
                patched["deadline_label"] = str(res.get("deadline_label") or "")
                patched["deadlineStatus"] = st
                patched["verifiedAt"] = TODAY_ISO
                if patched.get("format") == "Онлайн":
                    patched["city"] = ""
                if res.get("og_image"):
                    og_hints_by_id[str(patched["id"])] = res["og_image"]
                batch_rows_to_save.append(patched)
                existing_by_id[str(patched["id"])] = patched

        if batch_rows_to_save:
            total_verified_upserted += sb.upsert_activities(batch_rows_to_save)
            save_cache(cache)

    log(f"Step 1 done! Upserted {total_verified_upserted} verified rows. Breakdown: {stats}")

    # STEP 2: DISCOVER NEW OPPORTUNITIES (ROTATING REGIONS EVERY CALL!)
    cur_summary = summarize_catalog(list(existing_by_id.values()))
    current_active = cur_summary["active"]
    deficit = max(0, TARGET_ACTIVE_COUNT - current_active)
    log(f"Catalog after Step 1: {cur_summary} (target: {TARGET_ACTIVE_COUNT}, deficit: {deficit}).")

    if deficit > 0 and MAX_DISCOVER_PER_RUN > 0 and FREE_LLM_ENDPOINTS and not _ALL_LLM_EXHAUSTED:
        to_discover = min(deficit, MAX_DISCOVER_PER_RUN)
        discovered_all: List[Dict[str, Any]] = []
        cursor = int(cache.get("cursor") or 0)
        combos = len(SUBJECTS_66) * len(DISCOVERY_REGIONS) * len(DISCOVERY_TYPES)
        attempts = 0
        max_calls = max(40, (to_discover // 10) + 25)

        while len(discovered_all) < to_discover and attempts < max_calls:
            if time_budget_exceeded(reserve_minutes=6.0) or _ALL_LLM_EXHAUSTED:
                log("Time budget / credit limit reached during Step 2 — moving to Step 3 cleanly.")
                break

            idx = (cursor + attempts) % combos
            r_idx = idx % len(DISCOVERY_REGIONS)
            s_idx = (idx // len(DISCOVERY_REGIONS)) % len(SUBJECTS_66)
            t_idx = (idx // (len(DISCOVERY_REGIONS) * len(SUBJECTS_66))) % len(DISCOVERY_TYPES)
            subj_ru, subj_en, cat = SUBJECTS_66[s_idx]
            reg_ru, reg_en, lvl = DISCOVERY_REGIONS[r_idx]
            kind_ru, ev_type = DISCOVERY_TYPES[t_idx]

            log(f"Discovering: {subj_ru} | {reg_ru} | {kind_ru} ...")
            batch = discover_real_opportunities(
                subj_ru, subj_en, cat, reg_ru, reg_en, lvl, kind_ru, ev_type,
                existing_keys, existing_titles, existing_urls, count=22,
            )
            attempts += 1

            if batch:
                for item in batch:
                    existing_by_id[str(item["id"])] = item
                n_ins = sb.upsert_activities(batch)
                discovered_all.extend(batch)
                used_m = getattr(_LLM_LOCAL, "last_model", "free-llm")
                preview = ", ".join(
                    f"{str(it.get('title') or '')[:26]} [{it.get('deadline_type')}: {it.get('deadline_label') or it.get('deadline')}]"
                    for it in batch[:3]
                )
                log(f"  [DISCOVER | {used_m}] +{n_ins} (total: {len(discovered_all)}/{to_discover}) -> {preview}")

        cache["cursor"] = (cursor + attempts) % combos
        save_cache(cache)

    # STEP 3: GENERATE COVERS FOR NEWLY VERIFIED / DISCOVERED CARDS
    remaining_covers = max(0, MAX_COVERS_PER_RUN - covers_done_total)
    if remaining_covers > 0 and not time_budget_exceeded(reserve_minutes=3.0):
        covers_done_total += _run_cover_generation(remaining_covers, "COVERS-NEW")

    cache["used_og_urls"] = sorted(used_og_urls)
    cache["used_pexels_ids"] = sorted(used_pexels_ids)
    cache["used_pixabay_ids"] = sorted(used_pixabay_ids)
    cache["used_commons_ids"] = sorted(used_commons_ids)
    cache["used_bing_urls"] = sorted(used_bing_urls)
    cache["used_openverse_ids"] = sorted(used_openverse_ids)
    cache["used_img_hashes"] = sorted(used_img_hashes)
    save_cache(cache)

    final_summary = summarize_catalog(list(existing_by_id.values()))
    log(f"=== Sync complete! Covers saved: {covers_done_total} | Final catalog: {final_summary} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
