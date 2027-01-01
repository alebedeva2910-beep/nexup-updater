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
    ("Наставничество", "Mentoring", "Social Sciences"),
    ("Рисование", "Drawing", "Humanities"),
    ("Иллюстрация", "Illustration", "Humanities"),
    ("Скалолазание", "Rock Climbing", "Sports"),
    ("Волейбол", "Volleyball", "Sports"),
    ("Футбол", "Football", "Sports"),
    ("Баскетбол", "Basketball", "Sports"),
    ("Плавание", "Swimming", "Sports"),
    ("Теннис", "Tennis", "Sports"),
    ("Туризм", "Tourism", "Sports"),
    ("Ориентирование", "Orienteering", "Sports"),
    ("Лёгкая атлетика", "Athletics", "Sports"),
    ("Велоспорт", "Cycling", "Sports"),
    ("Лыжи", "Skiing", "Sports"),
    ("Бег", "Running", "Sports"),
    ("Йога", "Yoga", "Sports"),
    ("Книги", "Books", "Hobbies"),
    ("Путешествия", "Travel", "Hobbies"),
    ("Настольные игры", "Board Games", "Hobbies"),
    ("Сделай сам", "DIY", "Hobbies"),
]

# Balanced regions — rotated on EVERY single discovery call (no Moscow overload!)
DISCOVERY_REGIONS = [
    ("Международный онлайн", "Global Online (Open Worldwide)", "Международный"),
    ("Беларусь", "Belarus (Minsk, Gomel, Brest, Grodno, Vitebsk & National)", "Национальный"),
    ("США (онлайн для поступления)", "USA Online Competitions, Research & Scholarships Open Worldwide", "Международный"),
    ("Китай (онлайн для поступления)", "China Online University Programs, Science Awards & Scholarships Open Worldwide", "Международный"),
    ("Европа — Германия и Франция (онлайн)", "Europe — Germany, France & UK Online Programs & Contests Open Worldwide", "Международный"),
    ("Россия — регионы (Казань, Новосибирск, Екатеринбург, Нижний Новгород, Томск, Сочи, Самара, Уфа, Владивосток)", "Russia Regional Cities (NOT Moscow)", "Городской"),
    ("Казахстан", "Kazakhstan (Astana, Almaty, Shymkent & National)", "Национальный"),
    ("Украина", "Ukraine (Kyiv, Lviv, Kharkiv, Odesa & National)", "Национальный"),
    ("Россия", "Russia All-Russian & University Online Programs", "Национальный"),
    ("Россия — Санкт-Петербург и Москва", "Saint Petersburg & Moscow Offline/Hybrid", "Городской"),
]

DISCOVERY_TYPES = [
    ("Олимпиада", "Олимпиады и соревнования"),
    ("Исследование", "Исследования и лаборатории"),
    ("Хакатон", "Хакатоны и командные проекты"),
    ("Конкурс", "Конкурсы и проекты"),
    ("Программа", "Образовательные программы"),
    ("Стажировка", "Стажировки"),
    ("Спорт", "Спортивные соревнования"),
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

    {"id": "act-sport-climb-1", "title": "Всероссийские юношеские соревнования и фестивали по скалолазанию (ФСР)", "titleEn": "All-Russian Youth Rock Climbing Competitions & Festivals (CFR)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Скалолазание", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 21, "age": "13–21", "paid": False, "costRu": "Бесплатно / стартовый взнос", "costEn": "Free / entry fee", "organizer": "Федерация скалолазания России", "deadline": "2027-03-15", "deadline_type": "projected", "deadline_label": "~15 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные первенства, кубки и открытые молодёжные фестивали по боулдерингу, трудности и скорости по всей России.", "summaryEn": "Official youth championships, cups, and open festivals in bouldering, lead, and speed climbing across Russia.", "whyRu": "Отличный шанс выполнить спортивный разряд, проверить трассы от лучших постановщиков и познакомиться с комьюнити скалолазов.", "whyEn": "Great way to earn official athletic ranks, try routes by top setters, and meet the climbing community.", "thinkRu": "Для официальных стартов ФСР потребуется медицинский допуск и страховка спортсмена.", "thinkEn": "Official federation starts require a medical clearance and sports insurance.", "prizeRu": "Медали, разряды, кубки и экипировка от партнёров", "prizeEn": "Medals, official rankings, cups, and climbing gear", "url": "https://rusclimbing.ru/"},
    {"id": "act-sport-climb-2", "title": "Открытые фестивали боулдеринга и трудности BigWall & LimeStone", "titleEn": "BigWall & LimeStone Open Bouldering & Lead Festivals", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Скалолазание", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Entry fee", "organizer": "Скалодромы BigWall / LimeStone", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Регулярные открытые любительские и юношеские фестивали скалолазания в Москве с трассами от новичков до профи.", "summaryEn": "Regular open youth and amateur climbing festivals in Moscow with routes from beginner to pro levels.", "whyRu": "Можно участвовать без спортивного разряда, атмосфера фестиваля и десятки новых трасс за один день.", "whyEn": "No prior ranking required, lively festival vibe, and dozens of fresh routes in one day.", "thinkRu": "Регистрация на популярные сеты закрывается заранее из-за лимита участников на скалодроме.", "thinkEn": "Popular climbing sessions fill up early due to gym capacity limits.", "prizeRu": "Призы от скалодромов, магнезия, абонементы и мерч", "prizeEn": "Gym passes, chalk, climbing gear, and merch", "url": "https://bigwallsport.ru/"},
    {"id": "act-sport-climb-3", "title": "Международные юношеские кубки по скалолазанию (IFSC Youth)", "titleEn": "IFSC Youth World Championships & Open Climbing Cups", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Скалолазание", "level": "Международный", "format": "Офлайн", "country": "", "city": "", "minAge": 14, "maxAge": 20, "age": "14–20", "paid": False, "costRu": "Через национальную федерацию", "costEn": "Via national federation", "organizer": "IFSC (International Federation of Sport Climbing)", "deadline": "2027-06-01", "deadline_type": "projected", "deadline_label": "~1 июн (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный международный календарь юношеских соревнований по спортивному скалолазанию в дисциплинах Lead, Boulder и Speed.", "summaryEn": "International youth sport climbing calendar across Lead, Boulder, and Speed disciplines.", "whyRu": "Международный рейтинг, опыт выступлений мирового уровня и сильнейшая конкуренция.", "whyEn": "World ranking points, international competition experience, and top-level routes.", "thinkRu": "Отбор и заявки подаются через аккредитованные национальные федерации.", "thinkEn": "Qualification and entries go through national climbing federations.", "prizeRu": "Международные медали и мировой юниорский рейтинг IFSC", "prizeEn": "International medals and IFSC world youth ranking", "url": "https://www.ifsc-climbing.org/"},
    {"id": "act-sport-volley-1", "title": "Всероссийские юношеские и школьные турниры по волейболу (ВФВ)", "titleEn": "All-Russian Youth & School Volleyball Tournaments (VFV)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Волейбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 20, "age": "13–20", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Всероссийская федерация волейбола", "deadline": "2027-02-20", "deadline_type": "projected", "deadline_label": "~20 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные турниры по классическому и пляжному волейболу среди школьных и молодёжных команд.", "summaryEn": "Official indoor and beach volleyball tournaments for school and youth teams.", "whyRu": "Командный драйв, регулярная игровая практика и возможность попасть в сборные региона.", "whyEn": "Great team energy, regular match experience, and scouting for regional teams.", "thinkRu": "Нужна заявка от школьной, клубной или любительской команды (от 6 человек).", "thinkEn": "Requires a team roster (6+ players) from a school or local club.", "prizeRu": "Кубки, медали, волейбольная форма и спортивные разряды", "prizeEn": "Trophies, medals, uniforms, and athletic ranks", "url": "https://volley.ru/"},
    {"id": "act-sport-volley-2", "title": "Студенческая волейбольная ассоциация и открытые лиги (СВА / АССК)", "titleEn": "Student Volleyball Association & Open Youth Leagues (ASSK)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Волейбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Казань", "minAge": 15, "maxAge": 25, "age": "15–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "АССК России", "deadline": "2027-03-10", "deadline_type": "projected", "deadline_label": "~10 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Массовые студенческие и молодёжные чемпионаты по волейболу и командным видам спорта в регионах России.", "summaryEn": "Nationwide student and youth championships in volleyball and team sports across Russia.", "whyRu": "Доступно даже для непрофессиональных команд, яркие фестивали и сильное сообщество.", "whyEn": "Open to amateur teams, vibrant sports festivals, and a huge student community.", "thinkRu": "Уточняй даты отборочного тура в своём регионе на сайте АССК.", "thinkEn": "Check regional qualifier dates on the ASSK website.", "prizeRu": "Путёвки на всероссийский фестиваль, медали и экипировка", "prizeEn": "Trips to the national festival, medals, and gear", "url": "https://studsport.ru/"},
    {"id": "act-sport-volley-3", "title": "Республиканская школьная и молодёжная лига по волейболу (Казахстан)", "titleEn": "Kazakhstan Youth & School Volleyball League", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Волейбол", "level": "Национальный", "format": "Офлайн", "country": "Казахстан", "city": "Алматы", "minAge": 13, "maxAge": 21, "age": "13–21", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Федерация волейбола РК", "deadline": "2027-04-01", "deadline_type": "projected", "deadline_label": "~1 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Республиканские соревнования по классическому и пляжному волейболу для школьников и молодёжи Казахстана.", "summaryEn": "National indoor and beach volleyball championships for school and youth teams in Kazakhstan.", "whyRu": "Сильная соревновательная практика и официальный календарь Федерации волейбола РК.", "whyEn": "Competitive match play on the official Kazakhstan Volleyball Federation calendar.", "thinkRu": "Подача заявок проходит через школьные и областные секции.", "thinkEn": "Registration runs through school and regional volleyball sections.", "prizeRu": "Кубки, медали и спортивные звания", "prizeEn": "Cups, medals, and athletic titles", "url": "https://volley.kz/"},
    {"id": "act-sport-foot-1", "title": "Всероссийский турнир по футболу «Кожаный мяч» (РФС)", "titleEn": "All-Russian Youth Football Tournament 'Leather Ball' (RFU)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Футбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Российский футбольный союз (РФС)", "deadline": "2027-04-15", "deadline_type": "projected", "deadline_label": "~15 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший массовый турнир по футболу среди непрофессиональных школьных и дворовых команд России.", "summaryEn": "Russia's largest grassroots football tournament for school and amateur youth teams.", "whyRu": "Открыт именно для любительских и школьных команд — можно собрать друзей и заявиться на турнир.", "whyEn": "Specifically built for amateur and school squads — gather your team and compete.", "thinkRu": "Игроки профессиональных академий к участию не допускаются.", "thinkEn": "Professional academy players are not eligible for the grassroots bracket.", "prizeRu": "Кубки, медали, футбольная экипировка и поездки на финалы", "prizeEn": "Cups, medals, kits, and trips to national finals", "url": "https://rfs.ru/"},
    {"id": "act-sport-foot-2", "title": "Юношеская футбольная лига (ЮФЛ) и открытые просмотры", "titleEn": "Youth Football League (YFL) & Open Trials", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Футбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "ЮФЛ / РФС", "deadline": "2027-03-01", "deadline_type": "projected", "deadline_label": "~1 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Федеральная и межрегиональные юношеские футбольные лиги с прямыми трансляциями и статистикой игроков.", "summaryEn": "Federal and regional youth football leagues with live broadcasts and player analytics.", "whyRu": "Профессиональный уровень организации, видеонарезки матчей и внимание скаутов.", "whyEn": "Pro-level match organization, highlight reels, and scout visibility.", "thinkRu": "Требуется высокая физическая подготовка и просмотр в команде-участнице.", "thinkEn": "Requires strong conditioning and trials with a participating club.", "prizeRu": "Медали первенства, контракты с академиями и индивидуальные награды", "prizeEn": "Championship medals, academy offers, and MVP awards", "url": "https://yflrussia.ru/"},
    {"id": "act-sport-foot-3", "title": "Республиканская юношеская футбольная лига QJ League (Казахстан)", "titleEn": "Freedom QJ League (Kazakhstan Youth Football League)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Футбол", "level": "Национальный", "format": "Офлайн", "country": "Казахстан", "city": "Астана", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Freedom QJ League", "deadline": "2027-03-20", "deadline_type": "projected", "deadline_label": "~20 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главная юношеская футбольная лига Казахстана для юношей и девушек U16–U18 с профессиональной аналитикой.", "summaryEn": "Kazakhstan's premier youth football league for boys and girls U16–U18.", "whyRu": "Лучшая стартовая площадка для юных футболистов в Казахстане.", "whyEn": "Top competitive pathway for young football players in Kazakhstan.", "thinkRu": "Отбор проходит через региональные футбольные центры.", "thinkEn": "Selection takes place via regional football centers.", "prizeRu": "Кубок лиги, путёвки в Юношескую лигу УЕФА и стипендии", "prizeEn": "League trophy, UEFA Youth League spots, and scholarships", "url": "https://qjl.kz/"},
    {"id": "act-sport-bask-1", "title": "Школьная баскетбольная лига «КЭС-БАСКЕТ»", "titleEn": "KES-BASKET National School Basketball League", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Баскетбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Екатеринбург", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "ШБЛ «КЭС-БАСКЕТ»", "deadline": "2027-10-15", "deadline_type": "projected", "deadline_label": "~15 окт (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший школьный баскетбольный чемпионат в более чем 75 регионах России для команд юношей и девушек.", "summaryEn": "Largest school basketball championship across 75+ regions of Russia for boys and girls teams.", "whyRu": "Школы получают комплекты мячей и форму, а победители едут на Суперфинал.", "whyEn": "Schools receive gear and kits, and top squads advance to the national Superfinal.", "thinkRu": "Заявку подаёт школьная команда (игроки ДЮБЛ не допускаются).", "thinkEn": "Entries are submitted by school teams (pro youth league players excluded).", "prizeRu": "Баскетбольная форма, мячи, кубки и поездка на Суперфинал", "prizeEn": "Uniforms, basketballs, trophies, and Superfinal travel", "url": "https://kes-basket.ru/"},
    {"id": "act-sport-bask-2", "title": "Турниры Ассоциации студенческого баскетбола (АСБ и АСБ 3×3)", "titleEn": "ASB Student Basketball & 3x3 Open Tournaments", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Баскетбол", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Ассоциация студенческого баскетбола", "deadline": "2027-04-20", "deadline_type": "projected", "deadline_label": "~20 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейшая студенческая спортивная лига Европы — классический баскетбол 5×5 и открытые турниры по стритболу 3×3.", "summaryEn": "Europe's largest student basketball league featuring 5x5 championships and open 3x3 streetball cups.", "whyRu": "Формат 3×3 позволяет быстро собрать команду из 4 друзей и сыграть на крутом турнире.", "whyEn": "3x3 format makes it easy to team up with 4 friends and jump straight into tournaments.", "thinkRu": "Для 5×5 нужна команда вуза/колледжа, а 3×3 открыт шире.", "thinkEn": "5x5 requires a college/university squad; 3x3 opens are broader.", "prizeRu": "Кубки, экипировка, матч всех звёзд и рейтинговые очки FIBA 3x3", "prizeEn": "Cups, gear, All-Star Game invites, and FIBA 3x3 ranking points", "url": "https://asbasket.ru/"},
    {"id": "act-sport-swim-1", "title": "Всероссийские соревнования по плаванию (Календарь ВФП)", "titleEn": "All-Russian Youth Swimming Competitions (RSF)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Плавание", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 13, "maxAge": 21, "age": "13–21", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Всероссийская федерация плавания", "deadline": "2027-03-25", "deadline_type": "projected", "deadline_label": "~25 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные старты в бассейне 25 и 50 м — «Весёлый дельфин», «Юность России» и юниорские первенства.", "summaryEn": "Official 25m and 50m pool meets including youth championships and regional cups.", "whyRu": "Официальная фиксация рекордов, присвоение разрядов и КМС.", "whyEn": "Official electronic timing and national athletic rank qualification.", "thinkRu": "Нужна заявка от спортшколы или клуба и действующий медопуск.", "thinkEn": "Requires club/school registration and valid sports medical clearance.", "prizeRu": "Медали, дипломы ВФП и выполнение нормативов", "prizeEn": "Medals, official diplomas, and rank certifications", "url": "https://russwimming.ru/"},
    {"id": "act-sport-swim-2", "title": "Международная серия заплывов на открытой воде X-WATERS", "titleEn": "X-WATERS Open Water Swimming Series", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Плавание", "level": "Международный", "format": "Офлайн", "country": "Россия", "city": "Нижний Новгород", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Registration fee", "organizer": "X-WATERS", "deadline": "2027-06-10", "deadline_type": "projected", "deadline_label": "~10 июн (ожидается)", "deadlineStatus": "projected", "summaryRu": "Массовые заплывы на открытой воде (1 км, 1 миля, 3 км и более) на Волге, Байкале, Чёрном море и за рубежом.", "summaryEn": "Open-water swimming races (1 km, 1 mile, 3 km+) across iconic rivers, lakes, and seas.", "whyRu": "Невероятный челлендж, медаль финишёра и полная водная безопасность со спасателями.", "whyEn": "Unforgettable endurance challenge with finisher medals and full water-safety support.", "thinkRu": "Обязателен страховочный буй и медицинская справка-допуск.", "thinkEn": "Requires a tow float buoy and medical clearance.", "prizeRu": "Медали финишёра, кубки абсолюта и рейтинговые очки чемпионата", "prizeEn": "Finisher medals, overall trophies, and championship ranking", "url": "https://x-waters.com/"},
    {"id": "act-sport-tennis-1", "title": "Российский теннисный тур (РТТ) — юниорские турниры", "titleEn": "Russian Tennis Tour (RTT) Junior Tournaments", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Теннис", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 19, "age": "13–19", "paid": True, "costRu": "Турнирный взнос", "costEn": "Tournament entry fee", "organizer": "Федерация тенниса России", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Еженедельные рейтинговые турниры по большому теннису для игроков до 15, до 17 и до 19 лет в десятках городов.", "summaryEn": "Weekly ranked tennis tournaments for U15, U17, and U19 players across dozens of cities.", "whyRu": "Официальный рейтинг РТТ и постоянная турнирная практика круглый год.", "whyEn": "Official national ranking points and year-round match play.", "thinkRu": "Необходима регистрация игрока в системе РТТ и медицинская справка.", "thinkEn": "Requires player registration in the RTT system and medical certificate.", "prizeRu": "Рейтинговые очки РТТ, кубки и медали", "prizeEn": "Official RTT ranking points, trophies, and medals", "url": "https://tennis-russia.ru/"},
    {"id": "act-sport-tennis-2", "title": "Международная юниорская серия ITF World Tennis Tour Juniors", "titleEn": "ITF World Tennis Tour Juniors", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Теннис", "level": "Международный", "format": "Офлайн", "country": "", "city": "", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": True, "costRu": "Турнирный взнос", "costEn": "Entry fee", "organizer": "International Tennis Federation (ITF)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Глобальная серия юниорских турниров по теннису в более чем 140 странах, открывающая путь к юниорским Шлемам и спортивным стипендиям в вузах.", "summaryEn": "Global junior tennis circuit across 140+ countries — pathway to Junior Slams and university athletic scholarships.", "whyRu": "Официальный мировой юниорский рейтинг ITF (очень ценится в спортивных заявках в университеты).", "whyEn": "Official ITF world junior ranking, highly valued for collegiate recruitment.", "thinkRu": "Требуется ITF IPIN аккаунт и подача заявок за 3 недели до старта.", "thinkEn": "Requires an ITF IPIN account and entries submitted ~3 weeks in advance.", "prizeRu": "Мировые рейтинговые очки ITF и международные титулы", "prizeEn": "ITF world junior ranking points and international titles", "url": "https://www.itftennis.com/en/itf-tours/itf-world-tennis-tour-juniors/"},
    {"id": "act-sport-athl-1", "title": "Всероссийские соревнования по лёгкой атлетике «Шиповка юных» (ВФЛА)", "titleEn": "All-Russian Youth Athletics Championship 'Shipovka Yunykh'", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Лёгкая атлетика", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Казань", "minAge": 13, "maxAge": 16, "age": "13–16", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Всероссийская федерация лёгкой атлетики", "deadline": "2027-03-05", "deadline_type": "projected", "deadline_label": "~5 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Легендарное всероссийское легкоатлетическое четырёхборье (спринт, прыжки, метание, бег на выносливость) для школьников.", "summaryEn": "Historic national track-and-field tetrathlon (sprint, jumps, throws, distance) for school athletes.", "whyRu": "Крупнейший юношеский старт страны с личным и командным зачётом.", "whyEn": "Russia's premier school track-and-field event with individual and team standings.", "thinkRu": "Есть зимний (манеж) и осенний (стадион) сезоны.", "thinkEn": "Held in both indoor winter and outdoor autumn seasons.", "prizeRu": "Медали ВФЛА, кубки и спортивные разряды", "prizeEn": "National federation medals, cups, and athletic ranks", "url": "https://rusathletics.info/"},
    {"id": "act-sport-run-1", "title": "Всероссийский полумарафон «ЗаБег.РФ» (дистанции 1, 5, 10 и 21.1 км)", "titleEn": "ZaBeg.RF Nationwide Half-Marathon (1, 5, 10 & 21.1 km)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Бег", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": True, "costRu": "Стартовый слот", "costEn": "Registration slot", "organizer": "Лига Героев / ЗаБег.РФ", "deadline": "2027-05-15", "deadline_type": "projected", "deadline_label": "~15 мая (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший синхронный забег в мире — проходит одновременно в 85+ городах России с дистанциями для подростков и молодёжи.", "summaryEn": "World's largest synchronized half-marathon held simultaneously across 85+ cities with youth-friendly 1 km and 5 km distances.", "whyRu": "Невероятная атмосфера, официальный хронометраж и старт прямо в твоём городе.", "whyEn": "Electric festival atmosphere, chip timing, and starts in 85+ cities.", "thinkRu": "Для получения стартового пакета нужна справка от терапевта и согласие родителей (до 18 лет).", "thinkEn": "Requires a doctor's clearance note and parental consent for under-18 runners.", "prizeRu": "Медаль финишёра, футболка участника и призы в возрастных категориях", "prizeEn": "Finisher medal, race tee, and age-group podium awards", "url": "https://xn--80acg6ao.xn--p1ai/"},
    {"id": "act-sport-run-2", "title": "Серия забегов Бегового сообщества и Московский полумарафон", "titleEn": "Running Community Races & Moscow Half-Marathon", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Бег", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": True, "costRu": "Стартовый слот", "costEn": "Race entry fee", "organizer": "Беговое сообщество", "deadline": "2027-04-10", "deadline_type": "projected", "deadline_label": "~10 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главная беговая серия года в Москве: Апрель (5 км), Московский полумарафон, Ночной забег (10 км) и Московский марафон.", "summaryEn": "Premier running series in Moscow: 5 km spring race, Night Run 10 km, Half-Marathon, and Marathon.", "whyRu": "Идеальная организация, перекрытые центральные набережные и точный личный результат.", "whyEn": "Top-tier organization, scenic closed city routes, and certified personal bests.", "thinkRu": "Слоты раскупают за несколько месяцев до старта.", "thinkEn": "Race slots often sell out months before race day.", "prizeRu": "Коллекционная медаль финишёра и личный сертификат результата", "prizeEn": "Collectible finisher medal and official time certificate", "url": "https://runc.run/"},
    {"id": "act-sport-run-3", "title": "Международный Алматы Марафон (Almaty Marathon — 10 км и юниоры)", "titleEn": "Almaty Marathon International Running Event", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Бег", "level": "Международный", "format": "Офлайн", "country": "Казахстан", "city": "Алматы", "minAge": 15, "maxAge": 25, "age": "15–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Registration fee", "organizer": "Корпоративный фонд «Смелость быть первым»", "deadline": "2027-09-01", "deadline_type": "projected", "deadline_label": "~1 сен (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейшее беговое событие Центральной Азии с трассами на фоне гор Заилийского Алатау (дистанции от 10 км до марафона).", "summaryEn": "Central Asia's largest running festival against the backdrop of the Tian Shan mountains (10 km to full marathon).", "whyRu": "Благотворительный старт международного уровня с трассой AIMS и участниками из 50+ стран.", "whyEn": "AIMS-certified international charity race with runners from 50+ countries.", "thinkRu": "Регистрация закрывается досрочно при достижении лимита бегунов.", "thinkEn": "Registration closes early once participant cap is reached.", "prizeRu": "Медаль финишёра, сертификат AIMS и призы возрастных категорий", "prizeEn": "Finisher medal, AIMS certificate, and age-group prizes", "url": "https://www.almaty-marathon.kz/"},
    {"id": "act-sport-cycle-1", "title": "Юниорские старты Федерации велосипедного спорта России (ФВСР)", "titleEn": "Russian Cycling Federation Youth & Junior Races", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Велоспорт", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 13, "maxAge": 22, "age": "13–22", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "ФВСР", "deadline": "2027-04-25", "deadline_type": "projected", "deadline_label": "~25 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные гонки по шоссейному велоспорту, маунтинбайку (MTB), треку и BMX среди юношей, девушек и юниоров.", "summaryEn": "Official road cycling, mountain bike (MTB), track, and BMX races for youth and junior riders.", "whyRu": "Настоящий соревновательный велоспорт с официальным календарём и разрядами.", "whyEn": "Real competitive cycling with official timing and rankings.", "thinkRu": "Потребуется шлем, исправный велосипед, страховка и медопуск.", "thinkEn": "Requires helmet, inspected bike, insurance, and medical clearance.", "prizeRu": "Медали первенства, кубки и спортивные разряды", "prizeEn": "Championship medals, trophies, and official ranks", "url": "https://fvsr.ru/"},
    {"id": "act-sport-cycle-2", "title": "Серия шоссейных велозаездов и гонок Gran Fondo Russia", "titleEn": "Gran Fondo Russia Road Cycling Series", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Велоспорт", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": True, "costRu": "Стартовый слот", "costEn": "Entry fee", "organizer": "Gran Fondo Russia", "deadline": "2027-05-10", "deadline_type": "projected", "deadline_label": "~10 мая (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейшая серия любительских шоссейных велозаездов по перекрытым живописным трассам (30, 50, 100 км).", "summaryEn": "Popular amateur road cycling series on closed scenic courses (30, 50, and 100 km).", "whyRu": "Безопасные перекрытые дороги, пункты питания и драйв настоящего пелотона.", "whyEn": "Closed-road safety, aid stations, and authentic peloton excitement.", "thinkRu": "Велошлем строго обязателен на всех дистанциях.", "thinkEn": "A cycling helmet is strictly mandatory on all courses.", "prizeRu": "Медаль финишёра и награды в возрастных категориях", "prizeEn": "Finisher medal and age-category podium awards", "url": "https://www.granfondo.ru/"},
    {"id": "act-sport-ski-1", "title": "Всероссийская массовая лыжная гонка «Лыжня России»", "titleEn": "Ski Track of Russia (Lyzhnya Rossii) Nationwide Race", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Лыжи", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Екатеринбург", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Минспорт / ФЛГР", "deadline": "2027-02-05", "deadline_type": "projected", "deadline_label": "~5 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Ежегодная крупнейшая зимняя лыжная гонка в более чем 70 регионах страны — дистанции 5 км для юношей и девушек и 10 км для взрослых.", "summaryEn": "Annual nationwide cross-country ski race across 70+ regions (5 km youth and 10 km open distances).", "whyRu": "Полностью бесплатное участие, запись через Госуслуги и праздничная зимняя атмосфера.", "whyEn": "Completely free entry and a festive winter race atmosphere across the country.", "thinkRu": "Нужны собственные лыжи и медицинский допуск.", "thinkEn": "Requires your own cross-country skis and medical clearance.", "prizeRu": "Фирменная шапочка и номер участника, медали и кубки призёрам", "prizeEn": "Official race hat & bib, plus medals and trophies for winners", "url": "https://flgr.ru/"},
    {"id": "act-sport-ski-2", "title": "Серия лыжных марафонов Russialoppet (юниорские и открытые старты)", "titleEn": "Russialoppet Cross-Country Ski Marathon Series", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Лыжи", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Новосибирск", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Registration fee", "organizer": "Russialoppet", "deadline": "2027-02-25", "deadline_type": "projected", "deadline_label": "~25 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Объединяет более 40 легендарных лыжных марафонов по всей стране с дистанциями-спутниками от 10 км для молодёжи.", "summaryEn": "Unites 40+ cross-country ski marathons across Russia with youth-friendly 10 km+ satellite races.", "whyRu": "Паспорт лыжника, красивый маршрут и зачёт в Кубке марафонов.", "whyEn": "Skier passport stamps, scenic tracks, and season-long cup standings.", "thinkRu": "Подбирай дистанцию (10–25 км) по своему уровню подготовки.", "thinkEn": "Choose a distance (10–25 km) suited to your endurance level.", "prizeRu": "Медали финишёра, паспорт Russialoppet и кубки", "prizeEn": "Finisher medals, Russialoppet passport, and trophies", "url": "https://russialoppet.ru/"},
    {"id": "act-sport-orient-1", "title": "Всероссийские соревнования по спортивному ориентированию «Российский Азимут»", "titleEn": "Russian Azimuth Nationwide Orienteering Competition", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Ориентирование", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Казань", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Федерация спортивного ориентирования России (ФСОР)", "deadline": "2027-05-12", "deadline_type": "projected", "deadline_label": "~12 мая (ожидается)", "deadlineStatus": "projected", "summaryRu": "Массовые соревнования по спортивному ориентированию с картой и компасом в лесопарках десятков городов России.", "summaryEn": "Mass orienteering races with map and compass across city parks and forests nationwide.", "whyRu": "Уникальное сочетание бега, логики и работы с картой — идеально даже для новичков.", "whyEn": "Fun mix of running, navigation, and quick thinking — welcoming to beginners too.", "thinkRu": "Возьми компас и удобную беговую обувь для лесных троп.", "thinkEn": "Bring a compass and trail-ready running shoes.", "prizeRu": "Дипломы, медали, кубки и спортивные разряды", "prizeEn": "Diplomas, medals, trophies, and athletic ranks", "url": "https://rufso.ru/"},
    {"id": "act-sport-orient-2", "title": "Открытые соревнования по спортивному ориентированию «Московский Компас»", "titleEn": "Moscow Compass Open Orienteering Festival", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Ориентирование", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Entry fee", "organizer": "Московский Компас", "deadline": "2027-04-12", "deadline_type": "projected", "deadline_label": "~12 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейшие весенние многодневные старты по спортивному ориентированию в Подмосковье для всех возрастов и уровней.", "summaryEn": "Largest spring multi-day orienteering competition in the Moscow region for all ages and skill levels.", "whyRu": "Профессиональные спортивные карты, электронная отметка SPORTident и группы Open для новичков.", "whyEn": "Pro-grade maps, SPORTident electronic timing, and Open classes for newcomers.", "thinkRu": "Чип электронной отметки можно взять в аренду прямо на старте.", "thinkEn": "Electronic timing chips can be rented right at the start arena.", "prizeRu": "Медали, призы от спортивных брендов и рейтинговые очки", "prizeEn": "Medals, gear prizes, and ranking points", "url": "https://moscompass.ru/"},
    {"id": "act-sport-tour-1", "title": "Всероссийские соревнования и слёты по спортивному туризму (ФСТР)", "titleEn": "All-Russian Sport Tourism & Outdoor Competitions (FSTR)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Туризм", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Новосибирск", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Федерация спортивного туризма России", "deadline": "2027-05-01", "deadline_type": "projected", "deadline_label": "~1 мая (ожидается)", "deadlineStatus": "projected", "summaryRu": "Соревнования на пешеходных, горных, водных и спелеодистанциях, а также конкурсы походных маршрутов.", "summaryEn": "Competitions in hiking, mountain, water, and caving technical courses plus expedition route contests.", "whyRu": "Прокачка верёвочной техники, командной работы и реальных походных навыков.", "whyEn": "Build ropework skills, teamwork, and real backcountry outdoor experience.", "thinkRu": "Для технических дистанций понадобится обвязка, карабины и каска.", "thinkEn": "Technical rope courses require a harness, carabiners, and helmet.", "prizeRu": "Спортивные разряды, медали и дипломы ФСТР", "prizeEn": "Official sports ranks, medals, and diplomas", "url": "https://tssr.ru/"},
    {"id": "act-sport-tour-2", "title": "Молодёжные экспедиции, слёты и походы Молодёжного клуба РГО", "titleEn": "Russian Geographical Society Youth Expeditions & Camps", "category": "Sports", "type": "Программа", "eventType": "Образовательные программы", "subject": "Туризм", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Сочи", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": False, "costRu": "Бесплатно (конкурсный отбор)", "costEn": "Free (competitive selection)", "organizer": "Молодёжный клуб РГО", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Бесплатные молодёжные географические смены, экологические лагеря и экспедиции по заповедникам и горам России.", "summaryEn": "Free youth geographical camps, eco-expeditions, and outdoor trails across Russian nature reserves.", "whyRu": "Полное покрытие проживания и программы в самых красивых точках страны.", "whyEn": "Covered stay and program in stunning national parks and mountains.", "thinkRu": "Нужно заполнить конкурсную анкету и мотивационное эссе.", "thinkEn": "Requires a competitive application form and motivation essay.", "prizeRu": "Бесплатное участие в экспедициях и сертификаты РГО", "prizeEn": "Funded expedition spots and official RGS certificates", "url": "https://mk.rgo.ru/"},
    {"id": "act-sport-yoga-1", "title": "Чемпионаты и открытые старты по йога-спорту (ФЙСР)", "titleEn": "Russian Yoga Sport Federation Championships", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Йога", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": True, "costRu": "Стартовый взнос", "costEn": "Entry fee", "organizer": "Федерация йога-спорта России", "deadline": "2027-04-18", "deadline_type": "projected", "deadline_label": "~18 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Спортивные соревнования по артистической и атлетической йоге: гибкость, баланс, сила и композиция в юниорских категориях.", "summaryEn": "Athletic and artistic yoga competitions judging flexibility, balance, strength, and flow.", "whyRu": "Необычный формат, объединяющий спорт, гибкость и осознанность.", "whyEn": "Unique blend of athleticism, flexibility, and mindfulness.", "thinkRu": "Нужно заранее подготовить соревновательную программу асан по регламенту.", "thinkEn": "Prepare your routine of postures according to competition rules.", "prizeRu": "Медали, кубки и сертификаты федерации", "prizeEn": "Medals, cups, and federation certificates", "url": "https://yogasport.ru/"},
    {"id": "act-sport-yoga-2", "title": "Международный день йоги и открытые фестивали Organic People", "titleEn": "International Yoga Day & Organic People Wellness Festivals", "category": "Sports", "type": "Программа", "eventType": "Образовательные программы", "subject": "Йога", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Organic People", "deadline": "2027-06-15", "deadline_type": "projected", "deadline_label": "~15 июн (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший бесплатный летний фестиваль йоги и здорового образа жизни с десятками открытых мастер-классов и лекций.", "summaryEn": "Large free summer yoga and wellness festival with dozens of open classes and talks.", "whyRu": "Бесплатный вход, классные преподаватели и возможность попробовать разные направления йоги.", "whyEn": "Free entry, top instructors, and a chance to try multiple yoga styles.", "thinkRu": "Приходи со своим ковриком и регистрируйся заранее на сайте.", "thinkEn": "Bring your own yoga mat and pre-register online.", "prizeRu": "Бесплатные практики, лекции и подарки от партнёров", "prizeEn": "Free workshops, talks, and partner giveaways", "url": "https://organic-people.com/"},
    {"id": "act-art-draw-1", "title": "Всероссийская олимпиада школьников «Культура и искусство» (рисунок и живопись)", "titleEn": "All-Russian Olympiad 'Culture & Art' (Drawing & Painting)", "category": "Humanities", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Рисование", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "СПбГУПТД", "deadline": "2027-01-31", "deadline_type": "projected", "deadline_label": "~31 янв (ожидается)", "deadlineStatus": "projected", "summaryRu": "Перечневая олимпиада по академическому рисунку, живописи и композиции с дистанционным отборочным туром.", "summaryEn": "National academic drawing, painting, and composition olympiad with an online qualifying round.", "whyRu": "Диплом даёт весомые льготы (вплоть до 100 баллов за творческий экзамен) при поступлении в творческие вузы.", "whyEn": "Official diploma awards major admission advantages for art and design universities.", "thinkRu": "Работы отборочного тура загружаются в высоком разрешении в личный кабинет.", "thinkEn": "Qualifying artworks must be uploaded in high resolution.", "prizeRu": "Дипломы олимпиады перечня Минобрнауки и льготы при поступлении", "prizeEn": "Official national diplomas and university admission benefits", "url": "https://olymp.prouniver.ru/"},
    {"id": "act-art-draw-2", "title": "Многопредметная олимпиада «Юные таланты» — профиль Искусство и рисунок", "titleEn": "Young Talents Olympiad — Visual Arts & Drawing Track", "category": "Humanities", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Рисование", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "ПГНИУ", "deadline": "2027-02-15", "deadline_type": "projected", "deadline_label": "~15 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Открытая всероссийская олимпиада для школьников по изобразительному искусству, графике и художественному творчеству.", "summaryEn": "Open national olympiad for school students in fine arts, graphics, and visual creativity.", "whyRu": "Бесплатное участие из любого города и сильная работа для художественного портфолио.", "whyEn": "Free online participation from anywhere and a strong portfolio credential.", "thinkRu": "Следи за графиком отборочного этапа на официальном портале.", "thinkEn": "Track the entry schedule on the official olympiad portal.", "prizeRu": "Дипломы победителей и призёров, дополнительные баллы к ЕГЭ", "prizeEn": "Winner diplomas and bonus university admission points", "url": "https://olymp.psu.ru/"},
    {"id": "act-art-illus-1", "title": "Международный конкурс книжной иллюстрации и дизайна «Образ книги»", "titleEn": "Image of the Book International Illustration & Design Contest", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Иллюстрация", "level": "Международный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Роспечать / Образ книги", "deadline": "2027-04-30", "deadline_type": "projected", "deadline_label": "~30 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Престижный международный конкурс книжной, журнальной и цифровой иллюстрации с номинацией «Новые имена» для молодых художников.", "summaryEn": "Prestigious international book and editorial illustration contest featuring a 'New Names' category for young artists.", "whyRu": "Работы лауреатов попадают на главные выставки и к ведущим издательствам.", "whyEn": "Selected works are exhibited and reviewed by leading publishers.", "thinkRu": "Нужно подать цельную серию из нескольких иллюстраций к одному произведению.", "thinkEn": "Submit a cohesive series of illustrations for a literary work.", "prizeRu": "Дипломы лауреатов, публикации и участие в выставках", "prizeEn": "Laureate diplomas, exhibitions, and publishing exposure", "url": "https://obrazknigi.ru/"},
    {"id": "act-art-illus-2", "title": "Международная выставка-конкурс иллюстраторов Bologna Illustrators Exhibition", "titleEn": "Bologna Children's Book Fair Illustrators Exhibition", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Иллюстрация", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "BolognaFiere", "deadline": "2027-10-10", "deadline_type": "projected", "deadline_label": "~10 окт (ожидается)", "deadlineStatus": "projected", "summaryRu": "Один из самых престижных мировых конкурсов иллюстрации: жюри отбирает 5 работ каждого автора для международной выставки и каталога.", "summaryEn": "One of the world's most prestigious illustration contests selecting artists for an international exhibition and annual catalog.", "whyRu": "Бесплатная онлайн-подача со всего мира и мировое признание в индустрии иллюстрации.", "whyEn": "Free worldwide online submission and top-tier global recognition.", "thinkRu": "Очень высокий конкурс — готовь оригинальную авторскую серию из 5 листов.", "thinkEn": "Highly selective — prepare 5 original narrative illustrations.", "prizeRu": "Публикация в Illustrators Annual и международная выставка в Италии", "prizeEn": "Publication in the Illustrators Annual and exhibition in Bologna", "url": "https://www.bolognachildrensbookfair.com/"},
    {"id": "act-soc-mentor-1", "title": "Школа и конкурсы наставников Кружкового движения НТИ", "titleEn": "NTI Kruzhok Movement Youth Mentors Program & Contests", "category": "Social Sciences", "type": "Программа", "eventType": "Образовательные программы", "subject": "Наставничество", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Кружковое движение НТИ", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Бесплатные программы обучения и стажировки для молодых наставников школьных проектных и инженерных команд.", "summaryEn": "Free training and mentoring programs for young mentors guiding school project and tech teams.", "whyRu": "Реальный опыт лидерства и преподавания, который мощно усиливает резюме и заявки в вузы.", "whyEn": "Hands-on leadership and teaching experience that strengthens resumes and university applications.", "thinkRu": "Потребуется готовность регулярно вести занятия или сопровождать школьную команду.", "thinkEn": "Requires commitment to regularly guide a student project team.", "prizeRu": "Сертификат наставника, приглашения на проектные школы и нетворкинг", "prizeEn": "Mentor certification, project school invites, and networking", "url": "https://kruzhok.org/"},
    {"id": "act-soc-mentor-2", "title": "Волонтёрские и наставнические проекты платформы Добро.рф", "titleEn": "Dobro.rf Youth Mentoring & Volunteering Programs", "category": "Social Sciences", "type": "Программа", "eventType": "Волонтёрство и социальные проекты", "subject": "Наставничество", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Добро.рф", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Единая платформа наставничества, репетиторства и социальных инициатив с официальным учётом волонтёрских часов.", "summaryEn": "Platform for youth mentoring, peer tutoring, and social projects with verified service hours.", "whyRu": "Подтверждённые часы на Добро.рф дают дополнительные баллы при поступлении в российские вузы.", "whyEn": "Verified service hours earn bonus university admission points and prove leadership.", "thinkRu": "Выбирай проверенные программы с понятным куратором.", "thinkEn": "Pick verified programs with clear coordinator support.", "prizeRu": "Верифицированные волонтёрские часы и благодарственные письма", "prizeEn": "Verified volunteering hours and official recommendation letters", "url": "https://dobro.ru/"},
    {"id": "act-hob-book-1", "title": "Всероссийский и международный конкурс юных чтецов «Живая классика»", "titleEn": "Living Classics International Youth Reading Contest", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Книги", "level": "Международный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 13, "maxAge": 17, "age": "13–17", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Фонд «Живая классика»", "deadline": "2027-01-25", "deadline_type": "projected", "deadline_label": "~25 янв (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший конкурс по чтению вслух отрывков из любимой прозы, объединяющий читателей из 80+ стран.", "summaryEn": "World's largest prose reading competition connecting book lovers across 80+ countries.", "whyRu": "Прокачка ораторского мастерства, любви к книгам и шанс выиграть путёвку в Артек.", "whyEn": "Sharpens public speaking, celebrates literature, and offers camp prizes.", "thinkRu": "Выбирай прозаический отрывок, не входящий в базовую школьную программу.", "thinkEn": "Choose a prose excerpt outside the standard school curriculum.", "prizeRu": "Дипломы, книжные подарки и путёвки на литературные смены", "prizeEn": "Diplomas, book prizes, and literature camp trips", "url": "https://youngreaders.ru/"},
    {"id": "act-hob-book-2", "title": "Всероссийский литературный конкурс для подростков «Класс!»", "titleEn": "All-Russian Teen Short Story Contest 'Klass!'", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Книги", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Конкурс «Класс!»", "deadline": "2027-02-28", "deadline_type": "projected", "deadline_label": "~28 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный всероссийский конкурс коротких рассказов среди старшеклассников с жюри из известных современных писателей.", "summaryEn": "National short-story contest for high schoolers judged by renowned contemporary authors.", "whyRu": "Публикация в настоящем печатном сборнике и разбор текста от профессиональных писателей.", "whyEn": "Published print anthology and direct mentorship from professional authors.", "thinkRu": "Рассказ должен быть написан специально на одну из тем нового сезона.", "thinkEn": "Stories must match one of the official prompts of the current season.", "prizeRu": "Публикация в книге, мастер-классы и поездка на финал в Москву", "prizeEn": "Book publication, writing workshops, and trip to Moscow finals", "url": "https://konkurs-klass.ru/"},
    {"id": "act-hob-travel-1", "title": "Программа молодёжного и студенческого туризма «Студтуризм»", "titleEn": "Studtourism Youth & Student Travel Program", "category": "Hobbies", "type": "Программа", "eventType": "Образовательные программы", "subject": "Путешествия", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Казань", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Льготное / бесплатное проживание", "costEn": "Subsidized / free stay", "organizer": "Студтуризм / Минобрнауки", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Путешествия по 100+ городам России с научно-популярными, культурными и профориентационными маршрутами на базе кампусов вузов.", "summaryEn": "Affordable youth travel across 100+ cities with campus stays and scientific/cultural itineraries.", "whyRu": "Возможность бюджетно объехать страну, посмотреть лучшие университеты и завести друзей.", "whyEn": "Explore the country affordably, tour top universities, and meet fellow students.", "thinkRu": "Бронировать поездки лучше за 2–4 недели до дат путешествия.", "thinkEn": "Book trips 2–4 weeks ahead of your preferred dates.", "prizeRu": "Доступные кампусы, экскурсии в лаборатории и авторские маршруты", "prizeEn": "Budget campus stays, lab tours, and curated travel routes", "url": "https://xn--d1aigcdmbw9e3a.xn--p1ai/"},
    {"id": "act-hob-travel-2", "title": "Конкурсы экспедиций и полевых выездов Русского географического общества", "titleEn": "Russian Geographical Society Field Expeditions", "category": "Hobbies", "type": "Программа", "eventType": "Образовательные программы", "subject": "Путешествия", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Иркутск", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Бесплатно (конкурс добровольцев)", "costEn": "Free (volunteer selection)", "organizer": "Русское географическое общество", "deadline": "2027-04-05", "deadline_type": "projected", "deadline_label": "~5 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Настоящие научно-исследовательские и археолого-географические экспедиции в Сибирь, на Камчатку, Байкал, Алтай и в Арктику.", "summaryEn": "Real field expeditions to Siberia, Baikal, Altai, Kamchatka, and the Arctic for young volunteers.", "whyRu": "Уникальные маршруты, куда невозможно попасть обычным туристом, и реальная полевая работа.", "whyEn": "Rare access to remote natural regions combined with real fieldwork.", "thinkRu": "Большинство полевых выездов открыто с 18 лет (для школьников есть профильные смены РГО).", "thinkEn": "Most rugged field expeditions require age 18+ (separate youth camps exist for teens).", "prizeRu": "Оплаченное участие в экспедиции и сертификат участника РГО", "prizeEn": "Funded field expedition spot and official RGS certificate", "url": "https://rgo.ru/activity/expeditions/"},
    {"id": "act-hob-board-1", "title": "Открытые турниры и чемпионаты по настольным играм Hobby Games", "titleEn": "Hobby Games Open Board Game Championships", "category": "Hobbies", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Настольные игры", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Москва", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно / небольшой взнос", "costEn": "Free / small entry fee", "organizer": "Hobby World / Hobby Games", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Официальные турниры по Каркассону, Колонизаторам (Catan), Берсерку и другим стратегическим настольным играм в десятках городов.", "summaryEn": "Official tournaments in Carcassonne, Catan, Berserk, and strategy board games across dozens of cities.", "whyRu": "Отличный способ проверить стратегическое мышление вживую и найти компанию для игр.", "whyEn": "Test your strategic thinking live and meet fellow tabletop gamers.", "thinkRu": "Проверь расписание турниров в клубах своего города на сайте.", "thinkEn": "Check the local club tournament calendar on the official website.", "prizeRu": "Настольные игры, промо-наборы и путёвки на национальный финал", "prizeEn": "Board games, promo packs, and national championship invites", "url": "https://hobbygames.ru/"},
    {"id": "act-hob-board-2", "title": "Всероссийский фестиваль и конкурс авторов настольных игр «Граникон»", "titleEn": "Granikon Tabletop Game Designers Festival & Contest", "category": "Hobbies", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Настольные игры", "level": "Национальный", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": False, "costRu": "Бесплатно / билет участника", "costEn": "Free / participant pass", "organizer": "Конвент «Граникон»", "deadline": "2027-02-20", "deadline_type": "projected", "deadline_label": "~20 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный конвент разработчиков настольных игр: презентация прототипов, плейтесты и питчи перед крупными издательствами.", "summaryEn": "Premier board game designers convention featuring playtests, prototype contests, and publisher pitches.", "whyRu": "Реальный шанс довести свою настольную игру от прототипа до издания в магазине.", "whyEn": "Real path to pitch your prototype directly to tabletop publishers.", "thinkRu": "Нужно привезти играбельный прототип или записаться как тестировщик.", "thinkEn": "Bring a playable prototype or join as an official playtester.", "prizeRu": "Контракты с издательствами настольных игр и награды жюри", "prizeEn": "Publishing contracts and jury awards", "url": "https://granikon.org/"},
    {"id": "act-hob-diy-1", "title": "Международные конкурсы DIY-проектов и изобретений Instructables Contests", "titleEn": "Instructables Global DIY & Maker Contests", "category": "Hobbies", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Сделай сам", "level": "Международный", "format": "Онлайн", "country": "", "city": "", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Instructables (Autodesk)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Постоянные тематические международные конкурсы для мейкеров: электроника, Arduino, 3D-печать, шитьё, деревообработка и хендмейд.", "summaryEn": "Continuous themed international contests for makers: electronics, Arduino, 3D printing, sewing, crafting, and woodworking.", "whyRu": "Каждый месяц новые темы — можно загрузить фото и пошаговую инструкцию своего DIY-проекта и выиграть призы.", "whyEn": "New themes every month — document your build step-by-step and win maker prizes.", "thinkRu": "Оформление инструкции и фото процесса должно быть на английском языке.", "thinkEn": "Step-by-step instructions and captions should be written in English.", "prizeRu": "Гранты и сертификаты до $500, инструменты и 3D-принтеры", "prizeEn": "Prizes up to $500, maker tools, and 3D printers", "url": "https://www.instructables.com/contest/"},
    {"id": "act-hob-diy-2", "title": "Открытые мейкерские хакатоны и конкурсы прототипов FabLab Политех", "titleEn": "FabLab Polytech Open Maker Contests & Workshops", "category": "Hobbies", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Сделай сам", "level": "Городской", "format": "Офлайн", "country": "Россия", "city": "Санкт-Петербург", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Фаблаб Политех (СПбПУ)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Открытая цифровая мастерская и регулярные мейкерские интенсивы: лазерная резка, 3D-печать, пайка микроконтроллеров и сборка гаджетов.", "summaryEn": "Open digital fabrication lab hosting maker sprints in laser cutting, 3D printing, soldering, and hardware prototyping.", "whyRu": "Доступ к профессиональному оборудованию и менторство для реализации собственных DIY-идей.", "whyEn": "Access to fabrication tools and mentors to bring your DIY hardware ideas to life.", "thinkRu": "Запись на открытые смены и конкурсы публикуется заранее на сайте Фаблаба.", "thinkEn": "Sign up early for open maker sprints on the FabLab website.", "prizeRu": "Доступ к оборудованию, комплектующие и дипломы проектов", "prizeEn": "Workshop access, components, and project diplomas", "url": "https://fablab.spbstu.ru/"},
    {"id": "act-by-1", "title": "Республиканская олимпиада по учебным предметам (Беларусь)", "titleEn": "Belarus National School Subject Olympiad", "category": "STEM", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Математика", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Министерство образования Республики Беларусь", "deadline": "2027-10-10", "deadline_type": "projected", "deadline_label": "~10 окт (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главная школьная олимпиада Беларуси по 18 предметам: математика, физика, информатика, химия, биология, астрономия, языки и история.", "summaryEn": "Flagship national school olympiad in Belarus across 18 academic subjects.", "whyRu": "Дипломы заключительного этапа дают право поступления в белорусские вузы без экзаменов и 100 баллов на ЦЭ/ЦТ.", "whyEn": "Final-stage diplomas grant direct university admission benefits in Belarus.", "thinkRu": "Стартует с первого (школьного) этапа в октябре — уточняй график в своей школе.", "thinkEn": "Starts with the school round in October — confirm exact dates at your school.", "prizeRu": "Дипломы I–III степени, льготы при поступлении и премии спецфонда", "prizeEn": "National diplomas, admission privileges, and youth talent awards", "url": "https://adu.by/"},
    {"id": "act-by-2", "title": "Университетская олимпиада БГУ «Абитуриент БГУ»", "titleEn": "Belarusian State University (BSU) Olympiad", "category": "STEM", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Физика", "level": "Национальный", "format": "Онлайн", "country": "Беларусь", "city": "", "minAge": 15, "maxAge": 18, "age": "15–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Белорусский государственный университет (БГУ)", "deadline": "2027-02-10", "deadline_type": "projected", "deadline_label": "~10 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные предметные олимпиады БГУ для старшеклассников по физике, математике, информатике, химии, биологии и гуманитарным профилям.", "summaryEn": "Official subject olympiads by Belarusian State University for high school students.", "whyRu": "Отличная подготовка к поступлению в ведущий вуз Беларуси и реальные задачи от преподавателей БГУ.", "whyEn": "Great preparation for Belarus's leading university with real faculty-authored problems.", "thinkRu": "Отборочный тур проходит дистанционно, финал — на факультетах БГУ в Минске.", "thinkEn": "Preliminary round is online; finals are held at BSU faculties in Minsk.", "prizeRu": "Дипломы БГУ и преимущества на профильных факультетах", "prizeEn": "BSU diplomas and faculty admission advantages", "url": "https://abiturient.bsu.by/"},
    {"id": "act-by-3", "title": "Республиканский конкурс работ исследовательского характера учащихся (Беларусь)", "titleEn": "Belarus National Student Research Conference", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Биология", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 14, "maxAge": 18, "age": "14–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Минобразования РБ / Академия образования", "deadline": "2027-01-20", "deadline_type": "projected", "deadline_label": "~20 янв (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный конкурс научно-исследовательских работ школьников Беларуси по физике, астрономии, математике, информатике, биологии, химии и гуманитарным наукам.", "summaryEn": "Belarus's national research paper defense conference for high school students across STEM and humanities.", "whyRu": "Сильный исследовательский опыт для портфолио, рецензии учёных НАН Беларуси и шанс попасть на международные научные выставки.", "whyEn": "Strong research credential reviewed by National Academy of Sciences mentors.", "thinkRu": "Работа должна содержать собственные эксперименты или оригинальный анализ.", "thinkEn": "Projects must include original experiments or independent analysis.", "prizeRu": "Дипломы Министерства образования и путёвки на международные конкурсы", "prizeEn": "Ministry diplomas and nominations to international science fairs", "url": "https://adu.by/ru/homepage/obrazovatelnyj-protses-2024-2025-uchebnyj-god/konkursy.html"},
    {"id": "act-by-4", "title": "Открытая олимпиада БГУИР по информатике и математике", "titleEn": "BSUIR Open Programming & Math Olympiad (Belarus)", "category": "STEM", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Программирование", "level": "Международный", "format": "Онлайн", "country": "Беларусь", "city": "", "minAge": 14, "maxAge": 23, "age": "14–23", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "БГУИР (Минск)", "deadline": "2027-03-10", "deadline_type": "projected", "deadline_label": "~10 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Известный командный и личный чемпионат по спортивному программированию BSUIR Open с открытым онлайн-отбором для школьников и студентов.", "summaryEn": "Well-known BSUIR Open competitive programming championship with open online qualification.", "whyRu": "Сильные алгоритмические задачи уровня ICPC и внимание крупных IT-компаний Беларуси.", "whyEn": "ICPC-caliber algorithmic problems and visibility with top tech employers.", "thinkRu": "Рекомендуется базовое владение C++, Python или Java и знание алгоритмов.", "thinkEn": "Recommended familiarity with C++, Python, or Java and competitive algorithms.", "prizeRu": "Дипломы, призы от IT-партнёров и мерч BSUIR Open", "prizeEn": "Diplomas, tech sponsor prizes, and official merch", "url": "https://www.bsuir.by/"},
    {"id": "act-by-5", "title": "Молодёжные хакатоны и образовательные проекты ПВТ Беларуси", "titleEn": "Hi-Tech Park Belarus Youth Hackathons & Tech Contests", "category": "STEM", "type": "Хакатон", "eventType": "Хакатоны и командные проекты", "subject": "Информатика", "level": "Национальный", "format": "Онлайн", "country": "Беларусь", "city": "", "minAge": 14, "maxAge": 24, "age": "14–24", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Парк высоких технологий (ПВТ, Минск)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Регулярные хакатоны, конкурсы стартапов, робототехники и STEM-проектов для школьников и студентов Беларуси от резидентов ПВТ.", "summaryEn": "Year-round hackathons, robotics, and youth startup contests backed by Hi-Tech Park Belarus.", "whyRu": "Менторство от практикующих разработчиков и реальные кейсы IT-компаний.", "whyEn": "Direct mentorship from industry engineers and real tech company challenges.", "thinkRu": "Следи за анонсами новых сезонов в разделе событий ПВТ.", "thinkEn": "Watch the HTP events page for upcoming seasonal hackathon dates.", "prizeRu": "Призы от IT-резидентов, гранты и приглашения на стажировки", "prizeEn": "Sponsor prizes, project grants, and internship invites", "url": "https://park.by/"},
    {"id": "act-by-sport-1", "title": "Минский полумарафон (Minsk Half Marathon — 5 км, 10.5 км, 21.1 км)", "titleEn": "Minsk Half Marathon (Belarus)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Бег", "level": "Международный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": True, "costRu": "Стартовый слот", "costEn": "Entry fee", "organizer": "Белорусская федерация лёгкой атлетики (БФЛА)", "deadline": "2027-09-01", "deadline_type": "projected", "deadline_label": "~1 сен (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший международный забег Беларуси по центральным проспектам Минска с молодёжной дистанцией 5 км, 10.5 км и полумарафоном.", "summaryEn": "Belarus's flagship international road race through central Minsk (5 km, 10.5 km, and 21.1 km).", "whyRu": "Сертифицированная трасса, десятки тысяч бегунов и памятная медаль финишёра.", "whyEn": "Certified city course, vibrant crowd, and official finisher medal.", "thinkRu": "До 18 лет требуется разрешение родителей и медицинский допуск.", "thinkEn": "Under-18 runners need parental consent and medical clearance.", "prizeRu": "Медаль финишёра, стартовый пакет и призы в возрастных категориях", "prizeEn": "Finisher medal, race pack, and age-group podium awards", "url": "https://minskhalfmarathon.by/"},
    {"id": "act-by-sport-2", "title": "Соревнования и кубки по скалолазанию Беларуси (БФСА)", "titleEn": "Belarus Sport Climbing Championships & Open Cups (BFSA)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Скалолазание", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно / стартовый взнос", "costEn": "Free / entry fee", "organizer": "Белорусская федерация скалолазания и альпинизма", "deadline": "2027-03-20", "deadline_type": "projected", "deadline_label": "~20 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Республиканские первенства, этапы Кубка Беларуси и открытые фестивали боулдеринга и трудности в Минске, Гродно и Гомеле.", "summaryEn": "National youth climbing championships and open bouldering/lead cups across Minsk, Grodno, and Gomel.", "whyRu": "Официальный рейтинг, выполнение спортивных разрядов и открытые сеты для любителей.", "whyEn": "Official rankings, athletic qualifications, and open amateur categories.", "thinkRu": "Потребуется медицинская справка-допуск и скальные туфли.", "thinkEn": "Requires medical clearance and climbing shoes.", "prizeRu": "Медали, кубки БФСА и призы от скалодромов", "prizeEn": "Medals, national cups, and climbing gear prizes", "url": "https://bfsa.by/"},
    {"id": "act-by-sport-3", "title": "Республиканские юношеские и школьные турниры по волейболу (БФВ, Беларусь)", "titleEn": "Belarus Youth & School Volleyball Championships (BVF)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Волейбол", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 21, "age": "13–21", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Белорусская федерация волейбола", "deadline": "2027-02-25", "deadline_type": "projected", "deadline_label": "~25 фев (ожидается)", "deadlineStatus": "projected", "summaryRu": "Детско-юношеская волейбольная лига «Мяч над сеткой» и первенства по классическому и пляжному волейболу в регионах Беларуси.", "summaryEn": "Belarus Youth Volleyball League and national indoor/beach volleyball championships.", "whyRu": "Регулярные туры по всей стране и отбор в юношеские сборные.", "whyEn": "Regular nationwide match rounds and youth national team scouting.", "thinkRu": "Участие командное — через школьные секции или ДЮСШ.", "thinkEn": "Team registration via school clubs or youth sports schools.", "prizeRu": "Кубки, медали, форма и спортивные разряды", "prizeEn": "Cups, medals, kits, and athletic ranks", "url": "https://bvf.by/"},
    {"id": "act-by-sport-4", "title": "Республиканский футбольный турнир «Кожаный мяч» и юношеские лиги АБФФ (Беларусь)", "titleEn": "Belarus Youth Football League & Leather Ball Cup (ABFF)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Футбол", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Ассоциация «Белорусская федерация футбола» (АБФФ)", "deadline": "2027-04-20", "deadline_type": "projected", "deadline_label": "~20 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Массовые школьные соревнования «Кожаный мяч» для юношей и девушек, а также республиканское юношеское первенство по футболу.", "summaryEn": "Nationwide grassroots school football tournament and youth leagues across Belarus.", "whyRu": "Финалы проходят на полях АБФФ в Минске, полностью бесплатное участие.", "whyEn": "Finals hosted at ABFF facilities in Minsk with free entry.", "thinkRu": "Заявки подаются от команд районов, школ или любительских секций.", "thinkEn": "Teams enter through school or district football qualifiers.", "prizeRu": "Кубки, медали, футбольные мячи и экипировка", "prizeEn": "Trophies, medals, match balls, and team kits", "url": "https://abff.by/"},
    {"id": "act-by-sport-5", "title": "Республиканские соревнования по плаванию «Весёлый дельфин» и Кубки БФП (Беларусь)", "titleEn": "Belarus National Youth Swimming Competitions", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Плавание", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Брест", "minAge": 13, "maxAge": 20, "age": "13–20", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Белорусская федерация плавания", "deadline": "2027-03-18", "deadline_type": "projected", "deadline_label": "~18 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальные республиканские старты и первенства среди юниоров в олимпийских бассейнах Бреста, Минска и Гомеля.", "summaryEn": "Official national youth and junior swimming championships in Brest, Minsk, and Gomel.", "whyRu": "Электронный хронометраж, выполнение нормативов и официальные протоколы БФП.", "whyEn": "Electronic timing and official national rank qualification.", "thinkRu": "Нужна заявка от спортшколы или клуба и действующая медсправка.", "thinkEn": "Requires club/school nomination and valid medical clearance.", "prizeRu": "Медали, дипломы и выполнение спортивных разрядов", "prizeEn": "Medals, diplomas, and official rankings", "url": "https://blrswimming.by/"},
    {"id": "act-by-sport-6", "title": "Юниорские турниры Белорусской теннисной федерации (БТФ)", "titleEn": "Belarus Tennis Federation Junior Tour (BTF)", "category": "Sports", "type": "Спорт", "eventType": "Спортивные соревнования", "subject": "Теннис", "level": "Национальный", "format": "Офлайн", "country": "Беларусь", "city": "Минск", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": True, "costRu": "Турнирный взнос", "costEn": "Entry fee", "organizer": "Белорусская теннисная федерация", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Регулярные республиканские и открытые рейтинговые турниры по теннису в категориях U14, U16 и U18 по всей Беларуси.", "summaryEn": "Year-round national ranked junior tennis tournaments (U14, U16, U18) across Belarus.", "whyRu": "Официальный рейтинг БТФ и международные турниры ITF/Tennis Europe в календаре.", "whyEn": "Official BTF ranking points and international tour exposure.", "thinkRu": "Необходима регистрация в базе игроков БТФ и допуск врача.", "thinkEn": "Requires BTF player registration and medical clearance.", "prizeRu": "Рейтинговые очки, кубки и медали", "prizeEn": "Ranking points, trophies, and medals", "url": "https://tennis.by/"},
    {"id": "act-res-lumiere", "title": "Исследовательская программа Lumiere Research Scholar Program", "titleEn": "Lumiere Research Scholar Program", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Физика", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": True, "costRu": "Платно (есть полные гранты / Financial Aid)", "costEn": "Paid (Need-based Financial Aid available)", "organizer": "Lumiere Education (Harvard & Oxford founders)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (4 потока/год)", "deadlineStatus": "rolling", "summaryRu": "Индивидуальная 1-на-1 исследовательская программа с PhD-менторами из Гарварда, MIT, Оксфорда и Стэнфорда: физика, астрофизика, ИИ, биология, экономика и гуманитарные науки. Итог — полноценная научная статья.", "summaryEn": "1-on-1 online research mentorship with PhD scholars from Harvard, MIT, Oxford & Stanford across STEM and humanities. Rolling cohorts year-round with financial aid.", "whyRu": "Сильнейший пункт в заявке в зарубежные вузы: реальное самостоятельное исследование и рекомендательное письмо от PhD-ментора.", "whyEn": "Standout university application credential: independent research paper and PhD mentor guidance.", "thinkRu": "Рабочий язык — английский; если нужен грант, подавай заявку на Lumiere Research Inclusion Foundation заранее.", "thinkEn": "Conducted in English; apply early if requesting need-based financial aid.", "prizeRu": "Готовая научная работа, сертификат и помощь с публикацией в журналах", "prizeEn": "Completed research paper, certificate, and publication support", "url": "https://www.lumiere-education.com/"},
    {"id": "act-res-polygence", "title": "Онлайн-менторство по исследованиям Polygence Research Program", "titleEn": "Polygence Research Mentorship Program", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Искусственный интеллект", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": True, "costRu": "Платно (есть стипендии)", "costEn": "Paid (scholarships available)", "organizer": "Polygence", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Rolling)", "deadlineStatus": "rolling", "summaryRu": "Гибкая круглогодичная онлайн-программа 1-на-1 исследований для старшеклассников по любым темам: от машинного обучения и нейронаук до кино и политологии.", "summaryEn": "Flexible year-round rolling 1-on-1 research mentorship pairing high schoolers with PhD mentors in any discipline.", "whyRu": "Можно стартовать в любой месяц года, выбрать формат итогового проекта (статья, код, подкаст, симпозиум) и защитить его на Polygence Symposium.", "whyEn": "Start any month, pick your deliverable (paper, code, prototype), and present at the Symposium.", "thinkRu": "Нужен уверенный английский (B2+) и готовность выделять 3–5 часов в неделю.", "thinkEn": "Requires solid English (B2+) and 3–5 hours per week of independent work.", "prizeRu": "Завершённый научный проект, публикация и выступление на симпозиуме", "prizeEn": "Completed research project, publication guidance, and symposium presentation", "url": "https://www.polygence.org/"},
    {"id": "act-res-pioneer", "title": "Международная исследовательская программа Pioneer Academics", "titleEn": "Pioneer Academics Online Research Program", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Экономика", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 15, "maxAge": 19, "age": "15–19", "paid": True, "costRu": "Платно (есть полная финансовая помощь)", "costEn": "Paid (full need-based aid available)", "organizer": "Pioneer Academics / Oberlin College", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Весна/Лето)", "deadlineStatus": "rolling", "summaryRu": "Единственная полностью аккредитованная онлайн-программа исследований для старшеклассников с профессорами ведущих университетов США и зачётом университетских кредитов.", "summaryEn": "Accredited undergraduate-level online research program mentored by US university professors with college credit.", "whyRu": "Высочайший академический престиж среди приёмных комиссий США, реальные университетские кредиты и публикация в Pioneer Research Journal.", "whyEn": "High admissions credibility, real college credit, and eligibility for the Pioneer Research Journal.", "thinkRu": "Строгий конкурсный отбор (собеседование и эссе на английском).", "thinkEn": "Selective admissions process including an interview and timed writing.", "prizeRu": "Университетские кредиты, оценка профессора и научная статья", "prizeEn": "College credits, faculty evaluation, and original research paper", "url": "https://pioneeracademics.com/"},
    {"id": "act-res-horizon", "title": "Академическая программа исследований Horizon Academic", "titleEn": "Horizon Academic Research Program", "category": "Social Sciences", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Биология", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": True, "costRu": "Платно (есть скидки и гранты)", "costEn": "Paid (need-based aid available)", "organizer": "Horizon Academic", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Триместры)", "deadlineStatus": "rolling", "summaryRu": "Онлайн-триместры (весна, лето, осень, зима) с написанием 20-страничной исследовательской статьи под руководством профессоров и PhD из топ-университетов мира.", "summaryEn": "Rolling quarterly online research seminars & 1-on-1 labs guiding high schoolers to write a 20-page academic paper.", "whyRu": "Есть как индивидуальный формат, так и мини-семинары по 4–6 человек со студентами со всего мира.", "whyEn": "Offers both 1-on-1 mentorship and small global seminars of 4–6 peers.", "thinkRu": "Работа полностью на английском языке, нагрузка около 5–7 часов в неделю.", "thinkEn": "Conducted fully in English; expect 5–7 hours of research weekly.", "prizeRu": "Научная статья, академический транскрипт и рекомендация", "prizeEn": "20-page research paper, grade report, and mentor recommendation", "url": "https://www.horizoninspires.com/"},
    {"id": "act-res-ccir", "title": "Исследовательская академия CCIR (Cambridge Centre for International Research)", "titleEn": "Cambridge Centre for International Research (CCIR) Online", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Астрономия", "level": "Международный", "format": "Онлайн", "country": "Великобритания", "city": "", "minAge": 14, "maxAge": 20, "age": "14–20", "paid": True, "costRu": "Платно (есть стипендии)", "costEn": "Paid (scholarships available)", "organizer": "Cambridge Centre for International Research", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Rolling)", "deadlineStatus": "rolling", "summaryRu": "Онлайн-исследования с преподавателями и исследователями Кембриджа, Оксфорда и Лиги Плюща — от квантовой физики и астрофизики до медицины и права.", "summaryEn": "Rolling online research academies taught by Cambridge, Oxford, and Ivy League faculty across STEM and humanities.", "whyRu": "Отличный вариант для тех, кто целится в вузы Великобритании, Европы и США.", "whyEn": "Strong fit for applicants targeting UK, European, and US universities.", "thinkRu": "Приём заявок идёт круглый год по потокам — проверяй стипендиальные дедлайны.", "thinkEn": "Rolling cohorts year-round — check scholarship windows early.", "prizeRu": "Исследовательская работа, оценка ментора и сертификат CCIR", "prizeEn": "Research paper, academic evaluation, and CCIR certificate", "url": "https://cambridge-research.org/"},
    {"id": "act-res-inspirit", "title": "Исследовательская программа по ИИ Inspirit AI Scholars", "titleEn": "Inspirit AI Scholars (Stanford & MIT Alumni)", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Машинное обучение", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 13, "maxAge": 19, "age": "13–19", "paid": True, "costRu": "Платно (есть гранты)", "costEn": "Paid (financial aid available)", "organizer": "Inspirit AI", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Rolling)", "deadlineStatus": "rolling", "summaryRu": "Онлайн-интенсивы и менторские проекты по машинному обучению и ИИ (Python, нейросети, медицина, астрономия, климат) от выпускников Стэнфорда и MIT.", "summaryEn": "Rolling online AI research and project cohorts led by Stanford & MIT alumni applying ML to science and society.", "whyRu": "Подходит даже начинающим в программировании — за один поток собирается реальный AI-проект для GitHub и портфолио.", "whyEn": "Beginner-friendly tracks that culminate in a real AI research project for your portfolio.", "thinkRu": "Занятия проходят в живом онлайн-формате на английском по выходным или на каникулах.", "thinkEn": "Live online English sessions held on weekends or school breaks.", "prizeRu": "Готовый AI-проект, презентация и сертификат Inspirit AI", "prizeEn": "Completed AI project, live showcase, and certificate", "url": "https://www.inspiritai.com/"},
    {"id": "act-res-indigo", "title": "Научное менторство Indigo Research Intensive", "titleEn": "Indigo Research Intensive Program", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Нейронауки", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": True, "costRu": "Платно (есть стипендии)", "costEn": "Paid (scholarships available)", "organizer": "Indigo Research", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Rolling)", "deadlineStatus": "rolling", "summaryRu": "Круглогодичная онлайн-программа научного менторства с профессорами США и Великобритании: от постановки гипотезы до подготовки статьи к публикации.", "summaryEn": "Rolling online research mentorship guiding teens from hypothesis design to publication-ready papers.", "whyRu": "Небольшие когорты и персональная обратная связь по академическому письму и анализу данных.", "whyEn": "Close professor feedback on academic writing, methodology, and data analysis.", "thinkRu": "Необходим английский уровня B2+.", "thinkEn": "Requires B2+ English proficiency.", "prizeRu": "Научная статья и помощь с подачей в студенческие журналы", "prizeEn": "Research paper and journal submission guidance", "url": "https://www.indigoresearch.org/"},
    {"id": "act-res-nyas", "title": "Бесплатная исследовательская академия The Junior Academy (NYAS)", "titleEn": "The Junior Academy — New York Academy of Sciences", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Наука", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 13, "maxAge": 17, "age": "13–17", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "New York Academy of Sciences (NYAS)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (2 набора/год)", "deadlineStatus": "rolling", "summaryRu": "Полностью бесплатное глобальное онлайн-сообщество юных исследователей: международные команды решают реальные научные и инженерные вызовы вместе с менторами индустрии.", "summaryEn": "100% free global online STEM innovation community where student teams solve real-world challenges with mentors.", "whyRu": "Бесплатный доступ к мировому научному нетворкингу, вебинарам учёных и проектам в интернациональных командах.", "whyEn": "Completely free access to global STEM peers, scientist mentors, and team innovation challenges.", "thinkRu": "Открыто для школьников 13–17 лет; требуется анкета на английском.", "thinkEn": "Open to ages 13–17 worldwide; application in English.", "prizeRu": "Членство в NYAS, сертификаты и приглашение на Global STEM Alliance Summit", "prizeEn": "NYAS membership, certificates, and Global STEM Alliance Summit invite", "url": "https://www.nyas.org/learning/high-school-research-programs/"},
    {"id": "act-abroad-us-1", "title": "Инвестиционный чемпионат Уортонской школы бизнеса (Wharton Global Youth)", "titleEn": "Wharton Global High School Investment Competition (UPenn, Online)", "category": "Business", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Финансы и финтех", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 18, "age": "14–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Wharton School, University of Pennsylvania", "deadline": "2027-09-15", "deadline_type": "projected", "deadline_label": "~15 сен (ожидается)", "deadlineStatus": "projected", "summaryRu": "Бесплатный международный онлайн-конкурс по инвестициям и финансовой аналитике от Wharton (UPenn) для команд старшеклассников со всего мира.", "summaryEn": "Free global online investment strategy competition hosted by Wharton (University of Pennsylvania).", "whyRu": "Один из самых узнаваемых конкурсов для поступления в бизнес- и экономические вузы США.", "whyEn": "Gold-standard free competition for students applying to US business and economics programs.", "thinkRu": "Нужна команда из 4–7 школьников и учитель-куратор.", "thinkEn": "Requires a team of 4–7 high school students and a school advisor.", "prizeRu": "Сертификаты Wharton, финал и признание в заявках в вузы США", "prizeEn": "Wharton certificates and global finals recognition", "url": "https://globalyouth.wharton.upenn.edu/investment-competition/"},
    {"id": "act-abroad-us-2", "title": "Harvard CS50x Puzzle Day & Global Online Coding Challenge", "titleEn": "Harvard CS50x Puzzle Day (Global Online)", "category": "STEM", "type": "Хакатон", "eventType": "Хакатоны и командные проекты", "subject": "Информатика", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 13, "maxAge": 25, "age": "13–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Harvard University (CS50)", "deadline": "2027-04-01", "deadline_type": "projected", "deadline_label": "~1 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Ежегодный всемирный онлайн-турнир логических и алгоритмических головоломок от курса CS50 Гарвардского университета. Открыт для всех стран.", "summaryEn": "Annual worldwide online logic and problem-solving competition hosted by Harvard's CS50 team.", "whyRu": "Полностью бесплатно, не требует идеального кода и даёт официальный сертификат CS50 от Гарварда.", "whyEn": "100% free, open to all backgrounds, and awards official Harvard CS50 certificates.", "thinkRu": "Участвовать можно одному или командой до 4 человек в течение одного уикенда.", "thinkEn": "Compete solo or in teams of up to 4 over a single weekend.", "prizeRu": "Официальный сертификат CS50 Harvard University", "prizeEn": "Official Harvard CS50 certificate", "url": "https://cs50.harvard.edu/x/"},
    {"id": "act-abroad-us-3", "title": "Stanford Pre-Collegiate Summer Institutes (Онлайн-курсы Стэнфорда)", "titleEn": "Stanford Pre-Collegiate Summer Institutes (Online)", "category": "STEM", "type": "Программа", "eventType": "Образовательные программы", "subject": "Математика", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 14, "maxAge": 17, "age": "14–17", "paid": True, "costRu": "Платно (есть финансовая помощь)", "costEn": "Paid (financial aid available)", "organizer": "Stanford University", "deadline": "2027-03-20", "deadline_type": "projected", "deadline_label": "~20 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Летние онлайн-интенсивы Стэнфордского университета для школьников 8–11 классов: астрофизика, ИИ, квантовая физика, биоинженерия, право, креативное письмо.", "summaryEn": "Intensive online summer courses by Stanford across astrophysics, AI, bioengineering, law, and writing.", "whyRu": "Живые семинары с преподавателями Стэнфорда из любой точки мира и сильный академический опыт.", "whyEn": "Live interactive seminars with Stanford instructors accessible from anywhere.", "thinkRu": "Есть потребность в хорошем английском; финансовую помощь нужно запрашивать при подаче.", "thinkEn": "Requires fluent English; submit financial aid forms alongside your application.", "prizeRu": "Сертификат Stanford Pre-Collegiate Studies и портфолио-проект", "prizeEn": "Stanford Pre-Collegiate certificate and seminar project", "url": "https://spcs.stanford.edu/programs/stanford-pre-collegiate-summer-institutes"},
    {"id": "act-abroad-us-4", "title": "Серия международных студенческих конкурсов The New York Times", "titleEn": "The New York Times Student Contests (Global Online)", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Журналистика и медиа", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 13, "maxAge": 19, "age": "13–19", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "The New York Times Learning Network", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (каждый месяц)", "deadlineStatus": "rolling", "summaryRu": "Круглогодичная серия бесплатных международных конкурсов для подростков: эссе, STEM-письмо, подкасты, обзоры книг и фильмов, журналистика.", "summaryEn": "Year-round free international teen contests in STEM writing, essays, podcasts, reviews, and journalism.", "whyRu": "Победителей публикуют на сайте The New York Times — это мечта для заявки в университеты США.", "whyEn": "Winners are published on The New York Times website — huge admissions boost.", "thinkRu": "Все работы подаются на английском языке, каждый месяц открывается новый тематический конкурс.", "thinkEn": "Submissions are in English with a new contest theme almost every month.", "prizeRu": "Публикация в The New York Times и официальное признание", "prizeEn": "Publication on NYTimes.com and official recognition", "url": "https://www.nytimes.com/spotlight/learning-contests"},
    {"id": "act-abroad-cn-1", "title": "Всемирный конкурс китайского языка и культуры «Китайский мост» (Chinese Bridge)", "titleEn": "Chinese Bridge (Hanyu Qiao) International Competition (Online)", "category": "Humanities", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Языки", "level": "Международный", "format": "Онлайн", "country": "Китай", "city": "", "minAge": 14, "maxAge": 25, "age": "14–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Center for Language Education and Cooperation (Китай)", "deadline": "2027-04-20", "deadline_type": "projected", "deadline_label": "~20 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный международный конкурс по китайскому языку и культуре для школьников и студентов с онлайн-отбором и стипендиями на обучение в университетах Китая.", "summaryEn": "Flagship global Chinese language and culture competition awarding scholarships to study in China.", "whyRu": "Победители получают государственные стипендии на учёбу в Китае (включая бакалавриат и языковые стажировки).", "whyEn": "Winners receive scholarships for degree or language study at top Chinese universities.", "thinkRu": "Отборочные этапы проходят онлайн через Институты Конфуция в твоей стране.", "thinkEn": "Qualifying rounds run online via Confucius Institutes in your region.", "prizeRu": "Стипендии на обучение в Китае, дипломы и поездка на финал", "prizeEn": "Chinese university scholarships, diplomas, and finals trip", "url": "http://bridge.chinese.cn/"},
    {"id": "act-abroad-cn-2", "title": "Премия Университета Цинхуа S.-T. Yau High School Science Award (Китай / Онлайн)", "titleEn": "S.-T. Yau High School Science Award (Tsinghua University, Online)", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Математика", "level": "Международный", "format": "Онлайн", "country": "Китай", "city": "", "minAge": 14, "maxAge": 19, "age": "14–19", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Tsinghua University / Shing-Tung Yau", "deadline": "2027-09-15", "deadline_type": "projected", "deadline_label": "~15 сен (ожидается)", "deadlineStatus": "projected", "summaryRu": "Один из самых престижных международных исследовательских конкурсов Азии от Университета Цинхуа (математика, физика, химия, биология, информатика, экономика) с онлайн-подачей со всего мира.", "summaryEn": "Asia's premier high school research award by Tsinghua University across math, physics, chem, bio, CS, and econ.", "whyRu": "Высоко ценится при поступлении в Цинхуа, Пекинский университет, Гонконг, США и Европу.", "whyEn": "Highly respected by admissions offices in China, Hong Kong, the US, and Europe.", "thinkRu": "Подаётся оригинальная научная работа на английском языке (индивидуально или в команде до 3 чел.).", "thinkEn": "Submit an original research paper in English (solo or team of up to 3).", "prizeRu": "Денежные премии, золотые/серебряные медали и приглашение в Цинхуа", "prizeEn": "Cash awards, medals, and Tsinghua University recognition", "url": "http://www.yau-awards.com/"},
    {"id": "act-abroad-cn-3", "title": "Международный IT-чемпионат Huawei ICT Competition (Китай / Глобальный онлайн)", "titleEn": "Huawei ICT Competition (Global Online)", "category": "STEM", "type": "Хакатон", "eventType": "Хакатоны и командные проекты", "subject": "Информатика", "level": "Международный", "format": "Онлайн", "country": "Китай", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Huawei (Китай)", "deadline": "2027-11-15", "deadline_type": "projected", "deadline_label": "~15 ноя (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейший глобальный онлайн-чемпионат по облачным технологиям, сетям, ИИ и инновациям от Huawei для студентов из 80+ стран.", "summaryEn": "Major global online tech competition in AI, Cloud, Networking, and Innovation by Huawei.", "whyRu": "Бесплатное обучение на платформе Huawei, международный сертификат и поездка финалистов в Шэньчжэнь.", "whyEn": "Free training resources, industry certifications, and global finals in Shenzhen.", "thinkRu": "Ориентировано на студентов вузов и старших курсов колледжей.", "thinkEn": "Primarily aimed at university and college students.", "prizeRu": "Сертификаты Huawei, призы и поездка на мировой финал в Китай", "prizeEn": "Huawei certifications, tech prizes, and trip to China finals", "url": "https://e.huawei.com/en/talent/ict-academy/"},
    {"id": "act-abroad-cn-4", "title": "Стипендии Правительства Китая (CSC) и онлайн-подготовка к вузам Китая", "titleEn": "Chinese Government Scholarship (CSC) — Online Application", "category": "Social Sciences", "type": "Программа", "eventType": "Образовательные программы", "subject": "Языки", "level": "Международный", "format": "Онлайн", "country": "Китай", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Бесплатно (полный грант)", "costEn": "Free (full scholarship)", "organizer": "China Scholarship Council (Campus China)", "deadline": "2027-03-31", "deadline_type": "projected", "deadline_label": "~31 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальный портал поступления в университеты Китая онлайн на программы бакалавриата и магистратуры (на английском или китайском) с полным покрытием обучения, общежития и стипендией.", "summaryEn": "Official online portal for full Chinese Government Scholarships covering tuition, housing, and monthly stipend.", "whyRu": "Можно поступить полностью онлайн на англоязычные программы в топ-вузы Китая с полным грантом.", "whyEn": "Apply 100% online to English-taught or Chinese-taught degrees with full funding.", "thinkRu": "Готовь транскрипт оценок, мотивационное письмо и сертификат IELTS/HSK заранее.", "thinkEn": "Prepare transcripts, study plan, and IELTS/HSK certificates early.", "prizeRu": "Полный грант на обучение, проживание и ежемесячная стипендия в Китае", "prizeEn": "Full tuition, dorm accommodation, and monthly living stipend", "url": "https://www.campuschina.org/"},
    {"id": "act-abroad-de-1", "title": "Международная олимпиада по немецкому языку (IDO — Goethe-Institut, Германия)", "titleEn": "Internationale Deutscholympiade (Goethe-Institut, Germany)", "category": "Humanities", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Языки", "level": "Международный", "format": "Онлайн", "country": "Германия", "city": "", "minAge": 14, "maxAge": 17, "age": "14–17", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Goethe-Institut (Германия)", "deadline": "2027-03-15", "deadline_type": "projected", "deadline_label": "~15 мар (ожидается)", "deadlineStatus": "projected", "summaryRu": "Крупнейшая мировая олимпиада по немецкому языку для школьников (уровни A2–C1) с онлайн-отборами и грантами на летние курсы в Германии.", "summaryEn": "World's largest German language olympiad for teens (A2–C1) with online qualifiers and Germany stipends.", "whyRu": "Идеальный шаг для поступления в бесплатные университеты Германии и получения сертификатов Goethe.", "whyEn": "Great stepping stone toward tuition-free German universities and Goethe certificates.", "thinkRu": "Национальные туры проходят онлайн в партнёрстве с местными отделениями Goethe-Institut.", "thinkEn": "National qualifiers run online through regional Goethe-Institut branches.", "prizeRu": "Стипендии на языковые программы в Германии и дипломы Goethe-Institut", "prizeEn": "Germany study stipends and official Goethe-Institut diplomas", "url": "https://www.goethe.de/de/spr/unt/ver/ido.html"},
    {"id": "act-abroad-de-2", "title": "Стипендии и онлайн-программы поступления в Германию DAAD", "titleEn": "DAAD Germany Scholarships & Online University Prep", "category": "STEM", "type": "Программа", "eventType": "Образовательные программы", "subject": "Инженерия", "level": "Международный", "format": "Онлайн", "country": "Германия", "city": "", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "DAAD (German Academic Exchange Service)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (по программам)", "deadlineStatus": "rolling", "summaryRu": "Официальная база стипендий, летних онлайн-школ, бесплатных англоязычных и немецкоязычных программ вузов Германии (TUM, RWTH, LMU и др.).", "summaryEn": "Official German database of scholarships, online prep courses, and tuition-free degree programs in Germany.", "whyRu": "Государственные вузы Германии в большинстве бесплатны для иностранцев — подача документов проходит онлайн.", "whyEn": "Most public German universities charge zero tuition — complete application guidance online.", "thinkRu": "Проверь требования к Studienkolleg или 1 году вуза в своей стране прямо в базе DAAD.", "thinkEn": "Verify direct-entry vs. Studienkolleg requirements in the DAAD database.", "prizeRu": "Стипендии DAAD от €934/мес и доступ к бесплатному образованию в Германии", "prizeEn": "DAAD scholarships (€934+/mo) and tuition-free German university admission", "url": "https://www.daad.de/en/"},
    {"id": "act-abroad-de-3", "title": "Онлайн-олимпиада по математике и CS Constructor University (Германия)", "titleEn": "Constructor University Online STEM Competition (Germany)", "category": "STEM", "type": "Олимпиада", "eventType": "Олимпиады и соревнования", "subject": "Информатика", "level": "Международный", "format": "Онлайн", "country": "Германия", "city": "", "minAge": 15, "maxAge": 19, "age": "15–19", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Constructor University (Бремен, Германия)", "deadline": "2027-04-30", "deadline_type": "projected", "deadline_label": "~30 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Международные онлайн-конкурсы и стипендиальные челленджи по математике, программированию и физике от англоязычного университета в Германии.", "summaryEn": "International online math, CS, and STEM scholarship challenges hosted by Bremen's English-taught university.", "whyRu": "Можно выиграть значительные стипендии на англоязычный бакалавриат в Европе прямо из дома.", "whyEn": "Earn merit scholarships for an English-taught European bachelor's degree online.", "thinkRu": "Задания на английском языке, ориентированы на 10–11 классы.", "thinkEn": "English-language problems geared toward upper high school students.", "prizeRu": "Стипендии на обучение в Германии и сертификаты призёров", "prizeEn": "Merit tuition scholarships in Germany and winner certificates", "url": "https://constructor.university/"},
    {"id": "act-abroad-fr-1", "title": "Sciences Po Pre-College Online Program (Франция / Онлайн)", "titleEn": "Sciences Po Pre-College Online Program (France)", "category": "Social Sciences", "type": "Программа", "eventType": "Образовательные программы", "subject": "Политология", "level": "Международный", "format": "Онлайн", "country": "Франция", "city": "", "minAge": 15, "maxAge": 18, "age": "15–18", "paid": True, "costRu": "Платно", "costEn": "Paid", "organizer": "Sciences Po (Париж, Франция)", "deadline": "2027-05-15", "deadline_type": "projected", "deadline_label": "~15 мая (ожидается)", "deadlineStatus": "projected", "summaryRu": "Официальная онлайн-программа одного из лучших гуманитарных и дипломатических вузов Европы (Sciences Po, Париж): международные отношения, климат, право и экономика на английском.", "summaryEn": "Official online pre-college program by Sciences Po Paris covering global affairs, law, and economics in English.", "whyRu": "Опыт учёбы в топ-вузе Франции полностью онлайн на английском языке — без знания французского.", "whyEn": "Experience a top French university 100% online in English — no French required.", "thinkRu": "Нужно мотивационное письмо, школьные оценки и английский B2+.", "thinkEn": "Requires motivation letter, transcripts, and B2+ English.", "prizeRu": "Сертификат Sciences Po Paris и рекомендация для портфолио", "prizeEn": "Official Sciences Po Paris certificate", "url": "https://www.sciencespo.fr/summer/en/academics/pre-college-online-programme/"},
    {"id": "act-abroad-fr-2", "title": "Онлайн-поступление во Францию и стипендии Campus France / Eiffel", "titleEn": "Campus France — Online Admission & Scholarships in France", "category": "Humanities", "type": "Программа", "eventType": "Образовательные программы", "subject": "Языки", "level": "Международный", "format": "Онлайн", "country": "Франция", "city": "", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Campus France (Франция)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (Études en France)", "deadlineStatus": "rolling", "summaryRu": "Официальная платформа онлайн-поступления в государственные университеты и Grandes Écoles Франции (программы на английском и французском) + база стипендий.", "summaryEn": "Official online portal for applying to French public universities, Grandes Écoles, and government scholarships.", "whyRu": "Единое окно подачи документов в 7 вузов Франции онлайн и каталог 1 700+ программ на английском.", "whyEn": "Apply online to up to 7 French universities with 1,700+ English-taught programs.", "thinkRu": "Подача на бакалавриат (DAP) обычно открывается с октября по декабрь.", "thinkEn": "Undergraduate DAP windows typically run October through December.", "prizeRu": "Поступление в вузы Франции и стипендии (включая Eiffel / правительственные гранты)", "prizeEn": "French university admission and scholarship access", "url": "https://www.campusfrance.org/en"},
    {"id": "act-abroad-eu-1", "title": "Конкурс молодых учёных Евросоюза EUCYS (Европа / Онлайн-отбор)", "titleEn": "European Union Contest for Young Scientists (EUCYS)", "category": "STEM", "type": "Исследование", "eventType": "Исследования и лаборатории", "subject": "Физика", "level": "Международный", "format": "Онлайн", "country": "Европа", "city": "", "minAge": 14, "maxAge": 20, "age": "14–20", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "European Commission (Европа)", "deadline": "2027-06-01", "deadline_type": "projected", "deadline_label": "~1 июн (ожидается)", "deadlineStatus": "projected", "summaryRu": "Главный научный конкурс Европы для школьников и молодых исследователей по физике, химии, биологии, инженерии, информатике и социальным наукам.", "summaryEn": "Europe's premier scientific research competition for young scientists across STEM and social sciences.", "whyRu": "Гранты до €7 000, стажировки в CERN и ESA и признание во всех университетах Европы.", "whyEn": "Cash prizes up to €7,000, CERN/ESA research visits, and pan-European prestige.", "thinkRu": "Отбор проходит через национальные научные конкурсы стран-участниц.", "thinkEn": "Projects qualify via national young scientist fairs.", "prizeRu": "Премии до €7 000, визиты в CERN, ESA и EMBL", "prizeEn": "Prizes up to €7,000 plus CERN, ESA, and EMBL fellowships", "url": "https://research-and-innovation.ec.europa.eu/funding/funding-opportunities/eucys_en"},
    {"id": "act-abroad-uk-1", "title": "Международный конкурс эссе Immerse Education (Оксфорд и Кембридж, Онлайн)", "titleEn": "Immerse Education Essay Competition (Oxford & Cambridge, Online)", "category": "Humanities", "type": "Конкурс", "eventType": "Конкурсы и проекты", "subject": "Научное письмо", "level": "Международный", "format": "Онлайн", "country": "Великобритания", "city": "", "minAge": 13, "maxAge": 18, "age": "13–18", "paid": False, "costRu": "Бесплатно", "costEn": "Free", "organizer": "Immerse Education (Великобритания)", "deadline": "2027-08-31", "deadline_type": "projected", "deadline_label": "~31 авг (ожидается)", "deadlineStatus": "projected", "summaryRu": "Бесплатный международный онлайн-конкурс академических эссе по 20+ направлениям (от медицины и астрофизики до права и архитектуры) со стипендиями до 100% на программы Оксфорда и Кембриджа.", "summaryEn": "Free global online academic essay competition across 20+ subjects awarding up to 100% scholarships for Oxford & Cambridge programs.", "whyRu": "Отличная тренировка британского академического письма для поступления в UK и Европу.", "whyEn": "Great practice in UK-style academic essays with full scholarship awards.", "thinkRu": "Объём эссе всего ~500 слов на английском по одной из выбранных тем.", "thinkEn": "Write a focused ~500-word essay in English on your chosen prompt.", "prizeRu": "Полные (100%) и частичные стипендии на академические программы UK", "prizeEn": "Up to 100% scholarships for Oxford/Cambridge academic programs", "url": "https://www.immerse.education/essay-competition/"},
    {"id": "act-abroad-eu-2", "title": "Европейская олимпиада и онлайн-проекты Erasmus+ / Youth Opportunities (Европа)", "titleEn": "Erasmus+ & European Youth Online Programs & Exchanges", "category": "Social Sciences", "type": "Программа", "eventType": "Образовательные программы", "subject": "Дипломатия", "level": "Международный", "format": "Онлайн", "country": "Европа", "city": "", "minAge": 16, "maxAge": 25, "age": "16–25", "paid": False, "costRu": "Бесплатно (гранты ЕС)", "costEn": "Free (EU grants)", "organizer": "European Commission / Erasmus+", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Онлайн-обмены, виртуальные молодёжные проекты, волонтёрство и стипендиальные программы Erasmus Mundus в университетах Европы.", "summaryEn": "Virtual youth exchanges, collaborative online projects, and Erasmus Mundus scholarships across Europe.", "whyRu": "Бесплатные международные проекты с участниками из десятков европейских стран.", "whyEn": "Funded European projects and full-scholarship pathways open worldwide.", "thinkRu": "Выбирай треки Virtual Exchanges или Erasmus Mundus в каталоге программ.", "thinkEn": "Look for Virtual Exchanges or Erasmus Mundus tracks in the official catalog.", "prizeRu": "Сертификат Youthpass, гранты и международный нетворкинг", "prizeEn": "Official Youthpass certificate, grants, and European networking", "url": "https://erasmus-plus.ec.europa.eu/"},
    {"id": "act-intern-1", "title": "Оплачиваемые стажировки Яндекса (Young&&Yandex)", "titleEn": "Yandex Paid Student Internships (Young&&Yandex)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Программирование", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Оплачиваемая стажировка", "costEn": "Paid internship", "organizer": "Яндекс Образование", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично (набор весь год)", "deadlineStatus": "rolling", "summaryRu": "Оплачиваемые стажировки по разработке (Backend, Frontend, Mobile, ML/AI), аналитике данных, менеджменту, маркетингу и дизайну — можно совмещать с учёбой (20–40 ч/нед), есть удалёнка и офисы в РФ, Беларуси и Казахстане.", "summaryEn": "Year-round paid internships in Software Engineering, ML/AI, Analytics, Product, and Design with flexible hours.", "whyRu": "Реальные задачи в боевых сервисах, сильный ментор, достойная зарплата и высокий шанс перехода в штат.", "whyEn": "Real production projects, dedicated mentor, competitive pay, and strong full-time conversion.", "thinkRu": "Для технаправлений нужно пройти алгоритмический контест и 1–2 технических интервью.", "thinkEn": "Technical tracks include an online algorithmic contest and 1–2 coding interviews.", "prizeRu": "Зарплата стажёра, опыт в бигтехе и оффер в штат Яндекса", "prizeEn": "Competitive internship salary and full-time return offer potential", "url": "https://yandex.ru/yaintern/"},
    {"id": "act-intern-2", "title": "Стажировки Т-Банка «Т-Старт» (разработка, аналитика, продукт)", "titleEn": "T-Bank Paid Internships (T-Start)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Анализ данных", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Оплачиваемая стажировка", "costEn": "Paid internship", "organizer": "Т-Образование (Т-Банк)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Оплачиваемые стажировки для студентов от 1 курса по Python, Java, Go, ML, Data Science, системному анализу и продукту. Гибкий график от 20 часов в неделю и удалённый формат.", "summaryEn": "Paid internships for university students in Software Engineering, Data Science, Analytics, and Product with remote options.", "whyRu": "Берут уже с младших курсов, быстрый рост и прозрачный карьерный трек.", "whyEn": "Open to early undergraduates with fast onboarding and real fintech scale.", "thinkRu": "Включает онлайн-тест (экзамен) и собеседование с командой.", "thinkEn": "Includes an online technical assessment and team interview.", "prizeRu": "Оплата труда, менторство и оффер в команду Т-Банка", "prizeEn": "Paid role, mentorship, and return offer path", "url": "https://education.tbank.ru/start/"},
    {"id": "act-intern-3", "title": "Стажировки VK (IT, дизайн, медиа и менеджмент)", "titleEn": "VK Paid Youth & Student Internships", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Веб-разработка", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Оплачиваемая стажировка", "costEn": "Paid internship", "organizer": "VK Образование", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Оплачиваемые стажировки в продуктах VK (ВКонтакте, VK Музыка, Облако, VK Tech) для разработчиков, аналитиков, UX/UI-дизайнеров, продактов и маркетологов.", "summaryEn": "Paid internships across VK products for engineers, analysts, UX/UI designers, and marketers.", "whyRu": "Высоконагруженные проекты на миллионы пользователей и дружное стажёрское комьюнити.", "whyEn": "Work on high-load consumer products used by millions.", "thinkRu": "Набор идёт волнами и круглый год — удобно подать заявку сразу на несколько вакансий.", "thinkEn": "Rolling and seasonal openings — apply to matching roles directly.", "prizeRu": "Зарплата, строчка в резюме и переход в штат VK", "prizeEn": "Competitive pay and full-time job opportunity", "url": "https://internship.vk.company/"},
    {"id": "act-intern-4", "title": "Стажировки Ozon Camp (IT, аналитика, бизнес и логистика)", "titleEn": "Ozon Camp Paid Student Internships", "category": "Business", "type": "Стажировка", "eventType": "Стажировки", "subject": "Менеджмент", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Оплачиваемая стажировка", "costEn": "Paid internship", "organizer": "Ozon Tech", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Полноценная оплачиваемая стажировка на 6 месяцев в Ozon: разработка, Data Science, финтех, маркетинг, коммерция и управление проектами.", "summaryEn": "6-month paid internships at Ozon across Software, Data Science, FinTech, Marketing, and Management.", "whyRu": "Много бизнес- и нетехнических направлений помимо IT, есть гибрид и удалёнка.", "whyEn": "Strong mix of both tech and business/management tracks with remote flexibility.", "thinkRu": "Отбор состоит из резюме, тестового/кейса и интервью с руководителем.", "thinkEn": "Selection includes CV screen, test/case task, and hiring manager interview.", "prizeRu": "Зарплата, ДМС и переход на позицию Junior/Middle", "prizeEn": "Salary, benefits, and conversion to Junior/Middle roles", "url": "https://ozon.tech/camp/"},
    {"id": "act-intern-5", "title": "Google Summer of Code (GSoC) — международная онлайн-стажировка", "titleEn": "Google Summer of Code (GSoC — Paid Global Online)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Программирование", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Стипендия от $1 500 до $6 600", "costEn": "Stipend $1,500–$6,600", "organizer": "Google Open Source", "deadline": "2027-04-02", "deadline_type": "projected", "deadline_label": "~2 апр (ожидается)", "deadlineStatus": "projected", "summaryRu": "Легендарная глобальная оплачиваемая онлайн-стажировка от Google: 12 недель работы над реальными open-source проектами (Python, CERN, NASA, Mozilla, Linux и др.) с менторами.", "summaryEn": "Renowned paid global remote mentorship by Google contributing code to open-source organizations like Python, CERN, and Mozilla.", "whyRu": "Один из самых престижных пунктов в IT-резюме в мире и отличная стипендия удалённо.", "whyEn": "World-recognized tech credential with generous remote stipends.", "thinkRu": "Открыто с 18 лет; начинай общаться с open-source организациями ещё в феврале–марте.", "thinkEn": "Open to ages 18+; start engaging with mentor orgs in February–March.", "prizeRu": "Стипендия Google ($1 500–$6 600), сертификат и глобальный нетворкинг", "prizeEn": "Google stipend ($1,500–$6,600), certificate, and open-source portfolio", "url": "https://summerofcode.withgoogle.com/"},
    {"id": "act-intern-6", "title": "Международная удалённая стажировка Outreachy (Open Source & Science)", "titleEn": "Outreachy Paid Remote Internships (Global Online)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Биоинформатика", "level": "Международный", "format": "Онлайн", "country": "США", "city": "", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Стипендия $7 000 (онлайн)", "costEn": "$7,000 paid stipend (remote)", "organizer": "Software Freedom Conservancy (Outreachy)", "deadline": None, "deadline_type": "rolling", "deadline_label": "2 набора в год (Фев / Авг)", "deadlineStatus": "rolling", "summaryRu": "Оплачиваемые 3-месячные полностью удалённые международные стажировки по программированию, Data Science, биоинформатике, UX-дизайну и научной документации.", "summaryEn": "Paid 3-month 100% remote global internships in coding, data science, bioinformatics, UX design, and research.", "whyRu": "Стипендия $7 000, полная удалёнка из любой точки мира и сильные международные менторы.", "whyEn": "$7,000 total stipend, fully remote worldwide, and supportive open-science mentorship.", "thinkRu": "Требуется 30 часов в неделю на 13 недель и базовое знание английского.", "thinkEn": "Requires 30 hrs/week for 13 weeks and working English.", "prizeRu": "Стипендия $7 000 и международный опыт работы", "prizeEn": "$7,000 stipend and international work experience", "url": "https://www.outreachy.org/"},
    {"id": "act-intern-7", "title": "Студенческие стажировки в CERN (Summer & Technical Student Programmes)", "titleEn": "CERN Summer & Technical Student Programmes (Europe)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Физика", "level": "Международный", "format": "Офлайн", "country": "Европа", "city": "Женева", "minAge": 19, "maxAge": 25, "age": "19–25", "paid": False, "costRu": "Полностью оплачиваемая стажировка", "costEn": "Fully funded stipend + travel", "organizer": "CERN (Европейская организация по ядерным исследованиям)", "deadline": "2027-01-26", "deadline_type": "projected", "deadline_label": "~26 янв (ожидается)", "deadlineStatus": "projected", "summaryRu": "Международные оплачиваемые научные и инженерные стажировки в ЦЕРН (Швейцария) для студентов бакалавриата и магистратуры по физике, IT, математике и инженерии.", "summaryEn": "Fully funded scientific and engineering internships at CERN in Geneva for physics, CS, math, and engineering undergrads.", "whyRu": "Работа на Большом адронном коллайдере, лекции нобелевских лауреатов и полное покрытие расходов.", "whyEn": "Hands-on research at the LHC with travel, housing allowance, and generous Swiss stipend.", "thinkRu": "Нужно окончить минимум 2–3 курса университета к моменту старта; проверь текущие правила гражданства на сайте CERN.", "thinkEn": "Requires completing 2–3 years of university study; verify country eligibility on careers.cern.", "prizeRu": "Стипендия ~90 CHF/день, оплата перелёта и опыт в главном физцентре мира", "prizeEn": "Daily Swiss stipend, travel allowance, and world-class research experience", "url": "https://careers.cern/students"},
    {"id": "act-intern-8", "title": "Бесплатные IT-тренинги и стажировки в Беларуси (EPAM / IT-лаборатории)", "titleEn": "Belarus IT Training & Junior Internships (EPAM / Campus)", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Программирование", "level": "Национальный", "format": "Онлайн", "country": "Беларусь", "city": "", "minAge": 17, "maxAge": 25, "age": "17–25", "paid": False, "costRu": "Бесплатно / оплачиваемая лаборатория", "costEn": "Free / paid lab track", "organizer": "IT Training Campus (Беларусь / Глобально)", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Онлайн-лаборатории и стажировки для старшеклассников и студентов по Java, .NET, JavaScript, Python, QA, Data Engineering и Cloud.", "summaryEn": "Year-round online tech labs and junior internships in Java, Python, JS, QA, Data Engineering, and Cloud.", "whyRu": "Понятный вход в коммерческую разработку без опыта работы и сильная менторская база.", "whyEn": "Structured entry into commercial software engineering with dedicated mentors.", "thinkRu": "Нужен английский уровня A2–B1+ и прохождение входного онлайн-теста.", "thinkEn": "Requires A2–B1+ English and an online placement test.", "prizeRu": "Сертификат, командный проект и оффер на Junior-позицию", "prizeEn": "Certificate, production team project, and junior job path", "url": "https://campus.epam.com/"},
    {"id": "act-intern-9", "title": "Стажировки Avito Tech (разработка, ML, аналитика и продукт)", "titleEn": "Avito Tech Paid Internships", "category": "STEM", "type": "Стажировка", "eventType": "Стажировки", "subject": "Машинное обучение", "level": "Национальный", "format": "Онлайн", "country": "Россия", "city": "", "minAge": 18, "maxAge": 25, "age": "18–25", "paid": False, "costRu": "Оплачиваемая стажировка", "costEn": "Paid internship", "organizer": "Avito Tech", "deadline": None, "deadline_type": "rolling", "deadline_label": "Круглогодично", "deadlineStatus": "rolling", "summaryRu": "Оплачиваемые стажировки в Avito Tech для студентов и выпускников по Backend, Frontend, Data Science, аналитике и продакт-менеджменту.", "summaryEn": "Paid tech and product internships at Avito Tech for students and recent graduates.", "whyRu": "Собственная программа адаптации, бадди-ментор и реальный вклад в крупные сервисы.", "whyEn": "Structured onboarding, personal buddy mentor, and high-scale product work.", "thinkRu": "Доступна удалёнка и гибкий график от 30 часов в неделю.", "thinkEn": "Remote and hybrid formats starting from 30 hours per week.", "prizeRu": "Зарплата, техника для работы и переход в штат", "prizeEn": "Competitive salary, work hardware, and full-time conversion", "url": "https://start.avito.ru/"},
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
    (re.compile(r"скалолаз|боулдеринг|climb|boulder", re.I), ["indoor rock climbing wall bouldering", "rock climber climbing wall", "bouldering gym holds"]),
    (re.compile(r"волейбол|volley", re.I), ["volleyball court net match", "indoor volleyball game players", "beach volleyball ball net"]),
    (re.compile(r"футбол|football|soccer", re.I), ["soccer ball stadium grass field", "youth football match pitch", "football stadium goals"]),
    (re.compile(r"баскет|стритбол|basket", re.I), ["basketball hoop indoor court", "basketball ball hardwood floor", "streetball 3x3 basketball court"]),
    (re.compile(r"плаван|заплыв|swim", re.I), ["swimming pool lanes competition", "swimmer racing pool water", "open water swimming lake"]),
    (re.compile(r"теннис|tennis", re.I), ["tennis court racket ball", "clay tennis court net", "junior tennis match court"]),
    (re.compile(r"вело|cycling|fondo", re.I), ["road cycling peloton race", "bicycle racing road mountain", "mountain biking forest trail"]),
    (re.compile(r"лыж|ski", re.I), ["cross country skiing snow trail", "winter ski marathon track", "skiing snowy pine forest"]),
    (re.compile(r"ориентиров|туризм|путешеств|orienteer|hiking|tour|travel", re.I), ["hiking compass topographic map forest", "mountain backpacker scenic trail", "camping tent mountain valley"]),
    (re.compile(r"йог|yoga", re.I), ["outdoor yoga class park mats", "yoga stretching studio sunlight", "athletic yoga balance pose"]),
    (re.compile(r"настольн|граникон|board\s*game|tabletop", re.I), ["board game wooden pieces table", "strategy tabletop game dice cards", "friends playing board games"]),
    (re.compile(r"сделай сам|мейкер|фаблаб|diy|maker", re.I), ["diy electronics workbench soldering", "3d printer maker workshop", "handcrafted diy tools wood craft"]),
    (re.compile(r"стажировк|intern|yaintern|gsoc|outreachy|camp", re.I), ["modern tech office laptop workspace", "young software engineers office team", "coworking desk coffee laptop"]),
    (re.compile(r"спорт|бег|атлетик|марафон|sport|run|marathon|athlet", re.I), ["athletic running track stadium", "marathon runners city race", "track and field hurdles stadium"]),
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

    is_cis = any(k in region_ru for k in ("Россия", "Беларусь", "Казахстан", "Украина"))
    if kind_ru == "Стажировка":
        if is_cis:
            country_kw = "Беларусь" if "Беларусь" in region_ru else ("Казахстан" if "Казахстан" in region_ru else ("Украина" if "Украина" in region_ru else "Россия"))
            q = f"стажировка для студентов {subj_ru} {country_kw} {yr2} оплачиваемая онлайн заявка"
        else:
            q = f"international remote online student internship {subj_en} {region_en} {yr2} apply"
    elif category == "Sports" or kind_ru == "Спорт":
        if is_cis:
            country_kw = "Беларусь" if "Беларусь" in region_ru else ("Казахстан" if "Казахстан" in region_ru else ("Украина" if "Украина" in region_ru else "Россия"))
            q = f"соревнования турнир первенство кубок {subj_ru} юноши молодёжь {country_kw} {yr2} регистрация"
        else:
            q = f"international youth junior {subj_en} championship cup open tournament {yr2} registration"
    elif category == "Hobbies":
        if is_cis:
            country_kw = "Беларусь" if "Беларусь" in region_ru else ("Казахстан" if "Казахстан" in region_ru else ("Украина" if "Украина" in region_ru else "Россия"))
            q = f"фестиваль конкурс турнир {subj_ru} молодёжь {country_kw} {yr2} регистрация"
        else:
            q = f"international youth {subj_en} contest festival challenge {yr2} submission"
    elif is_cis:
        country_kw = "Беларусь" if "Беларусь" in region_ru else ("Казахстан" if "Казахстан" in region_ru else ("Украина" if "Украина" in region_ru else "Россия"))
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
        if not raw_country:
            if "Беларусь" in region_ru:
                raw_country = "Беларусь"
            elif "Казахстан" in region_ru:
                raw_country = "Казахстан"
            elif "Украина" in region_ru:
                raw_country = "Украина"
            elif "Россия" in region_ru and level != "Международный":
                raw_country = "Россия"
            elif "Китай" in region_ru:
                raw_country = "Китай"
            elif "США" in region_ru:
                raw_country = "США"
            elif "Германия" in region_ru or "Франция" in region_ru or "Европа" in region_ru:
                raw_country = "Европа"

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

    log(f"=== NexUp v11 (100% FREE / Belarus + Online Abroad + Internships + Rolling Research + Sports) started ({TODAY_ISO}) ===")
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
        # Count active cards per subject so zero/low-coverage subjects (Sports, Hobbies, etc.) go FIRST!
        subj_counts: Dict[str, int] = {}
        for _r in existing_by_id.values():
            if is_active_dated(_r):
                _s = str(_r.get("subject") or "").strip()
                if _s:
                    subj_counts[_s] = subj_counts.get(_s, 0) + 1
        prioritized_subjects = sorted(SUBJECTS_66, key=lambda tup: subj_counts.get(tup[0], 0))
        combos = len(prioritized_subjects) * len(DISCOVERY_REGIONS)
        attempts = 0
        max_calls = max(40, (to_discover // 10) + 25)

        while len(discovered_all) < to_discover and attempts < max_calls:
            if time_budget_exceeded(reserve_minutes=6.0) or _ALL_LLM_EXHAUSTED:
                log("Time budget / credit limit reached during Step 2 — moving to Step 3 cleanly.")
                break

            # Fill lowest-count subjects first before cycling cursor
            if attempts < len(prioritized_subjects) and subj_counts.get(prioritized_subjects[attempts][0], 0) < 8:
                subj_ru, subj_en, cat = prioritized_subjects[attempts]
                r_idx = (cursor + attempts) % len(DISCOVERY_REGIONS)
            else:
                idx = (cursor + attempts) % combos
                r_idx = idx % len(DISCOVERY_REGIONS)
                s_idx = (idx // len(DISCOVERY_REGIONS)) % len(prioritized_subjects)
                subj_ru, subj_en, cat = prioritized_subjects[s_idx]
            reg_ru, reg_en, lvl = DISCOVERY_REGIONS[r_idx]
            # Pick natural event type for Sports / Hobbies vs Academic
            if cat == "Sports":
                kind_ru, ev_type = ("Спорт", "Спортивные соревнования")
            elif cat == "Hobbies":
                kind_ru, ev_type = ("Конкурс", "Конкурсы и проекты") if (attempts % 2 == 0) else ("Программа", "Образовательные программы")
            else:
                non_sport_types = [dt for dt in DISCOVERY_TYPES if dt[0] != "Спорт"]
                kind_ru, ev_type = non_sport_types[(cursor + attempts) % len(non_sport_types)]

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
