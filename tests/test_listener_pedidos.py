"""Offline tests for hybrid_writeback/listener_pedidos.py (public processing path).

listener_base, alias_manager, flujo_pedido_real, abrir_hybrid and safety_control
are replaced by fakes in sys.modules BEFORE the real listener module is loaded
and executed, so importing and running it touches no config, network, logging
file, GUI, mutex or DBISAM. Nothing is persisted: the "queue" and the "robot"
are in-memory fakes.

Run (repo root):  python -m pytest tests/test_listener_pedidos.py -v
"""
import contextlib
import importlib.util
import logging
import os
import sys
import types
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HW_DIR = os.path.join(REPO_ROOT, "hybrid_writeback")
SOURCE = os.environ.get("LISTENER_PEDIDOS_SOURCE") or os.path.join(
    HW_DIR, "listener_pedidos.py"
)


class FakeEnv:
    """Mutable write toggle (widget setting) as seen by lb.check_hybrid_write_enabled."""

    def __init__(self, write_enabled):
        self.write_enabled = write_enabled


class FakeQueue:
    """In-memory pedidos_app / pedidos_app_items behind lb.rest."""

    def __init__(self, items, **cabecera):
        row = {
            "id": 14,
            "cliente_codigo": "C01",
            "cliente_nombre": "Cliente Uno",
            "nota": None,
            "backend_intentos": 0,
            "backend_status": "pendiente",
            "status": "emitido",
            "creado_por": "u1",
            "documento_hybrid": None,
            "backend_resultado": None,
            "backend_aplicado_en": None,
        }
        row.update(cabecera)
        self.row = row
        self.items = items
        self.patches = []

    def rest(self, method, path, body=None, extra_headers=None):
        if method == "GET" and path.startswith("pedidos_app?"):
            r = self.row
            ok = (
                r["backend_status"] == "pendiente"
                and r["status"] == "emitido"
                and r["creado_por"]
            )
            return [dict(r)] if ok else []
        if method == "GET" and path.startswith("pedidos_app_items?"):
            return [dict(i) for i in self.items]
        if method == "PATCH" and path == f"pedidos_app?id=eq.{self.row['id']}":
            self.row.update(body)
            self.patches.append(dict(body))
            return None
        raise AssertionError(f"unexpected REST call: {method} {path}")


class FakeRobot:
    """Stands in for flujo_pedido_real.registrar_pedido (no hardware)."""

    def __init__(self, result=None, raises=None, after_call=None):
        self.result = result
        self.raises = raises
        self.after_call = after_call
        self.calls = []

    def registrar_pedido(
        self,
        cliente_codigo,
        items,
        commit=False,
        cliente_nombre=None,
    ):
        self.calls.append(
            {
                "cliente_codigo": cliente_codigo,
                "items": [dict(i) for i in items],
                "commit": commit,
                "cliente_nombre": cliente_nombre,
            }
        )
        if self.raises:
            raise self.raises
        if self.after_call:
            self.after_call()
        if self.result is not None:
            return dict(self.result)
        etapa = "commit" if commit else "preview"
        res = {"ok": True, "etapa": etapa, "detalle": f"fake {etapa}"}
        if commit:
            res["documento"] = "00004692"
        return res


def load_listener(env, robot, queue):
    """Load the REAL listener_pedidos module with every unsafe dependency faked."""
    fake_lb = types.ModuleType("listener_base")
    log = logging.getLogger("test_listener_pedidos")
    log.addHandler(logging.NullHandler())
    log.propagate = False
    fake_lb.AVISO_SIN_SERVICE_KEY = None
    fake_lb.setup_logging = lambda nombre, archivo: log
    fake_lb.rest = queue.rest
    fake_lb.check_hybrid_write_enabled = lambda: env.write_enabled

    def _never(*a, **k):
        raise AssertionError("loop/priority helpers must not run in unit tests")

    fake_lb.correr_loop = fake_lb.hay_pendientes_prioritarios = _never

    fake_am = types.ModuleType("alias_manager")
    fake_am.resolver_alias = lambda codigo: codigo

    fake_flujo = types.ModuleType("flujo_pedido_real")
    fake_flujo.registrar_pedido = robot.registrar_pedido

    fake_abrir = types.ModuleType("abrir_hybrid")
    fake_abrir.sesion_para = lambda *_a, **_k: contextlib.nullcontext()

    fake_safety = types.ModuleType("safety_control")

    @contextlib.contextmanager
    def control_seguro(*a, **k):
        yield None

    fake_safety.control_seguro = control_seguro

    fakes = {
        "listener_base": fake_lb,
        "alias_manager": fake_am,
        "flujo_pedido_real": fake_flujo,
        "abrir_hybrid": fake_abrir,
        "safety_control": fake_safety,
    }
    spec = importlib.util.spec_from_file_location("listener_pedidos_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    previo = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with mock.patch.dict(sys.modules, fakes):
            spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previo
    return mod


ITEMS = [
    {"codigo_producto": "01404", "descripcion": "Martillo", "cantidad": 2, "precio": None},
    {"codigo_producto": "03618", "descripcion": "Clavo", "cantidad": 5, "precio": 1.25},
]
EXPECTED_ITEMS = [
    {"codigo": "01404", "cantidad": 2.0, "precio": None},
    {"codigo": "03618", "cantidad": 5.0, "precio": 1.25},
]


class ListenerPedidosCase(unittest.TestCase):
    def process(
        self,
        write_enabled=True,
        result=None,
        raises=None,
        after_call=None,
        items=ITEMS,
        **cabecera,
    ):
        """Poll the fake queue and process through the real public functions."""
        self.env = FakeEnv(write_enabled)
        self.queue = FakeQueue(items, **cabecera)
        self.robot = FakeRobot(
            result=result,
            raises=raises,
            after_call=(lambda: after_call(self.env)) if after_call else None,
        )
        self.mod = load_listener(self.env, self.robot, self.queue)
        self.mod.procesar_pendientes(self.mod.get_pedidos_pendientes())
        return self.queue.row


class TestPostCommitToggleRace(ListenerPedidosCase):
    def test_commit_stays_completado_when_write_toggle_turns_off_after_commit(self):
        row = self.process(
            write_enabled=True,
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        call = self.robot.calls[0]
        self.assertIs(call["commit"], True)
        self.assertEqual(call["cliente_codigo"], "C01")
        self.assertEqual(call["cliente_nombre"], "Cliente Uno")
        self.assertEqual(call["items"], EXPECTED_ITEMS)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["backend_resultado"], "fake commit")
        self.assertEqual(row["documento_hybrid"], "00004692")
        self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(row["backend_intentos"], 1)
        self.assertEqual(
            [p["backend_status"] for p in self.queue.patches],
            ["aplicando", "completado"],
        )
        self.assertEqual(self.mod.get_pedidos_pendientes(), [])  # not requeued


class TestPreviousBehaviorKept(ListenerPedidosCase):
    def test_commit_with_toggle_unchanged_is_completado(self):
        row = self.process(write_enabled=True)
        self.assertIs(self.robot.calls[0]["commit"], True)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["documento_hybrid"], "00004692")
        self.assertIsNotNone(row["backend_aplicado_en"])

    def test_preview_stays_pendiente(self):
        row = self.process(write_enabled=False)
        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], False)
        self.assertEqual(row["backend_status"], "pendiente")
        self.assertEqual(row["backend_resultado"], "[PREVIEW] fake preview")
        self.assertIsNone(row["documento_hybrid"])
        self.assertIsNone(row["backend_aplicado_en"])

    def test_preview_stays_pendiente_when_toggle_turns_on_after_preview(self):
        row = self.process(
            write_enabled=False,
            after_call=lambda env: setattr(env, "write_enabled", True),
        )
        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], False)
        self.assertEqual(row["backend_status"], "pendiente")
        self.assertEqual(row["backend_resultado"], "[PREVIEW] fake preview")
        self.assertIsNone(row["backend_aplicado_en"])

    def test_retryable_stage_boundary(self):
        res = {"ok": False, "etapa": "carga_item", "detalle": "no cargó"}
        for previos, esperado in ((0, "pendiente"), (1, "pendiente"), (2, "error")):
            with self.subTest(backend_intentos=previos):
                row = self.process(result=res, backend_intentos=previos)
                self.assertEqual(len(self.robot.calls), 1)
                self.assertEqual(row["backend_status"], esperado)
                self.assertEqual(row["backend_resultado"], "no cargó")
                self.assertEqual(row["backend_intentos"], previos + 1)

    def test_uncertain_outcomes_fail_immediately_without_retry(self):
        for etapa in ("totalizar", "verificacion_db"):
            with self.subTest(etapa=etapa):
                row = self.process(
                    result={"ok": False, "etapa": etapa, "detalle": "dudoso"}
                )
                self.assertEqual(len(self.robot.calls), 1)
                self.assertEqual(row["backend_status"], "error")
                self.assertTrue(row["backend_resultado"].startswith("dudoso | ATENCIÓN"))

    def test_exception_fails_immediately_without_retry(self):
        row = self.process(raises=RuntimeError("boom"))
        self.assertEqual(len(self.robot.calls), 1)
        self.assertEqual(row["backend_status"], "error")
        self.assertIn("excepción: RuntimeError('boom')", row["backend_resultado"])
        self.assertIn("ATENCIÓN", row["backend_resultado"])

    def test_continuous_loop_skips_when_toggle_off_before_processing(self):
        if HW_DIR not in sys.path:
            sys.path.insert(0, HW_DIR)
        import listener_base as lb

        class _StopLoop(Exception):
            pass

        log = logging.getLogger("test_listener_pedidos_loop")
        log.addHandler(logging.NullHandler())
        log.propagate = False

        calls = {"pendientes": 0, "procesar": 0, "huerfanos": 0}

        def get_pendientes():
            calls["pendientes"] += 1
            return [{"id": 14}]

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
                    "listener_pedidos",
                    get_pendientes,
                    procesar_pendientes,
                    recuperar_huerfanos,
                    once=False,
                    sujeto="pedidos",
                )

        self.assertEqual(calls["huerfanos"], 1)
        self.assertEqual(calls["pendientes"], 0)
        self.assertEqual(calls["procesar"], 0)


if __name__ == "__main__":
    unittest.main()
