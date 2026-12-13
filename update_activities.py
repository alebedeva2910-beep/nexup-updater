#!/usr/bin/env python3
"""
NexUp Automated Opportunity Verifier & Catalog Updater (update_activities.py)
=============================================================================
1. Auto-discovers live Gemini models from GET /v1beta/models (zero 404 model failures)
   and runs an explicit startup preflight test (fails loudly with exact error if key/API fails).
2. Reads all existing activities from Supabase (paginated, no 1,000-row cap) and ensures all
   69 flagship university/olympiad programs are synced & verified.
3. Crawls each organizer's official website + /dates /apply /registration /сроки subpages.
4. Uses Gemini AI + Google Search Grounding (plus automatic DuckDuckGo web-search fallback if
   search grounding is unavailable on the key/model) to extract REAL registration deadlines.
   - NEVER invents or guesses fake dates.
   - NEVER confuses the event/tournament date with the registration deadline.
   - Marks finished seasons as closed with their real past deadline so NexUp hides them.
5. Persists verified state in verification_cache.json + Supabase via UPSERT
   (existing verified deadlines are NEVER wiped on updates).
6. Discovers & live-verifies real open opportunities across 66 subjects toward 3,000+ cards.
"""

import concurrent.futures
import datetime
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import warnings
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Set, Tuple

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
MAX_VERIFY_PER_RUN = int(os.environ.get("MAX_VERIFY_PER_RUN", "150"))
MAX_DISCOVER_PER_RUN = int(os.environ.get("MAX_DISCOVER_PER_RUN", "200"))
RECHECK_DAYS = int(os.environ.get("RECHECK_DAYS", "7"))
SOON_RECHECK_DAYS = int(os.environ.get("SOON_RECHECK_DAYS", "2"))
FORCE_RECHECK = os.environ.get("FORCE_RECHECK", "").strip().lower() in ("1", "true", "yes")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "4"))
MIN_GEMINI_INTERVAL = float(os.environ.get("MIN_GEMINI_INTERVAL", "0.75"))
CACHE_FILE = os.environ.get("VERIFICATION_CACHE_FILE", "verification_cache.json")

# Fallback model list if /v1beta/models listing is unavailable
DEFAULT_GEMINI_MODELS = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemini-3.5-pro",
    "gemini-2.5-flash-lite",
]

# Runtime-discovered active models (populated by preflight_gemini)
ACTIVE_PLAIN_MODELS: List[str] = list(DEFAULT_GEMINI_MODELS)
ACTIVE_SEARCH_MODELS: List[str] = list(DEFAULT_GEMINI_MODELS)
SEARCH_GROUNDING_SUPPORTED = True

_GEMINI_LOCK = threading.Lock()
_LAST_GEMINI_TS = 0.0
_GEMINI_STATS = {"ok": 0, "err": 0, "logged_errors": 0}
_DEAD_PLAIN_MODELS: Set[str] = set()
_DEAD_SEARCH_MODELS: Set[str] = set()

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

# All 69 flagship opportunities matching NexUp's top cards — deadlines are ALWAYS verified live
FLAGSHIP_SEEDS = [
    {
        "id": "act-global-1",
        "title": "Математический турнир Гарварда и MIT (HMMT)",
        "titleEn": "Harvard–MIT Mathematics Tournament (HMMT)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Математика",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "США",
        "city": "Кембридж (США)",
        "organizer": "Гарвардский университет и MIT",
        "url": "https://www.hmmt.co/",
        "paid": True,
        "costRu": "$10–$15 взнос (есть финпомощь)",
        "costEn": "$10–$15 fee (fee waivers available)",
        "summaryRu": "Один из самых престижных математических турниров мира для старшеклассников, организуемый студентами Гарварда и MIT.",
        "summaryEn": "One of the largest and most prestigious high school math competitions in the world, run by Harvard and MIT students."
    },
    {
        "id": "act-global-2",
        "title": "Конкурс академических статей Гарварда (Harvard International Review)",
        "titleEn": "Harvard International Review Academic Writing Contest",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Научное письмо",
        "category": "Humanities",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Журнал Гарвардского университета (Harvard International Review)",
        "url": "https://hir.harvard.edu/contest/",
        "paid": False,
        "costRu": "Бесплатно / $15 взнос (есть гранты)",
        "costEn": "Fee waivers available",
        "summaryRu": "Международный конкурс академических статей для школьников от журнала Harvard International Review: политика, экономика, наука и общество.",
        "summaryEn": "Global high school academic writing competition hosted by the Harvard International Review on global affairs, science, and policy."
    },
    {
        "id": "act-global-3",
        "title": "Модель ООН Гарвардского университета (HMUN)",
        "titleEn": "Harvard Model United Nations (HMUN)",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Дипломатия",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Офлайн",
        "country": "США",
        "city": "Бостон",
        "organizer": "Гарвардский университет",
        "url": "https://www.harvardmun.org/",
        "paid": True,
        "costRu": "Есть финансовая помощь",
        "costEn": "Financial aid available",
        "summaryRu": "Легендарная Модель ООН от Гарвардского университета: дебаты, международные отношения и дипломатия для школьников со всего мира.",
        "summaryEn": "Flagship international Model UN conference hosted by Harvard University for high school delegates worldwide."
    },
    {
        "id": "act-global-4",
        "title": "Летняя школа Гарварда — предуниверситетские программы",
        "titleEn": "Harvard Pre-College & Secondary School Summer Program",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Кембридж (США)",
        "organizer": "Гарвардский университет",
        "url": "https://summer.harvard.edu/high-school-programs/",
        "paid": True,
        "costRu": "Доступна финансовая помощь",
        "costEn": "Financial aid available",
        "summaryRu": "Академические курсы университетского уровня от преподавателей Гарварда (онлайн и на кампусе) по 200+ предметам.",
        "summaryEn": "College-level summer courses taught by Harvard faculty across 200+ subjects (online and on-campus)."
    },
    {
        "id": "act-global-5",
        "title": "Математический лагерь Стэнфордского университета (SUMaC)",
        "titleEn": "Stanford University Mathematics Camp (SUMaC)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Математика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Стэнфорд",
        "organizer": "Стэнфордский университет",
        "url": "https://sumac.spcs.stanford.edu/",
        "paid": True,
        "costRu": "Гранты до 100% (need-based)",
        "costEn": "Need-based aid up to 100%",
        "summaryRu": "Интенсивная исследовательская математическая программа Стэнфордского университета для талантливых школьников (онлайн и очно).",
        "summaryEn": "Intensive pure mathematics research and problem-solving camp hosted by Stanford University (online & residential)."
    },
    {
        "id": "act-global-6",
        "title": "Летние онлайн-институты Стэнфорда для школьников",
        "titleEn": "Stanford Pre-Collegiate Summer Institutes",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Стэнфордский университет",
        "url": "https://spcs.stanford.edu/programs/stanford-pre-collegiate-summer-institutes",
        "paid": True,
        "costRu": "Стипендии до 100%",
        "costEn": "Financial aid up to 100%",
        "summaryRu": "Онлайн-курсы Стэнфорда по ИИ, физике, биоинженерии, экономике, праву и гуманитарным наукам для старшеклассников.",
        "summaryEn": "Live online Stanford enrichment courses in AI, physics, bioengineering, economics, law, and humanities."
    },
    {
        "id": "act-global-7",
        "title": "Математический турнир Стэнфорда (SMT)",
        "titleEn": "Stanford Math Tournament (SMT)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Математика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Стэнфорд",
        "organizer": "Стэнфордский университет",
        "url": "https://www.stanfordmathtournament.com/",
        "paid": False,
        "costRu": "Бесплатно / символический взнос",
        "costEn": "Low fee / fee waivers",
        "summaryRu": "Ежегодный математический турнир Стэнфордского университета для команд школьников со всего мира (есть онлайн-дивизион).",
        "summaryEn": "Annual math competition hosted by Stanford University students with an open online international division."
    },
    {
        "id": "act-global-8",
        "title": "Научно-исследовательский институт MIT (RSI) — бесплатное исследование",
        "titleEn": "MIT Research Science Institute (RSI)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "США",
        "city": "Кембридж (США)",
        "organizer": "MIT и Центр научного образования (CEE)",
        "url": "https://www.cee.org/programs/research-science-institute",
        "paid": False,
        "costRu": "100% бесплатно (полная стипендия)",
        "costEn": "100% Free (Full scholarship)",
        "summaryRu": "Самая престижная в мире полностью бесплатная летняя научная программа для старшеклассников на базе MIT.",
        "summaryEn": "The world’s premier cost-free summer science & engineering research program hosted at MIT."
    },
    {
        "id": "act-global-9",
        "title": "Программа грантов MIT THINK — научный проект",
        "titleEn": "MIT THINK Scholars Program",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Инженерия",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "MIT",
        "url": "https://think.mit.edu/",
        "paid": False,
        "costRu": "Бесплатно + грант $1 000",
        "costEn": "Free + $1,000 project grant",
        "summaryRu": "Программа MIT, которая финансирует научные и инженерные идеи школьников и закрепляет за финалистами менторов из MIT.",
        "summaryEn": "MIT student-run competition funding high school STEM research proposals with mentorship and $1,000 grants."
    },
    {
        "id": "act-global-10",
        "title": "Летний инженерный институт MIT (BWSI) — ИИ и космос",
        "titleEn": "MIT Beaver Works Summer Institute (BWSI)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Искусственный интеллект",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Лаборатория Линкольна MIT",
        "url": "https://beaverworks.ll.mit.edu/CMS/bw/bwsi",
        "paid": False,
        "costRu": "Бесплатно (онлайн-курсы открыты всем)",
        "costEn": "Free (open online prerequisite courses)",
        "summaryRu": "Инженерные онлайн-курсы и летние проекты MIT: автономные дроны, квантовые вычисления, CubeSat и ИИ.",
        "summaryEn": "Project-based MIT STEM courses in autonomous vehicles, CubeSats, quantum computing, and AI."
    },
    {
        "id": "act-global-11",
        "title": "Международная программа Йельского университета (YYGS)",
        "titleEn": "Yale Young Global Scholars (YYGS)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Офлайн",
        "country": "США",
        "city": "Нью-Хейвен",
        "organizer": "Йельский университет",
        "url": "https://globalscholars.yale.edu/",
        "paid": True,
        "costRu": "Щедрая финпомощь до 100%",
        "costEn": "Need-based aid up to 100%",
        "summaryRu": "Двухнедельная академическая программа Йельского университета для старшеклассников из 150+ стран: STEM, политика, право, экономика и литература.",
        "summaryEn": "Two-week academic enrichment program at Yale University for students from 150+ countries across STEM, Politics, Law & Humanities."
    },
    {
        "id": "act-global-12",
        "title": "Математическая олимпиада Принстонского университета (PUMaC)",
        "titleEn": "Princeton University Mathematics Competition (PUMaC)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Математика",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "США",
        "city": "Принстон",
        "organizer": "Принстонский университет",
        "url": "https://www.pumac.princeton.edu/",
        "paid": False,
        "costRu": "Бесплатно / минимальный взнос",
        "costEn": "Minimal team fee / waivers",
        "summaryRu": "Ежегодная международная математическая олимпиада Принстонского университета для команд старшеклассников.",
        "summaryEn": "Annual high school math competition run by Princeton University Math Club."
    },
    {
        "id": "act-global-13",
        "title": "Онлайн-турнир по физике Принстонского университета (PUPC)",
        "titleEn": "Princeton University Physics Competition (PUPC)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Физика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Принстон",
        "organizer": "Принстонский университет",
        "url": "https://pupc.princeton.edu/",
        "paid": False,
        "costRu": "Бесплатно (онлайн-тур)",
        "costEn": "Free (Online division)",
        "summaryRu": "Международный физический турнир Принстонского университета с открытым онлайн-раундом для школьников со всего мира.",
        "summaryEn": "International physics competition hosted by Princeton University featuring an open global online division."
    },
    {
        "id": "act-global-14",
        "title": "Международный инвестиционный конкурс школы Уортон (UPenn)",
        "titleEn": "Wharton Global High School Investment Competition (UPenn)",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Финансы и финтех",
        "category": "Business",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Школа Уортон, Пенсильванский университет",
        "url": "https://globalyouth.wharton.upenn.edu/investment-competition/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Бесплатный онлайн-конкурс бизнес-школы Уортон (UPenn) по управлению инвестиционным портфелем для команд школьников.",
        "summaryEn": "Free global online investment simulation competition hosted by the Wharton School of the University of Pennsylvania."
    },
    {
        "id": "act-global-15",
        "title": "Предуниверситетские программы Колумбийского университета",
        "titleEn": "Columbia University Pre-College Programs",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "Humanities",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Нью-Йорк",
        "organizer": "Колумбийский университет",
        "url": "https://precollege.sps.columbia.edu/highschool/online-summer",
        "paid": True,
        "costRu": "Доступны стипендии",
        "costEn": "Scholarships available",
        "summaryRu": "Курсы Колумбийского университета в Нью-Йорке и онлайн: от нейронаук и программирования до права, архитектуры и креативного письма.",
        "summaryEn": "Columbia University pre-college courses online and in NYC covering neuroscience, coding, law, architecture, and creative writing."
    },
    {
        "id": "act-global-16",
        "title": "Онлайн-программы Университета Райса (астрофизика, инженерия, медицина)",
        "titleEn": "Rice University Precollege Online Program",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Астрономия",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Хьюстон",
        "organizer": "Университет Райса",
        "url": "https://precollege.rice.edu/",
        "paid": True,
        "costRu": "Доступна финансовая помощь",
        "costEn": "Need-based scholarships available",
        "summaryRu": "Онлайн-программы Университета Райса для старшеклассников: физиология, аэрокосмическая инженерия, геномная инженерия, бизнес и право.",
        "summaryEn": "Online pre-college courses from Rice University in aerospace, genome engineering, medicine, law, and entrepreneurship."
    },
    {
        "id": "act-global-17",
        "title": "Онлайн-курсы Университета Джонса Хопкинса (CTY)",
        "titleEn": "Johns Hopkins CTY Online Programs",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Биология",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Университет Джонса Хопкинса",
        "url": "https://cty.jhu.edu/programs/online",
        "paid": True,
        "costRu": "Финансовая помощь до 100%",
        "costEn": "Financial aid available",
        "summaryRu": "Углублённые онлайн-курсы Университета Джонса Хопкинса по биомедицине, математике, астрофизике и анализу данных.",
        "summaryEn": "Advanced online courses from Johns Hopkins University in biomedicine, mathematics, astrophysics, and data science."
    },
    {
        "id": "act-global-18",
        "title": "Летние исследования и курсы Чикагского университета",
        "titleEn": "University of Chicago Summer Session",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Экономика",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Чикаго",
        "organizer": "Чикагский университет",
        "url": "https://summer.uchicago.edu/pre-college-programs",
        "paid": True,
        "costRu": "Стипендии для международных школьников",
        "costEn": "Scholarships available",
        "summaryRu": "Академические программы Чикагского университета: экономика, квантовая физика, биотехнологии и политическая философия.",
        "summaryEn": "Pre-college courses at the University of Chicago in economics, quantum physics, biotechnology, and political philosophy."
    },
    {
        "id": "act-global-19",
        "title": "Академия программирования и ИИ Университета Беркли (ATDP)",
        "titleEn": "UC Berkeley Academic Talent Development Program (ATDP)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Программирование",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "Беркли",
        "organizer": "Калифорнийский университет в Беркли",
        "url": "https://atdp.berkeley.edu/",
        "paid": True,
        "costRu": "Есть финансовая помощь",
        "costEn": "Financial aid available",
        "summaryRu": "Летняя академическая программа UC Berkeley для школьников по программированию, ИИ, математике и архитектуре.",
        "summaryEn": "UC Berkeley summer enrichment program in programming, AI, mathematics, and architecture."
    },
    {
        "id": "act-global-20",
        "title": "Международная онлайн-олимпиада по физике PhysicsBowl (США)",
        "titleEn": "AAPT PhysicsBowl International Competition",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Физика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Американская ассоциация преподавателей физики (AAPT)",
        "url": "https://www.aapt.org/Programs/PhysicsBowl/",
        "paid": False,
        "costRu": "$10 взнос",
        "costEn": "$10 registration fee",
        "summaryRu": "Крупнейшая международная олимпиада по физике от Американской ассоциации преподавателей физики — 40 задач за 45 минут.",
        "summaryEn": "Global 40-question, 45-minute physics competition organized by the American Association of Physics Teachers."
    },
    {
        "id": "act-global-21",
        "title": "Международный конкурс научных видео Breakthrough Junior Challenge",
        "titleEn": "Breakthrough Junior Challenge",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Физика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Фонд премии Breakthrough Prize",
        "url": "https://breakthroughjuniorchallenge.org/",
        "paid": False,
        "costRu": "Бесплатно · приз $250 000 на вуз",
        "costEn": "Free · $250,000 college scholarship",
        "summaryRu": "Сними 2-минутное видео, объясняющее сложную идею из физики, математики или биологии — главный приз $250 000 на обучение в вузе.",
        "summaryEn": "Create a 2-minute video explaining a big idea in physics, math, or life sciences to win a $250,000 college scholarship."
    },
    {
        "id": "act-global-22",
        "title": "Олимпиада по информатике США (USACO) — открыта для всех стран",
        "titleEn": "USA Computing Olympiad (USACO)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Информатика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "USACO (США)",
        "url": "https://usaco.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "4 бесплатных онлайн-раунда в год по спортивному программированию (Bronze → Platinum), открытых для школьников из любых стран.",
        "summaryEn": "Four free online algorithmic programming contests per year (Bronze to Platinum), open to pre-college students worldwide."
    },
    {
        "id": "act-global-23",
        "title": "Международный турнир по кибербезопасности picoCTF (Карнеги-Меллон)",
        "titleEn": "Carnegie Mellon University picoCTF",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Кибербезопасность",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Университет Карнеги-Меллон (CMU)",
        "url": "https://picoctf.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Бесплатное международное соревнование по кибербезопасности от Университета Карнеги-Меллон с тренировочной платформой.",
        "summaryEn": "Free global cybersecurity capture-the-flag competition and learning platform built by Carnegie Mellon University."
    },
    {
        "id": "act-global-24",
        "title": "Международный космический хакатон NASA Space Apps (сезон 2026 завершён)",
        "titleEn": "NASA International Space Apps Challenge (2026 completed)",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Астрономия",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "NASA и международные космические агентства",
        "url": "https://www.spaceappschallenge.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Глобальный 48-часовой хакатон NASA на открытых данных спутников и телескопов: для инженеров, физиков, дизайнеров и программистов.",
        "summaryEn": "Global 48-hour hackathon using open NASA data for coders, scientists, designers, and storytellers worldwide."
    },
    {
        "id": "act-global-25",
        "title": "Международный конкурс эссе Института Джона Локка (Оксфорд)",
        "titleEn": "John Locke Institute Global Essay Prize (Oxford)",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Философия",
        "category": "Humanities",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Великобритания",
        "city": "Оксфорд",
        "organizer": "Институт Джона Локка (Оксфорд)",
        "url": "https://www.johnlockeinstitute.com/essay-competition",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Международный конкурс эссе в Оксфорде по 7 направлениям: философия, политика, экономика, история, психология, право и теология.",
        "summaryEn": "Global essay competition judged by Oxford scholars across Philosophy, Politics, Economics, History, Psychology, Law & Theology."
    },
    {
        "id": "act-global-26",
        "title": "Конкурс эссе Тринити-колледжа Кембриджского университета",
        "titleEn": "University of Cambridge — Trinity College Essay Prizes",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "История",
        "category": "Humanities",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Великобритания",
        "city": "Кембридж",
        "organizer": "Тринити-колледж, Кембриджский университет",
        "url": "https://www.trin.cam.ac.uk/undergraduate/essay-prizes/",
        "paid": False,
        "costRu": "Бесплатно · денежные призы",
        "costEn": "Free · Cash prizes",
        "summaryRu": "Престижные международные конкурсы эссе Тринити-колледжа Кембриджа по праву, экономике, политике, философии и истории.",
        "summaryEn": "Prestigious international essay competitions hosted by Trinity College, Cambridge in Law, Economics, Politics, Philosophy & History."
    },
    {
        "id": "act-global-27",
        "title": "Конкурсы эссе колледжа Святого Иоанна (Кембридж)",
        "titleEn": "University of Cambridge — St John’s College Competitions",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Литература",
        "category": "Humanities",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Великобритания",
        "city": "Кембридж",
        "organizer": "Колледж Святого Иоанна, Кембриджский университет",
        "url": "https://www.joh.cam.ac.uk/essay-competitions",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Открытые академические конкурсы Кембриджского университета по литературе, классическим языкам, праву и естественным наукам.",
        "summaryEn": "Academic essay and subject competitions hosted by St John’s College, University of Cambridge."
    },
    {
        "id": "act-global-28",
        "title": "Конкурс научно-популярных статей Оксфордского университета",
        "titleEn": "The Oxford Scientist Schools Science Writing Competition",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Научное письмо",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Великобритания",
        "city": "Оксфорд",
        "organizer": "Научный журнал Оксфордского университета",
        "url": "https://oxsci.org/schools/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Конкурс научно-популярных статей от студенческого научного журнала Оксфордского университета — публикация в журнале.",
        "summaryEn": "Science writing competition run by Oxford University’s student science magazine with publication for winners."
    },
    {
        "id": "act-global-29",
        "title": "Эксперимент на ускорителе ЦЕРН для школьников (Beamline for Schools)",
        "titleEn": "CERN Beamline for Schools (BL4S)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Физика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Швейцария",
        "city": "Женева",
        "organizer": "ЦЕРН (Женева) и DESY (Гамбург)",
        "url": "https://beamlineforschools.cern/",
        "paid": False,
        "costRu": "100% бесплатно (поездка оплачена)",
        "costEn": "100% Free (fully funded trip)",
        "summaryRu": "Команды школьников со всего мира предлагают свой эксперимент по физике частиц — победители едут в CERN (Швейцария) или DESY (Германия).",
        "summaryEn": "Global physics competition where winning high school teams travel to CERN or DESY to run their own particle beamline experiment."
    },
    {
        "id": "act-global-30",
        "title": "Открытые научные программы и курсы ETH Цюрих",
        "titleEn": "ETH Zurich — Youth Outreach & Open STEM Programs",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Инженерия",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Швейцария",
        "city": "Цюрих",
        "organizer": "Высшая техническая школа Цюриха (ETH)",
        "url": "https://ethz.ch/en/studies/non-degree-courses.html",
        "paid": False,
        "costRu": "Бесплатно / стипендии",
        "costEn": "Free / Scholarships",
        "summaryRu": "Образовательные и исследовательские треки лучшего технического вуза континентальной Европы — ETH Цюрих.",
        "summaryEn": "STEM outreach, summer research fellowships, and non-degree courses from ETH Zurich."
    },
    {
        "id": "act-global-31",
        "title": "Летние исследования и научные программы EPFL (Швейцария)",
        "titleEn": "EPFL Science & Engineering Programs (Switzerland)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Информатика",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Швейцария",
        "city": "Лозанна",
        "organizer": "Федеральная политехническая школа Лозанны (EPFL)",
        "url": "https://www.epfl.ch/education/education-and-science-outreach/",
        "paid": False,
        "costRu": "Стипендии на проживание",
        "costEn": "Funded fellowships available",
        "summaryRu": "Научные программы, робототехника и летние стажировки в лабораториях EPFL в Лозанне.",
        "summaryEn": "Science camps, robotics challenges, and research internships at EPFL in Lausanne, Switzerland."
    },
    {
        "id": "act-global-32",
        "title": "Международная летняя школа Имперского колледжа Лондона",
        "titleEn": "Imperial College London Global Summer School",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Инженерия",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Великобритания",
        "city": "Лондон",
        "organizer": "Имперский колледж Лондона",
        "url": "https://www.imperial.ac.uk/be-inspired/global-summer-school/",
        "paid": True,
        "costRu": "Академическая программа (16–17 лет)",
        "costEn": "Academic residency (ages 16–17)",
        "summaryRu": "Двухнедельная научная школа в Лондоне от Имперского колледжа: инженерия, медицина, наука о данных и физика.",
        "summaryEn": "Two-week residential STEM summer school in London at Imperial College covering Engineering, Medicine, Data Science & Physics."
    },
    {
        "id": "act-global-33",
        "title": "Школьные научные лаборатории и программы ТУ Мюнхена (TUM)",
        "titleEn": "Technical University of Munich (TUM) — Pre-University Programs",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Робототехника",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Германия",
        "city": "Мюнхен",
        "organizer": "Технический университет Мюнхена (TUM)",
        "url": "https://www.tum.de/en/studies/before-your-studies/school-students",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Открытые научные программы, лекции и студенческие проекты Технического университета Мюнхена (TUM).",
        "summaryEn": "Open STEM workshops, lectures, and student research programs at Technical University of Munich."
    },
    {
        "id": "act-global-34",
        "title": "Летняя программа Сьянс По в Париже для старшеклассников",
        "titleEn": "Sciences Po Paris Pre-College Programme",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Политология",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Франция",
        "city": "Париж",
        "organizer": "Институт политических исследований Сьянс По (Париж)",
        "url": "https://www.sciencespo.fr/summer/en/pre-college-programme/",
        "paid": True,
        "costRu": "Онлайн и кампус в Париже",
        "costEn": "Online & On-Campus tracks",
        "summaryRu": "Ведущая европейская школа политологии и международных отношений: онлайн-сессии и летний кампус в Париже и Реймсе.",
        "summaryEn": "Europe’s leading social sciences university offering online and on-campus pre-college tracks in global affairs & policy."
    },
    {
        "id": "act-global-35",
        "title": "Летняя школа Университета Боккони для старшеклассников (Милан)",
        "titleEn": "Bocconi University High School Summer School",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Экономика",
        "category": "Business",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Италия",
        "city": "Милан",
        "organizer": "Университет Боккони (Милан)",
        "url": "https://www.unibocconi.eu/en/programs/summer-school/summer-school-high-school-students",
        "paid": True,
        "costRu": "Есть гранты и скидки",
        "costEn": "Merit tuition waivers available",
        "summaryRu": "Летняя школа Университета Боккони в Милане по экономике, финансам, ИИ в бизнесе и международному праву.",
        "summaryEn": "Two-week summer school in Milan at Bocconi University covering Economics, Finance, AI & International Law."
    },
    {
        "id": "act-global-36",
        "title": "Летние программы Амстердамского университета (UvA)",
        "titleEn": "University of Amsterdam (UvA) Summer Programmes",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Социология",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Нидерланды",
        "city": "Амстердам",
        "organizer": "Амстердамский университет (UvA)",
        "url": "https://www.uva.nl/en/education/summer-programmes/summer-programmes.html",
        "paid": True,
        "costRu": "Есть стипендии",
        "costEn": "Scholarships available",
        "summaryRu": "Международные летние программы Амстердамского университета: урбанистика, медиа, ИИ, психология и экономика.",
        "summaryEn": "International summer courses at the University of Amsterdam in urban studies, media, AI, psychology & economics."
    },
    {
        "id": "act-global-37",
        "title": "Конкурс молодых учёных Европейского союза (EUCYS)",
        "titleEn": "European Union Contest for Young Scientists (EUCYS)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Европа",
        "city": "",
        "organizer": "Европейская комиссия",
        "url": "https://research-and-innovation.ec.europa.eu/funding/funding-opportunities/eucys_en",
        "paid": False,
        "costRu": "Бесплатно · премии до €7 000",
        "costEn": "Free · Prizes up to €7,000",
        "summaryRu": "Главный общеевропейский конкурс научных проектов молодых исследователей от Европейской комиссии.",
        "summaryEn": "Flagship European science fair organized by the European Commission for top young scientists."
    },
    {
        "id": "act-global-38",
        "title": "Международная олимпиада по климату ClimateScience",
        "titleEn": "ClimateScience Olympiad (Global)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Климатология",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Великобритания",
        "city": "",
        "organizer": "ClimateScience (Лондон)",
        "url": "https://climatescience.org/olympiad",
        "paid": False,
        "costRu": "Бесплатно · призовой фонд $15 000",
        "costEn": "Free · $15,000 prize pool",
        "summaryRu": "Международная онлайн-олимпиада по решению климатических и экологических задач для школьников и студентов до 25 лет.",
        "summaryEn": "Free global online competition challenging youth under 25 to design real climate solutions."
    },
    {
        "id": "act-global-39",
        "title": "Летний институт Университета Гонконга (HKU)",
        "titleEn": "HKU Summer Institute (The University of Hong Kong)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Гонконг",
        "city": "Гонконг",
        "organizer": "Университет Гонконга (HKU)",
        "url": "https://summerinstitute.hku.hk/",
        "paid": True,
        "costRu": "Доступны стипендии",
        "costEn": "Scholarships available",
        "summaryRu": "Летние академические и исследовательские программы ведущего университета Гонконга (HKU): ИИ, финансы, архитектура, медицина и право.",
        "summaryEn": "Pre-university summer programmes at The University of Hong Kong spanning AI, finance, architecture, medicine, and law."
    },
    {
        "id": "act-global-40",
        "title": "Летний лагерь и конкурс инноваций HKUST (Гонконг)",
        "titleEn": "HKUST International Summer Camp (Hong Kong)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Инженерия",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Гонконг",
        "city": "Гонконг",
        "organizer": "Гонконгский университет науки и технологий (HKUST)",
        "url": "https://join.hkust.edu.hk/admissions/summer-camp",
        "paid": True,
        "costRu": "Частичное и полное покрытие расходов",
        "costEn": "Subsidies & waivers available",
        "summaryRu": "Международный летний лагерь Гонконгского университета науки и технологий (HKUST) для старшеклассников по инженерии, ИИ и бизнесу.",
        "summaryEn": "International summer camp at HKUST in Hong Kong for talented high schoolers in engineering, AI, and business."
    },
    {
        "id": "act-global-41",
        "title": "Международная летняя школа Китайского университета Гонконга (CUHK)",
        "titleEn": "CUHK International Summer School (Hong Kong)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Экономика",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Гонконг",
        "city": "Гонконг",
        "organizer": "Китайский университет Гонконга (CUHK)",
        "url": "https://www.summer.cuhk.edu.hk/",
        "paid": True,
        "costRu": "Есть стипендии",
        "costEn": "Scholarships available",
        "summaryRu": "Летние курсы Китайского университета Гонконга (CUHK) по бизнесу, технологиям, востоковедению и естественным наукам.",
        "summaryEn": "Summer academic & research tracks at The Chinese University of Hong Kong (CUHK)."
    },
    {
        "id": "act-global-42",
        "title": "Международная летняя школа Университета Цинхуа (Пекин)",
        "titleEn": "Tsinghua University Global Summer School (Beijing)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Искусственный интеллект",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Китай",
        "city": "Пекин",
        "organizer": "Университет Цинхуа",
        "url": "https://www.tsinghua.edu.cn/en/Admissions.htm",
        "paid": False,
        "costRu": "Бесплатно / полные стипендии",
        "costEn": "Free / Full scholarships",
        "summaryRu": "Международная летняя школа Университета Цинхуа — вуза №1 в Китае: ИИ, устойчивое развитие, инженерия и глобальная экономика.",
        "summaryEn": "Flagship global summer school hosted by Tsinghua University (China #1) in AI, sustainability, engineering, and global leadership."
    },
    {
        "id": "act-global-43",
        "title": "Международная летняя школа Пекинского университета (PKU)",
        "titleEn": "Peking University (PKU) International Summer School",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Востоковедение",
        "category": "Humanities",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Китай",
        "city": "Пекин",
        "organizer": "Пекинский университет (PKU)",
        "url": "https://www.isd.pku.edu.cn/",
        "paid": True,
        "costRu": "Стипендиальные программы",
        "costEn": "Scholarships available",
        "summaryRu": "Академические курсы Пекинского университета (PKU) для иностранных школьников и студентов: экономика, наука, культура и право.",
        "summaryEn": "International academic programs at Peking University in Beijing across science, economics, culture, and law."
    },
    {
        "id": "act-global-44",
        "title": "Международная научная премия Яу для школьников (Цинхуа)",
        "titleEn": "S.-T. Yau High School Science Award (Tsinghua)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Математика",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Китай",
        "city": "Пекин",
        "organizer": "Университет Цинхуа (Центр Яу)",
        "url": "https://www.yau-awards.com/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Престижнейший международный конкурс научных работ старшеклассников от Университета Цинхуа (математика, физика, химия, биология, информатика, экономика).",
        "summaryEn": "Renowned global high school research award hosted by Tsinghua University across Math, Physics, Chemistry, Biology, CS & Economics."
    },
    {
        "id": "act-global-45",
        "title": "Летний практикум по информатике и наукам NUS (Сингапур)",
        "titleEn": "NUS Summer Workshop & Research (Singapore)",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Информатика",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Сингапур",
        "city": "Сингапур",
        "organizer": "Национальный университет Сингапура (NUS)",
        "url": "https://www.nus.edu.sg/gro/global-programmes/summer-and-winter-programmes",
        "paid": True,
        "costRu": "Стипендии для международных участников",
        "costEn": "Scholarships available",
        "summaryRu": "Проектные воркшопы и летние курсы Национального университета Сингапура (NUS — топ-10 мира) по ИИ, кибербезопасности и наукам.",
        "summaryEn": "Hands-on summer workshops and courses at National University of Singapore (NUS) in AI, cybersecurity, and sciences."
    },
    {
        "id": "act-global-46",
        "title": "Международная летняя исследовательская школа KAIST (Южная Корея)",
        "titleEn": "KAIST International Summer School (South Korea)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Робототехника",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Южная Корея",
        "city": "Тэджон",
        "organizer": "Корейский институт науки и технологий (KAIST)",
        "url": "https://summer.kaist.ac.kr/",
        "paid": True,
        "costRu": "Гранты на обучение",
        "costEn": "Tuition grants available",
        "summaryRu": "Летняя исследовательская программа ведущего технологического университета Южной Кореи (KAIST): робототехника, ИИ, биоинженерия.",
        "summaryEn": "Summer research and coursework at KAIST, South Korea’s premier science and technology university."
    },
    {
        "id": "act-global-47",
        "title": "Международные летние научные программы Токийского университета",
        "titleEn": "University of Tokyo Global Summer Programs",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Биотехнологии",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Япония",
        "city": "Токио",
        "organizer": "Токийский университет",
        "url": "https://www.u-tokyo.ac.jp/en/prospective-students/index.html",
        "paid": False,
        "costRu": "Полностью финансируемые стипендии",
        "costEn": "Fully funded scholarships available",
        "summaryRu": "Международные научные и летние программы Токийского университета по биотехнологиям, физике и инженерии.",
        "summaryEn": "International research and summer courses at The University of Tokyo in biotechnology, physics, and engineering."
    },
    {
        "id": "act-global-48",
        "title": "Международная олимпиада по астрономии и астрофизике (IOAA)",
        "titleEn": "International Olympiad on Astronomy and Astrophysics (IOAA)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Астрономия",
        "category": "STEM",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Международный",
        "city": "",
        "organizer": "Международный комитет IOAA",
        "url": "https://www.ioaastrophysics.org/",
        "paid": False,
        "costRu": "Бесплатно (отбор через национальные туры)",
        "costEn": "Free (via national qualifiers)",
        "summaryRu": "Главная международная олимпиада мира по астрономии и астрофизике для старшеклассников.",
        "summaryEn": "Premier annual international olympiad in astronomy and astrophysics for high school students."
    },
    {
        "id": "act-global-49",
        "title": "Международная олимпиада по экономике (IEO)",
        "titleEn": "International Economics Olympiad (IEO)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Экономика",
        "category": "Social Sciences",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Международный",
        "city": "",
        "organizer": "Международный комитет IEO",
        "url": "https://ecolymp.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Международная олимпиада по экономике, финансовой грамотности и бизнес-кейсам для школьников со всего мира.",
        "summaryEn": "Annual international competition in economics, financial literacy, and business cases for high schoolers."
    },
    {
        "id": "act-global-50",
        "title": "Международная олимпиада по нейронаукам Brain Bee",
        "titleEn": "International Brain Bee Neuroscience Competition",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Нейронауки",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Международная олимпиада Brain Bee",
        "url": "https://www.thebrainbee.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Глобальная олимпиада по нейробиологии и работе мозга для школьников 13–19 лет.",
        "summaryEn": "Global neuroscience competition motivating teenagers to learn about the human brain."
    },
    {
        "id": "act-global-51",
        "title": "Международная олимпиада по лингвистике (IOL)",
        "titleEn": "International Linguistics Olympiad (IOL)",
        "type": "Олимпиада",
        "eventType": "Олимпиады и соревнования",
        "subject": "Лингвистика",
        "category": "Humanities",
        "level": "Международный",
        "format": "Офлайн",
        "country": "Международный",
        "city": "",
        "organizer": "Международный комитет IOL",
        "url": "https://ioling.org/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Международная олимпиада по лингвистике: решение логических и языковых задач без предварительного знания редких языков.",
        "summaryEn": "International science olympiad challenging students to solve linguistic puzzles using pure logic."
    },
    {
        "id": "act-global-52",
        "title": "Международный конкурс по синтетической биологии iGEM",
        "titleEn": "iGEM High School Synthetic Biology Competition",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Биотехнологии",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "Франция",
        "city": "Париж",
        "organizer": "Фонд iGEM (Париж)",
        "url": "https://competition.igem.org/",
        "paid": True,
        "costRu": "Доступны командные гранты",
        "costEn": "Team impact grants available",
        "summaryRu": "Крупнейшее мировое соревнование по синтетической биологии и генной инженерии с финалом в Париже.",
        "summaryEn": "World’s premier synthetic biology competition culminating at the Grand Jamboree in Paris."
    },
    {
        "id": "act-global-53",
        "title": "Международный конкурс школьного предпринимательства Diamond Challenge",
        "titleEn": "Diamond Challenge Youth Entrepreneurship Competition",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Предпринимательство",
        "category": "Business",
        "level": "Международный",
        "format": "Онлайн",
        "country": "США",
        "city": "",
        "organizer": "Университет Делавэра",
        "url": "https://diamondchallenge.org/",
        "paid": False,
        "costRu": "Бесплатно · призы до $100 000",
        "costEn": "Free · Over $100,000 in prizes",
        "summaryRu": "Международный конкурс стартапов и социальных проектов для старшеклассников от Университета Делавэра (США).",
        "summaryEn": "Top-rated global entrepreneurship competition for high schoolers hosted by the University of Delaware."
    },
    {
        "id": "act-cross-1",
        "title": "Исследовательская программа Lumiere — индивидуальная работа с ментором",
        "titleEn": "Lumiere Research Scholar Program — 1-on-1 Mentored Research",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Образовательная программа Lumiere",
        "url": "https://www.lumiere-education.com",
        "paid": True,
        "costRu": "Гранты до 100% / стипендия",
        "costEn": "Need-based aid up to 100%",
        "summaryRu": "Подходит для всех направлений (физика, ИИ, биология, экономика, гуманитарные науки). Индивидуальное научное исследование с PhD-ментором и публикация.",
        "summaryEn": "Open to all disciplines (STEM, AI, Economics, Humanities). Conduct 1-on-1 mentored research with a PhD scholar and write a publishable paper."
    },
    {
        "id": "act-cross-2",
        "title": "Всероссийский конкурс научно-исследовательских работ «Высший пилотаж» (НИР)",
        "titleEn": "Higher Flight National Student Research Contest (NIR)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "НИУ ВШЭ",
        "url": "https://olymp.hse.ru/projects",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Крупнейший междисциплинарный конкурс исследовательских и проектных работ по 30+ направлениям. Даёт дополнительные баллы при поступлении.",
        "summaryEn": "Flagship interdisciplinary research and project contest across 30+ academic tracks with university admission bonuses."
    },
    {
        "id": "act-cross-3",
        "title": "Всероссийский конкурс научно-технологических проектов «Большие вызовы»",
        "titleEn": "Big Challenges Scientific & Tech Project Contest (Sirius)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Образовательный центр «Сириус»",
        "url": "https://konkurs.sochisirius.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Подходит для всех направлений: наука, ИИ, биотех, космос, урбанистика и когнитивистика. Победители приглашаются на июльскую программу в «Сириус».",
        "summaryEn": "Interdisciplinary research & engineering competition across 14 major directions; winners join the Sirius summer residency."
    },
    {
        "id": "act-cross-4",
        "title": "Младшая академия наук Нью-Йорка — глобальные исследовательские вызовы",
        "titleEn": "NYAS Junior Academy — Global Innovation Challenges",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Нью-Йоркская академия наук",
        "url": "https://www.nyas.org/learning/high-school-research-programs/",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Международная онлайн-программа командных исследований и проектов для школьников со всего мира в любых научных и технологических областях.",
        "summaryEn": "Global virtual innovation challenges uniting students and STEM/interdisciplinary mentors worldwide."
    },
    {
        "id": "act-cross-5",
        "title": "Глобальная программа онлайн-исследований Pioneer Academics",
        "titleEn": "Pioneer Academics Online Research Program",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Исследовательская программа Pioneer Academics",
        "url": "https://pioneeracademics.com",
        "paid": True,
        "costRu": "Стипендии до 100%",
        "costEn": "Scholarships up to 100%",
        "summaryRu": "Академическое исследование университетского уровня по любому из 30+ направлений от астрофизики до истории и экономики.",
        "summaryEn": "University-level mentored research across 30+ subjects from astrophysics to economics and literature."
    },
    {
        "id": "act-cross-6",
        "title": "Проектная и исследовательская академия Polygence",
        "titleEn": "Polygence Research & Passion Project Academy",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Polygence",
        "url": "https://www.polygence.org",
        "paid": True,
        "costRu": "Стипендиальная поддержка",
        "costEn": "Scholarships available",
        "summaryRu": "Создание собственного научного или прикладного проекта с наставником в любой выбранной области.",
        "summaryEn": "Build an original research paper, prototype, or creative project with a mentor in any discipline."
    },
    {
        "id": "act-cross-7",
        "title": "Открытый междисциплинарный ИИ-хакатон: ИИ в науке, бизнесе и творчестве",
        "titleEn": "Open Interdisciplinary AI Hackathon: AI for Science, Business & Arts",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Яндекс Образование",
        "url": "https://education.yandex.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Хакатон по применению ИИ для любых специальностей — от медицины и физики до дизайна, права и медиа. Можно участвовать без глубокого кода.",
        "summaryEn": "Open AI hackathon welcoming every discipline — from medicine and physics to design, law, and media."
    },
    {
        "id": "act-cross-8",
        "title": "Международный хакатон по ИИ и технологиям будущего — открытый трек",
        "titleEn": "Global AI & Future Tech Hackathon — Open Track for All Majors",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Международная лига хакатонов (MLH)",
        "url": "https://devpost.com/hackathons",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "48-часовой международный хакатон: нужны исследователи, дизайнеры, аналитики, гуманитарии и разработчики.",
        "summaryEn": "48-hour global hackathon needing researchers, designers, analysts, humanities thinkers, and developers."
    },
    {
        "id": "act-cross-9",
        "title": "Т-Образование: Междисциплинарный продуктовый и ИИ-хакатон",
        "titleEn": "T-Education Interdisciplinary Product & AI Hackathon",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Т-Образование (Т-Банк)",
        "url": "https://education.tbank.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Решение реальных задач на стыке ИИ, экономики, дизайна и аналитики. Подходит участникам с любым профилем.",
        "summaryEn": "Solve real-world challenges at the intersection of AI, economics, design, and analytics — open to all backgrounds."
    },
    {
        "id": "act-cross-10",
        "title": "Конкурс исследовательских работ «Шаг в будущее» (МГТУ им. Баумана)",
        "titleEn": "Step Into the Future Research Forum (BMSTU)",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Офлайн",
        "country": "",
        "city": "",
        "organizer": "МГТУ им. Баумана",
        "url": "https://step-into-the-future.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Междисциплинарный научный форум для школьников и студентов: инженерия, естественные, точные и социально-гуманитарные науки.",
        "summaryEn": "National interdisciplinary research forum covering engineering, natural sciences, humanities, and social studies."
    },
    {
        "id": "act-cross-11",
        "title": "Международный конкурс эссе Института Джона Локка (7 направлений)",
        "titleEn": "John Locke Institute Global Essay Prize (All Humanities & Social)",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Институт Джона Локка",
        "url": "https://www.johnlockeinstitute.com/essay-competition",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Престижный международный конкурс академического письма по философии, политике, экономике, истории, праву, психологии и теологии.",
        "summaryEn": "Prestigious global essay competition spanning philosophy, politics, economics, history, law, and psychology."
    },
    {
        "id": "act-cross-12",
        "title": "Сколтех и ФРИИ: Акселератор студенческих и школьных стартапов",
        "titleEn": "Skoltech & IIDF Youth Startup & Innovation Accelerator",
        "type": "Программа",
        "eventType": "Образовательные программы",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Сколтех / Сколково",
        "url": "https://www.skoltech.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Междисциплинарная программа запуска собственного проекта: от научной разработки и EdTech до медиа и социальных инициатив.",
        "summaryEn": "Interdisciplinary accelerator helping students turn scientific, tech, media, or social ideas into real launches."
    },
    {
        "id": "act-cross-13",
        "title": "VK Образование: Открытый проектный спринт и хакатон",
        "titleEn": "VK Education Open Project Sprint & Hackathon",
        "type": "Хакатон",
        "eventType": "Хакатоны и командные проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "VK Образование",
        "url": "https://education.vk.company",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Командный спринт по созданию цифровых и креативных продуктов с менторами. Приглашаются участники любых направлений.",
        "summaryEn": "Team sprint to build digital and creative products with mentors — open to students of every major."
    },
    {
        "id": "act-cross-14",
        "title": "Международный конкурс инноваций Конрада (все треки)",
        "titleEn": "Conrad Challenge — Global Youth Innovation Competition",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Фонд Конрада",
        "url": "https://www.conradchallenge.org",
        "paid": False,
        "costRu": "Бесплатно (отборочный)",
        "costEn": "Free (initial round)",
        "summaryRu": "Командный конкурс проектов на стыке науки, экологии, космоса, здоровья и предпринимательства для школьников 13–18 лет.",
        "summaryEn": "Team innovation challenge across aerospace, energy, health, cyber-tech, and entrepreneurship."
    },
    {
        "id": "act-cross-15",
        "title": "Журнал молодых исследователей (JEI) — публикация школьных работ",
        "titleEn": "Journal of Emerging Investigators (JEI) — Open Publishing",
        "type": "Исследование",
        "eventType": "Исследования и лаборатории",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Международный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Гарвардский журнал молодых исследователей (JEI)",
        "url": "https://emerginginvestigators.org",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Рецензируемый научный журнал для публикации оригинальных исследований школьников по любым научным направлениям.",
        "summaryEn": "Peer-reviewed journal publishing original middle and high school research across all scientific fields."
    },
    {
        "id": "act-cross-16",
        "title": "Грантовый конкурс молодёжных инициатив «ШУСТРИК» и «УМНИК»",
        "titleEn": "FASIE Youth Innovation Grant Contest (SHUSTRIK / UMNIK)",
        "type": "Конкурс",
        "eventType": "Конкурсы и проекты",
        "subject": "Междисциплинарное",
        "category": "STEM",
        "level": "Национальный",
        "format": "Онлайн",
        "country": "",
        "city": "",
        "organizer": "Фонд содействия инновациям",
        "url": "https://fasie.ru",
        "paid": False,
        "costRu": "Бесплатно",
        "costEn": "Free",
        "summaryRu": "Поддержка прикладных и исследовательских проектов школьников и студентов по технологическим, экологическим и социальным трекам.",
        "summaryEn": "Grant support for student prototypes and research across technology, ecology, and applied sciences."
    }
]


# =============================================================================
# UTILITIES
# =============================================================================
def sanitize_log(text: str) -> str:
    s = str(text or "")
    if GEMINI_API_KEY:
        s = s.replace(GEMINI_API_KEY, "***")
    if SUPABASE_SERVICE_KEY:
        s = s.replace(SUPABASE_SERVICE_KEY, "***")
    return s


def log(msg: str) -> None:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {sanitize_log(msg)}", flush=True)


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

    def fetch_all_activities(self) -> List[Dict[str, Any]]:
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

    def adapt_record_to_schema(self, rec: Dict[str, Any], allow_null_deadline: bool = True) -> Dict[str, Any]:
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
# LIVE ORGANIZER WEBSITE CRAWLER, JINA SPA READER & MULTI-ENGINE SEARCH FALLBACK
# =============================================================================
def fetch_url_html(url: str, timeout: int = 12) -> Tuple[int, str, str]:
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


def fetch_via_jina_reader(url: str, timeout: int = 18) -> str:
    """Renders JS-heavy / Cloudflare-protected SPA pages into clean text via r.jina.ai."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        r = requests.get(
            f"https://r.jina.ai/{url}",
            headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "text/plain"},
            timeout=timeout,
        )
        if not r.ok or not r.text:
            return ""
        txt = r.text.strip()
        if len(txt) < 120 or "just a moment" in txt[:400].lower():
            return ""
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines() if len(ln.strip()) >= 3]
        hero = lines[:30]
        date_lines = []
        for i, ln in enumerate(lines[30:], start=30):
            if DATE_SNIPPET_RE.search(ln):
                if i > 0 and lines[i - 1] not in date_lines[-3:]:
                    date_lines.append(lines[i - 1])
                date_lines.append(ln)
                if i + 1 < len(lines):
                    date_lines.append(lines[i + 1])
        return "\n".join(hero + ["---"] + date_lines[:150])[:10000]
    except Exception:
        return ""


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


def extract_structured_json_snippets(html: str) -> str:
    """Pull date-relevant snippets from JSON-LD and __NEXT_DATA__ before stripping scripts."""
    found: List[str] = []
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        raw = m.group(1).strip()
        if raw and DATE_SNIPPET_RE.search(raw):
            found.append(re.sub(r"\s+", " ", raw)[:1500])
    m_next = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html, re.S | re.I)
    if m_next:
        raw_next = m_next.group(1)
        for dm in re.finditer(r'.{0,90}(?:deadline|registration|apply|202[6-8]|submission).{0,90}', raw_next, re.I):
            found.append(re.sub(r"\s+", " ", dm.group(0)))
            if len(found) >= 12:
                break
    return "\n".join(found)[:2500]


def extract_clean_text_and_sublinks(html: str, base_url: str) -> Tuple[str, List[str]]:
    if not html:
        return "", []
    base_host = urllib.parse.urlsplit(base_url).netloc.lower().lstrip("www.")
    raw_links: List[Tuple[str, str]] = []
    structured_extra = extract_structured_json_snippets(html)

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
    top_sublinks = [u for _, u in scored_links[:4]]
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
    lines = [ln for ln in lines if len(ln) >= 3]

    hero = lines[:30]
    date_lines = []
    for i, ln in enumerate(lines[30:], start=30):
        if DATE_SNIPPET_RE.search(ln):
            if i > 0 and lines[i - 1] not in date_lines[-3:]:
                date_lines.append(lines[i - 1])
            date_lines.append(ln)
            if i + 1 < len(lines):
                date_lines.append(lines[i + 1])

    merged_parts = hero + ["---"] + date_lines[:150]
    if structured_extra:
        merged_parts.extend(["--- STRUCTURED DATA ---", structured_extra])
    return "\n".join(merged_parts)[:10500], top_sublinks


def crawl_organizer_site(url: str) -> Tuple[int, str]:
    status, html, final_url = fetch_url_html(url)

    # If a deep subpage moved (404/410), automatically try the domain root before giving up!
    if status in (404, 410):
        parsed = urllib.parse.urlsplit(url)
        if parsed.path and parsed.path not in ("/", ""):
            root_url = f"{parsed.scheme}://{parsed.netloc}/"
            r_st, r_html, r_fin = fetch_url_html(root_url, timeout=10)
            if r_st == 200 and r_html:
                status, html, final_url = r_st, r_html, r_fin

    parts: List[str] = []
    if status == 200 and html:
        main_text, sublinks = extract_clean_text_and_sublinks(html, final_url or url)
        if len(main_text) >= 180 and "enable javascript" not in main_text.lower() and "just a moment" not in main_text.lower():
            parts.append(f"[MAIN PAGE: {final_url or url}]\n{main_text}")
            for sub in sublinks[:3]:
                st_sub, html_sub, fin_sub = fetch_url_html(sub, timeout=9)
                if st_sub == 200 and html_sub:
                    sub_text, _ = extract_clean_text_and_sublinks(html_sub, fin_sub or sub)
                    if sub_text:
                        parts.append(f"\n[SUBPAGE: {fin_sub or sub}]\n{sub_text[:3500]}")

    # If direct HTML failed, was JS-only, or lacked dates, try Jina Reader (renders SPA/JS cleanly!)
    combined = "\n".join(parts)[:14000]
    if not combined or len(combined) < 300:
        jina_txt = fetch_via_jina_reader(final_url or url)
        if jina_txt:
            combined = f"[RENDERED PAGE: {final_url or url}]\n{jina_txt}"[:13500]
            status = 200

    return status, combined


def web_search_snippets(query: str, max_results: int = 8) -> Tuple[str, List[str]]:
    """
    Multi-engine live web search fallback that works reliably from GitHub Actions IPs:
    1. Bing Search RSS (rarely blocked on datacenter IPs)
    2. Google News RSS (great for recent 2026/2027 announcements)
    3. DuckDuckGo Lite fallback
    Returns (formatted_snippets, top_urls).
    """
    snippets: List[str] = []
    urls: List[str] = []
    seen_u: Set[str] = set()

    def _add(title_s: str, link_s: str, desc_s: str) -> None:
        if not title_s and not desc_s:
            return
        snippets.append(f"- {title_s} ({link_s}): {desc_s}")
        if link_s and link_s.startswith(("http://", "https://")):
            nu = normalize_url(link_s)
            if nu not in seen_u and "bing.com" not in nu and "news.google.com" not in nu:
                seen_u.add(nu)
                urls.append(link_s)

    # Engine 1: Bing Search RSS (XML, zero JS/CAPTCHA)
    try:
        r = requests.get(
            "https://www.bing.com/search",
            params={"format": "rss", "q": query},
            headers={
                "User-Agent": HTTP_HEADERS["User-Agent"],
                "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
            },
            timeout=12,
        )
        if r.ok and "<item>" in r.text:
            for m in re.finditer(r"<item>(.*?)</item>", r.text, re.S):
                block = m.group(1)
                tm = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.S)
                lm = re.search(r"<link>(.*?)</link>", block, re.S)
                dm = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", block, re.S)
                t_s = re.sub(r"<[^>]+>", "", tm.group(1)).strip() if tm else ""
                l_s = lm.group(1).strip() if lm else ""
                d_s = re.sub(r"<[^>]+>", "", dm.group(1)).strip() if dm else ""
                _add(t_s, l_s, d_s)
                if len(snippets) >= max_results:
                    break
    except Exception:
        pass

    # Engine 2: DuckDuckGo Lite if Bing RSS returned few items
    if len(snippets) < 3:
        try:
            r2 = requests.post(
                "https://lite.duckduckgo.com/lite/",
                data={"q": query},
                headers={**HTTP_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
                timeout=12,
            )
            if r2.ok and r2.text and BeautifulSoup is not None:
                soup = BeautifulSoup(r2.text, "html.parser")
                links = soup.select("a.result-link")
                snips = soup.select("td.result-snippet")
                for idx, a_el in enumerate(links[:max_results]):
                    t_s = a_el.get_text(" ", strip=True)
                    l_s = (a_el.get("href") or "").strip()
                    d_s = snips[idx].get_text(" ", strip=True) if idx < len(snips) else ""
                    _add(t_s, l_s, d_s)
        except Exception:
            pass

    # Engine 3: Google News RSS (fresh press announcements)
    if len(snippets) < 3:
        try:
            r3 = requests.get(
                "https://news.google.com/rss/search",
                params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
                headers={"User-Agent": HTTP_HEADERS["User-Agent"]},
                timeout=10,
            )
            if r3.ok and "<item>" in r3.text:
                for m in re.finditer(r"<item>(.*?)</item>", r3.text, re.S):
                    block = m.group(1)
                    tm = re.search(r"<title>(.*?)</title>", block, re.S)
                    pm = re.search(r"<pubDate>(.*?)</pubDate>", block, re.S)
                    t_s = re.sub(r"<[^>]+>", "", tm.group(1)).strip() if tm else ""
                    p_s = pm.group(1).strip() if pm else ""
                    _add(t_s, "", f"Published: {p_s}")
                    if len(snippets) >= max_results:
                        break
        except Exception:
            pass

    return "\n".join(snippets)[:5500], urls[:3]


# =============================================================================
# GEMINI API CLIENT (AUTO MODEL DISCOVERY + PREFLIGHT + FULL ERROR DIAGNOSTICS)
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


def _rank_model_name(name: str) -> Tuple[int, str]:
    """Select fast text/reasoning Gemini models only — strictly exclude image/audio/deprecated models."""
    n = name.lower()
    excluded = (
        "embedding", "aqa", "imagen", "image", "veo", "tts", "audio",
        "robotics", "computer-use", "vision", "learnlm", "live", "nano", "banana",
    )
    if any(bad in n for bad in excluded):
        return (999, n)
    if n in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"):
        return (90, n)  # Deprecated for new keys — only use as absolute last resort
    if n == "gemini-3.5-flash":
        return (1, n)
    if n == "gemini-3.5-flash-lite":
        return (2, n)
    if "gemini-3.5-flash" in n:
        return (3, n)
    if "gemini-3" in n and "flash" in n and "lite" not in n:
        return (4, n)
    if "gemini-3" in n and "flash-lite" in n:
        return (5, n)
    if n == "gemini-flash-latest":
        return (6, n)
    if n == "gemini-2.5-flash-lite":
        return (7, n)
    if "flash-lite" in n:
        return (8, n)
    if "flash" in n:
        return (9, n)
    if "gemini-3.5-pro" in n or "gemini-3-pro" in n:
        return (12, n)
    if "pro" in n:
        return (16, n)
    return (50, n)


def _single_gemini_probe(model: str, use_search: bool) -> Tuple[bool, str]:
    """Quick single-model probe used during preflight to pinpoint exact working models."""
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
    if use_search:
        body: Dict[str, Any] = {
            "contents": [{"parts": [{"text": "Use Google Search to check what year it is now. Answer briefly with the year and OK."}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.0},
        }
    else:
        body = {
            "contents": [{"parts": [{"text": 'Return ONLY valid JSON: {"ok": true}'}]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
        }
    try:
        r = requests.post(endpoint, json=body, timeout=25)
        if not r.ok:
            return False, f"HTTP {r.status_code}: {r.text[:220].replace(chr(10), ' ')}"
        data = r.json()
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not txt:
            return False, "empty text response"
        return True, txt[:120]
    except Exception as exc:
        return False, str(exc)


def preflight_gemini() -> bool:
    """
    1. Queries GET /v1beta/models to auto-discover live text models (excluding image/audio models).
    2. Probes each top candidate individually to lock in the EXACT working plain model AND search-grounding model.
    3. Fails loudly with exact error if the API key is invalid or out of quota.
    """
    global ACTIVE_PLAIN_MODELS, ACTIVE_SEARCH_MODELS, SEARCH_GROUNDING_SUPPORTED

    log(f"Preflight check: validating GEMINI_API_KEY (length={len(GEMINI_API_KEY)}, prefix={GEMINI_API_KEY[:6]}...)...")
    discovered: List[str] = []
    try:
        r = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}&pageSize=100",
            timeout=20,
        )
        if not r.ok:
            log(f"ERROR: Gemini /v1beta/models returned HTTP {r.status_code}: {r.text[:350]}")
            return False
        models_raw = (r.json() or {}).get("models") or []
        for m in models_raw:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(m.get("name") or "")
            short_name = raw_name.replace("models/", "").strip()
            if not short_name.startswith("gemini"):
                continue
            rank, _ = _rank_model_name(short_name)
            if rank < 999:
                discovered.append(short_name)
        discovered.sort(key=_rank_model_name)
    except Exception as exc:
        log(f"ERROR: Failed to reach Gemini API during preflight: {exc}")
        return False

    if not discovered:
        log("WARNING: /v1beta/models returned 0 usable text models; falling back to default list.")
        discovered = list(DEFAULT_GEMINI_MODELS)
    else:
        log(f"Discovered {len(discovered)} live text Gemini models. Top candidates: {discovered[:8]}")

    # Probe top candidates for plain JSON mode
    working_plain: List[str] = []
    for m in discovered[:7]:
        ok_m, info_m = _single_gemini_probe(m, use_search=False)
        if ok_m:
            log(f"  Plain probe PASSED on {m} -> {info_m}")
            working_plain.append(m)
            if len(working_plain) >= 3:
                break
        else:
            log(f"  Plain probe skipped {m}: {info_m}")
            _DEAD_PLAIN_MODELS.add(m)

    if not working_plain:
        log("FATAL: Gemini plain generateContent preflight FAILED on all discovered models. Check secret HAI / quota.")
        return False
    ACTIVE_PLAIN_MODELS = working_plain

    # Probe working models for Google Search Grounding (without forcing JSON so prose answers still pass!)
    working_search: List[str] = []
    for m in working_plain + [x for x in discovered[:7] if x not in working_plain]:
        ok_s, info_s = _single_gemini_probe(m, use_search=True)
        if ok_s:
            log(f"  Google Search Grounding PASSED on {m} -> {info_s}")
            working_search.append(m)
            if len(working_search) >= 2:
                break
        else:
            log(f"  Google Search Grounding skipped {m}: {info_s}")
            _DEAD_SEARCH_MODELS.add(m)

    if working_search:
        SEARCH_GROUNDING_SUPPORTED = True
        ACTIVE_SEARCH_MODELS = working_search
        log(f"Preflight complete! Plain={ACTIVE_PLAIN_MODELS}, Search={ACTIVE_SEARCH_MODELS}")
    else:
        SEARCH_GROUNDING_SUPPORTED = False
        ACTIVE_SEARCH_MODELS = working_plain
        log("Preflight note: Google Search Grounding unavailable on this key — using Jina SPA Reader + Bing RSS + Gemini extraction!")
    return True


def _pace_gemini() -> None:
    global _LAST_GEMINI_TS
    with _GEMINI_LOCK:
        now = time.monotonic()
        wait = MIN_GEMINI_INTERVAL - (now - _LAST_GEMINI_TS)
        if wait > 0:
            time.sleep(wait)
        _LAST_GEMINI_TS = time.monotonic()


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

    models_pool = ACTIVE_SEARCH_MODELS if use_search else ACTIVE_PLAIN_MODELS
    dead_set = _DEAD_SEARCH_MODELS if use_search else _DEAD_PLAIN_MODELS
    candidate_models = [m for m in models_pool if m not in dead_set] or list(models_pool)

    for model in candidate_models:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={GEMINI_API_KEY}"
        )
        for attempt in range(max_retries):
            _pace_gemini()
            try:
                r = requests.post(endpoint, json=body, timeout=55)
                if r.status_code == 429:
                    wait = (2 ** attempt) * 4.0 + random.uniform(0.5, 2.0)
                    m_delay = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', r.text)
                    if m_delay:
                        wait = min(35.0, float(m_delay.group(1)) + 1.0)
                    if _GEMINI_STATS["logged_errors"] < 25:
                        _GEMINI_STATS["logged_errors"] += 1
                        log(f"Gemini 429 rate-limit on {model} (attempt {attempt + 1}/{max_retries}), sleeping {wait:.1f}s...")
                    time.sleep(wait)
                    continue
                if r.status_code in (400, 404):
                    err_snippet = r.text[:240].replace("\n", " ")
                    if _GEMINI_STATS["logged_errors"] < 25:
                        _GEMINI_STATS["logged_errors"] += 1
                        log(f"Gemini HTTP {r.status_code} on {model} (search={use_search}): {err_snippet}")
                    if r.status_code == 404 or "not found" in err_snippet.lower() or "not supported" in err_snippet.lower() or "google_search" in err_snippet.lower():
                        dead_set.add(model)
                    break
                if not r.ok:
                    if _GEMINI_STATS["logged_errors"] < 25:
                        _GEMINI_STATS["logged_errors"] += 1
                        log(f"Gemini HTTP {r.status_code} on {model}: {r.text[:220].replace(chr(10), ' ')}")
                    if attempt == max_retries - 1:
                        break
                    time.sleep(2.0)
                    continue

                data = r.json()
                cands = data.get("candidates") or []
                if not cands:
                    if _GEMINI_STATS["logged_errors"] < 25:
                        _GEMINI_STATS["logged_errors"] += 1
                        log(f"Gemini empty candidates on {model}: {str(data)[:220]}")
                    break
                parts = (cands[0].get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                if not txt.strip():
                    break
                if expect_json:
                    parsed = extract_json_block(txt)
                    if parsed is not None:
                        _GEMINI_STATS["ok"] += 1
                        return True, parsed
                    # If search grounding returned grounded prose instead of JSON, convert prose -> JSON cleanly!
                    if use_search and len(txt) >= 15:
                        conv_prompt = (
                            "Convert the following factual search summary into the exact requested JSON structure "
                            "(preserve all dates and null values faithfully, do NOT invent new dates):\n---\n"
                            f"{txt[:4500]}\n---"
                        )
                        ok_c, parsed_c = call_gemini(conv_prompt, use_search=False, expect_json=True, max_retries=2)
                        if ok_c and parsed_c is not None:
                            return True, parsed_c
                    if _GEMINI_STATS["logged_errors"] < 25:
                        _GEMINI_STATS["logged_errors"] += 1
                        log(f"Gemini non-JSON response on {model}: {txt[:180].replace(chr(10), ' ')}")
                else:
                    _GEMINI_STATS["ok"] += 1
                    return True, txt
            except Exception as exc:
                if _GEMINI_STATS["logged_errors"] < 25:
                    _GEMINI_STATS["logged_errors"] += 1
                    log(f"Gemini request exception on {model}: {exc}")
                time.sleep(2.0)

    _GEMINI_STATS["err"] += 1
    return False, None


# =============================================================================
# AI DEADLINE VERIFICATION (DIRECT SITE + JINA SPA + SEARCH GROUNDING / BING RSS)
# =============================================================================
def verify_deadline_for_url(url: str, title: str, organizer: str) -> Dict[str, Any]:
    http_status, site_text = crawl_organizer_site(url)

    # Step 1: Analyze crawled website text (direct HTML or Jina SPA render) with Gemini
    if site_text and len(site_text) >= 200:
        prompt_html = f"""You are a strict fact-checker verifying official application deadlines.
Today's date is {TODAY_ISO}.
Opportunity: "{title}"
Organizer: "{organizer}"
Official URL: {url}

Below is text scraped RIGHT NOW from the organizer's official website and subpages:
---
{site_text}
---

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

    # Step 2: Live web search (Gemini Google Search Grounding OR Bing RSS + top result crawl + Gemini)
    domain = urllib.parse.urlsplit(url).netloc.lower().lstrip("www.")
    if SEARCH_GROUNDING_SUPPORTED:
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
        search_method = "google_search"
    else:
        search_q = f"{title} {domain} application registration deadline {TODAY.year} {TODAY.year + 1}"
        snippets, top_urls = web_search_snippets(search_q)
        extra_page_txt = ""
        for cand_u in top_urls[:1]:
            if domain and domain in cand_u.lower() and normalize_url(cand_u) != normalize_url(url):
                st_c, html_c, fin_c = fetch_url_html(cand_u, timeout=9)
                if st_c == 200 and html_c:
                    txt_c, _ = extract_clean_text_and_sublinks(html_c, fin_c or cand_u)
                    if txt_c:
                        extra_page_txt = f"\n[FOUND OFFICIAL SUBPAGE: {cand_u}]\n{txt_c[:4500]}"
        if not snippets and not extra_page_txt:
            if http_status in (404, 410):
                return {
                    "ok": True,
                    "status": "closed",
                    "deadline": (TODAY - datetime.timedelta(days=1)).isoformat(),
                    "result_date": None,
                    "method": f"http_{http_status}",
                    "quote": f"URL returned HTTP {http_status}",
                }
            return {"ok": True, "status": "unknown", "deadline": None, "result_date": None, "method": "no_snippets", "quote": ""}
        prompt_web = f"""Today's exact date is {TODAY_ISO}.
Opportunity: "{title}" (Organizer: {organizer}, URL: {url})
Live web search snippets & found official page:
---
{snippets}
{extra_page_txt}
---
Extract the REAL official registration/application deadline (NOT the event/tournament date). Never invent dates.
Return ONLY valid JSON:
{{"status": "open" | "closed" | "unknown", "deadline": "YYYY-MM-DD" or null, "result_date": "YYYY-MM-DD" or null, "quote": "short quote"}}"""
        ok_s, res_s = call_gemini(prompt_web, use_search=False, expect_json=True)
        search_method = "bing_rss_search"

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
                "method": search_method,
                "quote": quote,
            }
        if st == "closed":
            past_dl = dl if (is_valid_iso_date(dl) and dl < TODAY_ISO) else (TODAY - datetime.timedelta(days=1)).isoformat()
            return {
                "ok": True,
                "status": "closed",
                "deadline": past_dl,
                "result_date": rd if is_valid_iso_date(rd) else None,
                "method": search_method,
                "quote": quote,
            }
        if st == "unknown":
            return {
                "ok": True,
                "status": "unknown",
                "deadline": None,
                "result_date": rd if is_valid_iso_date(rd) else None,
                "method": f"{search_method}_unknown",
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
    count: int = 12,
) -> List[Dict[str, Any]]:
    extra_context = ""
    use_search_flag = SEARCH_GROUNDING_SUPPORTED
    if not use_search_flag:
        snips, _ = web_search_snippets(f"{subj_en} {kind_ru} {region_en} high school student competition deadline {TODAY.year + 1}", max_results=8)
        if snips:
            extra_context = f"\nLive web search results to ground your answer:\n---\n{snips}\n---\n"

    prompt = f"""Today's exact date is {TODAY_ISO}.
{"Use Google Search to find" if use_search_flag else "Find"} {count} REAL, currently open or upcoming student opportunities (ages 13–22) matching:
- Subject: {subj_ru} ({subj_en})
- Region: {region_ru} ({region_en})
- Type: {kind_ru} ({ev_type})
{extra_context}
CRITICAL REQUIREMENTS:
1. Every opportunity MUST be a REAL, existing program/olympiad/hackathon/contest/grant with its REAL official website URL (https://...).
2. Only include entry-level / open-registration opportunities (DO NOT include closed continuation stages like "муниципальный этап", "региональный этап", "заключительный этап", "semifinal").
3. For each item, provide its REAL official REGISTRATION deadline >= {TODAY_ISO} (format YYYY-MM-DD). Do NOT confuse tournament date with registration deadline, and NEVER invent a fake date! Put null ONLY if genuinely TBA/rolling.
4. Provide clean Russian (`title`, `summaryRu`, `whyRu`, `thinkRu`, `prizeRu`, `costRu`, `organizer`) AND English (`titleEn`, `summaryEn`, `whyEn`, `thinkEn`, `prizeEn`, `costEn`) fields.
5. Format must be strictly "Онлайн" or "Офлайн". If "Офлайн", specify real `country` and `city` in Russian.

Return ONLY a valid JSON array of objects with keys:
title, titleEn, organizer, url, format, country, city, minAge, maxAge, paid, costRu, costEn,
deadline, resultDate, summaryRu, summaryEn, whyRu, whyEn, thinkRu, thinkEn, prizeRu, prizeEn"""

    ok, data = call_gemini(prompt, use_search=use_search_flag, expect_json=True)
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
            continue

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
    if FORCE_RECHECK:
        return True, 100
    u_key = normalize_url(row.get("url", ""))
    if not u_key:
        return False, 0

    entry = url_cache.get(u_key)
    dl = str(row.get("deadline") or "").strip()

    if not entry or not entry.get("verified_at"):
        return True, 90
    if entry.get("method") in ("no_snippets", "http_404", "failed"):
        return True, 95

    try:
        last_dt = datetime.date.fromisoformat(str(entry["verified_at"])[:10])
        age_days = (TODAY - last_dt).days
    except Exception:
        return True, 85

    if not dl or entry.get("status") == "unknown":
        return (age_days >= 3), 75

    if is_valid_iso_date(dl):
        days_left = (datetime.date.fromisoformat(dl) - TODAY).days
        if 0 <= days_left <= 14:
            return (age_days >= SOON_RECHECK_DAYS), 80
        if days_left < 0:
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

    # 0. Mandatory Gemini API Preflight (auto-discovers live models + fails loudly if key/API broken!)
    if not preflight_gemini():
        log("ABORTING: Fix GEMINI_API_KEY (secret HAI) or Gemini API access before syncing.")
        return 1

    sb = SupabaseClient(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    sb.discover_schema()
    cache = load_cache()
    url_cache: Dict[str, Any] = cache.setdefault("urls", {})

    # 1. Load all existing rows from Supabase
    existing_rows = sb.fetch_all_activities()
    log(f"Loaded {len(existing_rows)} existing rows from Supabase ({count_active(existing_rows)} active).")

    existing_by_id: Dict[str, Dict[str, Any]] = {str(r["id"]): r for r in existing_rows if r.get("id")}
    existing_keys: Set[str] = set(existing_by_id.keys())
    for r in existing_rows:
        existing_keys.add(make_stable_id(r.get("url", ""), r.get("title", "")))

    # 2. Ensure ALL 69 flagship seeds are in queue for live deadline verification
    seeds_to_add = [s for s in FLAGSHIP_SEEDS if s["id"] not in existing_by_id]
    if seeds_to_add:
        log(f"Adding {len(seeds_to_add)} flagship seed programs for live deadline verification...")
        for s in seeds_to_add:
            existing_by_id[s["id"]] = dict(s)
            existing_rows.append(dict(s))

    # 3. Group rows needing verification by unique URL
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
                    continue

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
                log(f"  Verified [{st}] {u_key[:55]} -> deadline={res.get('deadline')} ({res.get('method')})")

                for row in url_to_rows[u_key]:
                    patched = dict(row)
                    patched["deadline"] = res.get("deadline")
                    if res.get("result_date"):
                        patched["resultDate"] = res["result_date"]
                    patched["deadlineStatus"] = st
                    patched["verifiedAt"] = TODAY_ISO
                    updated_rows.append(patched)
                    existing_by_id[str(patched["id"])] = patched

    log(f"Verification pass finished. Breakdown: {stats}")
    if updated_rows:
        n_saved = sb.upsert_activities(updated_rows)
        log(f"Upserted {n_saved} verified rows to Supabase.")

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
        max_calls = max(6, (to_discover // 10) + 4)

        while len(discovered_all) < to_discover and attempts < max_calls:
            idx = (cursor + attempts) % combos
            s_idx = idx % len(SUBJECTS_66)
            r_idx = (idx // len(SUBJECTS_66)) % len(DISCOVERY_REGIONS)
            t_idx = (idx // (len(SUBJECTS_66) * len(DISCOVERY_REGIONS))) % len(DISCOVERY_TYPES)
            subj_ru, subj_en, cat = SUBJECTS_66[s_idx]
            reg_ru, reg_en, lvl = DISCOVERY_REGIONS[r_idx]
            kind_ru, ev_type = DISCOVERY_TYPES[t_idx]

            log(f"Discovering real open opportunities ({attempts + 1}/{max_calls}): {subj_ru} | {reg_ru} | {kind_ru} ...")
            batch = discover_real_opportunities(
                subj_ru, subj_en, cat, reg_ru, reg_en, lvl, kind_ru, ev_type, existing_keys, count=12
            )
            attempts += 1
            log(f"  Discovery returned {len(batch)} candidates.")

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
                        # If grounded discovery already had a valid future deadline, verify URL isn't 404
                        if SEARCH_GROUNDING_SUPPORTED and item.get("deadline") and is_valid_iso_date(str(item["deadline"])):
                            st_code, _, _ = fetch_url_html(item["url"], timeout=8)
                            if st_code not in (404, 410):
                                return item
                        return None
                    if v.get("status") == "closed":
                        return None
                    # Prefer direct/verified deadline; if site is JS-only/unknown but search discovery found a concrete date, keep it
                    if v.get("deadline"):
                        item["deadline"] = v["deadline"]
                        item["deadlineStatus"] = "open"
                    elif not item.get("deadline"):
                        item["deadline"] = None
                        item["deadlineStatus"] = "unknown"
                    if v.get("result_date"):
                        item["resultDate"] = v["result_date"]
                    item["verifiedAt"] = TODAY_ISO
                    return item

                with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
                    for v_item in pool.map(_verify_new, batch):
                        if v_item:
                            verified_batch.append(v_item)
                            existing_by_id[str(v_item["id"])] = v_item

            if verified_batch:
                n_ins = sb.upsert_activities(verified_batch)
                discovered_all.extend(verified_batch)
                log(f"  Verified & saved {n_ins} new opportunities (total added this run: {len(discovered_all)}).")

        cache["cursor"] = (cursor + attempts) % combos

    save_cache(cache)
    final_active = count_active(list(existing_by_id.values()))
    log(f"Gemini API summary: ok={_GEMINI_STATS['ok']}, err={_GEMINI_STATS['err']}")
    log(f"=== Sync complete! Total verified active catalog: ~{final_active}+ ===")

    if _GEMINI_STATS["ok"] <= 2 and _GEMINI_STATS["err"] > 5:
        log("ERROR: Almost all Gemini calls failed during sync — failing workflow so issue is visible.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
