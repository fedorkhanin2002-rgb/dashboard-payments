# config.py
import datetime

FIXED_RUSSIAN_HOLIDAYS = [
    (1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (1, 7), (1, 8),
    (2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4),
]

TRANSFERS = {
    2026: [datetime.date(2026, 3, 9)]
}

def get_russian_holidays_for_year(year):
    holidays = []
    for month, day in FIXED_RUSSIAN_HOLIDAYS:
        holidays.append(datetime.date(year, month, day))
    if year in TRANSFERS:
        holidays.extend(TRANSFERS[year])
    return sorted(list(set(holidays)))

def get_business_day_offset(year):
    from pandas.tseries.offsets import CustomBusinessDay
    return CustomBusinessDay(holidays=get_russian_holidays_for_year(year))
