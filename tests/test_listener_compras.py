"""Offline tests for hybrid_writeback/listener_compras.py (public processing path).

listener_base, flujo_compra_real, abrir_hybrid, hybrid_health and safety_control
are replaced by fakes in sys.modules BEFORE the real listener module is loaded
and executed, so importing and running it touches no config, network, logging
file, GUI, mutex or DBISAM. Nothing is persisted: the "queue" and the "robot"
are in-memory fakes.

Run (repo root):  python -m pytest tests/test_listener_compras.py -v
Set LISTENER_COMPRAS_SOURCE to point the harness at another copy of the module
(used to compare the same tests against a baseline checkout).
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
SOURCE = os.environ.get("LISTENER_COMPRAS_SOURCE") or os.path.join(
    HW_DIR, "listener_compras.py"
)


class FakeEnv:
    """Mutable write toggle (widget setting) as seen by lb.check_hybrid_write_enabled."""

    def __init__(self, write_enabled):
        self.write_enabled = write_enabled


class FakeQueue:
    """In-memory compras_app / compras_app_items behind lb.rest."""

    def __init__(self, items, **cabecera):
        row = {
            "id": 7,
            "proveedor_codigo": "P01",
            "proveedor_nombre": "Proveedor Uno",
            "nota": None,
            "backend_intentos": 0,
            "numero_documento": None,
            "backend_status": "pendiente",
            "status": "emitido",
            "creado_por": "u1",
            "backend_resultado": None,
            "backend_aplicado_en": None,
        }
        row.update(cabecera)
        self.row = row
        self.items = items
        self.patches = []

    def rest(self, method, path, body=None, extra_headers=None):
        if method == "GET" and path.startswith("compras_app?"):
            r = self.row
            ok = (
                r["backend_status"] == "pendiente"
                and r["status"] == "emitido"
                and r["creado_por"]
            )
            return [dict(r)] if ok else []
        if method == "GET" and path.startswith("compras_app_items?"):
            return [dict(i) for i in self.items]
        if method == "PATCH" and path == f"compras_app?id=eq.{self.row['id']}":
            self.row.update(body)
            self.patches.append(dict(body))
            return None
        raise AssertionError(f"unexpected REST call: {method} {path}")


class FakeRobot:
    """Stands in for flujo_compra_real.registrar_compra (no hardware)."""

    def __init__(self, env, result=None, raises=None, after_call=None):
        self.env, self.result, self.raises, self.after_call = (
            env,
            result,
            raises,
            after_call,
        )
        self.calls = []

    def registrar_compra(
        self,
        proveedor_codigo,
        items,
        doc_numero,
        commit=False,
        proveedor_nombre=None,
        banner=None,
    ):
        self.calls.append(
            {
                "proveedor_codigo": proveedor_codigo,
                "items": [dict(i) for i in items],
                "doc_numero": doc_numero,
                "commit": commit,
                "proveedor_nombre": proveedor_nombre,
            }
        )
        if self.raises:
            raise self.raises
        if self.after_call:
            self.after_call()  # e.g. the widget toggle flips while/after the robot ran
        if self.result is not None:
            return self.result
        etapa = "commit" if commit else "preview"
        return {"ok": True, "etapa": etapa, "detalle": f"fake {etapa}"}


def _make_fake_health():
    fake_hh = types.ModuleType("hybrid_health")
    fake_hh.verificar_hybrid_listo = lambda target_pid=None: (True, "ok", [])
    return fake_hh


def load_listener(env, robot, queue):
    """Load the REAL listener_compras module with every unsafe dependency faked."""
    fake_lb = types.ModuleType("listener_base")
    log = logging.getLogger("test_listener_compras")
    log.addHandler(logging.NullHandler())
    log.propagate = False
    fake_lb.AVISO_SIN_SERVICE_KEY = None
    fake_lb.setup_logging = lambda nombre, archivo: log
    fake_lb.rest = queue.rest
    fake_lb.check_hybrid_write_enabled = lambda: env.write_enabled

    def _never(*a, **k):
        raise AssertionError("loop/priority helpers must not run in unit tests")

    fake_lb.correr_loop = fake_lb.hay_pendientes_prioritarios = _never

    fake_flujo = types.ModuleType("flujo_compra_real")
    fake_flujo.registrar_compra = robot.registrar_compra

    fake_abrir = types.ModuleType("abrir_hybrid")
    fake_abrir.sesion_para = lambda *_a, **_k: contextlib.nullcontext()

    fake_safety = types.ModuleType("safety_control")

    @contextlib.contextmanager
    def control_seguro(*a, **k):
        yield None

    fake_safety.control_seguro = control_seguro

    fakes = {
        "listener_base": fake_lb,
        "flujo_compra_real": fake_flujo,
        "abrir_hybrid": fake_abrir,
        "hybrid_health": _make_fake_health(),
        "safety_control": fake_safety,
    }
    spec = importlib.util.spec_from_file_location("listener_compras_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    previo = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ next to the source
    try:
        with mock.patch.dict(sys.modules, fakes):
            spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previo
    return mod


ITEMS = [
    {
        "codigo_producto": "0012",
        "descripcion": "Tornillo",
        "referencia": "R-1",
        "es_nuevo": False,
        "cantidad": 10,
        "costo": 1.5,
        "precio": 2.5,
    },
    {
        "codigo_producto": "AB-7",
        "descripcion": "Tuerca",
        "referencia": None,
        "es_nuevo": True,
        "cantidad": 3,
        "costo": 0.5,
        "precio": 1.0,
    },
]
EXPECTED_ITEMS = [
    {
        "codigo": "0012",
        "cantidad": 10.0,
        "costo": 1.5,
        "precio": 2.5,
        "es_nuevo": False,
        "es_ajuste": False,
        "referencia": "R-1",
        "descripcion": "Tornillo",
    },
    {
        "codigo": "AB-7",
        "cantidad": 3.0,
        "costo": 0.5,
        "precio": 1.0,
        "es_nuevo": True,
        "es_ajuste": False,
        "referencia": None,
        "descripcion": "Tuerca",
    },
]


class ListenerComprasCase(unittest.TestCase):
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
            self.env,
            result,
            raises,
            (lambda: after_call(self.env)) if after_call else None,
        )
        self.mod = load_listener(self.env, self.robot, self.queue)
        with mock.patch.dict(sys.modules, {"hybrid_health": _make_fake_health()}):
            self.mod.procesar_pendientes(self.mod.get_compras_pendientes())
        return self.queue.row


class TestPostCommitToggleRace(ListenerComprasCase):
    def test_commit_stays_completado_when_write_toggle_turns_off_after_commit(self):
        row = self.process(
            write_enabled=True,
            numero_documento="FAC-0012",
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        call = self.robot.calls[0]
        self.assertIs(call["commit"], True)
        self.assertEqual(call["doc_numero"], "FAC-0012")
        self.assertEqual(call["proveedor_codigo"], "P01")
        self.assertEqual(call["proveedor_nombre"], "Proveedor Uno")
        self.assertEqual(call["items"], EXPECTED_ITEMS)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["backend_resultado"], "fake commit")
        self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(row["backend_intentos"], 1)
        self.assertEqual(
            [p["backend_status"] for p in self.queue.patches],
            ["aplicando", "completado"],
        )
        self.assertEqual(self.mod.get_compras_pendientes(), [])  # not requeued


class TestPreviousBehaviorKept(ListenerComprasCase):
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
        self.assertEqual(row["backend_resultado"], "[PREVIEW] fake preview")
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

    def test_doc_number_falls_back_to_purchase_id(self):
        for numero in (None, "", "sin digitos"):
            with self.subTest(numero_documento=numero):
                self.process(numero_documento=numero)
                self.assertEqual(self.robot.calls[0]["doc_numero"], "7")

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
        for etapa in ("totalizar", "verificacion_db", "alta_producto:guardar"):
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

    def test_unreadable_verification_is_error_without_ambiguity_notice(self):
        for etapa in (
            "verificacion_indisponible",
            "alta_producto:verificacion_indisponible",
            "ajuste_inventario:verificacion_indisponible",
        ):
            with self.subTest(etapa=etapa):
                row = self.process(
                    result={"ok": False, "etapa": etapa, "detalle": "ya registrada"}
                )
                self.assertEqual(row["backend_status"], "error")
                self.assertEqual(row["backend_resultado"], "ya registrada")

    def test_continuous_loop_skips_when_toggle_off_before_processing(self):
        if HW_DIR not in sys.path:
            sys.path.insert(0, HW_DIR)
        import listener_base as lb

        class _StopLoop(Exception):
            pass

        log = logging.getLogger("test_listener_compras_loop")
        log.addHandler(logging.NullHandler())
        log.propagate = False

        calls = {"pendientes": 0, "procesar": 0, "huerfanos": 0}

        def get_pendientes():
            calls["pendientes"] += 1
            return [{"id": 7}]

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
                    "listener_compras",
                    get_pendientes,
                    procesar_pendientes,
                    recuperar_huerfanos,
                    once=False,
                    sujeto="compras",
                )

        self.assertEqual(calls["huerfanos"], 1)
        self.assertEqual(calls["pendientes"], 0)
        self.assertEqual(calls["procesar"], 0)


if __name__ == "__main__":
    unittest.main()
