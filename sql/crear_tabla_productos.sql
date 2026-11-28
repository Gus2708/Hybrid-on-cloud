-- =============================================================
-- crear_tabla_productos.sql
-- Tabla de productos para Hybrid on Cloud
-- Ejecutar en: Supabase → SQL Editor
--
-- PROPIEDAD DE POLÍTICAS (NO REDEFINIR AQUÍ):
-- Las políticas de lectura (SELECT) y las políticas de comandos_remotos
-- son propiedad de las migraciones de el-serrucho-go (supabase/migrations,
-- fases P1-P4 del anon read hardening); las de escritura service_role viven
-- en sql/harden_rls.sql. Este script solo define tabla, índices, trigger y
-- habilita RLS para que re-ejecutarlo nunca reabra lecturas ni escrituras anon.
-- =============================================================

-- 1. Crear la tabla
CREATE TABLE IF NOT EXISTS public.productos (
    codigo_interno  TEXT        PRIMARY KEY,
    descripcion     TEXT        NOT NULL DEFAULT '',
    unidad          TEXT        NOT NULL DEFAULT '',
    codigo_barras   TEXT        NOT NULL DEFAULT '',
    costo           NUMERIC(20,4) NOT NULL DEFAULT 0,
    precio_venta    NUMERIC(20,4) NOT NULL DEFAULT 0,
    existencia      NUMERIC(20,4) NOT NULL DEFAULT 0,
    referencia      TEXT        NOT NULL DEFAULT '',
    actualizado_en  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Índice para búsqueda rápida por descripción (ilike / LIKE)
CREATE INDEX IF NOT EXISTS idx_productos_descripcion
    ON public.productos (descripcion);

-- 3. Índice por código de barras (lookup en caja/scanner)
CREATE INDEX IF NOT EXISTS idx_productos_barcode
    ON public.productos (codigo_barras);

-- 3b. Índice por referencia original del proveedor
CREATE INDEX IF NOT EXISTS idx_productos_referencia
    ON public.productos (referencia);

-- 4. Índice de texto completo (opcional, para búsquedas más avanzadas)
CREATE INDEX IF NOT EXISTS idx_productos_fts
    ON public.productos
    USING GIN (to_tsvector('spanish', descripcion));

-- 5. Trigger para actualizar automáticamente la columna actualizado_en
CREATE OR REPLACE FUNCTION public.set_actualizado_en()
RETURNS TRIGGER AS $$
BEGIN
    NEW.actualizado_en = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_productos_actualizado_en ON public.productos;
CREATE TRIGGER trg_productos_actualizado_en
    BEFORE UPDATE ON public.productos
    FOR EACH ROW
    EXECUTE FUNCTION public.set_actualizado_en();

-- =============================================================
-- 6. Row Level Security (RLS)
-- Habilitar RLS y limpiar políticas anon legacy si existían.
-- Las políticas de lectura (authenticated) y service_role se gestionan
-- en el-serrucho-go/supabase/migrations (fases P1-P4) y sql/harden_rls.sql.
-- =============================================================

ALTER TABLE public.productos ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica productos" ON public.productos;
DROP POLICY IF EXISTS "Escritura anon productos" ON public.productos;

-- =============================================================
-- 7. Verificación
-- =============================================================
SELECT
    column_name,
    data_type,
    column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name   = 'productos'
ORDER BY ordinal_position;
