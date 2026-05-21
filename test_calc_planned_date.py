import pandas as pd
from pandas.tseries.offsets import BDay
from processing import _calc_planned_date

def test_calc_planned_date_calendar():
    row = pd.Series({'Дата ППС': pd.Timestamp('2024-01-10'), 'days': 5, 'day_type': 'кд'})
    expected = pd.Timestamp('2024-01-15')
    assert _calc_planned_date(row) == expected

def test_calc_planned_date_business():
    row = pd.Series({'Дата ППС': pd.Timestamp('2024-01-10'), 'days': 2, 'day_type': 'бд'})
    # 10.01.2024 среда, +2 б.д. = 12.01.2024 пятница
    expected = pd.Timestamp('2024-01-12')
    assert _calc_planned_date(row) == expected

def test_calc_planned_date_nat():
    row = pd.Series({'Дата ППС': pd.NaT, 'days': 5, 'day_type': 'кд'})
    assert pd.isna(_calc_planned_date(row))