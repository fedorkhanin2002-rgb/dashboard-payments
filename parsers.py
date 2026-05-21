# parsers.py
import re
import pandas as pd
from functools import lru_cache
from typing import Optional, List, Dict, Any
from constants import TYPO_FIX, DAYS_PATTERN, PERCENT_PATTERN, CONTRACT_STOP_WORDS

# ---------- Нормализация типа дня ----------
def normalize_day_type(day_str: str) -> str:
    """Приводит строку с типом дня к стандартному обозначению ('бд', 'кд', 'рд', 'д')."""
    s = day_str.lower().strip()
    s = re.sub(r'[.\s]+', '', s)
    for wrong, correct in TYPO_FIX.items():
        if wrong in s:
            s = s.replace(wrong, correct)
    if 'бд' in s or s == 'б':
        return 'бд'
    if 'кд' in s or s == 'к':
        return 'кд'
    if 'рд' in s or s == 'р':
        return 'рд'
    if 'д' in s:
        return 'д'
    return 'д'

# ---------- Очистка текста события ----------
def clean_event(event_text: Optional[str]) -> Optional[str]:
    """Удаляет лишние слова и пробелы из описания события."""
    if not event_text:
        return None
    text = event_text.strip()
    text = re.sub(r'^(даты|от|с|со|после|до)\s+', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\s*/\s*Вх\.документ.*', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\s+', ' ', text).strip()
    return text if text else None

# ---------- Разбор текста условий оплаты ----------
def parse_payment_terms(text) -> List[Dict[str, Any]]:
    """
    Извлекает все варианты условий оплаты из строки.
    Возвращает список словарей с полями: percent, days, day_type, fruit_veg, event, is_advance.
    """
    if pd.isna(text):
        return []
    s = str(text).strip()
    if not s:
        return []

    # Заменяем "и" на запятую для упрощения разбора
    s = re.sub(r'\s+и\s+', ', ', s, flags=re.IGNORECASE)
    parts = re.split(r'[,;+]', s)
    variants = []

    for part in parts:
        part = part.strip()
        if not part:
            continue
        # Если нет дней, но есть слово "предоплата" — считаем 100% предоплатой
        if not DAYS_PATTERN.search(part):
            if 'предоплат' in part.lower():
                variants.append({
                    'percent': '100',
                    'days': 0,
                    'day_type': 'д',
                    'fruit_veg': False,
                    'event': None,
                    'is_advance': True
                })
            continue

        fruit_veg = bool(re.search(r'фрукт|овощ', part, re.IGNORECASE))
        percents = [m.group(1) for m in PERCENT_PATTERN.finditer(part)]
        days_matches = list(DAYS_PATTERN.finditer(part))
        if not days_matches:
            continue

        for idx, days_match in enumerate(days_matches):
            days = int(days_match.group(1))
            day_type_raw = days_match.group(2)
            day_type = normalize_day_type(day_type_raw)
            percent = percents[idx] if idx < len(percents) else None
            # Остаток строки после числа дней — возможное событие
            remaining = part[days_match.end():].strip()
            remaining = PERCENT_PATTERN.sub('', remaining).strip()
            event = clean_event(remaining)
            # Определяем, является ли вариант авансом
            is_advance = False
            if percent is not None:
                if percent != '100':
                    is_advance = True
                elif percent == '100' and days == 0:
                    is_advance = True
            variants.append({
                'percent': percent,
                'days': days,
                'day_type': day_type,
                'fruit_veg': fruit_veg,
                'event': event,
                'is_advance': is_advance
            })

    if not variants and 'предоплат' in s.lower():
        variants.append({
            'percent': '100',
            'days': 0,
            'day_type': 'д',
            'fruit_veg': False,
            'event': None,
            'is_advance': True
        })
    return variants

# ---------- Выбор лучшего варианта условий ----------
def select_best_variant(variants: List[Dict], is_fruit_veg: bool) -> Dict:
    """
    Из списка вариантов выбирает наиболее подходящий для данного документа.
    Приоритет:
        1. Для фруктов/овощей – вариант с пометкой fruit_veg.
        2. Вариант с 100% постоплатой (не аванс).
        3. Первый попавшийся валидный вариант.
    """
    if not variants:
        return {
            'percent': None,
            'days': None,
            'day_type': None,
            'event': None,
            'is_advance': None
        }

    # Только варианты, у которых указан процент
    valid_variants = [v for v in variants if v.get('percent') is not None]
    if not valid_variants:
        # Если процентов нет, но есть дни — берём первый
        days_variants = [v for v in variants if v.get('days') is not None]
        if days_variants:
            chosen = days_variants[0]
            return {
                'percent': chosen.get('percent'),
                'days': chosen.get('days'),
                'day_type': chosen.get('day_type'),
                'event': chosen.get('event'),
                'is_advance': chosen.get('is_advance', False)
            }
        return {
            'percent': None,
            'days': None,
            'day_type': None,
            'event': None,
            'is_advance': None
        }

    # Приоритет для фруктов/овощей
    if is_fruit_veg:
        fruit_variants = [v for v in valid_variants if v.get('fruit_veg')]
        if fruit_variants:
            chosen = fruit_variants[0]
            return {
                'percent': chosen.get('percent'),
                'days': chosen.get('days'),
                'day_type': chosen.get('day_type'),
                'event': chosen.get('event'),
                'is_advance': chosen.get('is_advance', False)
            }

    # Постоплата 100%
    post_variants = [v for v in valid_variants if v.get('percent') == '100' and not v.get('is_advance', False)]
    if post_variants:
        chosen = post_variants[0]
        return {
            'percent': chosen.get('percent'),
            'days': chosen.get('days'),
            'day_type': chosen.get('day_type'),
            'event': chosen.get('event'),
            'is_advance': chosen.get('is_advance', False)
        }

    # Иначе первый валидный
    chosen = valid_variants[0]
    return {
        'percent': chosen.get('percent'),
        'days': chosen.get('days'),
        'day_type': chosen.get('day_type'),
        'event': chosen.get('event'),
        'is_advance': chosen.get('is_advance', False)
    }

# ---------- Кэшированные обёртки для дорогих операций ----------
@lru_cache(maxsize=10000)
def extract_contract_number_cached(text: Optional[str]) -> Optional[str]:
    """Извлекает номер договора из строки с учётом суффиксов. Кэшируется."""
    if pd.isna(text):
        return None
    s = str(text).strip()

    # 1. Ищем GT/... или ГТ/... с возможными суффиксами (буквы, цифры, дефис, подчёркивание, пробелы)
    match = re.search(r'\b(GT|ГТ)[/\-_]?[\w./\s_-]+?(?=\s|$|,|;)', s, re.IGNORECASE)
    if match:
        raw = match.group(0).strip()
        raw = re.sub(r'[\s,;]+$', '', raw)   # удаляем хвостовые разделители
        return raw

    # 2. Ищем номер после "№"
    match = re.search(r'№\s*([^№]+?)(?:\s+от|$)', s)
    if match:
        return match.group(1).strip()

    # 3. Ищем что-то перед "от ДД.ММ.ГГГГ"
    match = re.search(r'(\S+)\s+от\s+\d{2}\.\d{2}\.\d{4}', s)
    if match:
        return match.group(1).strip()

    # 4. Ищем паттерн "XXX/YYY"
    match = re.search(r'(\S*/\S+)', s)
    if match:
        return match.group(1).strip()

    # 5. Последнее слово, не входящее в стоп-слова
    tokens = s.split()
    for token in reversed(tokens):
        token_clean = token.strip('.,;:()')
        if token_clean and token_clean not in CONTRACT_STOP_WORDS and re.search(r'[A-Za-zА-Яа-я0-9]', token_clean):
            return token_clean

    return None

def extract_base_contract_number(text: Optional[str]) -> Optional[str]:
    """Возвращает базовый номер договора без суффиксов (-ДС1, _Импорт, дубль, цифры)."""
    full = extract_contract_number_cached(text)
    if not full:
        return None
    # Удаляем распространённые суффиксы
    base = re.sub(r'[-_\s]*(ДС\s*\d+|Импорт|дубль|\d+)$', '', full, flags=re.IGNORECASE)
    return base.strip()

@lru_cache(maxsize=10000)
def extract_document_number_cached(text: Optional[str]) -> Optional[str]:
    """Извлекает номер документа из строки. Кэшируется."""
    if pd.isna(text) or not isinstance(text, str):
        return None
    # Паттерн "XX00-0000"
    match = re.search(r'\b([A-Z]{2}\d{2}-\d+)\b', text, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    # Слово перед "от"
    match = re.search(r'([^\s]+)\s+от', text)
    if match:
        return match.group(1)
    return None

@lru_cache(maxsize=10000)
def extract_payment_order_number(text: Optional[str]) -> Optional[str]:
    """Извлекает номер платёжного поручения из строки документа."""
    if pd.isna(text):
        return None
    s = str(text).strip()
    # Ищем шаблон "Списание с расчетного счета КОД от ..."
    match = re.search(r'Списание\s+с\s+расчетного\s+счета\s+([A-Za-z0-9\-]+)', s, re.IGNORECASE)
    if match:
        return match.group(1)
    return None