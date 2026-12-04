# -*- coding: utf-8 -*-
"""
CONTRATO: UN TALLE DOBLE («2XL» Y «2xl») NO DEJA SUBIR EL MOLDE — `py verificar_talles_repetidos.py`.

Reglas del usuario (2026-12-03):
  · MAPA 823: *«está bien que el sistema entienda 2XL, 2xl, 2Xl o 2xL como lo mismo»*.
  · MAPA 824 (corrige la 823, que dejaba entrar el molde con un aviso): *«si se repite el talle no
    me debe dejar subir el molde, que me diga este talle está doble así y así»*.

Lo que se prueba:
  1. la clave del talle y los grupos dobles (`_clave_talle`/`talles_dobles` ↔ `claveTalle`/`tallesDobles`):
     dos capas con el nombre IDÉNTICO no son «doble» (CorelDRAW repite la capa en cada página) y las
     de sistema («Capa 1») no son talles;
  2. el cartel (`mensaje_talle_doble` ↔ `mensajeTalleDoble`) nombra las dos grafías, con la palabra
     de la variante, y es IDÉNTICO en los dos gemelos;
  3. 🔴 la puerta del SERVIDOR (`_procesar_molde_subido`): 422 con ese cartel, ANTES de guardar nada
     (el temporal y el paquete se borran; el molde que había no se toca);
  4. «Nombrar variantes» y «Separar por piezas» no dejan armar un talle doble (gemelos py/js);
  5. lo de la 823 sigue como RED para moldes que ya estaban cargados: la regla de talles deja el
     primero y el alta lo avisa (no traba nombrar piezas de un molde viejo).
La puerta del NAVEGADOR (`prepararEnDosTiempos`, antes de subir) usa los mismos `tallesDobles` y
`mensajeTalleDoble` que se prueban acá por Node.

⚠️ No toca MSSQL ni datos del usuario: todo en temporales y la base es un doble.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
_TMP_SRV = tempfile.mkdtemp(prefix="verif_talles_rep_srv_")
os.environ["TIZADA_DATOS"] = _TMP_SRV
os.environ["TIZADA_ENTRADA"] = os.path.join(_TMP_SRV, "entrada")
os.environ["TIZADA_TRABAJOS"] = os.path.join(_TMP_SRV, "trabajos")
os.environ["TIZADA_DB_SERVER"] = r"localhost\NO_EXISTE_ES_UNA_PRUEBA"
os.environ["TIZADA_SOLO_NAVEGADOR"] = "0"
_falso = types.ModuleType("db")
_falso.__getattr__ = lambda n: (lambda *a, **k: None)
sys.modules["db"] = _falso
sys.modules["api_usuarios"] = types.ModuleType("api_usuarios")

import fitz                     # noqa: E402
import motor_pedido as MP       # noqa: E402
import variantes_molde as VM    # noqa: E402

FALLOS = []


def ok(cond, msg):
    if not cond:
        FALLOS.append(msg)
    print(("  OK    " if cond else "  FALLA ") + msg)


def pieza(page, x, y, w, h, oc):
    page.draw_polyline([fitz.Point(x, y), fitz.Point(x + w, y + h * 0.1), fitz.Point(x + w * 0.9, y + h),
                        fitz.Point(x + w * 0.2, y + h * 0.9)], color=(0, 0, 0), closePath=True, oc=oc)


def molde(ruta, capas):
    doc = fitz.open()
    ocs = [doc.add_ocg(c) for c in capas]
    doc.new_page(width=2000, height=2000)
    for i, oc in enumerate(ocs):
        pieza(doc[0], 100 + i * 450, 200, 350 * (1 + i * 0.05), 1300 * (1 + i * 0.05), oc)
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    doc.save(ruta)
    doc.close()
    return ruta


TMP = tempfile.mkdtemp(prefix="verif_talles_rep_")
try:
    print("\n1) Clave del talle y grupos dobles (Python)")
    ok(len({MP._clave_talle(t) for t in ("2XL", "2xl", "2Xl", "2xL", " 2xl ")}) == 1,
       "«2XL», «2xl», «2Xl», «2xL» y « 2xl » son el mismo talle")
    ok(MP._clave_talle("XL") != MP._clave_talle("2XL"), "«XL» y «2XL» siguen siendo distintos")
    ok(MP.talles_dobles(["S", "2XL", "M", "2xl", "m"]) == [["2XL", "2xl"], ["M", "m"]],
       f"grupos dobles: {MP.talles_dobles(['S', '2XL', 'M', '2xl', 'm'])}")
    ok(MP.talles_dobles(["M", "M", "L"]) == [], "la MISMA capa repetida (Corel, una por página) no es doble")
    ok(MP.talles_dobles(["Capa 1", "capa 1"]) == [], "«Capa 1» es de sistema: no cuenta como talle")
    _ver = MP.talles_para_ver(["S", "Capa 1", "2XL", "M", "M", "2xl"])
    ok(_ver == ["S", "2XL", "M", "2xl"], f"la ventana muestra TODOS los talles en orden, sin sistema ni repetidos idénticos (MAPA 827): {_ver}")

    print("\n2) El cartel")
    m1 = MP.mensaje_talle_doble([["2XL", "2xl"]])
    ok(m1.startswith("No se subió el molde: el talle «2XL» está doble («2XL» y «2xl»). Es el mismo talle"), f"«{m1}»")
    m2 = MP.mensaje_talle_doble([["2XL", "2xl"], ["M", "m"]], "Talla", "la", "a")
    ok("la talla «2XL» está doble («2XL» y «2xl»); la talla «M» está doble («M» y «m»). Es la misma talla" in m2,
       f"con otra palabra y dos grupos: «{m2}»")

    print("\n3) 🔴 La puerta del servidor (otros clientes): no entra y no guarda nada")
    import registro as _LG
    _LG.usar_carpeta(tempfile.mkdtemp(prefix="verif_talles_rep_logs_"))
    import servidor as S
    tmp = molde(os.path.join(TMP, "srv", "subida.tmp.ai"), ["2XL", "M", "2xl"])
    paq = os.path.join(TMP, "srv", "paquete.zip")
    open(paq, "wb").write(b"no importa: no se llega a leer")
    destino = os.path.join(TMP, "srv", "plantilla.ai")
    res, err = S._procesar_molde_subido("prod_prueba_doble", "molde.ai", False, tmp, destino, None, None,
                                        False, "", 0.0, paquete=paq)
    ok(res is None and err and err[1] == 422, f"contesta 422: {err}")
    ok(err and "«2XL» está doble («2XL» y «2xl»)" in err[0], f"y dice cuál y cómo: {err and err[0]}")
    ok(err and len(err) > 2 and err[2] == {"talle_doble": [["2XL", "2xl"]], "talles": ["2XL", "M", "2xl"]},
       f"y manda lo que dibuja la ventana: todos los talles y los dobles (MAPA 827): {err and err[2:]}")
    ok(not os.path.exists(tmp) and not os.path.exists(paq) and not os.path.exists(destino),
       "no quedó nada: ni el temporal, ni el paquete, ni un molde nuevo")
    import piezas_con_diseno as PD
    tmp2 = molde(os.path.join(TMP, "srv2", "subida.tmp.ai"), ["S", "M", "L", "Capa 1"])
    d2 = fitz.open(tmp2)
    try:
        _cap = PD.talles_del_molde(d2)
    finally:
        d2.close()
    ok(MP.talles_dobles(_cap) == [], f"lo que mira la puerta en un molde sano no da dobles: {_cap}")

    print("\n4) Herramientas de variantes (Python)")
    ruta = molde(os.path.join(TMP, "var", "plantilla.ai"), ["2XL", "M", "L"])
    try:
        VM.renombrar_capas(ruta, {"M": "2xl"})
        e = None
    except ValueError as ex:
        e = str(ex)
    ok(e is not None and "«2XL» y «2xl» son la misma variante" in e,
       f"«Nombrar variantes»: «M» → «2xl» con una «2XL» al lado no se guarda: {e}")
    try:
        VM.renombrar_capas(ruta, {"M": "XL"})
        e = None
    except ValueError as ex:
        e = str(ex)
    ok(e is None, f"un nombre que no choca sí se guarda ({e})")
    doc = fitz.open()
    c1 = doc.add_ocg("Capa 1")
    doc.new_page(width=2000, height=2000)
    for i, esc in enumerate((1.0, 1.1, 0.8)):
        pieza(doc[0], 100 + i * 600, 200, 400 * esc, 1300 * esc, c1)
    ruta2 = os.path.join(TMP, "sep", "plantilla.ai")
    os.makedirs(os.path.dirname(ruta2))
    doc.save(ruta2)
    doc.close()
    try:
        VM.separar_por_piezas(ruta2, {"0": "2XL", "1": "2xl", "2": "M"})
        e = None
    except ValueError as ex:
        e = str(ex)
    ok(e is not None and "son la misma variante" in e, f"«Separar por piezas» con «2XL» y «2xl» no se hace: {e}")

    print("\n5) Red para moldes YA cargados (MAPA 823)")
    ruta3 = molde(os.path.join(TMP, "viejo", "plantilla.ai"), ["2XL", "M", "2xl"])
    d = fitz.open(ruta3)
    try:
        t = MP._talles_de_plantilla(d)
    finally:
        d.close()
    ok(sorted(t) == ["2XL", "M"], f"la regla de talles deja el primero: {t}")
    alta = MP.alta_plantilla(ruta3)
    ok(any("Se repite el talle «2xl»" in a for a in alta.get("advertencias") or []), "y el alta lo avisa")

    print("\n6) Los gemelos del navegador (Node)")
    js = os.path.join(TMP, "t.mjs")
    url = "file:///" + os.path.join(AQUI, "frontend", "src", "motor", "molde", "caminoA.js").replace("\\", "/")
    with open(js, "w", encoding="utf-8") as fh:
        fh.write(f"""import {{ claveTalle, tallesDobles, tallesParaVer, mensajeTalleDoble }} from '{url}'
console.log(JSON.stringify({{
  igual: new Set(['2XL','2xl','2Xl','2xL',' 2xl '].map(claveTalle)).size,
  ver: tallesParaVer(['S', 'Capa 1', '2XL', 'M', 'M', '2xl']),
  g: tallesDobles(['S', '2XL', 'M', '2xl', 'm']), corel: tallesDobles(['M', 'M', 'L']), sis: tallesDobles(['Capa 1', 'capa 1']),
  m1: mensajeTalleDoble([['2XL', '2xl']]), m2: mensajeTalleDoble([['2XL', '2xl'], ['M', 'm']], 'Talla', 'la', 'a') }}))
""")
    out = subprocess.run(["node", js], capture_output=True, text=True, encoding="utf-8", cwd=os.path.join(AQUI, "frontend"))
    if out.returncode != 0:
        ok(False, f"node falló: {out.stderr[-400:]}")
    else:
        j = json.loads(out.stdout.strip().splitlines()[-1])
        ok(j["igual"] == 1, "claveTalle: las cinco grafías son una")
        ok(j["ver"] == MP.talles_para_ver(["S", "Capa 1", "2XL", "M", "M", "2xl"]), f"tallesParaVer = talles_para_ver: {j['ver']}")
        ok(j["g"] == MP.talles_dobles(["S", "2XL", "M", "2xl", "m"]) and j["corel"] == [] and j["sis"] == [],
           f"tallesDobles = talles_dobles: {j['g']}")
        ok(j["m1"] == MP.mensaje_talle_doble([["2XL", "2xl"]])
           and j["m2"] == MP.mensaje_talle_doble([["2XL", "2xl"], ["M", "m"]], "Talla", "la", "a"),
           "el cartel es idéntico en los dos")
finally:
    shutil.rmtree(TMP, ignore_errors=True)
    shutil.rmtree(_TMP_SRV, ignore_errors=True)

print()
if FALLOS:
    print(f"FALLAN {len(FALLOS)}:")
    for f in FALLOS:
        print("  · " + f)
    sys.exit(1)
print("TODO OK: un talle doble no deja subir el molde y dice cuál es y cómo está escrito")
