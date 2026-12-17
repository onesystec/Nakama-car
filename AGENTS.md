# NAKAMA CAR ESTIMATE — instrucciones para agentes de código

Este archivo es para cualquier asistente de código (ChatGPT/Codex, Claude u otros).
`CLAUDE.md` solo importa este archivo: las reglas se cambian aquí.

SaaS multi-taller para carrocería y mecánica: recepción de vehículos, daños, presupuestos,
aprobación del cliente, órdenes de trabajo, facturas (FatturaPA), contratos de flota y portal
del cliente. Primer taller: NAKAMA CAR (Italia). Desarrollado por ONE SISTEM.
El dueño (Emerson) no es programador: responderle en español, claro y sin jerga.

## Forma de trabajar

- Trabaja siempre en una **rama nueva** y abre un **pull request**. No fusiones a `main`
  sin que Emerson lo apruebe.
- **Una sola IA por proyecto a la vez.** Si ves cambios sin guardar en la carpeta que
  no son tuyos, para y avisa: puede haber otro asistente trabajando.
- Sube los cambios a tu rama en pasos pequeños: Emerson tiene en su Mac una pantalla en
  vivo que trae de GitHub cada 20 segundos lo último de cualquier rama y le muestra la app
  y el código.
- Si trabajas en la copia local de su Mac (`/Volumes/Proyectos/nakama-car`), la app suele
  estar ya corriendo con recarga automática (web `localhost:3000`, API `localhost:8001`,
  base de datos local en el puerto 5433): no la arranques otra vez. Los archivos
  `Iniciar-vista-en-vivo.command` y `Pantalla-en-vivo.command` son locales: no los subas.
- Antes de terminar: ejecuta las pruebas y el build (ver Comandos) y deja un resumen breve
  de lo hecho y lo pendiente.

## Estructura

```
apps/api/            FastAPI + Python 3.12, SQLAlchemy 2, Alembic, PostgreSQL
  app/api/v1/        un router por área (cases, estimates, workshop, billing, portal, staff, ...)
  app/models/        modelos SQLAlchemy;   app/schemas/  esquemas Pydantic
  app/services/      lógica de negocio (preview.py = datos de prueba de las copias de PR/local)
  app/providers/     servicios externos (targa, carimage, datev, contracts)
  app/core/config.py configuración (variables de entorno)
  migrations/        Alembic: cada cambio de base de datos lleva su migración nueva
  tests/             pytest (un archivo por funcionalidad)
apps/web/            Next.js 15 + React 19 + TypeScript + Tailwind
  app/               una carpeta por pantalla (pratiche, preventivi, lavori, fatture, portale, ...)
  components/        piezas reutilizables;   lib/api.ts  llamadas a la API
  lib/translations.ts  textos: la app está en ITALIANO y este archivo da la versión en español
android/  desktop/   apps nativas (WebView / Mac) que cargan la web publicada
docs/                PROBAR.md (cómo probar un PR), workshop-3d.md
```

Archivos grandes: no leerlos enteros, buscar con `grep -n` y leer el trozo:
`apps/web/lib/translations.ts` (~2100), `apps/web/app/globals.css` (~2600),
`apps/web/app/page.tsx`, `components/DamagePhotoMap.tsx`, `api/v1/portal.py`, `api/v1/staff.py` (~1000 c/u).

## Comandos

```bash
# API (necesita PostgreSQL y DATABASE_URL)
cd apps/api
alembic upgrade head            # migraciones
pytest -q                       # pruebas (lo mismo que CI)
uvicorn app.main:app --reload   # servidor local
python -m app.cli list-staff    # usuarios del taller; reset-password EMAIL 'Clave' para desbloquear

# Web
cd apps/web
npm test                        # pruebas de lib/*.test.mjs (lo mismo que CI)
npm run build                   # build de producción (lo mismo que CI); ejecutar antes de cada PR
npm run dev                     # servidor local (NEXT_PUBLIC_API_URL = URL de la API + /api/v1)
```

Con `APP_ENV=preview` la API usa su propia base vacía y la rellena con un taller de ejemplo:
usuario `prova@example.com` / `ProvaNakama2026!`. Las copias de prueba no usan las claves de
pago (matrículas, fotos de coches, S3, DATEV) salvo `PREVIEW_EXTERNAL_SERVICES=true`.

## Producción

| Qué | Dónde |
|---|---|
| Web | https://nakama-car-web-production.up.railway.app (Railway, servicio `Nakama-car-web`) |
| API | https://nakama-car-production.up.railway.app (Railway, servicio `Nakama-car`) |
| Base de datos | PostgreSQL en Railway (proyecto `extraordinary-adaptation`) |

- Al fusionar a `main`, Railway despliega la API y la web. La API ejecuta `alembic upgrade head`
  al arrancar: una migración que falle deja la API caída, así que pruébala antes.
- Un despliegue reinicia la API 1–2 minutos: fusionar fuera del horario de trabajo del taller.
- Si un despliegue de Railway queda en "Needs approval", alguien de la cuenta de Railway
  tiene que aprobarlo (o volver a desplegar el último commit de `main`).
- Cada PR puede tener su copia de prueba en Railway (ver `docs/PROBAR.md`).

## Convenciones

- Nunca inventar códigos de recambio OEM, precios OEM, tiempos de reparación ni datos de
  identificación del vehículo: son manuales hasta integrar un proveedor con licencia.
- Aislamiento por taller (tenant): toda consulta filtra por el taller del usuario.
- Textos de la app en italiano; todo texto nuevo, también en español en `lib/translations.ts`.
- Cambios de la API → añadir o ajustar un test en `apps/api/tests/`.
- Cambios de base de datos → migración Alembic nueva, nunca editar una ya publicada.
- Una factura emitida no vuelve a borrador; un presupuesto aprobado no se modifica.
- Nunca subas claves ni archivos `.env` al repositorio.
