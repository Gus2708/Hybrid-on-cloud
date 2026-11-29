"""Offline tests for hybrid_writeback/listener_directorio.py (public processing path).

listener_base, flujo_directorio_real, abrir_hybrid and safety_control are replaced
by fakes in sys.modules BEFORE the real listener module is loaded and executed,
so importing and running it touches no config, network, logging file, GUI, mutex
or DBISAM. Nothing is persisted: the "queue" and the "robot" are in-memory fakes.

Run (repo root):  python -m pytest tests/test_listener_directorio.py -v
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
SOURCE = os.environ.get("LISTENER_DIRECTORIO_SOURCE") or os.path.join(
    HW_DIR, "listener_directorio.py"
)


class FakeEnv:
    """Mutable write toggle (widget setting) as seen by lb.check_hybrid_write_enabled."""

    def __init__(self, write_enabled):
        self.write_enabled = write_enabled


class FakeQueue:
    """In-memory registro_clientes_app / registro_proveedores_app behind lb.rest."""

    TABLAS = {
        "cliente": ("registro_clientes_app", "codigo_cliente_hybrid"),
        "proveedor": ("registro_proveedores_app", "codigo_proveedor_hybrid"),
    }

    def __init__(self, tipo="cliente", **fila):
        self.tipo = tipo
        self.tabla, self.codigo_col = self.TABLAS[tipo]
        row = {
            "id": 21,
            "nombre": "JUAN PEREZ",
            "rif": "V-12345678",
            "backend_intentos": 0,
            "backend_status": "pendiente",
            "status": "emitido",
            "creado_por": "u1",
            self.codigo_col: None,
            "backend_resultado": None,
            "backend_aplicado_en": None,
        }
        row.update(fila)
        self.row = row
        self.patches = []

    def rest(self, method, path, body=None, extra_headers=None):
        if method == "GET":
            if path.startswith(f"{self.tabla}?"):
                r = self.row
                ok = (
                    r["backend_status"] == "pendiente"
                    and r["status"] == "emitido"
                    and r["creado_por"]
                )
                return [dict(r)] if ok else []
            if path.startswith("registro_clientes_app?") or path.startswith(
                "registro_proveedores_app?"
            ):
                return []
        if method == "PATCH" and path == f"{self.tabla}?id=eq.{self.row['id']}":
            self.row.update(body)
            self.patches.append(dict(body))
            return None
        raise AssertionError(f"unexpected REST call: {method} {path}")


class FakeRobot:
    """Stands in for flujo_directorio_real.registrar (no hardware)."""

    def __init__(self, result=None, raises=None, after_call=None):
        self.result = result
        self.raises = raises
        self.after_call = after_call
        self.calls = []

    def registrar(self, tipo, nombre, rif, commit=False):
        self.calls.append(
            {"tipo": tipo, "nombre": nombre, "rif": rif, "commit": commit}
        )
        if self.raises:
            raise self.raises
        if self.after_call:
            self.after_call()
        if self.result is not None:
            return dict(self.result)
        etapa = "commit" if commit else "preview"
        codigo = "".join(ch for ch in str(rif).upper() if ch.isalnum())
        return {"ok": True, "etapa": etapa, "detalle": f"fake {etapa}", "codigo": codigo}


def load_listener(env, robot, queue):
    """Load the REAL listener_directorio module with every unsafe dependency faked."""
    fake_lb = types.ModuleType("listener_base")
    log = logging.getLogger("test_listener_directorio")
    log.addHandler(logging.NullHandler())
    log.propagate = False
    fake_lb.AVISO_SIN_SERVICE_KEY = None
    fake_lb.setup_logging = lambda nombre, archivo: log
    fake_lb.rest = queue.rest
    fake_lb.check_hybrid_write_enabled = lambda: env.write_enabled

    def _never(*a, **k):
        raise AssertionError("loop/priority helpers must not run in unit tests")

    fake_lb.correr_loop = fake_lb.hay_pendientes_prioritarios = _never

    fake_flujo = types.ModuleType("flujo_directorio_real")
    fake_flujo.registrar = robot.registrar

    fake_abrir = types.ModuleType("abrir_hybrid")
    fake_abrir.sesion_para = lambda *_a, **_k: contextlib.nullcontext()

    fake_safety = types.ModuleType("safety_control")

    @contextlib.contextmanager
    def control_seguro(*a, **k):
        yield None

    fake_safety.control_seguro = control_seguro

    fakes = {
        "listener_base": fake_lb,
        "flujo_directorio_real": fake_flujo,
        "abrir_hybrid": fake_abrir,
        "safety_control": fake_safety,
    }
    spec = importlib.util.spec_from_file_location("listener_directorio_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    previo = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with mock.patch.dict(sys.modules, fakes):
            spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previo
    return mod


class ListenerDirectorioCase(unittest.TestCase):
    def process(
        self,
        write_enabled=True,
        tipo="cliente",
        result=None,
        raises=None,
        after_call=None,
        **fila,
    ):
        """Poll the fake queue and process through the real public functions."""
        self.env = FakeEnv(write_enabled)
        self.queue = FakeQueue(tipo=tipo, **fila)
        self.robot = FakeRobot(
            result=result,
            raises=raises,
            after_call=(lambda: after_call(self.env)) if after_call else None,
        )
        self.mod = load_listener(self.env, self.robot, self.queue)
        self.mod.procesar_pendientes(self.mod.get_pendientes())
        return self.queue.row


class TestPostCommitToggleRace(ListenerDirectorioCase):
    def test_commit_stays_completado_when_write_toggle_turns_off_after_commit(self):
        row = self.process(
            write_enabled=True,
            tipo="cliente",
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        call = self.robot.calls[0]
        self.assertIs(call["commit"], True)
        self.assertEqual(call["tipo"], "cliente")
        self.assertEqual(call["nombre"], "JUAN PEREZ")
        self.assertEqual(call["rif"], "V-12345678")
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["backend_resultado"], "fake commit")
        self.assertEqual(row["codigo_cliente_hybrid"], "V12345678")
        self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(row["backend_intentos"], 1)
        self.assertEqual(
            [p["backend_status"] for p in self.queue.patches],
            ["aplicando", "completado"],
        )
        self.assertEqual(self.mod.get_pendientes(), [])  # not requeued

    def test_ya_existe_stays_completado_when_write_toggle_turns_off_after_check(self):
        row = self.process(
            write_enabled=True,
            tipo="proveedor",
            nombre="TORNILLOS CA",
            rif="J-31440341-9",
            result={
                "ok": True,
                "etapa": "ya_existe",
                "detalle": "ya existe ficha",
                "codigo": "J314403419",
            },
            after_call=lambda env: setattr(env, "write_enabled", False),
        )

        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], True)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["backend_resultado"], "ya existe ficha")
        self.assertEqual(row["codigo_proveedor_hybrid"], "J314403419")
        self.assertIsNotNone(row["backend_aplicado_en"])
        self.assertEqual(self.mod.get_pendientes(), [])


class TestPreviousBehaviorKept(ListenerDirectorioCase):
    def test_commit_with_toggle_unchanged_is_completado(self):
        row = self.process(write_enabled=True)
        self.assertIs(self.robot.calls[0]["commit"], True)
        self.assertEqual(row["backend_status"], "completado")
        self.assertEqual(row["codigo_cliente_hybrid"], "V12345678")
        self.assertIsNotNone(row["backend_aplicado_en"])

    def test_preview_stays_pendiente(self):
        row = self.process(write_enabled=False)
        self.assertEqual(len(self.robot.calls), 1)
        self.assertIs(self.robot.calls[0]["commit"], False)
        self.assertEqual(row["backend_status"], "pendiente")
        self.assertEqual(row["backend_resultado"], "[PREVIEW] fake preview")
        self.assertIsNone(row["codigo_cliente_hybrid"])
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
        res = {"ok": False, "etapa": "campos", "detalle": "campo no coincidió", "codigo": None}
        for previos, esperado in ((0, "pendiente"), (1, "pendiente"), (2, "error")):
            with self.subTest(backend_intentos=previos):
                row = self.process(result=res, backend_intentos=previos)
                self.assertEqual(len(self.robot.calls), 1)
                self.assertEqual(row["backend_status"], esperado)
                self.assertEqual(row["backend_resultado"], "campo no coincidió")
                self.assertEqual(row["backend_intentos"], previos + 1)

    def test_uncertain_outcomes_fail_immediately_without_retry(self):
        for etapa in ("guardar", "verificacion_db"):
            with self.subTest(etapa=etapa):
                row = self.process(
                    result={"ok": False, "etapa": etapa, "detalle": "dudoso", "codigo": None}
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

        log = logging.getLogger("test_listener_directorio_loop")
        log.addHandler(logging.NullHandler())
        log.propagate = False

        calls = {"pendientes": 0, "procesar": 0, "huerfanos": 0}

        def get_pendientes():
            calls["pendientes"] += 1
            return [{"id": 21, "_tipo": "cliente"}]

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
                    "listener_directorio",
                    get_pendientes,
                    procesar_pendientes,
                    recuperar_huerfanos,
                    once=False,
                    sujeto="registros",
                )

        self.assertEqual(calls["huerfanos"], 1)
        self.assertEqual(calls["pendientes"], 0)
        self.assertEqual(calls["procesar"], 0)


if __name__ == "__main__":
    unittest.main()
