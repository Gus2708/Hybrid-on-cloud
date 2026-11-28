"""
network_util.py — Diagnóstico de conectividad y protecciones contra fallos de red.
Usado por monitor, sync, widget y app para decidir si operar o esperar.
"""
import os
import time
import sys
import socket
import threading
import urllib.request
import urllib.error
import json

try:
    import supabase_rest as _supabase_rest
except ImportError:
    _supabase_rest = None


_DRIVE_CACHE = {}
_PROBE_IN_FLIGHT = set()
_PROBE_LOCK = threading.Lock()


def _probe_drive(drive: str) -> bool:
    """Sondeo real del disco. Puede bloquear largo rato si la unidad SMB está caída."""
    try:
        if not os.path.exists(drive):
            return False
        next(os.scandir(drive), None)
        return True
    except Exception:
        return False


def check_drive(path: str, timeout: float = 2.0) -> bool:
    """Verifica si un directorio/unidad de red responde con caché de corto plazo.

    El sondeo corre en un hilo aparte con timeout duro: os.path.exists sobre una
    unidad SMB caída puede bloquear 30-60s y congelaba monitor/app/sync.
    Si el sondeo no responde en `timeout` segundos se considera caída.
    """
    if not path: return False

    drive = os.path.splitdrive(path)[0] or path
    now = time.time()

    # Caché de 10 segundos para evitar bloqueos seguidos
    if drive in _DRIVE_CACHE:
        cached_val, ts = _DRIVE_CACHE[drive]
        if now - ts < 10:
            return cached_val

    # Si ya hay un sondeo colgado para esta unidad, no apilar más hilos
    with _PROBE_LOCK:
        if drive in _PROBE_IN_FLIGHT:
            return _DRIVE_CACHE.get(drive, (False, now))[0]
        _PROBE_IN_FLIGHT.add(drive)

    result = {"ok": False}

    def _worker():
        try:
            result["ok"] = _probe_drive(drive)
        finally:
            with _PROBE_LOCK:
                _PROBE_IN_FLIGHT.discard(drive)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout)
    ok = result["ok"] and not t.is_alive()
    _DRIVE_CACHE[drive] = (ok, now)
    return ok



def wait_for_drive(path: str, timeout: float = 60.0, interval: float = 3.0) -> bool:
    """Espera bloqueante hasta que la unidad esté disponible."""
    start = time.time()
    while time.time() - start < timeout:
        if check_drive(path):
            elapsed = time.time() - start
            if elapsed > 1:
                print(f"[NET] Drive {os.path.splitdrive(path)[0]} reconectado tras {elapsed:.0f}s")
            return True
        time.sleep(interval)
    return False


def check_supabase() -> dict:
    """Verifica conectividad con Supabase. Devuelve {'ok': bool, 'detail': str, 'latency': float, 'key_type': str}."""
    if _supabase_rest is None:
        return {"ok": False, "detail": "Sin configuración", "latency": 0, "key_type": "none"}
    rest_url = _supabase_rest.REST_URL
    key_type = _supabase_rest.get_active_key_type()
    if not rest_url or key_type == "none":
        return {"ok": False, "detail": "Sin configuración", "latency": 0, "key_type": key_type}
    url = f"{rest_url.rstrip('/')}/rest/v1/productos?limit=1"
    headers = _supabase_rest.build_write_headers(extra_prefer="")
    before = time.time()
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            latency = (time.time() - before) * 1000
            return {
                "ok": resp.getcode() == 200,
                "detail": f"HTTP {resp.getcode()}",
                "latency": round(latency, 1),
                "key_type": key_type,
            }
    except urllib.error.HTTPError as e:
        return {"ok": False, "detail": f"HTTP {e.code}", "latency": 0, "key_type": key_type}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:80], "latency": 0, "key_type": key_type}


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(2)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def format_elapsed(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def check_waha() -> dict:
    """Verifica el estado de la sesión default en WAHA.
    Retorna {'ok': bool, 'status': str, 'detail': str}.
    """
    # La clave sale del entorno o del .env del agente de WhatsApp (fuera de este
    # repo). Sin clave no se inventa ninguna: se reporta como no configurado,
    # que es la señal correcta para el widget.
    api_key = os.environ.get("WAHA_API_KEY", "")
    env_path = os.environ.get("WAHA_ENV_PATH", r"C:\Proyect\whatsapp-agent\.env")
    if not api_key and os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("WAHA_API_KEY="):
                        api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception:
            pass

    if not api_key:
        return {"ok": False, "status": "NO_CONFIGURADO",
                "detail": "WAHA_API_KEY no configurada (ver .env.example)"}

    url = "http://127.0.0.1:3000/api/sessions/default"
    headers = {
        "X-Api-Key": api_key,
        "Content-Type": "application/json"
    }
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = json.loads(resp.read().decode())
            status = data.get("status", "UNKNOWN")
            ok = (status == "WORKING")
            return {"ok": ok, "status": status, "detail": f"Status: {status}"}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {"ok": False, "status": "UNAUTHORIZED", "detail": "API Key inválida"}
        return {"ok": False, "status": "ERROR", "detail": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "status": "OFFLINE", "detail": "Servidor offline / puerto cerrado"}


def check_supplier_api(port: int, service_name: str = "", timeout: float = 1.5) -> dict:
    """Verifica si la API local de un proveedor (5001 Maxcam, 5002 CorpNorte) responde HTTP."""
    for path in ("/health", "/marcas", "/"):
        url = f"http://127.0.0.1:{port}{path}"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.getcode() < 500:
                    return {"ok": True, "status": "ONLINE", "port": port, "service": service_name}
        except urllib.error.HTTPError as e:
            if 200 <= e.code < 500:
                return {"ok": True, "status": "ONLINE", "port": port, "service": service_name}
        except Exception:
            continue
    return {"ok": False, "status": "OFFLINE", "port": port, "service": service_name}


def check_maxcam(timeout: float = 1.5) -> dict:
    """Verifica el estado del microservicio Maxcam en el puerto 5001."""
    return check_supplier_api(5001, service_name="Maxcam", timeout=timeout)


def check_corpnorte(timeout: float = 1.5) -> dict:
    """Verifica el estado del microservicio Corporación Norte en el puerto 5002."""
    return check_supplier_api(5002, service_name="CorpNorte", timeout=timeout)



def run_checks_parallel(checks: dict, timeout: float = 5.0) -> dict:
    """Ejecuta chequeos {nombre: callable} en paralelo con un tope duro de `timeout` s.

    El tiempo total es el del chequeo más lento (no la suma). Un chequeo que lanza
    o no termina a tiempo se reporta como {"ok": False, ...} sin afectar a los demás.
    """
    results = {}
    lock = threading.Lock()

    def _run(name, fn):
        try:
            value = fn()
        except Exception as e:
            value = {"ok": False, "detail": f"error: {e}"}
        with lock:
            results[name] = value

    threads = []
    for name, fn in checks.items():
        t = threading.Thread(target=_run, args=(name, fn), daemon=True)
        t.start()
        threads.append(t)
    deadline = time.time() + timeout
    for t in threads:
        t.join(max(0.0, deadline - time.time()))
    with lock:
        return {n: results.get(n, {"ok": False, "detail": "timeout"}) for n in checks}
