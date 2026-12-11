import datetime
import hashlib
import json
import os
import re
import requests

GEMINI_API_KEY = "".join(os.environ["GEMINI_API_KEY"].split())
SUPABASE_URL = "".join(os.environ["SUPABASE_URL"].split()).rstrip("/")
SUPABASE_SERVICE_KEY = "".join(os.environ["SUPABASE_SERVICE_KEY"].split())

TODAY = datetime.date.today().isoformat()

SB_HEADERS = {
    "apikey": SUPABASE_SERVICE_KEY,
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates",
}


def delete_expired_activities():
    """Удаляет из Supabase активности, у которых дедлайн уже прошёл."""
    url = f"{SUPABASE_URL}/rest/v1/activities?deadline=lt.{TODAY}"
    res = requests.delete(url, headers=SB_HEADERS, timeout=20)
    print(f"[Cleanup] HTTP {res.status_code}")


def call_gemini_api(prompt):
    """Автоматически выбирает рабочий адрес для ключей AQ. и AIza."""
    vertex_urls = [
        "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent",
        "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash-lite:generateContent",
    ]
    aistudio_urls = [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent",
    ]

    urls = (
        (vertex_urls + aistudio_urls)
        if GEMINI_API_KEY.startswith("AQ.")
        else (aistudio_urls + vertex_urls)
    )

    payload_with_search = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.3},
    }
    payload_plain = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3},
    }

    last_error = ""
    for base_url in urls:
        for mode, payload in [("search", payload_with_search), ("plain", payload_plain)]:
            res = requests.post(
                base_url,
                params={"key": GEMINI_API_KEY},
                headers={"Content-Type": "application/json"},
                json=payload,
                timeout=90,
            )
            if res.ok:
                print(f"[Gemini] OK via {base_url} ({mode})")
                return res.json()
            last_error = f"{base_url} ({mode}) -> HTTP {res.status_code}: {res.text[:300]}"
            print(f"[Gemini] Retry: {last_error}")

    raise RuntimeError(f"Все попытки Gemini API не удались. Последняя: {last_error}")


def fetch_new_activities_with_gemini():
    """Ищет актуальные активности через Gemini API."""
    prompt = f"""
Сегодня {TODAY}. Найди в интернете 15 РЕАЛЬНЫХ, актуальных олимпиад, хакатонов, конкурсов, научных программ или стажировок для школьников и студентов (13–22 лет) с открытой регистрацией и дедлайном СТРОГО ПОСЛЕ {TODAY}.
Включи разнообразие предметов: Физика, Математика, Астрономия, Биология, Химия, Информатика, Программирование, Искусственный интеллект, Экономика, История, Литература, Инженерия, Дизайн, Предпринимательство.

Верни ТОЛЬКО валидный JSON-массив (без лишнего текста), где каждый объект имеет СТРОГО такие поля:
{{
  "title": "Название на русском",
  "titleEn": "Official title in English",
  "category": "STEM" | "Social Sciences" | "Business" | "Humanities",
  "type": "Олимпиада" | "Конкурс" | "Исследование" | "Хакатон" | "Программа",
  "eventType": "Олимпиады и соревнования" | "Исследования и лаборатории" | "Конкурсы и проекты" | "Хакатоны и командные проекты" | "Образовательные программы" | "Волонтёрство и социальные проекты",
  "subject": "Один основной предмет на русском (например, Астрономия)",
  "level": "Международный" | "Национальный" | "Городской",
  "format": "Онлайн" | "Офлайн",
  "country": "Россия" или "" (для онлайн оставь ""),
  "city": "Москва" или "" (для онлайн оставь ""),
  "minAge": 13,
  "maxAge": 19,
  "age": "13–19",
  "paid": false,
  "costRu": "Бесплатно",
  "costEn": "Free",
  "organizer": "Организатор",
  "deadline": "YYYY-MM-DD",
  "summaryRu": "Краткое описание на русском (1-2 предложения)",
  "summaryEn": "Short description in English (1-2 sentences)",
  "whyRu": "Почему стоит участвовать (на русском)",
  "whyEn": "Why participate (in English)",
  "thinkRu": "На что обратить внимание перед подачей (на русском)",
  "thinkEn": "Things to consider before applying (in English)",
  "prizeRu": "Призы, дипломы или льготы",
  "prizeEn": "Prizes, diplomas or benefits",
  "url": "https://официальный-сайт",
  "tags": ["Предмет", "Тип", "Масштаб"]
}}
"""

    data = call_gemini_api(prompt)

    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "".join(p.get("text", "") for p in parts).strip()

    match = re.search(r"\[.*\]", raw_text, re.DOTALL)
    if not match:
        raise ValueError(f"Не удалось найти JSON-массив в ответе Gemini:\n{raw_text[:400]}")

    items = json.loads(match.group(0))
    valid_items = []

    for it in items:
        dl = str(it.get("deadline", "")).strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", dl) or dl < TODAY:
            continue
        title = str(it.get("title", "")).strip()
        if not title:
            continue

        uid = "live-" + hashlib.md5(f"{title.lower()}|{dl}".encode("utf-8")).hexdigest()[:12]
        it["id"] = uid
        if not isinstance(it.get("tags"), list):
            it["tags"] = [it.get("subject", "STEM")]
        valid_items.append(it)

    return valid_items


def upsert_to_supabase(items):
    """Загружает новые активности в таблицу activities в Supabase."""
    if not items:
        print("[Upsert] Новых валидных записей нет.")
        return
    url = f"{SUPABASE_URL}/rest/v1/activities"
    res = requests.post(url, headers=SB_HEADERS, json=items, timeout=30)
    print(f"[Upsert] Отправлено {len(items)} записей -> HTTP {res.status_code}")
    if not res.ok:
        print(res.text)
        res.raise_for_status()


if __name__ == "__main__":
    delete_expired_activities()
    activities = fetch_new_activities_with_gemini()
    print(f"[Gemini] Найдено актуальных активностей: {len(activities)}")
    upsert_to_supabase(activities)
