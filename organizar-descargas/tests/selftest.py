#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas de humo del organizador: flujo completo, ajustes, conflictos y rechazos.

No necesita red ni dependencias. Cada caso monta su propio directorio temporal.

  python3 tests/selftest.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, os.pardir, "scripts", "organizar.py")
PROFILE = os.path.join(HERE, os.pardir, "profiles", "default.json")

RESULTS = []
FAILED = 0


def check(name, condition, detail=""):
    global FAILED
    ok = bool(condition)
    if not ok:
        FAILED += 1
    RESULTS.append((ok, name, detail))
    print("{0} {1}{2}".format("PASS" if ok else "FAIL", name, "  <- " + detail if detail and not ok else ""))


def sandbox():
    root = tempfile.mkdtemp(prefix="organizar-test-")
    return os.path.realpath(root)


def touch(path, content="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def run(*args, expect=None):
    proc = subprocess.run(
        [sys.executable, SCRIPT] + list(args),
        capture_output=True,
        text=True,
    )
    if expect is not None and proc.returncode != expect:
        raise AssertionError(
            "salida {0} esperada, hubo {1}\ncmd: {2}\nstdout:\n{3}\nstderr:\n{4}".format(
                expect, proc.returncode, " ".join(args), proc.stdout, proc.stderr
            )
        )
    return proc


def plan(root, out, **kwargs):
    args = ["plan", "--target", root, "--out", out]
    if kwargs.get("profile"):
        args += ["--profile", kwargs["profile"]]
    if kwargs.get("force"):
        args += ["--force"]
    return run(*args, expect=kwargs.get("expect", 0))


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def tree(root):
    found = []
    for base, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(base, name)
            found.append(os.path.relpath(full, root))
    return sorted(found)


def entries_by_src(plan_data):
    return dict((entry["src"], entry) for entry in plan_data["entries"])


# --------------------------------------------------------------------- casos


def case_prioridad_y_exclusiones():
    root = sandbox()
    try:
        touch(os.path.join(root, "Audio", "pista.wav"), "interior")
        touch(os.path.join(root, "Proyecto", "leer.md"), "interior")
        touch(os.path.join(root, "cancion.mp3"))
        touch(os.path.join(root, "Foto 1.JPEG"))
        touch(os.path.join(root, "sin-extension"))
        touch(os.path.join(root, ".DS_Store"))
        touch(os.path.join(root, "video.mp4.crdownload"))
        os.symlink(os.path.join(root, "cancion.mp3"), os.path.join(root, "apunte.mp3"))

        out = os.path.join(root, "plan.json")
        plan(root, out)
        data = load(out)
        by_src = entries_by_src(data)

        check("solo se planifican sueltos de raíz", set(by_src) == {
            "cancion.mp3", "Foto 1.JPEG", "sin-extension"
        }, str(sorted(by_src)))
        check("carpeta existente por tipo gana", by_src["cancion.mp3"]["dst"] == "Audio/cancion.mp3",
              by_src["cancion.mp3"]["dst"])
        check("regla registrada", by_src["cancion.mp3"]["rule"] == "existente+tipo",
              by_src["cancion.mp3"]["rule"])
        check("sin regla clara va a revisión", by_src["sin-extension"]["disposition"] == "revision",
              by_src["sin-extension"]["dst"])
        check("nuevo destino bajo contenedor común", by_src["Foto 1.JPEG"]["dst"].startswith(
            "Archivos sueltos clasificados/Imagen/"))
        excluded = dict((item["name"], item["reason"]) for item in data["context"]["excluidas"])
        check("ocultos excluidos", excluded.get(".DS_Store") == "oculto", str(excluded))
        check("symlinks excluidos", excluded.get("apunte.mp3") == "symlink", str(excluded))
        check("parciales excluidos", data["context"]["parciales"] == ["video.mp4.crdownload"],
              str(data["context"]["parciales"]))

        confirmed = run("confirm", "--plan", out, expect=0).stdout
        check("el resumen cuenta disposiciones y exclusiones",
              "movimientos 2" in confirmed and "revisión 1" in confirmed
              and "parciales 1" in confirmed and "ocultos y symlinks 2" in confirmed,
              confirmed.strip())
        run("apply", "--plan", out, expect=0)
        check("apply sin --execute no mueve nada", os.path.isfile(os.path.join(root, "cancion.mp3")))

        run("apply", "--plan", out, "--execute", expect=0)
        listing = tree(root)
        check("move aplicado", "Audio/cancion.mp3" in listing, str(listing))
        check("interior de carpetas intacto", "Audio/pista.wav" in listing and "Proyecto/leer.md" in listing)
        check("nombres conservados", all(entry["dst"].endswith("/" + entry["src"])
                                        for entry in load(out)["entries"]))
        check("excluidos siguen en su sitio", os.path.isfile(os.path.join(root, "video.mp4.crdownload"))
              and os.path.islink(os.path.join(root, "apunte.mp3")))

        run("plan", "--target", root, "--out", out, "--force", expect=0)
        check("plan posterior ya no tiene nada que mover", load(out)["entries"] == [],
              str(load(out)["entries"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_tema_existente_y_personalizacion():
    root = sandbox()
    perfil = os.path.join(root, "perfil-personalizado.json")
    try:
        custom = {
            "name": "prueba",
            "review_dir": "Por ver",
            "conflict_dir": "Por ver/Choques",
            "classified_root": "Ordenado",
            "partial_suffixes": ["part"],
            "categories": [{"name": "Audio", "aliases": ["audio", "musica"], "suffixes": ["mp3"]}],
            "themes": [
                {"name": "Obra lunar", "aliases": ["obra"], "tokens": ["luna", "moon"]},
                {"name": "Podcast", "aliases": ["podcast"], "tokens": ["podcast"]},
            ],
        }
        with open(perfil, "w", encoding="utf-8") as handle:
            json.dump(custom, handle, ensure_ascii=False)

        target = os.path.join(root, "caja")
        os.makedirs(os.path.join(target, "Obra lunar"))
        touch(os.path.join(target, "Notas LUNA 2026.txt"))
        touch(os.path.join(target, "podcast-cap-04.mp4"))
        touch(os.path.join(target, "mix.mp3"))
        touch(os.path.join(target, "sin-regla.xyz"))

        out = os.path.join(target, "plan.json")
        plan(target, out, profile=perfil)
        by_src = entries_by_src(load(out))
        check("carpeta existente por tema antes que por tipo",
              by_src["Notas LUNA 2026.txt"]["dst"] == "Obra lunar/Notas LUNA 2026.txt",
              by_src["Notas LUNA 2026.txt"]["dst"])
        check("tema sin carpeta usa el contenedor del perfil",
              by_src["podcast-cap-04.mp4"]["dst"] == "Ordenado/Podcast/podcast-cap-04.mp4",
              by_src["podcast-cap-04.mp4"]["dst"])
        check("tipo conocido usa el contenedor del perfil",
              by_src["mix.mp3"]["dst"] == "Ordenado/Audio/mix.mp3", by_src["mix.mp3"]["dst"])
        check("la carpeta de revisión sale del perfil",
              by_src["sin-regla.xyz"]["dst"] == "Por ver/sin-regla.xyz",
              by_src["sin-regla.xyz"]["dst"])
        run("confirm", "--plan", out, expect=0)
        run("apply", "--plan", out, "--execute", expect=0)
        listing = tree(target)
        check("perfil personalizado aplicado", "Obra lunar/Notas LUNA 2026.txt" in listing, str(listing))
        check("no se crea nunca _Revisar si el perfil dice otro nombre",
              not any(item.startswith("_Revisar") for item in listing))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_ambiguedad_a_revision():
    root = sandbox()
    try:
        # Dos carpetas existentes que encajan con la misma categoría: no se elige una.
        perfil = os.path.join(root, "perfil-ambiguo.json")
        with open(perfil, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "name": "ambiguo",
                    "review_dir": "_Revisar",
                    "conflict_dir": "_Revisar/Conflictos",
                    "classified_root": "Ordenado",
                    "partial_suffixes": ["part"],
                    "categories": [
                        {"name": "Audio", "aliases": ["audio", "musica", "sonido"], "suffixes": ["mp3"]}
                    ],
                    "themes": [],
                },
                handle,
                ensure_ascii=False,
            )
        os.makedirs(os.path.join(root, "Audio"))
        os.makedirs(os.path.join(root, "Sonido"))
        touch(os.path.join(root, "demo.mp3"))
        out = os.path.join(root, "plan.json")
        plan(root, out, profile=perfil)
        entry = entries_by_src(load(out))["demo.mp3"]
        check("dos carpetas que encajan igual van a revisión",
              entry["dst"] == "_Revisar/demo.mp3" and entry["rule"] == "ambiguo",
              "{0} / {1}".format(entry["dst"], entry["rule"]))
        check("la ambigüedad explica el motivo", "encajan igual" in (entry["note"] or ""),
              str(entry["note"]))

        # Orden del perfil = prioridad entre temas.
        perfil2 = os.path.join(root, "perfil-orden.json")
        with open(perfil2, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "name": "orden",
                    "review_dir": "_Revisar",
                    "conflict_dir": "_Revisar/Conflictos",
                    "classified_root": "Ordenado",
                    "partial_suffixes": ["part"],
                    "categories": [],
                    "themes": [
                        {"name": "Clientes", "tokens": ["factura"]},
                        {"name": "Fiscal", "tokens": ["factura", "2026"]},
                    ],
                },
                handle,
                ensure_ascii=False,
            )
        touch(os.path.join(root, "Factura 2026.pdf"))
        plan(root, out, profile=perfil2, force=True)
        entry = entries_by_src(load(out))["Factura 2026.pdf"]
        check("el primer tema del perfil gana", entry["dst"] == "Ordenado/Clientes/Factura 2026.pdf",
              entry["dst"])
        check("se deja constancia del segundo tema", "Fiscal" in (entry["note"] or ""),
              str(entry["note"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_conflicto_al_planar():
    root = sandbox()
    try:
        touch(os.path.join(root, "Audio", "cancion.mp3"), "viejo")
        touch(os.path.join(root, "cancion.mp3"), "nuevo")
        out = os.path.join(root, "plan.json")
        plan(root, out)
        entry = entries_by_src(load(out))["cancion.mp3"]
        check("colisión detectada al planar", entry["disposition"] == "conflicto", entry["dst"])
        check("el conflicto se resuelve en hueco aparte", entry["dst"].startswith("_Revisar/Conflictos"),
              entry["dst"])
        run("confirm", "--plan", out, expect=0)
        run("apply", "--plan", out, "--execute", expect=0)
        check("no se sobrescribe el archivo previo",
              open(os.path.join(root, "Audio", "cancion.mp3")).read() == "viejo")
        check("el conflicto queda aislado con su nombre",
              os.path.isfile(os.path.join(root, "_Revisar", "Conflictos", "cancion.mp3")))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_ajuste_manual_del_plan():
    root = sandbox()
    try:
        os.makedirs(os.path.join(root, "Audio"))
        touch(os.path.join(root, "cancion.mp3"))
        touch(os.path.join(root, "extra.bin"))
        out = os.path.join(root, "plan.json")
        plan(root, out)
        data = load(out)
        data["entries"][0]["dst"] = "Audio/renombrada.mp3"
        save(out, data)
        proc = run("confirm", "--plan", out, expect=3)
        check("renombrar en el destino se rechaza", "conservar el nombre" in proc.stderr,
              proc.stderr.strip())

        data = load(out)
        objetivo = [entry for entry in data["entries"] if entry["src"] == "cancion.mp3"][0]
        os.makedirs(os.path.join(root, "Entregables"))
        objetivo["dst"] = "Entregables/cancion.mp3"
        data["entries"] = [entry for entry in data["entries"] if entry["src"] != "extra.bin"]
        save(out, data)
        run("confirm", "--plan", out, expect=0)
        run("apply", "--plan", out, "--execute", expect=0)
        listing = tree(root)
        check("se aplica el destino ajustado", "Entregables/cancion.mp3" in listing, str(listing))
        check("lo eliminado del plan no se toca", os.path.isfile(os.path.join(root, "extra.bin")))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_tampering_y_estado():
    root = sandbox()
    try:
        touch(os.path.join(root, "cancion.mp3"), "uno")
        touch(os.path.join(root, ".otro.flac"), "dos")
        out = os.path.join(root, "plan.json")
        plan(root, out)
        run("confirm", "--plan", out, expect=0)

        data = load(out)
        data["entries"][0]["dst"] = "Audio/cancion.mp3"
        save(out, data)
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("aplicar un plan editado tras confirmarse se rechaza",
              "cambió después de confirmarse" in proc.stderr, proc.stderr.strip())
        check("no se mueve nada al rechazar", os.path.isfile(os.path.join(root, "cancion.mp3")))

        run("revise", "--plan", out, expect=0)
        run("confirm", "--plan", out, expect=0)
        touch(os.path.join(root, "cancion.mp3"), "contenido distinto")
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("un origen cambiado tras confirmar bloquea la aplicación",
              "no coinciden" in proc.stderr, proc.stderr.strip())
        check("el contenido alterado sobrevive intacto",
              open(os.path.join(root, "cancion.mp3")).read() == "contenido distinto")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_destino_ocupado_tarde():
    root = sandbox()
    try:
        touch(os.path.join(root, "cancion.mp3"), "nuevo")
        out = os.path.join(root, "plan.json")
        plan(root, out)
        run("confirm", "--plan", out, expect=0)
        data = load(out)
        dst = os.path.join(root, data["entries"][0]["dst"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        touch(dst, "ajeno")
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("destino ocupado tras confirmar: se niega", "destino ocupado" in proc.stdout + proc.stderr,
              proc.stdout + proc.stderr)
        check("el archivo ajeno no se sobrescribe", open(dst).read() == "ajeno")
        check("el origen no se mueve", os.path.isfile(os.path.join(root, "cancion.mp3")))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_symlinks_y_rutas():
    root = sandbox()
    try:
        outside = os.path.join(root, "..", "fuera-de-la-caja")
        touch(os.path.join(outside, "vecino.txt"), "importante")
        touch(os.path.join(root, "documento.pdf"))
        out = os.path.join(root, "plan.json")

        for bad in ["../../fuera-de-la-caja/documento.pdf", os.path.join(outside, "documento.pdf"),
                    "Destino/../documento.pdf", ".oculto/documento.pdf", "Documentos//documento.pdf"]:
            plan(root, out, force=True)
            data = load(out)
            data["entries"][0]["dst"] = bad
            save(out, data)
            proc = run("confirm", "--plan", out, expect=3)
            check("destino rechazado: {0}".format(bad), "ERROR" in proc.stderr, proc.stderr.strip())
            check("nada se escapó de la caja: {0}".format(bad),
                  os.path.isfile(os.path.join(root, "documento.pdf"))
                  and open(os.path.join(outside, "vecino.txt")).read() == "importante")

        plan(root, out, force=True)
        data = load(out)
        data["entries"][0]["dst"] = "Peligroso/documento.pdf"
        save(out, data)
        run("confirm", "--plan", out, expect=0)
        real = os.path.join(root, "Peligroso")
        if os.path.lexists(real):
            shutil.rmtree(real)
        os.symlink(outside, real)
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("symlink intermedio en el destino se rechaza",
              "symlink" in proc.stdout + proc.stderr, proc.stdout + proc.stderr)
        check("no se escribió fuera de la caja", not os.path.exists(os.path.join(outside, "documento.pdf")))
        check("el origen sigue en su sitio", os.path.isfile(os.path.join(root, "documento.pdf")))

        # Un archivo nuevo que aparece tras confirmar no se reclasifica ni se toca.
        plan(root, out, force=True)
        run("confirm", "--plan", out, expect=0)
        touch(os.path.join(root, "recien-llegado.mp3"), "nuevo")
        run("apply", "--plan", out, "--execute", expect=0)
        check("lo que aparece después de confirmar queda intacto en raíz",
              os.path.isfile(os.path.join(root, "recien-llegado.mp3")))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_perfil_y_plan_protected():
    root = sandbox()
    try:
        touch(os.path.join(root, "audio.mp3"))
        out = os.path.join(root, "plan.json")
        proc = plan(root, out, profile=os.path.join(root, "no-existe.json"), expect=2)
        check("perfil inexistente se reporta como error de uso",
              "perfil no encontrado" in proc.stderr, proc.stderr.strip())
        plan(root, out)
        proc = run("plan", "--target", root, "--out", out, expect=2)
        check("no se pisa un plan ya generado sin decirlo", "ya existe" in proc.stderr,
              proc.stderr.strip())
        plan(root, out, force=True)
        check("regenerar a propósito vuelve al estado borrador", load(out)["state"] == "draft",
              load(out)["state"])
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("apply exige un plan confirmado", "estado draft" in proc.stderr, proc.stderr.strip())
        bad_profile = os.path.join(root, "roto.json")
        touch(bad_profile, "{}")
        proc = plan(root, out, profile=bad_profile, force=True, expect=2)
        check("un perfil sin claves obligatorias se rechaza", "faltan claves" in proc.stderr,
              proc.stderr.strip())
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_nombres_dificiles():
    root = sandbox()
    try:
        touch(os.path.join(root, "-rumo.md"), "a")
        touch(os.path.join(root, "ñandú 2026 — informe.pdf"), "b")
        touch(os.path.join(root, "con 'comillas' y $ dólar.txt"), "c")
        out = os.path.join(root, "plan.json")
        plan(root, out)
        run("confirm", "--plan", out, expect=0)
        run("apply", "--plan", out, "--execute", expect=0)
        listing = tree(root)
        check("nombres raros conservados tras el move",
              any(item.endswith("-rumo.md") for item in listing)
              and any("ñandú" in item for item in listing)
              and any("$ dólar" in item for item in listing),
              str(listing))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(os.path.join(root, "..", "fuera-de-la-caja"), ignore_errors=True)


def case_colision_tardia_y_aplicacion_parcial():
    root = sandbox()
    audio = os.path.join(root, "Audio")
    try:
        sys.path.insert(0, os.path.abspath(SCRIPT.replace(os.path.basename(SCRIPT), "")))
        import organizar  # noqa: E402

        touch(os.path.join(root, "libre.mp3"), "nuevo")
        touch(os.path.join(root, "escritorio.txt"), "ajeno")
        failed = None
        try:
            organizar.move_no_clobber(os.path.join(root, "libre.mp3"),
                                      os.path.join(root, "escritorio.txt"))
        except organizar.ToolError as exc:
            failed = str(exc)
        check("la reserva atómica del destino nunca sobrescribe",
              failed is not None and "destino ocupado" in failed, str(failed))
        check("el archivo ajeno conserva su contenido",
              open(os.path.join(root, "escritorio.txt")).read() == "ajeno")
        check("el origen no se pierde cuando el destino está ocupado",
              os.path.isfile(os.path.join(root, "libre.mp3")))
        os.unlink(os.path.join(root, "libre.mp3"))

        # Aplicación parcial: un destino inaccesible bloquea su entrada, no el resto.
        os.makedirs(audio)
        os.unlink(os.path.join(root, "escritorio.txt"))
        touch(os.path.join(root, "a.mp3"))
        touch(os.path.join(root, "b.mp3"))
        touch(os.path.join(root, "nota.xyz"))
        out = os.path.join(root, "plan.json")
        plan(root, out)
        run("confirm", "--plan", out, expect=0)
        os.chmod(audio, 0o500)
        proc = run("apply", "--plan", out, "--execute", expect=4)
        listing = tree(root)
        check("una entrada bloqueada no detiene las demás",
              "_Revisar/nota.xyz" in listing, str(listing))
        check("las entradas bloqueadas siguen en raíz",
              os.path.isfile(os.path.join(root, "a.mp3")) and os.path.isfile(os.path.join(root, "b.mp3")),
              proc.stdout)
        check("el plan queda marcado como aplicado parcial",
              load(out)["state"] == "aplicado-parcial", load(out)["state"])
        check("no se escribe dentro de un destino inaccesible",
              not os.path.exists(os.path.join(audio, "a.mp3")))
        proc = run("apply", "--plan", out, "--execute", expect=3)
        check("reaplicar un plan ya aplicado se rechaza", "estado" in proc.stderr, proc.stderr.strip())
    finally:
        for base, dirs, _files in os.walk(root):
            for name in dirs:
                try:
                    os.chmod(os.path.join(base, name), 0o755)
                except OSError:
                    pass
        os.chmod(root, 0o755)
        shutil.rmtree(root, ignore_errors=True)


def main():
    print("python {0} | script {1}".format(sys.version.split()[0], SCRIPT))
    for case in [
        case_prioridad_y_exclusiones,
        case_tema_existente_y_personalizacion,
        case_ambiguedad_a_revision,
        case_conflicto_al_planar,
        case_ajuste_manual_del_plan,
        case_tampering_y_estado,
        case_destino_ocupado_tarde,
        case_symlinks_y_rutas,
        case_colision_tardia_y_aplicacion_parcial,
        case_perfil_y_plan_protected,
        case_nombres_dificiles,
    ]:
        print("\n# {0}".format(case.__name__))
        try:
            case()
        except Exception as exc:  # noqa: BLE001 - el selftest debe reportar, no explotar
            check("{0} sin excepción".format(case.__name__), False, repr(exc))
    passed = len(RESULTS) - FAILED
    print("\n{0} comprobaciones: {1} ok, {2} fallidas".format(len(RESULTS), passed, FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
