#processing.py
import pandas as pd
import numpy as np
from pandas.tseries.offsets import CustomBusinessDay
from dataclasses import dataclass
from typing import Dict, Any, Optional
import datetime

# ---------- Российский производственный календарь ----------
# Фиксированные праздники
FIXED_RUSSIAN_HOLIDAYS = [
    (1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (1, 7), (1, 8),
    (2, 23),
    (3, 8),
    (5, 1),
    (5, 9),
    (6, 12),
    (11, 4),
]

# Переносы выходных (год: список дополнительных нерабочих дней)
TRANSFERS = {
    2026: [
        datetime.date(2026, 3, 9),   # перенос с 8 марта (воскресенье) на понедельник
        # При необходимости можно добавить другие переносы
    ]
}

def get_russian_holidays_for_year(year: int) -> list:
    """Список дат нерабочих дней в РФ для указанного года."""
    holidays = []
    for month, day in FIXED_RUSSIAN_HOLIDAYS:
        holidays.append(datetime.date(year, month, day))
    if year in TRANSFERS:
        holidays.extend(TRANSFERS[year])
    return sorted(list(set(holidays)))

def get_business_day_offset(year: int) -> CustomBusinessDay:
    return CustomBusinessDay(holidays=get_russian_holidays_for_year(year))


def _calc_planned_date(row: pd.Series) -> pd.Timestamp:
    """Рассчитывает плановую дату оплаты. Для рабочих дней отсчёт – со следующего рабочего дня."""
    if pd.isna(row['Дата ППС']) or pd.isna(row['days']):
        return pd.NaT
    days = int(row['days'])
    if row['day_type'] in ('бд', 'рд'):
        # Календарь для года даты ППС (если оплата переходит на следующий год, возможна погрешность, но для упрощения приемлемо)
        year = row['Дата ППС'].year
        bday = get_business_day_offset(year)
        # Ближайший рабочий день, следующий за датой ППС
        start = row['Дата ППС'] + bday
        if days == 0:
            return start
        # Прибавляем (days - 1) рабочих дней
        return start + (days - 1) * bday
    else:
        return row['Дата ППС'] + pd.Timedelta(days=days)


@dataclass
class ProcessingResult:
    """Результат обработки данных."""
    exploded_df: pd.DataFrame               # детальные проводки с плановыми датами
    documents_df: pd.DataFrame              # агрегация по документам
    quality: Dict[str, Any]                 # метрики качества распознавания
    expired_payments: pd.DataFrame          # платежи по истекшим договорам
    has_valid_until: bool                   # есть ли в справочнике дата окончания договора
    problems: Dict[str, pd.DataFrame]       # проблемные записи для выгрузки
    merged_before_filter: pd.DataFrame      # данные до фильтрации авансов
    merged_before_dedup: Optional[pd.DataFrame] = None


def _agg_document(group: pd.DataFrame) -> pd.Series:
    """Агрегирует проводки одного документа в итоговую строку."""
    valid = group['payment_on_time'].notna()
    if not valid.any():
        return pd.Series({
            'document': group.name,
            'organization': group['Контрагент'].iloc[0] if pd.notna(group['Контрагент'].iloc[0]) else 'Не указано',
            'total_debit': group['Дебет'].sum(),
            'late_amount': 0.0,
            'has_late': False,
            'avg_late_days': 0.0,
            'is_early': False,
            'is_fruit_veg': group['is_fruit_veg'].iloc[0],
            'any_valid': False
        })
    has_late = (group.loc[valid, 'payment_on_time'] == False).any()
    is_early = (group.loc[valid, 'early_payment'] == True).any()
    late_mask = valid & (group['payment_on_time'] == False)
    late_amount = group.loc[late_mask, 'Дебет'].sum() if late_mask.any() else 0.0
    avg_late_days = 0.0
    if late_mask.any():
        late_days = (group.loc[late_mask, 'Период'] - group.loc[late_mask, 'planned_date']).dt.days
        avg_late_days = late_days.mean()
    return pd.Series({
        'document': group.name,
        'organization': group['Контрагент'].iloc[0] if pd.notna(group['Контрагент'].iloc[0]) else 'Не указано',
        'total_debit': group['Дебет'].sum(),
        'late_amount': late_amount,
        'has_late': has_late,
        'avg_late_days': avg_late_days,
        'is_early': is_early,
        'is_fruit_veg': group['is_fruit_veg'].iloc[0],
        'any_valid': True
    })


def process_merged_data(
    df_terms: pd.DataFrame,
    df_pps: pd.DataFrame,
    df_postings_period: pd.DataFrame,
    df_mapping: Optional[pd.DataFrame] = None
) -> Optional[ProcessingResult]:
    """
    Объединяет три источника данных, применяет условия оплаты, фильтрует авансы,
    рассчитывает плановые даты и агрегирует по документам.
    Возвращает структуру ProcessingResult или None, если данных нет.
    """
    from parsers import select_best_variant

    pps_goods = df_pps[df_pps['Вид операции'] == 'Товары'].copy()
    problems = {}

    # 1. Объединение проводок с ППС
    merged = df_postings_period.merge(
        pps_goods,
        left_on='Аналитика_clean',
        right_on='Поступление_clean',
        how='inner',
        suffixes=('', '_pps')
    )
    if merged.empty:
        return None

    # 2. Добавление условий оплаты
    merged = merged.merge(
        df_terms,
        left_on=['Договор_clean', 'Контрагент'],
        right_on=['Номер_clean', 'Поставщик'],
        how='left'
    )

    # --- ДЕДУПЛИКАЦИЯ: ОСТАВЛЯЕМ ТОЛЬКО ОДНУ ЗАПИСЬ НА ПРОВОДКУ ---
    merged = merged.sort_values(
        ['Аналитика_clean', 'Дебет', 'Период', 'valid_from'],
        ascending=[True, True, True, False]
    )
    merged_before_dedup = merged.copy()
    merged = merged.drop_duplicates(
        subset=['Аналитика_clean', 'Дебет', 'Период'],
        keep='first'
    )

    merged_before_clean = merged.copy()

    # 3. Определение признака фрукты/овощи
    if 'Документ' in merged.columns:
        fruit_veg_map = merged.groupby('Поступление_clean')['Документ'].apply(
            lambda x: any(('Свежие фрукты' in str(val) or 'Свежие овощи' in str(val)) for val in x if pd.notna(val))
        ).reset_index(name='is_fruit_veg')
        merged = merged.merge(fruit_veg_map, on='Поступление_clean', how='left')
        merged['is_fruit_veg'] = merged['is_fruit_veg'].fillna(False)
    else:
        merged['is_fruit_veg'] = False

    # 4. Выбор лучшего варианта условий для каждой строки
    def select_for_row(row):
        variants = row['variants'] if isinstance(row['variants'], list) else []
        return pd.Series(select_best_variant(variants, row['is_fruit_veg']))

    selected = merged.apply(select_for_row, axis=1)
    merged = pd.concat([merged, selected], axis=1)

    merged_before_filter = merged.copy()
    if df_mapping is not None and not df_mapping.empty:
        mapping_unique = df_mapping.drop_duplicates(subset=['Контрагент'])
        merged_before_filter = merged_before_filter.merge(
            mapping_unique,
            on='Контрагент',
            how='left'
        )
        merged_before_filter['contractor_type'] = merged_before_filter['Тип'].fillna('не найдено')
        merged_before_filter.drop(columns=['Тип'], inplace=True, errors='ignore')
    else:
        merged_before_filter['contractor_type'] = 'не задано'
    
    # После добавления типов обновляем merged, чтобы дальше везде использовался обогащённый датафрейм
    merged = merged_before_filter.copy()


    # 5. Фиксация проводок без даты ППС
    postings_no_pps = merged[merged['Дата ППС'].isna()].copy()
    if not postings_no_pps.empty:
        problems['postings_without_pps_date'] = postings_no_pps[['Период', 'Аналитика_clean', 'Дебет', 'Поступление_raw', 'Контрагент']].copy()

    # 6. Фильтрация авансов и строк без дней
    total_before_adv_filter = len(merged)
    merged = merged[merged['is_advance'] == False].copy()
    filtered_out_advance = total_before_adv_filter - len(merged)

    merged = merged[merged['days'].notna()].copy()
    filtered_out_no_days = len(merged_before_filter) - filtered_out_advance - len(merged)

    if merged.empty:
        return None

    # 7. Расчёт плановой даты и флагов
    merged['planned_date'] = merged.apply(_calc_planned_date, axis=1)
    no_pps_mask = merged['Дата ППС'].isna()
    merged['payment_on_time'] = None
    merged.loc[~no_pps_mask, 'payment_on_time'] = merged.loc[~no_pps_mask, 'Период'] <= merged.loc[~no_pps_mask, 'planned_date']
    merged['early_payment'] = merged['Период'] < merged['Дата ППС']

    has_valid_until = 'agreement_status' in df_terms.columns
    if has_valid_until:
        merged['contract_expired'] = merged['agreement_status'] != 'Действует'
    else:
        merged['contract_expired'] = False

    # 8. Метрики качества
    quality = {
        'contract_recognized_pct': pps_goods['Договор_clean'].notna().mean() * 100,
        'has_pps_date_pct': pps_goods['Дата ППС'].notna().mean() * 100,
        'terms_recognized_pct': merged_before_filter['days'].notna().mean() * 100,
        'filtered_advance': filtered_out_advance,
        'composite_terms_pct': merged_before_clean['Наименование_raw'].str.contains(r'\+|;', na=False).mean() * 100,
        'undefined_day_type_pct': (merged_before_filter['day_type'] == 'д').mean() * 100 if merged_before_filter['days'].notna().any() else 0.0,
        'problematic_contracts': pps_goods[pps_goods['Договор_clean'].isna()]['Поступление_raw'].head(10).tolist(),
        'problematic_terms': merged_before_filter[merged_before_filter['days'].isna()]['Поступление_raw'].head(10).tolist(),
        'coverage_pct': len(merged) / len(df_postings_period) * 100 if len(df_postings_period) > 0 else 0
    }

    # 9. Агрегация по документам
    documents_df = merged.groupby('Поступление_raw').apply(_agg_document).reset_index(drop=True)
    documents_df = documents_df[documents_df['any_valid'] == True].drop(columns=['any_valid'])

    # 10. Платежи по истекшим договорам
    expired_payments = merged[merged['contract_expired'] == True].copy()
    if not expired_payments.empty:
        expired_payments['пояснение'] = "Статус соглашения: " + expired_payments['agreement_status'].fillna('не указан')

    # 11. Сбор проблем
    no_contract = df_pps[df_pps['Договор_clean'].isna()]
    if not no_contract.empty:
        problems['no_contract'] = no_contract[['Поступление_raw', 'Контрагент', 'Договор_clean']].copy()
    no_pps = df_pps[df_pps['Дата ППС'].isna()]
    if not no_pps.empty:
        problems['no_pps_date'] = no_pps[['Поступление_raw', 'Дата ППС']].copy()
    no_terms = merged_before_filter[merged_before_filter['days'].isna()]
    if not no_terms.empty:
        problems['no_payment_terms'] = no_terms[['Поступление_raw', 'Контрагент', 'Договор_clean', 'Наименование_raw']].copy()
    composite = merged_before_clean[merged_before_clean['Наименование_raw'].str.contains(r'\+|;', na=False)]
    if not composite.empty:
        problems['composite_terms'] = composite[['Поступление_raw', 'Наименование_raw']].copy()
    if filtered_out_advance > 0:
        problems['filtered_advance_info'] = pd.DataFrame({
            'Показатель': ['Исключено проводок с авансовыми условиями'],
            'Значение': [filtered_out_advance]
        })
    if no_pps_mask.any():
        problems['no_pps_date_in_goods'] = merged.loc[no_pps_mask, ['Поступление_raw', 'Контрагент', 'Дебет', 'Период']].copy()

    return ProcessingResult(
        exploded_df=merged,
        documents_df=documents_df,
        quality=quality,
        expired_payments=expired_payments,
        has_valid_until=has_valid_until,
        problems=problems,
        merged_before_filter=merged_before_filter,
        merged_before_dedup=merged_before_dedup
    )


def enrich_with_full_history(documents_df, df_postings_full, df_pps_clean, df_terms_clean):
    if documents_df.empty or not documents_df['has_late'].any():
        return documents_df
    late_docs = documents_df[documents_df['has_late']]['document'].unique()
    full_result = process_merged_data(df_terms_clean, df_pps_clean, df_postings_full)
    if full_result is None:
        return documents_df
    docs_full = full_result.documents_df
    full_subset = docs_full[docs_full['document'].isin(late_docs)][['document', 'total_debit', 'late_amount']]
    full_subset = full_subset.rename(columns={'total_debit': 'total_debit_full', 'late_amount': 'late_amount_full'})
    documents_df = documents_df.merge(full_subset, on='document', how='left')
    documents_df['total_debit'] = documents_df['total_debit_full'].combine_first(documents_df['total_debit'])
    documents_df['late_amount'] = documents_df['late_amount_full'].combine_first(documents_df['late_amount'])
    documents_df.drop(columns=['total_debit_full', 'late_amount_full'], inplace=True, errors='ignore')
    return documents_df