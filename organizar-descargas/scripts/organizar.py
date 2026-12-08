#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Organiza archivos sueltos del nivel raíz de una carpeta mediante un plan declarativo.

Flujo de tres pasos, siempre en este orden:

  plan     Explora la carpeta objetivo y escribe un plan JSON editable (estado "draft").
           (aquí la persona ajusta destinos, elimina entradas o cambia el perfil)
  confirm  Valida el plan ajustado, fija la foto del estado previo y sella su huella
           (estado "confirmed"). Es el momento de la vista previa definitiva.
  apply    Comprueba que el disco y el plan siguen siendo los revisados y ejecuta
           exactamente esas entradas, sin reclasificar nada (sin --execute solo comprueba).

Reglas que el script se niega a romper:
  * Solo mueve archivos sueltos del nivel raíz; nunca toca el interior de carpetas.
  * Conserva siempre el nombre del archivo: el destino termina en el mismo nombre.
  * No sobrescribe: la colisión se detecta de forma atómica en el momento del move.
  * No sigue symlinks ni permite rutas que escapen de la carpeta objetivo.
  * Excluye ocultos, parciales de descarga y symlinks.

Solo usa la librería estándar de Python 3.9+. No borra, no copia ni ejecuta shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import unicodedata
from datetime import datetime, timezone

FORMAT = "organizar-descargas/plan-1"
DEFAULT_PLAN_BASENAME = "organizar-plan.json"
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INVALID = 3
EXIT_BLOCKED = 4

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROFILE = os.path.join(TOOL_DIR, os.pardir, "profiles", "default.json")

PROFILE_REQUIRED = (
    "name",
    "review_dir",
    "conflict_dir",
    "classified_root",
    "partial_suffixes",
    "categories",
    "themes",
)


class ToolError(Exception):
    """Error de uso, de plan o del entorno. Lleva su código de salida."""

    def __init__(self, message, code=EXIT_INVALID):
        Exception.__init__(self, message)
        self.code = code


# --------------------------------------------------------------------------- utils


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def say(kind, detail=""):
    text = "{0} {1}".format(kind, detail)
    print(text.rstrip(), flush=True)


def warn(detail):
    say("WARN", detail)


def sha256_bytes(payload):
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def norm_key(text):
    """Minúsculas, sin acentos y con separadores colapsados: base de todo matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    marks = []
    for ch in stripped.casefold():
        marks.append(ch if ch.isalnum() else " ")
    return " ".join("".join(marks).split())


def suffix_of(name):
    stem, sep, tail = name.rpartition(".")
    if not sep or not stem:
        return ""
    return tail.lower()


def read_json(path):
    try:
        with open(path, "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))
    except OSError as exc:
        raise ToolError("no se puede leer {0}: {1}".format(path, exc))
    except ValueError as exc:
        raise ToolError("JSON no válido en {0}: {1}".format(path, exc))


def write_json(path, payload):
    text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as exc:
        raise ToolError("no se puede escribir {0}: {1}".format(path, exc))


# ------------------------------------------------------------------ rutas relativas


def rel_parts(path, field):
    """Devuelve los componentes de una ruta relativa interna. Rechaza todo lo demás.

    Se exige: relativa, sin '..', sin '.', sin componentes vacíos, sin absoluto,
    sin ~, sin barras dobladas y sin nombres ocultos. Con esas cuatro cosas la
    ruta construida no puede salir de la carpeta objetivo por construcción.
    """
    if not isinstance(path, str) or not path:
        raise ToolError("{0}: debe ser una ruta relativa no vacía".format(field))
    if "\x00" in path:
        raise ToolError("{0}: carácter nulo en la ruta".format(field))
    if os.path.isabs(path) or path.startswith("~") or path.startswith("."):
        raise ToolError("{0}: debe ser relativa y sin punto inicial: {1}".format(field, path))
    normalized = path.replace(os.sep, "/")
    if "//" in normalized or normalized.endswith("/"):
        raise ToolError("{0}: ruta con separadores vacíos: {1}".format(field, path))
    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ToolError("{0}: componente no permitido en {1}".format(field, path))
        if part.startswith("."):
            raise ToolError("{0}: no se usan rutas ocultas: {1}".format(field, path))
    return parts


def join_rel(root, parts):
    return os.path.join(root, *parts)


def check_no_symlink(root, parts, field):
    """Ningún componente intermedio puede ser un symlink ni un no-directorio."""
    current = root
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise ToolError(
                "{0}: la ruta pasa por un symlink: {1}".format(field, os.path.relpath(current, root))
            )
        if index == len(parts) - 1:
            continue
        if os.path.lexists(current) and not os.path.isdir(current):
            raise ToolError(
                "{0}: hay un archivo donde hace falta una carpeta: {1}".format(
                    field, os.path.relpath(current, root)
                )
            )


def ensure_dirs(root, parts):
    """Crea las carpetas del destino sin seguir symlinks. Devuelve lo creado."""
    created = []
    current = root
    for part in parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise ToolError("no se crea dentro de un symlink: {0}".format(part))
        if os.path.isdir(current):
            continue
        if os.path.lexists(current):
            raise ToolError("existe un archivo donde hace falta una carpeta: {0}".format(part))
        try:
            os.mkdir(current)
        except OSError as exc:
            raise ToolError("no se puede crear {0}: {1}".format(part, exc))
        created.append(current)
    return created


# -------------------------------------------------------------------------- perfiles


def folder_keys(names):
    return [norm_key(name) for name in names if name]


def load_profile(path):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ToolError("el perfil debe ser un objeto JSON: {0}".format(path), EXIT_USAGE)
    missing = [key for key in PROFILE_REQUIRED if key not in data]
    if missing:
        raise ToolError(
            "perfil {0}: faltan claves {1}".format(path, ", ".join(missing)), EXIT_USAGE
        )

    for key in ("review_dir", "conflict_dir", "classified_root"):
        rel_parts(data[key], "perfil.{0}".format(key))

    categories = []
    seen_categories = set()
    for index, category in enumerate(data["categories"]):
        if not isinstance(category, dict) or not category.get("name"):
            raise ToolError("perfil: categories[{0}] necesita un nombre".format(index), EXIT_USAGE)
        name = category["name"]
        if norm_key(name) in seen_categories:
            raise ToolError("perfil: categoría duplicada {0}".format(name), EXIT_USAGE)
        seen_categories.add(norm_key(name))
        suffixes = [str(s).lower().lstrip(".") for s in category.get("suffixes", [])]
        categories.append(
            {
                "name": name,
                "keys": folder_keys([name] + list(category.get("aliases", []))),
                "suffixes": sorted(set(s for s in suffixes if s)),
            }
        )

    themes = []
    for index, theme in enumerate(data["themes"]):
        if not isinstance(theme, dict) or not theme.get("name"):
            raise ToolError("perfil: themes[{0}] necesita un nombre".format(index), EXIT_USAGE)
        tokens = [norm_key(token) for token in theme.get("tokens", [])]
        name = theme["name"]
        themes.append(
            {
                "name": name,
                "keys": folder_keys([name] + list(theme.get("aliases", []))),
                "tokens": sorted(set(token for token in tokens if token)),
                "category": theme.get("category"),
            }
        )
    if not themes:
        warn("el perfil no define temas: solo se agrupará por tipo")

    profile = {
        "name": str(data["name"]),
        "review_dir": data["review_dir"],
        "conflict_dir": data["conflict_dir"],
        "classified_root": data["classified_root"],
        "partial_suffixes": sorted(
            set(str(s).lower().lstrip(".") for s in data["partial_suffixes"] if s)
        ),
        "allow_create_dirs": bool(data.get("allow_create_dirs", True)),
        "categories": categories,
        "themes": themes,
    }
    return profile


def profile_descriptor(path):
    absolute = os.path.realpath(path)
    return {"name": None, "path": absolute, "sha256": sha256_file(absolute)}


def check_profile_unchanged(plan):
    """Si el perfil sigue accesible, no puede haber cambiado tras el plan."""
    record = plan.get("profile") or {}
    path = record.get("path")
    if not path or not os.path.isfile(path):
        warn("el perfil usado no está accesible; el plan se aplica con sus reglas ya fijadas")
        return
    if record.get("sha256") and sha256_file(path) != record["sha256"]:
        raise ToolError(
            "el perfil {0} cambió desde que se generó el plan: vuelve a generar el plan".format(path)
        )


# ---------------------------------------------------------------------------- escaneo


def scan_root(root, exclude_paths):
    """Archivos sueltos y carpetas reales del nivel raíz, con lo excluido y por qué."""
    loose, dirs, skipped = [], [], []
    try:
        entries = list(os.scandir(root))
    except OSError as exc:
        raise ToolError("no se puede listar {0}: {1}".format(root, exc))

    for entry in entries:
        name = entry.name
        path = os.path.join(root, name)
        if os.path.realpath(path) in exclude_paths:
            continue
        if name.startswith("."):
            if entry.is_file(follow_symlinks=False):
                skipped.append({"name": name, "reason": "oculto"})
            continue
        try:
            if entry.is_symlink():
                skipped.append({"name": name, "reason": "symlink"})
                continue
            if entry.is_dir(follow_symlinks=False):
                dirs.append(name)
                continue
            if entry.is_file(follow_symlinks=False):
                loose.append(name)
                continue
            skipped.append({"name": name, "reason": "especial"})
        except OSError as exc:
            skipped.append({"name": name, "reason": "ilegible: {0}".format(exc)})
    return sorted(loose), sorted(dirs), sorted(skipped, key=lambda item: item["name"])


def fingerprint(name, root):
    path = os.path.join(root, name)
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None
    return {
        "kind": "file",
        "size": info.st_size,
        "mtime_ns": info.st_mtime_ns,
    }


def fingerprint_matches(expected, actual):
    return bool(expected) and bool(actual) and expected == actual


# --------------------------------------------------------------------- clasificación


def index_dirs(dirs, protected_keys):
    """Carpeta existente por clave normalizada; dos carpetas con la misma clave son ambigua."""
    index = {}
    ambiguous = set()
    for name in dirs:
        key = norm_key(name)
        if key in protected_keys:
            continue
        if key in index:
            ambiguous.add(key)
        else:
            index[key] = name
    return index, ambiguous


def match_themes(name, themes):
    """Temas cuyo token aparece en el nombre normalizado, en el orden del perfil."""
    key = norm_key(name)
    hits = []
    for theme in themes:
        for token in theme["tokens"]:
            if token in key:
                hits.append(theme)
                break
    return hits


def category_by_suffix(suffix, categories):
    if not suffix:
        return None
    for category in categories:
        if suffix in category["suffixes"]:
            return category
    return None


def pick_existing(candidates, dir_index, dir_ambiguous):
    """Una sola carpeta existente de la lista de nombres aceptados; si no, None."""
    found = []
    for key in candidates:
        if key in dir_ambiguous:
            found.append(None)
            continue
        if key in dir_index:
            found.append(dir_index[key])
    unique = sorted(set(name for name in found if name))
    if None in found:
        return None, "varias carpetas existentes encajan igual"
    if len(unique) == 1:
        return unique[0], None
    if len(unique) > 1:
        return None, "varias carpetas existentes encajan igual: {0}".format(", ".join(unique))
    return None, None


def free_conflict_slot(root, conflict_parts, name, planned):
    """Hueco libre dentro de la carpeta de conflictos, sin renombrar el archivo."""
    step = 1
    while True:
        parts = list(conflict_parts) if step == 1 else list(conflict_parts) + [str(step)]
        candidate = "/".join(parts + [name])
        if not os.path.lexists(join_rel(root, parts + [name])) and candidate not in planned:
            return candidate
        step += 1
        if step > 500:
            raise ToolError("demasiados conflictos encadenados para {0}".format(name))


def classify(root, loose, dirs, profile, planned):
    """Propone destino por archivo. Prioridad: carpeta existente y tema antes que tipo.

    Orden de decisión:
      1. carpeta existente que encaja por tema
      2. carpeta existente que encaja por tipo
      3. carpeta nueva por tema   (bajo classified_root)
      4. carpeta nueva por tipo   (bajo classified_root)
      5. _Revisar
    Dos carpetas existentes que encajan igual es ambigüedad: va a revisión, no se elige.
    Si varios temas encajan, gana el primero del perfil: el orden del perfil es prioridad.
    """
    protected = set(folder_keys([profile["review_dir"], profile["conflict_dir"]]))
    dir_index, dir_ambiguous = index_dirs(dirs, protected)
    review_parts = rel_parts(profile["review_dir"], "perfil.review_dir")
    conflict_parts = rel_parts(profile["conflict_dir"], "perfil.conflict_dir")
    classified_parts = rel_parts(profile["classified_root"], "perfil.classified_root")

    entries = []
    for name in loose:
        suffix = suffix_of(name)
        if suffix and suffix in profile["partial_suffixes"]:
            continue

        theme_hits = match_themes(name, profile["themes"])
        theme = theme_hits[0] if theme_hits else None
        category = category_by_suffix(suffix, profile["categories"])

        destination, rule, note = None, None, None
        if len(theme_hits) > 1:
            note = "también encaja en: {0}".format(
                ", ".join(hit["name"] for hit in theme_hits[1:])
            )

        # 1 y 2. Primero las carpetas existentes: la relación temática manda sobre el tipo.
        for candidate, kind in ((theme, "tema"), (category, "tipo")):
            if candidate is None:
                continue
            folder, problem = pick_existing(candidate["keys"], dir_index, dir_ambiguous)
            if folder:
                destination = "/".join([folder, name])
                rule = "existente+{0}".format(kind)
                break
            if problem:
                rule = "ambiguo"
                note = problem
                break

        # 3 y 4. Sin encaje claro en lo existente: carpeta nueva por tema o por tipo.
        if destination is None and rule != "ambiguo":
            if theme and profile["allow_create_dirs"]:
                destination = "/".join(classified_parts + [theme["name"], name])
                rule = "nueva+tema"
            elif category and profile["allow_create_dirs"]:
                destination = "/".join(classified_parts + [category["name"], name])
                rule = "nueva+tipo"

        # 5. Sin evidencia suficiente o ambigüedad real: a revisión, sin forzar.
        if destination is None:
            destination = "/".join(review_parts + [name])
            rule = rule if rule == "ambiguo" else (note or "sin regla clara")

        try:
            dst_parts = rel_parts(destination, "destino")
            check_no_symlink(root, dst_parts, "destino")
        except ToolError as exc:
            destination = "/".join(review_parts + [name])
            rule = "sin regla clara"
            note = "destino rechazado: {0}".format(exc)
            dst_parts = rel_parts(destination, "destino")

        if os.path.lexists(join_rel(root, dst_parts)):
            destination = free_conflict_slot(root, conflict_parts, name, planned)
            planned.add(destination)
            entries.append(
                {
                    "src": name,
                    "dst": destination,
                    "rule": rule,
                    "disposition": "conflicto",
                    "note": "el destino propuesto ya existía"
                    if not note
                    else "{0}; el destino propuesto ya existía".format(note),
                    "src_fingerprint": fingerprint(name, root),
                    "status": "planificada",
                }
            )
            continue

        planned.add(destination)
        disposition = "revision" if dst_parts[0] == review_parts[0] else "movimiento"
        entries.append(
            {
                "src": name,
                "dst": destination,
                "rule": rule,
                "disposition": disposition,
                "note": note,
                "src_fingerprint": fingerprint(name, root),
                "status": "planificada",
            }
        )
    return entries


def build_plan(root, profile_path, profile, out_path):
    exclude = {os.path.realpath(out_path)} if os.path.lexists(out_path) else set()
    loose, dirs, skipped = scan_root(root, exclude)
    partials = []
    movable = []
    for name in loose:
        suffix = suffix_of(name)
        if suffix and suffix in profile["partial_suffixes"]:
            partials.append(name)
        else:
            movable.append(name)

    planned = set()
    entries = classify(root, movable, dirs, profile, planned)
    remaining = sorted(set(movable) - set(entry["src"] for entry in entries))

    plan = {
        "format": FORMAT,
        "created_at": now_iso(),
        "state": "draft",
        "target": root,
        "profile": dict(profile_descriptor(profile_path), name=profile["name"]),
        "policy": {
            "scope": "solo-archivos-sueltos-del-nivel-raiz",
            "preserve_names": True,
            "allow_create_dirs": profile["allow_create_dirs"],
            "skip_hidden": True,
            "skip_partial_suffixes": True,
            "skip_symlinks": True,
            "never_overwrite": True,
        },
        "context": {
            "carpetas_existentes": dirs,
            "excluidas": skipped,
            "parciales": partials,
            "sin_clasificar": remaining,
        },
        "entries": entries,
        "plan_id": None,
        "confirmed_plan_id": None,
        "confirmed_at": None,
        "applied_at": None,
        "notes": [],
    }
    plan["plan_id"] = compute_plan_id(plan)
    return plan


def compute_plan_id(plan):
    """Huella de la intención revisada: acciones + objetivo + perfil + política.

    No incluye huellas del disco ni estados: tocar el contenido de un archivo
    invalida la aplicación por comprobación de estado, no por cambio de plan.
    """
    core = {
        "format": plan.get("format"),
        "target": plan.get("target"),
        "profile": {
            "name": (plan.get("profile") or {}).get("name"),
            "sha256": (plan.get("profile") or {}).get("sha256"),
        },
        "policy": plan.get("policy"),
        "entries": [
            {
                "src": entry.get("src"),
                "dst": entry.get("dst"),
                "disposition": entry.get("disposition"),
            }
            for entry in plan.get("entries", [])
        ],
    }
    blob = json.dumps(core, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(blob.encode("utf-8"))


# --------------------------------------------------------------------- validaciones


def load_plan(path, expect_states=None):
    plan = read_json(path)
    if not isinstance(plan, dict) or plan.get("format") != FORMAT:
        raise ToolError(
            "{0} no es un plan {1}".format(path, FORMAT),
            EXIT_USAGE,
        )
    if expect_states and plan.get("state") not in expect_states:
        raise ToolError(
            "el plan está en estado {0} y esta acción exige {1}".format(
                plan.get("state"), " o ".join(expect_states)
            )
        )
    root = plan.get("target")
    if not isinstance(root, str) or not os.path.isdir(root):
        raise ToolError("la carpeta objetivo del plan ya no existe: {0}".format(root))
    if os.path.realpath(root) != root:
        raise ToolError("la carpeta objetivo del plan no coincide con su ruta real")
    entries = plan.get("entries")
    if not isinstance(entries, list):
        raise ToolError("el plan no tiene entradas")
    return plan


def validate_entry(root, entry):
    """Comprueba forma, nombre conservado, estado del origen y hueco del destino."""
    src_name = entry.get("src")
    dst = entry.get("dst")
    if not src_name or "/" in src_name or src_name.startswith("."):
        raise ToolError("entrada con origen inválido: {0!r}".format(src_name))
    src_parts = rel_parts(src_name, "origen")
    dst_parts = rel_parts(dst, "destino")
    if len(src_parts) != 1:
        raise ToolError("solo se mueven sueltos del nivel raíz: {0}".format(src_name))
    if src_parts[0] != dst_parts[-1]:
        raise ToolError(
            "el destino debe conservar el nombre: {0} -> {1}".format(src_parts[0], dst)
        )

    src_path = join_rel(root, src_parts)
    if os.path.islink(src_path):
        raise ToolError("el origen es un symlink: {0}".format(src_name))
    if not os.path.isfile(src_path):
        return "origen ausente o cambiado: {0}".format(src_name), src_path, dst_parts
    check_no_symlink(root, dst_parts, "destino")
    dst_path = join_rel(root, dst_parts)
    if os.path.lexists(dst_path):
        return "destino ocupado: {0}".format(dst), src_path, dst_parts
    return None, src_path, dst_parts


def validate_plan_shape(plan):
    """Unicidad de orígenes y destinos, y ningún destino sobre un origen del plan."""
    roots = set()
    dsts = set()
    for entry in plan["entries"]:
        src, dst = entry.get("src"), entry.get("dst")
        if src in roots:
            raise ToolError("origen duplicado en el plan: {0}".format(src))
        if dst in dsts:
            raise ToolError("destino duplicado en el plan: {0}".format(dst))
        roots.add(src)
        dsts.add(dst)
    overlap = roots & dsts
    if overlap:
        raise ToolError(
            "un destino coincide con un archivo que el plan también mueve: {0}".format(
                ", ".join(sorted(overlap))
            )
        )


def verify_entries(root, plan, verbose=True):
    """Primera fase de apply: verificar todo antes de mover nada. Devuelve los pendientes."""
    pending, problems = [], []
    for entry in plan["entries"]:
        if entry.get("status") not in (None, "planificada"):
            continue
        error, src_path, dst_parts = validate_entry(root, entry)
        if error is None:
            actual = fingerprint(entry["src"], root)
            if not fingerprint_matches(entry.get("src_fingerprint"), actual):
                error = "el archivo cambió desde la revisión: {0}".format(entry["src"])
        if error:
            problems.append((entry, error))
            if verbose:
                say("BLOQUEADA", "{0} -> {1} ({2})".format(entry["src"], entry["dst"], error))
            continue
        pending.append((entry, src_path, join_rel(root, dst_parts)))
        if verbose:
            say("LISTA", "{0} -> {1}".format(entry["src"], entry["dst"]))
    return pending, problems


def move_no_clobber(src_path, dst_path):
    """Move sin sobrescribir: reserva exclusiva del destino y rename atómico.

    O_EXCL garantiza que si algo (o alguien) ya ocupa el destino, fallamos antes
    de tocar nada. El placeholder es nuestro, así que el rename posterior no puede
    borrar datos ajenos ni en una colisión tardía.
    """
    try:
        handle = os.open(dst_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ToolError("destino ocupado: {0}".format(dst_path))
    except OSError as exc:
        raise ToolError("no se puede reservar el destino: {0} ({1})".format(dst_path, exc))
    reserved = True
    try:
        os.replace(src_path, dst_path)
        reserved = False
    except OSError as exc:
        if reserved:
            try:
                info = os.lstat(dst_path)
                if stat.S_ISREG(info.st_mode) and info.st_size == 0:
                    os.unlink(dst_path)
            except OSError:
                pass
        raise ToolError("no se pudo mover {0}: {1}".format(os.path.basename(src_path), exc))


# ----------------------------------------------------------------------- subcomandos


def print_summary(plan, title):
    dispositions, statuses = {}, {}
    for entry in plan["entries"]:
        for bucket, key in (
            (dispositions, entry.get("disposition")),
            (statuses, entry.get("status")),
        ):
            bucket[key] = bucket.get(key, 0) + 1
    context = plan.get("context") or {}
    excluded = context.get("excluidas") or []
    partials = context.get("parciales") or []
    detail = (
        "{0} entradas | movimientos {1} | revisión {2} | conflictos {3} | parciales {4} | ocultos y symlinks {5}".format(
            len(plan["entries"]),
            dispositions.get("movimiento", 0),
            dispositions.get("revision", 0),
            dispositions.get("conflicto", 0),
            len(partials),
            len(excluded),
        )
    )
    if statuses.get("aplicada") or statuses.get("bloqueada"):
        detail += " | aplicados {0} | bloqueados {1}".format(
            statuses.get("aplicada", 0), statuses.get("bloqueada", 0)
        )
    say(title, detail)


def render(plan):
    for entry in plan["entries"]:
        detail = "{0} -> {1}".format(entry.get("src"), entry.get("dst"))
        if entry.get("note"):
            detail += "  [{0}]".format(entry["note"])
        say((entry.get("disposition") or "entrada").upper(), detail)


def cmd_plan(args):
    root = os.path.realpath(args.target)
    if not os.path.isdir(root):
        raise ToolError("la carpeta objetivo no existe: {0}".format(args.target), EXIT_USAGE)
    profile_path = args.profile or DEFAULT_PROFILE
    if not os.path.isfile(profile_path):
        raise ToolError("perfil no encontrado: {0}".format(profile_path), EXIT_USAGE)
    profile = load_profile(profile_path)

    out_path = os.path.abspath(args.out or DEFAULT_PLAN_BASENAME)
    if os.path.lexists(out_path) and not args.force:
        raise ToolError(
            "{0} ya existe: usa --out para otro archivo o --force para regenerarlo".format(out_path),
            EXIT_USAGE,
        )

    say("OBJETIVO", root)
    say("PERFIL", "{0} ({1})".format(profile["name"], profile_path))
    plan = build_plan(root, profile_path, profile, out_path)
    render(plan)
    print_summary(plan, "PLAN")
    write_json(out_path, plan)
    say("ESCRITO", out_path)
    say(
        "SIGUIENTE",
        "ajusta el JSON si hace falta y ejecuta: confirm --plan {0}".format(out_path),
    )
    if os.path.dirname(out_path) == root:
        warn("el plan vive dentro de la carpeta objetivo; queda como archivo suelto")
    return EXIT_OK


def cmd_confirm(args):
    plan = load_plan(args.plan, expect_states=("draft",))
    root = plan["target"]
    check_profile_unchanged(plan)
    validate_plan_shape(plan)

    if not plan["entries"]:
        say("VACIO", "no hay archivos sueltos que mover")

    problems = []
    for entry in plan["entries"]:
        error, _src, _dst = validate_entry(root, entry)
        if error is None:
            entry["src_fingerprint"] = fingerprint(entry["src"], root)
            if entry["src_fingerprint"] is None:
                error = "el origen dejó de ser un archivo regular"
        if error:
            problems.append((entry, error))
        entry["status"] = "planificada"

    render(plan)
    if problems:
        write_json(args.plan, plan)
        say("PLAN_ID", "(sin sellar: el plan sigue en borrador)")
        for entry, error in problems:
            say("PROBLEMA", "{0}: {1}".format(entry["src"], error))
        raise ToolError(
            "{0} entradas no se pueden aplicar tal cual: corrígelas en el plan y vuelve a confirmar".format(
                len(problems)
            )
        )

    plan["plan_id"] = compute_plan_id(plan)
    plan["confirmed_plan_id"] = plan["plan_id"]
    plan["confirmed_at"] = now_iso()
    plan["state"] = "confirmed"
    plan.setdefault("notes", []).append("confirmada en {0}".format(plan["confirmed_at"]))
    write_json(args.plan, plan)

    say("PLAN_ID", plan["plan_id"])
    print_summary(plan, "CONFIRMADA")
    say("SIGUIENTE", "apply --plan {0} (sin --execute solo comprueba)".format(args.plan))
    return EXIT_OK


def cmd_revise(args):
    plan = load_plan(args.plan, expect_states=("confirmed",))
    plan["state"] = "draft"
    plan["confirmed_plan_id"] = None
    plan["confirmed_at"] = None
    plan.setdefault("notes", []).append(
        "reabierta a borrador en {0}{1}".format(
            now_iso(), ": " + args.note if args.note else ""
        )
    )
    write_json(args.plan, plan)
    say("REABIERTA", "{0} vuelve a borrador: ajusta y confirma otra vez".format(args.plan))
    return EXIT_OK


def cmd_apply(args):
    plan = load_plan(args.plan, expect_states=("confirmed",))
    root = plan["target"]
    check_profile_unchanged(plan)
    validate_plan_shape(plan)

    recomputed = compute_plan_id(plan)
    if recomputed != plan.get("confirmed_plan_id") or recomputed != plan.get("plan_id"):
        raise ToolError(
            "el plan cambió después de confirmarse (plan_id {0} != {1}): vuelve a confirmar".format(
                recomputed[:16], (plan.get("confirmed_plan_id") or "")[:16]
            )
        )

    pending, problems = verify_entries(root, plan)
    if problems:
        raise ToolError(
            "{0} entradas ya no coinciden con lo revisado; no se mueve nada".format(len(problems))
        )
    if not pending:
        say("NADA", "no hay entradas pendientes que aplicar")
        return EXIT_OK

    if not args.execute:
        print_summary(plan, "SIMULACIÓN")
        say("SIGUIENTE", "repite con --execute para mover {0} archivos".format(len(pending)))
        return EXIT_OK

    blocked = 0
    for entry, src_path, dst_path in pending:
        try:
            ensure_dirs(root, rel_parts(entry["dst"], "destino")[:-1])
            check_no_symlink(root, rel_parts(entry["dst"], "destino"), "destino")
            if os.path.lexists(dst_path):
                raise ToolError("destino ocupado")
            if not fingerprint_matches(
                entry.get("src_fingerprint"), fingerprint(entry["src"], root)
            ):
                raise ToolError("el archivo cambió durante la aplicación")
            move_no_clobber(src_path, dst_path)
        except ToolError as exc:
            entry["status"] = "bloqueada"
            entry["note"] = str(exc)
            blocked += 1
            say("BLOQUEADA", "{0} -> {1} ({2})".format(entry["src"], entry["dst"], exc))
            continue
        entry["status"] = "aplicada"
        entry["moved_at"] = now_iso()
        say("MOVIDO", "{0} -> {1}".format(entry["src"], entry["dst"]))

    plan["applied_at"] = now_iso()
    plan["state"] = "aplicado" if blocked == 0 else "aplicado-parcial"
    plan["notes"] = list(plan.get("notes") or [])
    plan["notes"].append(
        "aplicada en {0}: {1} movidos, {2} bloqueados".format(
            plan["applied_at"], len(pending) - blocked, blocked
        )
    )
    write_json(args.plan, plan)
    print_summary(plan, "APLICADO")
    return EXIT_BLOCKED if blocked else EXIT_OK


# ------------------------------------------------------------------------------- cli


def build_parser():
    parser = argparse.ArgumentParser(
        prog="organizar.py",
        description="Organiza archivos sueltos del nivel raíz mediante un plan revisable.",
        epilog="Flujo: plan -> (ajustar JSON) -> confirm -> apply --execute",
    )
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    plan = sub.add_parser("plan", help="explorar la carpeta y escribir un plan editable")
    plan.add_argument("--target", required=True, help="carpeta a organizar (obligatoria)")
    plan.add_argument("--profile", help="perfil JSON de reglas (por defecto profiles/default.json)")
    plan.add_argument("--out", help="archivo de plan (por defecto {0})".format(DEFAULT_PLAN_BASENAME))
    plan.add_argument("--force", action="store_true", help="regenerar sobre un plan existente")
    plan.set_defaults(func=cmd_plan)

    confirm = sub.add_parser("confirm", help="validar el plan ajustado y sellar su huella")
    confirm.add_argument("--plan", required=True, help="archivo de plan generado por 'plan'")
    confirm.set_defaults(func=cmd_confirm)

    revise = sub.add_parser(
        "revise",
        help="devolver un plan confirmado a borrador para seguir ajustándolo",
    )
    revise.add_argument("--plan", required=True, help="archivo de plan confirmado")
    revise.add_argument("--note", help="motivo del reabierto, se guarda en el plan")
    revise.set_defaults(func=cmd_revise)

    apply_ = sub.add_parser("apply", help="comprobar y ejecutar el plan confirmado")
    apply_.add_argument("--plan", required=True, help="archivo de plan confirmado")
    apply_.add_argument(
        "--execute", action="store_true", help="mover de verdad (sin esto solo comprueba)"
    )
    apply_.set_defaults(func=cmd_apply)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ToolError as exc:
        print("ERROR {0}".format(exc), file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
