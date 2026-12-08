---
name: organizar-descargas
description: >-
  Ordena archivos sueltos del nivel raíz de cualquier carpeta (Descargas, Escritorio,
  carpetas de proyecto) mediante un plan declarativo revisable: primero genera un
  plan JSON editable, después se confirma y solo entonces se ejecuta ese plan exacto.
  Usa cuando se pida ordenar, clasificar o limpiar una carpeta con archivos mezclados
  sin borrar, sin renombrar y sin sobrescribir nada.
---

# Organizar una carpeta con un plan revisable

El objetivo es dejar la raíz de una carpeta ordenada **sin decisiones arbitrarias** y sin
tocar nada que la persona no haya aprobado. Todo movimiento pasa antes por un archivo de
plan que se puede leer, editar y verificar.

Esta variante es genérica y compartible: no contiene rutas personales ni reglas de ningún
usuario concreto. Las reglas de clasificación viven en un archivo de datos (`profiles/*.json`).

## Piezas

```
scripts/organizar.py     CLI en Python 3.9+, solo librería estándar
profiles/default.json    perfil de ejemplo (categorías, alias, temas, sufijos parciales)
tests/selftest.py        suite de comprobaciones sobre directorios temporales
```

Salida del comando: líneas `TIPO detalle` legibles. El plan se escribe siempre en JSON.
Códigos de salida: `0` ok, `2` error de uso, `3` plan o entorno inválido (no se toca nada),
`4` aplicado con entradas bloqueadas.

## Invariantes que el script no rompe

- **Objetivo explícito.** `--target` es obligatorio. No se supone `~/Downloads` ni la
  carpeta de trabajo: si la persona no ha dicho qué carpeta, se le pregunta antes.
- **Solo sueltos del nivel raíz.** Nunca entra en carpetas ni mueve lo que ya está dentro.
- **Carpetas existentes antes que categorías por tipo.** Si ya hay una carpeta que encaja,
  se usa esa; las carpetas nuevas se crean solo dentro del contenedor del perfil.
- **Conserva los nombres.** El destino termina siempre en el mismo nombre del archivo; un
  plan con un archivo renombrado se rechaza.
- **No sobrescribe.** La ocupación del destino se comprueba de forma atómica en el instante
  del `rename`, no solo al planificar.
- **No sigue symlinks ni sale de la carpeta.** Rutas absolutas, `..`, componentes ocultos y
  destinos que atraviesan un symlink se rechazan.
- **Excluye ocultos, parciales de descarga y symlinks.** Quedan registrados en el plan con
  su motivo.
- **No borra nada.** La skill no elimina archivos en ningún paso.

## Flujo

### 1. Inspeccionar y generar el plan

```bash
python3 scripts/organizar.py plan --target "/ruta/de/la/carpeta" --out "/ruta/plan.json"
```

Lee la salida: `MOVIMIENTO` (clasificado con confianza), `REVISION` (duda), `CONFLICTO`
(destino ya ocupado), y el resumen. Revisa `context.excluidas` para ver qué quedó fuera.

### 2. Ajustar el plan (aquí está la decisión humana)

El plan es un JSON editable. Antes de confirmar se puede:

- cambiar el `dst` de cualquier entrada hacia una carpeta existente que el perfil no reconoce;
- borrar entradas que no se deban mover todavía;
- mover casos dudosos desde `_Revisar` a su carpeta real.

No hace falta ni conviene regenerar el plan desde cero: eso perdería los ajustes.

### 3. Confirmar: vista previa definitiva y sello

```bash
python3 scripts/organizar.py confirm --plan "/ruta/plan.json"
```

`confirm` valida forma y estado (rutas sin escape, sin symlinks, nombre conservado, origen
presente, destino libre), refresca la huella de cada archivo y fija `confirmed_plan_id`.
Si algo no cuadra, **no sella** el plan: devuelve `ERROR`, lo deja en borrador y lista los
`PROBLEMA`. Es el momento de volver al paso 2.

### 4. Aplicar exactamente lo confirmado

```bash
python3 scripts/organizar.py apply --plan "/ruta/plan.json"           # solo comprueba
python3 scripts/organizar.py apply --plan "/ruta/plan.json" --execute # mueve
```

`apply` vuelve a calcular la huella del plan y la compara con la sellada: si el JSON cambió
tras confirmarlo, se niega. Después verifica todas las entradas **antes** de mover la
primera: origen igual, destino libre, ninguna ruta atraviesa un symlink. Solo entonces ejecuta
los movimientos. No reclasifica nada: lo que no está en el plan no se toca, aunque encaje.

Si quieres seguir ajustando después de confirmar, reabre el plan sin perder tus cambios:

```bash
python3 scripts/organizar.py revise --plan "/ruta/plan.json" --note "cambio de criterio"
```

### 5. Validar el resultado

```bash
find "/ruta/de/la/carpeta" -maxdepth 1 -type f ! -name '.*' | sort
```

- Deben quedar solo ocultos, parciales, symlinks y lo excluido a propósito.
- Revisa el contenido de `_Revisar` con la persona: son casos sin evidencia suficiente.
- El plan aplicado queda como registro `src -> dst` de todo lo movido.

## Clasificación

Orden de decisión por archivo (el primero que gana manda):

1. carpeta existente que encaja por **tema**;
2. carpeta existente que encaja por **tipo** (sufijo);
3. carpeta nueva por tema bajo `classified_root`;
4. carpeta nueva por tipo bajo `classified_root`;
5. `_Revisar`.

Dos carpetas existentes que encajan igual no se resuelven a dedo: van a `_Revisar` con la
nota del motivo. Si varios temas encajan, gana el primero del perfil: **el orden del perfil
es la prioridad**. Los temas se buscan como subcadenas del nombre normalizado (minúsculas,
sin acentos, separadores colapsados), así que `factura`, `Factura_2026` y `FACTURA.pdf`
coinciden.

## Personalización (son datos, no código)

Copia `profiles/default.json` y edítala. Nada de esta skill necesita tocarse para adaptarla
a otra persona o a otro idioma.

```json
{
  "name": "mi-perfil",
  "review_dir": "_Revisar",
  "conflict_dir": "_Revisar/Conflictos",
  "classified_root": "Archivos sueltos clasificados",
  "allow_create_dirs": true,
  "partial_suffixes": ["crdownload", "part", "tmp"],
  "categories": [
    {"name": "Audio", "aliases": ["audio", "musica"], "suffixes": ["mp3", "wav"]}
  ],
  "themes": [
    {"name": "Facturas", "aliases": ["facturas"], "tokens": ["factura", "invoice"]}
  ]
}
```

- `aliases`: nombres de carpeta existentes que cuentan como esa categoría o tema.
- `tokens`: fragmentos de nombre que identifican el tema. Aquí va lo personal (clientes,
  series, proyectos); el perfil de ejemplo solo trae temas genéricos.
- `allow_create_dirs: false` deja la operación en solo-llenar-carpetas-existentes.
- El perfil usado queda registrado con su SHA-256 en el plan: si cambia entre `plan` y
  `apply`, la ejecución se niega.

## Probar

```bash
python3 tests/selftest.py
```

Cubre: prioridad de carpetas existentes y temas, ambigüedad a revisión, ajustes manuales del
plan, conflictos al planar y colisiones tardías, rechazo de destinos ocupados, de rutas que
escapan, de symlinks intermedios, de renombrados, de planes alterados tras confirmar y de
orígenes modificados. Todo en directorios temporales, sin tocar datos reales.

## Límites reales

- **Un plan ya aplicado no se reabre.** `revise` solo devuelve a borrador un plan confirmado.
  Si la aplicación quedó parcial, se genera un plan nuevo sobre el estado actual.
- **Un nivel.** Solo ve archivos sueltos de la raíz; no reorganiza subcarpetas anidadas.
- **No renombra ni fusiona.** Si dos archivos distintos deben acabar con el mismo nombre, la
  skill lo deriva a un conflicto y decide la persona.
- **Sin deshacer automático.** `apply` no revierte; el plan aplicado es el registro para
  revertir a mano. La reserva del destino crea un archivo vacío momentáneo: si el proceso muere
  justo ahí, puede quedar un archivo vacío en el destino.
- **Mismo volumen.** Los movimientos son `rename` dentro de la carpeta objetivo; no copia
  entre discos.
- **Carrera con otros procesos.** Lo que otra aplicación mueva mientras se aplica el plan se
  detecta y bloquea entrada a entrada, pero no es un sistema transaccional.
- **Competencia local hostil fuera del alcance.** Las comprobaciones cierran symlinks y
  colisiones habituales; no protegen contra otro usuario con privilegios que manipule el
  árbol en plena ejecución.
- **Sufijos compuestos.** `archivo.tar.gz` se clasifica por `gz`.
- El archivo de plan escribe dentro de la carpeta objetivo si se indica `--out` allí: queda
  como suelto y se excluye automáticamente de planes posteriores.
