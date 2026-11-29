import contextlib
import datetime
import importlib.util
import logging
import os
import sys
import types
import unittest
from unittest import mock

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HW_DIR = os.path.join(BASE_DIR, "hybrid_writeback")
if HW_DIR not in sys.path:
    sys.path.insert(0, HW_DIR)

import listener_base as lb
import listener_writeback as lw


class TestListenerWritebackPolicy:
    def test_reintentable_stage_under_max_retries(self):
        res = {"ok": False, "etapa": "abrir_hybrid", "detalle": "Ventana no abrió"}
        status, resultado = lw._politica_resultado(res, intentos=1)
        assert status == "pendiente"
        assert "Ventana no abrió" in resultado

    def test_reintentable_stage_exceeded_max_retries(self):
        res = {"ok": False, "etapa": "carga/conteo", "detalle": "Error conteo"}
        status, resultado = lw._politica_resultado(res, intentos=3)
        assert status == "error"

    def test_ambiguous_stage_causes_immediate_error(self):
        res = {"ok": False, "etapa": "post_commit_check", "detalle": "Timeout post commit"}
        status, resultado = lw._politica_resultado(res, intentos=0)
        assert status == "error"
        assert "fallo en etapa ambigua" in resultado

    def test_successful_commit_completes(self, monkeypatch):
        monkeypatch.setattr(lb, "check_hybrid_write_enabled", lambda: True)
        res = {"ok": True, "etapa": "commit", "detalle": "Ajuste aplicado"}
        status, resultado = lw._politica_resultado(res, intentos=0)
        assert status == "completado"


class TestVentanaHoraria:
    def test_ventana_diurna(self):
        ventana = lb._parse_ventana("08:00-18:00")
        assert ventana is not None
        assert lb._dentro_de_ventana(ventana, datetime.time(12, 0)) is True
        assert lb._dentro_de_ventana(ventana, datetime.time(7, 59)) is False
        assert lb._dentro_de_ventana(ventana, datetime.time(18, 0)) is False
        assert lb._dentro_de_ventana(ventana, datetime.time(20, 0)) is False

    def test_ventana_nocturna_cruce_medianoche(self):
        ventana = lb._parse_ventana("22:00-06:00")
        assert ventana is not None
        assert lb._dentro_de_ventana(ventana, datetime.time(23, 0)) is True
        assert lb._dentro_de_ventana(ventana, datetime.time(2, 30)) is True
        assert lb._dentro_de_ventana(ventana, datetime.time(5, 59)) is True
        assert lb._dentro_de_ventana(ventana, datetime.time(6, 0)) is False
        assert lb._dentro_de_ventana(ventana, datetime.time(15, 0)) is False

    def test_ventana_invalida_falla_cerrado(self):
        with pytest.raises(ValueError):
            lb._parse_ventana("invalid-format")


class TestCambioDeteccion:
    def test_tiene_stock_cambio(self):
        assert lw._tiene_stock_cambio({"delta": 5, "nueva_existencia": 15}) is True
        assert lw._tiene_stock_cambio({"delta": 0, "nueva_existencia": 10}) is False
        assert lw._tiene_stock_cambio({"delta": None, "nueva_existencia": 10}) is False

    def test_tiene_precio_cambio(self):
        assert lw._tiene_precio_cambio({"precio_actual": 10.0, "nuevo_precio": 12.0}) is True
        assert lw._tiene_precio_cambio({"precio_actual": 10.0, "nuevo_precio": 10.0}) is False
        assert lw._tiene_precio_cambio({"precio_actual": None, "nuevo_precio": 12.0}) is False

    def test_tiene_metadata_cambio(self):
        assert lw._tiene_metadata_cambio({"nueva_descripcion": "Nuevo nombre"}) is True
        assert lw._tiene_metadata_cambio({"nueva_referencia": "REF-99"}) is True
        assert lw._tiene_metadata_cambio({"nueva_descripcion": "   ", "nueva_referencia": None}) is False


class TestPreflightGuardrail:
    def test_preflight_bloqueado_pospone_sin_control_seguro_ni_quemar_intentos(self, monkeypatch):
        import hybrid_health as hh

        monkeypatch.setattr(hh, "verificar_hybrid_listo",
                            lambda target_pid=None: (False, "diálogo modal TMessageForm", [{"motivo": "modal"}]))

        control_seguro_llamado = []
        def _fake_control_seguro(**kwargs):
            control_seguro_llamado.append(True)
            from contextlib import nullcontext
            return nullcontext()

        monkeypatch.setattr(lw, "control_seguro", _fake_control_seguro)

        actualizados = []
        monkeypatch.setattr(lw, "update_item", lambda iid, **kwargs: (actualizados.append((iid, kwargs)), True)[1])

        items = [{"id": 1, "orden_id": 100, "codigo_producto": "01", "delta": 1, "nueva_existencia": 10}]
        lw.procesar_pendientes(items)

        assert len(control_seguro_llamado) == 0
        assert len(actualizados) == 0

    def test_preflight_limpio_procede_a_control_seguro(self, monkeypatch):
        import hybrid_health as hh

        monkeypatch.setattr(hh, "verificar_hybrid_listo",
                            lambda target_pid=None: (True, "HybridLite listo", []))

        control_seguro_llamado = []
        def _fake_control_seguro(**kwargs):
            control_seguro_llamado.append(True)
            from contextlib import nullcontext
            return nullcontext()

        monkeypatch.setattr(lw, "control_seguro", _fake_control_seguro)
        monkeypatch.setattr(lw, "_procesar_pendientes_impl", lambda items, banner=None: None)

        items = [{"id": 1, "orden_id": 100, "codigo_producto": "01", "delta": 1, "nueva_existencia": 10}]
        lw.procesar_pendientes(items)

        assert len(control_seguro_llamado) == 1


class TestFaseStockRegistry:
    def test_single_item_commit_registers_and_confirms(self, monkeypatch):
        events = []
        monkeypatch.setattr(lb, "check_hybrid_write_enabled", lambda: True)
        monkeypatch.setattr(lw, "update_item", lambda iid, **kwargs: True)
        monkeypatch.setattr(lw.bwr, "obtener_max_inv_id", lambda: (events.append("max_id"), 634)[1])
        monkeypatch.setattr(
            lw.bwr,
            "registrar_inflight",
            lambda **kwargs: (events.append(("register", kwargs)), "tok-1")[1],
        )
        monkeypatch.setattr(
            lw.bwr,
            "confirmar_desde_dbisam",
            lambda tok: (events.append(("confirm", tok)), [635])[1],
        )
        monkeypatch.setattr(lw.bwr, "cancelar_inflight", lambda tok: events.append(("cancel", tok)))
        monkeypatch.setattr(
            lw.flujo_stock_real,
            "ajustar_stock",
            lambda codigo, cantidad, commit=False, delta=False: (
                events.append(("ajustar", codigo, cantidad, commit)),
                {"ok": True, "etapa": "commit", "detalle": "Stock ajustado"},
            )[1],
        )

        items = [{"id": 10, "orden_id": 35975, "codigo_producto": "01567", "delta": 75.0, "backend_intentos": 0}]
        res = lw._fase_stock_orden(items, orden_id=35975)

        assert res[10]["ok"] is True
        assert events == [
            "max_id",
            ("register", {"orden_id": 35975, "items": [{"codigo": "01567", "delta": 75.0}], "max_inv_id_before": 634}),
            ("ajustar", "01567", 75.0, True),
            ("confirm", "tok-1"),
        ]

    def test_single_item_precommit_failure_cancels_inflight(self, monkeypatch):
        events = []
        monkeypatch.setattr(lb, "check_hybrid_write_enabled", lambda: True)
        monkeypatch.setattr(lw, "update_item", lambda iid, **kwargs: True)
        monkeypatch.setattr(lw.bwr, "obtener_max_inv_id", lambda: 634)
        monkeypatch.setattr(lw.bwr, "registrar_inflight", lambda **kwargs: "tok-fail")
        monkeypatch.setattr(lw.bwr, "confirmar_desde_dbisam", lambda tok: events.append(("confirm", tok)))
        monkeypatch.setattr(lw.bwr, "cancelar_inflight", lambda tok: events.append(("cancel", tok)))
        monkeypatch.setattr(
            lw.flujo_stock_real,
            "ajustar_stock",
            lambda codigo, cantidad, commit=False, delta=False: {
                "ok": False,
                "etapa": "carga/conteo",
                "detalle": "No se encontro",
            },
        )

        items = [{"id": 11, "orden_id": 35976, "codigo_producto": "01567", "delta": 5.0, "backend_intentos": 0}]
        res = lw._fase_stock_orden(items, orden_id=35976)

        assert res[11]["ok"] is False
        assert events == [("cancel", "tok-fail")]

    def test_preview_mode_does_not_register_inflight(self, monkeypatch):
        events = []
        monkeypatch.setattr(lb, "check_hybrid_write_enabled", lambda: False)
        monkeypatch.setattr(lw, "update_item", lambda iid, **kwargs: True)
        monkeypatch.setattr(lw.bwr, "registrar_inflight", lambda **kwargs: events.append("register"))
        monkeypatch.setattr(lw.bwr, "confirmar_desde_dbisam", lambda tok: events.append("confirm"))
        monkeypatch.setattr(
            lw.flujo_stock_real,
            "ajustar_stock",
            lambda codigo, cantidad, commit=False, delta=False: {
                "ok": True,
                "etapa": "preview",
                "detalle": "Descartado",
            },
        )

        items = [{"id": 12, "orden_id": 35977, "codigo_producto": "01567", "delta": 5.0, "backend_intentos": 0}]
        res = lw._fase_stock_orden(items, orden_id=35977)

        assert res[12]["etapa"] == "preview"
        assert events == []

    def test_batch_commit_registers_locked_items_and_confirms(self, monkeypatch):
        events = []
        monkeypatch.setattr(lb, "check_hybrid_write_enabled", lambda: True)
        monkeypatch.setattr(lw, "update_item", lambda iid, **kwargs: iid != 2)
        monkeypatch.setattr(lw.bwr, "obtener_max_inv_id", lambda: 700)
        monkeypatch.setattr(
            lw.bwr,
            "registrar_inflight",
            lambda **kwargs: (events.append(("register", kwargs)), "tok-batch")[1],
        )
        monkeypatch.setattr(
            lw.bwr,
            "confirmar_desde_dbisam",
            lambda tok: (events.append(("confirm", tok)), [701])[1],
        )
        monkeypatch.setattr(lw.bwr, "cancelar_inflight", lambda tok: events.append(("cancel", tok)))
        monkeypatch.setattr(
            lw.flujo_stock_real,
            "ajustar_stock_lote",
            lambda lote, commit=False: {
                "ok": True,
                "etapa": "commit",
                "detalle": "Lote OK",
                "resultados": {
                    entry["item_id"]: {"ok": True, "etapa": "commit", "detalle": "OK"}
                    for entry in lote
                },
            },
        )

        items = [
            {"id": 1, "orden_id": 36000, "codigo_producto": "A", "delta": 10.0, "backend_intentos": 0},
            {"id": 2, "orden_id": 36000, "codigo_producto": "B", "delta": -2.0, "backend_intentos": 0},
            {"id": 3, "orden_id": 36000, "codigo_producto": "C", "delta": 4.0, "backend_intentos": 0},
        ]
        res = lw._fase_stock_orden(items, orden_id=36000)

        assert res[1]["ok"] is True
        assert res[2]["ok"] is False
        assert res[3]["ok"] is True
        assert events == [
            ("register", {
                "orden_id": 36000,
                "items": [{"codigo": "A", "delta": 10.0}, {"codigo": "C", "delta": 4.0}],
                "max_inv_id_before": 700,
            }),
            ("confirm", "tok-batch"),
        ]


SOURCE = os.path.join(HW_DIR, "listener_writeback.py")


class FakeEnv:
    """Mutable write toggle (widget setting) as seen by lb.check_hybrid_write_enabled."""

    def __init__(self, write_enabled):
        self.write_enabled = write_enabled


class FakeWritebackQueue:
    """In-memory ordenes_cambio_items behind lb.rest."""

    def __init__(self, rows):
        self.rows = []
        for idx, raw in enumerate(rows, start=1):
            row = {
                "id": idx,
                "orden_id": 500,
                "codigo_producto": f"000{idx}",
                "descripcion": f"Item {idx}",
                "delta": 5.0,
                "existencia_actual": 10.0,
                "nueva_existencia": 15.0,
                "backend_intentos": 0,
                "precio_actual": None,
                "nuevo_precio": None,
                "costo": None,
                "nueva_descripcion": None,
                "nueva_referencia": None,
                "ordenes_cambio": {"status": "emitido", "creado_por": "u1"},
                "backend_status": "pendiente",
                "backend_resultado": None,
                "backend_aplicado_en": None,
            }
            row.update(raw)
            self.rows.append(row)
        self.patches = []

    def row_by_id(self, iid):
        for r in self.rows:
            if r["id"] == iid:
                return r
        raise KeyError(iid)

    def rest(self, method, path, body=None, extra_headers=None):
        if method == "GET" and path.startswith("ordenes_cambio_items?"):
            out = []
            for r in self.rows:
                cab = r.get("ordenes_cambio") or {}
                if (
                    r["backend_status"] == "pendiente"
                    and cab.get("status") == "emitido"
                    and cab.get("creado_por")
                ):
                    out.append(dict(r))
            return out
        if method == "PATCH" and path.startswith("ordenes_cambio_items?id=eq."):
            iid = int(path.split("id=eq.", 1)[1])
            self.row_by_id(iid).update(body)
            self.patches.append((iid, dict(body)))
            return None
        raise AssertionError(f"unexpected REST call: {method} {path}")


class FakeStockRobot:
    """Stands in for flujo_stock_real.ajustar_stock / ajustar_stock_lote (no hardware)."""

    def __init__(self, result=None, raises=None, after_call=None):
        self.result = result
        self.raises = raises
        self.after_call = after_call
        self.calls = []

    def ajustar_stock(self, codigo, cantidad, commit=False, delta=False):
        self.calls.append(
            {"fn": "ajustar_stock", "codigo": codigo, "cantidad": cantidad, "commit": commit, "delta": delta}
        )
        if self.raises:
            raise self.raises
        if self.after_call:
            self.after_call()
        if self.result is not None:
            return dict(self.result)
        etapa = "commit" if commit else "preview"
        return {"ok": True, "etapa": etapa, "detalle": f"fake {etapa}"}

    def ajustar_stock_lote(self, lote, commit=False):
        self.calls.append(
            {"fn": "ajustar_stock_lote", "lote": [dict(x) for x in lote], "commit": commit}
        )
        if self.raises:
            raise self.raises
        if self.after_call:
            self.after_call()
        if self.result is not None:
            return dict(self.result)
        etapa = "commit" if commit else "preview"
        return {
            "ok": True,
            "etapa": etapa,
            "detalle": f"fake lote {etapa}",
            "resultados": {
                entry["item_id"]: {"ok": True, "etapa": etapa, "detalle": f"fake {etapa}"}
                for entry in lote
            },
        }


def _make_fake_runtime_modules():
    fake_hh = types.ModuleType("hybrid_health")
    fake_hh.verificar_hybrid_listo = lambda target_pid=None: (True, "ok", [])

    fake_abrir = types.ModuleType("abrir_hybrid")
    fake_abrir.usuario_hybrid_para = lambda _cid: "SU"
    fake_abrir.sesion_para = lambda *_a, **_k: contextlib.nullcontext()
    fake_abrir.minimizar_aislada = lambda: None
    return {"hybrid_health": fake_hh, "abrir_hybrid": fake_abrir}


def load_writeback_listener(env, robot, queue):
    """Load the REAL listener_writeback module with every unsafe dependency faked."""
    fake_lb = types.ModuleType("listener_base")
    log = logging.getLogger("test_listener_writeback_public")
    log.addHandler(logging.NullHandler())
    log.propagate = False
    fake_lb.AVISO_SIN_SERVICE_KEY = None
    fake_lb.setup_logging = lambda nombre, archivo: log
    fake_lb.rest = queue.rest
    fake_lb.check_hybrid_write_enabled = lambda: env.write_enabled

    def _never(*a, **k):
        raise AssertionError("loop/priority helpers must not run in unit tests")

    fake_lb.correr_loop = fake_lb.hay_pendientes_prioritarios = _never

    fake_stock = types.ModuleType("flujo_stock_real")
    fake_stock.ajustar_stock = robot.ajustar_stock
    fake_stock.ajustar_stock_lote = robot.ajustar_stock_lote
    fake_stock._cerrar_ficha_si_abierta = lambda: None

    fake_precio = types.ModuleType("flujo_precio_real")
    fake_precio.db_costo_usd = lambda _codigo: None
    fake_precio.set_precio_costo = _never

    fake_ficha = types.ModuleType("flujo_ficha_real")
    fake_ficha.set_ficha = _never

    fake_bwr = types.ModuleType("bot_writeback_registry")
    fake_bwr.obtener_max_inv_id = lambda: 100
    fake_bwr.registrar_inflight = lambda **_k: "tok-test"
    fake_bwr.confirmar_desde_dbisam = lambda _tok: [101]
    fake_bwr.cancelar_inflight = lambda _tok: None

    fake_safety = types.ModuleType("safety_control")

    @contextlib.contextmanager
    def control_seguro(*a, **k):
        yield None

    fake_safety.control_seguro = control_seguro

    fakes = {
        "listener_base": fake_lb,
        "flujo_stock_real": fake_stock,
        "flujo_precio_real": fake_precio,
        "flujo_ficha_real": fake_ficha,
        "bot_writeback_registry": fake_bwr,
        "safety_control": fake_safety,
        **_make_fake_runtime_modules(),
    }
    spec = importlib.util.spec_from_file_location("listener_writeback_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    previo = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with mock.patch.dict(sys.modules, fakes):
            spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previo
    return mod


class ListenerWritebackPublicCase(unittest.TestCase):
    def process(
        self,
        write_enabled=True,
        result=None,
        raises=None,
        after_call=None,
        rows=None,
        **item_fields,
    ):
        """Poll the fake queue and process through the real public functions."""
        if rows is None:
            rows = [item_fields]
        self.env = FakeEnv(write_enabled)
        self.queue = FakeWritebackQueue(rows)
        self.robot = FakeStockRobot(
            result=result,
            raises=raises,
            after_call=(lambda: after_call(self.env)) if after_call else None,
        )
        self.mod = load_writeback_listener(self.env, self.robot, self.queue)
        with mock.patch.dict(sys.modules, _make_fake_runtime_modules()):
            self.mod.procesar_pendientes(self.mod.get_pendientes())
        return self.queue.rows[0] if len(self.queue.rows) == 1 else self.queue.rows


class TestPostCommitToggleRace(ListenerWritebackPublicCase):
    def test_commit_stays_completado_when_write_toggle_turns_off_after_commit(self):
        row = self.process(
            write_enabled=True,
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], True)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["backend_resultado"], "Stock: fake commit")
        self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(row["backend_intentos"], 1)
        self.assertEqual(
            [p["backend_status"] for _, p in self.queue.patches],
            ["aplicando", "completado"],
        )
        self.assertEqual(self.mod.get_pendientes(), [])  # not requeued

    def test_batch_commit_stays_completado_when_write_toggle_turns_off_after_commit(self):
        rows = self.process(
            write_enabled=True,
            rows=[
                {"id": 1, "codigo_producto": "A", "delta": 3.0, "nueva_existencia": 13.0},
                {"id": 2, "codigo_producto": "B", "delta": -2.0, "nueva_existencia": 8.0},
            ],
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        self.assertEqual(self.robot.calls[0]["fn"], "ajustar_stock_lote")
        self.assertIs(self.robot.calls[0]["commit"], True)
        for row in rows:
            self.assertEqual(row["backend_status"], "completado")
            self.assertEqual(row["backend_resultado"], "Stock: fake commit")
            self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(self.mod.get_pendientes(), [])


class TestPreviousBehaviorKept(ListenerWritebackPublicCase):
    def test_commit_with_toggle_unchanged_is_completado(self):
        row = self.process(write_enabled=True)
        self.assertIs(self.robot.calls[0]["commit"], True)
        self.assertEqual(row["backend_status"], "completado")
        self.assertIsNotNone(row["backend_aplicado_en"])

    def test_preview_stays_pendiente(self):
        row = self.process(write_enabled=False)
        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], False)
        self.assertEqual(row["backend_status"], "pendiente")
        self.assertEqual(row["backend_resultado"], "Stock: [PREVIEW] fake preview")
        self.assertIsNone(row["backend_aplicado_en"])

    def test_preview_stays_pendiente_when_toggle_turns_on_after_preview(self):
        row = self.process(
            write_enabled=False,
            after_call=lambda env: setattr(env, "write_enabled", True),
        )
        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], False)
        self.assertEqual(row["backend_status"], "pendiente")
        self.assertEqual(row["backend_resultado"], "Stock: [PREVIEW] fake preview")
        self.assertIsNone(row["backend_aplicado_en"])

    def test_retryable_stage_boundary(self):
        res = {"ok": False, "etapa": "carga/conteo", "detalle": "no cargó"}
        for previos, esperado in ((0, "pendiente"), (1, "pendiente"), (2, "error")):
            with self.subTest(backend_intentos=previos):
                row = self.process(result=res, backend_intentos=previos)
                self.assertEqual(len(self.robot.calls), 1)
                self.assertEqual(row["backend_status"], esperado)
                self.assertEqual(row["backend_resultado"], "Stock: no cargó")
                self.assertEqual(row["backend_intentos"], previos + 1)

    def test_uncertain_outcomes_fail_immediately_without_retry(self):
        for etapa in ("totalizar", "verificacion_db"):
            with self.subTest(etapa=etapa):
                row = self.process(
                    result={"ok": False, "etapa": etapa, "detalle": "dudoso"}
                )
                self.assertEqual(len(self.robot.calls), 1)
                self.assertEqual(row["backend_status"], "error")
                self.assertIn("dudoso | ATENCIÓN", row["backend_resultado"])

    def test_exception_fails_immediately_without_retry(self):
        row = self.process(raises=RuntimeError("boom"))
        self.assertEqual(len(self.robot.calls), 1)
        self.assertEqual(row["backend_status"], "error")
        self.assertIn("excepción: RuntimeError('boom')", row["backend_resultado"])
        self.assertIn("ATENCIÓN", row["backend_resultado"])

    def test_continuous_loop_skips_when_toggle_off_before_processing(self):
        class _StopLoop(Exception):
            pass

        log = logging.getLogger("test_listener_writeback_loop")
        log.addHandler(logging.NullHandler())
        log.propagate = False

        calls = {"pendientes": 0, "procesar": 0, "huerfanos": 0}

        def get_pendientes():
            calls["pendientes"] += 1
            return [{"id": 1}]

        def procesar_pendientes(rows):
            calls["procesar"] += 1

        def recuperar_huerfanos():
            calls["huerfanos"] += 1

        with (
            mock.patch.object(lb, "check_hybrid_write_enabled", return_value=False),
            mock.patch.object(lb.time, "sleep", side_effect=_StopLoop),
        ):
            with self.assertRaises(_StopLoop):
                lb.correr_loop(
                    log,
                    SOURCE,
                    "listener_writeback",
                    get_pendientes,
                    procesar_pendientes,
                    recuperar_huerfanos,
                    once=False,
                    sujeto="items",
                )

        self.assertEqual(calls["huerfanos"], 1)
        self.assertEqual(calls["pendientes"], 0)
        self.assertEqual(calls["procesar"], 0)



