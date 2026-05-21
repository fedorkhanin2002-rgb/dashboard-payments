import pandas as pd
from processing import enrich_with_full_history

def test_enrich_with_full_history():
    docs = pd.DataFrame({
        'document': ['A', 'B'],
        'has_late': [True, False],
        'total_debit': [100, 200],
        'late_amount': [50, 0]
    })
    # Здесь нужно замокать process_merged_data, но для простоты можно создать фиктивные данные
    # и проверить, что обогащение прошло корректно.