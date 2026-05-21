# streamlit.py

import streamlit as st
import pandas as pd
import plotly.express as px
from io import BytesIO
from parsers import extract_payment_order_number

from data_loaders import load_and_clean_payment_variants, load_and_clean_pps, load_and_clean_postings, load_contractor_mapping
from processing import process_merged_data, enrich_with_full_history
from integrity_checks import run_integrity_checks


def format_currency(amount):
    if amount >= 1_000_000:
        return f"{amount/1_000_000:.1f} млн ₽"
    elif amount >= 1_000:
        return f"{amount/1_000:.1f} тыс. ₽"
    else:
        return f"{amount:.0f} ₽"


st.set_page_config(page_title="Своевременность платежей", layout="wide")

st.markdown("""
<style>
    .kpi-card {
        background-color: #ffffff;
        border-radius: 12px;
        padding: 20px 10px;
        box-shadow: 0 4px 8px rgba(0,0,0,0.05);
        text-align: center;
        border: 1px solid #f0f0f0;
    }
    .kpi-value {
        font-size: 32px;
        font-weight: 700;
        color: #1e3a5f;
        line-height: 1.2;
    }
    .kpi-label {
        font-size: 14px;
        color: #6c757d;
        margin-top: 8px;
    }
</style>
""", unsafe_allow_html=True)

st.sidebar.header("📂 Загрузка исходных файлов")
file_terms = st.sidebar.file_uploader("Варианты оплаты поставщиков (xlsx)", type="xlsx", key="terms")
file_pps = st.sidebar.file_uploader("Дата ППС (xlsx)", type="xlsx", key="pps")
file_postings = st.sidebar.file_uploader("Отчет по проводкам (xlsx)", type="xlsx", key="postings")

# ----- НОВОЕ: загрузка маппинга типов контрагентов -----
file_mapping = st.sidebar.file_uploader("Типы контрагентов (xlsx)", type="xlsx", key="mapping")

# Фильтр по дате
start_date = end_date = None
if file_postings is not None:
    df_postings_preview = pd.read_excel(file_postings)
    df_postings_preview['Период'] = pd.to_datetime(df_postings_preview['Период'], dayfirst=True, errors='coerce')
    min_date = df_postings_preview['Период'].min().date()
    max_date = df_postings_preview['Период'].max().date()
    st.sidebar.subheader("📅 Фильтр по дате")
    col1, col2 = st.sidebar.columns(2)
    with col1:
        start_date = st.date_input("Начало периода", value=min_date, min_value=min_date, max_value=max_date)
    with col2:
        end_date = st.date_input("Конец периода", value=max_date, min_value=min_date, max_value=max_date)

use_full_history = st.sidebar.checkbox("Учитывать полную историю для просроченных документов", value=True)

# ---------- Кнопка обработки ----------
if st.sidebar.button("🚀 Обработать и построить дашборд"):
    st.cache_data.clear()
    if not (file_terms and file_pps and file_postings):
        st.sidebar.error("Пожалуйста, загрузите все три обязательных файла.")
    else:
        with st.spinner("Загрузка и очистка данных..."):
            # Загрузка основных данных
            df_terms = load_and_clean_payment_variants(file_terms)
            df_pps = load_and_clean_pps(file_pps)
            df_postings_full, lost_postings = load_and_clean_postings(file_postings)

            def extract_contractor_from_analytics(text):
                """Извлекает контрагента из поля 'Аналитика Дт' (вторая строка)"""
                if isinstance(text, str):
                    lines = text.split('\n')
                    if len(lines) >= 2:
                        return lines[1].strip()
                return 'Не определён'

            # ---- ВРЕМЕННО ДОБАВЛЯЕМ КОЛОНКУ 'Контрагент' В df_postings_full ----
            df_postings_full['Контрагент'] = df_postings_full['Аналитика Дт'].apply(extract_contractor_from_analytics)
            
            # ----- НОВОЕ: загрузка маппинга (если есть) -----
            if file_mapping:
                df_mapping = load_contractor_mapping(file_mapping)
                # Контроль целостности: какие контрагенты из проводок отсутствуют в маппинге
                contractors_from_postings = set(df_postings_full['Контрагент'].dropna().unique())
                contractors_from_mapping = set(df_mapping['Контрагент'].unique())
                missing_contractors = contractors_from_postings - contractors_from_mapping
                
                # Сумма проводок по недостающим контрагентам
                missing_postings = df_postings_full[df_postings_full['Контрагент'].isin(missing_contractors)]
                total_missing_sum = missing_postings['Дебет'].sum()
                total_postings_sum = df_postings_full['Дебет'].sum()
                missing_pct = (total_missing_sum / total_postings_sum * 100) if total_postings_sum else 0
                
                # Выводим блок в боковой панели
                st.sidebar.markdown("---")
                with st.sidebar.expander("🔍 Целостность типов контрагентов"):
                    st.metric("Контрагентов в проводках", len(contractors_from_postings))
                    st.metric("Найдено в файле типов", len(contractors_from_mapping.intersection(contractors_from_postings)))
                    st.metric("Не найдено", len(missing_contractors))
                    if missing_contractors:
                        st.warning(f"Сумма проводок по недостающим контрагентам: **{format_currency(total_missing_sum)}** ({missing_pct:.1f}% от всех проводок)")
                        with st.expander("📋 Список недостающих контрагентов"):
                            df_missing = pd.DataFrame(sorted(missing_contractors), columns=['Контрагент'])
                            st.dataframe(df_missing, use_container_width=True, height=300)
                            st.download_button(
                                label="Скачать список",
                                data=df_missing.to_csv(index=False).encode('utf-8'),
                                file_name="missing_contractors.csv",
                                mime="text/csv"
                            )
                    else:
                        st.success("✅ Все контрагенты из проводок присутствуют в файле типов")
            else:
                df_mapping = None
            
            # Потерянные аналитики (как было)
            if not lost_postings.empty:
                n_lost = len(lost_postings)
                sum_lost = lost_postings['Дебет'].sum()
                if sum_lost >= 1_000_000:
                    sum_str = f"{sum_lost/1_000_000:.2f} млн ₽"
                elif sum_lost >= 1_000:
                    sum_str = f"{sum_lost/1_000:.1f} тыс. ₽"
                else:
                    sum_str = f"{sum_lost:,.2f} ₽"
                st.warning(
                    f"⚠️ Отсутствует номер документа (Поступление, акт, накладная) "
                    f"для **{n_lost}** строк общей суммой **{sum_str}**.\n"
                    f"Эти проводки исключены из анализа."
                )
                with st.expander("🔎 Посмотреть проблемные строки"):
                    st.dataframe(lost_postings[['Период', 'Аналитика Дт', 'Дебет', 'Документ']])

            # Фильтр по выбранному периоду
            mask_period = (df_postings_full['Период'].dt.date >= start_date) & (df_postings_full['Период'].dt.date <= end_date)
            df_postings_period = df_postings_full[mask_period].copy()
            if df_postings_period.empty:
                st.error("Нет проводок в выбранном диапазоне дат.")
                st.stop()

            # ----- НОВОЕ: передаём df_mapping в process_merged_data -----
            result = process_merged_data(df_terms, df_pps, df_postings_period, df_mapping)

            if result is None:
                st.warning("После объединения и фильтрации авансов не осталось данных для анализа.")
                st.stop()

            # ----- НОВОЕ: мультиселект для фильтрации по типу контрагента (если маппинг загружен) -----
            if df_mapping is not None and 'contractor_type' in result.exploded_df.columns:
                all_types = sorted(result.exploded_df['contractor_type'].unique())
                selected_types = st.sidebar.multiselect(
                    "🏷️ Тип контрагента (фильтр для всего дашборда)",
                    options=all_types,
                    default=all_types,
                    help="Выберите один или несколько типов. Анализ ограничится только этими контрагентами."
                )
                # Применяем фильтр к exploded_df и documents_df
                filtered_exploded = result.exploded_df[result.exploded_df['contractor_type'].isin(selected_types)]
                # Для documents_df: оставляем только документы, у которых есть проводки в отфильтрованном exploded_df
                docs_mask = result.documents_df['document'].isin(filtered_exploded['Поступление_raw'].unique())
                filtered_documents = result.documents_df[docs_mask].copy()
                
                # Если фильтр не выбран (пустой список) – показываем предупреждение
                if not selected_types:
                    st.sidebar.warning("Фильтр по типу пуст. Ничего не отображается.")
                    st.stop()
                # Показываем информационный баннер
                if len(selected_types) < len(all_types):
                    st.info(f"🏷️ Показаны только контрагенты типов: {', '.join(selected_types)}")
            else:
                # Если маппинга нет – используем исходные датафреймы
                filtered_exploded = result.exploded_df
                filtered_documents = result.documents_df
                selected_types = None

            # Дополнительный контроль: если после фильтрации exploded_df пуст
            if filtered_exploded.empty:
                st.warning("⚠️ Нет проводок для выбранных типов контрагентов. Измените фильтр.")
                st.stop()

            # ----- Заменяем result.exploded_df и result.documents_df на отфильтрованные для дальнейшего отображения -----
            result.exploded_df = filtered_exploded
            result.documents_df = filtered_documents

            # Контроль целостности (стандартный, из предыдущей версии)
            integrity_report = run_integrity_checks(
                result=result,
                df_terms=df_terms,
                df_pps=df_pps,
                df_postings_period=df_postings_period,
                df_postings_full_clean=df_postings_full,
                lost_postings_df=lost_postings
            )

            # Обогащение полной историей при необходимости
            if use_full_history:
                result.documents_df = enrich_with_full_history(
                    result.documents_df, df_postings_full, df_pps, df_terms
                )
        
        # ---------- ОТОБРАЖЕНИЕ ДАШБОРДА (без изменений, но с использованием result.exploded_df и result.documents_df) ----------
        period_str = f"{start_date.strftime('%d.%m.%Y')} - {end_date.strftime('%d.%m.%Y')}"
        st.title(f"📊 Своевременность платежей")
        st.caption(f"Анализируемый период: **{period_str}**")

        exploded_df = result.exploded_df
        docs_df = result.documents_df
        full_df = result.merged_before_filter


        # Расчёт базовых показателей
        total_goods_rows = len(full_df)            # все строки до фильтрации авансов (включая авансы)
        valid_pps = exploded_df['Дата ППС'].notna()
        late_rows = exploded_df.loc[valid_pps, 'payment_on_time'].eq(False).sum()
        total_amount = exploded_df['Дебет'].sum()
        #late_amount = exploded_df.loc[valid_pps & (exploded_df['payment_on_time'] == False), 'Дебет'].sum()
        late_amount = docs_df[docs_df['has_late']]['total_debit'].sum()
        if late_rows > 0:
            avg_late_days = (exploded_df.loc[valid_pps & (exploded_df['payment_on_time'] == False), 'Период'] -
                             exploded_df.loc[valid_pps & (exploded_df['payment_on_time'] == False), 'planned_date']).dt.days.mean()
        else:
            avg_late_days = 0.0
        late_rows_pct = (late_rows / len(exploded_df) * 100) if len(exploded_df) > 0 else 0

        # Платёжные поручения ТОЛЬКО из постоплатных проводок (как было раньше)
        payment_orders_count = exploded_df['Документ'].apply(extract_payment_order_number).nunique()

        # Карточки KPI (7 штук в одной строке)
        kpi_cols = st.columns(7)
        kpis = [
            ("🧾 Платёжных поручений", payment_orders_count),
            ("📋 Проводок (всего)", total_goods_rows),
            ("⚠️ Просрочено", late_rows),
            ("📊 Доля просрочек", f"{late_rows_pct:.1f}%"),
            ("💰 Общая сумма", format_currency(total_amount)),
            ("💸 Сумма просрочек", format_currency(late_amount)),
            ("⏳ Средняя просрочка", f"{avg_late_days:.1f} дн.")
        ]
        for col, (label, value) in zip(kpi_cols, kpis):
            with col:
                st.markdown(f"""
                <div class="kpi-card">
                    <div class="kpi-value">{value}</div>
                    <div class="kpi-label">{label}</div>
                </div>
                """, unsafe_allow_html=True)

        st.markdown("---")

        # ========== БЛОК 1: Общая сводка по типам из ППС ==========
        st.subheader("📊 Распределение всех проводок по категориям (из ППС)")

        # Полный список проводок
        full_all = pd.concat([df_postings_full, lost_postings], ignore_index=True)

        # Присоединяем тип операции из ППС (все строки)
        full_with_pps = full_all.merge(
            df_pps[['Поступление_clean', 'Вид операции']],
            left_on='Аналитика_clean',
            right_on='Поступление_clean',
            how='left'
        )
        full_with_pps['op_type'] = full_with_pps['Вид операции'].fillna('Без ППС')

        # Признак товарной ППС (для анализа своевременности)
        pps_goods = df_pps[df_pps['Вид операции'] == 'Товары']
        matched_clean = pps_goods['Поступление_clean'].dropna().unique()
        full_with_pps['has_pps'] = full_with_pps['Аналитика_clean'].isin(matched_clean)

        # Общая сводка по трём категориям: Товары, Услуги, Без ППС
        goods_total = (full_with_pps['op_type'] == 'Товары').sum()
        services_total = (full_with_pps['op_type'] == 'Услуги').sum()
        no_pps_total = (full_with_pps['op_type'] == 'Без ППС').sum()
        unrecognized_total = (~full_with_pps['has_pps']).sum()

        col_a, col_b, col_c, col_d = st.columns(4)
        col_a.metric("Всего проводок в файле", len(full_with_pps))
        col_b.metric("🏭 Товары", f"{goods_total}",
                     help=f"Из них без даты ППС: {((full_with_pps['op_type'] == 'Товары') & ~full_with_pps['has_pps']).sum()}")
        col_c.metric("🛠️ Услуги", f"{services_total}",
                     help=f"Из них без даты ППС: {((full_with_pps['op_type'] == 'Услуги') & ~full_with_pps['has_pps']).sum()}")
        col_d.metric("❓ Без ППС (нераспознано)", f"{no_pps_total}",
                     help=f"Всего без товарной ППС: {unrecognized_total}")

        # ========== БЛОК 2: Детализация по всем типам операций ==========
        st.subheader("📋 Детализация по типам операций (из ППС)")

        op_summary = full_with_pps.groupby('op_type').agg(
            Количество=('op_type', 'size'),
            Сумма=('Дебет', 'sum'),
            Без_даты_ППС=('has_pps', lambda x: (~x).sum())
        ).reset_index().sort_values('Количество', ascending=False)

        unique_types = op_summary['op_type'].nunique()
        st.caption(f"Уникальных типов операций в справочнике ППС: **{unique_types}**")

        st.dataframe(
            op_summary.rename(columns={
                'op_type': 'Тип операции',
                'Без_даты_ППС': 'Из них без товарной ППС'
            }),
            column_config={
                'Сумма': st.column_config.NumberColumn(format="%.2f ₽"),
                'Из них без товарной ППС': st.column_config.NumberColumn()
            },
            use_container_width=True,
        )
        st.caption("Проводки с типом «Без ППС» не найдены в справочнике ППС. "
                   "Товарные проводки без товарной ППС не участвуют в анализе своевременности.")


        st.subheader("🛡️ Контроль целостности данных")

        col1, col2, col3 = st.columns(3)
        ic = integrity_report.checks
        col1.metric("Исходное кол-во проводок", f"{ic['initial_rows']}")
        col2.metric("После объединения всех файлов", f"{ic['rows_after_all_joins']}")
        col3.metric("Сохранено строк", f"{ic['pct_kept_after_joins']:.1f}%")

        st.markdown("---")
        if integrity_report.errors:
            for err in integrity_report.errors:
                st.error(err)
        else:
            st.success("✅ Сумма дебета и количество строк не пострадали при объединении.")
        if integrity_report.warnings:
            for warn in integrity_report.warnings:
                st.warning(warn)

        # ---------- ВКЛАДКИ ----------
        tab1, tab2, tab3, tab4 = st.tabs(["📈 Обзор", "📋 Поставщики", "📄 Детали документов", "⚙️ Качество"])

        # ========== Вкладка 1: Обзор ==========
        with tab1:
            col_cov, col_amt, col_qty = st.columns(3)
            covered = len(exploded_df)
            total_period = len(df_postings_period)
            coverage_data = pd.DataFrame({
                'Статус': ['Охваченные', 'Не охваченные'],
                'Количество': [covered, total_period - covered]
            })
            fig_cov = px.pie(coverage_data, values='Количество', names='Статус',
                             title='Покрытие проводок анализом',
                             color='Статус',
                             color_discrete_map={'Охваченные': '#2ECC40', 'Не охваченные': '#AAAAAA'})
            fig_cov.update_traces(textposition='inside', textinfo='percent+label')
            col_cov.plotly_chart(fig_cov, use_container_width=True)

            pie_amt = docs_df.groupby('has_late')['total_debit'].sum().reset_index()
            pie_amt['has_late'] = pie_amt['has_late'].map({True: 'Просроченные', False: 'Своевременные'})
            fig_amt = px.pie(pie_amt, values='total_debit', names='has_late',
                             title='По сумме',
                             color='has_late',
                             color_discrete_map={'Просроченные': '#FF4136', 'Своевременные': '#2ECC40'})
            col_amt.plotly_chart(fig_amt, use_container_width=True)

            pie_qty = docs_df['has_late'].value_counts().reset_index()
            pie_qty.columns = ['has_late', 'count']
            pie_qty['has_late'] = pie_qty['has_late'].map({True: 'Просроченные', False: 'Своевременные'})
            fig_qty = px.pie(pie_qty, values='count', names='has_late',
                             title='По количеству документов',
                             color='has_late',
                             color_discrete_map={'Просроченные': '#FF4136', 'Своевременные': '#2ECC40'})
            col_qty.plotly_chart(fig_qty, use_container_width=True)

            st.subheader("Распределение просрочек по длительности")
            late_only = docs_df[docs_df['has_late']].copy()
            if not late_only.empty:
                def categorize_late_days(days):
                    if days < 5: return "0–5 дней"
                    elif days < 10: return "5–10 дней"
                    else: return "10+ дней"
                late_only['late_category'] = late_only['avg_late_days'].apply(categorize_late_days)
                cat_counts = late_only['late_category'].value_counts().reset_index()
                cat_counts.columns = ['Диапазон просрочки', 'Количество']
                order = ["0–5 дней", "5–10 дней", "10+ дней"]
                cat_counts['Диапазон просрочки'] = pd.Categorical(cat_counts['Диапазон просрочки'], categories=order, ordered=True)
                cat_counts = cat_counts.sort_values('Диапазон просрочки')
                fig_delay = px.bar(cat_counts, x='Диапазон просрочки', y='Количество',
                                   title='Просроченные документы по длительности',
                                   text='Количество', color='Количество',
                                   color_continuous_scale='Reds')
                fig_delay.update_traces(textposition='outside')
                st.plotly_chart(fig_delay, use_container_width=True)
            else:
                st.info("Нет просроченных документов.")

            st.subheader("Досрочные платежи")
            early_docs = docs_df[docs_df['is_early'] == True]
            if not early_docs.empty:
                col_early1, col_early2 = st.columns(2)
                col_early1.metric("Количество досрочных документов", len(early_docs))
                col_early2.metric("Сумма досрочных платежей", format_currency(early_docs['total_debit'].sum()))
            else:
                st.info("Нет досрочных платежей.")

        # ========== Вкладка 2: Поставщики ==========
        with tab2:
            org_stats = docs_df.groupby('organization').agg(
                total_docs=('document', 'count'),
                late_docs=('has_late', 'sum'),
                total_amount=('total_debit', 'sum'),
                late_amount=('late_amount', 'sum'),
                avg_late_days=('avg_late_days', lambda x: x[docs_df.loc[x.index, 'has_late']].mean())
            ).reset_index()
            org_stats = org_stats[org_stats['late_docs'] > 0].sort_values('late_amount', ascending=False)
            org_stats['late_docs_pct'] = (org_stats['late_docs'] / org_stats['total_docs'] * 100).round(1)
            org_stats['late_amount_pct'] = (org_stats['late_amount'] / org_stats['total_amount'] * 100).round(1)

            st.dataframe(
                org_stats.style.format({
                    'total_amount': '{:,.2f}',
                    'late_amount': '{:,.2f}',
                    'avg_late_days': '{:.1f}',
                    'late_docs_pct': '{:.1f}%',
                    'late_amount_pct': '{:.1f}%'
                }),
                column_config={
                    "organization": "Контрагент",
                    "total_docs": "Всего документов",
                    "late_docs": "Просрочено",
                    "late_docs_pct": "% просрочек",
                    "total_amount": st.column_config.NumberColumn("Общая сумма", format="%.2f ₽"),
                    "late_amount": st.column_config.NumberColumn("Сумма просрочек", format="%.2f ₽"),
                    "late_amount_pct": "% по сумме",
                    "avg_late_days": "Ср. просрочка, дн."
                },
                use_container_width=True
            )

            col_left, col_right = st.columns(2)
            late_only_sup = docs_df[docs_df['has_late']]
            with col_left:
                if not late_only_sup.empty:
                    pie_org_qty = late_only_sup['organization'].value_counts().reset_index()
                    pie_org_qty.columns = ['Контрагент', 'Количество']
                    fig_org_qty = px.pie(pie_org_qty, values='Количество', names='Контрагент',
                                         title='Просроченные документы по контрагентам')
                    st.plotly_chart(fig_org_qty, use_container_width=True)
                else:
                    st.info("Нет данных")
            with col_right:
                if not late_only_sup.empty:
                    pie_org_amt = late_only_sup.groupby('organization')['late_amount'].sum().reset_index()
                    pie_org_amt.columns = ['Контрагент', 'Сумма']
                    fig_org_amt = px.pie(pie_org_amt, values='Сумма', names='Контрагент',
                                         title='Сумма просрочек по контрагентам')
                    st.plotly_chart(fig_org_amt, use_container_width=True)
                else:
                    st.info("Нет данных")

        # ========== Вкладка 3: Детали документов ==========
        with tab3:
            st.subheader("Крупные документы (доля ≥1% от общей суммы)")
            total_amount_all = docs_df['total_debit'].sum()
            docs_with_share = docs_df.copy()
            docs_with_share['share_pct'] = (docs_with_share['total_debit'] / total_amount_all * 100).round(2)
            large_docs = docs_with_share[docs_with_share['share_pct'] >= 1].sort_values('share_pct', ascending=False)
            if not large_docs.empty:
                display_df = large_docs[['document', 'organization', 'total_debit', 'share_pct', 'has_late', 'late_amount', 'avg_late_days']].copy()
                display_df['status'] = display_df['has_late'].map({True: 'Просрочен', False: 'Своевременный'})
                st.dataframe(
                    display_df.rename(columns={
                        'document': 'Документ', 'organization': 'Контрагент', 'total_debit': 'Сумма',
                        'share_pct': 'Доля, %', 'status': 'Статус', 'late_amount': 'Просрочка',
                        'avg_late_days': 'Ср. дней'
                    }),
                    column_config={
                        'Сумма': st.column_config.NumberColumn(format="%.2f ₽"),
                        'Доля, %': st.column_config.NumberColumn(format="%.2f%%"),
                        'Просрочка': st.column_config.NumberColumn(format="%.2f ₽"),
                        'Ср. дней': st.column_config.NumberColumn(format="%.1f")
                    },
                    use_container_width=True
                )
            else:
                st.info("Нет документов с долей ≥1%.")

            st.subheader("📋 Детализация просроченных проводок")
            late_details = exploded_df[exploded_df['payment_on_time'] == False].copy()
            if not late_details.empty:
                late_details['Условие оплаты'] = late_details['days'].astype(str) + ' ' + late_details['day_type']
                late_details['days_late'] = (late_details['Период'] - late_details['planned_date']).dt.days
                display_cols = [
                    'Поступление_raw', 'Контрагент', 'Дебет', 'planned_date', 'Дата ППС', 'Период',
                    'Условие оплаты', 'days_late'
                ]
                display_df = late_details[display_cols].rename(columns={
                    'Поступление_raw': 'Документ',
                    'Контрагент': 'Контрагент',
                    'Дебет': 'Сумма, ₽',
                    'planned_date': 'Плановая дата',
                    'Дата ППС': 'Дата ППС',
                    'Период': 'Фактическая дата',
                    'days_late': 'Просрочка, дн.'
                })
                display_df = display_df.sort_values('Сумма, ₽', ascending=False)
                st.dataframe(
                    display_df,
                    column_config={
                        'Сумма, ₽': st.column_config.NumberColumn(format="%.2f"),
                        'Плановая дата': st.column_config.DateColumn(format="DD.MM.YYYY"),
                        'Фактическая дата': st.column_config.DateColumn(format="DD.MM.YYYY"),
                        'Просрочка, дн.': st.column_config.NumberColumn(format="%d")
                    },
                    use_container_width=True,
                    height=600
                )
                st.caption(f"Всего просроченных проводок: {len(late_details)}")
            else:
                st.info("Нет просроченных проводок.")

            # Проводки с неопределённым типом дней
            st.subheader("❓ Проводки с неопределённым типом дней (тип 'д')")
            unknown_days = exploded_df[exploded_df['day_type'] == 'д'].copy()
            if not unknown_days.empty:
                unknown_days['Условие оплаты (распарсенное)'] = unknown_days['days'].astype(str) + ' д (неопр.)'
                display_cols = ['Контрагент', 'Договор_clean', 'Наименование_raw', 'Условие оплаты (распарсенное)']
                st.dataframe(
                    unknown_days[display_cols].rename(columns={
                        'Контрагент': 'Контрагент',
                        'Договор_clean': 'Номер договора',
                        'Наименование_raw': 'Оригинальное условие',
                        'Условие оплаты (распарсенное)': 'Распарсенное условие'
                    }),
                    use_container_width=True,
                    height=300
                )
                st.caption(f"Всего таких проводок: {len(unknown_days)}")
            else:
                st.info("Нет проводок с неопределённым типом дней.")

            # Документы с нераспознанным договором
            st.subheader("📋 Документы с нераспознанным договором")
            no_contract_df = result.problems.get('no_contract')
            if no_contract_df is not None and not no_contract_df.empty:
                st.dataframe(
                    no_contract_df.rename(columns={
                        'Поступление_raw': 'Документ',
                        'Контрагент': 'Контрагент',
                        'Договор_clean': 'Номер договора (пусто)'
                    }),
                    use_container_width=True,
                    height=300
                )
                st.caption(f"Всего таких документов: {len(no_contract_df)}")
            else:
                st.success("✅ Все договоры распознаны.")

            # Документы с нераспознанным условием оплаты
            st.subheader("📋 Документы с нераспознанным условием оплаты")
            no_terms_df = result.problems.get('no_payment_terms')
            if no_terms_df is not None and not no_terms_df.empty:
                st.dataframe(
                    no_terms_df.rename(columns={
                        'Поступление_raw': 'Документ',
                        'Контрагент': 'Контрагент',
                        'Договор_clean': 'Номер договора',
                        'Наименование_raw': 'Оригинальное условие'
                    }),
                    use_container_width=True,
                    height=300
                )
                st.caption(f"Всего таких документов: {len(no_terms_df)}")
            else:
                st.success("✅ Все условия оплаты распознаны.")

            # Платежи по истекшим договорам
            if result.has_valid_until and not result.expired_payments.empty:
                st.subheader("⚠️ Платежи по недействующим договорам")
                st.dataframe(
                    result.expired_payments[['Поступление_raw', 'Контрагент', 'Период', 'Дебет',
                                             'Договор_clean', 'agreement_status', 'пояснение']]
                    .rename(columns={
                        'Поступление_raw': 'Документ', 'Контрагент': 'Поставщик', 'Период': 'Дата платежа',
                        'Дебет': 'Сумма', 'Договор_clean': 'Номер договора',
                        'agreement_status': 'Статус соглашения', 'пояснение': 'Пояснение'
                    }),
                    column_config={
                        'Сумма': st.column_config.NumberColumn(format="%.2f ₽"),
                        'Дата ППС': st.column_config.DateColumn(format="DD.MM.YYYY"),
                        'Дата платежа': st.column_config.DateColumn(format="DD.MM.YYYY"),
                        'Статус соглашения': st.column_config.TextColumn()
                    },
                    use_container_width=True
                )
            elif result.has_valid_until and result.expired_payments.empty:
                st.success("✅ Все платежи по действующим соглашениям.")

            with st.expander("📌 Проводки, не сопоставленные с товарными ППС"):
                lost_pps_df = integrity_report.lost_pps_details
                if lost_pps_df.empty:
                    st.success("Все проводки успешно сопоставлены с товарными ППС.")
                else:
                    goods_df = lost_pps_df[lost_pps_df['Тип документа'] == 'Товарная']
                    other_df = lost_pps_df[lost_pps_df['Тип документа'] == 'Прочая']
                    total_lost = len(lost_pps_df)
                    total_sum = lost_pps_df['Дебет'].sum()
                    st.warning(
                        f"**{total_lost}** проводок не нашли даты ППС.\n\n"
                        f"**Товарных:** {len(goods_df)} на сумму {goods_df['Дебет'].sum():,.2f} ₽. "
                        f"**Прочих:** {len(other_df)} на сумму {other_df['Дебет'].sum():,.2f} ₽."
                    )
                    if not goods_df.empty:
                        st.markdown("##### Товарные проводки без соответствия в ППС")
                        st.dataframe(
                            goods_df.rename(columns={
                                'Период': 'Дата проводки',
                                'Аналитика_clean': 'Номер документа (из аналитики)',
                                'Дебет': 'Сумма',
                                'Аналитика Дт': 'Исходная аналитика',
                                'Контрагент': 'Контрагент',
                                'Тип документа': 'Тип'
                            })[['Дата проводки', 'Контрагент', 'Номер документа (из аналитики)', 'Сумма', 'Исходная аналитика']],
                            column_config={
                                'Дата проводки': st.column_config.DateColumn(format="DD.MM.YYYY"),
                                'Сумма': st.column_config.NumberColumn(format="%.2f ₽"),
                                'Исходная аналитика': st.column_config.TextColumn(width='large')
                            },
                            use_container_width=True,
                            height=400
                        )
                    if not other_df.empty:
                        st.markdown("##### Прочие проводки (списания, ГПХ и т.п.)")
                        st.caption(f"Всего {len(other_df)} на сумму {other_df['Дебет'].sum():,.2f} ₽. "
                                   "Подробности можно посмотреть ниже.")
                        st.dataframe(
                            other_df.rename(columns={
                                'Период': 'Дата проводки',
                                'Аналитика_clean': 'Номер документа (из аналитики)',
                                'Дебет': 'Сумма',
                                'Аналитика Дт': 'Исходная аналитика'
                            })[['Дата проводки', 'Номер документа (из аналитики)', 'Сумма', 'Исходная аналитика']],
                            column_config={
                                'Дата проводки': st.column_config.DateColumn(format="DD.MM.YYYY"),
                                'Сумма': st.column_config.NumberColumn(format="%.2f ₽")
                            },
                            use_container_width=True,
                            height=300
                        )

            with st.expander("📌 Проводки без условий оплаты"):
                unmatched_terms = integrity_report.unmatched_terms_details
                if unmatched_terms.empty:
                    st.success("Для всех контрагентов и договоров найдены условия оплаты.")
                else:
                    total_unmatched = len(unmatched_terms)
                    total_sum = unmatched_terms['Общая_сумма'].sum()
                    unique_contractors = unmatched_terms['Контрагент'].nunique()
                    st.warning(
                        f"**{total_unmatched}** комбинаций контрагент-договор "
                        f"(**{unique_contractors}** уникальных контрагентов) не имеют условий оплаты.\n"
                        f"Общая сумма проводок: **{total_sum:,.2f} ₽**."
                    )
                    st.dataframe(
                        unmatched_terms.rename(columns={
                            'Контрагент': 'Контрагент',
                            'Договор_clean': 'Номер договора',
                            'Количество_проводок': 'Кол-во проводок',
                            'Общая_сумма': 'Сумма, ₽'
                        }),
                        column_config={
                            'Сумма, ₽': st.column_config.NumberColumn(format="%.2f")
                        },
                        use_container_width=True,
                        height=400
                    )

        # ========== Вкладка 4: Качество данных ==========
        with tab4:
            st.markdown("#### Качество распознавания в итоговой выборке")
            if result.exploded_df is not None and not result.exploded_df.empty:
                df = result.exploded_df

                contracts_recognized = df['Договор_clean'].notna().mean() * 100
                has_pps_date = df['Дата ППС'].notna().mean() * 100
                terms_recognized = df['days'].notna().mean() * 100
                composite = df['Наименование_raw'].str.contains(r'[;+]', na=False).mean() * 100
                undefined_day = (df['day_type'] == 'д').mean() * 100 if 'day_type' in df.columns else 0.0

                cq1, cq2, cq3 = st.columns(3)
                cq1.metric("Распознано договоров", f"{contracts_recognized:.1f}%")
                cq2.metric("Есть дата ППС", f"{has_pps_date:.1f}%")
                cq3.metric("Распознано условий", f"{terms_recognized:.1f}%")

                cq4, cq5, cq6 = st.columns(3)
                cq4.metric("Составные условия", f"{composite:.1f}%")
                cq5.metric("Неопределённый тип дней", f"{undefined_day:.1f}%")
                cq6.empty()
            else:
                st.info("Нет данных для расчёта показателей качества.")

            st.markdown("##### Ключевые показатели полноты")
            for name, key in [("Договор распознан", "contract_recognized_pct"),
                              ("Условие оплаты распознано", "terms_recognized_pct"),
                              ("Покрытие проводками", "coverage_pct")]:
                val = result.quality[key]
                st.progress(int(val), text=f"{name}: {val:.1f}%")

            with st.expander("🔍 Примеры проблемных записей"):
                if result.quality.get('problematic_contracts') and len(result.quality['problematic_contracts']) > 0:
                    st.write("**Документы с нераспознанным договором:**")
                    st.write(result.quality['problematic_contracts'][:5])
                else:
                    st.success("✅ Все договоры распознаны")
                if result.quality.get('problematic_terms') and len(result.quality['problematic_terms']) > 0:
                    st.write("**Документы с нераспознанным условием оплаты:**")
                    st.write(result.quality['problematic_terms'][:5])
                else:
                    st.success("✅ Все условия распознаны")

            if result.quality['undefined_day_type_pct'] > 20:
                st.warning("⚠️ Большой процент условий с неопределённым типом дней")

            with st.expander("📅 Проводки без даты ППС"):
                postings_no_pps_df = result.problems.get('postings_without_pps_date')
                if postings_no_pps_df is not None and not postings_no_pps_df.empty:
                    st.dataframe(
                        postings_no_pps_df.rename(columns={
                            'Период': 'Дата проводки',
                            'Аналитика_clean': 'Номер документа',
                            'Дебет': 'Сумма',
                            'Поступление_raw': 'Документ ППС',
                            'Контрагент': 'Контрагент'
                        }),
                        column_config={
                            'Сумма': st.column_config.NumberColumn(format="%.2f ₽"),
                            'Дата проводки': st.column_config.DateColumn(format="DD.MM.YYYY")
                        },
                        use_container_width=True
                    )
                    st.caption(f"Всего таких проводок: {len(postings_no_pps_df)}")
                else:
                    st.success("✅ Все проводки имеют дату ППС")

            # Расширенная диагностика (без неопределённой переменной no_pps_count)
            with st.expander("🧪 Расширенная диагностика"):
                ir = integrity_report

                if not ir.lost_postings_examples.empty:
                    st.markdown("**📌 Примеры проводок, не нашедших ППС (товары):**")
                    st.dataframe(ir.lost_postings_examples, use_container_width=True)
                else:
                    st.success("Все проводки сопоставлены с товарными ППС.")

                if not ir.advance_conflicts.empty:
                    st.warning(f"⚠️ Найдено {len(ir.advance_conflicts)} записей, где 'Оплата после отгрузки', но помечены как аванс.")
                    st.dataframe(ir.advance_conflicts[['Номер_clean', 'Поставщик', 'payment_type']], use_container_width=True)
                else:
                    st.success("Конфликтов аванса не обнаружено.")

                if ir.day_type_distribution:
                    st.markdown("**📊 Распределение типов дней в анализируемых проводках:**")
                    st.json(ir.day_type_distribution)
                    if ir.day_type_distribution.get('д', 0) > len(result.exploded_df) * 0.5:
                        st.warning("Более 50% строк с неопределённым типом дня ('д'). Возможна неполная очистка условий.")

                if ir.zero_negative_days_count > 0:
                    st.warning(f"Обнаружено {ir.zero_negative_days_count} проводок с днями отсрочки ≤ 0.")
                else:
                    st.success("Все дни отсрочки положительные.")

                if ir.agreement_status_distribution:
                    st.markdown("**📋 Статусы соглашений в справочнике:**")
                    st.json(ir.agreement_status_distribution)

        # ---------- Кнопка скачивания проблемных записей ----------
        if result.problems:
            st.sidebar.markdown("---")
            st.sidebar.subheader("📁 Проблемные записи")
            output = BytesIO()
            with pd.ExcelWriter(output, engine='openpyxl') as writer:
                for sheet_name, df_prob in result.problems.items():
                    if isinstance(df_prob, pd.DataFrame) and not df_prob.empty:
                        df_prob.to_excel(writer, sheet_name=sheet_name[:31], index=False)
            st.sidebar.download_button(
                label="📥 Скачать Excel с проблемами",
                data=output.getvalue(),
                file_name="problematic_records.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
        else:
            st.sidebar.info("Нет проблемных записей для выгрузки")