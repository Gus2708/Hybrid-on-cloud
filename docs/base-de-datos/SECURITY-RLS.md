# SECURITY-RLS.md — Migración a `service_role` y endurecimiento RLS

Este documento describe cómo configurar `SUPABASE_SERVICE_KEY` en el backend de
PC `PRINCIPAL` y endurecer las escrituras RLS en `productos`, `ventas`,
`ventas_detalle`, `clientes` y `tazas` sin romper la sincronización actual.

Las políticas de **lectura (`SELECT`)** y todas las políticas de
**`comandos_remotos`** son propiedad de las migraciones de `el-serrucho-go`
(`supabase/migrations`, fases P1-P4 del cierre de lecturas anon). Los scripts de
este repo (`sql/harden_rls.sql` y `sql/crear_tabla_productos.sql`) no crean
políticas `"Lectura publica <tabla>"` ni tocan `comandos_remotos`, para que
volver a ejecutarlos nunca reabra lecturas públicas.

La `service_role` key vive únicamente en el `.env` de PC `PRINCIPAL` (nunca en
apps móviles, navegador ni PCs de caja).

## Pasos (en este orden exacto)

### 1. Copiar la `service_role` key del Dashboard al `.env`

1. Entrar a [Supabase Dashboard](https://supabase.com/dashboard) → proyecto
   `YOUR-PROJECT-REF` → **Settings → API**.
2. Copiar el valor de **service_role** (sección "Project API keys"). Es un JWT
   secreto — **nunca** lo subas a git, ni lo compartas, ni lo pongas en apps
   externas o en el catálogo público. Solo debe vivir en esta PC.
3. Abrir `C:\Proyect\backend serrucho\.env` (no `.env.example`) y agregar/editar
   la línea:
   ```
   SUPABASE_SERVICE_KEY=el-jwt-de-service-role-aqui
   ```
4. Guardar el archivo.

### 2. Reiniciar el backend

Cerrar los procesos `python.exe` / `pythonw.exe` de este proyecto y volver a
lanzar:
```
C:\Proyect\backend serrucho\start_backend.vbs
```
Esto asegura que `config.py` recargue el `.env` con la nueva variable.

### 3. Probar `python sync.py once`

Desde `C:\Proyect\backend serrucho`, con consola normal (no `pythonw`) para ver
la salida:
```powershell
python sync.py once
```
En este punto, la RLS **todavía no está endurecida** (sigue siendo `FOR ALL` con
anon), así que el sync debe funcionar exactamente igual que antes — solo que
ahora, internamente, ya está usando la `service_role` key para las escrituras
(gracias al fallback automático en `supabase_rest.py`, `sync_ventas.py`,
`remote_listener.py` y `rates_service.py`). Si esto falla, **no continuar** al
paso 4: revisar que la key copiada sea la correcta.

### 4. Ejecutar `sql/harden_rls.sql` en el SQL Editor de Supabase

Recién ahora, con el backend ya reiniciado y probado con la service key:

1. Abrir Supabase Dashboard → **SQL Editor**.
2. Pegar el contenido de
   [`sql/harden_rls.sql`](sql/harden_rls.sql) y ejecutarlo.
3. El script es idempotente (usa `DROP POLICY IF EXISTS` + `CREATE POLICY` solo
   para `service_role`), se puede correr más de una vez sin error y **no reabre
   lecturas públicas ni toca `comandos_remotos`**.
4. Al final del script hay una consulta de verificación que lista las policies
   de escritura en `productos`, `ventas`, `ventas_detalle`, `clientes` y `tazas`
   — confirmar que todas aparecen como `OK - backend` (`service_role`).

> **Propiedad de políticas de lectura y `comandos_remotos`.**
> Las políticas `SELECT` (lecturas de empleados autenticados) y todas las
> políticas de `comandos_remotos` son propiedad de las migraciones de
> `el-serrucho-go` (`supabase/migrations`, fases P1-P4 del endurecimiento de
> lecturas anon). Ni `sql/harden_rls.sql` ni `sql/crear_tabla_productos.sql`
> crean `"Lectura publica <tabla>"` ni políticas anon, ni crean/borran políticas
> de `comandos_remotos`, de modo que re-ejecutarlos contra una base ya
> endurecida es seguro.

### 5. Volver a probar sync y el widget

```powershell
python sync.py once
python sync.py force
python test_conexion.py
```
Y revisar que el widget de escritorio (`widget.pyw`) siga mostrando estado
normal (bandeja del sistema, sin errores de conexión). Si el sync o el widget
muestran errores 401/403 después de este paso, ver la sección de rollback abajo.

Del lado de las apps que consumen Supabase, comprobar además que:

- **El Serrucho Go** sigue leyendo catálogo, tasas y ventas (solo lee esas
  tablas; sus escrituras van a colas — `ordenes_cambio`, `compras_app`,
  `pedidos_app`, `presupuestos` — que este script no toca).
- **whatsapp-agent** sigue respondiendo precios y existencias por WhatsApp
  (consulta `productos` y `tazas` en modo lectura).

## Cómo revertir (rollback)

Si algo falla después del paso 4, se puede volver a las políticas originales
(`FOR ALL` con `anon`) ejecutando esto en el SQL Editor de Supabase:

```sql
-- Rollback: vuelve a permitir escritura con anon en las 5 tablas principales
DROP POLICY IF EXISTS "Escritura service_role productos" ON public.productos;
CREATE POLICY "Escritura anon productos" ON public.productos
    FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Escritura service_role ventas" ON public.ventas;
CREATE POLICY "Escritura anon ventas" ON public.ventas
    FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Escritura service_role ventas_detalle" ON public.ventas_detalle;
CREATE POLICY "Escritura anon ventas_detalle" ON public.ventas_detalle
    FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Escritura service_role clientes" ON public.clientes;
CREATE POLICY "Escritura anon clientes" ON public.clientes
    FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Escritura service_role tazas" ON public.tazas;
CREATE POLICY "Escritura anon tazas" ON public.tazas
    FOR ALL USING (true) WITH CHECK (true);
```

Para revertir políticas de lectura (`SELECT`) o de `comandos_remotos`, usar los
scripts de rollback de cada fase (P1-P4) en `el-serrucho-go/supabase/migrations`.

También se puede simplemente vaciar `SUPABASE_SERVICE_KEY=` en el `.env` y
reiniciar el backend: el código vuelve a usar la anon key para escrituras (por
el fallback automático), pero si la RLS ya quedó endurecida (paso 4 aplicado),
las escrituras con anon fallarán hasta aplicar el rollback SQL de arriba o
volver a completar la service key.

## Notas

- No hay `venv` en este proyecto; Python del sistema (`C:\Python314\python.exe`)
  en PATH como `python`.
- Todos los lectores y escritores del backend en PC PRINCIPAL (`supabase_rest.py`,
  `app.py`, `network_util.py`, `widget.pyw`, `test_conexion.py`,
  `tunnel_heartbeat.py`, `sync_ventas.py`, `remote_listener.py`,
  `rates_service.py`, `sync_ajustes.py`, `sync_proveedores.py`,
  `subir_ventas_supabase.py`, `zelle_listener.py`) resuelven la clave mediante el
  mismo helper central `supabase_rest.build_write_headers()`
  (`SUPABASE_SERVICE_KEY || SUPABASE_ANON_KEY`).
- Si `SUPABASE_SERVICE_KEY` está vacía o falta y se usa `SUPABASE_ANON_KEY` como
  fallback, `supabase_rest.py` imprime **una única advertencia al arranque**
  (y `app.py` la registra también en `api_startup.log`). El fallback sigue activo
  hasta que las políticas de lectura anon se cierren manualmente.
- Verificación sin imprimir secretos:
  - `python test_conexion.py` reporta `Clave Supabase en uso: service_role` (o
    `anon` en fallback) sin imprimir ningún fragmento de la clave.
  - `GET http://localhost:5000/api/v1/sync/status` incluye
    `"supabase_key_type": "service_role"` (o `"anon"` / `"none"`), y
    `GET http://localhost:5000/health` incluye `checks.supabase.key_type`.
  - `api_startup.log` registra `[APP] Supabase key en uso: service_role` (sin
    línea `ADVERTENCIA`) al reiniciar el backend con `SUPABASE_SERVICE_KEY`.
- `widget_recargo.pyw` puede ejecutarse en PCs de caja y **nunca** debe recibir
  `SUPABASE_SERVICE_KEY`. Lee la tasa BCV desde la API local de PC PRINCIPAL
  (`http://PRINCIPAL:5000/api/v1/rates`, configurable vía `PRINCIPAL_API_URL`,
  con fallback local a `http://localhost:5000/api/v1/rates`), sin consultar
  Supabase directamente.
