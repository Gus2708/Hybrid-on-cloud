-- =============================================================
-- harden_rls.sql
-- Endurece las políticas RLS de ESCRITURA a service_role en
-- productos, ventas, ventas_detalle, clientes y tazas, y elimina
-- las políticas legacy "Lectura publica <tabla>" si aún existen.
--
-- PROPIEDAD DE POLÍTICAS (NO REDEFINIR AQUÍ):
-- Las políticas de lectura (SELECT) y TODAS las políticas de
-- comandos_remotos son propiedad de las migraciones de el-serrucho-go
-- (supabase/migrations, fases P1-P4 del anon read hardening).
-- Este script NO crea políticas SELECT ni toca comandos_remotos,
-- para que volver a ejecutarlo contra una base endurecida nunca
-- reabra lecturas públicas ni pise la fase P4.
--
-- ⚠️  NO EJECUTAR hasta haber puesto SUPABASE_SERVICE_KEY en el .env
-- de la PC PRINCIPAL (C:\Proyect\backend serrucho\.env) y haber
-- reiniciado el backend (start_backend.vbs). Si se ejecuta este
-- script ANTES de eso, el backend seguirá escribiendo con la anon
-- key, las políticas lo rechazarán, y la sincronización (sync.py,
-- sync_ventas.py, remote_listener.py, rates_service.py) DEJARÁ DE
-- ESCRIBIR en Supabase silenciosamente hasta que se complete la
-- migración. Ver docs/base-de-datos/SECURITY-RLS.md para el procedimiento paso a paso.
-- =============================================================

-- Ejecutar en: Supabase → SQL Editor
-- Este script es idempotente: se puede correr varias veces sin error.

-- =============================================================
-- 0. Barrido de policies de escritura preexistentes
--
-- Las policies RLS son PERMISIVAS: se combinan con OR. Basta con que
-- sobreviva una sola que le dé escritura a anon para que todo el
-- endurecimiento de abajo no sirva de nada.
--
-- La primera versión de este script borraba por nombre ("Escritura anon
-- productos"), pero las policies reales del proyecto se llamaban distinto
-- ("Sync Engine - write productos", "Active employees - write productos",
-- "clientes_anon_update", "Allow anon - all tazas"...). El script corría sin
-- error y dejaba anon escribiendo igual — un falso OK peligroso.
--
-- Por eso ahora se barre por ROL y no por nombre: se elimina toda policy de
-- escritura sobre estas 5 tablas que no sea exclusiva de service_role.
-- Los SELECT y comandos_remotos no se tocan aquí (propiedad de el-serrucho-go,
-- fases P1-P4).
-- =============================================================
DO $$
DECLARE
    p RECORD;
    n INT := 0;
BEGIN
    FOR p IN
        SELECT tablename, policyname, cmd, roles
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename IN ('productos', 'ventas', 'ventas_detalle',
                            'clientes', 'tazas')
          AND cmd <> 'SELECT'
          AND roles <> '{service_role}'::name[]
    LOOP
        EXECUTE format('DROP POLICY %I ON public.%I', p.policyname, p.tablename);
        RAISE NOTICE 'Eliminada: "%" (% sobre %) roles=%',
                     p.policyname, p.cmd, p.tablename, p.roles;
        n := n + 1;
    END LOOP;
    RAISE NOTICE '--- Policies de escritura eliminadas: % ---', n;
END $$;

-- =============================================================
-- 1. productos
-- =============================================================
ALTER TABLE public.productos ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica productos" ON public.productos;

-- Elimina la policy anterior de escritura amplia con anon, si existe
DROP POLICY IF EXISTS "Escritura anon productos" ON public.productos;

DROP POLICY IF EXISTS "Escritura service_role productos" ON public.productos;
CREATE POLICY "Escritura service_role productos"
    ON public.productos
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- =============================================================
-- 2. ventas
-- =============================================================
ALTER TABLE public.ventas ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica ventas" ON public.ventas;

DROP POLICY IF EXISTS "Escritura anon ventas" ON public.ventas;

DROP POLICY IF EXISTS "Escritura service_role ventas" ON public.ventas;
CREATE POLICY "Escritura service_role ventas"
    ON public.ventas
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- =============================================================
-- 3. ventas_detalle
-- =============================================================
ALTER TABLE public.ventas_detalle ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica ventas_detalle" ON public.ventas_detalle;

DROP POLICY IF EXISTS "Escritura anon ventas_detalle" ON public.ventas_detalle;

DROP POLICY IF EXISTS "Escritura service_role ventas_detalle" ON public.ventas_detalle;
CREATE POLICY "Escritura service_role ventas_detalle"
    ON public.ventas_detalle
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- =============================================================
-- 4. clientes
-- =============================================================
ALTER TABLE public.clientes ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica clientes" ON public.clientes;

DROP POLICY IF EXISTS "Escritura anon clientes" ON public.clientes;

DROP POLICY IF EXISTS "Escritura service_role clientes" ON public.clientes;
CREATE POLICY "Escritura service_role clientes"
    ON public.clientes
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- =============================================================
-- 5. tazas (tasas de cambio)
-- =============================================================
ALTER TABLE public.tazas ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Lectura publica tazas" ON public.tazas;

DROP POLICY IF EXISTS "Escritura anon tazas" ON public.tazas;

DROP POLICY IF EXISTS "Escritura service_role tazas" ON public.tazas;
CREATE POLICY "Escritura service_role tazas"
    ON public.tazas
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- Nota: comandos_remotos ya no se gestiona en este script; sus policies
-- (y las de lectura SELECT en general) viven en el-serrucho-go/supabase/migrations
-- (fases P1-P4 del anon read hardening).

-- =============================================================
-- 6. Verificación
--
-- Clasifica cada policy de escritura en las 5 tablas gestionadas por este
-- script y marca cualquier escritura fuera de service_role.
-- =============================================================
SELECT
    tablename,
    policyname,
    cmd,
    roles,
    CASE
        WHEN roles = '{service_role}'::name[] THEN 'OK - backend'
        ELSE '*** REVISAR: da escritura fuera de service_role ***'
    END AS veredicto
FROM pg_policies
WHERE schemaname = 'public'
  AND tablename IN ('productos', 'ventas', 'ventas_detalle', 'clientes', 'tazas')
  AND cmd <> 'SELECT'
ORDER BY (roles = '{service_role}'::name[]), tablename, cmd;
