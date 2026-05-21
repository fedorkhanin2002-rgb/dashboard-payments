import pandas as pd
from processing import _agg_document

def test_agg_document_with_late():
    df = pd.DataFrame({
        'Контрагент': ['ООО Ромашка', 'ООО Ромашка'],
        'Дебет': [1000, 2000],
        'payment_on_time': [True, False],
        'early_payment': [False, False],
        'is_fruit_veg': [False, False],
        'Период': [pd.Timestamp('2024-01-10'), pd.Timestamp('2024-01-20')],
        'planned_date': [pd.Timestamp('2024-01-09'), pd.Timestamp('2024-01-15')]
    })
    df.name = 'Накладная 123'
    result = _agg_document(df)
    assert result['total_debit'] == 3000
    assert result['late_amount'] == 2000
    assert result['has_late'] is True
    assert result['avg_late_days'] == 5.0   # 20 - 15 = 5