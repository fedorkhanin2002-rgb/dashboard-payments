# integrity_checks.py
import pandas as pd
import math
from dataclasses import dataclass, field
from typing import Dict, Any, Optional


@dataclass
class IntegrityReport:
    """Структура с результатами проверок целостности."""
    checks: Dict[str, Any] = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    collisions: pd.DataFrame = field(default_factory=pd.DataFrame)
    lost_postings_examples: pd.DataFrame = field(default_factory=pd.DataFrame)
    unused_terms_examples: pd.DataFrame = field(default_factory=pd.DataFrame)
    advance_conflicts: pd.DataFrame = field(default_factory=pd.DataFrame)
    day_type_distribution: dict = field(default_factory=dict)
    zero_negative_days_count: int = 0
    agreement_status_distribution: dict = field(default_factory=dict)
    lost_pps_details: pd.DataFrame = field(default_factory=pd.DataFrame)
    unmatched_terms_details: pd.DataFrame = field(default_factory=pd.DataFrame)



def run_integrity_checks(
    result,
    df_terms: pd.DataFrame,
    df_pps: pd.DataFrame,
    df_postings_period: pd.DataFrame,
    df_postings_full_clean: pd.DataFrame,
    lost_postings_df: pd.DataFrame = None
) -> IntegrityReport:
    report = IntegrityReport()
    checks = {}
    warnings = []
    errors = []

    # 0. Исходный файл проводок
    s_clean = df_postings_full_clean['Дебет'].sum()
    n_clean = len(df_postings_full_clean)

    if lost_postings_df is not None and not lost_postings_df.empty:
        lost_rows = len(lost_postings_df)
        lost_sum = lost_postings_df['Дебет'].sum()
        total_initial_rows = n_clean + lost_rows
        total_initial_sum = s_clean + lost_sum
        checks['initial_rows_total'] = total_initial_rows
        checks['initial_sum_total'] = total_initial_sum
        checks['lost_rows_analytics'] = lost_rows
        checks['lost_sum_analytics'] = lost_sum
        warnings.append(
            f"⚠️ В файле проводок {lost_rows} строк не удалось распознать номер документа "
            f"(Аналитика Дт). Общая сумма: {lost_sum:,.2f} ₽. "
            f"Исходная сумма Дебет: {total_initial_sum:,.2f} ₽, "
            f"после очистки: {s_clean:,.2f} ₽."
        )
    else:
        total_initial_rows = n_clean
        total_initial_sum = s_clean
        checks['initial_rows_total'] = total_initial_rows
        checks['initial_sum_total'] = total_initial_sum

    # 1. После фильтрации по дате
    n_init = len(df_postings_period)
    s_init = df_postings_period['Дебет'].sum()
    checks['initial_rows'] = n_init
    checks['initial_sum'] = s_init

    # 2. После join с товарными ППС
    pps_goods = df_pps[df_pps['Вид операции'] == 'Товары']
    merged_pps = df_postings_period.merge(
        pps_goods,
        left_on='Аналитика_clean',
        right_on='Поступление_clean',
        how='inner',
        suffixes=('', '_pps')
    )
    lost_pps_mask = ~df_postings_period['Аналитика_clean'].isin(pps_goods['Поступление_clean'])
    lost_pps = df_postings_period[lost_pps_mask][['Период', 'Аналитика_clean', 'Дебет', 'Аналитика Дт']].copy()
    lost_pps['Тип документа'] = lost_pps['Аналитика Дт'].apply(
        lambda x: 'Товарная' if isinstance(x, str) and 'Поступление (акт, накладная, УПД)' in x else 'Прочая'
    )

    # Извлекаем контрагента (второй элемент после разделения по переносу строки)
    def extract_contractor(analytics_text):
        if isinstance(analytics_text, str):
            lines = analytics_text.split('\n')
            if len(lines) >= 2:
                return lines[1].strip()
        return 'Не определён'

    lost_pps['Контрагент'] = lost_pps['Аналитика Дт'].apply(extract_contractor)

    report.lost_pps_details = lost_pps

    n_lost_pps = len(lost_pps)
    n_goods = (lost_pps['Тип документа'] == 'Товарная').sum()
    n_other = n_lost_pps - n_goods
    sum_lost_pps = lost_pps['Дебет'].sum()
    sum_goods = lost_pps[lost_pps['Тип документа'] == 'Товарная']['Дебет'].sum()
    sum_other = sum_lost_pps - sum_goods

    # Предупреждение с полной раскладкой
    if n_lost_pps > 0:
        warnings.append(
            f"⚠️ Для **{n_lost_pps}** проводок отсутствует дата ППС (не найдены в справочнике ППС).\n"
            f"Из них:\n"
            f"- **{n_goods} товарных* на сумму {sum_goods:,.2f} ₽ – "
            f" (номер документа не найден в ППС).\n"
            f"- **{n_other} прочих** (списания, ГПХ и др.) на сумму {sum_other:,.2f} ₽ – "
            f"отсутствие ППС для них ожидаемо."
        )
    n_pps = len(merged_pps)
    s_pps = merged_pps['Дебет'].sum()
    checks['rows_after_pps'] = n_pps
    checks['sum_after_pps'] = s_pps
    if n_init > 0:
        checks['rows_lost_to_pps'] = n_init - n_pps
        checks['sum_lost_to_pps'] = s_init - s_pps
    if not math.isclose(s_init, s_pps, rel_tol=1e-9):
        errors.append(
            f"Сумма дебета изменилась после join с ППС! "
            f"Исходная: {s_init:,.2f} ₽, стало: {s_pps:,.2f} ₽."
        )
    if n_pps > n_init:
        errors.append(f"Строк стало больше после join с ППС ({n_init} → {n_pps}).")


    # 3. После left join с условиями (обновлённый составной ключ)
    merged_terms = merged_pps.merge(
        df_terms,
        left_on=['Договор_clean', 'Контрагент'],
        right_on=['Номер_clean', 'Поставщик'],
        how='left'
    )
    n_terms = len(merged_terms)
    s_terms = merged_terms['Дебет'].sum()
    checks['rows_after_terms'] = n_terms
    checks['sum_after_terms'] = s_terms
    checks['rows_added_by_terms'] = n_terms - n_pps
    if n_terms != n_pps:
        errors.append(f"После присоединения условий число строк изменилось на {n_terms - n_pps} (должно быть 0).")
    if not math.isclose(s_pps, s_terms, rel_tol=1e-9):
        errors.append("Сумма дебета изменилась после присоединения условий!")

    # --- Анализ проводок без условий ---
    unmatched_mask = merged_terms['Наименование_raw'].isna() | merged_terms['variants'].apply(
    lambda v: not isinstance(v, list) or len(v) == 0)
    if unmatched_mask.any():
        unmatched_df = merged_terms[unmatched_mask]
        # Группируем по контрагенту и договору, считаем количество и сумму
        agg_unmatched = unmatched_df.groupby(['Контрагент', 'Договор_clean']).agg(
            Количество_проводок=('Дебет', 'count'),
            Общая_сумма=('Дебет', 'sum')
        ).reset_index()
        report.unmatched_terms_details = agg_unmatched.sort_values('Общая_сумма', ascending=False)
        n_contractors = agg_unmatched['Контрагент'].nunique()
        n_contracts = len(agg_unmatched)
        total_sum = agg_unmatched['Общая_сумма'].sum()
        warnings.append(
            f"⚠️ Для **{n_contracts}** комбинаций контрагент-договор "
            f"({n_contractors} уникальных контрагентов) не найдены условия оплаты. "
            f"Общая сумма таких проводок: {total_sum:,.2f} ₽."
        )

    # 4. Сводка «исходные → после обоих объединений»
    checks['rows_after_all_joins'] = n_terms
    checks['rows_lost_total_so_far'] = n_init - n_terms
    checks['pct_kept_after_joins'] = (n_terms / n_init * 100) if n_init else 0
    checks['sum_after_all_joins'] = s_terms
    checks['sum_match_all_joins'] = math.isclose(s_init, s_terms, rel_tol=1e-9)

    # 5. Финальные цифры (после дедупликации и фильтров) — из result
    if result and result.exploded_df is not None:
        final_rows = len(result.exploded_df)
        final_sum = result.exploded_df['Дебет'].sum()
        checks['final_rows'] = final_rows
        checks['final_sum'] = final_sum
        checks['final_pct_of_initial'] = (final_rows / n_init * 100) if n_init else 0
    else:
        errors.append("Отсутствует итоговый DataFrame для анализа.")

    # 6. Потери на дедупликации (если есть данные)
    if result and hasattr(result, 'merged_before_dedup') and result.merged_before_dedup is not None:
        n_before_dedup = len(result.merged_before_dedup)
        checks['rows_before_dedup'] = n_before_dedup
        checks['rows_lost_in_dedup'] = n_before_dedup - final_rows
    else:
        checks['rows_lost_in_dedup'] = None

    # --- Расширенная диагностика ---
    report.lost_postings_examples = _get_lost_postings_examples(df_postings_period, pps_goods)
    report.unused_terms_examples = _get_unused_terms(df_terms, merged_pps)
    report.advance_conflicts = _find_advance_conflicts(df_terms)
    if result and result.exploded_df is not None:
        report.day_type_distribution = _check_day_types(result.exploded_df)
        report.zero_negative_days_count = _check_zero_or_negative_days(result.exploded_df)
    report.agreement_status_distribution = _check_agreement_statuses(df_terms)

    report.checks = checks
    report.warnings = warnings
    report.errors = errors
    return report


# Вспомогательные функции (без изменений)
def _get_lost_postings_examples(df_postings: pd.DataFrame, pps_goods: pd.DataFrame, n=5) -> pd.DataFrame:
    """Примеры проводок, не нашедших ППС."""
    lost_mask = ~df_postings['Аналитика_clean'].isin(pps_goods['Поступление_clean'])
    lost = df_postings[lost_mask]
    if lost.empty:
        return pd.DataFrame()
    return lost[['Аналитика_clean', 'Дебет']].head(n)


def _get_unused_terms(df_terms: pd.DataFrame, merged_pps: pd.DataFrame, n=5) -> pd.DataFrame:
    """Записи справочника, не использованные при join (по составному ключу)."""
    used_keys = merged_pps[['Договор_clean', 'Контрагент']].drop_duplicates()
    terms_keys = df_terms[['Номер_clean', 'Поставщик']].drop_duplicates()
    used_keys = used_keys.rename(columns={'Договор_clean': 'Номер_clean', 'Контрагент': 'Поставщик'})
    merged_keys = terms_keys.merge(used_keys, on=['Номер_clean', 'Поставщик'], how='left', indicator=True)
    unused = merged_keys[merged_keys['_merge'] == 'left_only'][['Номер_clean', 'Поставщик']]
    if unused.empty:
        return pd.DataFrame()
    result = df_terms.merge(unused, on=['Номер_clean', 'Поставщик'], how='inner')
    return result[['Номер_clean', 'Поставщик', 'Наименование_raw']].head(n)


def _find_advance_conflicts(df_terms: pd.DataFrame) -> pd.DataFrame:
    conflicts = []
    for _, row in df_terms.iterrows():
        variants = row['variants']
        if not variants:
            continue
        is_adv = variants[0].get('is_advance', False)
        pay_type = str(row.get('payment_type', '')).lower()
        if 'после отгрузки' in pay_type and is_adv:
            conflicts.append({
                'Номер_clean': row['Номер_clean'],
                'Поставщик': row['Поставщик'],
                'payment_type': row['payment_type'],
                'variants': variants
            })
    if not conflicts:
        return pd.DataFrame()
    return pd.DataFrame(conflicts)


def _check_day_types(exploded_df: pd.DataFrame) -> dict:
    if 'day_type' not in exploded_df.columns:
        return {}
    return exploded_df['day_type'].value_counts().to_dict()


def _check_zero_or_negative_days(exploded_df: pd.DataFrame) -> int:
    return (exploded_df['days'] <= 0).sum()


def _check_agreement_statuses(df_terms: pd.DataFrame) -> dict:
    if 'agreement_status' not in df_terms.columns:
        return {}
    return df_terms['agreement_status'].value_counts().to_dict()