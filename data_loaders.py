# data_loaders.py
import pandas as pd
import streamlit as st
from parsers import (
    extract_contract_number_cached,
    extract_document_number_cached,
    parse_payment_terms,
    extract_base_contract_number
)

# ---------- ОБНОВЛЁННАЯ ФУНКЦИЯ ЗАГРУЗКИ (единственная) ----------

@st.cache_data
def load_and_clean_postings(uploaded_file) -> tuple[pd.DataFrame, pd.DataFrame]:
    df = pd.read_excel(uploaded_file)
    if 'Дебет' not in df.columns:
        st.error("В файле отчёта по проводкам отсутствует столбец 'Дебет'.")
        st.stop()
    if 'Аналитика Дт' not in df.columns:
        st.error("В файле отчёта по проводкам отсутствует столбец 'Аналитика Дт'.")
        st.stop()

    df['Период'] = pd.to_datetime(df['Период'], dayfirst=True, errors='coerce')
    df['Аналитика_clean'] = df['Аналитика Дт'].apply(extract_document_number_cached)

    lost_mask = df['Аналитика_clean'].isna() & df['Аналитика Дт'].notna()
    lost_df = df[lost_mask].copy()
    clean_df = df[~lost_mask].copy()

    return clean_df[['Период', 'Аналитика_clean', 'Дебет', 'Документ', 'Аналитика Дт']], lost_df




@st.cache_data
def load_and_clean_terms(uploaded_file, variants_file=None):
    df = pd.read_excel(uploaded_file)
    df = df.rename(columns={'Номер': 'Номер_raw', 'Наименование': 'Наименование_raw'})
    if 'Действует с' in df.columns:
        df['valid_from'] = pd.to_datetime(df['Действует с'], dayfirst=True, errors='coerce')
        df = df[df['Дата ППС'].notna()].copy()
    else:
        df['valid_from'] = pd.NaT
    if 'Действует по' in df.columns:
        df['valid_until'] = pd.to_datetime(df['Действует по'], dayfirst=True, errors='coerce')
    else:
        df['valid_until'] = pd.NaT

    df['Номер_clean'] = df['Номер_raw'].apply(extract_contract_number_cached)
    df['Базовый_номер'] = df['Номер_raw'].apply(extract_base_contract_number)
    df = df[df['Номер_clean'].notna()].copy()
    df['variants'] = df['Наименование_raw'].apply(parse_payment_terms)

    if variants_file is not None:
        variants_df = pd.read_excel(variants_file)
        lookup = build_advance_lookup(variants_df)
        df = enrich_terms_with_advance(df, lookup)

    # Дедупликация: оставляем только одну запись на базовый номер – с самой поздней датой начала
    df = df.sort_values(['Поставщик', 'Номер_clean', 'valid_from'], ascending=[True, True, False])
    df_latest = df.drop_duplicates(subset=['Поставщик', 'Номер_clean'], keep='first').copy()

    return df[['Номер_clean', 'valid_from', 'valid_until', 'variants', 'Наименование_raw']]

# ---------- ОСТАЛЬНЫЕ ЗАГРУЗЧИКИ ----------
@st.cache_data
def load_and_clean_pps(uploaded_file) -> pd.DataFrame:
    df = pd.read_excel(uploaded_file)
    required_cols = ['Поступление (акт, накладная, УПД)', 'Вид операции', 'Контрагент', 'Договор', 'Дата ППС']
    df = df[required_cols].copy()
    df['Поступление_raw'] = df['Поступление (акт, накладная, УПД)']
    df['Поступление_clean'] = df['Поступление (акт, накладная, УПД)'].apply(extract_document_number_cached)
    df = df[df['Поступление_clean'].notna()].copy()
    df['Договор_clean'] = df['Договор'].apply(extract_contract_number_cached)
    df['Дата ППС'] = pd.to_datetime(df['Дата ППС'], dayfirst=True, errors='coerce')
    return df[['Поступление_clean', 'Вид операции', 'Контрагент', 'Договор_clean', 'Дата ППС', 'Поступление_raw']]




# data_loaders.py (новая версия функции)
def load_and_clean_payment_variants(uploaded_file) -> pd.DataFrame:
    df = pd.read_excel(uploaded_file)

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [' '.join(col).strip() for col in df.columns]

    rename_map = {
        'Контрагент': 'Поставщик',
        'Договор': 'Договор_raw',
        'Соглашение': 'Соглашение_raw',
        'Соглашение Дата начала действия': 'valid_from',
        'Соглашение Дата окончания действия': 'valid_until',
        'Вариант оплаты': 'payment_type',
        'Соглашение Статус': 'agreement_status'
    }
    df = df.rename(columns=rename_map)

    # Защита от дублирования имён колонок
    df = df.loc[:, ~df.columns.duplicated()].copy()

    required = ['Договор_raw', 'Соглашение_raw', 'valid_from', 'Поставщик']
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise KeyError(f"В файле отсутствуют колонки: {missing}. Проверьте названия столбцов.")

    df['Номер_clean'] = df['Договор_raw'].apply(extract_contract_number_cached)
    df = df[df['Номер_clean'].notna()].copy()

    df['valid_from'] = pd.to_datetime(df['valid_from'], dayfirst=True, errors='coerce')
    df['valid_until'] = pd.to_datetime(df['valid_until'], dayfirst=True, errors='coerce')

    df['Поставщик'] = df['Поставщик'].astype(str)
    df['Номер_clean'] = df['Номер_clean'].astype(str)

    df = df.sort_values(['Поставщик', 'Номер_clean', 'valid_from'], ascending=[True, True, False])
    df_latest = df.drop_duplicates(subset=['Поставщик', 'Номер_clean'], keep='first').copy()

    def parse_and_flag(row):
        text = row['Соглашение_raw']
        variants = parse_payment_terms(text)

        # Для каждого варианта переопределяем is_advance с учётом payment_type
        pay_type = str(row['payment_type']).lower() if pd.notna(row['payment_type']) else ''
        for var in variants:
            percent = var.get('percent')
            if percent == '100':
                # Аванс только если вариант оплаты НЕ "после отгрузки"
                var['is_advance'] = 'после отгрузки' not in pay_type
            else:
                # Не 100% или процент отсутствует – всегда аванс
                var['is_advance'] = True
        return variants

    df_latest['variants'] = df_latest.apply(parse_and_flag, axis=1)
    df_latest['Наименование_raw'] = df_latest['Соглашение_raw']

    return df_latest[['Номер_clean', 'Поставщик', 'valid_from', 'valid_until','variants', 'Наименование_raw', 'agreement_status']]

@st.cache_data
def load_contractor_mapping(uploaded_file) -> pd.DataFrame:
    df = pd.read_excel(uploaded_file)
    df = df.rename(columns={'КА': 'Контрагент', 'Тип': 'Тип'})
    df['Контрагент'] = df['Контрагент'].astype(str).str.strip()
    df['Тип'] = df['Тип'].astype(str).str.strip()
    return df