from parsers import extract_document_number_cached

def test_extract_document_number_standard():
    assert extract_document_number_cached("Накладная ТН123 от 01.01.2024") == "ТН123"
    assert extract_document_number_cached("УПД AB12-3456 от 01.01.2024") == "AB12-3456"

def test_extract_document_number_fallback():
    assert extract_document_number_cached("Документ без номера") is None