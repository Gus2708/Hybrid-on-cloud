import pytest
import responses
import json
from supabase_rest import upsert_batch_rest, get_row_count_rest

@responses.activate
def test_upsert_batch_rest_success():
    # Mocking the REST_URL and ANON_KEY if not set
    import supabase_rest
    supabase_rest.REST_URL = "https://example.supabase.co"
    supabase_rest.ANON_KEY = "test-key"
    
    url = "https://example.supabase.co/rest/v1/productos?on_conflict=codigo_interno"
    responses.add(responses.POST, url, status=201)
    
    rows = [{"codigo_interno": "1", "descripcion": "TEST"}]
    result = upsert_batch_rest(rows)
    
    assert result is True
    assert len(responses.calls) == 1
    # Check payload
    sent_payload = json.loads(responses.calls[0].request.body)
    assert sent_payload[0]["codigo_interno"] == "1"

from unittest.mock import MagicMock

def test_get_row_count_rest(mocker):
    import supabase_rest
    supabase_rest.REST_URL = "https://example.supabase.co"
    supabase_rest.ANON_KEY = "test-key"
    
    mock_resp = MagicMock()
    mock_resp.getheader.return_value = "0-0/100"
    mock_resp.__enter__.return_value = mock_resp
    mocker.patch("urllib.request.urlopen", return_value=mock_resp)
    
    count = get_row_count_rest()
    assert count == 100


@responses.activate
def test_upsert_batch_rest_preserves_referencia_and_empty_string(tmp_path, monkeypatch):
    import supabase_rest
    from sync import _load_csv

    monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
    monkeypatch.setattr(supabase_rest, "ANON_KEY", "test-key")

    url = "https://example.supabase.co/rest/v1/productos?on_conflict=codigo_interno"
    responses.add(responses.POST, url, status=201)

    csv_file = tmp_path / "maestro.csv"
    csv_file.write_text(
        "CODIGO_INTERNO,DESCRIPCION,UNIDAD,CODIGO_BARRAS,REFERENCIA,COSTO,PRECIO_VENTA,EXISTENCIA\n"
        "01001,DESAGUE GRIVEN,UND,A367-SD-10DR,  A367-SD-10DR  ,5.0,8.0,4.0\n"
        "01002,TUBO PVC,UND,SIN_CODIGO,,2.0,3.5,10.0\n",
        encoding="utf-8-sig",
    )

    rows = _load_csv(str(csv_file))
    rows.append({"codigo_interno": "01003", "descripcion": "SIN CAMPO REF"})

    assert upsert_batch_rest(rows) is True
    assert len(responses.calls) == 1

    sent_payload = json.loads(responses.calls[0].request.body)
    expected_keys = {
        "codigo_interno",
        "descripcion",
        "unidad",
        "codigo_barras",
        "referencia",
        "costo",
        "precio_venta",
        "existencia",
    }
    assert [set(item.keys()) for item in sent_payload] == [expected_keys] * 3
    assert sent_payload[0]["referencia"] == "A367-SD-10DR"
    assert sent_payload[1]["referencia"] == ""
    assert sent_payload[2]["referencia"] == ""
