"""Tests for W2: Supabase readers using service_role key with warned anon fallback,
diagnostic key reporting (without leaking secrets), and cashier-safe widget_recargo.
"""
import importlib
import json
import sys
from unittest.mock import MagicMock

import pytest


def _make_urlopen_response(body=b"[]", status=200, headers=None):
    resp = MagicMock()
    resp.getcode.return_value = status
    resp.status = status
    resp.read.return_value = body
    resp.headers = headers or {}
    resp.getheader.side_effect = lambda k, d=None: (headers or {}).get(k, d)
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TestSupabaseRestKeyResolution:
    def test_service_key_headers_and_no_warning(self, monkeypatch, capsys):
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-public-key")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-secret-key-xyz")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        assert supabase_rest.get_active_key_type() == "service_role"

        headers_write = supabase_rest.build_write_headers()
        assert headers_write["apikey"] == "anon-public-key"
        assert headers_write["Authorization"] == "Bearer service-secret-key-xyz"
        assert headers_write["Prefer"] == "return=minimal,resolution=merge-duplicates"

        headers_read = supabase_rest.build_write_headers(extra_prefer="")
        assert headers_read["Authorization"] == "Bearer service-secret-key-xyz"
        assert "Prefer" not in headers_read

        headers_count = supabase_rest.build_write_headers(extra_prefer="count=exact")
        assert headers_count["Authorization"] == "Bearer service-secret-key-xyz"
        assert headers_count["Prefer"] == "count=exact"

        captured = capsys.readouterr()
        assert "ADVERTENCIA" not in captured.out
        assert "service-secret-key-xyz" not in captured.out

    def test_anon_fallback_warns_once_without_printing_key(self, monkeypatch, capsys):
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-secret-sample-999")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        assert supabase_rest.get_active_key_type() == "anon"

        h1 = supabase_rest.build_write_headers(extra_prefer="")
        assert h1["Authorization"] == "Bearer anon-secret-sample-999"
        first_out = capsys.readouterr().out
        assert "ADVERTENCIA" in first_out
        assert "SUPABASE_SERVICE_KEY" in first_out
        assert "anon-secret-sample-999" not in first_out

        # Second call must not duplicate the startup warning.
        h2 = supabase_rest.build_write_headers(extra_prefer="count=exact")
        assert h2["Authorization"] == "Bearer anon-secret-sample-999"
        second_out = capsys.readouterr().out
        assert second_out == ""

    def test_service_only_sets_apikey(self, monkeypatch):
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "ANON_KEY", "")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "svc-only-key")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        headers = supabase_rest.build_write_headers(extra_prefer="")
        assert headers["apikey"] == "svc-only-key"
        assert headers["Authorization"] == "Bearer svc-only-key"
        assert supabase_rest.get_active_key_type() == "service_role"


class TestAppSyncStatusReader:
    def test_sync_status_uses_service_key_and_reports_key_type(self, monkeypatch):
        import app as app_mod
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-key-app")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-key-app-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(app_mod, "_SUPABASE_COUNT_CACHE", {})
        monkeypatch.setattr(app_mod, "_COUNT_CACHE", {})

        mock_sock = MagicMock()
        mock_sock.__enter__.return_value = mock_sock
        monkeypatch.setattr("socket.create_connection", lambda *a, **kw: mock_sock)
        monkeypatch.setattr("lock_util.is_locked", lambda: False)

        seen_requests = []

        def fake_urlopen(req, timeout=None):
            seen_requests.append(req)
            return _make_urlopen_response(b"", status=200, headers={"content-range": "*/0"})

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        app_mod.app.config["TESTING"] = True
        with app_mod.app.test_client() as client:
            resp = client.get("/api/v1/sync/status?fresh=1")

        assert resp.status_code == 200
        body_text = resp.get_data(as_text=True)
        assert "service-key-app-secret" not in body_text
        assert "anon-key-app" not in body_text

        data = resp.get_json()
        assert data["supabase_key_type"] == "service_role"
        assert set(data["entities"].keys()) == {"productos", "ventas", "detalle", "clientes"}
        assert len(seen_requests) == 4
        for req in seen_requests:
            assert req.get_method() == "HEAD"
            assert req.get_header("Authorization") == "Bearer service-key-app-secret"
            assert req.get_header("Prefer") == "count=exact"

    def test_sync_status_fallback_anon_reports_anon(self, monkeypatch):
        import app as app_mod
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-key-fallback")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(app_mod, "_SUPABASE_COUNT_CACHE", {})
        monkeypatch.setattr(app_mod, "_COUNT_CACHE", {})

        mock_sock = MagicMock()
        mock_sock.__enter__.return_value = mock_sock
        monkeypatch.setattr("socket.create_connection", lambda *a, **kw: mock_sock)
        monkeypatch.setattr("lock_util.is_locked", lambda: False)

        seen_requests = []

        def fake_urlopen(req, timeout=None):
            seen_requests.append(req)
            return _make_urlopen_response(b"", status=200, headers={"content-range": "*/0"})

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        app_mod.app.config["TESTING"] = True
        with app_mod.app.test_client() as client:
            resp = client.get("/api/v1/sync/status?fresh=1")

        assert resp.status_code == 200
        data = resp.get_json()
        assert data["supabase_key_type"] == "anon"
        assert len(seen_requests) == 4
        for req in seen_requests:
            assert req.get_header("Authorization") == "Bearer anon-key-fallback"


class TestNetworkUtilReader:
    def test_check_supabase_uses_service_key(self, monkeypatch):
        import network_util
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-net")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-net-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(b'[{"codigo_interno":"1"}]', status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        result = network_util.check_supabase()
        assert result["ok"] is True
        assert result["detail"] == "HTTP 200"
        assert result["key_type"] == "service_role"
        assert "service-net-secret" not in str(result)
        assert len(captured) == 1
        assert captured[0].get_header("Authorization") == "Bearer service-net-secret"
        assert captured[0].get_header("Prefer") is None

    def test_check_supabase_fallback_anon(self, monkeypatch):
        import network_util
        import supabase_rest

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-net")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(b"[]", status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        result = network_util.check_supabase()
        assert result["ok"] is True
        assert result["key_type"] == "anon"
        assert captured[0].get_header("Authorization") == "Bearer anon-net"


class TestWidgetFallbackReader:
    def test_widget_tazas_fallback_uses_service_key(self, monkeypatch):
        sys.modules.setdefault("pystray", MagicMock())
        sys.modules.setdefault("PIL", MagicMock())
        sys.modules.setdefault("PIL.Image", MagicMock())
        sys.modules.setdefault("PIL.ImageTk", MagicMock())

        import supabase_rest
        import widget

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-widget")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-widget-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(
                json.dumps([{"bcv_usd": 45.25, "binance_p2p": 51.50}]).encode(),
                status=200,
            )

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        dummy = object.__new__(widget.SerruchoPremiumWidget)
        pair = dummy._fetch_tazas_supabase()

        assert pair == (45.25, 51.50)
        assert len(captured) == 1
        assert captured[0].full_url == "https://example.supabase.co/rest/v1/tazas?nombre=eq.actual&limit=1"
        assert captured[0].get_header("Authorization") == "Bearer service-widget-secret"
        assert captured[0].get_header("Prefer") is None


class TestWidgetRecargoCashierSafe:
    def test_reads_principal_local_api_without_any_supabase_key(self, monkeypatch):
        sys.modules.setdefault("pystray", MagicMock())
        sys.modules.setdefault("PIL", MagicMock())
        sys.modules.setdefault("PIL.Image", MagicMock())
        sys.modules.setdefault("PIL.ImageTk", MagicMock())

        monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
        monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
        monkeypatch.delenv("PRINCIPAL_API_URL", raising=False)

        import widget_recargo
        importlib.reload(widget_recargo)

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(
                json.dumps({"bcv_usd": 46.80, "binance_p2p": 52.0}).encode(),
                status=200,
            )

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        bcv = widget_recargo.fetch_bcv_rate()
        assert bcv == 46.80
        assert len(captured) == 1
        assert captured[0].full_url == "http://PRINCIPAL:5000/api/v1/rates"
        assert captured[0].get_header("Authorization") is None
        assert captured[0].get_header("Apikey") is None

    def test_respects_principal_api_url_env_and_never_calls_supabase(self, monkeypatch):
        sys.modules.setdefault("pystray", MagicMock())
        sys.modules.setdefault("PIL", MagicMock())
        sys.modules.setdefault("PIL.Image", MagicMock())
        sys.modules.setdefault("PIL.ImageTk", MagicMock())

        monkeypatch.setenv("PRINCIPAL_API_URL", "http://192.168.1.143:5000/")

        import widget_recargo

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(json.dumps({"bcv_usd": 47.10}).encode(), status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        bcv = widget_recargo.fetch_bcv_rate()
        assert bcv == 47.10
        assert len(captured) == 1
        assert captured[0].full_url == "http://192.168.1.143:5000/api/v1/rates"

    def test_falls_back_to_localhost_when_principal_hostname_unreachable(self, monkeypatch):
        monkeypatch.delenv("PRINCIPAL_API_URL", raising=False)

        import widget_recargo

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req.full_url)
            if "PRINCIPAL" in req.full_url:
                raise OSError("Name resolution failed")
            return _make_urlopen_response(json.dumps({"bcv_usd": 48.00}).encode(), status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        bcv = widget_recargo.fetch_bcv_rate()
        assert bcv == 48.00
        assert captured == [
            "http://PRINCIPAL:5000/api/v1/rates",
            "http://localhost:5000/api/v1/rates",
        ]


class TestConexionDiagnostic:
    def test_check_config_reports_service_role_without_printing_key(self, monkeypatch, capsys):
        import supabase_rest
        import test_conexion

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-diag-do-not-print")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-diag-secret-value-123456")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        rest_url, key_type = test_conexion.check_config()
        out = capsys.readouterr().out

        assert rest_url == "https://example.supabase.co"
        assert key_type == "service_role"
        assert "service_role" in out
        assert "service-diag-secret-value-123456" not in out
        assert "value-123456" not in out
        assert "anon-diag-do-not-print" not in out

    def test_check_config_reports_anon_fallback_without_printing_key(self, monkeypatch, capsys):
        import supabase_rest
        import test_conexion

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-diag-do-not-print")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        rest_url, key_type = test_conexion.check_config()
        out = capsys.readouterr().out

        assert rest_url == "https://example.supabase.co"
        assert key_type == "anon"
        assert "anon" in out.lower()
        assert "SUPABASE_SERVICE_KEY" in out
        assert "anon-diag-do-not-print" not in out

    def test_check_get_and_upsert_use_service_key(self, monkeypatch):
        import supabase_rest
        import test_conexion

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-diag")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-diag-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            if req.get_method() == "GET":
                return _make_urlopen_response(b'[{"codigo_interno":"1"}]', status=200)
            return _make_urlopen_response(b"", status=201)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        assert test_conexion.check_get("https://example.supabase.co") is True
        assert test_conexion.check_upsert("https://example.supabase.co") is True

        assert len(captured) == 2
        assert captured[0].get_method() == "GET"
        assert captured[0].get_header("Authorization") == "Bearer service-diag-secret"
        assert captured[0].get_header("Prefer") is None

        assert captured[1].get_method() == "POST"
        assert captured[1].get_header("Authorization") == "Bearer service-diag-secret"
        assert captured[1].get_header("Prefer") == "resolution=merge-duplicates"


class TestTunnelHeartbeatReader:
    def test_fetch_tunnel_config_uses_service_key(self, monkeypatch):
        import supabase_rest
        import tunnel_heartbeat

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-tunnel")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-tunnel-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(tunnel_heartbeat, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(tunnel_heartbeat, "ANON_KEY", "anon-tunnel")

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            payload = [
                {"servicio": "n8n", "url": "https://abc.trycloudflare.com", "tunnel_state": "running"}
            ]
            return _make_urlopen_response(json.dumps(payload).encode(), status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        rows = tunnel_heartbeat._fetch_tunnel_config()
        assert rows["n8n"]["url"] == "https://abc.trycloudflare.com"
        assert len(captured) == 1
        assert captured[0].get_header("Authorization") == "Bearer service-tunnel-secret"
        assert captured[0].get_header("Accept") == "application/json"
        assert captured[0].get_header("Prefer") is None

    def test_fetch_tunnel_config_fallback_anon(self, monkeypatch):
        import supabase_rest
        import tunnel_heartbeat

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-tunnel")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(tunnel_heartbeat, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(tunnel_heartbeat, "ANON_KEY", "anon-tunnel")

        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append(req)
            return _make_urlopen_response(b"[]", status=200)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

        rows = tunnel_heartbeat._fetch_tunnel_config()
        assert rows == {}
        assert len(captured) == 1
        assert captured[0].get_header("Authorization") == "Bearer anon-tunnel"


class TestSyncVentasReconcileReader:
    def test_reconcile_head_count_uses_service_key(self, monkeypatch, tmp_path):
        import time as _time
        import supabase_rest
        import sync_ventas

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-ventas-key")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "service-ventas-secret")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(sync_ventas, "SUPABASE_REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(sync_ventas, "SUPABASE_ANON_KEY", "anon-ventas-key")
        monkeypatch.setattr(sync_ventas, "BASE_DIR", str(tmp_path))

        # Recent reconcile timestamp so reconcile_ventas skips full orphan scan when counts match.
        (tmp_path / "ventas_last_reconcile.json").write_text(
            json.dumps({"last_reconcile": _time.time()}), encoding="utf-8"
        )
        (tmp_path / "MAESTRO_CLIENTES.csv").write_text(
            "CLT_CODIGO\nC1\nC2\n", encoding="utf-8"
        )

        captured = []

        def fake_retry_http(url, method="GET", data=None, timeout=30, headers=None):
            captured.append((url, method, headers))
            return _make_urlopen_response(b"", status=200, headers={"content-range": "*/2"})

        monkeypatch.setattr(sync_ventas, "_retry_http", fake_retry_http)

        sync_ventas.reconcile_ventas(force=False)

        assert len(captured) == 1
        url, method, headers = captured[0]
        assert url == "https://example.supabase.co/rest/v1/clientes?select=count"
        assert method == "HEAD"
        assert headers["Authorization"] == "Bearer service-ventas-secret"
        assert headers["apikey"] == "anon-ventas-key"
        assert headers["Prefer"] == "count=exact"

    def test_reconcile_head_count_fallback_anon_warns_once(self, monkeypatch, tmp_path, capsys):
        import time as _time
        import supabase_rest
        import sync_ventas

        monkeypatch.setattr(supabase_rest, "REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(supabase_rest, "ANON_KEY", "anon-ventas-only")
        monkeypatch.setattr(supabase_rest, "SERVICE_KEY", "")
        monkeypatch.setattr(supabase_rest, "_ANON_FALLBACK_WARNED", False)
        monkeypatch.setattr(sync_ventas, "SUPABASE_REST_URL", "https://example.supabase.co")
        monkeypatch.setattr(sync_ventas, "SUPABASE_ANON_KEY", "anon-ventas-only")
        monkeypatch.setattr(sync_ventas, "BASE_DIR", str(tmp_path))

        (tmp_path / "ventas_last_reconcile.json").write_text(
            json.dumps({"last_reconcile": _time.time()}), encoding="utf-8"
        )
        (tmp_path / "VENTAS_CABECERA.csv").write_text("THT_IDUNICO\n1\n", encoding="utf-8")
        (tmp_path / "MAESTRO_CLIENTES.csv").write_text("CLT_CODIGO\nC1\n", encoding="utf-8")

        captured = []

        def fake_retry_http(url, method="GET", data=None, timeout=30, headers=None):
            captured.append((url, method, headers))
            return _make_urlopen_response(b"", status=200, headers={"content-range": "*/1"})

        monkeypatch.setattr(sync_ventas, "_retry_http", fake_retry_http)

        sync_ventas.reconcile_ventas(force=False)

        assert len(captured) == 2
        for _, method, headers in captured:
            assert method == "HEAD"
            assert headers["Authorization"] == "Bearer anon-ventas-only"
            assert headers["Prefer"] == "count=exact"
        out = capsys.readouterr().out
        assert out.count("ADVERTENCIA") == 1
        assert "anon-ventas-only" not in out

