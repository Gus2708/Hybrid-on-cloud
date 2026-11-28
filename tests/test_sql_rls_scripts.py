"""Static safety tests for SQL setup/hardening scripts.

Ensures re-running sql/harden_rls.sql or sql/crear_tabla_productos.sql against
a hardened Supabase database cannot silently reopen public/anon SELECT reads
or clobber comandos_remotos policies owned by el-serrucho-go migrations (P1-P4).
"""
from pathlib import Path
import re


REPO_ROOT = Path(__file__).resolve().parent.parent
HARDEN_SQL = REPO_ROOT / "sql" / "harden_rls.sql"
PRODUCTOS_SQL = REPO_ROOT / "sql" / "crear_tabla_productos.sql"

BUSINESS_TABLES = ("productos", "ventas", "ventas_detalle", "clientes", "tazas")


def _strip_sql_comments(sql: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", no_block)


def _create_policy_statements(sql_no_comments: str) -> list[str]:
    return re.findall(r"CREATE\s+POLICY\b.*?;", sql_no_comments, flags=re.IGNORECASE | re.DOTALL)


def test_harden_rls_creates_no_select_or_public_anon_policies():
    raw = HARDEN_SQL.read_text(encoding="utf-8")
    code = _strip_sql_comments(raw)

    for stmt in _create_policy_statements(code):
        assert not re.search(r"\bFOR\s+SELECT\b", stmt, flags=re.IGNORECASE), (
            f"harden_rls.sql must not create SELECT policies: {stmt}"
        )
        assert not re.search(r"\bTO\s+(anon|public)\b", stmt, flags=re.IGNORECASE), (
            f"harden_rls.sql must not grant policy to anon/public: {stmt}"
        )
        assert re.search(r"\bTO\s+service_role\b", stmt, flags=re.IGNORECASE), (
            f"harden_rls.sql CREATE POLICY must target service_role only: {stmt}"
        )


def test_harden_rls_keeps_drops_and_service_role_writes_for_five_tables():
    code = _strip_sql_comments(HARDEN_SQL.read_text(encoding="utf-8"))

    for table in BUSINESS_TABLES:
        assert re.search(
            rf'DROP\s+POLICY\s+IF\s+EXISTS\s+"Lectura publica {table}"\s+ON\s+public\.{table}\s*;',
            code,
            flags=re.IGNORECASE,
        ), f"Missing DROP POLICY IF EXISTS for Lectura publica {table}"
        assert re.search(
            rf'CREATE\s+POLICY\s+"Escritura service_role {table}"\s+ON\s+public\.{table}\s+FOR\s+ALL\s+TO\s+service_role\b',
            code,
            flags=re.IGNORECASE | re.DOTALL,
        ), f"Missing service_role write policy for {table}"


def test_no_comandos_remotos_sql_in_setup_scripts():
    for path in (HARDEN_SQL, PRODUCTOS_SQL):
        raw = path.read_text(encoding="utf-8")
        code = _strip_sql_comments(raw)
        assert not re.search(r"\bcomandos_remotos\b", code, flags=re.IGNORECASE), (
            f"{path.name} must not contain SQL touching comandos_remotos"
        )
        assert "el-serrucho-go" in raw and "P1-P4" in raw, (
            f"{path.name} must document el-serrucho-go P1-P4 ownership in header comments"
        )


def test_crear_tabla_productos_creates_no_anon_or_public_policies_and_keeps_ddl():
    code = _strip_sql_comments(PRODUCTOS_SQL.read_text(encoding="utf-8"))

    assert not _create_policy_statements(code), (
        "crear_tabla_productos.sql must not create Lectura publica / Escritura anon policies"
    )
    assert re.search(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+public\.productos\b", code, flags=re.IGNORECASE)
    for idx in (
        "idx_productos_descripcion",
        "idx_productos_barcode",
        "idx_productos_referencia",
        "idx_productos_fts",
    ):
        assert re.search(rf"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+{idx}\b", code, flags=re.IGNORECASE)
