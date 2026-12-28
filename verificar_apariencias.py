# -*- coding: utf-8 -*-
"""
CONTRATO: LAS APARIENCIAS DEL NOMBRE Y EL NÚMERO SE COPIAN SOLAS — `py verificar_apariencias.py [efectos|rellenos|copias]`

MAPA 830. Artes hechos con Illustrator 2026 (`pruebas_apariencias/`, sin nada del usuario), leídos y
estampados con OTRO nombre por los dos motores (Python y navegador):
  · efectos.pdf  — sombra difuminada (nombre, número, grupo, con borde) y resplandor;
  · rellenos.pdf — patrones (lisos, con degradados y con transparencias), tinta plana y degradados;
  · copias.pdf   — copia corrida, copias agrandadas, y lo que NO se puede (desenfoque, desvanecido, brillo interior).
Se exige:
  1. la LECTURA: lo mismo en los dos, cada efecto reconocido con lo que se puso en Illustrator, y aviso
     sólo donde de verdad no se puede;
  2. el ESTAMPADO letra por letra y la pieza dibujada igual;
  3. 🔴 LA HOJA: cada pieza girada en la mesa se ve igual que suelta (un degradado no se mueve con el
     `cm` de la hoja: en la 829 cada nombre tomaba el pedazo de la punta de la mesa), y el aplanado
     para el RIP no cambia nada. Todo vector: ni una imagen nueva.

⚠️ No toca nada del usuario: el molde se COPIA a un temporal y `db` es un doble (nada de MSSQL).
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

import verificar_navegador_pieza_a as V        # el doble de `db`, el molde y la comparación de píxeles

import pymupdf as fitz                         # noqa: E402
import motor_pedido as MP                      # noqa: E402
import aplanar_rip                             # noqa: E402
from hoja_pike import componer_hoja_sello       # noqa: E402

AQUI = os.path.dirname(os.path.abspath(__file__))
PRUEBAS = os.path.join(AQUI, "frontend", "src", "motor", "pruebas")
ok = V.ok
CAPA = MP._CLAVE_CAPA
# qué pieza estampa cada mesa del arte (en dos talles, así una sale achicada)
MESAS = {"efectos": [1, 2, 3, 4, 5, 6], "rellenos": [1, 2, 3, 4, 5, 6], "copias": [3, 4]}


def _lectura(nombre, pas, avisos):
    """Cada efecto, con lo que se puso en Illustrator (`s`, `dx`, `dy` en fracción del cuerpo del texto)."""
    def e(mesa, capa):
        return next((p for p in pas.get(str(mesa), {}).get(CAPA + capa, []) if p["t"] == "e"), None)

    def sombra(mesa, capa, s, dx, dy, tol, de="f"):
        p = e(mesa, capa)
        bien = p is not None and p["de"] == de and abs(p["s"] - s) < tol and abs(p["dx"] - dx) < tol and abs(p["dy"] - dy) < tol
        ok(bien, f"mesa {mesa} «{capa}»: sombra difuminada {s:.3f}, corrida {dx:+.3f}/{dy:+.3f} → "
                 + (f"{p['s']:.3f}, {p['dx']:+.3f}/{p['dy']:+.3f} ({p['de']})" if p else "NO reconocida"))
    if nombre == "efectos":
        sombra(1, "nombre", 3 / 60, 4 / 60, -5 / 60, 0.012)
        sombra(1, "numero", 6 / 150, 9 / 150, -9 / 150, 0.006)
        sombra(2, "nombre", 1.5 / 60, 2 / 60, -2 / 60, 0.012)
        sombra(3, "numero", 12 / 150, -8 / 150, -6 / 150, 0.006)
        sombra(4, "numero", 5 / 150, 7 / 150, -7 / 150, 0.006)
        sombra(5, "nombre", 5 / 60, 7 / 60, -7 / 60, 0.012, de="t")
        sombra(6, "nombre", 6 / 60, 0, 0, 0.012)
        ok(e(2, "numero") is None, "mesa 2 «numero» no tiene efecto y no se le inventa ninguno")
        ok(not avisos, f"ningún aviso: todo se copia ({avisos})")
    elif nombre == "rellenos":
        for m in (1, 2, 3, 4, 6):
            for c in ("nombre", "numero"):
                p = pas[str(m)][CAPA + c][0]
                ok(p.get("grad") is not None, f"mesa {m} «{c}»: " + ("degradado" if m == 6 else "patrón") + " copiado")
        ok(pas["5"][CAPA + "nombre"][0]["color"] == ["k", [0.1, 0.9, 0, 0.2]], "🔴 la tinta plana sale con su CMYK, no en blanco")
        ok(pas["5"][CAPA + "numero"][0]["color"] == ["k", [0.05, 0.45, 0, 0.1]], "   y al 50 % también")
        ok(pas["6"][CAPA + "nombre"][0]["color"] == ["k", [0, 0.9, 0.8, 0]], "   el degradado de dos tintas empieza en su color")
        ok(not avisos, f"ningún aviso: todo se copia ({avisos})")
    else:
        q = pas["3"][CAPA + "copia corrida"]
        ok(len(q) == 2 and abs(q[1]["dx"] + 0.067) < 0.001, "la copia corrida son dos capas del mismo color")
        q = pas["4"][CAPA + "copia escalada"]
        ok(len(q) == 7 and all(b["sc"] > a.get("sc", 1) for a, b in zip(q, q[1:])), "las 6 copias agrandadas, cada una con su tamaño")
        t = " · ".join(avisos)
        ok("desenfoque" in t and "(mesa 1)" in t, "avisa el desenfoque")
        ok("brillo interior o borde desvanecido" in t and "(mesa 2, 5)" in t, "avisa el desvanecido y el brillo interior")
        ok(len(avisos) == 2, f"y nada más ({avisos})")


def _caso(nombre, tmp):
    arte = os.path.join(tmp, nombre + ".pdf")
    shutil.copy2(os.path.join(AQUI, "pruebas_apariencias", nombre + ".pdf"), arte)
    print(f"\n1 · LECTURA — {nombre}.pdf")
    sal = os.path.join(tmp, "lee.json")
    r = subprocess.run(["node", os.path.join(PRUEBAS, "apariencias.mjs"), sal, arte], capture_output=True, text=True, encoding="utf-8", timeout=300)
    ok(r.returncode == 0, "el navegador leyó el arte" + ("" if r.returncode == 0 else f": {r.stderr[-1200:]}"))
    if r.returncode:
        return
    nav = json.load(open(sal, encoding="utf-8"))[arte]
    pas = json.loads(json.dumps(MP._pasadas_personalizable(arte)))
    col = json.loads(json.dumps(MP._colores_personalizable(arte)))
    av = MP.apariencias_no_reproducibles(arte)
    ok(pas == nav["pasadas"], "🔴 las capas de Apariencia son las mismas en los dos motores")
    ok(col == nav["colores"], "   y los colores")
    ok(av == nav["avisos"], "   y los avisos")
    _lectura(nombre, pas, av)

    print("\n2 · ESTAMPADO CON OTRO NOMBRE")
    entrada = os.path.join(AQUI, "entrada", V.PID)
    datos = os.path.join(AQUI, "datos", "productos", V.PID)
    carpeta = os.path.join(tmp, "molde")
    os.makedirs(carpeta)
    pl = os.path.join(carpeta, "plantilla.ai")
    shutil.copy2(os.path.join(entrada, "plantilla.ai"), pl)
    pz = json.load(open(os.path.join(datos, "piezas.json"), encoding="utf-8"))
    emp = json.load(open(os.path.join(datos, "emparejado_talles.json"), encoding="utf-8"))
    asign = [{"idx": int(p["ancla"]["idx"]), "nombre": p["clave"]} for p in pz["piezas"] if (p.get("ancla") or {}).get("talle") == "M"]
    reg = MP.alta_plantilla_manual(pl, asign, 1, "M", emparejado=emp)["registro"]
    fuentes = {"carpetas": [V.FUENTES], "alias": {}}
    pers = MP.extraer_personalizacion(arte)
    prendas, mapeos = [], {}
    for i, m in enumerate(MESAS[nombre]):
        v = f"v_{m}"
        mapeos[v] = {"Dorso 1": m}
        prendas.append(V._prenda("M" if i % 2 else "2XL", v, ["Dorso 1"], nombre="GONZÁLEZ" if i % 2 else "PI", numero="17"))
        # `copias.pdf` rotula sus capas con el caso: la persona tiene que traer ESE campo o no se estampa nada
        prendas[-1]["personalizacion"].update({c: "ÑANDÚ" for c in pers.get(str(m), {}) if c not in ("nombre", "numero")})
    mapeo = {"mapeo": {"Dorso 1": MESAS[nombre][0]}, "por_variable": mapeos}
    salida = os.path.join(tmp, "salida")
    os.makedirs(salida)
    por_tela = MP.generar_pedido(pl, arte, reg, pers, prendas, fuentes, salida, mapeo_arte=mapeo, solo_piezas=True,
                                 borde_corte=V.BORDE, etiqueta=V.ETIQUETA, referencia="alto")
    ents = [e for lst in por_tela.values() for e in lst]
    ok(len(ents) == len(prendas), f"{len(ents)} piezas estampadas")
    # 🔴 que el verde no sea vacío (ya pasó: `copias` daba verde sin estampar ni una letra): la misma
    # prenda SIN nombre ni número tiene que dar un estampado mucho más corto
    nadie = [{**p, "nombre": "", "numero": "", "personalizacion": {"talle": p["talle"]}} for p in prendas]
    os.makedirs(salida + "0")
    sin = [e for lst in MP.generar_pedido(pl, arte, reg, pers, nadie, fuentes, salida + "0", mapeo_arte=mapeo, solo_piezas=True,
                                          borde_corte=V.BORDE, etiqueta=V.ETIQUETA, referencia="alto").values() for e in lst]
    suman = [len(a["estampado"]) - len(b["estampado"]) for a, b in zip(ents, sin)]
    ok(min(suman) > 300, f"en TODAS las piezas hay nombre/número dibujado ({suman} letras de dibujo de más)")
    piezas, hoja, x, alto = [], [], 0.0, 0.0
    for i, e in enumerate(ents):
        b = e["base"]
        nro = int(e["etiqueta"])
        piezas.append({"pieza": e["pieza"], "talle": e["talle"], "variante": e.get("variante"), "nro": nro,
                       "persona": prendas[nro - 1]["personalizacion"], "cont": b["cont"],
                       "info": {k: v for k, v in b["info"].items() if k in ("ancla", "pieza_idx", "idx_mesa", "mesa")}})
        w, h = float(b["W"]) + 2 * float(b["B"]), float(b["Hp"])
        ang = (0, 90, 180, 270)[i % 4]
        bw, bh = (h, w) if ang % 180 else (w, h)
        hoja.append({"cx": x + bw / 2, "cy": bh / 2, "bw": bw, "bh": bh, "ang": ang, "i": i})
        x += bw + 10
        alto = max(alto, bh)
    cfg = {"ancho_cm": x / MP.CM + 2, "margenes_cm": {"sup": 1, "inf": 1, "izq": 1, "der": 1}}
    fx = os.path.join(tmp, "fx.json")
    catalogo = [{"ruta": r, **i} for r, i in MP.catalogo_fuentes(fuentes).items()]
    json.dump({"borde": V.BORDE, "etiqueta": V.ETIQUETA, "catalogo": catalogo, "alias": {}, "casos": [
        {"nombre": nombre, "arte": arte, "pers": pers, "mapeo_arte": mapeo,
         "mapeo_var": MP.mapeo_variantes_arte(arte, reg, MP.talles_orden_archivo(pl, sorted({t for v in reg.values() for t in v}))),
         "editables": MP.extraer_editables(arte, con_thumb=False), "piezas": piezas, "hoja": hoja, "cfg_hoja": cfg}]},
        open(fx, "w", encoding="utf-8"), ensure_ascii=False)
    pdfs = os.path.join(tmp, "pdfs")
    os.makedirs(pdfs)
    sal = os.path.join(tmp, "nav.json")
    r = subprocess.run(["node", "--max-old-space-size=4096", V.NODE, fx, sal, pdfs, "hoja"], capture_output=True, text=True, encoding="utf-8", timeout=600)
    ok(r.returncode == 0, "el navegador armó las piezas y la hoja" + ("" if r.returncode == 0 else f": {r.stderr[-1500:]}"))
    if r.returncode:
        return
    nav = json.load(open(sal, encoding="utf-8"))["casos"][0]["piezas"]
    iguales = sum(e["estampado"] == n["estampado"] for e, n in zip(ents, nav))
    ok(iguales == len(ents), f"🔴 el ESTAMPADO es letra por letra el mismo ({iguales}/{len(ents)})")
    for e, n in zip(ents, nav):
        if e["estampado"] != n["estampado"]:
            for i, (a, c) in enumerate(zip(e["estampado"].splitlines(), n["estampado"].splitlines())):
                if a != c:
                    print(f"      línea {i}: py «{a[:90]}» · nav «{c[:90]}»")
                    break

    def dib(d, dpi):
        p = d[0].get_pixmap(dpi=dpi, alpha=False, colorspace=fitz.csRGB)
        return p.samples, p.width, p.height

    def comparar(a, b, dpi, msg, tol=0):
        (pa, wa, ha), (pb, wb, hb) = dib(a, dpi), dib(b, dpi)
        if (wa, ha) != (wb, hb):
            return ok(False, f"{msg}: tamaño {wa}x{ha} y {wb}x{hb}")
        dist, fuera = V._distintos(pa, pb, wa, ha)
        ok(fuera <= tol, f"{msg} ({fuera} píxeles distintos fuera de los bordes)")
    sueltas = []
    for e, n in zip(ents, nav):
        b = e["base"]
        b["cstream"].write((b["base_stream"] + e["estampado"]).encode())
        MP.sumar_patterns(b["out"], b["out"].pages[0].obj, b, e["estampado"])
        buf = io.BytesIO()
        b["out"].save(buf)
        d = fitz.open("pdf", buf.getvalue())
        sueltas.append(d)
        comparar(d, fitz.open(n["pdf"]), 60, f"pieza de la mesa {e['variante'][2:]} dibujada igual")

    print("\n3 · EN LA HOJA (girada) Y APLANADA PARA EL RIP")
    hpy = os.path.join(tmp, "hoja.pdf")
    componer_hoja_sello([[{**c, "pieza": ents[c["i"]]} for c in hoja]], cfg, hpy)
    ref = fitz.open()                          # la referencia: cada pieza suelta apoyada entera en su lugar
    pg = ref.new_page(width=cfg["ancho_cm"] * MP.CM, height=alto + 2 * MP.CM)
    for c in hoja:
        r0 = fitz.Rect(c["cx"] - c["bw"] / 2, c["cy"] - c["bh"] / 2, c["cx"] + c["bw"] / 2, c["cy"] + c["bh"] / 2)
        pg.show_pdf_page(r0 + (MP.CM,) * 4, sueltas[c["i"]], 0, rotate=c["ang"])
    dref = fitz.open("pdf", ref.tobytes())
    hjs = os.path.join(pdfs, f"hoja_{nombre}.pdf")
    # apoyar una página entera redondea distinto que pegarla: se tolera un puñado de píxeles sueltos
    comparar(dref, fitz.open(hpy), 40, "🔴 la hoja del servidor muestra cada pieza como suelta", 60)
    comparar(fitz.open(hpy), fitz.open(hjs), 40, "🔴 la hoja del navegador es la misma")
    rip = os.path.join(tmp, "rip.pdf")
    shutil.copy2(hpy, rip)
    aplanar_rip._aplanar_archivo(rip)
    comparar(fitz.open(hpy), fitz.open(rip), 40, "aplanada para el RIP no cambia (servidor)")
    comparar(fitz.open(hjs), fitz.open(os.path.join(pdfs, f"rip_{nombre}.pdf")), 40, "aplanada para el RIP no cambia (navegador)")
    print(f"      peso aplanada: {os.path.getsize(rip) / 1e6:.2f} MB")
    if os.environ.get("VER"):
        for k, d in (("ref", dref), ("py", fitz.open(hpy)), ("nav", fitz.open(hjs)), ("rip", fitz.open(rip))):
            d[0].get_pixmap(dpi=40).save(os.path.join(os.environ["VER"], f"{nombre}_{k}.png"))


def main():
    pedidos = [a for a in sys.argv[1:] if a in MESAS] or list(MESAS)
    for nombre in pedidos:
        tmp = tempfile.mkdtemp(prefix="verif_apar_")
        try:
            _caso(nombre, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if not os.path.exists(os.path.join(AQUI, "entrada", V.PID, "plantilla.ai")):
        print("  (falta el molde de prueba: se saltea)")
        sys.exit(0)
    main()
    print()
    if V.FALLOS:
        print(f"❌ CONTRATO ROTO — {len(V.FALLOS)} falla(s):")
        for f in V.FALLOS:
            print("   · " + f)
        sys.exit(1)
    print("✅ CONTRATO VERDE — las apariencias del nombre y el número se copian solas, igual en los dos motores")
