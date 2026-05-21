# dashboard_generator.py
import json, datetime, pandas as pd
from pandas.tseries.offsets import CustomBusinessDay
from parsers import extract_contract_number_cached, parse_payment_terms, select_best_variant
from data_loaders import load_and_clean_pps

FIXED_HOLIDAYS = [(1,1),(1,2),(1,3),(1,4),(1,5),(1,6),(1,7),(1,8),(2,23),(3,8),(5,1),(5,9),(6,12),(11,4)]
TRANSFERS = {2026: [datetime.date(2026, 3, 9)]}

def get_holidays(year):
    h = [datetime.date(year, m, d) for m, d in FIXED_HOLIDAYS]
    if year in TRANSFERS:
        h.extend(TRANSFERS[year])
    return sorted(set(h))

def calc_planned_date(row):
    if pd.isna(row.get('Дата ППС')) or pd.isna(row.get('days')):
        return pd.NaT
    days = int(row['days'])
    if row.get('day_type') in ('бд', 'рд'):
        bday = CustomBusinessDay(holidays=get_holidays(row['Дата ППС'].year))
        start = row['Дата ППС'] + bday
        return start if days == 0 else start + (days - 1) * bday
    return row['Дата ППС'] + pd.Timedelta(days=days)

def extract_contractor(text):
    if isinstance(text, str):
        lines = text.split('\n')
        if len(lines) >= 2:
            return lines[1].strip()
    return 'Не определён'

def process_data(terms_path, pps_path, postings_path, mapping_path=None, output_path='dashboard_data.json'):
    df_terms = pd.read_excel(terms_path)
    if isinstance(df_terms.columns, pd.MultiIndex):
        df_terms.columns = [' '.join(col).strip() for col in df_terms.columns]
    
    rename_map = {'Контрагент': 'Поставщик', 'Договор': 'Договор_raw', 'Соглашение': 'Соглашение_raw',
                  'Соглашение Дата начала действия': 'valid_from', 'Соглашение Дата окончания действия': 'valid_until',
                  'Вариант оплаты': 'payment_type', 'Соглашение Статус': 'agreement_status'}
    df_terms = df_terms.rename(columns=rename_map)
    df_terms = df_terms.loc[:, ~df_terms.columns.duplicated()].copy()
    
    df_terms['Номер_clean'] = df_terms['Договор_raw'].apply(extract_contract_number_cached)
    df_terms = df_terms[df_terms['Номер_clean'].notna()].copy()
    df_terms['valid_from'] = pd.to_datetime(df_terms['valid_from'], dayfirst=True, errors='coerce')
    df_terms['valid_until'] = pd.to_datetime(df_terms['valid_until'], dayfirst=True, errors='coerce')
    df_terms['Поставщик'] = df_terms['Поставщик'].astype(str)
    df_terms['Номер_clean'] = df_terms['Номер_clean'].astype(str)
    df_terms = df_terms.sort_values(['Поставщик', 'Номер_clean', 'valid_from'], ascending=[True, True, False])
    df_terms = df_terms.drop_duplicates(subset=['Поставщик', 'Номер_clean'], keep='first')
    
    df_terms['variants'] = df_terms['Соглашение_raw'].apply(parse_payment_terms)
    df_terms['Наименование_raw'] = df_terms['Соглашение_raw']
    
    df_pps = load_and_clean_pps(pps_path)
    df_postings = pd.read_excel(postings_path)
    df_postings['Период'] = pd.to_datetime(df_postings['Период'], dayfirst=True, errors='coerce')
    df_postings['Аналитика_clean'] = df_postings['Аналитика Дт'].apply(extract_contract_number_cached)
    df_postings = df_postings[df_postings['Аналитика_clean'].notna() | df_postings['Аналитика Дт'].isna()].copy()
    df_postings['Контрагент'] = df_postings['Аналитика Дт'].apply(extract_contractor)
    df_postings['Дебет'] = pd.to_numeric(df_postings['Дебет'], errors='coerce').fillna(0)
    
    pps_goods = df_pps[df_pps['Вид операции'] == 'Товары']
    merged = df_postings.merge(pps_goods, left_on='Аналитика_clean', right_on='Поступление_clean', how='inner', suffixes=('', '_pps'))
    merged = merged.merge(df_terms, left_on=['Договор_clean', 'Контрагент'], right_on=['Номер_clean', 'Поставщик'], how='left')
    merged = merged.sort_values(['Аналитика_clean', 'Дебет', 'Период', 'valid_from'], ascending=[True, True, True, False])
    merged = merged.drop_duplicates(subset=['Аналитика_clean', 'Дебет', 'Период'], keep='first')
    
    if 'Документ' in merged.columns:
        fruit_map = merged.groupby('Поступление_clean')['Документ'].apply(
            lambda x: any(('Свежие' in str(v)) for v in x if pd.notna(v))).reset_index(name='is_fruit_veg')
        merged = merged.merge(fruit_map, on='Поступление_clean', how='left')
        merged['is_fruit_veg'] = merged['is_fruit_veg'].fillna(False)
    else:
        merged['is_fruit_veg'] = False
    
    merged['is_advance'] = merged['variants'].apply(lambda v: v[0].get('is_advance', False) if isinstance(v, list) and v else True)
    merged['days'] = merged['variants'].apply(lambda v: v[0].get('days') if isinstance(v, list) and v else None)
    merged['day_type'] = merged['variants'].apply(lambda v: v[0].get('day_type') if isinstance(v, list) and v else None)
    
    if mapping_path:
        df_map = pd.read_excel(mapping_path)
        df_map = df_map.rename(columns={'КА': 'Контрагент', 'Тип': 'Тип'})
        df_map['Контрагент'] = df_map['Контрагент'].astype(str).str.strip()
        merged = merged.merge(df_map, on='Контрагент', how='left')
        merged['contractor_type'] = merged['Тип'].fillna('не найдено')
    
    merged = merged[merged['is_advance'] == False].copy()
    merged = merged[merged['days'].notna()].copy()
    
    merged['planned_date'] = merged.apply(calc_planned_date, axis=1)
    no_pps = merged['Дата ППС'].isna()
    merged['payment_on_time'] = None
    merged.loc[~no_pps, 'payment_on_time'] = merged.loc[~no_pps, 'Период'] <= merged.loc[~no_pps, 'planned_date']
    merged['early_payment'] = merged['Период'] < merged['Дата ППС']
    
    late_docs = merged[merged['payment_on_time'] == False].groupby('Поступление_raw').agg(
        organization=('Контрагент', 'first'), total_debit=('Дебет', 'sum')).reset_index()
    late_docs['late_docs'] = 1
    late_docs['late_amount'] = late_docs['total_debit']
    late_docs = late_docs.sort_values('late_amount', ascending=False).head(20)
    
    late_only = merged[merged['payment_on_time'] == False].copy()
    late_dist = {'0-5 дней': 0, '5-10 дней': 0, '10+ дней': 0}
    if not late_only.empty:
        late_only['days_late'] = (late_only['Период'] - late_only['planned_date']).dt.days
        late_dist['0-5 дней'] = int((late_only['days_late'] < 5).sum())
        late_dist['5-10 дней'] = int(((late_only['days_late'] >= 5) & (late_only['days_late'] < 10)).sum())
        late_dist['10+ дней'] = int((late_only['days_late'] >= 10).sum())
    
    goods = len(df_postings[df_postings['Аналитика_clean'].isin(pps_goods['Поступление_clean'])])
    unmatched = len(df_postings) - goods
    total = float(merged['Дебет'].sum())
    late_amt = float(merged[merged['payment_on_time'] == False]['Дебет'].sum())
    
    data = {
        'generated_at': datetime.datetime.now().strftime('%d.%m.%Y %H:%M'),
        'kpi': {
            'total_documents': len(merged.groupby('Поступление_raw')),
            'total_amount': total,
            'late_documents': int(merged[merged['payment_on_time'] == False]['Поступление_raw'].nunique()),
            'late_amount': late_amt,
            'late_pct': round(late_amt / total * 100, 1) if total > 0 else 0,
            'coverage': round(len(merged) / len(df_postings) * 100, 1) if len(df_postings) > 0 else 0,
            'early_documents': int(merged['early_payment'].sum())
        },
        'late_distribution': late_dist,
        'top_suppliers': late_docs[['organization', 'late_docs', 'late_amount']].rename(
            columns={'organization': 'name', 'late_docs': 'count', 'late_amount': 'amount'}).to_dict('records'),
        'operations': {'Товары': goods, 'Без ППС': unmatched},
        'quality': {
            'contracts': round(merged['Договор_clean'].notna().mean() * 100, 1),
            'pps_dates': round(merged['Дата ППС'].notna().mean() * 100, 1),
            'terms': round(merged['days'].notna().mean() * 100, 1)
        }
    }
    
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Сохранено: {output_path}")
    return data

if __name__ == '__main__':
    import sys
    if len(sys.argv) >= 4:
        process_data(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
