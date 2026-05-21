from parsers import extract_contract_number_cached

def test_extract_contract_number_gt():
    assert extract_contract_number_cached("GT123/45 от 01.01.2024") == "GT123/45"
    assert extract_contract_number_cached("Договор ГТ-789 поставки") == "ГТ-789"

def test_extract_contract_number_with_number_sign():
    assert extract_contract_number_cached("№ 456/23 от 10.05.2023") == "456/23"

def test_extract_contract_number_without_keywords():
    assert extract_contract_number_cached("ABC-123 от 01.02.2024") == "ABC-123"

def test_extract_contract_number_fallback():
    assert extract_contract_number_cached("Основной договор поставки 2023") == "2023"

def test_extract_contract_number_stop_words():
    # "Договор" в стоп-словах, должно вернуть что-то другое или None
    assert extract_contract_number_cached("Договор поставки") is None