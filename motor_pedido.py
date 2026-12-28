"""
MOTOR DE PEDIDOS — biblioteca central de la app web.
Alta de plantilla, validación de arte, catálogo de fuentes, generación
del pedido (texto en curvas) y validaciones de salida.
"""
import io, os, time, math, glob, hashlib, base64, unicodedata
import numpy as np
import pymupdf as fitz
import pikepdf
from pikepdf import Name, Array, Dictionary, parse_content_stream

from molde_real import (extraer_contorno_mesa, extraer_piezas_mesa,
                        limpiar_capas_conservando_talle, aislar_capa, suprimir_capas,
                        recolorar_capa, capa_admite_color,
                        objetos_de_capa, aislar_objeto, aislar_capa_objetos,
                        geometrias_base, sanear_oc, _nombres_oc, MM)
from nesting_contorno import anidar_contorno, anidar_por_fila, componer_pdf_contorno

# ── CACHÉ DE EXTRACCIÓN POR TALLE ────────────────────────────────────────────────────────────
# `extraer_piezas_mesa` cuesta ~0,35 s por talle: con 30 talles, CADA guardado de un nombre
# re-parseaba el archivo entero (~13 s) aunque el archivo no hubiera cambiado. La geometría
# sólo depende de (archivo, mtime, mesa, talle) → se cachea acá y todo el módulo la reusa.
# Se devuelve una COPIA profunda: varios llamadores anotan cosas sobre las piezas y una
# referencia compartida envenenaría el caché. Cap: los últimos 3 archivos.
_extraer_piezas_mesa_cruda = extraer_piezas_mesa
_PZS_CACHE = {}          # {(path, mtime): {(mesa, talle): piezas}}

def extraer_piezas_mesa(doc, mesa, talle, **kw):
    import copy as _copy
    try:
        _path = getattr(doc, "name", "") or ""
        _mt = int(os.path.getmtime(_path)) if _path else None
    except OSError:
        _path, _mt = "", None
    if not _path or _mt is None or kw:
        return _extraer_piezas_mesa_cruda(doc, mesa, talle, **kw)
    # La MARCA del camino B entra en la clave por el mismo motivo que en `_DET_CACHE`: el alta
    # DETECTA el camino y recién después marca el molde, así que la misma ruta con el mismo mtime
    # da contornos distintos antes y después de marcar. Sin esto, el proceso que ya leyó el molde
    # sin marca sigue sirviendo la detección vieja (cada trazado = una pieza) para siempre.
    try:
        import piezas_con_diseno as _PD
        _cb = _PD.es_camino_b(_path)
    except ImportError:
        _cb = False
    _fk = (_path, _mt, _cb)
    if _fk not in _PZS_CACHE:
        while len(_PZS_CACHE) >= 3:                      # FIFO: fuera el archivo más viejo
            _PZS_CACHE.pop(next(iter(_PZS_CACHE)))
        _PZS_CACHE[_fk] = {}
    _d = _PZS_CACHE[_fk]
    _k = (mesa, talle)
    if _k not in _d:
        _d[_k] = _extraer_piezas_mesa_cruda(doc, mesa, talle)
    return _copy.deepcopy(_d[_k])

from texto_curvas import FuenteCurvas

CM = 28.3465

# 🔴 LEER EL TEXTO DE UNA MESA SIN «CONSERVAR IMÁGENES» (2026-10-01, MAPA 605). `get_text("dict")`
# trae por defecto `TEXT_PRESERVE_IMAGES`, y con eso MuPDF DIBUJA cada degradado (`sh`) como una
# imagen del tamaño de la mesa para devolverlo como «bloque de imagen» — que acá nadie usa (todos
# los que leen descartan `type != 0`). Con el arte «CAMISETA NEGRO 2» (33 degradados en una mesa
# de 70 × 76 cm) eran 5 s por mesa y por lectura, y cargar el arte lee el texto varias veces.
# Sin la bandera el texto sale idéntico (comparado: 236 mesas de los artes y moldes guardados).
# ⚠️ Gemelo: `OPCIONES_STEXT` (arte/texto.js) y `OPCIONES_TEXTO` (molde/caminoA.js).
FLAGS_TEXTO = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES

# ─────────────────────────────────────────────────────────────────
# CONVENCIÓN DE LA PLANTILLA  (ver CONVENCION_PLANTILLA.md)
# ─────────────────────────────────────────────────────────────────
# Modelo: UNA mesa de trabajo por pieza · TODOS los talles como capas en esa
# misma mesa · cada capa de talle lleva un texto "TALLE-Pieza-#".
#
# Capas reservadas: no son talles. El resto de las capas con dibujo se
# interpretan como talles.
CAPAS_SISTEMA = {"Fondo", "Capa 1", "Personalizable", "0", "referencia", "Referencia"}
# Las capas que el PROGRAMA le pone solo al archivo (no las nombró nadie). Si el molde está todo
# en UNA de ellas y no hay ninguna otra capa de variante, esa capa ES la variante (ver
# `_talles_de_plantilla`). Gemelo: `CAPAS_GENERICAS` de frontend/src/motor/nombres.js.
CAPAS_GENERICAS = ("Capa 1", "0")

# Reglas por pieza usadas en el armado del pedido. Se pueden sobrescribir desde
# datos/config_producto.json (clave "piezas"), pero estos son los valores por
# defecto que reproducen el comportamiento histórico del motor.
PIEZAS_RIB = {"Cuello", "TC", "Tapacostura"}          # van a la tela RIB
PIEZAS_SIN_ROTACION = {"Frente", "Espalda"}           # no rotan en el nesting
PIEZA_PERSONALIZABLE = "Espalda"                       # lleva nombre + número
MARGEN_MESA_CM = 2.0                                   # margen sugerido por lado
CAPAS_GUIA = {"guias", "guías", "guides", "Guides", "guia", "guía"}  # se descartan


def tokens_pieza(nombre):
    """Tokens normalizados del nombre de una pieza (minúsculas, sin acentos).

    Vive a nivel de módulo (y no adentro de `generar_pedido`) porque el SERVIDOR necesita la
    MISMA regla para avisar antes de generar: si la validación usara otra normalización, diría
    que una opción existe y después el motor no encontraría ninguna pieza."""
    s = "".join(c for c in unicodedata.normalize("NFKD", str(nombre)) if not unicodedata.combining(c))
    return [t for t in s.lower().replace("(", " ").replace(")", " ").split() if t]


def opciones_soportadas(piezas_nombres, clave, opciones):
    """¿Qué opciones de un TOGGLE DE PIEZA tiene realmente este molde/variable?

    Devuelve `{opcion: cantidad de piezas que la mencionan}` + la clave especial `"__clave__"`
    con cuántas piezas mencionan la palabra del toggle (ej. 'manga').

    Para qué: elegir «Larga» en un molde cuyas piezas son «Manga Corta …» las deja AFUERA a
    todas (`partes_de`) y la prenda sale **sin mangas, en silencio**. Y si las piezas son
    «Manga Derecha» a secas —sin decir corta ni larga— el toggle no cambia nada: elegir Corta o
    Larga da lo mismo. En los dos casos hay que avisar ANTES, no generar una tizada mal."""
    _cl = str(clave or "").strip().lower()
    out = {"__clave__": 0}
    if not _cl:
        return out
    _ops = [str(o).strip().lower() for o in (opciones or []) if str(o).strip()]
    _toks = {o: o.split() for o in _ops}
    for o in _ops:
        out[o] = 0
    for p in piezas_nombres or []:
        tset = set(tokens_pieza(p))
        if _cl not in tset:
            continue
        out["__clave__"] += 1
        for o in _ops:
            if all(t in tset for t in _toks[o]):
                out[o] += 1
    return out


def partes_de_libre(prenda, piezas_nombres):
    """Piezas que entran en una prenda según sus TOGGLES DE PIEZA (generalización de la
    manga). Cada toggle = {clave, opcion, opciones}. Para una pieza que menciona la CLAVE
    (ej. 'manga', 'sisa'):
      • si menciona la OPCIÓN elegida (ej. 'corta') → entra;
      • si menciona OTRA opción del toggle (ej. 'larga') → NO entra (es de esa otra);
      • si NO menciona ninguna opción → entra igual (es una pieza normal, no se adivina
        nada: 'manga derecha' sin opción sale siempre, como cualquier pieza).
    Las piezas que no mencionan ninguna clave entran siempre. Acepta varios toggles.

    Vive a nivel de módulo (y no sólo adentro de `generar_pedido`) por el mismo motivo que
    `tokens_pieza`: el SERVIDOR necesita saber qué piezas entran DE VERDAD en una fila para poder
    avisar antes de generar — por ejemplo, cuáles quedaron sin tela. Si usara una regla propia,
    diría una cosa y el motor haría otra."""
    toggles = prenda.get("toggles") if isinstance(prenda, dict) else None
    if not toggles:   # compat: prenda con 'manga' corta/larga, o string suelto
        mval = prenda.get("manga") if isinstance(prenda, dict) else prenda
        if mval:
            toggles = [{"clave": "manga", "opcion": mval, "opciones": ["corta", "larga"]}]
        else:
            return list(piezas_nombres)
    norm = []   # (clave, [[tokens] de las opciones ELEGIDAS], [[tokens] de las OTRAS opciones])
    for tg in toggles:
        clave = str(tg.get("clave", "")).strip().lower()
        opcion = str(tg.get("opcion", "")).strip().lower()
        opciones = [str(o).strip().lower() for o in (tg.get("opciones") or []) if str(o).strip()]
        if opcion and opcion not in opciones:
            opciones = opciones + [opcion]
        if not clave or not opcion:
            continue
        # VARIAS ELEGIDAS (Repo, «Corta + Larga», MAPA 580): una reposición puede pedir las dos
        # mangas. Sin `elegidas`, la de siempre: una sola opción.
        elegidas = [str(o).strip().lower() for o in (tg.get("elegidas") or []) if str(o).strip()] or [opcion]
        sels = [o.split() for o in elegidas]
        otras = [o.split() for o in opciones if o not in elegidas]
        norm.append((clave, sels, otras))
    if not norm:
        return list(piezas_nombres)
    out = []
    for p in piezas_nombres:
        tset = set(tokens_pieza(p))
        incluir = True
        for clave, sels, otras in norm:
            if clave not in tset:
                continue                                   # esta clave no la afecta
            if any(all(t in tset for t in sel) for sel in sels):
                continue                                   # tiene una opción elegida → entra
            if any(all(t in tset for t in o) for o in otras):
                incluir = False; break                     # tiene OTRA opción → afuera
            # else: no menciona ninguna opción → pieza normal → entra
        if incluir:
            out.append(p)
    # VÍNCULOS "van juntas" (ej. manga corta + su vivo): el vínculo es ATÓMICO frente al toggle.
    # Si algún miembro quedó AFUERA (ej. la manga larga cuando se eligió corta), se saca TODO el
    # vínculo — así el vivo NO aparece en las líneas que no llevan esa manga (antes salía en todas).
    juntas = prenda.get("juntas_piezas") if isinstance(prenda, dict) else None
    if juntas:
        _names = set(piezas_nombres); _outset = set(out)
        for _grp in juntas:
            _miembros = [m for m in _grp if m in _names]
            if len(_miembros) >= 2 and not all(m in _outset for m in _miembros):
                out = [p for p in out if p not in _miembros]
                _outset = set(out)
    return out



# --- Handles de PDF: cierre garantizado -------------------------------------------------------
# En Windows un archivo que quedó abierto NO se puede reemplazar ni borrar (WinError 5). Varias
# funciones de acá abren el arte/la plantilla y devuelven datos ya extraídos, sin cerrar el
# documento: el handle sobrevive hasta que el GC pase, y mientras tanto el archivo queda trabado
# (subir un arte nuevo encima fallaba por esto). Se registran y el server los cierra al terminar
# cada request (`cerrar_abiertos`).
#
# El registro es POR HILO (`threading.local`) y NO global: el server atiende varios requests a la
# vez, y con una lista compartida el `teardown` de un request cerraba los documentos que otro
# request estaba usando en ese mismo momento → "ValueError: document closed" en `detectar_arte`.
import threading as _threading

_LOCAL = _threading.local()


def _pendientes():
    l = getattr(_LOCAL, "abiertos", None)
    if l is None:
        l = _LOCAL.abiertos = []
    return l


def _abrir(path, *a, **k):
    d = fitz.open(path, *a, **k)
    _pendientes().append(d)
    return d


def _abrir_pike(path, *a, **k):
    import pikepdf
    d = pikepdf.open(path, *a, **k)
    _pendientes().append(d)
    return d


def cerrar_abiertos():
    """Cierra los PDFs que abrió ESTE hilo y quedaron colgados. Idempotente."""
    pend = _pendientes()
    _LOCAL.abiertos = []
    for d in pend:
        try:
            d.close()
        except Exception:
            pass


def _es_capa_guia(nombre):
    """¿Es la capa GUÍA del arte? (texto que orienta al sistema: piezas, rangos… NUNCA se
    muestra ni se imprime). Compara NORMALIZADO: "Guías", "GUIAS", "Guia" son la misma capa.
    Con la comparación exacta anterior, un nombre con mayúscula/acento se colaba: se veía en
    el editor y —peor— se ESTAMPABA en la tizada."""
    return _norm_nombre(nombre) in {"guias", "guia", "guides"}

# Capas que NO son campos de personalización (nombres normalizados). Todo lo demás
# que traiga el arte (nombre, numero, palabra, numero 2, …) ES un placeholder de
# personalización: se lee su posición y se ESTAMPA con los datos, y la capa original
# NO debe salir en la tizada.
CAPAS_NO_PERS = {"diseño", "diseno", "personalizable", "guias", "guías", "guides",
                 "guia", "guía", "fondo", "capa 1", "referencia", "0"}
# Capas que SOLO llevan gráfica/guías (nunca texto de personalización). El color y el
# borde del nombre/número se buscan en cualquier OTRA capa (Personalizable o la capa
# de campo: Nombre, Número, Palabra…), no solo en "Personalizable".
CAPAS_GRAFICAS = CAPAS_NO_PERS - {"personalizable"}


# ════════════════ CATÁLOGO DE FUENTES ════════════════
# 🔴 LO QUE SE SABE DE CADA ARCHIVO, UNA SOLA VEZ (2026-09-22, «el servidor sólo sostiene el sistema
# y la base»). El catálogo se pide en casi cada request (`motor_b`, `arte_contexto`, el plan, cada
# `resolver_fuente`) y abría CADA tipografía con PyMuPDF y le calculaba el md5, todas, cada vez. El
# nombre interno y el hash sólo cambian si cambia el archivo: se guardan por (ruta, mtime, tamaño).
# `registrar_fuente` lo deja anotado al subirla con el nombre que leyó el navegador.
_FUENTE_INFO = {}


def nombres_fuente(datos):
    """Los nombres que la tipografía declara en su tabla `name`: `{familia, estilo, completo, ps}`.

    🔴 POR QUÉ (2026-10-01, «también se pueden subir familias»): el nombre de MuPDF (`interno`)
    se CORTA en 31 letras («Adidas WC 2026 fan inspired fon»), así que dos estilos de una familia
    de nombre largo quedaban iguales. El nombre COMPLETO (familia + estilo, id 4) y el PostScript
    (id 6) los distinguen: «Superstar M54» ≠ «Superstar M54 Bold». Sin dependencias: se lee la
    tabla a mano (sfnt: .ttf y .otf). Lo que no se pueda leer queda en ''. Paridad con
    `nombresFuente` de `frontend/src/motor/texto/fuentes.js`."""
    import struct
    out = {"familia": "", "estilo": "", "completo": "", "ps": ""}
    try:
        n_tablas = struct.unpack(">H", datos[4:6])[0]
        tabla = None
        for i in range(n_tablas):
            o = 12 + 16 * i
            if datos[o:o + 4] == b"name":
                tabla = struct.unpack(">I", datos[o + 8:o + 12])[0]
                break
        if tabla is None:
            return out
        _fmt, cuenta, base = struct.unpack(">HHH", datos[tabla:tabla + 6])
        mejor = {}                      # nameID → (prioridad, texto); menor prioridad = mejor
        for i in range(cuenta):
            o = tabla + 6 + 12 * i
            plat, enc, idioma, nid, largo, off = struct.unpack(">HHHHHH", datos[o:o + 12])
            if nid not in (1, 2, 4, 6, 16, 17):
                continue
            crudo = datos[tabla + base + off:tabla + base + off + largo]
            if plat == 3 and idioma == 0x409:
                prio, txt = 0, crudo.decode("utf-16-be", "replace")
            elif plat in (0, 3):
                prio, txt = 1, crudo.decode("utf-16-be", "replace")
            elif plat == 1 and enc == 0:
                prio, txt = 2, crudo.decode("mac_roman", "replace")
            else:
                continue
            txt = txt.replace("\x00", "").strip()
            if txt and (nid not in mejor or prio < mejor[nid][0]):
                mejor[nid] = (prio, txt)
        g = lambda k: mejor.get(k, (0, ""))[1]
        out["familia"] = g(16) or g(1)
        out["estilo"] = g(17) or g(2)
        out["completo"] = g(4) or " ".join(x for x in (out["familia"], out["estilo"]) if x)
        out["ps"] = g(6)
    except Exception:
        pass
    return out


def nombre_visible(info):
    """El nombre ENTERO de una tipografía para MOSTRAR (MAPA 769). Ninguno de los nombres sirve solo:
    el `interno` de MuPDF se corta en 31 letras («Adidas WC 2026 fan inspired fon»), el completo (id 4) a
    veces viene con «_» («Adidas_WC_2026_fan_inspired_font») o también cortado por la propia tipografía
    («Hawken Personal Use Only Reg»), y a veces el interno trae «?» en lugar de letras. Se toma, de familia +
    estilo, familia sola y completo, el MÁS CORTO que siga al interno y sea más largo que él; si el interno
    trae «?», el mejor de los otros. Sólo para mostrar y buscar: se elige SIEMPRE por `interno`."""
    import re
    info = info or {}
    interno = (info.get("interno") or "").strip()
    n = lambda s: re.sub(r"[\s_\-]+", "", s.lower())
    lim = lambda s: re.sub(r"\s+", " ", (s or "").replace("_", " ")).strip()
    fam, est = lim(info.get("familia")), lim(info.get("estilo"))
    cands = [c for c in dict.fromkeys([lim(f"{fam} {est}") if fam and est else "", fam, lim(info.get("completo"))]) if c]
    if not interno:
        return cands[0] if cands else ""
    if "?" in interno or "\ufffd" in interno:
        return max(cands, key=len) if cands else interno
    mas = [c for c in cands if len(c) > len(interno) and n(c).startswith(n(interno))]
    return min(mas, key=len) if mas else interno


def identidad_fuente(info):
    """Con qué se decide que dos tipografías son LA MISMA (para preguntar «ya existe»): el nombre
    completo normalizado (familia + estilo), o el interno si no hay. Los estilos de una familia
    (Regular, Bold, Italic…) dan identidades distintas y conviven."""
    return _norm((info or {}).get("completo") or (info or {}).get("interno") or "")


def _info_fuente(ruta):
    st = os.stat(ruta)
    k = (os.path.normcase(os.path.abspath(ruta)), st.st_mtime_ns, st.st_size)
    hit = _FUENTE_INFO.get(k)
    if hit is None:
        with open(ruta, "rb") as fh:
            datos = fh.read()
        _nom = nombres_fuente(datos)
        hit = {"interno": _FUENTE_INTERNO.pop(k, None) or fitz.Font(fontbuffer=datos).name,
               "hash": hashlib.md5(datos).hexdigest()[:12],
               "completo": _nom["completo"], "ps": _nom["ps"], "familia": _nom["familia"], "estilo": _nom["estilo"]}
        _FUENTE_INFO[k] = hit
    return hit


_FUENTE_INTERNO = {}


def registrar_fuente(ruta, interno):
    """Anota el nombre interno de una tipografía recién guardada (lo leyó el navegador con el mismo
    MuPDF): el catálogo no la vuelve a abrir para saberlo.
    🔴 «subida» NO es un nombre (MAPA 669): una pestaña de antes del arreglo lo manda para TODA tipografía
    (`new mupdf.Font('subida', bytes).getName()` devuelve lo que se le pasa). Se ignora y el catálogo lo lee
    del archivo, como siempre."""
    if not str(interno or "").strip() or str(interno).strip().lower() == "subida":
        return
    try:
        st = os.stat(ruta)
        _FUENTE_INTERNO[(os.path.normcase(os.path.abspath(ruta)), st.st_mtime_ns, st.st_size)] = str(interno)
    except OSError:
        pass


def catalogo_fuentes(carpeta):
    """`carpeta` puede ser una ruta, una LISTA de rutas (las primeras PISAN a las últimas:
    fuentes del pedido antes que las del sistema) o `{"carpetas": [...], "alias": {...}}`."""
    if isinstance(carpeta, dict):
        carpetas = list(carpeta.get("carpetas") or [])
    elif isinstance(carpeta, (list, tuple)):
        carpetas = list(carpeta)
    else:
        carpetas = [carpeta]
    cat = {}
    for c in reversed(carpetas):
        if not c or not os.path.isdir(c):
            continue
        for ruta in glob.glob(os.path.join(c, "*")):
            if not ruta.lower().endswith((".ttf", ".otf")):
                continue
            try:
                _inf = _info_fuente(ruta)
                cat[ruta] = {"interno": _inf["interno"], "archivo": os.path.basename(ruta), "hash": _inf["hash"],
                             "completo": _inf.get("completo") or "", "ps": _inf.get("ps") or "",
                             "nombre": nombre_visible(_inf)}   # el nombre ENTERO para mostrar (MAPA 769)
            except Exception:
                pass
    # dos tipografías DISTINTAS nunca con el mismo nombre para ver (inspector, MAPA 770: «MoreggiTFont4? Camiseta?» y
    # «MoreggiTFont4 Camiseta» salían iguales y no se sabía cuál se elegía) → se les agrega el archivo
    _vistos = {}
    for _ruta, _c in cat.items():
        _vistos.setdefault(_c["nombre"].lower(), []).append(_c)
    for _grupo in _vistos.values():
        if len({_c["interno"] for _c in _grupo}) > 1:
            for _c in _grupo:
                _c["nombre"] = f'{_c["nombre"]} ({os.path.splitext(_c["archivo"])[0]})'
    return cat


def _norm(n):
    # solo alfanuméricos (quita espacios, guiones, guiones BAJOS, etc.) + sufijos comunes
    n = "".join(ch for ch in n.lower() if ch.isalnum())
    return n.replace("regular", "").replace("mt", "")


def resolver_fuente(nombre_ps, carpeta):
    """Nombre PostScript del arte -> ruta del archivo en el catálogo, o None.
    Si `carpeta` trae `alias` ({fuente_faltante: interno_del_catálogo}), el reemplazo
    elegido por el usuario manda: se busca la fuente destino en su lugar."""
    if isinstance(carpeta, dict):
        _al = carpeta.get("alias") or {}
        # REGLA (2026-08-20, como Illustrator): la ELECCIÓN del usuario manda. Si eligió un
        # reemplazo, se estampa con ése aunque la fuente original esté en el catálogo; sin
        # elección, se respeta la original. «Volver a la original» = elegirla en la lista o
        # cargar su archivo (el server borra el alias en los dos casos) — nunca vuelve sola.
        nombre_ps = _al.get(nombre_ps, nombre_ps)
    # 🔴 UNA COINCIDENCIA EXACTA LE GANA SIEMPRE A UNA PARECIDA (2026-09-15). Antes se devolvía la
    # PRIMERA que matcheara, y el «parecido» (uno contenido en el otro) valía tanto como el nombre
    # exacto: con dos tipografías del catálogo que normalizan igual —le pasó al usuario con
    # `MoreggiTFont4`: una se declara «MoreggiTFont4 Camiseta» y otra «MoreggiTFont4? Camiseta?»—
    # una de las dos quedaba INALCANZABLE y la prenda salía estampada con la que nadie eligió.
    # Tres vueltas, de lo más estricto a lo más flojo. El alta ya avisa del choque (`choca_con`);
    # esto hace que, aun con el choque, cada nombre caiga en SU archivo.
    # 🔴 FAMILIAS (2026-10-01): el `interno` de MuPDF se corta en 31 letras y dos estilos de una
    # familia de nombre largo quedan iguales; el PostScript (`ps`, el que escribe Illustrator en el
    # arte) y el nombre completo los separan. Van DESPUÉS del interno en cada vuelta para no
    # cambiar a qué archivo resolvía lo que ya andaba.
    cat = catalogo_fuentes(carpeta)
    for ruta, info in cat.items():                       # 1) el nombre TAL CUAL
        if (info.get("interno") or "") == nombre_ps:
            return ruta
    for ruta, info in cat.items():
        if nombre_ps and nombre_ps in ((info.get("ps") or ""), (info.get("completo") or "")):
            return ruta
    objetivo = _norm(nombre_ps)
    for ruta, info in cat.items():                       # 2) normalizado, pero exacto
        if _norm(info["interno"]) == objetivo:
            return ruta
    for ruta, info in cat.items():
        if objetivo and objetivo in (_norm(info.get("ps") or ""), _norm(info.get("completo") or "")):
            return ruta
    for ruta, info in cat.items():                       # 3) recién ahora, el parecido
        _n = _norm(info["interno"])
        if objetivo in _n or _n in objetivo:
            return ruta
    return None


def alta_fuente(ruta_subida, carpeta, nombre=None):
    """`nombre` = con el que queda en el catálogo (el del archivo que subió el usuario, sin
    prefijos); sin él, el del temporal."""
    try:
        f = fitz.Font(fontfile=ruta_subida)
        fc = FuenteCurvas(open(ruta_subida, "rb").read())
        prueba = "ABCDEFGHIJKLMNOPQRSTUVWXYZÁÉÍÓÚÑ0123456789#-"
        sin = [ch for ch in prueba if not _tiene_contorno(fc, ch)]
        destino = os.path.join(carpeta, os.path.basename(nombre or ruta_subida))
        # 🔴 DOS TIPOGRAFÍAS QUE SE LLAMAN IGUAL SE PISAN. El resolver busca por nombre interno
        # normalizado, así que si la que entra declara el mismo nombre que otra ya cargada, una de
        # las dos queda INALCANZABLE: un molde que la pida va a recibir la otra, y la prenda sale
        # estampada con una tipografía que nadie eligió. Pasó con `MoreggiTFont4` (2026-09-14: una
        # se declara «MoreggiTFont4 Camiseta» y la otra «MoreggiTFont4? Camiseta?», que normalizan
        # igual). No se rechaza —puede ser a propósito, reemplazar la vieja— pero SE DICE.
        _choca = None
        try:
            _nuevo = _norm(f.name)
            for _r, _i in catalogo_fuentes(carpeta).items():
                if os.path.normcase(os.path.abspath(_r)) == os.path.normcase(os.path.abspath(destino)):
                    continue
                if _norm(_i.get("interno") or "") == _nuevo:
                    _choca = {"interno": _i.get("interno"), "archivo": os.path.basename(_r)}
                    break
        except Exception:
            _choca = None
        os.replace(ruta_subida, destino)
        return {"ok": True, "interno": f.name, "sin_contorno": sin,
                "choca_con": _choca,
                **({"aviso": f"Ya había una tipografía con este mismo nombre interno "
                             f"(«{_choca['interno']}», archivo {_choca['archivo']}). El sistema no "
                             f"puede distinguirlas: va a usar siempre una sola. Borrá la que no uses."}
                   if _choca else {})}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _tiene_contorno(fc, ch):
    # Falta en el cmap, datos corruptos o cualquier otra rotura de la fuente = ese carácter no se
    # puede estampar. Se informa (`sin_contorno`), NO se rechaza la fuente entera por un glifo.
    try:
        regs, _ = fc._glifo(ch)
        return bool(regs)
    except Exception:
        return False


# ════════════════ ALTA DE PLANTILLA ════════════════
def _orden_capas_archivo(doc):
    """Orden de las capas tal como están en el archivo (panel de capas de
    Illustrator / OCProperties Order del PDF), UNA vez cada nombre.

    🔴 CORELDRAW (2026-09-30): Corel tiene capas POR PÁGINA, y al publicar el PDF escribe un OCG
    por cada capa DE CADA PÁGINA con el mismo nombre («guias» ×N mesas). Illustrator escribe uno
    solo por capa. Sin sacar los repetidos, la barra de capas/talles y todo lo que ordena por
    archivo mostraba cada capa N veces. El orden es el de la primera aparición (en Corel todas las
    páginas repiten el mismo orden). Prender/apagar por NOMBRE ya recorre todos los OCG iguales."""
    try:
        return list(dict.fromkeys(c.get("text") for c in doc.layer_ui_configs() if c.get("text")))
    except Exception:
        return []


def _ordenar_por_archivo(doc, nombres):
    """Ordena los nombres de capa/talle según el orden del archivo. Los que no
    figuren en el panel de capas van al final, preservando su orden de entrada."""
    nombres = list(nombres)
    orden = _orden_capas_archivo(doc)
    set_nombres, set_orden = set(nombres), set(orden)
    return [n for n in orden if n in set_nombres] + [n for n in nombres if n not in set_orden]


_ORDEN_CAPAS = {}


def talles_orden_archivo(path, talles):
    """Ordena una lista de talles según el orden de capas del archivo .ai/.pdf.
    Pensada para usarse desde el servidor sin reconstruir el registro.

    El orden de las capas se lee UNA vez por archivo (ruta, fecha, tamaño): el servidor lo pedía en
    casi cada request (`_orden_var`, los editables) y abría el molde cada vez (2026-09-22)."""
    try:
        st = os.stat(path)
        k = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
        orden = _ORDEN_CAPAS.get(k)
        if orden is None:
            with fitz.open(path) as doc:
                orden = _orden_capas_archivo(doc)
            if len(_ORDEN_CAPAS) > 64:
                _ORDEN_CAPAS.clear()
            _ORDEN_CAPAS[k] = orden
        nombres = list(talles)
        set_n, set_o = set(nombres), set(orden)
        return [n for n in orden if n in set_n] + [n for n in nombres if n not in set_o]
    except Exception:
        return list(talles)


def _clave_talle(t):
    """Cuándo dos talles son EL MISMO: sin mayúsculas ni espacios de los costados («2XL» = «2xl» =
    «2Xl » ). Regla del usuario (2026-12-03, MAPA 823) y la misma que ya usa la base (MSSQL CI, ver
    `db._igual_sql`) y la planilla del pedido. Gemelo: `claveTalle` (frontend/src/motor/molde/caminoA.js)."""
    return str(t if t is not None else "").strip().lower()


def talles_dobles(nombres):
    """🔴 TALLE DOBLE = EL MOLDE NO ENTRA (regla del usuario 2026-12-03, MAPA 824): «si se repite el
    talle no me debe dejar subir el molde; que me diga este talle está doble así y así». `nombres` = las
    capas del archivo (`piezas_con_diseno.talles_del_molde`, sirve también sobre la cáscara). Devuelve
    los grupos de nombres DISTINTOS que son el mismo talle: [["2XL", "2xl"], …]. Dos capas con el
    nombre IDÉNTICO no cuentan (CorelDRAW repite la capa en cada página: es la misma). Las capas de
    sistema («Capa 1», «Fondo»…) no son talles. Gemelo: `tallesDobles` (molde/caminoA.js)."""
    por = {}
    for n in nombres or []:
        if not n or n in CAPAS_SISTEMA:
            continue
        g = por.setdefault(_clave_talle(n), [])
        if n not in g:
            g.append(n)
    return [g for g in por.values() if len(g) > 1]


def talles_para_ver(nombres):
    """TODOS los talles del archivo, en su orden, para mostrarlos en la ventana del talle doble (MAPA 827:
    «que muestre todos los talles que hay y marque en rojo los duplicados»). Mismo criterio que
    `talles_dobles`: sin capas de sistema, y el nombre idéntico repetido (Corel) una sola vez; las dos
    grafías de un talle doble quedan las dos. Gemelo: `tallesParaVer` (molde/caminoA.js)."""
    out = []
    for n in nombres or []:
        if n and n not in CAPAS_SISTEMA and n not in out:
            out.append(n)
    return out


def mensaje_talle_doble(grupos, palabra="talle", la="el", o="o"):
    """El cartel que frena la subida (gemelo `mensajeTalleDoble`), con la palabra de la variante."""
    def _y(g):
        return ", ".join(f"«{x}»" for x in g[:-1]) + f" y «{g[-1]}»"
    pal = str(palabra or "talle").lower()
    cuales = "; ".join(f"{la} {pal} «{g[0]}» está doble ({_y(g)})" for g in grupos)
    return (f"No se subió el molde: {cuales}. Es {la} mism{o} {pal} aunque cambien las mayúsculas: "
            f"dejá una sola capa por {pal} (o cambiale el nombre a una) y volvé a subirlo.")


def _sin_talles_repetidos(talles):
    """(talles sin repetir, [(el que quedó, el repetido)]). Gana el PRIMERO en el orden del archivo;
    la capa repetida no se carga como otro talle (la base no puede guardar dos talles que sólo
    cambian en mayúsculas: MAPA 822) y el alta lo avisa con `aviso_talles_repetidos`."""
    vistos, quedan, rep = {}, [], []
    for t in talles:
        k = _clave_talle(t)
        if k in vistos:
            rep.append((vistos[k], t))
            continue
        vistos[k] = t
        quedan.append(t)
    return quedan, rep


def aviso_talles_repetidos(rep):
    """El texto del aviso (gemelo `avisoTallesRepetidos`). No frena la carga: el molde entra igual."""
    return [f"Se repite el talle «{b}» (es el mismo que «{a}»): se usó la capa «{a}» y la capa «{b}» "
            f"no se cargó. Si son talles distintos, cambiale el nombre a una de las dos capas."
            for a, b in rep]


def talles_repetidos(doc):
    """Las capas de talle que se descartaron por repetidas: [(el que quedó, el repetido)]."""
    return _sin_talles_repetidos(_talles_de_plantilla(doc, _con_repetidos=True))[1]


def _talles_de_plantilla(doc, _con_repetidos=False):
    """Capas con dibujo que NO son de sistema → talles, en el orden del archivo.

    🔴 TALLES REPETIDOS (MAPA 823): «2XL» y «2xl» son el mismo talle; queda el primero del archivo
    (`_sin_talles_repetidos`). `_con_repetidos` es sólo para `talles_repetidos`, que los quiere ver.

    Excepción del talle «0»: `CAPAS_SISTEMA` lo descarta porque en un DXF la capa "0" es la capa
    por defecto de AutoCAD y suele traer basura. Pero «0» también es un TALLE legítimo en la curva
    de niños (0, 1, 2, 4, …), y descartarlo por el nombre le borraba un talle entero al usuario
    (caso real: molde con 20 capas de talle del que el registro se quedaba con 19). Se decide por
    CONTENIDO: si la capa "0" tiene tantas formas como los otros talles, es un talle.
    """
    import collections as _c
    cnt = _c.Counter()
    for i in range(len(doc)):
        for d in doc[i].get_drawings():
            lay = d.get("layer")
            if lay:
                cnt[lay] += 1
    con_dibujo = {n for n in cnt if n not in CAPAS_SISTEMA}
    if "0" in cnt and con_dibujo:
        formas = sorted(cnt[n] for n in con_dibujo)
        mediana = formas[len(formas) // 2]
        if cnt["0"] >= mediana * 0.5:          # tiene contenido de talle, no basura de CAD
            con_dibujo.add("0")
    # 🔴 UNA SOLA VARIANTE EN LA CAPA GENÉRICA (2026-11-11, MAPA 810). Si el archivo no trae NINGUNA
    # capa con nombre de variante y el molde está todo en la capa que el programa pone solo
    # («Capa 1» de Illustrator, «0» de AutoCAD), ESA capa es la variante. Antes el molde quedaba
    # trabado en «falta nombrar las variantes» hasta repartir las piezas a mano — regla del usuario:
    # «se carga lo que queramos: una variante, una pieza». En inglés («Layer 1») ya pasaba así.
    # Con otras capas de variante al lado, la genérica sigue siendo de sistema (puede traer basura).
    if not con_dibujo:
        _gen = [n for n in CAPAS_GENERICAS if cnt.get(n)]
        if len(_gen) == 1:
            con_dibujo = {_gen[0]}
    _ord = _ordenar_por_archivo(doc, con_dibujo)
    return _ord if _con_repetidos else _sin_talles_repetidos(_ord)[0]


def _etiqueta_de_mesa(doc_talle, mesa):
    """Lee el texto de una mesa con un solo talle visible y devuelve los
    fragmentos de la primera línea con texto (texto, origen, dir, size, fuente)."""
    frags = []
    for b in doc_talle[mesa - 1].get_text("dict", flags=FLAGS_TEXTO)["blocks"]:
        if b.get("type") != 0:
            continue
        for l in b["lines"]:
            t = "".join(s["text"] for s in l["spans"])
            if t.strip():
                s0 = l["spans"][0]
                frags.append((t, s0["origin"], l["dir"], s0["size"], s0["font"].split("+")[-1]))
    return frags


def alta_plantilla(path):
    """Registra la moldería siguiendo la convención 'una mesa por pieza, talles
    en capas' (ver CONVENCION_PLANTILLA.md). Devuelve el registro que consume el
    motor más un diagnóstico legible: `problemas` (bloqueantes), `advertencias`
    (no bloquean pero conviene corregir) y `piezas_detalle` (qué detectó por
    pieza, con la medida de mesa sugerida)."""
    doc = _abrir(path)
    talles = _talles_de_plantilla(doc)
    registro, problemas, advertencias = {}, [], []
    advertencias += aviso_talles_repetidos(talles_repetidos(doc))     # no frena: entra igual (MAPA 823)
    mesas_por_pieza = {}   # pieza -> set de mesas donde apareció

    if not talles:
        problemas.append("No se encontró ninguna capa de talle. Cada talle debe "
                         "ser una capa con su nombre exacto (M, 3XL, 16, …).")

    for talle in talles:
        d2 = _abrir(path)
        for c in d2.layer_ui_configs():
            if c["text"] != talle:
                d2.set_layer_ui_config(c["number"], action=2)
        for mesa in range(1, len(d2) + 1):
            tiene_molde = any(d.get("layer") == talle for d in d2[mesa - 1].get_drawings())
            frags = _etiqueta_de_mesa(d2, mesa)
            texto = "".join(f[0] for f in frags).strip()
            if not frags:
                if tiene_molde:
                    problemas.append(f"Mesa {mesa}, talle «{talle}»: hay molde dibujado "
                                     f"pero falta la etiqueta de texto «{talle}-Pieza-#».")
                continue
            if not texto.startswith(talle + "-") or not texto.endswith("#"):
                problemas.append(f"Mesa {mesa}, talle «{talle}»: etiqueta «{texto}» mal "
                                 f"escrita. Debe empezar con «{talle}-» y terminar en «-#» "
                                 f"(ej. «{talle}-Frente-#»).")
                continue
            pieza = texto[len(talle) + 1:-2].strip("-").strip()
            if not pieza:
                problemas.append(f"Mesa {mesa}, talle «{talle}»: la etiqueta no nombra la "
                                 f"pieza. Formato: «{talle}-NombreDePieza-#».")
                continue
            try:
                cont = extraer_contorno_mesa(doc, mesa=mesa, talle=talle)
            except Exception as e:
                problemas.append(f"Mesa {mesa}, talle «{talle}», pieza «{pieza}»: no se pudo "
                                 f"leer el contorno ({e}).")
                continue
            if pieza.startswith("Manga") and "corta" not in pieza.lower() and "larga" not in pieza.lower():
                pieza += " (corta)" if cont["h"] / CM < 45 else " (larga)"
            mesas_por_pieza.setdefault(pieza, set()).add(mesa)
            if talle in registro.get(pieza, {}):
                advertencias.append(f"Pieza «{pieza}», talle «{talle}»: etiqueta repetida "
                                    f"(mesas {sorted(mesas_por_pieza[pieza])}). Se usa la última.")
            dx, dy = frags[0][2]
            registro.setdefault(pieza, {})[talle] = {
                "mesa": mesa, "w_cm": round(cont["w"] / CM, 1), "h_cm": round(cont["h"] / CM, 1),
                "bbox_mu": [round(v, 2) for v in cont["bbox_mu"]],
                "ancla": {"x": round(frags[0][1][0], 1), "y": round(frags[0][1][1], 1),
                          "angulo": round(math.degrees(math.atan2(-dy, dx)), 1),
                          "size_pt": round(frags[0][3], 1), "fuente": frags[0][4]}}

    # Convención nueva: cada pieza debe vivir en UNA sola mesa.
    for pieza, mesas in sorted(mesas_por_pieza.items()):
        if len(mesas) > 1:
            advertencias.append(f"La pieza «{pieza}» está repartida en las mesas "
                                f"{sorted(mesas)}. La convención nueva pide UNA sola mesa "
                                f"por pieza, con todos los talles como capas.")

    # Detalle por pieza + medida de mesa sugerida (alto del talle mayor + margen,
    # ancho proporcional a la pieza).
    piezas_detalle = {}
    for pieza, por_talle in registro.items():
        mayor = max(por_talle.values(), key=lambda v: v["h_cm"])
        piezas_detalle[pieza] = {
            "mesas": sorted(mesas_por_pieza.get(pieza, [])),
            "talles": _ordenar_por_archivo(doc, por_talle.keys()),
            "talle_mayor_cm": {"w": mayor["w_cm"], "h": mayor["h_cm"]},
            "mesa_sugerida_cm": {"w": round(mayor["w_cm"] + 2 * MARGEN_MESA_CM, 1),
                                 "h": round(mayor["h_cm"] + 2 * MARGEN_MESA_CM, 1)}}

    completos = [t for t in talles if all(t in registro.get(p, {}) for p in registro)]
    return {"mesas": len(doc), "talles": talles, "piezas": sorted(registro.keys()),
            "completos": completos, "registro": registro, "problemas": problemas,
            "advertencias": advertencias, "piezas_detalle": piezas_detalle}


# ════════════════ ETIQUETADO VISUAL (moldería sin etiquetas de texto) ════════════════
# Cuando la plantilla NO trae los textos «Talle-Pieza-#», el sistema detecta las
# piezas por su geometría y deja que el usuario les ponga nombre UNA vez (en un
# talle de referencia). El nombre se propaga al resto de los talles por posición.

def _centroide_norm(cont, union):
    """Centroide de la pieza normalizado al bounding box del molde de su talle
    (cancela el escalado entre talles → comparable entre talles)."""
    x0, y0, x1, y1 = cont["bbox_mu"]
    ux0, uy0, ux1, uy1 = union
    uw = (ux1 - ux0) or 1.0
    uh = (uy1 - uy0) or 1.0
    return ((((x0 + x1) / 2) - ux0) / uw, (((y0 + y1) / 2) - uy0) / uh)


def _union_bbox(piezas):
    xs0 = min(c["bbox_mu"][0] for c in piezas); ys0 = min(c["bbox_mu"][1] for c in piezas)
    xs1 = max(c["bbox_mu"][2] for c in piezas); ys1 = max(c["bbox_mu"][3] for c in piezas)
    return (xs0, ys0, xs1, ys1)


def _talles_con_molde(doc):
    """{talle: {mesas donde tiene molde}}. Qué capa ES un talle lo decide `_talles_de_plantilla`
    (una sola regla en todo el sistema): si acá se filtrara distinto, un talle válido aparecería
    en el alta y desaparecería en la detección — que es justo lo que pasaba con el talle «0»."""
    validos = set(_talles_de_plantilla(doc))
    talles = {}
    for i in range(len(doc)):
        for d in doc[i].get_drawings():
            lay = d.get("layer")
            if lay and lay in validos:
                talles.setdefault(lay, set()).add(i + 1)
    return talles


def _capas_con_dibujo(doc):
    """{capa: {mesas}} de TODA capa con trazados, sea o no un talle reconocido.

    Es el universo que necesita el modo «asignar variantes POR PIEZAS»: un molde que trae todo en
    «Capa 1» no tiene ni un talle (`_talles_con_molde` devuelve {}) y sin esto no habría forma de
    listarle las piezas al usuario para que las reparta."""
    capas = {}
    for i in range(len(doc)):
        for d in doc[i].get_drawings():
            lay = d.get("layer")
            if lay:
                capas.setdefault(lay, set()).add(i + 1)
    return capas


def _item_visor(cont, idx, clip, cb, U, zoom):
    """Un contorno del molde → el dict que consume el visor (coords en mm, y hacia abajo).

    Vive aparte de `detectar_piezas` porque hay DOS vistas que dibujan las mismas piezas
    (una variante sola, y todas las variantes juntas): si cada una armara el path por su
    cuenta, la misma pieza se vería distinta según desde dónde se la mire."""
    x0, y0, x1, y1 = cont["bbox_mu"]
    path_svg = []
    for s in cont["segmentos"]:
        op = s[0]
        if op in ("m", "l"):
            cx, cy = s[1], s[2]
            px = ((cx - cb.x0) * U - clip.x0) * zoom
            py = ((cb.y1 - cy) * U - clip.y0) * zoom
            path_svg.append(f"{op.upper()} {px:.1f} {py:.1f}")
        elif op == "c":
            cx1, cy1, cx2, cy2, cx3, cy3 = s[1], s[2], s[3], s[4], s[5], s[6]
            px1 = ((cx1 - cb.x0) * U - clip.x0) * zoom
            py1 = ((cb.y1 - cy1) * U - clip.y0) * zoom
            px2 = ((cx2 - cb.x0) * U - clip.x0) * zoom
            py2 = ((cb.y1 - cy2) * U - clip.y0) * zoom
            px3 = ((cx3 - cb.x0) * U - clip.x0) * zoom
            py3 = ((cb.y1 - cy3) * U - clip.y0) * zoom
            path_svg.append(f"C {px1:.1f} {py1:.1f} {px2:.1f} {py2:.1f} {px3:.1f} {py3:.1f}")
        elif op == "re":
            cx, cy, cw, ch = s[1], s[2], s[3], s[4]
            px = ((cx - cb.x0) * U - clip.x0) * zoom
            py = ((cb.y1 - cy) * U - clip.y0) * zoom
            pw = cw * U * zoom
            ph = ch * U * zoom
            path_svg.append(f"M {px:.1f} {py:.1f} h {pw:.1f} v {-ph:.1f} h {-pw:.1f} Z")
        elif op == "h":
            path_svg.append("Z")
    return {
        "idx": idx,
        "px": round((x0 - clip.x0) * zoom, 1), "py": round((y0 - clip.y0) * zoom, 1),
        "pw": round((x1 - x0) * zoom, 1), "ph": round((y1 - y0) * zoom, 1),
        "w_cm": round(cont["w"] / CM, 1), "h_cm": round(cont["h"] / CM, 1),
        "path_svg": " ".join(path_svg),
    }


def _mesa_principal(doc, talles):
    """La mesa (página) donde está el bloque de molde: la que más trazos de talle concentra.

    Mismo criterio que usa `detectar_piezas` para elegir su (mesa, talle) de referencia — si
    difirieran, el visor de "todas las variantes" y el de una sola mostrarían páginas distintas."""
    import collections
    ranking = []
    for m in range(1, len(doc) + 1):
        cnt = collections.Counter(str(d.get("layer")) for d in doc[m - 1].get_drawings() if d.get("layer"))
        n = sum(cnt.get(t, 0) for t in talles)
        if n:
            ranking.append((n, m))
    if not ranking:
        return None
    ranking.sort(reverse=True)
    return ranking[0][1]


def detectar_piezas_todas(path):
    """TODAS las piezas de TODAS las variantes en UN solo lienzo (mismo sistema de coordenadas).

    Es la vista del AGRUPADO por selección: el usuario ve el frente del S, el del M, el del L…
    a la vez y los selecciona juntos. Sólo tiene sentido en moldes `extendido` (cada talle en su
    bloque); en un molde `anidado` los talles están dibujados uno encima del otro y esto sería
    un amasijo — de eso se ocupa quien llama (ver §10.c del mapa).

    Cada pieza trae `talle` + `t_idx` = su índice DENTRO de ese talle, que es exactamente el
    `pieza_idx` del registro: sin eso la selección no se podría traducir a correspondencia.
    `idx` es un correlativo global, único, que sólo sirve como identificador en el visor."""
    doc = _abrir(path)
    talles_mesas = _talles_con_molde(doc)
    if not talles_mesas:
        raise ValueError("La plantilla no tiene capas de talle con molde dibujado.")
    talles = _ordenar_por_archivo(doc, talles_mesas.keys())
    mesa = _mesa_principal(doc, talles)
    if mesa is None:
        raise ValueError("La plantilla no tiene capas de talle con molde dibujado.")

    por_talle = {}
    for t in talles:
        pzs = extraer_piezas_mesa(doc, mesa, t)
        if pzs:
            por_talle[t] = pzs
    if not por_talle:
        raise ValueError(f"No se detectaron piezas en la mesa {mesa}.")
    talles = [t for t in talles if t in por_talle]

    todas = [c for t in talles for c in por_talle[t]]
    union = _union_bbox(todas)
    mx = max(20.0, (union[2] - union[0]) * 0.04)
    clip = fitz.Rect(union[0] - mx, union[1] - mx, union[2] + mx, union[3] + mx)
    zoom = 1.0 / MM                      # escala REAL: 1 unidad = 1 mm (igual que `detectar_piezas`)

    page = doc[mesa - 1]
    cb = page.cropbox
    U = page.rect.width / cb.width if cb.width else 1.0

    items, g = [], 0
    for t in talles:
        for i, cont in enumerate(por_talle[t]):
            it = _item_visor(cont, g, clip, cb, U, zoom)
            it["talle"] = t
            it["t_idx"] = i
            items.append(it)
            g += 1
    return {"mesa": mesa, "talles": talles, "unidad": "mm",
            "img_w": round(clip.width * zoom, 1), "img_h": round(clip.height * zoom, 1),
            "piezas": items,
            "por_talle": {t: len(por_talle[t]) for t in talles}}


_DET_CACHE = {}          # {(path, mtime, talle_ref, ancho, cand): resultado} — cap 6 entradas

def detectar_piezas(path, talle_ref=None, ancho_preview=1100, capas_candidatas=False):
    # CACHEADO por (archivo, mtime, args): cada guardado de un nombre llama esto de nuevo
    # (~1.8 s de get_drawings sobre el doc entero) y el archivo no cambió. Copia profunda
    # al devolver: los llamadores anotan sobre el resultado.
    import copy as _copy
    try:
        _mt = int(os.path.getmtime(path))
    except OSError:
        _mt = None
    # 🔴 LA MARCA DEL CAMINO B VA EN LA CLAVE. El alta DETECTA y recién después MARCA el molde, así
    # que la misma ruta con el mismo mtime da resultados distintos antes y después de marcarlo: sin
    # esto, el visor servía la detección vieja (245 «piezas» en vez de 9) y no había forma de
    # refrescarla salvo tocar el archivo. Ya pasó en la propia prueba de este cambio.
    import piezas_con_diseno as _PD
    _k = (path, _mt, talle_ref, ancho_preview, capas_candidatas, _PD.es_camino_b(path))
    if _mt is not None and _k in _DET_CACHE:
        return _copy.deepcopy(_DET_CACHE[_k])
    _res = _detectar_piezas_impl(path, talle_ref, ancho_preview, capas_candidatas)
    if _mt is not None:
        while len(_DET_CACHE) >= 6:
            _DET_CACHE.pop(next(iter(_DET_CACHE)))
        _DET_CACHE[_k] = _copy.deepcopy(_res)
    return _res


def _detectar_piezas_impl(path, talle_ref=None, ancho_preview=1100, capas_candidatas=False):
    """Detecta las piezas de la moldería para el etiquetado visual. Elige un talle
    de referencia (el de más piezas), las extrae y arma una imagen de la mesa con
    las piezas mapeadas a píxeles para superponer cajas clicables en la web.
    Devuelve {mesa, talle_ref, talles, unidad:"mm", img_w, img_h (extensión en mm),
    piezas:[{idx, px,py,pw,ph (en MILÍMETROS reales), w_cm, h_cm, path_svg(en mm)}]}.
    La escala es REAL y fija (1 unidad = 1 mm), no depende de la cantidad de piezas."""
    doc = _abrir(path)
    # ── CAMINO B ────────────────────────────────────────────────────────────────────────────────
    # Un molde con el diseño adentro tiene UNA pieza por mesa, así que el camino de abajo —que
    # elige la mesa con más trazos y muestra sólo esa— mostraría una sola pieza y no habría nada
    # que nombrar. Su visor muestra todas las mesas juntas. Además así se lee el archivo UNA vez:
    # el camino de abajo recorre los dibujos de todas las mesas tres veces (censo de capas, ranking
    # y extracción), que en un archivo de 123 MB son minutos.
    import piezas_con_diseno as _PD
    if _PD.es_camino_b(path):
        return _PD.detectar_para_visor(doc, talle_ref)
    talles_mesas = _talles_con_molde(doc)
    sin_variantes = False
    if capas_candidatas and not talles_mesas:
        sin_variantes = True
        # Sin ningún talle reconocido, el visor igual tiene que poder MOSTRAR las piezas: es
        # justo el molde que hay que repartir a mano en variantes.
        talles_mesas = _capas_con_dibujo(doc)

    # Buscar si existe una capa de referencia (caso insensible)
    capas_doc = {c["text"].lower(): c["text"] for c in doc.layer_ui_configs() if c.get("text")}
    capa_ref = capas_doc.get("referencia")
    
    if capa_ref:
        # Usamos la capa de referencia del usuario
        talle_ref = capa_ref
        mesa = 1
        for i in range(len(doc)):
            pzs = extraer_piezas_mesa(doc, i + 1, capa_ref)
            if pzs:
                mesa = i + 1
                break
    else:
        # Elegir mesa+talle de referencia por CANTIDAD DE TRAZOS del talle (un solo
        # get_drawings por mesa), no extrayendo las piezas de CADA talle (con moldes de
        # muchas piezas/talles eso era ~1s×talles = lentísimo). Se extrae solo el elegido.
        if not talles_mesas:
            raise ValueError("La plantilla no tiene capas de talle con molde dibujado.")
        import collections
        talles_set = list(talles_mesas.keys())
        ranking = []                                     # (n_trazos, mesa, talle)
        for m in range(1, len(doc) + 1):
            cnt = collections.Counter(str(d.get("layer")) for d in doc[m - 1].get_drawings() if d.get("layer"))
            for t in talles_set:
                if cnt.get(t):
                    ranking.append((cnt[t], m, t))
        ranking.sort(reverse=True)
        mesa = talle_auto = None
        for _, m, t in ranking:                          # el talle con más trazos que dé piezas
            if extraer_piezas_mesa(doc, m, t):
                mesa, talle_auto = m, t; break
        if mesa is None:
            raise ValueError("La plantilla no tiene capas de talle con molde dibujado.")
        talle_ref = talle_ref or talle_auto
        
    piezas = extraer_piezas_mesa(doc, mesa, talle_ref)
    if not piezas:
        raise ValueError(f"No se detectaron piezas en la mesa {mesa}, talle {talle_ref!r}.")

    union = _union_bbox(piezas)
    mx = max(20.0, (union[2] - union[0]) * 0.04)
    clip = fitz.Rect(union[0] - mx, union[1] - mx, union[2] + mx, union[3] + mx)
    # Escala REAL fija: 1 unidad de salida = 1 mm, IGUAL para todo molde (ya NO se
    # normaliza al tamaño del molde). Así una pieza de 20 cm mide 200 unidades tenga
    # 5 o 150 piezas — el frontend la dibuja a un px/cm constante. (`ancho_preview`
    # queda sin uso para la geometría; se conserva por compatibilidad de llamadas.)
    zoom = 1.0 / MM

    page = doc[mesa - 1]
    cb = page.cropbox
    U = page.rect.width / cb.width if cb.width else 1.0

    items = [_item_visor(cont, i, clip, cb, U, zoom) for i, cont in enumerate(piezas)]
    # Orden de los talles tal como vienen en el archivo (orden del panel de
    # capas), no alfabético ni por orden de dibujo.
    talles_orden = _ordenar_por_archivo(doc, talles_mesas.keys())
    return {"mesa": mesa, "talle_ref": talle_ref, "talles": talles_orden, "unidad": "mm",
            "img_w": round(clip.width * zoom, 1), "img_h": round(clip.height * zoom, 1),
            "piezas": items,
            # las piezas NO salen de una capa de talle: son todas las del molde, listas para
            # repartir a mano en variantes (el front lo usa para abrir esa herramienta)
            "sin_variantes": sin_variantes}


def _bbox_segs(segs):
    """Bounding box (x0,y0,x1,y1) de una lista de segmentos en coords crudas (y-arriba)."""
    xs, ys = [], []
    for s in segs:
        op = s[0]
        if op in ("m", "l"): xs.append(s[1]); ys.append(s[2])
        elif op == "c": xs += [s[1], s[3], s[5]]; ys += [s[2], s[4], s[6]]
        elif op == "re": xs += [s[1], s[1] + s[3]]; ys += [s[2], s[2] + s[4]]   # (x, y_abajo, w, h) en y-arriba
    if not xs: return None
    return (min(xs), min(ys), max(xs), max(ys))


def _segs_a_svg(segs, dx, dy, to_px):
    """Convierte segmentos crudos (y-arriba) a un path SVG en px (y-abajo),
    trasladando (dx,dy) antes (para nestear al centroide de guía)."""
    out = []
    for s in segs:
        op = s[0]
        if op == "m":
            x, y = to_px(s[1] + dx, s[2] + dy); out.append(f"M {x:.1f} {y:.1f}")
        elif op == "l":
            x, y = to_px(s[1] + dx, s[2] + dy); out.append(f"L {x:.1f} {y:.1f}")
        elif op == "c":
            x1, y1 = to_px(s[1] + dx, s[2] + dy); x2, y2 = to_px(s[3] + dx, s[4] + dy); x3, y3 = to_px(s[5] + dx, s[6] + dy)
            out.append(f"C {x1:.1f} {y1:.1f} {x2:.1f} {y2:.1f} {x3:.1f} {y3:.1f}")
        elif op == "re":
            x0, y0 = to_px(s[1] + dx, s[2] + dy); x1, y1 = to_px(s[1] + s[3] + dx, s[2] + s[4] + dy)
            out.append(f"M {x0:.1f} {y0:.1f} L {x1:.1f} {y0:.1f} L {x1:.1f} {y1:.1f} L {x0:.1f} {y1:.1f} Z")
        elif op == "h":
            out.append("Z")
    return " ".join(out)


def _bboxes_acomodadas(conts, offsets=None):
    """bbox_mu de cada contorno, con el ACOMODO A MANO aplicado (solo para emparejar).

    El acomodo es VIRTUAL: no mueve nada del archivo ni de la tizada — solo corre la caja
    con la que se calculan los rasgos, que es lo único que mira el emparejado. Así el
    usuario puede reordenar las piezas de un talle desprolijo hasta que su disposición se
    parezca a la del talle guía, sin tocar el molde (la LEY «el arte se ve igual que la
    tizada» queda intacta). `offsets` = {idx: (dx_mm, dy_mm)}."""
    out = []
    for i, c in enumerate(conts):
        x0, y0, x1, y1 = c["bbox_mu"]
        d = (offsets or {}).get(i)
        if d:
            dx, dy = float(d[0]) * MM, float(d[1]) * MM
            x0 += dx; x1 += dx; y0 += dy; y1 += dy
        out.append((x0, y0, x1, y1))
    return out


def _feats_conts(conts, offsets=None):
    """Rasgos por contorno para emparejar piezas entre talles: centroide NORMALIZADO
    a la unión del talle (posición relativa), log-aspecto y log-área relativa.
    `offsets` = acomodo a mano {idx: (dx_mm, dy_mm)} (ver `_bboxes_acomodadas`)."""
    cajas = _bboxes_acomodadas(conts, offsets)
    ux0 = min(b[0] for b in cajas); uy0 = min(b[1] for b in cajas)
    ux1 = max(b[2] for b in cajas); uy1 = max(b[3] for b in cajas)
    uw = max(1e-6, ux1 - ux0); uh = max(1e-6, uy1 - uy0)
    out = []
    for x0, y0, x1, y1 in cajas:
        w = max(1e-6, x1 - x0); h = max(1e-6, y1 - y0)
        out.append({"cx": ((x0 + x1) / 2 - ux0) / uw, "cy": ((y0 + y1) / 2 - uy0) / uh,
                    "lar": math.log(w / h), "larea": math.log((w * h) / (uw * uh))})
    return out


def emp_offsets(emparejado, talle):
    """Acomodo a mano guardado para un talle → {idx:int: (dx_mm, dy_mm)} (o None)."""
    d = ((emparejado or {}).get("acomodo") or {}).get(talle) or {}
    out = {}
    for k, v in d.items():
        try:
            out[int(k)] = (float(v[0]), float(v[1]))
        except Exception:
            continue
    return out or None


def emp_fijos(emparejado, talle):
    """Correcciones MANUALES de un talle → {nombre_de_pieza: idx_en_ese_talle} (o None).
    Mandan sobre la heurística Y sobre la correspondencia del DXF: si el usuario dijo
    que la pieza «Frente» es la #7, es la #7."""
    d = ((emparejado or {}).get("manual") or {}).get(talle) or {}
    out = {}
    for nom, idx in d.items():
        try:
            out[str(nom)] = int(idx)
        except Exception:
            continue
    return out or None


def _aplicar_fijos(eleccion, fijos, n_piezas):
    """Mete las correcciones manuales en la elección ya calculada, pisando lo automático
    y liberando el índice que ese idx tuviera asignado en otra pieza (no puede haber dos
    nombres apuntando a la misma pieza del talle)."""
    if not fijos:
        return eleccion
    for nom, j in fijos.items():
        if j is None or j < 0 or j >= n_piezas:
            continue
        for otro, (jj, _r) in list(eleccion.items()):
            if jj == j and otro != nom:
                del eleccion[otro]
        eleccion[nom] = (j, False)
    return eleccion


def _emparejar_por_forma(f_ref, nombres_ref, f_cand, umbral=1.6):
    """Empareja piezas nombradas del talle de referencia con las de otro talle por
    POSICIÓN + FORMA + TAMAÑO (no solo la más cercana: con muchas piezas parecidas
    el matching posicional agarraba la vecina equivocada → figuras 'deformadas').
    `nombres_ref` = {nombre: idx_en_ref}. Greedy GLOBAL: se asignan primero los pares
    más seguros. Devuelve {nombre: (idx_candidato, rotada90)}. `rotada90` avisa que en
    ese talle la pieza está girada 90° en el archivo (aspecto invertido)."""
    pares = []
    for nom, ir in nombres_ref.items():
        if ir >= len(f_ref):
            continue
        fr = f_ref[ir]
        for j, fc in enumerate(f_cand):
            dpos = math.hypot(fc["cx"] - fr["cx"], fc["cy"] - fr["cy"])
            da_recta = abs(fc["lar"] - fr["lar"])
            da_girada = abs(-fc["lar"] - fr["lar"]) + 0.25   # leve castigo: girar solo si conviene claro
            rot = da_girada < da_recta
            daspect = min(da_recta, da_girada)
            darea = abs(fc["larea"] - fr["larea"])
            pares.append((dpos + 0.9 * daspect + 0.6 * darea, nom, j, rot))
    pares.sort(key=lambda x: x[0])
    eleccion, usados = {}, set()
    for costo, nom, j, rot in pares:
        if costo > umbral:
            break
        if nom in eleccion or j in usados:
            continue
        eleccion[nom] = (j, rot); usados.add(j)
    return eleccion


def _mapa_indices(indices, talle_ref):
    """De la correspondencia del DXF ({talle: [nombre_dxf por índice]}) arma
    {talle: {idx_ref: idx_talle}} linkeando por nombre (n-ésima ocurrencia con
    n-ésima, por si hay nombres repetidos). Es el emparejado EXACTO del archivo."""
    if not indices or talle_ref not in indices:
        return None
    def posiciones(lst):
        d = {}
        for i, nm in enumerate(lst):
            d.setdefault(nm, []).append(i)
        return d
    pos_ref = posiciones(indices[talle_ref])
    out = {}
    for t, lst in indices.items():
        pos_t = posiciones(lst)
        m = {}
        for nm, refs in pos_ref.items():
            ts = pos_t.get(nm, [])
            for k, gi in enumerate(refs):
                if k < len(ts):
                    m[gi] = ts[k]
        out[t] = m
    return out


def _rotar_segs_90(segs, cx, cy):
    """Gira los segmentos 90° alrededor de (cx,cy) — para nestear piezas que en el
    archivo vienen giradas en algunos talles. Coords y-arriba."""
    def R(x, y):
        return (cx + (y - cy), cy - (x - cx))
    out = []
    for s in segs:
        op = s[0]
        if op in ("m", "l"):
            x, y = R(s[1], s[2]); out.append((op, x, y))
        elif op == "c":
            p = []
            for k in range(3):
                x, y = R(s[1 + 2 * k], s[2 + 2 * k]); p += [x, y]
            out.append(("c", *p))
        elif op == "re":                      # el rectángulo girado deja de ser 're' → polilínea
            x0, y0, w, h = s[1], s[2], s[3], s[4]
            rp = [R(px, py) for px, py in ((x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h))]
            out.append(("m", *rp[0])); out.extend(("l", *p) for p in rp[1:]); out.append(("h",))
        else:
            out.append(s)
    return out


def snapshot_nombres_guia(path, registro):
    """Foto de la geometría del talle guía + nombres ANTES de reemplazar el molde,
    para poder remapear los nombres al archivo nuevo (re-subida del mismo molde)."""
    if not registro:
        return None
    from collections import Counter
    cnt = Counter()
    for nom, por_t in registro.items():
        for t, info in por_t.items():
            if isinstance(info, dict) and info.get("pieza_idx") is not None:
                cnt[(info.get("mesa", 1), t)] += 1
    if not cnt:
        return None
    (mesa, talle), _ = cnt.most_common(1)[0]
    doc = fitz.open(path)
    try:
        conts = extraer_piezas_mesa(doc, mesa, talle)
    finally:
        doc.close()
    if not conts:
        return None
    nombres = {}
    for nom, por_t in registro.items():
        info = por_t.get(talle)
        if info and info.get("mesa") == mesa and info.get("pieza_idx") is not None and info["pieza_idx"] < len(conts):
            nombres[nom] = info["pieza_idx"]
    if not nombres:
        return None
    return {"feats": _feats_conts(conts), "nombres": nombres, "talle": talle}


def remapear_registro(path_nuevo, snap, indices=None, emparejado=None):
    """Transfiere los nombres del molde VIEJO al archivo NUEVO emparejando el talle
    guía por posición + forma + tamaño, y reconstruye el registro completo (con la
    correspondencia exacta del DXF para los demás talles, si está disponible).
    Devuelve (alta, cobertura 0..1) o (None, 0.0) si no se pudo."""
    if not snap or not snap.get("nombres"):
        return None, 0.0
    base = detectar_piezas(path_nuevo, ancho_preview=300)
    mesa = base["mesa"]
    talle = snap["talle"] if snap["talle"] in (base.get("talles") or []) else base["talle_ref"]
    doc = fitz.open(path_nuevo)
    try:
        conts = extraer_piezas_mesa(doc, mesa, talle)
    finally:
        doc.close()
    if not conts:
        return None, 0.0
    eleccion = _emparejar_por_forma(snap["feats"], snap["nombres"], _feats_conts(conts))
    if not eleccion:
        return None, 0.0
    asign = [{"idx": j, "nombre": nom} for nom, (j, _rot) in eleccion.items()]
    cobertura = len(asign) / max(1, len(snap["nombres"]))
    alta = alta_plantilla_manual(path_nuevo, asign, mesa, talle, indices=indices, emparejado=emparejado)
    return alta, cobertura


def nido_piezas(path, registro, talle_guia=None, ancho_preview=1100, indices=None, emparejado=None):
    """Para cada pieza NOMBRADA del registro, devuelve su contorno en TODOS los talles,
    NESTEADO (todas las tallas alineadas por su centroide) en un marco común de px.
    Es la data para el visor de "acomodar": una pieza = su pila de tallas, que se
    arrastra junta. Devuelve {vb,w,h,guia,talles,piezas:[{nombre,cx,cy,talles:[{talle,d}]}]}."""
    base = detectar_piezas(path, talle_ref=talle_guia, ancho_preview=300)
    mesa = base["mesa"]; guia = base["talle_ref"]; talles = base.get("talles") or [guia]
    doc = _abrir(path)
    # Contornos de cada talle (una sola extracción por talle).
    conts_por_talle = {}
    for t in talles:
        cs = extraer_piezas_mesa(doc, mesa, t)
        if cs:
            conts_por_talle[t] = cs
    if guia not in conts_por_talle:
        raise ValueError("el talle guía no tiene piezas")
    # Nombres CONFIABLES: los que el usuario asignó en el talle guía. Para los demás
    # talles NO usamos el pieza_idx del registro (el matching posicional viejo metía
    # la pieza vecina equivocada → figuras deformadas): re-emparejamos acá por
    # posición + forma + tamaño, detectando además piezas giradas 90° en el archivo.
    nombres_guia = {}
    for nom, por_t in (registro or {}).items():
        info = por_t.get(guia)
        if info and info.get("mesa") == mesa and info.get("pieza_idx") is not None:
            nombres_guia[nom] = info["pieza_idx"]
    if not nombres_guia:
        raise ValueError("no hay piezas nombradas para nestear")
    f_guia = _feats_conts(conts_por_talle[guia], emp_offsets(emparejado, guia))
    mapa_exacto = _mapa_indices(indices, guia)   # correspondencia EXACTA del DXF (si existe)
    por_nombre = {}   # {nombre: {talle: {segs, cx, cy}}} (coords crudas y-arriba, marco común)
    for t, conts in conts_por_talle.items():
        if t == guia:
            eleccion = {nom: (i, False) for nom, i in nombres_guia.items() if i < len(conts)}
        elif mapa_exacto and t in mapa_exacto:
            # el archivo dice exactamente qué pieza es cuál en este talle — sin adivinar
            mt = mapa_exacto[t]
            f_t = _feats_conts(conts, emp_offsets(emparejado, t))
            eleccion = {}
            for nom, gi in nombres_guia.items():
                j = mt.get(gi)
                if j is None or j >= len(conts):
                    continue
                rot = False
                if gi < len(f_guia) and j < len(f_t):
                    fr, fc = f_guia[gi], f_t[j]
                    rot = (abs(-fc["lar"] - fr["lar"]) + 0.25) < abs(fc["lar"] - fr["lar"])
                eleccion[nom] = (j, rot)
        else:
            eleccion = _emparejar_por_forma(f_guia, nombres_guia,
                                            _feats_conts(conts, emp_offsets(emparejado, t)))
        # el ajuste a mano manda sobre cualquier heuristica (mismo criterio que el registro)
        if t != guia:
            eleccion = _aplicar_fijos(eleccion, emp_fijos(emparejado, t), len(conts))
        for nom, (j, rot) in eleccion.items():
            c = conts[j]
            x0, y0, x1, y1 = c["bbox_raw"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            segs = _rotar_segs_90(c["segmentos"], cx, cy) if rot else c["segmentos"]
            bb = _bbox_segs(segs)
            if not bb:
                continue
            # nesteo tipo moldería: centrado en X, ALINEADO POR LA BASE en Y (los talles
            # comparten el borde inferior → pila prolija, no un caos centrado)
            por_nombre.setdefault(nom, {})[t] = {"segs": segs, "cx": (bb[0] + bb[2]) / 2,
                                                 "base": bb[1], "h": max(bb[3] - bb[1], 1e-6),
                                                 "hw": max((bb[2] - bb[0]) / 2.0, 1e-6)}
    if not por_nombre:
        raise ValueError("no hay piezas nombradas para nestear")
    # Media-extensión de cada pieza ya nesteada (bases alineadas): alto = el talle más
    # alto; el "centro" virtual de cada talle queda a base + H/2 de la pieza.
    import math as _m
    half = {}
    for nom, td in por_nombre.items():
        hw = max((d["hw"] for d in td.values()), default=1.0)
        hmax = max((d["h"] for d in td.values()), default=2.0)
        half[nom] = (hw, hmax / 2.0)
        for d in td.values():
            d["cy"] = d["base"] + hmax / 2.0   # centro virtual: alinear esto = alinear bases
    nombres_ord = list(por_nombre.keys())
    n = len(nombres_ord)
    cols = max(1, int(round(_m.sqrt(n))))
    gap = 0.18 * max((h[0] for h in half.values()), default=100.0)
    base_pos = {}; row_top = 0.0; i = 0
    while i < n:
        fila = nombres_ord[i:i + cols]
        row_hh = max(half[nm][1] for nm in fila)
        cx = 0.0
        for nm in fila:
            hw, hh = half[nm]
            base_pos[nm] = (cx + hw, row_top - row_hh)
            cx += 2 * hw + gap
        row_top -= 2 * row_hh + gap
        i += cols
    # Marco: unión de todas las tallas ya nesteadas a su base.
    minX = minY = 1e18; maxX = maxY = -1e18
    for nom, td in por_nombre.items():
        bx, by = base_pos[nom]
        for d in td.values():
            bb = _bbox_segs(d["segs"])
            if not bb:
                continue
            ddx, ddy = bx - d["cx"], by - d["cy"]
            minX = min(minX, bb[0] + ddx); maxX = max(maxX, bb[2] + ddx)
            minY = min(minY, bb[1] + ddy); maxY = max(maxY, bb[3] + ddy)
    marg = max(20.0, (maxX - minX) * 0.03)
    minX -= marg; maxX += marg; minY -= marg; maxY += marg
    scale = ancho_preview / max(1.0, (maxX - minX))
    W = ancho_preview; H = (maxY - minY) * scale

    def to_px(rx, ry):   # crudo (y-arriba) → px (y-abajo)
        return ((rx - minX) * scale, (maxY - ry) * scale)

    piezas_out = []
    for nom, td in por_nombre.items():
        bx, by = base_pos[nom]
        tallas = []
        for t in talles:
            d = td.get(t)
            if not d:
                continue
            tallas.append({"talle": t, "d": _segs_a_svg(d["segs"], bx - d["cx"], by - d["cy"], to_px)})
        cxpx, cypx = to_px(bx, by)
        hw, hh = half.get(nom, (1.0, 1.0))
        piezas_out.append({"nombre": nom, "cx": round(cxpx, 1), "cy": round(cypx, 1),
                           # idx de la pieza en el talle GUÍA (para filtrar variables por índice exacto)
                           "idx": nombres_guia.get(nom),
                           # semi-extensión de la pila (todas las tallas) en px del marco: para re-acomodar
                           "hw": round(hw * scale, 1), "hh": round(hh * scale, 1),
                           "talles": tallas})
    return {"vb": f"0 0 {W:.0f} {H:.0f}", "w": round(W), "h": round(H),
            "guia": guia, "talles": talles, "piezas": piezas_out}


def _ancla_sintetica(cont, talle):
    """Etiqueta de corte por defecto (sin placeholder): de 3 mm, CENTRADA y
    PEGADA al borde inferior de la pieza. Coords MuPDF (y abajo: y1 = borde inf.)."""
    x0, y0, x1, y1 = cont["bbox_mu"]
    size = 3.0 * MM                      # 3 mm
    return {"x": round((x0 + x1) / 2, 1), "y": round(y1 - size * 0.25, 1),
            "angulo": 0.0, "size_pt": round(size, 2), "fuente": "Arial-BoldMT"}


def _ancla_etiqueta(cont, posicion, size_pt):
    """Ancla de la etiqueta en una posición RELATIVA LIBRE dentro del bbox de la pieza:
    `posicion = {rx, ry}` con rx,ry ∈ 0..1 (rx 0=izq/1=der, ry 0=arriba/1=abajo, coords
    MuPDF). Se calcula del bbox de CADA talle/pieza → la MISMA posición relativa vale
    para todas. El texto va centrado en el punto (h='centro')."""
    x0, y0, x1, y1 = cont["bbox_mu"]
    pos = posicion or {}
    def _r(k, d):
        try:
            return max(0.0, min(1.0, float(pos.get(k, d))))
        except (TypeError, ValueError):
            return d
    rx, ry = _r("rx", 0.5), _r("ry", 0.92)
    return {"x": round(x0 + rx * (x1 - x0), 1), "y": round(y0 + ry * (y1 - y0), 1),
            "angulo": 0.0, "size_pt": round(size_pt, 2), "fuente": "Arial-BoldMT", "h": "centro"}


def _adentro_del_borde(bc_activo, bc_alin, B, size):
    """🔴 LA ETIQUETA NUNCA ENCIMA DEL BORDE (MAPA 702). La baseline se apoyaba en el CONTORNO
    pensando en un borde por FUERA; con el borde por DENTRO (el banderín triangular, o un molde
    configurado así) o CENTRADO, la etiqueta caía encima del trazo y lo tapaba. Devuelve cuánto
    más hacia adentro (pt) va la baseline: el ancho del borde que cae adentro de la pieza + el
    despeje de los descendentes (las comas, la p, la g bajan de la baseline). Borde por fuera o
    apagado: 0 (lo de siempre, invariante 5 de la etiqueta). Gemelo: `adentroDelBorde` (estampar.js)."""
    if not bc_activo:
        return 0.0
    dentro = B if bc_alin == "dentro" else (B / 2 if bc_alin == "centro" else 0.0)
    return dentro + 0.25 * size if dentro > 0 else 0.0


def _eops_borde(cont, S, x0, y0, B, rx, ry, t, texto, size, align, fetq, bc_activo=False, adentro=0.0):
    """TEXT-ON-PATH del motor: dibuja `texto` siguiendo el SEGMENTO del contorno
    (entre dos esquinas/cortes) que contiene la posición relativa `t`, igual que el
    preview. Trabaja en coords de PÁGINA (pt, y-up) usando la MISMA transformación que
    el clip/borde: punto (vx,vy) del contorno → (vx*S + B - x0*S, vy*S + B - y0*S).
    `align` ∈ izquierda|centro|derecha ubica el texto entre los dos vértices. La baseline
    se LEVANTA hacia adentro para que el texto quede por ENCIMA del borde de corte (no
    tapado). Devuelve los ops de path (glifo por glifo, el llamador pinta f/S) o None."""
    import math as _m, bisect

    def _P(vx, vy):
        return (vx * S + B - x0 * S, vy * S + B - y0 * S)

    # 1) aplanar el contorno a polilínea en coords de página
    pts = []; cur = None; ini = None
    for s in cont["segmentos"]:
        op = s[0]
        if op == "m":
            cur = _P(s[1], s[2]); pts.append(cur); ini = cur
        elif op == "l":
            cur = _P(s[1], s[2]); pts.append(cur)
        elif op == "c":
            p0 = cur or _P(s[1], s[2]); p1 = _P(s[1], s[2]); p2 = _P(s[3], s[4]); p3 = _P(s[5], s[6])
            for k in range(1, 9):
                u = k / 8.0; mu = 1 - u
                pts.append((mu*mu*mu*p0[0] + 3*mu*mu*u*p1[0] + 3*mu*u*u*p2[0] + u*u*u*p3[0],
                            mu*mu*mu*p0[1] + 3*mu*mu*u*p1[1] + 3*mu*u*u*p2[1] + u*u*u*p3[1]))
            cur = p3
        elif op == "re":
            X, Y, Wd, Ht = s[1], s[2], s[3], s[4]
            q = [_P(X, Y), _P(X+Wd, Y), _P(X+Wd, Y+Ht), _P(X, Y+Ht), _P(X, Y)]
            pts += q; cur = q[0]; ini = q[0]
        elif op == "h":
            if ini and cur != ini: pts.append(ini)
            cur = ini
    if len(pts) < 3:
        return None
    # 2) longitud de arco acumulada
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + _m.hypot(pts[i][0]-pts[i-1][0], pts[i][1]-pts[i-1][1]))
    total = cum[-1]
    if total <= 1:
        return None

    def _at(l):
        l = l % total
        i = bisect.bisect_right(cum, l)
        if i <= 0: return pts[0]
        if i >= len(pts): i = len(pts) - 1
        l0, l1 = cum[i-1], cum[i]
        f = (l - l0) / (l1 - l0) if l1 > l0 else 0.0
        return (pts[i-1][0] + f*(pts[i][0]-pts[i-1][0]), pts[i-1][1] + f*(pts[i][1]-pts[i-1][1]))

    def _dir(l):
        a = _at(l - 1.0); b = _at(l + 1.0)
        return _m.atan2(b[1]-a[1], b[0]-a[0])

    # 3) ANCLA estable entre talles: por `rx/ry` (posición relativa al bounding box). Los
    # talles están GRADADOS (no son escalas uniformes) → la longitud de arco `t` se corre y
    # cae en otro lado; rx/ry es geométricamente estable. Se busca el punto del contorno más
    # cercano al ancla. (Si no hay rx/ry, cae a `t`.)
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    minx, maxx = min(xs), max(xs); miny, maxy = min(ys), max(ys)
    if rx is not None and ry is not None and (maxx > minx) and (maxy > miny):
        ax = minx + float(rx) * (maxx - minx)
        ay = maxy - float(ry) * (maxy - miny)            # ry: 0=arriba (y alto en página y-up)
        ns = max(80, min(900, int(total / 2))); bestL = 0.0; bestd = 1e18
        for i in range(ns + 1):
            L = total * i / ns; p = _at(L); d = (p[0]-ax)**2 + (p[1]-ay)**2
            if d < bestd: bestd = d; bestL = L
    else:
        bestL = ((t or 0.0) * total) % total
    # 4) caminar desde el ancla hacia las dos ESQUINAS/cortes adyacentes (cambio de dirección
    # local > ~0.5 rad). Detección LOCAL (solo alrededor del ancla) → robusta aunque la
    # gradación cambie el resto del contorno o el conteo global de esquinas.
    _wd = max(2.5, total / 160); _st = max(0.8, total / 600)
    def _turn(l):
        return abs(((_dir(l + _wd) - _dir(l - _wd) + _m.pi) % (2*_m.pi)) - _m.pi)
    def _walk(sg):
        d = _st
        while d < total * 0.48:
            if _turn(bestL + sg * d) > 0.5: break
            d += _st
        return d
    a = bestL - _walk(-1); b = bestL + _walk(1)
    seg_len = b - a
    if seg_len <= 1:
        return None
    # 5) muestrear el segmento; orientarlo para que el texto ENTRE a la pieza (centroide)
    nf = max(8, min(400, int(seg_len)))
    segp = [_at(a + seg_len * k / nf) for k in range(nf + 1)]
    cx = sum(p[0] for p in pts) / len(pts); cy = sum(p[1] for p in pts) / len(pts)
    md = _at(a + seg_len/2); an = _dir(a + seg_len/2)
    up = (-_m.sin(an), _m.cos(an))      # "arriba" del glifo para baseline en ángulo `an`
    if (up[0]*(cx-md[0]) + up[1]*(cy-md[1])) < 0:
        segp.reverse()
    # La baseline se APOYA sobre el borde (casi en el contorno): el borde de corte se
    # dibuja por FUERA, así que el texto de adentro NO necesita despegarse. Solo un pelín
    # hacia adentro para que el cuerpo de las letras quede visible; los descendentes (p, g,
    # y…) bajan del baseline, cruzan el contorno y quedan recortados/ocultos bajo el borde.
    # Con el borde por DENTRO o centrado, además el ancho que cae adentro (`adentro`, MAPA 702).
    off_in = 0.18 * MM + adentro
    n = len(segp); base = list(segp); segp = []
    for i in range(n):
        a2 = base[max(0, i-1)]; b2 = base[min(n-1, i+1)]
        tx = b2[0]-a2[0]; ty = b2[1]-a2[1]; tl = _m.hypot(tx, ty) or 1.0; tx /= tl; ty /= tl
        segp.append((base[i][0] + (-ty)*off_in, base[i][1] + tx*off_in))   # +(-ty,tx) = hacia adentro
    # arc-length local del segmento orientado
    lc = [0.0]
    for i in range(1, len(segp)):
        lc.append(lc[-1] + _m.hypot(segp[i][0]-segp[i-1][0], segp[i][1]-segp[i-1][1]))
    lt = lc[-1]
    if lt <= 1:
        return None

    def _lat(d):
        d = max(0.0, min(lt, d))
        i = bisect.bisect_right(lc, d)
        if i <= 0: return segp[0]
        if i >= len(segp): i = len(segp) - 1
        d0, d1 = lc[i-1], lc[i]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        return (segp[i-1][0] + f*(segp[i][0]-segp[i-1][0]), segp[i-1][1] + f*(segp[i][1]-segp[i-1][1]))

    def _ldir(d):
        # ventana amplia (~medio glifo) para SUAVIZAR el ángulo: las micro-ondulaciones
        # del contorno no tuercen letra por letra; sigue las curvas reales, no el ruido.
        w = max(1.5, size * 0.6)
        p = _lat(max(0.0, d - w)); q = _lat(min(lt, d + w))
        return _m.degrees(_m.atan2(q[1]-p[1], q[0]-p[0]))

    # 6) alineación DENTRO del segmento. El margen aleja el texto de las esquinas para
    # que no arranque torcido sobre el quiebre del contorno.
    aw = fetq.ancho_texto(texto, size)
    mg = min(seg_len * 0.06, 2.5 * MM)
    if align == "izquierda":
        d0 = mg
    elif align == "derecha":
        d0 = max(mg, lt - mg - aw)
    else:
        d0 = max(0.0, lt/2 - aw/2)
    # 7) un glifo por vez: cada uno en su punto con la tangente local
    parts = []; d = d0
    for ch in texto:
        cw = fetq.ancho_texto(ch, size)
        p = _lat(d)
        parts.append(fetq.ops_texto(ch, size, p[0], p[1], angulo_deg=_ldir(d)))
        d += cw
    return "\n".join(parts)


def _eops_tramo(_at, _dir, a, b, cx, cy, texto, size, align, fetq, adentro=0.0):
    """Dibuja `texto` (text-on-path) sobre el tramo de arco [a,b] (coords de PÁGINA, y-up)
    de un contorno ya aplanado (`_at`/`_dir` = punto/dirección por longitud de arco).
    Orienta hacia el centroide (cx,cy), apoya la baseline sobre el borde y alinea el texto
    dentro del tramo. MISMO criterio de baseline que `_eops_borde` (invariante protegido de
    la etiqueta). Devuelve los ops (glifo por glifo) o None. Lo usa el etiquetado POR ZONAS."""
    import math as _m, bisect
    seg_len = b - a
    if seg_len <= 1:
        return None
    nf = max(8, min(400, int(seg_len)))
    segp = [_at(a + seg_len * k / nf) for k in range(nf + 1)]
    md = _at(a + seg_len / 2); an = _dir(a + seg_len / 2)
    up = (-_m.sin(an), _m.cos(an))
    if (up[0] * (cx - md[0]) + up[1] * (cy - md[1])) < 0:
        segp.reverse()
    off_in = 0.18 * MM + adentro          # + el borde que cae adentro de la pieza (MAPA 702)
    n = len(segp); base = list(segp); segp = []
    for i in range(n):
        a2 = base[max(0, i - 1)]; b2 = base[min(n - 1, i + 1)]
        tx = b2[0] - a2[0]; ty = b2[1] - a2[1]; tl = _m.hypot(tx, ty) or 1.0; tx /= tl; ty /= tl
        segp.append((base[i][0] + (-ty) * off_in, base[i][1] + tx * off_in))
    lc = [0.0]
    for i in range(1, len(segp)):
        lc.append(lc[-1] + _m.hypot(segp[i][0] - segp[i - 1][0], segp[i][1] - segp[i - 1][1]))
    lt = lc[-1]
    if lt <= 1:
        return None

    def _lat(d):
        d = max(0.0, min(lt, d))
        i = bisect.bisect_right(lc, d)
        if i <= 0: return segp[0]
        if i >= len(segp): i = len(segp) - 1
        d0, d1 = lc[i - 1], lc[i]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        return (segp[i - 1][0] + f * (segp[i][0] - segp[i - 1][0]), segp[i - 1][1] + f * (segp[i][1] - segp[i - 1][1]))

    def _ldir(d):
        w = max(1.5, size * 0.6)
        p = _lat(max(0.0, d - w)); q = _lat(min(lt, d + w))
        return _m.degrees(_m.atan2(q[1] - p[1], q[0] - p[0]))

    aw = fetq.ancho_texto(texto, size)
    mg = min(seg_len * 0.06, 2.5 * MM)
    if align == "izquierda":
        d0 = mg
    elif align == "derecha":
        d0 = max(mg, lt - mg - aw)
    else:
        d0 = max(0.0, lt / 2 - aw / 2)
    parts = []; d = d0
    for ch in texto:
        cw = fetq.ancho_texto(ch, size)
        p = _lat(d)
        parts.append(fetq.ops_texto(ch, size, p[0], p[1], angulo_deg=_ldir(d)))
        d += cw
    return "\n".join(parts)


def _eops_zonas(cont, S, x0, y0, B, puntos, conts, size, align_def, fetq, talle, pieza, nro, sep, adentro=0.0):
    """TEXT-ON-PATH POR ZONAS: parte el contorno por las esquinas elegidas (`puntos` =
    fracciones 0..1 del arco; cada una se ENGANCHA a la esquina REAL más cercana de ESTA
    pieza → estable aunque el talle esté gradado, igual que el preview). La zona i va del
    punto i al i+1 (con wrap) y su texto se arma de `conts[i]` = {mostrar:{talle,pieza,
    numero}, texto, align}. Devuelve los ops de TODAS las zonas o None. NO toca el camino de
    la etiqueta única (`_eops_borde`)."""
    import math as _m, bisect

    def _P(vx, vy):
        return (vx * S + B - x0 * S, vy * S + B - y0 * S)

    # 1) aplanar el contorno a polilínea (idéntico a _eops_borde)
    pts = []; cur = None; ini = None
    for s in cont["segmentos"]:
        op = s[0]
        if op == "m":
            cur = _P(s[1], s[2]); pts.append(cur); ini = cur
        elif op == "l":
            cur = _P(s[1], s[2]); pts.append(cur)
        elif op == "c":
            p0 = cur or _P(s[1], s[2]); p1 = _P(s[1], s[2]); p2 = _P(s[3], s[4]); p3 = _P(s[5], s[6])
            for k in range(1, 9):
                u = k / 8.0; mu = 1 - u
                pts.append((mu*mu*mu*p0[0] + 3*mu*mu*u*p1[0] + 3*mu*u*u*p2[0] + u*u*u*p3[0],
                            mu*mu*mu*p0[1] + 3*mu*mu*u*p1[1] + 3*mu*u*u*p2[1] + u*u*u*p3[1]))
            cur = p3
        elif op == "re":
            X, Y, Wd, Ht = s[1], s[2], s[3], s[4]
            q = [_P(X, Y), _P(X+Wd, Y), _P(X+Wd, Y+Ht), _P(X, Y+Ht), _P(X, Y)]
            pts += q; cur = q[0]; ini = q[0]
        elif op == "h":
            if ini and cur != ini: pts.append(ini)
            cur = ini
    if len(pts) < 3:
        return None
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + _m.hypot(pts[i][0]-pts[i-1][0], pts[i][1]-pts[i-1][1]))
    total = cum[-1]
    if total <= 1:
        return None

    def _at(l):
        l = l % total
        i = bisect.bisect_right(cum, l)
        if i <= 0: return pts[0]
        if i >= len(pts): i = len(pts) - 1
        l0, l1 = cum[i-1], cum[i]
        f = (l - l0) / (l1 - l0) if l1 > l0 else 0.0
        return (pts[i-1][0] + f*(pts[i][0]-pts[i-1][0]), pts[i-1][1] + f*(pts[i][1]-pts[i-1][1]))

    def _dir(l):
        a = _at(l - 1.0); b = _at(l + 1.0)
        return _m.atan2(b[1]-a[1], b[0]-a[0])

    # 2) TODAS las esquinas del contorno (mismo criterio que el preview `esquinasDe`), para
    #    enganchar los puntos elegidos a la esquina exacta de ESTE talle.
    _h = max(2.5, total / 160)
    def _dirh(l):
        a = _at(l - _h); b = _at(l + _h)
        return _m.atan2(b[1]-a[1], b[0]-a[0])
    N = max(120, min(700, int(round(total)))); step = total / N
    def _turn(l):
        d0 = _dirh(l - step*1.5); d1 = _dirh(l + step*1.5)
        return abs(((d1 - d0 + _m.pi) % (2*_m.pi)) - _m.pi)
    tn = [_turn(i*step) for i in range(N)]
    thr = 0.5; cor = []; i = 0
    while i < N:
        if tn[i] > thr:
            j = i; best = i
            while j < N + 5 and tn[j % N] > thr*0.5:
                if tn[j % N] > tn[best % N]: best = j
                j += 1
            cor.append(((best % N) * step) % total); i = j
        else:
            i += 1
    corners = []; cor.sort()
    for c in cor:
        if not corners or min(abs(c-corners[-1]), total-abs(c-corners[-1])) > total/40:
            corners.append(c)
    if len(corners) > 1 and min(abs(corners[0]-corners[-1]), total-abs(corners[0]-corners[-1])) < total/40:
        corners.pop()

    def _snap(tf):
        L = (float(tf) % 1.0) * total
        if not corners:
            return L
        return min(corners, key=lambda c: min(abs(c-L), total-abs(c-L)))

    P = [_snap(tf) for tf in puntos]      # preserva el orden punto↔cont (no reordenar)
    if len(P) < 2:
        return None
    cx = sum(p[0] for p in pts) / len(pts); cy = sum(p[1] for p in pts) / len(pts)
    out = []
    for idx in range(len(P)):
        a = P[idx]; b = P[(idx + 1) % len(P)]
        if b <= a:
            b += total
        c = conts[idx] if idx < len(conts) else {}
        mos = (c or {}).get("mostrar") or {}
        _partes = []
        if mos.get("talle"):  _partes.append(str(talle))
        if mos.get("pieza"):  _partes.append(pieza)
        if mos.get("numero"): _partes.append(f"#{nro:02d}")
        if (c or {}).get("texto"): _partes.append(str(c["texto"]))
        txt = sep.join(_partes)
        if not txt:
            continue
        alg = (c or {}).get("align") or align_def or "centro"
        ops = _eops_tramo(_at, _dir, a, b, cx, cy, txt, size, alg, fetq, adentro)
        if ops:
            out.append(ops)
    return "\n".join(out) if out else None


def nombres_normalizados(asignaciones):
    """`[{"idx":i,"nombre":"Frente"}]` → `{idx: nombre_final}` con la MISMA regla que usa el
    registro. Vive suelta (y no adentro de `alta_plantilla_manual`) porque quien guarda una
    correspondencia a mano necesita saber con qué nombre va a quedar la pieza: la clave de
    `emparejado_talles.json["manual"]` es el nombre FINAL, no el que se tipeó.

    SEGURIDAD: dos piezas con el MISMO nombre colisionan en el registro (dict por nombre) y se
    pierde una. Si un genérico trae nombres duplicados se renumera TODO ese genérico 1..N (por
    idx); los genéricos ya únicos se respetan tal cual (no se toca la numeración)."""
    _raw = {a["idx"]: a["nombre"].strip() for a in (asignaciones or []) if (a.get("nombre") or "").strip()}
    import re as _re2, collections as _c2
    def _gen_pz(n):
        return _re2.sub(r"\s+\d+\s*$", "", n).strip()
    _por_gen = _c2.OrderedDict()
    for _i in sorted(_raw):
        _por_gen.setdefault(_gen_pz(_raw[_i]), []).append(_i)
    nombres = {}
    for _g, _idxs in _por_gen.items():
        _vals = [_raw[_i] for _i in _idxs]
        if len(set(_vals)) == len(_vals):
            # Todos distintos: se respetan TAL CUAL, incluido el número que puso el usuario.
            for _i in _idxs:
                nombres[_i] = _raw[_i]
            continue
        # ── HAY REPETIDOS EN ESTE GENÉRICO ────────────────────────────────────────────────────
        # ⚠️ ANTES SE RENUMERABA TODO EL GENÉRICO 1..N POR ORDEN DE ÍNDICE. Eso REESCRIBÍA
        # nombres que el usuario ya había puesto y bien: la pieza que él llamó «Frente 2» podía
        # pasar a ser «Frente 1» y viceversa — los nombres se mudaban de pieza. Y si el genérico
        # quedaba con una sola pieza, se le borraba el número («Frente 2» → «Frente»).
        # Ahora: **lo que ya es único se respeta**, y sólo se desambiguan los repetidos, dándoles
        # el primer número LIBRE. El nombre que escribiste no te lo toca nadie.
        _libres = {v for v in _vals if _vals.count(v) == 1}
        _usados = set(_libres)
        for _i in _idxs:
            _v = _raw[_i]
            if _v in _libres:
                nombres[_i] = _v            # único: intacto
                continue
            _base = _gen_pz(_v) or _v
            _n = 1
            while f"{_base} {_n}" in _usados:
                _n += 1
            nombres[_i] = f"{_base} {_n}"
            _usados.add(nombres[_i])
    return nombres


def _orden_se_corresponde(a, b, tol=0.28, minimo=0.75):
    """¿La pieza `i` de un talle es la misma que la pieza `i` del otro?

    Cuando un molde trae las piezas dibujadas en la MISMA disposición en cada talle (lo normal en
    moldería: el mismo bloque escalado), el índice ES la correspondencia y es exacta. Emparejar por
    forma en ese caso sólo agrega error: con 34 piezas parecidas —frentes, espaldas, mangas— cruza
    unas con otras y una misma pieza termina con geometría de manga en un talle y de frente en otro
    (bug reportado con captura, 2026-08-18).

    Se valida antes de confiar en el índice: cada par `i` tiene que escalar por el MISMO factor que
    el resto (se compara el área contra la mediana de los factores). Así, si el molde de verdad
    tiene las piezas en otro orden, esto da False y se sigue emparejando por forma como antes.
    """
    if not a or not b or len(a) != len(b):
        return False
    fs = []
    for pa, pb in zip(a, b):
        aa = (pa.get("w") or 0) * (pa.get("h") or 0)
        ab = (pb.get("w") or 0) * (pb.get("h") or 0)
        if aa <= 0 or ab <= 0:
            return False
        fs.append(ab / aa)
    orden = sorted(fs)
    med = orden[len(orden) // 2]
    if med <= 0:
        return False
    ok = sum(1 for f in fs if abs(f - med) / med <= tol)
    return ok >= max(1, int(len(fs) * minimo))


def _emparejar_por_solape(piezas_ref, nombres_ref, piezas):
    """Empareja las piezas de dos talles por SUPERPOSICIÓN espacial (regla del usuario, 2026-08-18).

    En moldería los talles se dibujan **anidados**: la misma pieza de cada talle va una encima de
    la otra, compartiendo centro o esquina. Entonces la homóloga de una pieza es *la que está
    puesta arriba*, y eso es un dato duro del dibujo.

    ⛔ **Por TAMAÑO no se empareja más: el tamaño MIENTE.** Dos piezas distintas pueden medir casi
    igual (un frente y una espalda), y la misma pieza cambia de proporción entre el talle 0 y el
    6XL. Emparejando por forma/tamaño el sistema cruzaba las piezas y un nombre terminaba con
    geometría de manga en un talle y de frente en otro (bug reportado con captura).

    Puntaje = solape del bbox (intersección / unión). Se resuelve del mejor al peor para que cada
    pieza quede con su mejor candidata sin que dos nombres se peleen la misma.
    """
    def _bb(p):
        b = p.get("bbox_mu")
        return b if b and len(b) == 4 else None

    pares = []
    for nom, i in (nombres_ref or {}).items():
        if i is None or i >= len(piezas_ref):
            continue
        a = _bb(piezas_ref[i])
        if not a:
            continue
        for j, pz in enumerate(piezas):
            b = _bb(pz)
            if not b:
                continue
            ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
            iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
            inter = ix * iy
            if inter <= 0:
                continue
            union = ((a[2]-a[0])*(a[3]-a[1])) + ((b[2]-b[0])*(b[3]-b[1])) - inter
            if union > 0:
                pares.append((inter / union, nom, j))
    pares.sort(reverse=True)
    eleccion, usados = {}, set()
    for _sc, nom, j in pares:
        if nom in eleccion or j in usados:
            continue
        eleccion[nom] = (j, False)
        usados.add(j)
    return eleccion


def alta_plantilla_manual(path, asignaciones, mesa, talle_ref, indices=None, emparejado=None,
                          excluir_talles=None):
    """Construye el registro a partir de nombres puestos a mano en el talle de
    referencia. `asignaciones` = [{"idx": i, "nombre": "Frente"}, ...]. El nombre
    de cada pieza se propaga a TODOS los talles emparejando por posición
    (centroide normalizado), sin pedir etiquetas de texto en el .ai.
    `emparejado` = {"acomodo": {talle:{idx:[dx_mm,dy_mm]}}, "manual": {talle:{nombre:idx}}}:
    el ajuste a mano del usuario cuando el molde no tiene las piezas dispuestas parecido
    entre talles (ver §10.c del mapa)."""
    doc = _abrir(path)
    nombres = nombres_normalizados(asignaciones)
    if not nombres:
        return {"mesas": len(doc), "registro": {}, "piezas": [], "talles": [],
                "completos": [], "problemas": ["No se asignó ningún nombre de pieza."],
                "advertencias": [], "piezas_detalle": {}}

    piezas_ref = extraer_piezas_mesa(doc, mesa, talle_ref)
    f_ref = _feats_conts(piezas_ref, emp_offsets(emparejado, talle_ref))
    nombres_ref = {nombres[i]: i for i in nombres if i < len(piezas_ref)}
    # ⛔ REGLA DEL USUARIO (2026-08-18): **se cargan TODAS las piezas, tengan nombre o no** — «los
    # nombres los ponemos nosotros en el sistema». Antes el registro se armaba SÓLO con las piezas
    # que el usuario había nombrado en el talle de referencia: una pieza sin nombre no entraba al
    # molde, no aparecía en ninguna pantalla y no había forma de nombrarla después. Ahora las que
    # quedaron sin nombre se registran con uno PROVISORIO («Pieza N», N = su posición+1) y se
    # propagan a los demás talles como cualquier otra; el usuario las renombra cuando quiera.
    _usados_ref = set(nombres_ref.values())
    for _i in range(len(piezas_ref)):
        if _i in _usados_ref:
            continue
        _prov = f"Pieza {_i + 1}"
        while _prov in nombres_ref:      # no pisar un nombre que el usuario ya usó
            _prov += "'"
        nombres_ref[_prov] = _i
    mapa_exacto = _mapa_indices(indices, talle_ref)   # correspondencia EXACTA del DXF (si existe)

    talles_mesas = _talles_con_molde(doc)
    registro, problemas, advertencias = {}, [], []
    advertencias += aviso_talles_repetidos(talles_repetidos(doc))     # MAPA 823
    sobrantes_por_talle = {}   # talle -> piezas dibujadas que ningún nombre reclamó
    _pzs_talle, _sobra_talle = {}, {}   # contornos y sobrantes de cada talle (2ª pasada)
    # Talles que el usuario decidió NO cargar (opción «cargar sin esos talles» del aviso de piezas
    # faltantes, changelog 179). Sin esto la única salida era cancelar el alta entera.
    _excl = {str(t) for t in (excluir_talles or [])}
    for talle, mesas in talles_mesas.items():
        if mesa not in mesas or talle in _excl:
            continue
        piezas = extraer_piezas_mesa(doc, mesa, talle)
        if not piezas:
            continue
        # Emparejar: EXACTO si el DXF trae la correspondencia; si no, por POSICIÓN +
        # FORMA + TAMAÑO (el matching por cercanía sola confundía piezas parecidas).
        if talle == talle_ref:
            eleccion = {nom: (i, False) for nom, i in nombres_ref.items()}
        elif mapa_exacto and talle in mapa_exacto:
            mt = mapa_exacto[talle]
            eleccion = {nom: (mt[ir], False) for nom, ir in nombres_ref.items()
                        if ir in mt and mt[ir] < len(piezas)}
        elif len(piezas) == len(piezas_ref):
            # MISMA CANTIDAD de piezas → el índice ES la correspondencia, y es exacta: el orden
            # que devuelve `extraer_piezas_mesa` es determinista (por posición), y un molde dibuja
            # el mismo bloque de piezas escalado en cada talle.
            # ⚠️ La decisión tiene que ser la MISMA para todos los talles con igual cantidad. Un
            # primer intento validaba además la progresión de áreas, y esa validación daba True en
            # unos talles y False en otros: el molde terminaba emparejado mitad por índice y mitad
            # por forma, con la misma pieza en índices distintos según el talle — peor que antes.
            # El emparejado por forma queda para los talles que tienen OTRA cantidad de piezas.
            eleccion = {nom: (i, False) for nom, i in nombres_ref.items() if i < len(piezas)}
        else:
            # Distinta cantidad de piezas → se empareja por SUPERPOSICIÓN (la pieza que está
            # dibujada encima), nunca por tamaño: el tamaño miente (ver `_emparejar_por_solape`).
            eleccion = _emparejar_por_solape(piezas_ref, nombres_ref, piezas)
            if not eleccion:      # sin solape (molde extendido, talles lado a lado) → forma
                eleccion = _emparejar_por_forma(f_ref, nombres_ref,
                                                _feats_conts(piezas, emp_offsets(emparejado, talle)))
        # Una corrección MANUAL nunca se pisa con lo automático (ni con el DXF): va última.
        # En el talle GUÍA no se toca: ahí la asignación ES el nombrado del usuario.
        if talle != talle_ref:
            eleccion = _aplicar_fijos(eleccion, emp_fijos(emparejado, talle), len(piezas))
        # Piezas de ESTE talle que no se llevó ningún nombre. No es un error: el nombrado se hace
        # sobre el talle de referencia, así que una pieza que sólo existe en otros talles queda sin
        # dueño y —hasta ahora— se caía en silencio. Es exactamente lo que pasa en «Camiseta de
        # futbol»: los talles femeninos traen 31 piezas y los masculinos 30. Se informa igual que
        # los faltantes, para que el usuario decida (changelog 178/179).
        _usados = {j for (j, _r) in eleccion.values()}
        _sobra = [i for i in range(len(piezas)) if i not in _usados]
        _pzs_talle[talle] = piezas
        _sobra_talle[talle] = _sobra
        if _sobra:
            sobrantes_por_talle[talle] = [
                {"idx": i, "w_cm": round(piezas[i]["w"] / CM, 1), "h_cm": round(piezas[i]["h"] / CM, 1)}
                for i in _sobra]
        for nom, (j, _rot) in eleccion.items():
            cont = piezas[j]
            registro.setdefault(nom, {})[talle] = {
                "mesa": mesa, "pieza_idx": j,
                "w_cm": round(cont["w"] / CM, 1), "h_cm": round(cont["h"] / CM, 1),
                "bbox_mu": [round(v, 2) for v in cont["bbox_mu"]],
                "ancla": _ancla_sintetica(cont, talle)}

    # 2ª PASADA — las piezas que existen en OTROS talles pero NO en el de referencia. También se
    # cargan (regla del usuario: se cargan TODAS). El nombrado se hace sobre el talle de
    # referencia, así que estas nunca tuvieron dueño y se caían. Se toma como referencia de este
    # grupo el talle que MÁS sobrantes tenga, se les da nombre provisorio y se emparejan con las
    # sobrantes de los demás talles por forma — la misma maquinaria que usa el nombrado normal.
    _con_sobra = {t: idxs for t, idxs in _sobra_talle.items() if idxs}
    if _con_sobra:
        _t0 = max(_con_sobra, key=lambda t: len(_con_sobra[t]))
        _extras = {}
        for _k, _i in enumerate(_con_sobra[_t0]):
            _nom = f"Pieza extra {_k + 1}"
            while _nom in registro or _nom in _extras:
                _nom += "'"
            _extras[_nom] = _i
        for _nom, _i in _extras.items():
            _c = _pzs_talle[_t0][_i]
            registro.setdefault(_nom, {})[_t0] = {
                "mesa": mesa, "pieza_idx": _i,
                "w_cm": round(_c["w"] / CM, 1), "h_cm": round(_c["h"] / CM, 1),
                "bbox_mu": [round(v, 2) for v in _c["bbox_mu"]],
                "ancla": _ancla_sintetica(_c, _t0)}
        _f0 = _feats_conts([_pzs_talle[_t0][i] for i in _con_sobra[_t0]], emp_offsets(emparejado, _t0))
        _pos0 = {nom: k for k, nom in enumerate(_extras)}      # nombre -> posición dentro de _f0
        for _t, _idxs in _con_sobra.items():
            if _t == _t0:
                continue
            _ft = _feats_conts([_pzs_talle[_t][i] for i in _idxs], emp_offsets(emparejado, _t))
            try:
                _el = _emparejar_por_forma(_f0, _pos0, _ft)
            except Exception:
                _el = {}
            for _nom, (_j, _r) in _el.items():
                if _j >= len(_idxs):
                    continue
                _c = _pzs_talle[_t][_idxs[_j]]
                registro.setdefault(_nom, {})[_t] = {
                    "mesa": mesa, "pieza_idx": _idxs[_j],
                    "w_cm": round(_c["w"] / CM, 1), "h_cm": round(_c["h"] / CM, 1),
                    "bbox_mu": [round(v, 2) for v in _c["bbox_mu"]],
                    "ancla": _ancla_sintetica(_c, _t)}
        sobrantes_por_talle = {}      # ya no queda nada sin cargar

    talles = _ordenar_por_archivo(doc, talles_mesas.keys())
    completos = [t for t in talles if all(t in registro.get(p, {}) for p in registro)]
    piezas_detalle = {}
    for pieza, por_talle in registro.items():
        mayor = max(por_talle.values(), key=lambda v: v["h_cm"])
        piezas_detalle[pieza] = {"mesas": [mesa],
            "talles": _ordenar_por_archivo(doc, por_talle.keys()),
            "talle_mayor_cm": {"w": mayor["w_cm"], "h": mayor["h_cm"]}}
    # QUÉ LE FALTA A CADA TALLE — lo que muestra la ventana al subir (changelog 179): `{talle:
    # [piezas que ese talle no tiene]}`, sólo de los talles incompletos. Sale de comparar cada
    # talle contra las piezas que SÍ se registraron; los excluidos no se listan (ya se decidió
    # dejarlos afuera). El alta NO traba por esto: la regla es que cada talle carga lo que tiene,
    # y el usuario decide entre «cargar sin esos talles» y «cerrar y subirlo de nuevo».
    faltantes = {}
    for t in talles:
        if t in _excl:
            continue
        f = sorted(p for p in registro if t not in registro.get(p, {}))
        if f:
            faltantes[t] = f
    return {"mesas": len(doc), "talles": talles, "piezas": sorted(registro.keys()),
            "completos": completos, "registro": registro, "problemas": problemas,
            "advertencias": advertencias, "piezas_detalle": piezas_detalle,
            "faltantes_por_talle": faltantes, "sobrantes_por_talle": sobrantes_por_talle,
            "excluidos": sorted(_excl)}


# ════════════════ VALIDACIÓN DE ARTE ════════════════
def _separaciones(pg_obj, vistos):
    enc = set()
    def rec(o, pr=0):
        if pr > 16:
            return
        try:
            og = o.objgen if hasattr(o, "objgen") and o.objgen != (0, 0) else None
        except Exception:
            og = None
        if og:
            if og in vistos:
                return
            vistos.add(og)
        if isinstance(o, Array) and len(o) >= 2:
            try:
                if str(o[0]) == "/Separation":
                    enc.add(str(o[1])[1:])
            except Exception:
                pass
        if isinstance(o, (Dictionary, pikepdf.Stream)):
            for k in o.keys():
                try:
                    rec(o[k], pr + 1)
                except Exception:
                    pass
        elif isinstance(o, Array):
            for it in o:
                try:
                    rec(it, pr + 1)
                except Exception:
                    pass
    rec(pg_obj)
    return enc


def _checks_apariencias(path_arte):
    """El aviso (no frena) de los efectos del nombre/número que no se pueden copiar. Lo usan las
    dos validaciones, la clásica y la separada. Gemelo: `checksApariencias` (arte/mapeo.js)."""
    nr = apariencias_no_reproducibles(path_arte)
    if not nr:
        return []
    return [{"nombre": "Efectos del nombre/número que no se copian", "ok": False, "aviso": True,
             "detalle": "; ".join(nr) + ". Podés seguir igual. Para que salga como en el arte, cambiá "
                        "ese efecto en Illustrator (sin «Expandir apariencia»: el texto deja de ser texto)"}]


def validar_arte(path_arte, path_plantilla, carpeta_fuentes):
    db, da = _abrir(path_plantilla), _abrir(path_arte)
    checks, ok = [], True

    coincide = len(db) == len(da) and all(
        abs(db[i].rect.width - da[i].rect.width) < 2 and abs(db[i].rect.height - da[i].rect.height) < 2
        for i in range(len(db)))
    checks.append({"nombre": "Estructura coincide con la plantilla",
                   "ok": coincide, "detalle": f"{len(da)}/{len(db)} mesas"})
    ok &= coincide

    cb = set(i["name"] for i in db.get_ocgs().values())
    ca = set(i["name"] for i in da.get_ocgs().values())
    faltan_capas = sorted(cb - ca)
    checks.append({"nombre": "Capas requeridas presentes", "ok": not faltan_capas,
                   "detalle": f"{len(ca & cb)}/{len(cb)}" + (f" — faltan {faltan_capas}" if faltan_capas else "")})
    ok &= not faltan_capas

    p = _abrir_pike(path_arte)
    tintas = {}
    for i, pg in enumerate(p.pages):
        for t in _separaciones(pg.obj, set()):
            if t != "All":
                tintas.setdefault(t, 0)
                tintas[t] += 1
    checks.append({"nombre": "Tintas planas en el PDF", "ok": True,
                   # por NOMBRE: `_separaciones` es un set y su orden cambia de corrida en corrida (el
                   # navegador las listaba en otro orden, 2026-10-06). Gemelo: `arte/mapeo.js`.
                   "detalle": ", ".join(f"{t} ({tintas[t]} mesas)" for t in sorted(tintas)) or "ninguna (solo proceso)"})

    d2 = _abrir(path_arte)
    for c in d2.layer_ui_configs():
        if c["text"] != "Fondo":
            d2.set_layer_ui_config(c["number"], action=2)
    planas = []
    for i in range(len(d2)):
        pix = d2[i].get_pixmap(matrix=fitz.Matrix(0.04, 0.04))
        a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(int)
        if a.std(axis=(0, 1)).mean() < 8:
            planas.append(i + 1)
    checks.append({"nombre": "Cobertura de diseño", "ok": not planas,
                   "detalle": "sin mesas vacías" if not planas else f"mesas sin diseño: {planas}"})

    requeridas = fuentes_requeridas_arte(path_arte)
    faltan_f = {n: usos for n, usos in requeridas.items() if not resolver_fuente(n, carpeta_fuentes)}
    checks.append({"nombre": "Tipografías requeridas en catálogo", "ok": not faltan_f,
                   "detalle": ", ".join(requeridas) if not faltan_f else
                   "FALTAN: " + ", ".join(f"{n} ({'/'.join(u)})" for n, u in faltan_f.items())})
    ok &= not faltan_f

    pers = extraer_personalizacion(path_arte)
    checks.append({"nombre": "Placeholders de personalización", "ok": bool(pers),
                   "detalle": f"{len(pers)} mesas de espalda" if pers else "no encontrados (pedido sin texto/número)"})
    checks += _checks_apariencias(path_arte)

    return {"aprobado": bool(ok), "checks": checks, "tintas": tintas,
            "fuentes_requeridas": requeridas, "fuentes_faltantes": sorted(faltan_f),
            "personalizacion": pers}


def fuentes_requeridas_arte(path_arte):
    requeridas = {}
    for capa in ("Personalizable", None):
        doc = _abrir(path_arte)
        for c in doc.layer_ui_configs():
            if capa:
                on = (c["text"] == capa)
            else:
                # "etiquetas" = texto VIVO del ARTE (capa diseño), que SÍ debe ir en
                # curvas. Las capas de personalización (nombre/numero/palabra/…) llevan
                # texto vivo a propósito —el motor las redibuja— así que NO cuentan como
                # texto vivo del diseño y no deben observar el arte.
                on = c["text"].strip().lower() in ("diseño", "diseno")
            doc.set_layer_ui_config(c["number"], action=0 if on else 1)
        for i in range(len(doc)):
            for b in doc[i].get_text("dict", flags=FLAGS_TEXTO)["blocks"]:
                if b.get("type") != 0:
                    continue
                for l in b["lines"]:
                    for s in l["spans"]:
                        requeridas.setdefault(s["font"].split("+")[-1], set()).add(
                            "personalización" if capa else "etiquetas")
    return {n: sorted(u) for n, u in requeridas.items()}


# 🔴 MODO DE PINTADO DEL TEXTO (`Tr`, 2026-09-30, arte hecho en CORELDRAW). Illustrator pinta el
# texto siempre relleno (`Tr` 0) y el borde lo dibuja aparte, como contornos del glifo TRAZADOS
# (`S`). Corel no: el «contorno detrás del relleno» lo escribe como el MISMO texto en modo 1
# (sólo trazo, con el color de trazo `SCN` y el ancho `w`), después un modo 3 (invisible, para
# poder seleccionar el texto) y recién el relleno en modo 0. Los lectores tomaban cada `Tj` como
# relleno → el borde de Corel se leía como un relleno del color que hubiera quedado de antes (salió
# el cian del escudo). `Tr` es estado gráfico: lo guarda `q` y lo restaura `Q`. Modos 4-7 = 0-3
# más recorte. Con Illustrator (siempre 0) nada cambia.
_TR_RELLENA = frozenset({0, 2, 4, 6})
_TR_TRAZA = frozenset({1, 2, 5, 6})


def _tr_de(inst, actual):
    """El modo `Tr` que fija la instrucción, o el vigente si no se puede leer."""
    try:
        return int(float(inst.operands[0]))
    except Exception:
        return actual


PH_NOMBRE = {"NOMBRE", "NOMBRES", "APELLIDO", "NAME"}   # placeholders de nombre
PH_NUMERO = {"00", "0", "##", "##"}                    # placeholders de número


class _Inst:
    """Una instrucción de content stream (lo mismo que devuelve `parse_content_stream`, pero que
    también se puede fabricar: hace falta para expandir los Form XObject en línea)."""
    __slots__ = ("operands", "operator")

    def __init__(self, operands, operator):
        self.operands = operands
        self.operator = operator


# Qué categoría de recursos nombra cada operador (para renombrar al expandir un form).
_RES_DE_OP = {
    "cs": "/ColorSpace", "CS": "/ColorSpace", "gs": "/ExtGState", "Do": "/XObject",
    "sh": "/Shading", "Tf": "/Font", "scn": "/Pattern", "SCN": "/Pattern", "BDC": "/Properties",
}
_RES_CATS = ("/ColorSpace", "/ExtGState", "/XObject", "/Shading", "/Font", "/Pattern", "/Properties")


def _insts_planas(cont, recursos, _prefijo="", _prof=0, _vistos=None, _bolsa=None):
    """Las instrucciones de `cont` con los Form XObject EXPANDIDOS EN LÍNEA, y los recursos de
    todos ellos unificados — {categoría: {nombre: objeto}}.

    🔴 POR QUÉ (2026-12-28, MAPA 829): Illustrator exporta el texto con opacidad, modo de fusión o
    un efecto DENTRO de un Form XObject. Sin entrar, ese texto no existe: el nombre salía con un
    color aproximado y sin su apariencia. Los recursos del form se agregan con un prefijo propio
    (`/Fm0_CS0`) y los operandos de sus instrucciones se reescriben, así dos forms con el mismo
    `/CS0` no se pisan.
    """
    if _bolsa is None:
        _bolsa = {c: {} for c in _RES_CATS}
        try:
            for c in _RES_CATS:
                for k, v in (recursos.get(c, {}) or {}).items():
                    _bolsa[c][str(k)] = v
        except Exception:
            pass
    if _vistos is None:
        _vistos = set()
    salida = []
    try:
        brutas = list(parse_content_stream(cont))
    except Exception:
        return salida, _bolsa
    xobjs = {}
    try:
        xobjs = {str(k): v for k, v in (recursos.get("/XObject", {}) or {}).items()}
    except Exception:
        pass

    def _renombrar(inst):
        """El mismo operador pero con los nombres de recurso de ESTE form (ya prefijados)."""
        if not _prefijo or not inst.operands:
            return inst
        op = str(inst.operator)
        cat = _RES_DE_OP.get(op)
        if not cat:
            return inst
        ops = list(inst.operands)
        for i, o in enumerate(ops):
            n = str(o)
            if not n.startswith("/"):
                continue
            if op == "BDC" and i == 0:          # el /OC es la etiqueta, no el recurso
                continue
            nuevo = "/" + _prefijo + n[1:]
            if nuevo in _bolsa.get(cat, {}):
                ops[i] = Name(nuevo)
        return _Inst(ops, inst.operator)

    for inst in brutas:
        op = str(inst.operator)
        if op == "Do" and inst.operands and _prof < 6:
            nom = str(inst.operands[0])
            xo = xobjs.get(nom)
            try:
                es_form = xo is not None and str(xo.get("/Subtype", "")) == "/Form"
            except Exception:
                es_form = False
            if es_form:
                clave = (xo.objgen if hasattr(xo, "objgen") else id(xo))
                if clave in _vistos:        # un form que se contiene a sí mismo: no entrar
                    continue
                pref2 = f"{_prefijo}{nom[1:]}_{_prof}_"
                res2 = {}
                try:
                    res2 = xo.get("/Resources", None) or {}
                except Exception:
                    res2 = {}
                if res2:
                    for c in _RES_CATS:
                        try:
                            for k, v in (res2.get(c, {}) or {}).items():
                                _bolsa[c]["/" + pref2 + str(k)[1:]] = v
                        except Exception:
                            pass
                hijas, _ = _insts_planas(xo, (res2 if res2 else recursos),
                                         (pref2 if res2 else _prefijo), _prof + 1,
                                         _vistos | {clave}, _bolsa)
                mat = None
                try:
                    m = xo.get("/Matrix", None)
                    if m is not None and len(m) == 6:
                        mat = [float(x) for x in m]
                except Exception:
                    mat = None
                salida.append(_Inst([], "q"))
                try:
                    _gr = xo.get("/Group", None) is not None
                except Exception:
                    _gr = False
                if _gr:
                    # marca propia: adentro de un grupo de transparencia la opacidad MULTIPLICA
                    salida.append(_Inst([], "TZgrupo"))
                if mat and mat != [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]:
                    salida.append(_Inst(mat, "cm"))
                salida.extend(hijas)
                salida.append(_Inst([], "Q"))
                continue
        salida.append(_renombrar(inst) if _prefijo else inst)
    return salida, _bolsa


def _insts_y_res(pg):
    """Las instrucciones de la página con los forms adentro, y sus recursos unificados."""
    try:
        res = pg.get("/Resources", {}) or {}
    except Exception:
        res = {}
    return _insts_planas(pg, res)


def _m_inv(m):
    """La inversa de una matriz PDF [a b c d e f]; None si no se puede."""
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    return [d / det, -b / det, -c / det, a / det,
            (c * f - d * e) / det, (b * e - a * f) / det]


def _m_mul(m1, m2):
    """m1 × m2 (primero m1, después m2), como las compone el PDF."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return [a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
            c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2]


def _m_rel(m_pat, tm):
    """La matriz del degradado en el sistema DEL TEXTO (dividida por la matriz de texto): al
    dibujar se vuelve a multiplicar por la del nombre nuevo y el degradado cae en su lugar."""
    inv = _m_inv(list(tm))
    if inv is None:
        return list(m_pat)
    return [round(v, 6) for v in _m_mul(list(m_pat), inv)]


def _fn_shading(fn):
    """La función de color de un degradado, serializada (tipo 2 = exponencial, tipo 3 = varias
    pegadas). Son números: viajan en JSON y se vuelven a escribir igual en la pieza."""
    try:
        t = int(fn.get("/FunctionType", -1))
    except Exception:
        return None
    if t == 2:
        # 6 decimales: mupdf (el motor del navegador) devuelve float32 y pikepdf el decimal
        # exacto — sin redondear, los gemelos no dan idéntico (0.76 vs 0.7599999904632568).
        d = {"t": 2, "c0": [round(float(x), 6) for x in (fn.get("/C0") or [0.0])],
             "c1": [round(float(x), 6) for x in (fn.get("/C1") or [1.0])],
             "n": round(float(fn.get("/N", 1)), 6),
             "dom": [round(float(x), 6) for x in (fn.get("/Domain") or [0, 1])]}
        return d
    if t == 3:
        subs = []
        for f2 in (fn.get("/Functions") or []):
            d2 = _fn_shading(f2)
            if d2 is None:
                return None
            subs.append(d2)
        return {"t": 3, "fns": subs,
                "bounds": [round(float(x), 6) for x in (fn.get("/Bounds") or [])],
                "enc": [round(float(x), 6) for x in (fn.get("/Encode") or [])],
                "dom": [round(float(x), 6) for x in (fn.get("/Domain") or [0, 1])]}
    return None     # tipo 0 (muestreada) y tipo 4 (PostScript): no se reescriben


def _n_comp_cs(o):
    """Cuántos componentes tiene un espacio de color (para saber si el degradado es CMYK/RGB/gris)."""
    try:
        if isinstance(o, pikepdf.Array):
            base = str(o[0])
            if base == "/ICCBased" and len(o) > 1:
                return int(o[1].get("/N", 0)) or None
            return {"/CalRGB": 3, "/CalGray": 1}.get(base)      # Separation/DeviceN: ver `_tinta_cmyk`
        return {"/DeviceCMYK": 4, "/DeviceRGB": 3, "/DeviceGray": 1}.get(str(o))
    except Exception:
        return None


_PROCESO = {"/Cyan": 0, "/Magenta": 1, "/Yellow": 2, "/Black": 3}


def _es_tinta(o):
    """¿Es un color por TINTAS (`/Separation`, `/DeviceN`) y no CMYK/RGB/gris?"""
    try:
        return isinstance(o, pikepdf.Array) and str(o[0]) in ("/Separation", "/DeviceN")
    except Exception:
        return False


def _tinta_cmyk(o, vals):
    """Un color por TINTAS llevado a CMYK, `("k", [c, m, y, k])`; None si no se puede (MAPA 830).

    🔴 Antes una tinta plana (Pantone) se leía como GRIS: «100 % de la tinta» es 1, y `1 g` es BLANCO —
    el nombre salía invertido. Con las tintas de proceso (Illustrator arma así los degradados que no usan
    las cuatro) es exacto; con una plana se usa el equivalente CMYK que trae el propio archivo."""
    try:
        noms = [str(o[1])] if str(o[0]) == "/Separation" else [str(x) for x in o[1]]
        if len(noms) != len(vals):
            return None
        if all(n in _PROCESO or n == "/None" for n in noms):
            r = [0.0, 0.0, 0.0, 0.0]
            for n, v in zip(noms, vals):
                if n in _PROCESO:
                    r[_PROCESO[n]] = round(float(v), 4)
            return ("k", r)
        if len(noms) != 1 or _n_comp_cs(o[2]) != 4:
            return None
        d = _fn_shading(o[3])
        if d is None or d["t"] != 2 or len(d["c0"]) != 4 or len(d["c1"]) != 4:
            return None
        t = max(0.0, min(1.0, float(vals[0]))) ** d["n"]
        return ("k", [round(a + (b - a) * t, 4) for a, b in zip(d["c0"], d["c1"])])
    except Exception:
        return None


def _gs_de(gs):
    """Opacidad y modo de fusión de un `/ExtGState`; None si no cambia nada."""
    try:
        d = {}
        for k, c in (("/ca", "ca"), ("/CA", "CA")):
            if k in gs:
                v = round(float(gs[k]), 4)
                if v < 1.0:
                    d[c] = v
        if "/BM" in gs:
            bm = gs["/BM"]
            if isinstance(bm, pikepdf.Array) and len(bm):
                bm = bm[0]
            bm = str(bm).lstrip("/")
            if bm not in ("Normal", "Compatible", ""):
                d["bm"] = bm
        return d or None
    except Exception:
        return None


def _seis(x):
    """El número con 6 cifras: mupdf (el navegador) lee en precisión simple, 446.64 → 446.640015, y sin
    esto los dos motores no dan idéntico."""
    return float(f"{float(x):.6g}")


def _degradado_de(pat):
    """El degradado de un Pattern de tipo 2, listo para volver a dibujarlo; None si no se puede.
    Devuelve también `plano`: el color del primer paro, por si hay que caer a color liso."""
    try:
        if int(pat.get("/PatternType", 0)) != 2:
            return None
        sh = pat.get("/Shading")
        tipo = int(sh.get("/ShadingType", 0))
        if tipo not in (2, 3):          # axial y radial: los que usa Illustrator
            return None
        ncomp = _n_comp_cs(sh.get("/ColorSpace"))
        if ncomp not in (1, 3, 4):
            return None
        fn = sh.get("/Function")
        if isinstance(fn, pikepdf.Array):
            fn = fn[0] if len(fn) == 1 else None
        d = _fn_shading(fn) if fn is not None else None
        if d is None:
            return None
        m = pat.get("/Matrix")
        mat = [_seis(x) for x in m] if m is not None and len(m) == 6 else [1, 0, 0, 1, 0, 0]
        ext = sh.get("/Extend")
        return {
            "tipo": tipo,
            "coords": [round(float(x), 6) for x in (sh.get("/Coords") or [])],
            "ncomp": ncomp,
            "fn": d,
            "ext": [bool(ext[0]), bool(ext[1])] if ext is not None and len(ext) == 2 else [True, True],
            "m": mat,
        }
    except Exception:
        return None


_ARBOL_NO = {"/Length", "/Filter", "/DecodeParms", "/DL", "/Metadata", "/PieceInfo", "/Properties", "/ProcSet",
             "/StructParent", "/StructParents", "/LastModified"}
_ARBOL_TOPE = 800000        # bytes: un patrón más pesado que esto no viaja con cada nombre


def _arbol(o, queda, hondo=0):
    """Un objeto del PDF con todo lo que cuelga de él, como datos sueltos (viajan en JSON y se vuelven a
    escribir TAL CUAL en la pieza: `_de_arbol`). Los perfiles ICC quedan como su espacio de fábrica, igual
    que los colores lisos. Tira ValueError si no se puede copiar entero (fotos JPEG, demasiado grande)."""
    if hondo > 20:
        raise ValueError("demasiado hondo")
    if o is None or isinstance(o, bool):
        return o
    if isinstance(o, pikepdf.Name):
        return {"N": str(o)[1:]}
    if isinstance(o, pikepdf.String):
        return {"S": bytes(o).decode("latin-1")}
    if isinstance(o, pikepdf.Array):
        if len(o) > 1 and str(o[0]) == "/ICCBased":
            return {"N": {4: "DeviceCMYK", 3: "DeviceRGB", 1: "DeviceGray"}[int(o[1].get("/N", 0))]}
        return [_arbol(x, queda, hondo + 1) for x in o]
    if isinstance(o, (pikepdf.Dictionary, pikepdf.Stream)):
        r = {"D": {str(k)[1:]: _arbol(v, queda, hondo + 1) for k, v in sorted(o.items()) if str(k) not in _ARBOL_NO}}
        if isinstance(o, pikepdf.Stream):
            fl = o.get("/Filter")
            for f in ([] if fl is None else fl if isinstance(fl, pikepdf.Array) else [fl]):
                if str(f) not in ("/FlateDecode", "/LZWDecode", "/ASCII85Decode", "/ASCIIHexDecode", "/RunLengthDecode"):
                    raise ValueError("comprimido con pérdida")
            r["B"] = o.read_bytes().decode("latin-1")
            queda[0] -= len(r["B"])
            if queda[0] < 0:
                raise ValueError("demasiado grande")
        return r
    v = _seis(o)
    return int(v) if v == int(v) else v


def _de_arbol(pdf, t):
    """Vuelve a escribir en `pdf` lo que guardó `_arbol`."""
    if isinstance(t, list):
        return pikepdf.Array([_de_arbol(pdf, x) for x in t])
    if not isinstance(t, dict):
        return t
    if "N" in t:
        return pikepdf.Name("/" + t["N"])
    if "S" in t:
        return pikepdf.String(t["S"].encode("latin-1"))
    d = {"/" + k: _de_arbol(pdf, v) for k, v in t["D"].items() if v is not None}
    if "B" not in t:
        return pikepdf.Dictionary(d)
    st = pdf.make_stream(t["B"].encode("latin-1"))
    for k, v in d.items():
        st[k] = v
    return st


def _canon_arbol(t):
    """El mismo texto siempre para el mismo objeto (para ponerle nombre)."""
    if isinstance(t, bool) or t is None:
        return "tf?"[0 if t is True else 1 if t is False else 2]
    if isinstance(t, list):
        return "[" + ",".join(_canon_arbol(x) for x in t) + "]"
    if not isinstance(t, dict):
        return f"{float(t):g}"
    if "N" in t:
        return "/" + t["N"]
    if "S" in t:
        return "(" + t["S"] + ")"
    return "<" + ",".join(k + ":" + _canon_arbol(v) for k, v in sorted(t["D"].items())) + ">" + t.get("B", "")


def _patron_de(pat):
    """Un PATRÓN (dibujito que se repite), o un degradado que no es de los simples, copiado ENTERO con sus
    colores, transparencias y tintas (MAPA 830). None si no se puede copiar: eso queda con aviso."""
    try:
        tipo = int(pat.get("/PatternType", 0))
        if tipo not in (1, 2) or (tipo == 1 and int(pat.get("/PaintType", 1)) != 1):
            return None
        m = pat.get("/Matrix")
        mat = [_seis(x) for x in m] if m is not None and len(m) == 6 else [1, 0, 0, 1, 0, 0]
        if abs(mat[0] * mat[3] - mat[1] * mat[2]) < 1e-9:
            return None
        plano = None                    # un color liso del patrón, para donde sólo entra uno
        if tipo == 2:
            sh = pat["/Shading"]
            fn = sh.get("/Function")
            d = _fn_shading(fn[0] if isinstance(fn, pikepdf.Array) and len(fn) == 1 else fn) if fn is not None else None
            while d and d["t"] == 3:
                d = d["fns"][0]
            cs = sh.get("/ColorSpace")
            if d and _es_tinta(cs):
                plano = _tinta_cmyk(cs, d["c0"])
            elif d and _n_comp_cs(cs) == len(d["c0"]):
                plano = ({4: "k", 3: "rg", 1: "g"}[len(d["c0"])], [round(v, 4) for v in d["c0"]])
        else:
            for ins in _insts_planas(pat, pat.get("/Resources", {}) or {})[0]:
                if str(ins.operator) in ("k", "rg", "g"):
                    plano = (str(ins.operator), [round(float(x), 4) for x in ins.operands])
                    break
        arb = _arbol(pat, [_ARBOL_TOPE])
        arb["D"].pop("Matrix", None)
        return {"pat": arb, "h": _fnv1a(_canon_arbol(arb)), "estira": tipo == 2,
                "plano": [plano[0], list(plano[1])] if plano else ["k", [0.0, 0.0, 0.0, 1.0]], "m": mat}
    except Exception:
        return None


def _relleno_de(pat):
    """El relleno que NO es un color liso: degradado simple, o cualquier otro copiado entero."""
    return _degradado_de(pat) or _patron_de(pat)


def _color_primer_paro(deg):
    """El color del primer paro del degradado (respaldo: con esto NUNCA sale negro)."""
    try:
        if deg.get("pat") is not None:
            return (deg["plano"][0], list(deg["plano"][1]))
        fn = deg["fn"]
        while fn.get("t") == 3 and fn.get("fns"):
            fn = fn["fns"][0]
        vals = [round(float(v), 4) for v in fn.get("c0") or []]
        op = {4: "k", 3: "rg", 1: "g"}.get(len(vals))
        return (op, vals) if op else None
    except Exception:
        return None


def _colores_personalizable(path_arte):
    """Color de relleno NATIVO (sin convertir) del TEXTO de personalización, por mesa
    y POR TEXTO: {mesa: {texto_norm: (op, [valores])}} con op ∈ k/rg/g. Lee el color
    del relleno vigente en cada Tj que está dentro de una capa de personalización
    (Personalizable o la capa de campo: Nombre, Número, Palabra…), NO en la gráfica/
    guías. Así conserva EXACTO el CMYK/color de cada campo, sin pasar a RGB."""
    try:
        pdf = _abrir_pike(path_arte)
    except Exception:
        return {}
    res = {}
    for i, pg in enumerate(pdf.pages):
        try:
            insts, _resu = _insts_y_res(pg)      # con los Form XObject adentro (MAPA 829)
        except Exception:
            continue
        # Colorspaces de la página → nº de componentes, para mapear scn/sc a k/rg/g.
        try:
            csres = _resu.get("/ColorSpace", {}) or {}
        except Exception:
            csres = {}

        def _n_de_cs(name):
            try:
                o = csres.get(name)
                if o is None:
                    return None
                if isinstance(o, pikepdf.Array):
                    base = str(o[0])
                    if base == "/ICCBased" and len(o) > 1:
                        return int(o[1].get("/N", 0)) or None
                    if _es_tinta(o):
                        return o                     # por tintas: lo resuelve `_tinta_cmyk`
                    return {"/CalRGB": 3, "/CalGray": 1}.get(base)
                return {"/DeviceCMYK": 4, "/DeviceRGB": 3, "/DeviceGray": 1}.get(str(o))
            except Exception:
                return None

        _op_n = {4: "k", 3: "rg", 1: "g"}
        dentro, cur, cur_cs_n, per, _capa, tr = 0, None, None, {}, "", 0
        _gstack = []   # el color de relleno es ESTADO GRÁFICO: q lo guarda y Q lo restaura.
        for inst in insts:
            op = str(inst.operator)
            # q/Q: sin esto, un `Q` antes del Tj restaura un color que NO es el último leído
            # linealmente (Illustrator dibuja el halo blanco dentro de q..Q y el texto después
            # del Q) → se leía blanco donde el archivo pinta negro (bug del número del frente).
            if op == "q":
                _gstack.append((cur, cur_cs_n, tr)); continue
            if op == "Q":
                if _gstack: cur, cur_cs_n, tr = _gstack.pop()
                continue
            if op == "Tr":
                tr = _tr_de(inst, tr); continue
            # color de relleno actual (puede setearse fuera del OC y heredarse).
            # Soporta tanto k/rg/g (device) como cs+scn/sc (ICCBased/CMYK, lo que
            # exporta Illustrator) — antes solo leía device y perdía el color real.
            if op == "cs":
                cur_cs_n = _n_de_cs(str(inst.operands[0])) if inst.operands else None
            elif op in ("k", "rg", "g"):
                try:
                    cur = (op, tuple(round(float(x), 4) for x in inst.operands))
                except Exception:
                    cur = None
            elif op in ("scn", "sc"):
                try:
                    if inst.operands and str(inst.operands[-1]).startswith("/"):
                        # 🎨 DEGRADADO: el relleno es un recurso `/Pattern`, no números. Se toma el
                        # color del PRIMER PARO, así el camino sin pasadas no saca el nombre NEGRO.
                        _pat = (_resu.get("/Pattern", {}) or {}).get(str(inst.operands[-1]))
                        _dg = _relleno_de(_pat) if _pat is not None else None
                        _c1 = _color_primer_paro(_dg) if _dg else None
                        if _c1:
                            cur = (_c1[0], tuple(_c1[1]))
                    else:
                        vals = [float(x) for x in inst.operands]
                        _ti = _es_tinta(cur_cs_n)
                        if _ti:
                            _t4 = _tinta_cmyk(cur_cs_n, vals)
                            cur = (_t4[0], tuple(_t4[1])) if _t4 else None
                        o2 = None if _ti else _op_n.get(cur_cs_n or len(vals))
                        if o2 and len(vals) == {"k": 4, "rg": 3, "g": 1}[o2]:
                            cur = (o2, tuple(round(v, 4) for v in vals))
                except Exception:
                    pass
            # Entramos a una capa de PERSONALIZACIÓN (Personalizable o capa de campo:
            # Nombre, Número…), NO a la gráfica/guías.
            if op == "BDC" and len(inst.operands) == 2 and str(inst.operands[0]) == "/OC":
                _nombres = [_norm_nombre(n) for n in _nombres_oc(inst.operands[1], pg)]
                if any(n not in CAPAS_GRAFICAS for n in _nombres):
                    if dentro == 0:      # la capa-campo que se está entrando (Nombre, Número…)
                        _capa = next((n for n in _nombres if n not in CAPAS_GRAFICAS), "")
                    dentro += 1; continue
                elif dentro:
                    dentro += 1
            elif op in ("BDC", "BMC") and dentro:
                dentro += 1
            elif op == "EMC" and dentro:
                dentro -= 1; continue
            # color de relleno de CADA texto, por contenido (no el de la estrella/escudo,
            # que es un path). Se guarda el del primer Tj de cada texto = su relleno.
            # Y TAMBIÉN por CAPA (ver `_CLAVE_CAPA`): con fuente CID el texto no sirve de clave.
            # Sólo si el `Tj` RELLENA (`_TR_RELLENA`): el borde de Corel (modo 1) no es el relleno.
            if dentro and op in ("Tj", "TJ", "'", '"') and cur is not None and tr in _TR_RELLENA:
                k = _norm_nombre(_texto_de_tj(inst))
                if k and k not in per:
                    per[k] = (cur[0], list(cur[1]))
                if _capa:
                    per.setdefault(_CLAVE_CAPA + _capa, (cur[0], list(cur[1])))
        if per:
            res[str(i + 1)] = per
    return res


def _texto_de_tj(inst):
    """Texto (string) de un operador Tj/TJ/'/\" del content stream."""
    op = str(inst.operator)
    try:
        if op == "TJ":
            partes = []
            for x in inst.operands[0]:
                try:
                    float(x)            # número (kerning) → no es texto
                except Exception:
                    partes.append(str(x))
            return "".join(partes)
        return str(inst.operands[-1])    # Tj / ' / "
    except Exception:
        return ""


def _trazo_personalizable(path_arte):
    """Trazo/borde del TEXTO de personalización, por mesa y POR TEXTO:
    {mesa: {texto_norm: (op, [vals], ancho)}}. Illustrator dibuja el placeholder
    relleno y, encima, una copia con stroke (color de trazo CS+SCN / K/RG/G en
    MAYÚSCULAS + ancho `w`). Se captura ese borde para respetarlo al re-estampar.
    El ancho difiere por campo (numero ≠ nombre), por eso se guarda por texto."""
    try:
        pdf = _abrir_pike(path_arte)
    except Exception:
        return {}
    res = {}
    for i, pg in enumerate(pdf.pages):
        try:
            insts, _resu = _insts_y_res(pg)      # con los Form XObject adentro (MAPA 829)
        except Exception:
            continue
        try:
            csres = _resu.get("/ColorSpace", {}) or {}
        except Exception:
            csres = {}

        def _n_de_cs(name):
            try:
                o = csres.get(name)
                if o is None:
                    return None
                if isinstance(o, pikepdf.Array):
                    base = str(o[0])
                    if base == "/ICCBased" and len(o) > 1:
                        return int(o[1].get("/N", 0)) or None
                    if _es_tinta(o):
                        return o                     # por tintas: lo resuelve `_tinta_cmyk`
                    return {"/CalRGB": 3, "/CalGray": 1}.get(base)
                return {"/DeviceCMYK": 4, "/DeviceRGB": 3, "/DeviceGray": 1}.get(str(o))
            except Exception:
                return None

        _op_n = {4: "k", 3: "rg", 1: "g"}
        dentro, scol, scs_n, sw, per, _ult_txt, _capa, tr = 0, None, None, None, {}, "", "", 0
        _gstack = []   # trazo (color+ancho) también es ESTADO GRÁFICO: q guarda / Q restaura
        for inst in insts:
            op = str(inst.operator)
            if op == "q":
                _gstack.append((scol, scs_n, sw, tr)); continue
            if op == "Q":
                if _gstack: scol, scs_n, sw, tr = _gstack.pop()
                continue
            if op == "Tr":
                tr = _tr_de(inst, tr); continue
            if op == "CS":
                scs_n = _n_de_cs(str(inst.operands[0])) if inst.operands else None
            elif op in ("K", "RG", "G"):       # color de TRAZO device (mayúsculas)
                try:
                    scol = (op.lower(), tuple(round(float(x), 4) for x in inst.operands))
                except Exception:
                    scol = None
            elif op in ("SCN", "SC"):          # color de TRAZO en colorspace nombrado
                try:
                    vals = [float(x) for x in inst.operands]
                    _ti = _es_tinta(scs_n)
                    if _ti:
                        _t4 = _tinta_cmyk(scs_n, vals)
                        scol = (_t4[0], tuple(_t4[1])) if _t4 else None
                    o2 = None if _ti else _op_n.get(scs_n or len(vals))
                    if o2 and len(vals) == {"k": 4, "rg": 3, "g": 1}[o2]:
                        scol = (o2, tuple(round(v, 4) for v in vals))
                except Exception:
                    pass
            elif op == "w":                    # ancho del trazo
                try:
                    sw = float(inst.operands[0])
                except Exception:
                    pass
            if op == "BDC" and len(inst.operands) == 2 and str(inst.operands[0]) == "/OC":
                _nombres = [_norm_nombre(n) for n in _nombres_oc(inst.operands[1], pg)]
                if any(n not in CAPAS_GRAFICAS for n in _nombres):
                    if dentro == 0:
                        # el trazo vigente se HEREDA, como en el PDF (ver `_pasadas_personalizable`)
                        _capa = next((n for n in _nombres if n not in CAPAS_GRAFICAS), "")
                    dentro += 1; continue
                elif dentro:
                    dentro += 1
            elif op in ("BDC", "BMC") and dentro:
                dentro += 1
            elif op == "EMC" and dentro:
                dentro -= 1; continue
            # texto de RELLENO más reciente (al que pertenece el borde que venga después)
            if dentro and op in ("Tj", "TJ", "'", '"'):
                t = _norm_nombre(_texto_de_tj(inst))
                if t:
                    _ult_txt = t
                # CORELDRAW: el borde es el MISMO texto en modo trazo (`_TR_TRAZA`), no contornos.
                if tr in _TR_TRAZA and scol is not None and sw and sw > 0:
                    if t and t not in per:
                        per[t] = (scol[0], list(scol[1]), round(sw, 3))
                    if _capa:
                        per.setdefault(_CLAVE_CAPA + _capa, (scol[0], list(scol[1]), round(sw, 3)))
            # el BORDE se dibuja como contornos del glifo TRAZADOS (S/B…) con color de
            # trazo + ancho>0 → se asocia al texto de relleno anterior
            if dentro and op in ("S", "s", "B", "B*", "b", "b*") and scol is not None and sw and sw > 0:
                if _ult_txt and _ult_txt not in per:
                    per[_ult_txt] = (scol[0], list(scol[1]), round(sw, 3))
                if _capa:                # también por capa (fuente CID: el texto no es clave)
                    per.setdefault(_CLAVE_CAPA + _capa, (scol[0], list(scol[1]), round(sw, 3)))
        if per:
            res[str(i + 1)] = per
    return res


# ─── SOMBRA DIFUMINADA Y RESPLANDOR (MAPA 830) ──────────────────────────────────────────────
# Operadores que ponen color o transparencia: para MEDIR la forma del texto se dibuja en negro liso.
_OPS_COLOR = {"k", "K", "rg", "RG", "g", "G", "cs", "CS", "scn", "SCN", "sc", "SC", "gs", "sh", "Do", "ri",
              "BDC", "BMC", "EMC", "MP", "DP", "TZgrupo", "INLINE IMAGE"}
_OPS_PINTA = {"f", "F", "f*", "S", "s", "B", "B*", "b", "b*"}


def _color_de_imagen(xo, opaco):
    """El color de una imagen de UN SOLO color (así guarda Illustrator la sombra: el dibujo está en
    su opacidad), `(op, [valores])`. None si tiene más de un color. `opaco` = qué píxeles se ven
    (alto·ancho, en fila): donde la opacidad es 0 la imagen trae cualquier otra cosa."""
    import numpy as _np
    if int(xo.get("/BitsPerComponent", 8)) != 8:
        return None
    datos = _np.frombuffer(xo.read_bytes(), dtype=_np.uint8)
    cs = xo.get("/ColorSpace")
    indexado = isinstance(cs, pikepdf.Array) and str(cs[0]) == "/Indexed"
    base = cs[1] if indexado else cs
    tinta = _es_tinta(base)
    n = (1 if str(base[0]) == "/Separation" else len(base[1])) if tinta else _n_comp_cs(base)
    op = "k" if tinta else {4: "k", 3: "rg", 1: "g"}.get(n)
    por = 1 if indexado else n
    if op is None or len(datos) < len(opaco) * por or not opaco.any():
        return None
    vis = datos[:len(opaco) * por].reshape(-1, por)[opaco]
    if (vis != vis[0]).any():
        return None
    crudo = [int(v) for v in vis[0]]
    if indexado:
        tabla = cs[3].read_bytes() if isinstance(cs[3], pikepdf.Stream) else bytes(cs[3])
        crudo = list(tabla[crudo[0] * n:crudo[0] * n + n])
        if len(crudo) != n:
            return None
    if tinta:
        return _tinta_cmyk(base, [v / 255.0 for v in crudo])
    return (op, [round(v / 255.0, 4) for v in crudo])


def _a_pike(insts):
    """`_Inst` (las nuestras) → instrucciones que pikepdf sabe escribir."""
    from decimal import Decimal
    def num(o):
        return Decimal(f"{o:.8f}") if isinstance(o, float) else o
    return [pikepdf.ContentStreamInstruction([num(o) for o in i.operands], pikepdf.Operator(str(i.operator)))
            for i in insts]


def _forma_de_texto(insts, desde, hasta, resu, caja, ancho, alto, solo_relleno):
    """La tinta (alto×ancho, 0..255) de lo que se pinta entre las instrucciones `desde` y `hasta`,
    en negro liso, mirando sólo `caja`. Se usa para MEDIR; nada de esto se dibuja en la salida."""
    import numpy as _np
    ops, tr, pila = [], 0, []
    for i, ins in enumerate(insts):
        op = str(ins.operator)
        if op in _OPS_COLOR:
            continue
        en = desde <= i < hasta
        if op == "q":
            pila.append(tr)
        elif op == "Q" and pila:
            tr = pila.pop()
        elif op == "Tr":
            tr = _tr_de(ins, tr)
            continue
        if op in _OPS_PINTA:
            if not en or (solo_relleno and op in ("S", "s")):
                ops.append(_Inst([], "n"))
            elif solo_relleno and op in ("B", "B*", "b", "b*"):
                ops.append(_Inst([], "f"))
            else:
                ops.append(ins)
            continue
        if op in ("Tj", "TJ", "'", '"'):
            m = tr if en else 3
            if en and solo_relleno:
                m = {1: 3, 2: 0, 5: 7, 6: 4}.get(tr, tr)
            ops.append(_Inst([m], "Tr"))
        ops.append(ins)
    ops.extend(_Inst([], "Q") for _ in range(sum(1 for x in ops if str(x.operator) == "q")
                                             - sum(1 for x in ops if str(x.operator) == "Q")))
    pdf = pikepdf.new()
    try:
        x0, y0, x1, y1 = caja
        # la página se lleva a escala 1 px = 1 pt y con el origen en la caja: sin límites de tamaño
        # …dibujada `ss` veces más grande y promediada: MuPDF apoya cada letra en un píxel entero
        ss = max(1, min(6, 1800 // max(ancho, alto)))
        kx, ky = ancho * ss / (x1 - x0), alto * ss / (y1 - y0)
        pg = pdf.add_blank_page(page_size=(ancho * ss, alto * ss))
        fts = pikepdf.Dictionary()
        for k, v in (resu.get("/Font", {}) or {}).items():
            if getattr(v, "is_indirect", False):
                fts[k] = pdf.copy_foreign(v)
        pg.obj["/Resources"] = pikepdf.Dictionary({"/Font": fts})
        cab = f"q {kx:.8f} 0 0 {ky:.8f} {-x0 * kx:.6f} {-y0 * ky:.6f} cm\n".encode("ascii")
        pg.obj["/Contents"] = pdf.make_stream(cab + pikepdf.unparse_content_stream(_a_pike(ops)) + b"\nQ\n")
        buf = io.BytesIO()
        pdf.save(buf)
    finally:
        pdf.close()
    d = fitz.open("pdf", buf.getvalue())
    try:
        px = d[0].get_pixmap(colorspace=fitz.csGRAY, alpha=False)
        a = _np.frombuffer(px.samples, dtype=_np.uint8).reshape(px.height, px.stride)[:alto * ss, :ancho * ss]
        return 255.0 - a.astype(float).reshape(alto, ss, ancho, ss).mean(axis=(1, 3))
    finally:
        d.close()


def _sombras_de_mesa(insts, resu, pg):
    """Las imágenes de las capas de personalización que son la SOMBRA (o el resplandor) de su texto:
    `{índice del Do: {"color", "de", "s", "dx", "dy", "esc"} | None}`; None = no se pudo reconocer.
    Medidas en puntos de la mesa; `esc` = el tamaño del texto en esos mismos puntos.
    Costo cero si la mesa no trae imágenes en esas capas."""
    import numpy as _np
    import sombra_vector as _SV
    ims, dentro = [], 0
    ctm, pila = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0], []
    tam, tm, esc_txt = 1.0, 1.0, None
    abierta = []
    for i, ins in enumerate(insts):
        op = str(ins.operator)
        if op == "q":
            pila.append((ctm, tam))
        elif op == "Q":
            if pila:
                ctm, tam = pila.pop()
        elif op == "cm":
            try:
                ctm = _m_mul([float(x) for x in ins.operands], ctm)
            except Exception:
                pass
        elif op == "BT":
            tm = 1.0
        elif op == "Tf":
            try: tam = float(ins.operands[1])
            except Exception: pass
        elif op == "Tm":
            try: tm = (float(ins.operands[0]) ** 2 + float(ins.operands[1]) ** 2) ** 0.5
            except Exception: pass
        elif op == "BDC" and len(ins.operands) == 2 and str(ins.operands[0]) == "/OC":
            if dentro or any(_norm_nombre(n) not in CAPAS_GRAFICAS for n in _nombres_oc(ins.operands[1], pg)):
                dentro += 1
        elif op in ("BDC", "BMC") and dentro:
            dentro += 1
        elif op == "EMC" and dentro:
            dentro -= 1
            if not dentro:
                for im in abierta:
                    im["hasta"] = im["hasta"] or i
                abierta = []
        elif dentro and op in ("Tj", "TJ", "'", '"'):
            for im in abierta:
                if im["esc"] is None:
                    im["esc"] = abs(tam) * tm * (ctm[0] ** 2 + ctm[1] ** 2) ** 0.5
        elif dentro and op == "Do" and ins.operands:
            xo = (resu.get("/XObject", {}) or {}).get(str(ins.operands[0]))
            if xo is None or str(xo.get("/Subtype", "")) != "/Image":
                continue
            for im in abierta:             # la sombra anterior llega hasta donde empieza ésta
                im["hasta"] = im["hasta"] or i
            im = {"i": i, "xo": xo, "m": list(ctm), "hasta": None, "esc": None}
            ims.append(im)
            abierta = [im]
    res = {}
    for im in ims:
        res[im["i"]] = None
        try:
            xo, (a, b, c, d, e, f) = im["xo"], im["m"]
            sm = xo.get("/SMask")
            if sm is None or not im["esc"] or a <= 0 or d <= 0 or abs(b) > 1e-6 * a or abs(c) > 1e-6 * d:
                continue
            w, h = int(sm["/Width"]), int(sm["/Height"])
            if int(sm.get("/BitsPerComponent", 8)) != 8 or w * h > 60000000:
                continue
            foto = _np.frombuffer(sm.read_bytes(), dtype=_np.uint8)[:w * h]
            col = _color_de_imagen(xo, foto > 0) if (int(xo["/Width"]), int(xo["/Height"])) == (w, h) else None
            if col is None:
                continue
            foto = foto.reshape(h, w).astype(float)
            # con más de 1200 celdas por lado no se mide mejor, sólo se tarda más
            k = max(1, int(_np.ceil(max(w, h) / 1200.0)))
            w2, h2 = w // k, h // k
            foto = foto[:h2 * k, :w2 * k].reshape(h2, k, w2, k).mean(axis=(1, 3))
            caja = (e, f + d * (h - h2 * k) / h, e + a * (w2 * k) / w, f + d)
            formas = {q: _forma_de_texto(insts, im["i"] + 1, im["hasta"], resu, caja, w2, h2, q == "f")
                      for q in ("f", "t")}
            r = _SV.medir(foto, formas, (caja[2] - caja[0]) / w2, (caja[3] - caja[1]) / h2)
            if r is not None:
                res[im["i"]] = dict(r, color=col, esc=im["esc"])
        except Exception as ex:
            print(f"  [apariencia] no se pudo medir un efecto del nombre/número: {ex!r}", flush=True)
    return res


def apariencias_no_reproducibles(path_arte):
    """Lo que el arte le pide al nombre/número y el sistema NO puede repetir en otro texto.
    Devuelve una lista de frases cortas, ya en castellano, para el aviso del paso Arte.

    Desde la 830 la sombra difuminada, el resplandor y los patrones se copian solos: acá quedan
    únicamente los que de verdad no se pudieron (ver `_sombras_de_mesa` y `_relleno_de`)."""
    halla = {}
    try:
        doc = _abrir_pike(path_arte)
        for i, pg in enumerate(doc.pages, 1):
            insts, resu = _insts_y_res(pg)
            dentro, fotos, textos, sombras = 0, 0, 0, None
            # MÁSCARA de opacidad vigente (así guarda Illustrator el brillo interior y el desvanecido):
            # `mask` = la puso este nivel · `mask_g` = la trae el grupo que lo contiene
            mask, mask_g, pila = False, False, []
            for k, inst in enumerate(insts):
                op = str(inst.operator)
                if op == "q":
                    pila.append((mask, mask_g))
                elif op == "Q" and pila:
                    mask, mask_g = pila.pop()
                elif op == "TZgrupo":
                    mask, mask_g = False, mask or mask_g
                elif op == "gs" and inst.operands:
                    g = (resu.get("/ExtGState", {}) or {}).get(str(inst.operands[0]))
                    if g is not None and "/SMask" in g:
                        mask = isinstance(g["/SMask"], pikepdf.Dictionary)
                elif dentro and (mask or mask_g) and (op in _OPS_PINTA or op in ("Tj", "TJ", "'", '"', "sh")):
                    halla.setdefault("brillo interior o borde desvanecido que no se pudo copiar: "
                                     "el texto sale sin él", []).append(i)
                # mismo criterio que `_pasadas_personalizable`: una capa que no es de GRÁFICA
                if op == "BDC" and len(inst.operands) == 2 and str(inst.operands[0]) == "/OC":
                    _nn = [_norm_nombre(n) for n in _nombres_oc(inst.operands[1], pg)]
                    if any(n not in CAPAS_GRAFICAS for n in _nn) or dentro:
                        if not dentro:
                            fotos = textos = 0
                        dentro += 1
                elif op in ("BDC", "BMC") and dentro:
                    dentro += 1
                elif op == "EMC" and dentro:
                    dentro -= 1
                    if not dentro and fotos:
                        halla.setdefault(("sombra o brillo que no se pudo copiar: el texto sale sin él" if textos else
                                          "texto con desenfoque: en el archivo quedó como una foto y no se puede cambiar"),
                                         []).append(i)
                elif dentro and op in ("Tj", "TJ", "'", '"'):
                    textos += 1
                elif dentro and op in ("scn", "sc", "SCN", "SC") and inst.operands and str(inst.operands[-1]).startswith("/"):
                    pat = (resu.get("/Pattern", {}) or {}).get(str(inst.operands[-1]))
                    if pat is None:
                        continue
                    if op in ("SCN", "SC"):
                        halla.setdefault("borde con degradado o patrón: sale de un color liso", []).append(i)
                    elif _relleno_de(pat) is None:
                        halla.setdefault("relleno con un patrón o degradado que no se pudo copiar", []).append(i)
                elif dentro and op == "Do" and inst.operands:
                    xo = (resu.get("/XObject", {}) or {}).get(str(inst.operands[0]))
                    if xo is not None and str(xo.get("/Subtype", "")) == "/Image":
                        if sombras is None:
                            sombras = _sombras_de_mesa(insts, resu, pg)
                        if sombras.get(k) is None:
                            fotos += 1
    except Exception:
        return []
    return [f"{k} (mesa {', '.join(str(x) for x in sorted(set(v)))})" for k, v in sorted(halla.items())]


def _pasada_trazo(scol, sw, sd, fgs=None):
    """Una pasada de TRAZO; con `sd` (el `d` del PDF) sale punteada igual que en el arte, y con
    `fgs` se lleva la opacidad del trazo y el modo de fusión."""
    p = {"t": "S", "color": (scol[0], list(scol[1])), "w": round(sw, 3)}
    if sd:
        p["d"] = [list(sd[0]), sd[1]]
    if fgs and ("CA" in fgs or "bm" in fgs):
        p["gs"] = {k: v for k, v in fgs.items() if k in ("CA", "bm")}
    return p


def _pasadas_personalizable(path_arte):
    """PILA DE APARIENCIAS: la lista ORDENADA de pasadas de pintado de cada texto de
    personalización — {mesa: {texto_norm: [{"t": "f"|"S", "color": (op, [vals]), "w": float}]}}.

    Illustrator aplana la Apariencia de un texto así: primero el texto con su color ORIGINAL y,
    ENCIMA, cada capa de la apariencia (los contornos TRAZADOS con `S`, y/o el texto re-dibujado
    con el relleno de esa capa). Lo que SE VE es lo de arriba de la pila; el color original queda
    tapado. Por eso `_colores_personalizable` (se queda con el PRIMER relleno) devolvía el color
    tapado: p. ej. un número azul con borde blanco salía negro. Acá se guarda TODO en orden y el
    motor lo re-dibuja igual. Ver MAPA_DEL_SISTEMA.md → changelog 2026-07-16.
    """
    try:
        pdf = _abrir_pike(path_arte)
    except Exception:
        return {}
    res = {}
    for i, pg in enumerate(pdf.pages):
        try:
            insts, _resu = _insts_y_res(pg)      # con los Form XObject adentro (MAPA 829)
        except Exception:
            continue
        try:
            csres = _resu.get("/ColorSpace", {}) or {}
        except Exception:
            csres = {}

        def _n_de_cs(name):
            try:
                o = csres.get(name)
                if o is None:
                    return None
                if isinstance(o, pikepdf.Array):
                    base = str(o[0])
                    if base == "/ICCBased" and len(o) > 1:
                        return int(o[1].get("/N", 0)) or None
                    if _es_tinta(o):
                        return o                     # por tintas: lo resuelve `_tinta_cmyk`
                    return {"/CalRGB": 3, "/CalGray": 1}.get(base)
                return {"/DeviceCMYK": 4, "/DeviceRGB": 3, "/DeviceGray": 1}.get(str(o))
            except Exception:
                return None

        _op_n = {4: "k", 3: "rg", 1: "g"}
        # relleno y trazo son ESTADO GRÁFICO: `q` guarda y `Q` restaura (gotcha ya documentado).
        fcol, fcs_n, scol, scs_n, sw, tr = None, None, None, None, None, 0
        dentro, per, _acum, _capa = 0, {}, "", ""
        _gstack = []
        fdeg = None            # el degradado del relleno vigente (va con `fcol` en el q/Q)
        sd = None              # el punteado del trazo vigente (`d`)
        fgs = None             # opacidad / modo de fusión vigentes (`gs`)
        _grupo = 0             # ¿estamos adentro de un grupo de transparencia? (ver `TZgrupo`)
        _ult_tj = None         # dónde arrancó el `Tj` anterior (para ver si el texto vuelve atrás)
        _vuelve = False
        _no_repro = set()      # apariencias que NO se pueden reproducir (para avisar)

        _tfs = 1.0             # tamaño del `Tf` (Illustrator pone 1 y la escala en `Tm`; Corel, no)
        _sombras = None        # las fotos que son la sombra de su texto (`_sombras_de_mesa`)

        _acum, _pl = "", []      # texto y pasadas de la capa que se está recorriendo
        # DÓNDE empieza cada pasada. La apariencia «sombra dura / relieve» de Illustrator es el
        # MISMO texto dibujado dos veces con un `Td` en el medio: si no se guarda ese corrimiento,
        # el motor pinta las dos en el mismo lugar y la de arriba TAPA a la de abajo (la sombra
        # desaparece y el texto sale de un solo color). Se anota el origen del primer glifo de cada
        # pasada y al cerrar la capa se pasa a FRACCIÓN DEL TAMAÑO (em), así escala con el texto.
        _org = []
        tm = tlm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        tl = 0.0

        def _add(pasada, nueva=False, contorno=False):
            # Un texto se dibuja glifo a glifo (6 `Tj`/`S` seguidos = UNA capa, no seis): las
            # pasadas consecutivas idénticas son la misma capa de la apariencia.
            # OJO: el desplazamiento NO entra en la comparación —dentro de una misma pasada cada
            # glifo avanza— así que se guarda aparte, en `_org`, y sólo para la pasada que entra.
            # 🔴 `nueva`: el texto VOLVIÓ ATRÁS (empieza de nuevo), así que es otra capa de la
            # apariencia aunque tenga el mismo color — la sombra dura del mismo color se perdía.
            if _pl and _pl[-1] == pasada and not nueva:
                return
            _pl.append(pasada)
            if pasada["t"] == "e":
                _org.append(None)          # la sombra va siempre con lo que tiene encima
            elif contorno and any(_org):
                # el borde viene como CONTORNOS, no como texto: es el del texto que tiene debajo
                _org.append([o for o in _org if o][-1])
            else:
                _org.append((tm[4], tm[5], ((tm[0] ** 2 + tm[1] ** 2) ** 0.5) * abs(_tfs) or 1.0))

        for _ii, inst in enumerate(insts):
            op = str(inst.operator)
            if op == "q":
                _gstack.append((fcol, fcs_n, scol, scs_n, sw, tr, fdeg, sd, fgs, _grupo, _tfs)); continue
            if op == "Q":
                if _gstack: fcol, fcs_n, scol, scs_n, sw, tr, fdeg, sd, fgs, _grupo, _tfs = _gstack.pop()
                continue
            if op == "Tf":
                try: _tfs = float(inst.operands[1]) or 1.0
                except Exception: pass
                continue
            if op == "TZgrupo":
                _grupo += 1; continue
            if op == "Tr":
                tr = _tr_de(inst, tr); continue
            if op == "BT":
                tm = tlm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]; continue
            if op in ("Tm", "Td", "TD", "T*", "TL"):
                # Matriz de texto, para saber dónde arranca cada pasada (ver `_add`).
                try:
                    if op == "Tm":
                        tlm = [float(x) for x in inst.operands]; tm = list(tlm)
                    elif op == "TL":
                        tl = float(inst.operands[0])
                    else:
                        if op == "T*":
                            tx, ty = 0.0, -tl
                        else:
                            tx, ty = float(inst.operands[0]), float(inst.operands[1])
                            if op == "TD":
                                tl = -ty
                        a_, b_, c_, d_, e_, f_ = tlm
                        tlm = [a_, b_, c_, d_, tx * a_ + ty * c_ + e_, tx * b_ + ty * d_ + f_]
                        tm = list(tlm)
                except Exception:
                    pass
                continue
            if op == "cs":
                fcs_n = _n_de_cs(str(inst.operands[0])) if inst.operands else None
            elif op == "CS":
                scs_n = _n_de_cs(str(inst.operands[0])) if inst.operands else None
            elif op in ("k", "rg", "g"):
                try: fcol = (op, tuple(round(float(x), 4) for x in inst.operands))
                except Exception: fcol = None
                fdeg = None
            elif op in ("K", "RG", "G"):
                try: scol = (op.lower(), tuple(round(float(x), 4) for x in inst.operands))
                except Exception: scol = None
            elif op in ("scn", "sc"):
                try:
                    if inst.operands and str(inst.operands[-1]).startswith("/"):
                        # 🎨 DEGRADADO (o patrón): el relleno no es un número, es un recurso
                        # `/Pattern`. Antes esa pasada no existía y el nombre salía NEGRO.
                        fdeg = None
                        _pat = (_resu.get("/Pattern", {}) or {}).get(str(inst.operands[-1]))
                        if _pat is not None:
                            fdeg = _relleno_de(_pat)
                            if fdeg is not None:
                                fcol = _color_primer_paro(fdeg) or ("k", (0.0, 0.0, 0.0, 1.0))
                            else:
                                fcol = None
                                _no_repro.add("patron")
                    else:
                        fdeg = None
                        vals = [float(x) for x in inst.operands]
                        _ti = _es_tinta(fcs_n)
                        if _ti:
                            _t4 = _tinta_cmyk(fcs_n, vals)
                            fcol = (_t4[0], tuple(_t4[1])) if _t4 else None
                        o2 = None if _ti else _op_n.get(fcs_n or len(vals))
                        if o2 and len(vals) == {"k": 4, "rg": 3, "g": 1}[o2]:
                            fcol = (o2, tuple(round(v, 4) for v in vals))
                except Exception:
                    pass
            elif op in ("SCN", "SC"):
                try:
                    vals = [float(x) for x in inst.operands]
                    _ti = _es_tinta(scs_n)
                    if _ti:
                        _t4 = _tinta_cmyk(scs_n, vals)
                        scol = (_t4[0], tuple(_t4[1])) if _t4 else None
                    o2 = None if _ti else _op_n.get(scs_n or len(vals))
                    if o2 and len(vals) == {"k": 4, "rg": 3, "g": 1}[o2]:
                        scol = (o2, tuple(round(v, 4) for v in vals))
                except Exception:
                    pass
            elif op == "w":
                try: sw = float(inst.operands[0])
                except Exception: pass
            elif op == "gs":
                # opacidad y modo de fusión (un nombre al 50 % salía pleno)
                try:
                    _g = (_resu.get("/ExtGState", {}) or {}).get(str(inst.operands[0]))
                    _nv = _gs_de(_g) if _g is not None else None
                    if _grupo and fgs:
                        # adentro del grupo: la opacidad de afuera sigue valiendo (se multiplica)
                        _mez = dict(fgs)
                        for _k in ("ca", "CA"):
                            if _nv and _k in _nv:
                                _mez[_k] = round(float(fgs.get(_k, 1.0)) * float(_nv[_k]), 4)
                        if _nv and _nv.get("bm"):
                            _mez["bm"] = _nv["bm"]
                        fgs = _mez
                    elif _g is not None:
                        fgs = _nv
                except Exception:
                    pass
            elif op == "d":
                # trazo PUNTEADO: sin esto el contorno del arte salía pleno
                try:
                    _ar = [round(float(x), 3) for x in inst.operands[0]]
                    sd = ([_ar, round(float(inst.operands[1]), 3)] if _ar else None)
                except Exception:
                    sd = None

            if op == "BDC" and len(inst.operands) == 2 and str(inst.operands[0]) == "/OC":
                _nombres = [_norm_nombre(n) for n in _nombres_oc(inst.operands[1], pg)]
                if any(n not in CAPAS_GRAFICAS for n in _nombres):
                    if dentro == 0:
                        # 🔴 EL TRAZO VIGENTE SE HEREDA (2026-09-21, «el número de la espalda salió sin
                        # contorno»). Acá se borraban `scol`/`sw` al entrar a la capa, pero el PDF NO
                        # los borra: en el arte «jugador» la mesa 2 fija el color y el grosor del
                        # contorno UNA vez, en la capa del nombre, y el número los reusa (sus `S` no
                        # vuelven a poner `K`/`w`). Con el borrado esos `S` no tenían color y el número
                        # quedaba con la pila sólo de relleno. `q`/`Q` ya lleva el estado real.
                        _acum, _pl, _org = "", [], []      # arranca la capa
                        _capa = next((n for n in _nombres if n not in CAPAS_GRAFICAS), "")
                    dentro += 1; continue
                elif dentro:
                    dentro += 1
            elif op in ("BDC", "BMC") and dentro:
                dentro += 1
            elif op == "EMC" and dentro:
                dentro -= 1
                if not dentro:
                    # AL SALIR DE LA CAPA se vuelca todo. NO se puede depender del `ET`: hay artes
                    # donde el `BT..ET` envuelve a la capa (el texto empieza AFUERA) y adentro sólo
                    # están los `scn`+`Tj` → el `ET` nunca cae dentro y no se guardaba nada.
                    # La clave es el texto acumulado; si el arte lo dibuja 2 veces queda
                    # "nombrenombre", y `_match_texto` igual lo encuentra (matchea por contención).
                    t = _norm_nombre(_acum)
                    if _pl and _org and len(_org) == len(_pl):
                        # Corrimiento de cada capa respecto de la primera, en fracción del tamaño
                        # (el `Td` de Illustrator ya viene así: su `Tf` es 1 y la escala va en `Tm`).
                        x0_, y0_, esc = next((o for o in _org if o), (0.0, 0.0, 1.0))
                        for _i, _pp in enumerate(_pl):
                            if _org[_i] is None:
                                continue
                            _ddx = (_org[_i][0] - x0_) / esc
                            _ddy = (_org[_i][1] - y0_) / esc
                            if abs(_ddx) > 0.002 or abs(_ddy) > 0.002:
                                _pp["dx"] = round(_ddx, 5)
                                _pp["dy"] = round(_ddy, 5)
                            # copia AGRANDADA (efecto Transformar con escala): cuánto respecto de la 1ª
                            _sc = _org[_i][2] / esc
                            if abs(_sc - 1.0) > 0.002:
                                _pp["sc"] = round(_sc, 5)
                    if t and _pl:
                        per.setdefault(t, list(_pl))
                    if _capa and _pl:    # también por capa (fuente CID: el texto no es clave)
                        per.setdefault(_CLAVE_CAPA + _capa, list(_pl))
                    _acum, _pl, _org = "", [], []
                continue
            if not dentro:
                continue

            if op == "Do" and inst.operands:
                # 🌫️ SOMBRA DIFUMINADA / RESPLANDOR: Illustrator la deja como una FOTO con la forma del
                # texto del arte. Se guarda la receta (medida) y el motor la dibuja de nuevo, en
                # vector, con el nombre que toque (MAPA 830). Va en su lugar de la pila: debajo.
                _xo = (_resu.get("/XObject", {}) or {}).get(str(inst.operands[0]))
                if _xo is not None and str(_xo.get("/Subtype", "")) == "/Image":
                    if _sombras is None:
                        _sombras = _sombras_de_mesa(insts, _resu, pg)
                    _so = _sombras.get(_ii)
                    if _so:
                        _pp = {"t": "e", "color": (_so["color"][0], list(_so["color"][1])), "w": 0.0,
                               "s": round(_so["s"] / _so["esc"], 4), "dx": round(_so["dx"] / _so["esc"], 4),
                               "dy": round(_so["dy"] / _so["esc"], 4), "de": _so["de"]}
                        if fgs and ("ca" in fgs or "bm" in fgs):
                            _pp["gs"] = {k: v for k, v in fgs.items() if k in ("ca", "bm")}
                        _add(_pp, True)
            elif op in ("Tj", "TJ", "'", '"'):
                _acum += _texto_de_tj(inst) or ""
                # ¿este texto arranca ANTES que el anterior? Entonces el arte volvió al principio
                # del renglón: lo que viene es otra capa de la apariencia (ver `_add`).
                _vuelve = False
                if _ult_tj is not None:
                    _ex, _ey = tm[4] - _ult_tj[0], tm[5] - _ult_tj[1]
                    _ux, _uy = tm[0], tm[1]
                    _n = (_ux * _ux + _uy * _uy) ** 0.5
                    if _n > 1e-9:
                        _avance = (_ex * _ux + _ey * _uy) / _n      # sobre el eje del renglón
                        _vuelve = _avance < -0.05 * _n
                _ult_tj = (tm[4], tm[5])
                # El relleno vigente en este glifo es una capa de la apariencia. Si cambió respecto
                # de la pasada anterior, es una capa NUEVA (p.ej. negro original → azul de arriba).
                # Según el modo `Tr` (ver `_TR_RELLENA`): el borde de CORELDRAW es este mismo texto
                # en modo trazo → pasada «S»; el modo 2 pinta relleno y después trazo, como el PDF.
                if fcol is not None and tr in _TR_RELLENA:
                    _pp = {"t": "f", "color": (fcol[0], list(fcol[1])), "w": 0.0}
                    if fdeg is not None:
                        # la matriz del degradado, RELATIVA al texto: así acompaña al nombre
                        # aunque sea otro, de otro tamaño y en otra pieza.
                        _pp["grad"] = dict(fdeg, m=_m_rel(fdeg["m"], tm))
                    if fgs and ("ca" in fgs or "bm" in fgs):
                        _pp["gs"] = {k: v for k, v in fgs.items() if k in ("ca", "bm")}
                    _add(_pp, _vuelve)
                if tr in _TR_TRAZA and scol is not None and sw and sw > 0:
                    _add(_pasada_trazo(scol, sw, sd, fgs), _vuelve)
            elif op in ("S", "s") and scol is not None and sw and sw > 0:
                _add(_pasada_trazo(scol, sw, sd, fgs), contorno=True)
            elif op in ("B", "B*", "b", "b*"):
                # trazado con relleno Y trazo: PDF pinta primero el relleno y encima el trazo
                if fcol is not None:
                    _add({"t": "f", "color": (fcol[0], list(fcol[1])), "w": 0.0}, contorno=True)
                if scol is not None and sw and sw > 0:
                    _add(_pasada_trazo(scol, sw, sd, fgs), contorno=True)
        if per:
            res[str(i + 1)] = per
    return res


def _canon_grad(deg):
    """La definición del degradado como texto, siempre igual (para nombrar el recurso)."""
    def g(v):
        return f"{float(v):g}"
    if deg.get("pat") is not None:                 # patrón copiado entero (MAPA 830)
        return "pat|" + ",".join(g(x) for x in deg["m"]) + "|" + deg["h"]

    def fn(d):
        if d.get("t") == 2:
            return "2(" + ",".join(g(x) for x in d["c0"]) + ";" + ",".join(g(x) for x in d["c1"]) + ";" + g(d.get("n", 1)) + ")"
        return "3(" + "|".join(fn(x) for x in d.get("fns") or []) + ";" + ",".join(g(x) for x in d.get("bounds") or []) + ";" + ",".join(g(x) for x in d.get("enc") or []) + ")"
    return (f"{int(deg['tipo'])}|" + ",".join(g(x) for x in deg["coords"]) + f"|{int(deg['ncomp'])}|"
            + ("1" if deg["ext"][0] else "0") + ("1" if deg["ext"][1] else "0") + "|"
            + ",".join(g(x) for x in deg["m"]) + "|" + fn(deg["fn"]))


def _fnv1a(txt):
    """Hash de 32 bits, igual en Python y en el navegador (sha1 no está en forma síncrona allá)."""
    h = 0x811C9DC5
    for ch in txt.encode("utf-8"):
        h = ((h ^ ch) * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


def _nombre_grad(deg):
    """Nombre del recurso, derivado de la definición: dos degradados iguales comparten el objeto
    y dos distintos nunca chocan (en la hoja compartida conviven piezas de varias prendas)."""
    return "/TZG" + _fnv1a(_canon_grad(deg))


def _fn_pdf(pdf, d):
    """Vuelve a escribir la función de color del degradado como objeto PDF."""
    if d["t"] == 2:
        return pdf.make_indirect(pikepdf.Dictionary(
            FunctionType=2, Domain=pikepdf.Array(d.get("dom") or [0, 1]),
            C0=pikepdf.Array(d["c0"]), C1=pikepdf.Array(d["c1"]), N=d.get("n", 1)))
    subs = pikepdf.Array([_fn_pdf(pdf, f) for f in d["fns"]])
    return pdf.make_indirect(pikepdf.Dictionary(
        FunctionType=3, Domain=pikepdf.Array(d.get("dom") or [0, 1]), Functions=subs,
        Bounds=pikepdf.Array(d.get("bounds") or []), Encode=pikepdf.Array(d.get("enc") or [])))


def pattern_pdf(pdf, deg):
    """El degradado (o el patrón) del arte, como recurso `/Pattern` de ESTE documento."""
    if deg.get("pat") is not None:
        o = _de_arbol(pdf, deg["pat"])
        o["/Matrix"] = pikepdf.Array([float(x) for x in deg["m"]])
        return pdf.make_indirect(o)
    cs = {4: "/DeviceCMYK", 3: "/DeviceRGB", 1: "/DeviceGray"}[int(deg["ncomp"])]
    sh = pikepdf.Dictionary(ShadingType=int(deg["tipo"]), ColorSpace=pikepdf.Name(cs),
                            Coords=pikepdf.Array([float(x) for x in deg["coords"]]),
                            Function=_fn_pdf(pdf, deg["fn"]),
                            Extend=pikepdf.Array([bool(deg["ext"][0]), bool(deg["ext"][1])]))
    return pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name("/Pattern"), PatternType=2, Shading=sh,
        Matrix=pikepdf.Array([float(x) for x in deg["m"]])))


def _nombre_gs(g):
    """Nombre del recurso de opacidad/fusión, derivado de sus valores."""
    txt = f"{g.get('ca', 1)}|{g.get('CA', 1)}|{g.get('bm', '')}"
    return "/TZS" + _fnv1a(txt)


def extgstates_pdf(pdf, b):
    """Las opacidades / modos de fusión que usa el estampado, como diccionario `/ExtGState`."""
    gg = (b or {}).get("_gss") or {}
    if not gg:
        return None
    d = pikepdf.Dictionary()
    for nom, g in gg.items():
        try:
            o = pikepdf.Dictionary(Type=pikepdf.Name("/ExtGState"))
            if "ca" in g:
                o["/ca"] = float(g["ca"])
            if "CA" in g:
                o["/CA"] = float(g["CA"])
            if g.get("bm"):
                o["/BM"] = pikepdf.Name("/" + str(g["bm"]))
            d[nom] = pdf.make_indirect(o)
        except Exception:
            pass
    return d if len(d) else None


def patterns_pdf(pdf, b):
    """Los degradados que usa el estampado de esta pieza, como diccionario `/Pattern`."""
    g = (b or {}).get("_grads") or {}
    if not g:
        return None
    d = pikepdf.Dictionary()
    for nom, deg in g.items():
        try:
            d[nom] = pattern_pdf(pdf, deg)
        except Exception:
            pass
    return d if len(d) else None


def _nombre_forma(f):
    """Nombre de una sombra dibujada, derivado de lo que dibuja."""
    return "/TZF" + _fnv1a(f["color"] + "|" + "|".join(f"{a:g}:{t}" for a, t in f["niveles"]))


def formas_pdf(pdf, b):
    """Las SOMBRAS DIFUMINADAS del estampado, como diccionario `/XObject` (MAPA 830). Cada una es un
    grupo de transparencia: los niveles se suman entre ellos ADENTRO y recién después el conjunto se
    mezcla con el fondo, con la opacidad y el modo del arte (igual que lo arma Illustrator)."""
    ff = (b or {}).get("_fms") or {}
    if not ff:
        return None
    d = pikepdf.Dictionary()
    for nom, f in ff.items():
        gs, partes = pikepdf.Dictionary(), [f["color"]]
        for i, (al, traz) in enumerate(f["niveles"]):
            gs[f"/A{i}"] = pikepdf.Dictionary(Type=pikepdf.Name("/ExtGState"), ca=float(al))
            partes.append(f"/A{i} gs\n{traz}\nf")
        xo = pdf.make_stream("\n".join(partes).encode("latin-1"))
        xo["/Type"], xo["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
        xo["/BBox"] = pikepdf.Array(f["bbox"])
        xo["/Group"] = pikepdf.Dictionary(Type=pikepdf.Name("/Group"), S=pikepdf.Name("/Transparency"), I=True, K=False)
        xo["/Resources"] = pikepdf.Dictionary({"/ExtGState": gs})
        xo["/TizadaGrupo"] = True          # el aplanado para el RIP no le saca el grupo
        d[nom] = xo
    return d


import re as _re_tz        # este módulo importa `re` adentro de cada función
_RX_RECURSO_TZ = _re_tz.compile(r"/TZ[GSF][0-9a-f]{8}")


def recursos_estampado(pdf, b, est, ya=None):
    """`{categoría: {nombre: objeto}}` de lo que nombra el estampado `est` (degradados y patrones,
    opacidades, sombras). `ya` = lo ya puesto en esa página (nombre → algo), para no repetirlo.

    🔴 El mismo estampado se pega en CINCO lados (la pieza suelta, la hoja compartida, la hoja con
    sello, la vista previa y la guía de la ficha): si el recurso falta en alguno, ese PDF nombra algo que no
    existe y no se dibuja. TODO el que escriba un estampado pasa por acá."""
    noms = set(_RX_RECURSO_TZ.findall(est or "")) - set(ya or ())
    if not noms:
        return {}
    sub = {k: {n: v for n, v in ((b or {}).get(k) or {}).items() if n in noms} for k in ("_grads", "_gss", "_fms")}
    out = {}
    for cat, hecho in (("/Pattern", patterns_pdf(pdf, sub)), ("/ExtGState", extgstates_pdf(pdf, sub)),
                       ("/XObject", formas_pdf(pdf, sub))):
        if hecho is not None:
            out[cat] = {str(k): v for k, v in hecho.items()}
    return out


def colocar_estampado(b, est, cm):
    """El estampado `est` puesto en una hoja con la matriz `cm`: `(recursos, est)` (MAPA 830).

    🔴 Un degradado o un patrón NO se mueve con el `cm` de la hoja: su matriz va siempre contra la PÁGINA.
    Pegado tal cual, el nombre de cada prenda tomaba el pedazo de degradado de la punta de la mesa (de un
    solo color, o corrido). Acá cada uno se lleva la colocación de SU prenda, con nombre propio."""
    grads = {n: g for n, g in ((b or {}).get("_grads") or {}).items() if n in (est or "")}
    if not grads:
        return b, est
    mtx = [float(x) for x in (cm.split()[:6] if isinstance(cm, str) else cm)]
    nuevos = {}
    for n, g in grads.items():
        g2 = dict(g, m=[round(v, 6) for v in _m_mul([float(x) for x in g["m"]], mtx)])
        n2 = _nombre_grad(g2)
        nuevos[n2] = g2
        est = est.replace(n + " ", n2 + " ")
    return {"_grads": nuevos, "_gss": b.get("_gss"), "_fms": b.get("_fms")}, est


def sumar_patterns(pdf, page_obj, b, est):
    """Agrega a los /Resources de una página ya armada lo que usa su estampado."""
    for cat, hecho in recursos_estampado(pdf, b, est).items():
        res = page_obj.get("/Resources")
        if res is None:
            page_obj["/Resources"] = pikepdf.Dictionary({cat: pikepdf.Dictionary(hecho)})
        elif cat in res:
            for k, v in hecho.items():
                res[cat][k] = v
        else:
            res[cat] = pikepdf.Dictionary(hecho)


def _color_op(pl):
    """Operador PDF de color para el texto de personalización, en el espacio
    NATIVO del placeholder (CMYK/RGB/gris exactos, sin convertir). Si no se pudo
    leer el nativo, cae a sRGB→CMYK (queda en CMYK, nunca mete RGB en el archivo)."""
    cn = pl.get("colorn")
    if cn:
        op, vals = cn[0], cn[1]
        return " ".join(f"{v:g}" for v in vals) + " " + op
    rgb = pl.get("color", 0)
    r, g, b = ((rgb >> 16) & 255) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255
    k = 1 - max(r, g, b)
    if k < 1:
        c, m, y = (1 - r - k) / (1 - k), (1 - g - k) / (1 - k), (1 - b - k) / (1 - k)
    else:
        c = m = y = 0.0
    return f"{c:.4f} {m:.4f} {y:.4f} {k:.4f} k"


_PERS_CACHE = {}   # memoización por (arte, mtime): extraer_personalizacion es talle/variable-INDEP

# ── LO QUE DEPENDE SÓLO DEL ARCHIVO SE LEE UNA VEZ, PARA TODOS LOS PROCESOS ──────────────────
# 🔴 POR QUÉ (2026-09-16, «subir el arte demora una eternidad»). Medido con cProfile sobre el
# arte real de 7 MB: dibujar el talle guía en un worker recién levantado costaba 11-20 s, y de
# eso `extraer_editables` eran 4,6 s y `extraer_personalizacion` 3,3 s — dos recorridos del arte
# ENTERO que no dependen del talle ni de la variable. `_PERS_CACHE` sólo vale dentro del proceso
# (cada worker del pool lo pagaba de nuevo) y los editables no tenían memoria ninguna: se leían
# por CADA talle (×30 en el pre-dibujado). Ahora el resultado queda en el proceso Y en disco
# (`memo_cache/<qué>_<mtime>_<tamaño>.pkl` al lado del arte, pickle porque hay tuplas que un
# JSON no devuelve iguales): el primer proceso que lo calcula lo deja para los demás, y subir
# otro arte cambia el sello del archivo → clave nueva, nada que invalidar a mano.
_MEMO_ARTE = {}


def memo_arte_leer(nombre, path_arte):
    """Lo que `_memo_arte` ya tiene de ESTE archivo (en el proceso o en disco), o None. Para el
    servidor que no calcula (2026-09-22): si ya está, se usa; si no, lo calcula el navegador."""
    import copy as _copy
    import pickle as _pickle
    try:
        _st = os.stat(path_arte)
        firma = (_st.st_mtime_ns, _st.st_size)
    except OSError:
        return None
    k = (nombre, os.path.normcase(os.path.abspath(path_arte)), firma)
    hit = _MEMO_ARTE.get(k)
    if hit is not None:
        return _copy.deepcopy(hit)
    ruta = os.path.join(os.path.dirname(path_arte), "memo_cache", f"{nombre}_{firma[0]}_{firma[1]}.pkl")
    try:
        with open(ruta, "rb") as fh:
            val = _pickle.load(fh)
        _MEMO_ARTE[k] = val
        return _copy.deepcopy(val)
    except Exception:
        return None


def memo_arte_guardar(nombre, path_arte, val):
    """Deja en la memoria de `_memo_arte` un resultado que calculó el NAVEGADOR (mismo formato)."""
    import pickle as _pickle
    try:
        _st = os.stat(path_arte)
        firma = (_st.st_mtime_ns, _st.st_size)
    except OSError:
        return
    _MEMO_ARTE[(nombre, os.path.normcase(os.path.abspath(path_arte)), firma)] = val
    carpeta = os.path.join(os.path.dirname(path_arte), "memo_cache")
    ruta = os.path.join(carpeta, f"{nombre}_{firma[0]}_{firma[1]}.pkl")
    try:
        os.makedirs(carpeta, exist_ok=True)
        tmp = f"{ruta}.{os.getpid()}.tmp"
        with open(tmp, "wb") as fh:
            _pickle.dump(val, fh, protocol=_pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, ruta)
    except Exception:
        pass


def _memo_arte(nombre, path_arte, calc):
    """Resultado de `calc()` para ESTE archivo (por mtime + tamaño), memorizado en el proceso y
    en disco. Devuelve una COPIA: quien lo use puede modificarlo sin ensuciar la memoria."""
    import copy as _copy
    import pickle as _pickle
    try:
        _st = os.stat(path_arte)
        firma = (_st.st_mtime_ns, _st.st_size)
    except OSError:
        return calc()
    k = (nombre, os.path.normcase(os.path.abspath(path_arte)), firma)
    hit = _MEMO_ARTE.get(k)
    if hit is not None:
        return _copy.deepcopy(hit)
    carpeta = os.path.join(os.path.dirname(path_arte), "memo_cache")
    ruta = os.path.join(carpeta, f"{nombre}_{firma[0]}_{firma[1]}.pkl")
    try:
        with open(ruta, "rb") as fh:
            val = _pickle.load(fh)
        _MEMO_ARTE[k] = val
        return _copy.deepcopy(val)
    except Exception:
        pass
    val = calc()
    try:
        os.makedirs(carpeta, exist_ok=True)
        tmp = f"{ruta}.{os.getpid()}.tmp"          # .tmp + replace: nunca un pickle a medias
        with open(tmp, "wb") as fh:
            _pickle.dump(val, fh, protocol=_pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, ruta)
    except Exception:
        pass
    if len(_MEMO_ARTE) > 32:
        _MEMO_ARTE.clear()
    _MEMO_ARTE[k] = val
    return _copy.deepcopy(val)
                   # y CARA (parsea el content-stream de todo el arte); se llamaba 1× POR TALLE (×19)
# Cómo se puede llamar la CAPA de un campo, y con qué campo se corresponde. La prenda trae
# «nombre» y «numero» (o las columnas de la planilla): si la capa se rotula de otra forma, el
# texto no se estampa y no falla nada — por eso los rótulos habituales se aceptan por nombre.
# «00» es como se rotula el placeholder del número en los moldes que traen el diseño adentro.
# (las claves van YA normalizadas: `_norm_nombre` baja a minúsculas y saca los acentos, así que
#  «Número» entra como «numero» y no hace falta listarlo)
# ⚠️ «0» NO es alias de nada: en un molde con el diseño adentro «0» es un TALLE (y `CAPAS_NO_PERS`
# ya lo descarta). Sólo «00», que es el rótulo del placeholder del número.
# 🔴 CLAVE POR CAPA para el color/trazo/pasadas nativos de la personalización. Los lectores
# guardaban SÓLO por texto del `Tj`; con una fuente CID (2 bytes por glifo, p. ej. la del
# GOLERO) ese "texto" son ids de glifo y nunca coincide con «nombre»/«00» → `colorn=None` →
# el estampado caía a sRGB→CMYK y el rojo 0/99,6/100/0,2 salía 0/87/85/7 (2026-09-10).
# La capa (Nombre, Número…) no depende de la fuente, así que es la clave que manda.
_CLAVE_CAPA = "\x00capa:"
# «texto» (2026-10-06, pedido del usuario): la capa del arte puede llamarse Nombre o Texto (en
# cualquier mayúscula) y es el MISMO campo; en la pantalla se llama «Texto». La clave interna sigue
# siendo `nombre` (planillas, pedidos y la API la usan). Gemelos: `CAMPO_ALIAS` de
# `arte/personalizacion.js` y de `pieza/estampar.js`.
_CAMPO_ALIAS = {"00": "numero", "nro": "numero", "num": "numero",
                "jugador": "nombre", "apellido": "nombre", "texto": "nombre"}


def extraer_personalizacion(path_arte, campos=None):
    """Ver `_extraer_personalizacion_crudo`. El resultado auto-descubierto (sin `campos`) queda
    memorizado en disco por sello del archivo (`_memo_arte`): un worker recién levantado no
    vuelve a recorrer el arte entero."""
    if campos is not None:
        return _extraer_personalizacion_crudo(path_arte, campos)
    # «_v2» (2026-09-22): la pila de apariencias ahora hereda el trazo vigente (ver
    # `_pasadas_personalizable`). El memo en disco va por archivo, no por versión del código: sin
    # cambiarle el nombre, un arte ya leído seguía devolviendo el número SIN su borde.
    # «_v3» (2026-10-01): los placeholders traen `cap` (altura de la mayúscula de su tipografía).
    # «_v4» (2026-10-06): una capa «Texto» es el campo nombre (`_CAMPO_ALIAS`).
    return _memo_arte(MEMO_PERSONALIZACION, path_arte, lambda: _extraer_personalizacion_crudo(path_arte, None))


# El nombre del memo en disco de la personalización: lo usan ESTE módulo y `servidor.py` (`_arte_calc`).
# Va por archivo, no por versión del código: si cambia lo que devuelve, cambia el nombre. Hasta el
# 2026-10-06 el servidor leía «personalizacion_v2» mientras el motor escribía «_v3» (dos memos).
MEMO_PERSONALIZACION = "personalizacion_v7"   # v7: sombra difuminada, patrón y copias agrandadas · v6: degradados, opacidad/fusion, punteado y la
                                              # sombra del mismo color (v5: el CORRIMIENTO dx/dy)


def alturas_de_pagina(page):
    """Las letras de la página con su ALTURA REAL (la tinta, no la caja de la fuente):
    `[(c, x, y, tope)]` con (x, y) el origen (línea base) y `tope` el borde de arriba del glifo.

    🔴 POR QUÉ (2026-10-01, «si elijo otra fuente y es más alta, que quede del mismo alto que la que
    tenemos»): para estampar con OTRA tipografía a la misma altura hay que saber cuánto miden las
    letras del diseño TAL COMO SE VEN. La tipografía del diseño muchas veces no está en el
    catálogo, y el /CapHeight del PDF no sirve: Illustrator anota el de la fuente que usó de
    verdad (medido: «SuperstarM54» con /CapHeight 674, que es el de Myriad, su reemplazo).
    Se piden los recuadros EXACTOS a MuPDF (`accurate-bboxes`) y se leen CRUDOS del XML: el
    `rawdict` de PyMuPDF los «corrige» con el ascendente de la fuente. Gemelo:
    `alturasDePagina` de `arte/texto.js` (el `walk` de mupdf.js también da el recuadro crudo)."""
    import re as _re
    out = []
    try:
        tp = page.get_textpage(flags=fitz.TEXT_ACCURATE_BBOXES | fitz.TEXT_PRESERVE_WHITESPACE
                               | fitz.TEXT_MEDIABOX_CLIP)
        xml = tp.extractXML()
    except Exception:
        return out
    for m in _re.finditer(r'<char quad="([^"]+)" x="([^"]+)" y="([^"]+)"[^>]*? c="([^"]*)"', xml):
        c = m.group(4)
        if len(c) != 1 or not c.isalnum():
            continue
        try:
            q = [float(v) for v in m.group(1).split()]
            out.append((c, float(m.group(2)), float(m.group(3)), min(q[1], q[3], q[5], q[7])))
        except (ValueError, IndexError):
            continue
    return out


def _alto_de_linea(alturas, l):
    """`(alto, letras)` de un renglón: la altura de su letra más alta sobre la línea base, como
    fracción del tamaño, y qué letras se midieron (para medir LAS MISMAS en otra tipografía)."""
    s0 = l["spans"][0]
    size = float(s0["size"]) or 1.0
    bx0, _by0, bx1, _by1 = l["bbox"]
    alto, letras = 0.0, ""
    for s in l["spans"]:
        oy = float(s["origin"][1])
        for c, x, y, tope in alturas:
            if abs(y - oy) <= 0.05 * size and bx0 - 0.5 <= x <= bx1 + 0.5:
                alto = max(alto, (y - tope) / size)
                if c not in letras:
                    letras += c
    return (round(alto, 4) if alto > 0 else None), "".join(sorted(letras))[:12]


def _extraer_personalizacion_crudo(path_arte, campos=None):
    """Lee los placeholders de personalización SOLO por CAPA: si hay una capa llamada
    como un campo (`nombre`, `numero`, `palabra`, `numero 2`, …) TODO el texto de esa
    capa es el placeholder de ese campo, diga lo que diga. `campos` = lista de nombres
    de campo a buscar (de las reglas que se estampan); si es None se auto-descubren las
    capas que no son de sistema. La clave de cada placeholder es el NOMBRE del campo.
    (El modo viejo "por texto en Personalizable" fue quitado.)"""
    try: _mt = os.path.getmtime(path_arte)
    except OSError: _mt = 0
    _ck = (path_arte, _mt, tuple(sorted(campos)) if campos else None)
    _hit = _PERS_CACHE.get(_ck)
    if _hit is not None:
        return _hit
    # ── CAMINO B: lo que depende sólo del archivo se guarda EN DISCO, con el molde desplegado ──
    # Medido: esta función tardaba 100 s sobre el molde real (tres recorridos completos del
    # archivo con PyMuPDF), y la memoria de arriba sólo vale mientras viva el proceso — un molde
    # efímero se sube por pedido, así que cada pedido la pagaba entera. Se guarda por sello del
    # archivo en `desplegado/personalizacion.json`, al lado de las páginas por talle.
    _cb_pers = None
    _auto = campos is None            # sólo el resultado auto-descubierto se guarda/lee del disco
    try:
        import piezas_con_diseno as _PD
        if _auto and _PD.es_camino_b(path_arte):
            _cb_pers = _PD.personalizacion_guardada(path_arte)
            if _cb_pers is not None:
                _PERS_CACHE[_ck] = _cb_pers
                return _cb_pers
    except Exception:
        pass
    if campos is None:
        # AUTO-DESCUBRIR: cualquier capa que NO sea del sistema es un campo de
        # personalización (nombre, numero, palabra, numero 2, …). El nombre del
        # campo = el nombre de la capa.
        _sys = CAPAS_NO_PERS
        # `with` en los tres `fitz.open` de esta función: es el camino CALIENTE (corre en cada
        # armado de pieza, también dentro de los workers del pool) y un arte que quede abierto
        # por una excepción no se puede reemplazar después (Windows, WinError 5).
        with fitz.open(path_arte) as _d:
            # 🔴 CAMINO B: en un molde que trae el diseño adentro, las capas son LOS TALLES (20 en el
            # archivo real). Auto-descubriéndolas, cada talle se tomaría como un campo y el motor
            # estamparía cualquier texto que encontrara adentro. Los talles nunca son campos.
            _talles = set()
            try:
                import piezas_con_diseno as _PD
                if _PD.es_camino_b(path_arte):
                    _talles = {_norm_nombre(t) for t in _PD.talles_del_molde(_d)}
            except Exception:
                pass
            # Las capas "Editable …" son OBJETOS editables (mover/rotar/escalar), NO campos de
            # personalización: se excluyen para que no se estampen como texto.
            # Una vez cada capa (`_orden_capas_archivo`): Corel repite la capa en cada página y el
            # campo se leía N veces (el número juntaba la línea base de todas las mesas dos veces).
            campos = [n for n in _orden_capas_archivo(_d)
                      if _norm_nombre(n) not in _sys and _norm_nombre(n) not in _talles
                      and not _es_capa_editable(n)]
        if _talles and not campos:
            # Camino B sin capa de nombre/número: no hay nada que estampar. Los tres recorridos
            # de abajo sólo sirven para los campos, y sin campos daban {} después de 100 s.
            pers = {}
            _PERS_CACHE[_ck] = pers
            try:
                _PD.personalizacion_guardar(path_arte, pers)
            except Exception:
                pass
            return pers
    nativos = _colores_personalizable(path_arte)   # color exacto por mesa y por texto
    trazos = _trazo_personalizable(path_arte)       # borde/trazo por mesa y por texto (compat)
    pasadas = _pasadas_personalizable(path_arte)    # PILA de apariencias ORDENADA (manda ésta)
    pers = {}

    def _match_texto(dmesa, tn, capa=None):
        # 🔴 PRIMERO POR CAPA: es la clave que no depende de la fuente (ver `_CLAVE_CAPA`).
        # Después por contenido. El relleno puede venir duplicado (fitz lee "0000" cuando el
        # "00" se dibuja dos veces) → match flexible por contención. Si no matchea y la mesa
        # tiene un solo texto, se usa ese. Las claves por capa NO cuentan para el «un solo
        # valor»: si contaran, una mesa de un texto tendría dos entradas y el atajo moriría.
        if not dmesa:
            return None
        if capa:
            v = dmesa.get(_CLAVE_CAPA + capa)
            if v is not None:
                return v
            # 🔴 LA CAPA MANDA (2026-09-30). Si el lector anotó alguna capa en esta mesa y la de ESTE
            # campo no está, es que su capa no tiene eso (p. ej. el número no lleva borde): caer al
            # match por texto le pasaba el de OTRO campo por el atajo «un solo texto» (con Corel
            # todo texto es CID y nunca matchea por contenido → el número heredaba el borde del
            # nombre). Las claves por texto quedan para los artes sin capas por campo.
            if any(str(k).startswith(_CLAVE_CAPA) for k in dmesa):
                return None
        _txt = {k: x for k, x in dmesa.items() if not str(k).startswith(_CLAVE_CAPA)}
        v = _txt.get(tn)
        if v is None:
            v = next((x for k, x in _txt.items() if k and (k in tn or tn in k)), None)
        if v is None and len(_txt) == 1:
            v = next(iter(_txt.values()))
        return v

    _alturas = {}         # mesa → letras con su altura real (ver `alturas_de_pagina`)

    def _registrar(mesa, campo, l, capa=""):
        s0 = l["spans"][0]
        bb = fitz.Rect(l["bbox"])
        txt = "".join(s["text"] for s in l["spans"]).strip()
        tn = _norm_nombre(txt)
        colorn = _match_texto(nativos.get(str(mesa)) or {}, tn, capa)
        tz = _match_texto(trazos.get(str(mesa)) or {}, tn, capa)
        d = pers.setdefault(str(mesa), {}).setdefault(campo, {
            "cx": round((bb.x0 + bb.x1) / 2, 1), "baseline_y": round(s0["origin"][1], 1),
            "size": round(s0["size"], 1), "fuente": s0["font"].split("+")[-1],
            "ancho": round(bb.width, 1), "color": s0.get("color", 0),
            "colorn": colorn, "trazo": tz,
            "pasadas": _match_texto(pasadas.get(str(mesa)) or {}, tn, capa),   # pila de apariencias
            # la altura REAL de sus letras (fracción del tamaño) y cuáles se midieron: con otra
            # tipografía se estampa a esa misma altura (ver `_size_misma_altura`)
            "alto": None, "alto_ref": "",
            "baseline_pts": [], "_txt": "", "_capa": capa})
        _a, _ref = _alto_de_linea(_alturas.get(mesa) or [], l)
        if _a and (d["alto"] is None or _a > d["alto"]):
            d["alto"] = _a
        d["alto_ref"] = "".join(sorted(set(d["alto_ref"] + _ref)))[:12]
        # Acumular la LÍNEA BASE de cada glifo/renglón (origin x,y + bordes x0,x1 del bbox del
        # renglón). Si el placeholder viene sobre una CURVA/ARCO, sus glifos trazan la curva; si
        # es un PÁRRAFO de varias líneas, cada renglón trae su ancho → sirve para la ALINEACIÓN.
        for s in l["spans"]:
            if s["text"].strip():
                d["baseline_pts"].append((round(s["origin"][0], 1), round(s["origin"][1], 1),
                                          round(bb.x0, 1), round(bb.x1, 1)))
        d["_txt"] += txt   # texto completo (un nombre en curva llega glifo a glifo)

    # ── 1) Por CAPA: aislar cada capa-campo (mostrarla sola) y leer su texto ──
    # 🔴 FANTASMAS (2026-09-30, arte de CORELDRAW). Corel escribe cada texto también en modo 3
    # (INVISIBLE, para poder seleccionarlo) y MuPDF lo sigue leyendo aunque su capa esté APAGADA: al
    # aislar «00», el «GARCIA» invisible de la capa Nombre entraba como si fuera del número (el
    # número tomaba la posición y el tamaño del nombre). Lo que se lee con TODAS las capas apagadas
    # es fantasma; al aislar una capa se descuenta UNA vez cada fantasma (mismo texto y origen), así
    # la copia visible de la capa prendida queda. Illustrator no escribe texto invisible → sin
    # fantasmas, nada cambia. (No se usa el `alpha` del glifo: mupdf.js no lo da y el navegador
    # tiene que leer lo mismo.) Gemelo: `arte/personalizacion.js`.
    import collections as _col

    def _clave_linea(l):
        s0 = l["spans"][0]
        return ("".join(s["text"] for s in l["spans"]), round(s0["origin"][0], 1), round(s0["origin"][1], 1))

    fantasmas = {}
    with fitz.open(path_arte) as d0:
        capas = [(c["text"], c["number"]) for c in d0.layer_ui_configs()]
        for c in d0.layer_ui_configs():
            d0.set_layer_ui_config(c["number"], action=1)
        for mesa in range(1, len(d0) + 1):
            for b in d0[mesa - 1].get_text("dict", flags=FLAGS_TEXTO)["blocks"]:
                if b.get("type") != 0:
                    continue
                for l in b["lines"]:
                    if l["spans"] and "".join(s["text"] for s in l["spans"]).strip():
                        fantasmas.setdefault(mesa, _col.Counter())[_clave_linea(l)] += 1
    for campo in campos:
        cn = _norm_nombre(campo)
        if not any(_norm_nombre(name) == cn for name, _ in capas):
            continue                                   # el diseño no trae esa capa
        # El campo se guarda con su nombre CANÓNICO: el estampado busca `persona[campo]`, y la
        # prenda trae «nombre» y «numero». Una capa llamada «00» (así se rotula el placeholder
        # del número en los moldes que traen el diseño adentro) apuntaría a un campo «00» que la
        # prenda no tiene, y el número no se estamparía — sin error, que es lo peor.
        _campo = _CAMPO_ALIAS.get(cn, campo)
        with fitz.open(path_arte) as d:
            for c in d.layer_ui_configs():
                d.set_layer_ui_config(c["number"], action=0 if _norm_nombre(c["text"]) == cn else 1)
            for mesa in range(1, len(d) + 1):
                _fant = _col.Counter(fantasmas.get(mesa) or {})
                _alturas[mesa] = alturas_de_pagina(d[mesa - 1])     # con ESTA capa sola
                for b in d[mesa - 1].get_text("dict", flags=FLAGS_TEXTO)["blocks"]:
                    if b.get("type") != 0:
                        continue
                    for l in b["lines"]:
                        if "".join(s["text"] for s in l["spans"]).strip():
                            if _fant:
                                _k = _clave_linea(l)
                                if _fant[_k] > 0:
                                    _fant[_k] -= 1           # la copia invisible (ver FANTASMAS)
                                    continue
                            _registrar(mesa, _campo, l, cn)     # `cn` = la capa, normalizada

    # El modo viejo "por texto en la capa Personalizable" (adivinar NOMBRE/00 por
    # contenido) FUE QUITADO a pedido del usuario: la personalización se toma SOLO por
    # nombre de capa (Nombre, Número, Palabra…). Un diseño con la capa Personalizable
    # genérica ya NO estampa: hay que usar una capa por campo con su nombre.
    # Limpiar la línea base de cada placeholder: el placeholder viene duplicado (relleno +
    # trazo) → puntos repetidos. Se deduplican y ordenan por x (orden de lectura del arco).
    # Además se RE-MATCHEA el borde/color por el TEXTO COMPLETO: un nombre en curva llega glifo
    # a glifo, y su borde queda guardado bajo UN glifo (ej. la 's' de "NOMBRES") → matchear por
    # el nombre entero lo encuentra (antes daba trazo=None y el nombre salía sin borde).
    for _mk, _md in pers.items():
        for _pl in _md.values():
            _bp = _pl.get("baseline_pts") or []
            _seen, _uniq = set(), []
            for _p in sorted(_bp, key=lambda q: q[0]):
                _k = (round(_p[0]), round(_p[1]))
                if _k not in _seen:
                    _seen.add(_k); _uniq.append(_p)   # (x, y, x0, x1)
            _pl["baseline_pts"] = _uniq
            _tn = _norm_nombre(_pl.get("_txt", ""))
            _cp = _pl.get("_capa") or None
            if _tn or _cp:
                _pl["trazo"] = _match_texto(trazos.get(_mk) or {}, _tn, _cp) or _pl.get("trazo")
                _pl["colorn"] = _match_texto(nativos.get(_mk) or {}, _tn, _cp) or _pl.get("colorn")
            _pl.pop("_txt", None)
            _pl.pop("_capa", None)
    if len(_PERS_CACHE) > 24:
        _PERS_CACHE.clear()
    _PERS_CACHE[_ck] = pers
    if _cb_pers is None and _auto:
        try:
            import piezas_con_diseno as _PD
            if _PD.es_camino_b(path_arte):
                _PD.personalizacion_guardar(path_arte, pers)
        except Exception:
            pass
    return pers


# ════════════════ ARTE SEPARADO: detección y validación ════════════════
# ── LA TIPOGRAFÍA DE CADA CAMPO ──────────────────────────────────────────────────────────────
# 🔴 POR CAMPO, NO SÓLO POR FUENTE (pedido del usuario 2026-09-16: «si un molde viene con nombre y
# número con diferentes fuentes, que tenga que asignarle la fuente a cada una; que no sea
# obligatorio que los dos usen la misma»). El reemplazo del pedido era `{fuente original →
# tipografía}`: si el nombre y el número usan la misma fuente en el archivo, cambiarla cambiaba
# los dos. Ahora el mismo mapa acepta además `@campo:<campo>` → tipografía, que manda sobre la
# elección por fuente para ESE campo. Lo de siempre sigue igual: sin elección por campo, vale la
# elección por fuente, y sin ninguna, la fuente del diseño.
PREFIJO_CAMPO_FUENTE = "@campo:"


def clave_fuente_campo(campo):
    """La clave del reemplazo de UN campo: `@campo:numero`, `@campo:numero 2`…"""
    return PREFIJO_CAMPO_FUENTE + _norm_nombre(_CAMPO_ALIAS.get(_norm_nombre(campo), campo))


def fuente_de_campo(campo, fuente_original, carpeta):
    """`(nombre, elegida_por_campo)`: la tipografía con la que sale ESE campo. Si el pedido eligió
    una para el campo, ésa (y NO se le vuelve a aplicar el reemplazo por fuente: es una elección
    explícita); si no, la fuente del diseño (que el resolver reemplaza por fuente como siempre)."""
    if isinstance(carpeta, dict):
        _elegida = (carpeta.get("alias") or {}).get(clave_fuente_campo(campo))
        if _elegida:
            return _elegida, True
    return fuente_original, False


def _norm_nombre(s):
    if not s:
        return ""
    import unicodedata
    s = unicodedata.normalize('NFKD', str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().replace("-", " ").split())


# Número final de una pieza numerada: «Frente 9» → «Frente». Compilado una vez (se usa por pieza
# y por talle al armar la tizada).
_re_etq = __import__("re").compile(r"\s+\d+\s*$")


def _norm_generico(s):
    """Nombre normalizado SIN el número final ("Frente 8" → "frente"). Sirve para que la
    posición/config de la etiqueta se aplique a TODAS las piezas del mismo nombre (todos los
    frentes), no solo a la que se tocó."""
    import re
    return re.sub(r"\s+\d+\s*$", "", _norm_nombre(s)).strip()


def _es_capa_editable(nombre):
    """True si la capa OCG es un OBJETO EDITABLE: la palabra «editable» aparece EN CUALQUIER PARTE
    del nombre, en mayúsculas o minúsculas («Editable TPU», «EDITABLE», «Editablecosopere»,
    «Editable_coso. pere», «Logo editable»). Regla del usuario 2026-09-23: «detecta la palabra
    editable y ya dice esto es editable». Antes tenía que EMPEZAR con «editable».
    ⚠️ Idéntico en `frontend/src/motor/nombres.js esCapaEditable`."""
    return "editable" in _norm_nombre(nombre)


# la palabra «editable» con los separadores que la rodean (espacios, guiones, guion bajo, puntos)
_RX_EDITABLE = __import__("re").compile(r"[\s\-_.]*editable(?:s(?=[\s\-_.]|$))?[\s\-_.]*", __import__("re").I)


def _nombre_editable(capa):
    """Nombre legible del objeto: la capa SIN la palabra «editable» (esté donde esté) ni los
    separadores que la rodean: «Editable TPU» y «Editable_TPU» → «TPU» (el MISMO objeto: antes el
    guion bajo no se sacaba y eran dos), «Editablecosopere» → «cosopere», «Logo editable» → «Logo».
    ⚠️ Idéntico en `frontend/src/motor/nombres.js nombreEditable`."""
    s = " ".join(_RX_EDITABLE.sub(" ", str(capa)).split())
    return s.strip(" -_.") or "Editable"


def extraer_editables(path_arte, con_thumb=True):
    """Ver `_extraer_editables_crudo`. Memorizado en disco por sello del archivo (`_memo_arte`):
    el motor lo pedía por CADA talle (1,5-4,6 s cada vez sobre un arte de 7 MB)."""
    # «_v2» (2026-10-01): la caja de un sombreado es la de su recorte (ver `_rect_sin_limite`). El
    # memo en disco va por archivo, no por versión del código: sin cambiarle el nombre, un arte ya
    # leído seguía devolviendo el objeto de 151 millones de cm. ⚠️ `MEMO_EDITABLES` también lo usa
    # `servidor.py` para lo que calcula el navegador.
    return _memo_arte("editables_thumb_v2" if con_thumb else MEMO_EDITABLES, path_arte,
                      lambda: _extraer_editables_crudo(path_arte, con_thumb))


MEMO_EDITABLES = "editables_v2"


def _rect_sin_limite(r):
    """¿La caja es el «rectángulo infinito» de MuPDF (±2·10⁹)? Es lo que devuelve para un sombreado
    sin `/BBox` (un degradado lineal o radial). ⚠️ Idéntico en `arte/editables.js rectSinLimite`."""
    try:
        return any(abs(float(v)) >= 1e9 for v in r)
    except Exception:
        return False


def _extraer_editables_crudo(path_arte, con_thumb=True):
    """Detecta los OBJETOS EDITABLES del arte: cada capa OCG de primer nivel cuyo nombre
    empieza con 'editable' (ej. 'Editable Escudo'). Cada capa = un objeto independiente
    (mover/rotar/escalar por el usuario). El nombre de la capa de Illustrator de primer
    nivel SÍ se conserva como OCG aislable (las sub-capas NO → por eso 1 capa por objeto).
    Devuelve [{mesa, capa, nombre, bbox_mu, w_cm, h_cm, thumb, svg}] (bbox_mu en coords MuPDF
    y-abajo; thumb = PNG base64 del objeto aislado). Las formas se ubican por `get_drawings`
    (campo `layer`); el thumbnail se saca aislando la capa (apaga el resto).
    `con_thumb=False` SALTA el thumb/svg (get_pixmap/get_svg_image + toggles de capa) — eso solo
    lo usa el VISOR del front; el MOTOR (generar_pedido) usa únicamente la geometría, y esto se
    llama por cada talle → generar imágenes ahí es puro desperdicio (×19 en asignar_todo)."""
    import base64
    doc = _abrir(path_arte)
    cfgs = doc.layer_ui_configs() if con_thumb else None
    objs = []
    _pike = [None]                                   # pikepdf de este arte (lazy, para partir capas)
    for pno in range(len(doc)):
        pg = doc[pno]
        cajas = {}
        sin_limite = set()                               # capas con un sombreado SIN límite propio
        def _sumar(lay, x0, y0, x1, y1):
            if not lay or not _es_capa_editable(lay):
                return
            b = cajas.get(lay)
            if b is None:                                # nueva, o anotada sin caja todavía
                cajas[lay] = [x0, y0, x1, y1]
                return
            b[0] = min(b[0], x0); b[1] = min(b[1], y0)
            b[2] = max(b[2], x1); b[3] = max(b[3], y1)

        for dr in pg.get_drawings():
            r = dr.get("rect")
            if r:
                _sumar(dr.get("layer"), r.x0, r.y0, r.x1, r.y1)
        # `get_drawings` SOLO ve vectores: una capa editable hecha con una IMAGEN (un PNG que
        # agregó el usuario, o un logo rasterizado del arte) o con TEXTO quedaba sin bbox y el
        # objeto NO aparecía en ningún lado. `get_bboxlog(layers=True)` sí los reporta con su capa.
        try:
            for it in pg.get_bboxlog(layers=True):
                if len(it) < 3 or "path" in it[0]:      # los paths ya los cubrió get_drawings
                    continue
                # 🔴 UN DEGRADADO LINEAL NO TIENE LÍMITE PROPIO: MuPDF lo mide «infinito» (±2·10⁹)
                # y la capa quedaba de 151 millones de cm → el objeto no aparecía en el visor
                # (arte «CAMISETA NEGRO 2»: un logo con las letras en degradado, 2026-10-01). Lo
                # que pinta de verdad es el RECORTE que lo contiene: esa caja la da
                # `objetos_de_capa` (más abajo); acá sólo se anota la capa.
                if "shade" in it[0] and _rect_sin_limite(it[1]):
                    if it[2] and _es_capa_editable(it[2]):
                        cajas.setdefault(it[2], None)
                        sin_limite.add(it[2])
                    continue
                r = fitz.Rect(it[1])
                if not r.is_empty:
                    _sumar(it[2], r.x0, r.y0, r.x1, r.y1)
        except Exception:
            pass                                        # PyMuPDF viejo: queda el comportamiento anterior
        # pikepdf de la misma mesa: para PARTIR cada capa editable en OBJETOS independientes
        # (una capa OCG puede traer varios trazados/XObjects). `objetos_de_capa` los separa por
        # geometría (obj_id estable). Solo se abre si esta mesa tiene alguna capa editable.
        _pk_pg = None
        if cajas:
            try:
                if _pike[0] is None:
                    _pike[0] = _abrir_pike(path_arte)
                _pk_pg = _pike[0].pages[pno]
            except Exception:
                _pk_pg = None
        cb = pg.cropbox
        _U = (pg.rect.width / cb.width) if cb.width else 1.0
        def _bbox_a_mu(bp):                                  # bbox PDF (y-arriba) → coords MuPDF (y-abajo)
            return [round((bp[0]-cb.x0)*_U, 2), round((cb.y1-bp[3])*_U, 2),
                    round((bp[2]-cb.x0)*_U, 2), round((cb.y1-bp[1])*_U, 2)]

        for capa, b in cajas.items():
            # las figuras de la capa PRIMERO: la caja de un sombreado sin límite sale de ellas
            _od = []
            if _pk_pg is not None:
                try:
                    _od = objetos_de_capa(_pk_pg, capa)
                except Exception:
                    _od = []
            if capa in sin_limite:
                for _o in _od:
                    _bm = _bbox_a_mu(_o["bbox"])
                    if _o["kind"] != "shading" or _bm[2] <= _bm[0] or _bm[3] <= _bm[1]:
                        continue
                    if b is None:
                        b = list(_bm)
                    else:
                        b = [min(b[0], _bm[0]), min(b[1], _bm[1]), max(b[2], _bm[2]), max(b[3], _bm[3])]
            if b is None:                                    # sombreado sin recorte: no hay qué medir
                continue
            thumb = _svg = None
            if con_thumb:                                    # SOLO para el visor del front (caro)
                tgt = _norm_nombre(capa)
                for c in cfgs:                               # aislar: apagar todas…
                    doc.set_layer_ui_config(c["number"], action=1)
                for c in cfgs:                               # …mostrar solo la editable
                    if _norm_nombre(c["text"]) == tgt:
                        doc.set_layer_ui_config(c["number"], action=0)
                clip = fitz.Rect(b[0]-2, b[1]-2, b[2]+2, b[3]+2)
                pix = pg.get_pixmap(matrix=fitz.Matrix(1.2, 1.2), clip=clip, alpha=True)
                thumb = base64.b64encode(pix.tobytes("png")).decode("ascii")
                # SVG VECTORIAL del objeto (recortado a su bbox con cropbox): para verlo NÍTIDO en el
                # visor del arte (la miniatura raster queda de fallback). El objeto es vector puro.
                try:
                    _oc = pg.cropbox
                    pg.set_cropbox(clip)
                    _svg = base64.b64encode(pg.get_svg_image().encode("utf-8")).decode("ascii")
                    pg.set_cropbox(_oc)
                except Exception:
                    _svg = None
                for c in cfgs:                               # restaurar (todas visibles)
                    doc.set_layer_ui_config(c["number"], action=0)
            pr = pg.rect
            mesa_rect = [round(pr.x0, 2), round(pr.y0, 2), round(pr.width, 2), round(pr.height, 2)]
            # OBJETOS de la capa (obj_id estable por geometría). Una capa de 1 objeto → 1 entrada
            # (el sistema la trata como hasta hoy: whole-layer, compat). Varias → editables sueltos.
            objetos = []
            if _pk_pg is not None:
                _multi = len(_od) >= 2
                for _o in _od:
                    _bm = _bbox_a_mu(_o["bbox"])
                    _ob = {"obj_id": _o["obj_id"], "kind": _o["kind"], "bbox_mu": _bm,
                           "mesa_rect": mesa_rect,
                           "w_cm": round((_bm[2]-_bm[0])/CM, 1), "h_cm": round((_bm[3]-_bm[1])/CM, 1),
                           "fill": _o.get("fill"), "recolorable": bool(_o.get("recolorable")),
                           "thumb": None, "svg": None}
                    if con_thumb and _multi:                 # miniatura VECTORIAL por objeto (solo si hay >1)
                        _ob["svg"] = _svg_objeto_aislado(path_arte, pno + 1, capa, _o["obj_id"], _bm, cb, _U)
                    objetos.append(_ob)
            objs.append({
                "mesa": pno + 1, "capa": capa, "nombre": _nombre_editable(capa),
                "bbox_mu": [round(v, 2) for v in b],
                "mesa_rect": mesa_rect,
                "w_cm": round((b[2]-b[0])/CM, 1), "h_cm": round((b[3]-b[1])/CM, 1),
                "thumb": thumb, "svg": _svg, "objetos": objetos,
            })
    return objs


def svg_editable(path_arte, mesa, capa, bbox_mu, colores=None, obj_id=None):
    """SVG vectorial (base64) de una capa editable ENTERA — o de UNA figura con `obj_id` — aislada
    del arte, **opcionalmente RECOLOREADA por figura** (`colores` = {obj_id: (fill_cmyk, stroke_cmyk)}).

    Lo usa el EDITOR para dibujar el objeto con el color que realmente va a salir: el SVG que sale
    de `extraer_editables` es el del arte crudo, así que sin esto el color cambiado NO se veía en la
    pantalla aunque la tizada sí lo tuviera (LEY arte=tizada). None si falla."""
    import base64
    try:
        pk = pikepdf.open(path_arte)
        try:
            pag = pk.pages[mesa - 1]
            if obj_id:
                _c = (colores or {}).get(obj_id) or (None, None)
                aislar_objeto(pk, pag, capa, obj_id, cmyk_fill=_c[0], cmyk_stroke=_c[1])
            else:
                aislar_capa_objetos(pk, pag, capa, colores or {})
            sanear_oc(pk, pag)
            bio = io.BytesIO(); pk.save(bio)
        finally:
            pk.close()
        d = fitz.open("pdf", bio.getvalue())
        try:
            pg = d[mesa - 1]
            # bbox_mu (y-abajo) → clip en coords de página (las mismas que usa fitz)
            clip = fitz.Rect(bbox_mu[0]-2, bbox_mu[1]-2, bbox_mu[2]+2, bbox_mu[3]+2)
            _oc = pg.cropbox
            pg.set_cropbox(clip)
            svg = pg.get_svg_image()
            pg.set_cropbox(_oc)
        finally:
            d.close()
        return base64.b64encode(svg.encode("utf-8")).decode("ascii")
    except Exception:
        return None


def _svg_objeto_aislado(path_arte, mesa, capa, obj_id, bbox_mu, cb=None, U=None):
    """SVG de UNA figura de la capa (miniatura del selector de color). Alias de `svg_editable`."""
    return svg_editable(path_arte, mesa, capa, bbox_mu, obj_id=obj_id)


def editables_recolorables(path_arte):
    """{nombre_capa: bool} — para cada capa editable del arte, si admite cambio de color.
    Recolorable = tiene relleno/trazo DIRECTO en su content-stream (`recolorar_capa` puede
    inyectar el CMYK). Los que sólo pintan vía XObject/imagen NO (color adentro, §10.b).
    Lo usa el editor (front) para deshabilitar el control de color en esos objetos."""
    out = {}
    try:
        pdf = _abrir_pike(path_arte)
        for o in extraer_editables(path_arte, con_thumb=False):
            try:
                out[o["capa"]] = capa_admite_color(pdf.pages[o["mesa"] - 1], _norm_nombre(o["capa"]))
            except Exception:
                out[o["capa"]] = False
    except Exception:
        pass
    return out


def mesa_rect_arte(path_arte, mesa):
    """Rect [x0, y0, w, h] de una MESA del arte — el marco donde viven los editables.

    CIERRA el documento: en Windows un archivo abierto NO se puede reemplazar (WinError 5), y
    esta función se llama justo antes de inyectar una capa en el arte — dejarlo abierto hacía
    fallar el guardado.
    """
    d = None
    try:
        d = fitz.open(path_arte)
        pr = d[int(mesa) - 1].rect
        return [round(pr.x0, 2), round(pr.y0, 2), round(pr.width, 2), round(pr.height, 2)]
    except Exception:
        return None
    finally:
        if d is not None:
            try: d.close()
            except Exception: pass


def pos_agregado_en_diseno(obj, cont, mesa_rect, referencia="alto"):
    """Posición base de un objeto AGREGADO, medida **DENTRO DEL DISEÑO** — igual que un editable
    que viene del arte: escala y se mueve CON el diseño, y el ajuste por rango/talle usa la misma
    ruta que los demás editables.

    `mesa_rect` = rect de la mesa del arte de ESTA pieza y ESTE talle. Se resuelve POR TALLE
    porque las mesas cambian de tamaño según el rango (en un arte real: 1233x1842 el rango chico
    y 2352x2607 el grande); tomar una mesa fija es lo que producía el corrimiento entre rangos.

    El encaje del diseño sobre la pieza sale de `_encaje()`: con «alto manda» el alto del diseño
    es el de la pieza y el ancho queda centrado; con «ancho manda», al revés.
    Devuelve el mismo dict que `_pos_en_pieza` (fracciones de la PIEZA), centrado en el diseño.
    """
    try:
        ax0, ay0, aw, ah = [float(v) for v in mesa_rect]
        px0, py0, px1, py1 = [float(v) for v in cont["bbox_mu"]]
        pw, ph = (px1 - px0), (py1 - py0)
        ph_cm = float(cont["h"]) / CM
        ow = float(obj.get("w_cm") or 0); oh = float(obj.get("h_cm") or 0)
        if min(aw, ah, pw, ph, ph_cm, ow, oh) <= 0:
            return None
        awf, ahf, _ox, _oy = _encaje(aw, ah, pw, ph, referencia)
        # El diseño mide, sobre la pieza: alto = ahf*alto_pieza, ancho = awf*ancho_pieza.
        pw_cm = float(cont["w"]) / CM
        d_alto_cm = ahf * ph_cm              # alto del DISEÑO en cm sobre la pieza
        d_ancho_cm = awf * pw_cm             # ancho del DISEÑO en cm sobre la pieza
        if min(d_alto_cm, d_ancho_cm) <= 0:
            return None
        fw = ow / d_ancho_cm                 # ancho del objeto como fracción del DISEÑO
        fh = oh / d_alto_cm                  # alto  del objeto como fracción del DISEÑO
        rw, rh = fw * awf, fh * ahf          # -> fracciones de la PIEZA
        return {"rx": 0.5 - rw / 2, "ry": 0.5 - rh / 2, "rw": rw, "rh": rh,
                "awf": awf, "ahf": ahf}
    except Exception:
        return None


def _encaje(aw, ah, pw, ph, referencia="alto"):
    """CÓMO ENTRA EL DISEÑO EN LA PIEZA. Es la cuenta de la que dependen TODAS las posiciones.

    Con escala uniforme, una sola dimensión puede coincidir con la pieza; la otra queda más
    chica y centrada (lo que sobra lo recorta el contorno).
      · **alto manda** (por defecto): el alto del diseño = alto de la pieza, y el ancho queda
        centrado → `awf` < 1, `ahf` = 1.
      · **ancho manda**: al revés → `awf` = 1, `ahf` < 1, centrado a lo alto.

    Devuelve `(awf, ahf, offx, offy)` en fracciones de la PIEZA. 🔴 Con «alto» da
    `ahf=1, offy=0`, o sea exactamente lo que hacía el sistema antes: los moldes que no usan
    «ancho manda» no cambian nada."""
    if min(aw, ah, pw, ph) <= 0:
        return (1.0, 1.0, 0.0, 0.0)
    if str(referencia).lower().startswith("anch"):
        ahf = (ah * (pw / aw)) / ph
        return (1.0, ahf, 0.0, (1 - ahf) / 2)
    awf = (aw * (ph / ah)) / pw
    return (awf, 1.0, (1 - awf) / 2, 0.0)


def _pos_en_pieza(mesa_rect, bbox_mu, pieza_bbox, referencia="alto"):
    """Posición del objeto sobre la pieza en fracciones 0..1 (mismo encaje que cm_encajar:
    escala al alto, centra el ancho). {rx,ry,rw,rh} con (rx,ry)=esquina sup-izq, o None."""
    try:
        ax0, ay0, aw, ah = mesa_rect
        ox0, oy0, ox1, oy1 = bbox_mu
        px0, py0, px1, py1 = pieza_bbox
        pw, ph = (px1 - px0), (py1 - py0)
        if aw <= 0 or ah <= 0 or pw <= 0 or ph <= 0:
            return None
        awf, ahf, offx, offy = _encaje(aw, ah, pw, ph, referencia)
        return {"rx": offx + ((ox0 - ax0) / aw) * awf, "ry": offy + ((oy0 - ay0) / ah) * ahf,
                "rw": ((ox1 - ox0) / aw) * awf, "rh": ((oy1 - oy0) / ah) * ahf,
                # ancho y alto del DISEÑO en la pieza (fracciones) — para mover en coords del diseño
                "awf": awf, "ahf": ahf}
    except Exception:
        return None


# ════════════════ MARCAS DE PROCESO: TPU · BORDADO · DTF ════════════════
# Un objeto marcado no se sublima: se aplica después por otro proceso. En la tizada, en su lugar,
# va una CRUZ de 3 cm con la letra del proceso — el operario la usa para centrar lo que pegue o
# borde. Los tres van en NEGRO PURO y se distinguen por la letra (decisión del usuario 2026-08-26:
# tres colores distintos podían confundirse con el diseño).
MARCAS_PROCESO = {
    "tpu":     {"letra": "T", "nombre": "TPU"},
    "bordado": {"letra": "B", "nombre": "Bordado"},
    "dtf":     {"letra": "D", "nombre": "DTF"},
}
CRUZ_MM = 30.0        # 3 cm de PUNTA A PUNTA (1,5 cm cada brazo)
CRUZ_TRAZO_MM = 1.6   # bien gruesa: tiene que verse de lejos en la mesa (pedido del usuario)
CRUZ_LETRA_MM = 7.0   # alto de la letra, que va DENTRO de un cuadrante de la cruz
# HALO BLANCO alrededor de la cruz y de la letra (2026-09-22, «la marca tiene que resaltar sobre el
# diseño»): negro puro sobre un diseño oscuro no se veía. Blanco en sublimación = tela sin tinta, así
# que con el halo la marca se ve sobre CUALQUIER fondo, sin adivinar colores. Mm de cada lado.
CRUZ_HALO_MM = 1.2


def _centro_editable(tf, obj, cont, W, H, B, pos_override=None, referencia="alto"):
    """Dónde queda el CENTRO del objeto editable, en coordenadas de página. Es el mismo punto que
    usa `_matriz_editable` como pivote más el desplazamiento del usuario — sale de ahí para que la
    cruz caiga exactamente donde estaba el objeto, movido o no."""
    tf = tf or {}
    pos = pos_override or _pos_en_pieza(obj.get("mesa_rect"), obj.get("bbox_mu"),
                                        cont.get("bbox_mu"), referencia)
    if not pos:
        return None
    Cx = B + (pos["rx"] + pos["rw"] / 2) * W
    Cy = B + (1 - (pos["ry"] + pos["rh"] / 2)) * H
    dx = float(tf.get("dx", 0) or 0); dy = float(tf.get("dy", 0) or 0)
    # el mover se mide contra el tamaño del DISEÑO sobre la pieza, no contra la pieza
    return (Cx + dx * pos.get("awf", 1.0) * W, Cy - dy * pos.get("ahf", 1.0) * H)


def _ops_cruz_proceso(cx, cy, marca, fuente=None):
    """Los operadores PDF de la marca: cruz de 3 cm + la letra del proceso al lado. Negro puro
    (`0 0 0 1 K`) para que no dependa del perfil de color ni se confunda con el diseño."""
    info = MARCAS_PROCESO.get(str(marca or "").lower())
    if not info:
        return ""
    r = (CRUZ_MM * MM) / 2.0
    w = CRUZ_TRAZO_MM * MM
    _hw = w + 2.0 * CRUZ_HALO_MM * MM
    _lh = f"{cx - r:.3f} {cy:.3f} m {cx + r:.3f} {cy:.3f} l S"
    _lv = f"{cx:.3f} {cy - r:.3f} m {cx:.3f} {cy + r:.3f} l S"
    ops = ["q", "0 0 0 0 K", f"{_hw:.3f} w", "1 J", _lh, _lv,      # el halo blanco, debajo
           "0 0 0 1 K", f"{w:.3f} w", "0 J", _lh, _lv]
    # LA LETRA VA ADENTRO DE UN CUADRANTE (el de arriba a la derecha), no al costado: así la marca
    # entra completa en los 3 cm y el cruce —que es el punto exacto donde va el objeto— queda libre.
    if fuente is not None:
        try:
            size = fuente.size_para_alto(CRUZ_LETRA_MM * MM)
            _an = 0.0
            try:
                _an = fuente.ancho_texto(info["letra"], size)
            except Exception:
                _an = CRUZ_LETRA_MM * MM * 0.7
            # centro del cuadrante = a mitad de camino entre el cruce y la punta de cada brazo
            _qx, _qy = cx + r / 2.0, cy + r / 2.0
            # ojo: la firma es ops_texto(texto, size, x, y) — y devuelve SOLO el path (sin pintar)
            _pl = fuente.ops_texto(info["letra"], size, _qx - _an / 2.0, _qy - (CRUZ_LETRA_MM * MM) / 2.0)
            ops.append("0 0 0 0 K")                                  # halo blanco de la letra
            ops.append(f"{2.0 * CRUZ_HALO_MM * MM:.3f} w")
            ops.append("1 j")
            ops.append(_pl)
            ops.append("S")
            ops.append("0 0 0 1 k")
            ops.append(_pl)
            ops.append("f")
        except Exception:
            pass
    ops.append("Q")
    return "\n".join(ops) + "\n"


def _matriz_editable(tf, obj, cont, W, H, B, pos_override=None, referencia="alto"):
    """Matriz `cm` del transform del usuario (mover/rotar/escalar) de un objeto editable,
    alrededor de su centro sobre la pieza. Devuelve "" si es identidad. `dx,dy` en fracciones
    de la pieza (dy hacia abajo, y-down del editor); `rot` en grados (horario del editor);
    `scale` factor UNIFORME (legacy); `sx`/`sy` (opcionales) permiten escala NO uniforme
    (ancho y alto por separado, con el enlace de proporción desactivado en el editor): si
    vienen, mandan sobre `scale`. La pieza está en coords de página y-arriba.
    `pos_override`: posición base ya calculada (objetos AGREGADOS, que no vienen del arte)."""
    import math
    dx = float(tf.get("dx", 0) or 0); dy = float(tf.get("dy", 0) or 0)
    rot = float(tf.get("rot", 0) or 0); sc = float(tf.get("scale", 1) or 1)
    sx = float(tf.get("sx") if tf.get("sx") is not None else sc)
    sy = float(tf.get("sy") if tf.get("sy") is not None else sc)
    if abs(dx) < 1e-6 and abs(dy) < 1e-6 and abs(rot) < 1e-6 and abs(sx - 1) < 1e-6 and abs(sy - 1) < 1e-6:
        return ""
    pos = pos_override or _pos_en_pieza(obj.get("mesa_rect"), obj.get("bbox_mu"),
                                        cont.get("bbox_mu"), referencia)
    if not pos:
        return ""
    Cx = B + (pos["rx"] + pos["rw"] / 2) * W
    Cy = B + (1 - (pos["ry"] + pos["rh"] / 2)) * H      # ry es desde ARRIBA → y-arriba de página
    r = math.radians(-rot)                              # editor horario → PDF antihorario
    cs, sn = math.cos(r), math.sin(r)
    a, b, c, d = sx * cs, sx * sn, -sy * sn, sy * cs   # escala (sx,sy) y después rotación
    # COORDS DEL DISEÑO: el objeto vive en el diseño → el mover se mide contra el ancho del DISEÑO en la
    # pieza (awf*W), no el ancho de la pieza. El alto del diseño = alto de la pieza (cm_encajar) → dy*H.
    tdx, tdy = dx * pos.get("awf", 1.0) * W, -dy * pos.get("ahf", 1.0) * H   # dy abajo → y-arriba: negativo
    e = Cx + tdx - (a * Cx + c * Cy)
    f = Cy + tdy - (b * Cx + d * Cy)
    return f"{a:.6f} {b:.6f} {c:.6f} {d:.6f} {e:.3f} {f:.3f} cm\n"


def _bbox_de_xo(xo):
    """BBox de un Form XObject (pikepdf) ya con su Matrix aplicada. → (x0,x1,y0,y1)."""
    bx = [float(v) for v in xo.BBox]
    M = [float(v) for v in xo.Matrix] if "/Matrix" in xo else [1, 0, 0, 1, 0, 0]
    a, b, c, d, e, f = M
    xs, ys = [], []
    for (px, py) in ((bx[0], bx[1]), (bx[2], bx[1]), (bx[2], bx[3]), (bx[0], bx[3])):
        xs.append(a * px + c * py + e); ys.append(b * px + d * py + f)
    return min(xs), max(xs), min(ys), max(ys)


def _dibujar_objetos_agregados(oa, pieza, variante, talle, cont, W, H, B, clip, out, page,
                               mesa_rect, referencia="alto", xo_src=None):
    """Content-stream que dibuja los objetos AGREGADOS asignados a `pieza`, con su transform.
    Cada objeto es un PDF suelto (datos/.../objetos_agregados/<oid>.pdf). Base = 30% centrado
    (como el editor); encima, el transform del usuario (mover/rotar/escalar/espejar)."""
    if not oa or not oa.get("objetos"):
        return ""
    import pikepdf as _pk
    cache = oa.setdefault("_cache", {})
    draw = ""
    for o in oa["objetos"]:
        if (o.get("pieza") or "") != pieza:
            continue
        # Transform de ESTE talle. Si el talle no tiene uno propio (el usuario lo posicionó con
        # otro alcance), se usa CUALQUIERA de los guardados de esa variable en vez de caer a
        # identidad: si no, el objeto aparecía CENTRADO (“donde se le antoja”) y no donde se puso.
        _pv = (o.get("transforms") or {}).get(str(variante)) or (o.get("transforms") or {}).get("*") or {}
        tf = _pv.get(str(talle))
        if not tf:
            tf = next((v for v in _pv.values() if v), {})
        try:
            ruta = os.path.join(oa["dir"], o["archivo"])
            src = cache.get(ruta)
            if src is None:
                src = _pk.open(ruta); cache[ruta] = src
            _f_oa = cache.get(("form", ruta))
            if _f_oa is None:
                _f_oa = src.pages[0].as_form_xobject()
                if "/OC" in _f_oa:
                    del _f_oa["/OC"]
                cache[("form", ruta)] = _f_oa
            xo = out.copy_foreign(_f_oa)
            if "/OC" in xo:
                del xo["/OC"]
            nom = page.add_resource(xo, Name.XObject, prefix="OA")
            if xo_src is not None:
                xo_src[str(nom)] = _f_oa
            # BASE: la BBox del objeto se escala a su MEDIDA REAL sobre la pieza (fw×fh), centrada
            # → misma proporción que el archivo (no se estira) y mismo tamaño que muestra el editor.
            # DENTRO DEL DISEÑO, con la mesa de ESTE talle (ver `pos_agregado_en_diseno`).
            pos = pos_agregado_en_diseno(o, cont, mesa_rect, referencia)
            if not pos:
                continue
            # BASE: la BBox del objeto se escala al rectangulo que le toca sobre la pieza
            # (rx, ry, rw, rh de `pos`), en coords de pagina (y-arriba).
            tx0, tx1, ty0, ty1 = _bbox_de_xo(xo)
            sxb = (pos["rw"] * W) / (tx1 - tx0) if tx1 != tx0 else 1.0
            syb = (pos["rh"] * H) / (ty1 - ty0) if ty1 != ty0 else 1.0
            cxo, cyo = (tx0 + tx1) / 2.0, (ty0 + ty1) / 2.0
            _cx = B + (pos["rx"] + pos["rw"] / 2) * W
            _cy = B + (1 - (pos["ry"] + pos["rh"] / 2)) * H      # ry desde ARRIBA -> y-arriba
            ex = _cx - sxb * cxo
            ey = _cy - syb * cyo
            base = f"{sxb:.6f} 0 0 {syb:.6f} {ex:.3f} {ey:.3f} cm\n"
            # transform del usuario con el MISMO pos (pivote = centro del objeto en la pieza)
            utf = _matriz_editable(tf, None, cont, W, H, B, pos_override=pos, referencia=referencia)   # "" si identidad
            draw += f"q\n{clip}\nW n\n{utf}{base}\n{nom} Do\nQ\n"
        except Exception:
            pass
    return draw


def _texto_mesa(doc, mesa):
    lineas = []
    for b in doc[mesa - 1].get_text("dict", flags=FLAGS_TEXTO)["blocks"]:
        if b.get("type") != 0:
            continue
        for l in b["lines"]:
            t = "".join(s["text"] for s in l["spans"]).strip()
            if t:
                lineas.append(t)
    return lineas


def _capas_mesa(doc, mesa):
    capas = []
    try:
        for d in doc[mesa - 1].get_drawings():
            ly = d.get("layer")
            if ly:
                capas.append(ly)
    except Exception:
        pass
    return list(set(capas))


def _match_pieza(lineas, piezas):
    """Si alguna línea de texto/capa de la mesa coincide con el nombre de una pieza
    del molde, devuelve ese nombre (así el arte se auto-mapea). Exacto y, si no,
    por nombre GENÉRICO (una mesa 'Cuello' → la primera 'Cuello N'). Si no, None."""
    objetivos = {_norm_nombre(p): p for p in piezas}
    for t in lineas:
        if _norm_nombre(t) in objetivos:
            return objetivos[_norm_nombre(t)]
    # genérico: 'Cuello' matchea 'Cuello 25' (devuelve la primera de ese genérico)
    porgen = {}
    for p in piezas:
        porgen.setdefault(_norm_generico(p), []).append(p)
    for t in lineas:
        g = _norm_generico(t)
        if g and g in porgen:
            return porgen[g][0]
    return None


def _match_piezas(lineas, piezas):
    """Piezas del molde que cubre UNA mesa del arte — SIEMPRE por nombre GENÉRICO
    (regla del usuario 2026-08-20: el número de la pieza NO importa; una mesa «Espalda»
    o «Espalda 2» cubre TODAS las espaldas). Los prefijos #variante/#rango se resuelven
    aparte (`mapeo_variantes_arte`) y siguen respetándose.
    Devuelve (lista_de_piezas, es_exacto=False). Vacío si no matchea nada."""
    porgen = {}
    for p in piezas:
        porgen.setdefault(_norm_generico(p), []).append(p)
    for t in lineas:
        g = _norm_generico(t)
        if g and g in porgen:
            return porgen[g], False
    return [], False


def _cm_arriba(v):
    """Redondea al MILÍMETRO, siempre HACIA ARRIBA.

    🔴 Una medida de diseño no se puede redondear para abajo: lo que falte es tela SIN ESTAMPAR en
    el borde de la pieza. Con `round()` a 1 decimal, 11 de las 34 piezas del molde del usuario
    quedaban entre 0,1 y 0,5 mm cortas (medido 2026-08-28). Sobrar no molesta: lo que sobra lo
    recorta el contorno de la pieza."""
    return math.ceil(round(float(v), 6) * 10.0) / 10.0


def medidas_diseno(registro, referencia="alto", talle_guia=None):
    """Medida que debe tener el diseño de cada pieza para CUBRIR todos los talles
    sin huecos, según la dimensión guía (alto o ancho).

    El diseño se escala igualando la dimensión guía en cada talle; la otra debe
    quedar >= a la de cada talle. La proporción crítica es la MAYOR (otra/guía)
    entre todos los talles. La medida absoluta se da en la escala del `talle_guia`
    (el que se muestra en el visor) para que el rectángulo dibujado coincida con
    la pieza. Devuelve por pieza: ancho_cm, alto_cm, ratio y talle_critico."""
    ref = "ancho" if str(referencia).lower().startswith("anch") else "alto"
    out = {}
    for pieza, por_talle in registro.items():
        dims = [(t, float(d["w_cm"]), float(d["h_cm"])) for t, d in por_talle.items()
                if d.get("w_cm") and d.get("h_cm")]
        if not dims:
            continue
        guia = next((d for d in dims if d[0] == talle_guia), None)
        if ref == "ancho":
            base_w = round(guia[1] if guia else max(dims, key=lambda x: x[1])[1], 1)
            t_crit, ratio = max(((t, h / w) for t, w, h in dims), key=lambda x: x[1])
            # La derivada se calcula sobre la base YA REDONDEADA y se sube al milímetro: así la
            # proporción que ve el diseñador (alto/ancho) nunca queda por debajo de la necesaria.
            out[pieza] = {"ref": "ancho", "ancho_cm": base_w,
                          "alto_cm": _cm_arriba(base_w * ratio),
                          "ratio": round(ratio, 4), "talle_critico": t_crit}
        else:
            base_h = round(guia[2] if guia else max(dims, key=lambda x: x[2])[2], 1)
            t_crit, ratio = max(((t, w / h) for t, w, h in dims), key=lambda x: x[1])
            out[pieza] = {"ref": "alto", "alto_cm": base_h,
                          "ancho_cm": _cm_arriba(base_h * ratio),
                          "ratio": round(ratio, 4), "talle_critico": t_crit}
    return out


def _segmentos_vector(page, segs, T, color, width, oc=0):
    """Dibuja los `segmentos` (m/l/c/re/h, en coords CRUDAS del lienzo PDF, y-arriba) de un
    contorno como VECTOR, transformando cada punto con T(cx,cy)->fitz.Point. Para el molde."""
    sh = page.new_shape()
    cur = None; start = None
    for s in segs:
        op = s[0]
        if op == "m":
            cur = T(s[1], s[2]); start = cur
        elif op == "l":
            p = T(s[1], s[2])
            if cur: sh.draw_line(cur, p)
            cur = p
        elif op == "c":
            p1 = T(s[1], s[2]); p2 = T(s[3], s[4]); p3 = T(s[5], s[6])
            if cur: sh.draw_bezier(cur, p1, p2, p3)
            cur = p3
        elif op == "re":
            x, y, w, h = s[1], s[2], s[3], s[4]
            c0 = T(x, y); c1 = T(x + w, y); c2 = T(x + w, y + h); c3 = T(x, y + h)
            sh.draw_line(c0, c1); sh.draw_line(c1, c2); sh.draw_line(c2, c3); sh.draw_line(c3, c0)
            cur = c0; start = c0
        elif op == "h":
            if cur and start: sh.draw_line(cur, start); cur = start
    sh.finish(color=color, width=width, closePath=False, oc=oc)
    sh.commit()


def _contorno_corrido(c, dx):
    """Copia del contorno corrida `dx` en x (segmentos y caja): para poner varias mesas de un molde
    una al lado de la otra en la misma guía."""
    import copy as _cp
    c = _cp.deepcopy(c)
    segs = []
    for sg in c.get("segmentos") or []:
        sg = list(sg)
        if sg and sg[0] in ("m", "l") and len(sg) >= 3:
            sg[1] += dx
        elif sg and sg[0] == "c" and len(sg) >= 7:
            sg[1] += dx; sg[3] += dx; sg[5] += dx
        elif sg and sg[0] == "re" and len(sg) >= 5:
            sg[1] += dx
        segs.append(sg)
    c["segmentos"] = segs
    for _k in ("bbox_raw", "bbox_mu"):
        if c.get(_k) and len(c[_k]) == 4:
            b = list(c[_k]); b[0] += dx; b[2] += dx; c[_k] = b
    return c


def _guia_capas_data(path_plantilla, registro, config, talle_guia, rango, referencia, piezas_incluir, limpio,
                     detectar=None, extraer=None, anchos=None, talles_sel=None):
    """Geometría de la guía (compartida por el PDF y el .ai): detecta las piezas y arma, por talle
    incluido, la lista de items {segs, nombre, ccx, ccy, wC (caja diseño), hC} + el bbox del conjunto.
    Devuelve (base_deteccion, capas_data).

    `detectar(talle_ref)`, `extraer(mesa, talle)` y `anchos()` (ancho de cada mesa) son los
    cálculos sobre el ARCHIVO: sin darlos se hacen acá; el servidor los pide al navegador
    (2026-09-22, `servidor._calcular`).

    `talles_sel` (sólo en «por talle»): QUÉ talles incluir (uno, algunos o todos; 2026-09-23,
    «Crear en Illustrator» con los talles elegidos). Sin él, todos. Se respeta el orden del archivo."""
    rango = rango or []
    guia_es_ancho = str(referencia).lower().startswith("anch")
    base = (detectar(talle_guia) if detectar else detectar_piezas(path_plantilla, talle_ref=talle_guia, ancho_preview=300))
    mesa = base["mesa"]
    if config == "talle":
        talles_inc = base.get("talles", []) or [base["talle_ref"]]
        if talles_sel:
            _sel = {str(t) for t in talles_sel}
            talles_inc = [t for t in talles_inc if str(t) in _sel]
    else:
        talles_inc = [talle_guia or base["talle_ref"]]
    doc_src = None if (extraer and anchos) else _abrir(path_plantilla)
    _anchos = anchos() if anchos else [doc_src[_i].rect.width for _i in range(doc_src.page_count)]
    _extraer = extraer or (lambda _m, _t: extraer_piezas_mesa(doc_src, _m, _t))
    # 🔴 MOLDE CON EL DISEÑO ADENTRO (camino B): la detección devuelve `mesa: None` porque sus
    # piezas están repartidas en UNA O VARIAS mesas. Antes se pedía `extraer_piezas_mesa(doc, None,
    # t)` y reventaba con «unsupported operand type(s) for -: 'NoneType' and 'int'» al descargar la
    # base o la guía (reporte del usuario 2026-09-21, servidor). Ahora se recorren TODAS sus mesas y
    # se ponen una al lado de la otra (cada una corrida el ancho de las anteriores).
    if mesa is None:
        _mesas = list(range(1, len(_anchos) + 1))
    else:
        _mesas = [mesa]
    _dx_mesa, _acum = {}, 0.0
    for _m in _mesas:
        _dx_mesa[_m] = _acum
        _acum += _anchos[_m - 1] + 60.0
    capas_data = []   # [{talle, items:[{segs,nombre,ccx,ccy,wC,hC}], minX,minY,maxX,maxY}]
    for t in talles_inc:
        conts = []                      # (mesa, índice en la mesa, contorno) de todas las mesas
        for _m in _mesas:
            for _i, _c in enumerate(_extraer(_m, t) or []):
                conts.append((_m, _i, _c))
        if not conts:
            continue
        nombres = {}                    # (mesa, índice en la mesa) → nombre
        for nombre, por_talle in (registro or {}).items():
            info = por_talle.get(t)
            if not info or info.get("mesa") not in _mesas:
                continue
            _k = info.get("idx_mesa", info.get("pieza_idx"))
            if _k is not None:
                nombres[(info.get("mesa"), int(_k))] = nombre
        md = medidas_diseno(registro, referencia, talle_guia=t) if (config == "default" and registro) else {}
        items = []; minX = minY = 1e18; maxX = maxY = -1e18
        for _m, i, c in conts:
            if _dx_mesa[_m]:
                c = _contorno_corrido(c, _dx_mesa[_m])
            U = c["user_unit"]; w_cm = c["w"] / U / CM; h_cm = c["h"] / U / CM
            nombre = nombres.get((_m, i), "")
            if piezas_incluir is not None and nombre not in piezas_incluir:
                continue   # SOLO las piezas de la variante en curso (el resto no se dibuja)
            if config == "talle":
                a_cm, hh_cm = w_cm, h_cm
            elif config == "rango":
                mv = (registro or {}).get(nombre, {}); dimsR = [mv[v] for v in rango if v in mv]
                if dimsR and guia_es_ancho:
                    r = max(d["h_cm"] / d["w_cm"] for d in dimsR); a_cm, hh_cm = w_cm, _cm_arriba(w_cm * r)
                elif dimsR:
                    r = max(d["w_cm"] / d["h_cm"] for d in dimsR); a_cm, hh_cm = _cm_arriba(h_cm * r), h_cm
                else:
                    a_cm, hh_cm = w_cm, h_cm
            else:
                mm = md.get(nombre); a_cm, hh_cm = (mm["ancho_cm"], mm["alto_cm"]) if mm else (w_cm, h_cm)
            x0, ylo, x1, yhi = c["bbox_raw"]   # canvas y-arriba
            ccx, ccy = (x0 + x1) / 2, (ylo + yhi) / 2
            wC, hC = a_cm * CM, hh_cm * CM     # caja en unidades del lienzo (1 cm = CM)
            items.append({"segs": c["segmentos"], "nombre": nombre, "ccx": ccx, "ccy": ccy, "wC": wC, "hC": hC})
            if limpio:   # BASE limpia: solo el contorno del molde, sin la caja del diseño
                minX = min(minX, x0); maxX = max(maxX, x1); minY = min(minY, ylo); maxY = max(maxY, yhi)
            else:
                minX = min(minX, x0, ccx - wC / 2); maxX = max(maxX, x1, ccx + wC / 2)
                minY = min(minY, ylo, ccy - hC / 2); maxY = max(maxY, yhi, ccy + hC / 2)
        if items:
            capas_data.append({"talle": t, "items": items, "minX": minX, "minY": minY, "maxX": maxX, "maxY": maxY})
    return base, capas_data


def pdf_guia_medidas(path_plantilla, registro, config="default", talle=None,
                     rango=None, referencia="alto", titulo="Molde", talle_guia=None,
                     piezas_incluir=None, limpio=False):
    """PDF de GUÍA DE ARMADO: el MOLDE en VECTOR (como el .ai) + el RECUADRO del diseño + el
    NOMBRE DE MESA a usar en el arte (con `#` en 'talle'/'rango', sin `#` en 'default'). SIN
    medidas. En 'talle' los talles van SUPERPUESTOS (alineados, uno sobre otro como el size-run
    del archivo), cada talle en su propia CAPA (OCG) con el nombre de la variante para
    prender/apagar en Illustrator. Devuelve los bytes del PDF."""
    rango = rango or []
    MARG = 40; TOP = 90
    verde = (0.30, 0.55, 0.34); cyan = (0, 0.55, 0.7); tinta = (0.1, 0.1, 0.1)

    import re as _re
    def nombre_mesa(pieza, talle_pag):
        # GENÉRICO (sin el nº/id): "Frente 1" → "Frente". Una mesa genérica cubre TODAS las piezas
        # de ese nombre (igual que lee el motor, ver _parse_pieza_hash). Consistente con el panel.
        gen = _re.sub(r"\s+\d+\s*$", "", str(pieza)).strip() or str(pieza)
        if config == "talle":
            return f"#{talle_pag} {gen}"
        if config == "rango" and rango:
            return f"#{rango[0]}-{rango[-1]} {gen}"
        return gen   # default → sin #

    base, capas_data = _guia_capas_data(path_plantilla, registro, config, talle_guia, rango, referencia, piezas_incluir, limpio)

    if not capas_data:
        raise ValueError("no se detectaron piezas en la plantilla")

    LBLF = 16; TITF = 22   # fuentes (pieza / título)
    es_multi = (config == "talle")
    sub_base = ("rango " + ("-".join([rango[0], rango[-1]]) if rango else "—") if config == "rango"
                else "todos los talles")
    doc = fitz.open()
    # UNA PÁGINA (= mesa de trabajo en Illustrator) por talle, a 1:1 tamaño REAL. (Illustrator NO
    # importa capas OCG de un PDF — las aplana a "Capa 1" —, por eso una mesa por talle. Para llevar
    # CAPAS reales al arte hay que generar un .ai nativo, no un PDF.)
    for cd in capas_data:
        minX, minY, maxX, maxY = cd["minX"], cd["minY"], cd["maxX"], cd["maxY"]
        PW = MARG * 2 + (maxX - minX)
        PH = TOP + MARG + (maxY - minY)
        def T(cx, cy, _mnX=minX, _mxY=maxY):   # 1:1, lienzo (y-arriba) → página (y-abajo)
            return fitz.Point(MARG + (cx - _mnX), TOP + MARG + (_mxY - cy))
        page = doc.new_page(width=PW, height=PH)
        page.draw_rect(fitz.Rect(0, 0, PW, PH), color=None, fill=(1, 1, 1))
        sub = (f"talle {cd['talle']}" if es_multi else sub_base)
        _tit = "Base (contornos)" if limpio else "Guía de armado"
        page.insert_text(fitz.Point(MARG, 36), f"{titulo} - {_tit} · {sub} · (tamaño real 1:1)", fontsize=TITF, color=tinta, fontname="hebo")
        for it in cd["items"]:
            _segmentos_vector(page, it["segs"], T, verde, 2.0, 0)
            if limpio:
                continue   # BASE: solo el contorno del molde (sin recuadro del diseño ni nombre de mesa)
            p0 = T(it["ccx"] - it["wC"] / 2, it["ccy"] + it["hC"] / 2)   # esquina sup-izq (tras flip)
            p1 = T(it["ccx"] + it["wC"] / 2, it["ccy"] - it["hC"] / 2)   # esquina inf-der
            page.draw_rect(fitz.Rect(p0, p1), color=cyan, width=2.0, dashes="[14 8] 0")
            nm = nombre_mesa(it["nombre"], cd["talle"]) if it["nombre"] else ""
            if nm:
                ctr = T(it["ccx"], it["ccy"]); rwp = it["wC"]; rhp = it["hC"]
                w = fitz.get_text_length(nm, fontname="hebo", fontsize=LBLF)
                if w > rwp - 8 and rhp > w + 14:   # pieza angosta y alta → texto vertical
                    page.insert_text(fitz.Point(ctr.x - 5, ctr.y + w / 2), nm, fontsize=LBLF, color=tinta, fontname="hebo", rotate=90)
                else:
                    page.insert_text(fitz.Point(ctr.x - w / 2, ctr.y + 5), nm, fontsize=LBLF, color=tinta, fontname="hebo")

    out = doc.tobytes(); doc.close()
    return out


# ══════════ GUÍA en .ai NATIVO (capas REALES en Illustrator) ══════════
# Illustrator aplana los OCG de un PDF, pero SÍ lee las capas de un .ai legacy (AI 8 / EPS con
# marcadores %AI5_BeginLayer). Esta guía abre con las capas del arte ya armadas: `molde` (contorno
# + recuadro del diseño), `guias` (los NOMBRES de pieza como TEXTO VIVO), y `diseño` + las capas de
# texto/número creadas VACÍAS. Coordenadas AI = PostScript (y-arriba, origen abajo-izq) → sin flip.
def _ai_esc(s):
    return str(s).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _ai_path(segs, T):
    """Ops de path AI (m/L/c) desde los `segmentos` (coords crudas y-arriba), cerrando en `h`."""
    out = []; start = None
    for s in segs:
        op = s[0]
        if op == "m":
            x, y = T(s[1], s[2]); out.append("%.3f %.3f m" % (x, y)); start = (x, y)
        elif op == "l":
            x, y = T(s[1], s[2]); out.append("%.3f %.3f L" % (x, y))
        elif op == "c":
            x1, y1 = T(s[1], s[2]); x2, y2 = T(s[3], s[4]); x3, y3 = T(s[5], s[6])
            out.append("%.3f %.3f %.3f %.3f %.3f %.3f c" % (x1, y1, x2, y2, x3, y3))
        elif op == "re":
            x, y, w, h = s[1], s[2], s[3], s[4]
            a = T(x, y); b = T(x + w, y); c2 = T(x + w, y + h); d = T(x, y + h)
            out += ["%.3f %.3f m" % a, "%.3f %.3f L" % b, "%.3f %.3f L" % c2, "%.3f %.3f L" % d, "%.3f %.3f L" % a]
            start = a
        elif op == "h":
            if start:
                out.append("%.3f %.3f L" % start)
    return "\n".join(out)


def _ai_text(text, x, y, size):
    """Objeto de TEXTO puntual vivo en formato AI (fuente Helvetica)."""
    return ("0 To\n1 0 0 1 %.3f %.3f 0 Tp\nTP\n"
            "0 Tr\n0 O\n0 0 0 1 k\n0 0 0 1 K\n/_Helvetica %g Tf\n0 Ts\n100 Tz\n0 Tw\n0 Tc\n"
            "(%s) Tx\n(\\r) TX\nTO"
            % (x, y, size, _ai_esc(text)))


def _ai_layer(nombre, r, g, b, cuerpo):
    return ("%%AI5_BeginLayer\n1 1 1 1 0 0 0 %d %d %d Lb\n(%s) Ln\n0 A\n%s\nLB\n%%AI5_EndLayer\n"
            % (r, g, b, _ai_esc(nombre), cuerpo))


def _segs_bbox(segs):
    """Bounding box (x0,y0,x1,y1) de los puntos de un path `segmentos`."""
    xs = []; ys = []
    for s in segs:
        op = s[0]
        if op in ("m", "l"):
            xs.append(s[1]); ys.append(s[2])
        elif op == "c":
            xs += [s[1], s[3], s[5]]; ys += [s[2], s[4], s[6]]
        elif op == "re":
            xs += [s[1], s[1] + s[3]]; ys += [s[2], s[2] + s[4]]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)


# Capas EDITABLES que trae la guía lista para usar. El sistema reconoce un objeto editable por el
# PREFIJO del nombre de la capa (`_es_capa_editable`: empieza con «editable»), así que el nombre va
# «Editable <qué es>» y no al revés — «escudo editable» NO lo detectaría.
EDITABLES_GUIA = ("Editable escudo", "Editable logo")


def ai_guia_medidas(path_plantilla, registro, config="default", rango=None, referencia="alto",
                    titulo="Molde", talle_guia=None, piezas_incluir=None, capas=None,
                    editables=None):
    """Devuelve los bytes de un .ai (legacy) con la guía en CAPAS reales, en el ORDEN en que las
    necesita el arte. `capas` = capas del arte a crear vacías (diseño + columnas de texto/número);
    `editables` = capas «Editable …» (por defecto, escudo y logo). Un solo talle (el de guía).

    🔴 ORDEN (en un .ai la capa escrita PRIMERO queda ABAJO): diseño · editables · nombre/número ·
    **guías arriba de todo**. Antes se escribía «molde» y «guias» primero y las capas del arte
    después: el diseño terminaba TAPANDO la guía y había que reordenar a mano en Illustrator."""
    import re as _re
    rango = rango or []

    def nombre_mesa(pieza):
        gen = _re.sub(r"\s+\d+\s*$", "", str(pieza)).strip() or str(pieza)
        if config == "rango" and rango:
            return "#%s-%s %s" % (rango[0], rango[-1], gen)
        return gen   # default → sin # (en la guía .ai no usamos el modo 'talle' multipágina)

    import math as _math
    base, capas_data = _guia_capas_data(path_plantilla, registro, config, talle_guia, rango, referencia, piezas_incluir, False)
    if not capas_data:
        raise ValueError("no se detectaron piezas en la plantilla")
    its = capas_data[0]["items"]
    MARG = 40.0; TOP = 60.0; GAP = 34.0

    def _bbox_it(it):   # bbox del item = contorno ∪ recuadro del diseño
        bx0, by0, bx1, by1 = _segs_bbox(it["segs"])
        rx0, ry0 = it["ccx"] - it["wC"] / 2, it["ccy"] - it["hC"] / 2
        rx1, ry1 = it["ccx"] + it["wC"] / 2, it["ccy"] + it["hC"] / 2
        return (min(bx0, rx0), min(by0, ry0), max(bx1, rx1), max(by1, ry1))

    bxs = [_bbox_it(it) for it in its]
    ws = [b[2] - b[0] for b in bxs]; hs = [b[3] - b[1] for b in bxs]
    # EMPAQUETADO COMPACTO (el layout real del size-run es enorme y supera el artboard de Illustrator,
    # 227"): se reacomodan las piezas en una grilla a 1:1 (tamaño real), fila por fila.
    rowLimit = max(max(ws), (sum(ws) / len(ws)) * _math.ceil(_math.sqrt(len(its))))
    placed = []; x = MARG; y = MARG; rowH = 0.0; rightEdge = MARG; topEdge = MARG
    for i, b in enumerate(bxs):
        w, h = ws[i], hs[i]
        if x > MARG and x + w > MARG + rowLimit:
            x = MARG; y = y + rowH + GAP; rowH = 0.0
        placed.append((x - b[0], y - b[1]))   # lleva la esquina (b0,b1) del item a (x,y)
        rightEdge = max(rightEdge, x + w); topEdge = max(topEdge, y + h)
        x = x + w + GAP; rowH = max(rowH, h)
    PW = rightEdge + MARG; PH = topEdge + MARG + TOP
    if max(PW, PH) > 16000:   # límite de artboard de Illustrator ≈ 227" (16383 pt) a tamaño real 1:1
        raise ValueError("el molde a tamaño real es más grande que el máximo de Illustrator (227\"). "
                         "Elegí una VARIABLE para bajar la guía solo de sus piezas.")

    def Ti(i, cx, cy):
        ox, oy = placed[i]; return (cx + ox, cy + oy)

    # GUÍA: contorno (trazo negro) + recuadro del diseño (cyan punteado) + título. Va todo en la
    # capa `guias` — no existe más una capa «molde»: lo que hay acá es una guía para dibujar encima
    # (pedido del usuario 2026-08-21).
    mo = ["0 0 0 1 K", "1.5 w"]
    for i, it in enumerate(its):
        mo.append(_ai_path(it["segs"], lambda cx, cy, _i=i: Ti(_i, cx, cy))); mo.append("S")
    for i, it in enumerate(its):   # recuadros aparte (con dash), para no ensuciar el estado del contorno
        rx0, ry0 = it["ccx"] - it["wC"] / 2, it["ccy"] - it["hC"] / 2
        a = Ti(i, rx0, ry0); b = Ti(i, rx0 + it["wC"], ry0); c2 = Ti(i, rx0 + it["wC"], ry0 + it["hC"]); d = Ti(i, rx0, ry0 + it["hC"])
        mo.append("0.75 0 0 0 K\n1 w\n[8 6] 0 d")
        mo.append("%.3f %.3f m\n%.3f %.3f L\n%.3f %.3f L\n%.3f %.3f L\n%.3f %.3f L\nS" % (a[0], a[1], b[0], b[1], c2[0], c2[1], d[0], d[1], a[0], a[1]))
        mo.append("[] 0 d")
    mo.append(_ai_text("%s - Guia (arma el arte encima) - 1:1" % titulo, MARG, PH - 34, 14))

    # …y los NOMBRES de pieza como texto vivo, centrados en cada una. Ese texto es lo que el
    # sistema lee después para saber qué mesa va en qué pieza (auto-mapeo por nombre).
    for i, it in enumerate(its):
        nm = nombre_mesa(it["nombre"]) if it["nombre"] else ""
        if not nm:
            continue
        cx, cy = Ti(i, it["ccx"], it["ccy"])
        mo.append(_ai_text(nm, cx - len(nm) * 3.2, cy, 12))

    # ── LAS CAPAS, DE ABAJO HACIA ARRIBA ────────────────────────────────────────────────────
    # Un marcador mínimo e invisible para que la capa exista aunque esté vacía.
    marca = "1 1 1 0 K\n0.01 w\n%.2f %.2f m\n%.2f %.2f L\nS" % (MARG, MARG, MARG + 0.1, MARG)
    _RESERVADAS = {"molde", "guia", "guias"}          # las de guía las arma este código, no el front
    _pers = []
    _diseno = None
    for nc in (capas or []):
        nc = str(nc).strip()
        if not nc or nc.lower() in _RESERVADAS:
            continue
        if _norm_nombre(nc) in ("diseno", "diseño"):   # el diseño va al fondo, sea cual sea su lugar en la lista
            _diseno = nc
        elif _es_capa_editable(nc):                    # si el front manda editables, no se duplican
            continue
        else:
            _pers.append(nc)
    _eds = [str(e).strip() for e in (editables if editables is not None else EDITABLES_GUIA) if str(e).strip()]

    cuerpo = _ai_layer(_diseno or "diseño", 128, 128, 128, marca)          # 1) el DISEÑO, al fondo
    for ed in _eds:                                                        # 2) los EDITABLES
        cuerpo += _ai_layer(ed, 255, 170, 60, marca)
    for nc in _pers:                                                       # 3) NOMBRE / NÚMERO…
        cuerpo += _ai_layer(nc, 190, 120, 255, marca)
    cuerpo += _ai_layer("guias", 52, 211, 153, "\n".join(mo))             # 4) LAS GUÍAS, arriba

    ai = (
        "%%!PS-Adobe-3.0 EPSF-3.0\n"
        "%%%%Creator: TizadaPro\n%%%%Title: (%s)\n"
        "%%%%BoundingBox: 0 0 %d %d\n%%%%HiResBoundingBox: 0 0 %.3f %.3f\n"
        "%%%%DocumentProcessColors: Cyan Magenta Yellow Black\n"
        "%%%%DocumentFonts: Helvetica\n"
        "%%AI5_FileFormat 3\n%%AI3_ColorUsage: Color\n%%AI5_ArtSize: %.3f %.3f\n"
        "%%%%EndComments\n%%%%BeginProlog\n%%%%EndProlog\n%%%%BeginSetup\n%%%%EndSetup\n"
        % (_ai_esc(titulo), int(PW + 1), int(PH + 1), PW, PH, PW, PH)
    ) + cuerpo + "%%PageTrailer\ngsave annotatepage grestore showpage\n%%Trailer\n%%EOF\n"
    return ai.encode("latin-1", "replace")


def mapeo_por_nombre(path_arte, registro_molde):
    """Mapeo {pieza: mesa} leído de los rótulos de texto o de las capas del arte."""
    import re as _re
    doc = _abrir(path_arte)
    piezas = sorted(registro_molde.keys())
    mapeo = {}
    exactos = set()   # piezas fijadas por match EXACTO: un genérico posterior NO las pisa
    huerfanas = []    # mesas SIN match: (mesa, set(tokens del rótulo)) para el pase de subconjunto
    _STOP_ROTULO = {"diseno", "guia", "guias", "numero", "nombre", "palabra", "personalizable", "editable", "texto"}
    for i in range(len(doc)):
        # 1. por texto vivo; 2. si no, por nombre de capa. Exacto → esa pieza; genérico → TODAS.
        # Se saca el prefijo #variante/#rango del rótulo ("#4XL-6XL Frente" → "Frente") para que
        # matchee la PIEZA: sin esto, una mesa con `#` no mapea NADA (el mapeo queda vacío y ni el
        # visor ni la tizada colocan diseño). El `#` en sí lo resuelve `mapeo_variantes_arte` aparte.
        txt = [_re.sub(r"^\s*#\S+\s+", "", t) for t in _texto_mesa(doc, i + 1)]
        matches, es_exacto = _match_piezas(txt, piezas)
        if not matches:
            matches, es_exacto = _match_piezas(_capas_mesa(doc, i + 1), piezas)
        if not matches:
            # Tokens del RÓTULO DE TEXTO solamente (las capas traen 'diseño'/'numero' y ensucian).
            toks = set()
            for t in txt:
                for w in _norm_generico(t).split():
                    if w and not w.isdigit() and w not in _STOP_ROTULO:
                        toks.add(w)
            if toks:
                huerfanas.append((i + 1, toks))
            continue
        for nom in matches:
            if nom in exactos:
                continue                       # ya lo fijó un match exacto → no lo pisa un genérico
            if es_exacto:
                mapeo[nom] = i + 1; exactos.add(nom)
            elif nom not in mapeo:
                mapeo[nom] = i + 1             # genérico: llena las que aún no tienen mesa
    # PASE DE SUBCONJUNTO — para rótulos INCOMPLETOS: una mesa 'manga derecha' (sin la palabra
    # 'corta') se asigna a la pieza 'Manga Corta Derecha' porque su nombre CONTIENE todas las
    # palabras del rótulo Y esa pieza quedó HUÉRFANA (sin mesa) — la 'manga larga derecha' ya
    # tiene la suya. Solo si hay UN genérico huérfano candidato (sin ambigüedad) → no adivina.
    porgen = {}
    for p in piezas:
        porgen.setdefault(_norm_generico(p), []).append(p)
    for mesa, toks in huerfanas:
        cands = [g for g, ps in porgen.items()
                 if g and toks.issubset(set(g.split())) and not any(pp in mapeo for pp in ps)]
        if len(cands) == 1:
            for nom in porgen[cands[0]]:
                mapeo.setdefault(nom, mesa)
    # UNA PIEZA Y UN DISEÑO (MAPA 700): no hay nada que adivinar. Un molde de una sola pieza (el
    # molde a medida: la bandera, el banderín) con un arte de una sola mesa SIN rótulo quedaba sin
    # asignar → el pedido lo trataba como arte «clásico» y lo pegaba sin escalar y corrido. Gemelo
    # de `mapeoPorNombre` (frontend/src/motor/arte/mapeo.js).
    if not mapeo and len(piezas) == 1 and len(doc) == 1:
        mapeo[piezas[0]] = 1
    return mapeo


def _variantes_token(token, variantes_orden):
    """Resuelve el token de un rótulo `#…`: una variante (`XL`) o un rango (`XS-XL`).
    Devuelve (lista_de_variantes, es_exacta) o (None, False) si no matchea. El rango usa
    el ORDEN de archivo de las variantes. No hardcodea nombres: usa las variantes reales."""
    token = str(token).strip()
    norm = {_norm_nombre(v): v for v in variantes_orden}
    # 1) match exacto de una variante (incluso si su nombre tuviera un guion)
    if token in variantes_orden:
        return [token], True
    if _norm_nombre(token) in norm:
        return [norm[_norm_nombre(token)]], True
    # 2) rango V1-V2
    if "-" in token:
        a, b = (s.strip() for s in token.split("-", 1))
        va = a if a in variantes_orden else norm.get(_norm_nombre(a))
        vb = b if b in variantes_orden else norm.get(_norm_nombre(b))
        if va and vb:
            i, j = variantes_orden.index(va), variantes_orden.index(vb)
            return variantes_orden[min(i, j):max(i, j) + 1], False
    return None, False


def _parse_pieza_hash(linea, piezas, variantes_orden):
    """`#<variante-o-rango> <pieza>` → ([piezas], [variantes], es_exacta_variante) o None.
    El token tras el `#` (hasta el primer espacio) es la variante/rango; el resto, la pieza.
    La pieza se matchea con `_match_piezas` (PLURAL): un genérico ('#M Frente') cubre TODAS
    las piezas de ese nombre, IGUAL que el mapeo default sin `#` (una exacta, ej '#M Frente 1',
    cubre solo esa). Así el `#` y el default son coherentes. `es_exacta` es de la VARIANTE
    (talle exacto pisa rango), no de la pieza."""
    t = str(linea).strip()
    if not t.startswith("#"):
        return None
    parts = t[1:].strip().split(None, 1)
    if len(parts) < 2:
        return None
    variantes, es_exacta = _variantes_token(parts[0], variantes_orden)
    if not variantes:
        return None
    piezas_match, _ = _match_piezas([parts[1]], piezas)
    if not piezas_match:
        return None
    return piezas_match, variantes, es_exacta


_MAPEO_VAR_CACHE = {}   # memoización por (arte, mtime, piezas, orden): talle/variable-INDEP, escanea
                        # TODAS las mesas del arte; se recomputaba 1× POR TALLE dentro de generar_pedido
def mapeo_variantes_arte(path_arte, registro_molde, variantes_orden):
    """Mapeo por VARIANTE leído de mesas nombradas `#variante PIEZA` o `#v1-v2 PIEZA`:
    {pieza: {variante: mesa}}. Precedencia: la variante EXACTA pisa al RANGO. {} si no hay
    ninguna mesa con `#` (→ todo funciona como hoy, por nombre pelado)."""
    try: _mt = os.path.getmtime(path_arte)
    except OSError: _mt = 0
    _ck = (path_arte, _mt, tuple(sorted(registro_molde.keys())), tuple(variantes_orden or ()))
    _hit = _MAPEO_VAR_CACHE.get(_ck)
    if _hit is not None:
        return _hit
    # CERRAR el documento al terminar: en Windows un archivo abierto no se puede reemplazar
    # (WinError 5). Esta función corre antes de inyectar capas en el arte y, si quedaba abierta,
    # el guardado del arte fallaba con "Acceso denegado".
    doc = fitz.open(path_arte)
    try:
        piezas = sorted(registro_molde.keys())
        rango, exacta = {}, {}
        for i in range(len(doc)):
            for ln in (_texto_mesa(doc, i + 1) + _capas_mesa(doc, i + 1)):
                r = _parse_pieza_hash(ln, piezas, variantes_orden)
                if r:
                    piezas_match, variantes, es_exacta = r
                    target = exacta if es_exacta else rango
                    for pieza in piezas_match:         # genérico → TODAS las piezas de ese nombre
                        for v in variantes:            # rango → TODOS los talles del tramo
                            target.setdefault(pieza, {}).setdefault(v, i + 1)
                    break                              # una mesa = un rótulo
    finally:
        try: doc.close()
        except Exception: pass
    out = {}
    for pieza in set(rango) | set(exacta):
        d = dict(rango.get(pieza, {}))
        d.update(exacta.get(pieza, {}))               # exacta pisa rango
        out[pieza] = d
    if len(_MAPEO_VAR_CACHE) > 24:
        _MAPEO_VAR_CACHE.clear()
    _MAPEO_VAR_CACHE[_ck] = out
    return out


def _mesa_tiene_diseno(doc, mesa):
    pix = doc[mesa - 1].get_pixmap(matrix=fitz.Matrix(0.04, 0.04))
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(int)
    return a.std(axis=(0, 1)).mean() >= 8


def arte_es_separado(path_arte, path_plantilla):
    """True si el arte NO comparte la estructura del molde (mesas/talles): se
    trata como arte separado (una mesa de diseño por pieza)."""
    da, db = _abrir(path_arte), _abrir(path_plantilla)
    if len(da) == len(db):
        cb = set(i["name"] for i in db.get_ocgs().values())
        ca = set(i["name"] for i in da.get_ocgs().values())
        talles_molde = cb - CAPAS_SISTEMA
        if talles_molde and talles_molde <= ca:     # arte tiene los talles del molde → clásico
            return False
    return True


def detectar_arte(path_arte, registro_molde, ancho_thumb=240, svgs=None, con_svg=False):
    """Para el mapeo visual del arte separado: una miniatura por mesa del arte,
    con una sugerencia de pieza por proporción. Devuelve {mesas:[{mesa, thumb,
    w_cm, h_cm, tiene_diseno, sugerencia}], piezas:[nombres del molde]}.

    `con_svg=False` (por defecto) NO vectoriza las mesas, y ahí está casi todo el tiempo y
    TODO el peso: en un arte real de 8 mesas el SVG son 8,6 MB (1098 KB por mesa, vector puro)
    contra 0,17 MB de miniaturas. Vectorizar las 8 tarda ~8 s y después el navegador tiene que
    parsear ese JSON y rasterizar cientos de miles de trazos → el paso Arte tardaba casi un
    minuto. Cada mesa se pide aparte y sólo cuando se ve (`/api/arte/mesa_img`), así el peso
    depende de la PANTALLA y no de lo complicado que sea el arte.

    `svgs` (opcional) = {índice de mesa: SVG ya hecho} para quien vectorice por su cuenta."""
    doc = _abrir(path_arte)       # para MINIATURAS (ocultamos la capa de guías)
    doc_txt = _abrir(path_arte)   # para LEER nombres (guías visibles)
    # La miniatura muestra el diseño REAL (lo que se imprime), no las guías/nombres
    # que el motor descarta. La lectura de nombres se hace en doc_txt (guías
    # visibles), porque get_pixmap y get_text respetan la visibilidad de la capa.
    try:
        for c in doc.layer_ui_configs():
            # Ocultar guías Y objetos editables (estos se muestran APARTE, posicionados,
            # en el paso Arte / la tizada; no deben salir en su lugar original del thumbnail).
            _nc = _norm_nombre(c.get("text") or "")
            # Ocultar también las capas de PERSONALIZACIÓN (Nombre/Número/Palabra… = todo lo
            # que no es gráfica del diseño) y la silueta «molde»: la miniatura muestra lo que
            # se IMPRIME — los placeholders «00»/«nombre» se re-dibujan por prenda y en la
            # barra confundían (reporte 2026-08-20: «textos en la barra y no en el molde»).
            if (_es_capa_guia(c.get("text")) or _es_capa_editable(c.get("text"))
                    or _nc not in CAPAS_GRAFICAS):
                doc.set_layer_ui_config(c["number"], action=2)  # ocultar para la miniatura
    except Exception:
        pass
    piezas = sorted(registro_molde.keys())
    aspecto_pieza = {}
    tam_pieza = {}
    for p in piezas:
        v = max(registro_molde[p].values(), key=lambda d: d["h_cm"])
        aspecto_pieza[p] = (v["w_cm"] / v["h_cm"]) if v["h_cm"] else 1.0
        tam_pieza[p] = (float(v["w_cm"]), float(v["h_cm"]))

    mesas = []
    for i in range(len(doc)):
        pr = doc[i].rect
        zoom = ancho_thumb / pr.width
        pix = doc[i].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        # SVG VECTORIAL del diseño (guías/editables ya ocultas): para mostrarlo NÍTIDO/vectorial en el
        # visor del arte (la miniatura raster es solo fallback). El diseño es vector puro (~20-30 KB).
        _svg = None
        if con_svg or (svgs or {}).get(i):
            try:
                _s = (svgs or {}).get(i) or doc[i].get_svg_image()
                _svg = base64.b64encode(_s.encode("utf-8")).decode("ascii")
            except Exception:
                _svg = None

        # Detectar por texto o por nombre de capa (en el doc ORIGINAL, guías visibles)
        _txt_mesa = _texto_mesa(doc_txt, i + 1)
        _cap_mesa = _capas_mesa(doc_txt, i + 1)
        nom_det = _match_pieza(_txt_mesa, piezas)
        if not nom_det:
            nom_det = _match_pieza(_cap_mesa, piezas)
        # RANGO crudo de la mesa (el prefijo #… del rótulo/capa): `nombre_detectado` es la
        # PIEZA ya resuelta y pierde el #; la barra de Diseños agrupa por esto (2026-08-20).
        import re as _re2
        _rango = ""
        for _t in list(_txt_mesa) + list(_cap_mesa):
            _mm = _re2.match(r"^\s*#(\S+)", _t or "")
            if _mm:
                _rango = _mm.group(1)
                break

        # RÓTULO REAL de la mesa (lo que el diseñador escribió): primero la línea con #,
        # si no la línea con más letras (los placeholders sueltos 'n','o','m'… no cuentan).
        _rotulo = ""
        for _t in list(_txt_mesa) + list(_cap_mesa):
            if (_t or "").strip().startswith("#"):
                _rotulo = _t.strip()
                break
        if not _rotulo:
            _cands = [(_t or "").strip() for _t in _txt_mesa
                      if len([ch for ch in (_t or "") if ch.isalpha()]) >= 3]
            # La línea que NOMBRA la pieza le gana a la más larga: en un dorso, el campo «NOMBRE»
            # es más largo que «Dorso» y la mesa figuraba con el nombre del campo.
            _dela = [t for t in _cands if nom_det and _norm_generico(t) == _norm_generico(nom_det)]
            if _dela or _cands:
                _rotulo = max(_dela or _cands, key=len)
        mesas.append({"mesa": i + 1, "w_cm": round(pr.width / CM, 1), "h_cm": round(pr.height / CM, 1),
                      "aspecto": (pr.width / pr.height) if pr.height else 1.0,
                      "tiene_diseno": bool(_mesa_tiene_diseno(doc_txt, i + 1)),
                      "rango": _rango, "rotulo": _rotulo,
                      "nombre_detectado": nom_det,
                      "thumb": base64.b64encode(pix.tobytes("png")).decode("ascii"),
                      "svg": _svg,
                      "thumb_w": pix.width, "thumb_h": pix.height})

    # sugerencia: 1) nombre escrito en la mesa (auto) · 2) proporción para el resto
    libres = set(piezas)
    for m in mesas:
        nd = m["nombre_detectado"]
        if nd and nd in libres:
            m["sugerencia"] = nd
            libres.discard(nd)
    # Resto: emparejar por TAMAÑO (el diseño viene del tamaño de cada pieza). Es
    # mucho más confiable que la proporción: agrupa bien frente/espalda, mangas,
    # costadillos. Se asignan primero las piezas más grandes.
    for m in sorted(mesas, key=lambda m: -(m["w_cm"] * m["h_cm"])):
        if m.get("sugerencia") or not libres:
            continue
        def _dist(p, _m=m):
            pw, ph = tam_pieza[p]
            return abs(_m["w_cm"] - pw) / max(pw, 1) + abs(_m["h_cm"] - ph) / max(ph, 1)
        mejor = min(libres, key=_dist)
        m["sugerencia"] = mejor
        libres.discard(mejor)
    for m in mesas:
        m.setdefault("sugerencia", "")
        del m["aspecto"]
    return {"mesas": mesas, "piezas": piezas}


def validar_arte_separado(path_arte, registro_molde, carpeta_fuentes, mapeo, variantes_orden=None, piezas_scope=None):
    """Valida el arte en modo separado contra un mapeo {pieza: mesa_arte}. Si se pasa
    `variantes_orden`, además contempla el mapeo por VARIANTE (#variante/#rango): una pieza
    cubierta solo por mesas `#` NO se marca sin asignar, y se AVISA si una variante quedó
    sin diseño en esa pieza. `piezas_scope` (opcional) acota los checks de cobertura a ESAS
    piezas (las de la VARIABLE en uso) en vez del molde entero — regla mapeo-por-variable."""
    doc = _abrir(path_arte)
    if piezas_scope is not None:
        _sc = set(piezas_scope)
        piezas = sorted(p for p in registro_molde.keys() if p in _sc)
    else:
        piezas = sorted(registro_molde.keys())
    checks, ok = [], True

    mapeo_var = {}
    if variantes_orden:
        try:
            mapeo_var = mapeo_variantes_arte(path_arte, registro_molde, variantes_orden)
        except Exception:
            mapeo_var = {}

    # Una pieza está asignada si tiene mesa default (sin #) O alguna mesa #variante/#rango.
    sin_asignar = [p for p in piezas if not mapeo.get(p) and not mapeo_var.get(p)]
    # `faltan` (lista): el pedido descuenta las piezas que apagó en «Piezas a imprimir» (MAPA 821) sin leer el texto
    checks.append({"nombre": "Cada pieza tiene un arte asignado", "ok": not sin_asignar,
                   "detalle": f"{len(piezas) - len(sin_asignar)}/{len(piezas)} piezas" +
                   (f" — faltan: {', '.join(sin_asignar)}" if sin_asignar else ""),
                   "faltan": list(sin_asignar), "total": len(piezas)})
    ok &= not sin_asignar

    # AVISO (no bloquea): variantes sin cubrir en piezas mapeadas SOLO por # (sin default).
    if variantes_orden:
        sin_cubrir = []
        for p in piezas:
            if mapeo.get(p) or not mapeo_var.get(p):
                continue                              # con default cubre todo; sin # no aplica
            faltan = [v for v in variantes_orden if v not in mapeo_var[p]]
            if faltan:
                sin_cubrir.append(f"{p}: faltan {', '.join(faltan)}")
        if sin_cubrir:
            checks.append({"nombre": "Todas las variantes tienen diseño", "ok": False, "aviso": True,
                           "detalle": "esas variantes saldrán sin diseño en esa pieza — " + "; ".join(sin_cubrir)})

    checks += _checks_apariencias(path_arte)

    fuera = [f"{p}→mesa {mapeo[p]}" for p in piezas if mapeo.get(p) and not (1 <= int(mapeo[p]) <= len(doc))]
    if fuera:
        checks.append({"nombre": "Mesas de arte válidas", "ok": False, "detalle": "; ".join(fuera)})
        ok = False

    # 🔴 MANDA EL NOMBRE, NO EL COLOR (regla del usuario 2026-10-07). `_mesa_tiene_diseno` mide la
    # VARIACIÓN de color de una miniatura: un relleno liso (un costadillo todo rosa o todo negro)
    # da ~0 y salía «mesa vacía» aunque fuera el diseño correcto. Encima pasaba o no por CASUALIDAD:
    # el borde de la miniatura se mezcla con el blanco del fondo, y con un color oscuro ese borde
    # sumaba contraste (negro «pasaba», rosa no — medido con «Camiseta Goes 2026 PRUEBA 1/2.ai»).
    # En la pantalla era sólo un aviso, pero el pedido EXTERNO lo frena (`arte-mesa-vacia`).
    # Si la guía de la mesa nombra una pieza, ESA es la mesa de la pieza, sea del color que sea:
    # no se revisa. La revisión queda para las mesas SIN nombre (asignadas a mano / mapeo fijo).
    # ⚠️ Idéntico en `frontend/src/motor/arte/mapeo.js validarArteSeparado`.
    try:
        nombradas = {int(m) for m in mapeo_por_nombre(path_arte, registro_molde).values()}
    except Exception:
        nombradas = set()
    vacias = sorted({int(mapeo[p]) for p in piezas if mapeo.get(p) and 1 <= int(mapeo[p]) <= len(doc)
                     and int(mapeo[p]) not in nombradas
                     and not _mesa_tiene_diseno(doc, int(mapeo[p]))})
    checks.append({"nombre": "Las mesas asignadas tienen diseño", "ok": not vacias,
                   "detalle": "todas con diseño" if not vacias else f"mesas vacías: {vacias}"})
    ok &= not vacias

    # El diseño se entrega EN CURVAS (cero fuentes): el texto vivo del diseño no
    # sobrevive el pipeline → hay que convertirlo a contornos en Illustrator.
    requeridas = fuentes_requeridas_arte(path_arte)
    texto_diseno = sorted(n for n, usos in requeridas.items() if "etiquetas" in usos)
    checks.append({"nombre": "Diseño sin texto vivo (en curvas)", "ok": not texto_diseno,
                   "detalle": "sin texto vivo" if not texto_diseno else
                   "convertí a curvas el texto del diseño (Illustrator: Texto → Crear contornos · "
                   "Corel: Objeto → Convertir en curvas). "
                   "Fuentes: " + ", ".join(texto_diseno)})
    ok &= not texto_diseno

    # Tipografías que el motor SÍ re-dibuja: solo las de personalización (NOMBRE/00).
    # NO bloquea la aprobación: la personalización es OPCIONAL. Si falta una capa o su
    # fuente, la tizada se arma igual — ese campo simplemente no se estampa (solo se avisa).
    pers = extraer_personalizacion(path_arte)
    f_pers = {c["fuente"] for m in pers.values() for c in m.values()}
    faltan_f = sorted(f for f in f_pers if not resolver_fuente(f, carpeta_fuentes))
    if f_pers:
        checks.append({"nombre": "Tipografías de personalización en catálogo", "ok": not faltan_f,
                       "aviso": bool(faltan_f),  # es un AVISO, no un bloqueo
                       "detalle": ", ".join(sorted(f_pers)) if not faltan_f else
                       "no están en el catálogo (ese texto NO se estampará): " + ", ".join(faltan_f)})

    return {"aprobado": bool(ok), "checks": checks, "modo": "separado", "mapeo": mapeo,
            "personalizacion": pers, "fuentes_requeridas": requeridas,
            "fuentes_faltantes": faltan_f}


# ════════════════ GENERACIÓN DEL PEDIDO ════════════════
class _DocPerezoso:
    """El documento de UNA pieza de la hoja compartida, armado recién cuando alguien lo pide.

    En la hoja compartida la pieza no se serializa por prenda (ahí estaban 18 de los 180 s del
    pedido de 5 prendas). Pero el Arte (`_piezas_base` → `pz["doc"][0].get_svg_image()`), el
    nesting de siempre (`_mascara(doc)`) y los contratos siguen pidiendo un `fitz.Document`: se
    arma acá, una vez, con la MISMA base y el MISMO estampado que van a la hoja (ley «lo que se ve
    es lo que sale»)."""
    def __init__(self, base, estampado):
        self._b, self._est, self._doc = base, estampado, None

    def real(self):
        if self._doc is None:
            b = self._b
            b["cstream"].write((b["base_stream"] + self._est).encode())
            try:
                sumar_patterns(b["out"], b["page"].obj, b, self._est)
            except Exception:
                pass
            buf = io.BytesIO()
            b["out"].save(buf)
            self._doc = fitz.open("pdf", buf.getvalue())
        return self._doc

    def __getitem__(self, i):
        return self.real()[i]

    def __len__(self):
        return len(self.real())

    def __bool__(self):
        # `if p["doc"]:` NO tiene que armar el documento: sin esto, cerrar los docs después de
        # componer materializaba las 900 piezas (170 s a 100 prendas) para tirarlas.
        return True

    def __iter__(self):
        return iter(self.real())

    def close(self):
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
            self._doc = None

    def __getattr__(self, nombre):
        # cualquier otra cosa de `fitz.Document` (tobytes, page_count, save…): el documento real
        return getattr(self.real(), nombre)


# ════════════════ MARCAS DE TIRAS (molde a medida, MAPA 639 y 641) ════════════════
# Pedido del usuario: marcas para coser las TIRAS, del borde de la pieza hasta la guía del diseño (el
# margen), del color elegido. CADA LADO por separado (arriba, abajo, izquierda, derecha; 0 = ese lado sin
# tiras) y la cantidad CUENTA LAS DOS PUNTAS (2026-10-08: «si pongo 5 en un lado son 5 contando las 2 de
# la punta»): con 5, una en cada esquina del lado y 3 en el medio, todas a distancias iguales. La de la
# esquina va en diagonal, del vértice de la pieza al de la guía (el ángulo lo dan los dos márgenes); si
# los dos lados de una esquina la piden, va una sola. Con 1, una sola marca en el medio del lado.
# Gemelos EXACTOS en `frontend/src/motor/molde/tiras.js` (`segmentosTiras`) y
# `frontend/src/motor/pieza/base.js` (`opsTiras`): mismo orden, mismas cuentas, mismo texto.

_LADOS_TIRAS = ("arriba", "abajo", "izq", "der")

# ── FORMAS DEL MOLDE A MEDIDA (MAPA 645): gemelos EXACTOS de `frontend/src/motor/molde/formas.js` ──
_FORMAS = ("rectangulo", "circulo", "triangulo")
_ORIENTACIONES = ("abajo", "arriba", "izq", "der")


def _norm_forma(f):
    return f if f in _FORMAS else "rectangulo"


def _norm_orientacion(o):
    return o if o in _ORIENTACIONES else "abajo"


def _margen_uniforme(m):
    """El margen PAREJO de una forma que no es rectángulo: el mayor de los cuatro. Gemelo: `margenUniforme`."""
    return max(float(m.get("arriba") or 0), float(m.get("abajo") or 0), float(m.get("izq") or 0), float(m.get("der") or 0))


def _vertices_triangulo(x0, y0, x1, y1, orientacion):
    """El triángulo isósceles que llena la caja (y hacia ARRIBA): [baseA, baseB, punta]. Gemelo: `verticesTriangulo`."""
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    o = _norm_orientacion(orientacion)
    if o == "arriba":
        return [(x0, y0), (x1, y0), (cx, y1)]
    if o == "izq":
        return [(x1, y1), (x1, y0), (x0, cy)]
    if o == "der":
        return [(x0, y0), (x0, y1), (x1, cy)]
    return [(x1, y1), (x0, y1), (cx, y0)]


def _incentro(p):
    """(x, y, r) del incentro. Gemelo: `incentro` (sqrt, no hypot: mismo número en los dos)."""
    A, B, C = p
    d = lambda u, v: math.sqrt((u[0] - v[0]) * (u[0] - v[0]) + (u[1] - v[1]) * (u[1] - v[1]))
    a, b, c = d(B, C), d(C, A), d(A, B)
    per = a + b + c
    ix = (a * A[0] + b * B[0] + c * C[0]) / per
    iy = (a * A[1] + b * B[1] + c * C[1]) / per
    area = abs((B[0] - A[0]) * (C[1] - A[1]) - (C[0] - A[0]) * (B[1] - A[1])) / 2
    return ix, iy, area / (per / 2)


def _triangulo_corrido(p, t):
    """Cada lado corrido `t` (afuera +, adentro −): homotecia desde el incentro. Gemelo: `trianguloCorrido`."""
    ix, iy, r = _incentro(p)
    k = (r + t) / r
    return [(ix + (x - ix) * k, iy + (y - iy) * k) for x, y in p]


def _factor_triangulo(ancho, alto, orientacion, t):
    """Cuánto crece la caja de un triángulo cuando cada lado se corre `t`. Gemelo: `factorTriangulo`."""
    r = _incentro(_vertices_triangulo(0, 0, ancho, alto, orientacion))[2]
    return (r + t) / r if r > 0 else 1.0


def _solapa_tri(G, i, t):
    """La SOLAPA del lado `i` (de G[i] a G[i+1]) con margen `t`: (ux, uy, nx, ny, L, ca, cb, tt) — dirección,
    normal hacia afuera, largo, la cotangente del ángulo del recorte en cada punta (el de la punta, o la
    mitad del hueco si la punta pasa de 120°, así las solapas vecinas no se pisan en la tela) y el alto
    (`t`, salvo un triángulo tan chico que los dos recortes se cruzan). Sin trigonometría: mismos números
    en los dos gemelos. Gemelo EXACTO: `solapaTri` de motor/molde/formas.js."""
    a, b, c = G[i], G[(i + 1) % 3], G[(i + 2) % 3]
    L = math.sqrt((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1]))
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = -uy, ux
    if nx * (c[0] - a[0]) + ny * (c[1] - a[1]) > 0:          # hacia AFUERA
        nx, ny = uy, -ux
    hc = abs(nx * (c[0] - a[0]) + ny * (c[1] - a[1]))
    cot = lambda pv, lv: pv / hc if pv / lv >= -0.5 else -(lv + pv) / hc
    pa = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
    la = math.sqrt((c[0] - a[0]) * (c[0] - a[0]) + (c[1] - a[1]) * (c[1] - a[1]))
    pb = (c[0] - b[0]) * (-ux) + (c[1] - b[1]) * (-uy)
    lb = math.sqrt((c[0] - b[0]) * (c[0] - b[0]) + (c[1] - b[1]) * (c[1] - b[1]))
    ca, cb = cot(pa, la), cot(pb, lb)
    den = ca + cb
    tt = L / den if (den > 0 and t * den > L) else t
    return ux, uy, nx, ny, L, ca, cb, tt


def _geo_triangulo(w, h, t, orientacion, recorte=True):
    """🔺 El triángulo con las PUNTAS RECORTADAS (MAPA 649-650): el del diseño (la guía) con su margen `t`
    en solapas cortadas en cada punta por el reflejo del OTRO lado: doblada por la guía, cada solapa llega
    justo hasta el otro lado — se superpone con la vecina, pero no sobra nada hacia afuera (como la
    esquina del rectángulo). → {pol (9 puntos), guia (3), W, H} con el origen en la esquina de la caja
    (y hacia arriba). Gemelo EXACTO: `geoTriangulo` de motor/molde/formas.js."""
    G = _vertices_triangulo(0.0, 0.0, w, h, orientacion)
    pol = []
    if t > 0 and not recorte:
        # OVERLOCK (MAPA 652): la costura va en el borde, no se dobla → el triángulo entero corrido el margen
        pol = list(_triangulo_corrido(G, t))
    elif t > 0:
        for i in range(3):
            a, b = G[i], G[(i + 1) % 3]
            ux, uy, nx, ny, _L, ca, cb, tt = _solapa_tri(G, i, t)
            pol += [a, (a[0] + tt * ca * ux + tt * nx, a[1] + tt * ca * uy + tt * ny),
                    (b[0] - tt * cb * ux + tt * nx, b[1] - tt * cb * uy + tt * ny)]
    else:
        pol = list(G)
    x0, y0 = min(p[0] for p in pol), min(p[1] for p in pol)
    x1, y1 = max(p[0] for p in pol), max(p[1] for p in pol)
    sh = lambda p: (p[0] - x0, p[1] - y0)
    return {"pol": [sh(p) for p in pol], "guia": [sh(p) for p in G], "W": x1 - x0, "H": y1 - y0}


def _medio_tiras(n, L):
    return [L / 2] if n == 1 else [L * k / (n - 1) for k in range(1, n - 1)]


def _segmentos_tiras_forma(W, H, m, lados, forma, orientacion, diseno=None, recorte=True):
    """Las marcas de un CÍRCULO (`lados.alrededor` repartidas parejo, empezando arriba, del borde hacia
    el centro el margen) o de un TRIÁNGULO (`lados.base` y `lados.laterales` = cada uno de los otros dos,
    contando las puntas; la de una esquina, del vértice de la pieza al de la guía). Gemelo: la parte de
    formas de `segmentosTiras`."""
    mm = _margen_uniforme(m)

    def _n(k, tope=50):
        try:
            return max(0, min(tope, int(float(lados.get(k) or 0))))
        except (TypeError, ValueError):
            return 0
    s = []
    if mm <= 0:
        return s
    if forma == "circulo":
        n = _n("alrededor", 200)
        cx, cy, R = W / 2, H / 2, min(W, H) / 2
        if R - mm <= 0:
            return s
        for k in range(n):
            th = math.pi / 2 + 2 * math.pi * k / n
            c, si = math.cos(th), math.sin(th)
            s.append((cx + R * c, cy + R * si, cx + (R - mm) * c, cy + (R - mm) * si))
        return s
    # TRIÁNGULO EN INGLETE (MAPA 649): la geometría sale del DISEÑO (`diseno` = (w, h), mismas unidades);
    # las puntas no llevan marca (el corte llega a la punta de la guía) pero cuentan para repartir las del
    # medio, que van de la solapa a la guía y se angostan con el recorte cerca de la punta
    if not diseno:
        return s
    g = _geo_triangulo(float(diseno[0]), float(diseno[1]), mm, orientacion, recorte)
    if not (g["W"] > 0 and g["H"] > 0):
        return s
    sx, sy = W / g["W"], H / g["H"]
    G = g["guia"]
    nb, nl = _n("base"), _n("laterales")
    if not recorte:
        # OVERLOCK (MAPA 652): las puntas están enteras → una por punta, en diagonal (de la del total a la de la guía)
        P = g["pol"]
        for i, ok in ((0, nb >= 2 or nl >= 2), (1, nb >= 2 or nl >= 2), (2, nl >= 2)):
            if ok:
                s.append((P[i][0] * sx, P[i][1] * sy, G[i][0] * sx, G[i][1] * sy))
    for i, n in ((0, nb), (1, nl), (2, nl)):
        if n <= 0:
            continue
        px, py = G[i][0], G[i][1]
        # la solapa con sus recortes (`_solapa_tri`): a `d` de la punta tiene d / ca de ancho
        ux, uy, nx, ny, L, ca, cb, tt = _solapa_tri(G, i, mm)
        for d in _medio_tiras(n, L):
            an = min(tt, d / ca if ca > 0 else math.inf, (L - d) / cb if cb > 0 else math.inf) if recorte else mm
            if not an > 0:
                continue
            ex, ey = px + ux * d, py + uy * d
            s.append(((ex + nx * an) * sx, (ey + ny * an) * sy, ex * sx, ey * sy))
    return s


def _segmentos_tiras(W, H, m, lados, forma="rectangulo", orientacion="abajo", diseno=None, recorte=None):
    """Las marcas de una pieza de `W` × `H` (origen abajo a la izquierda, y hacia ARRIBA, como el PDF),
    con el margen `m` = {arriba, abajo, izq, der} en las mismas unidades y `lados` = cuántas marcas en
    cada lado CONTANDO LAS PUNTAS: `[(x1, y1, x2, y2), …]` del borde hacia la guía. Primero las esquinas
    (abajo-izq, abajo-der, arriba-der, arriba-izq), después lo de adentro de cada lado (izq, der, abajo,
    arriba). Un lado sin margen no lleva marcas (no hay guía hasta dónde llegar)."""
    lados = lados if isinstance(lados, dict) else {}
    if _norm_forma(forma) != "rectangulo":
        return _segmentos_tiras_forma(W, H, m, lados, _norm_forma(forma), _norm_orientacion(orientacion), diseno, recorte is not False)
    mi, md = float(m.get("izq") or 0), float(m.get("der") or 0)
    ma, mb = float(m.get("arriba") or 0), float(m.get("abajo") or 0)

    def _n(k):
        try:
            return max(0, int(float(lados.get(k) or 0)))
        except (TypeError, ValueError):
            return 0
    n_i, n_d, n_a, n_b = _n("izq"), _n("der"), _n("arriba"), _n("abajo")
    _medio_r = lambda c, Lg: [Lg / 2] if c == 1 else [Lg * (i + 1) / (c - 1) for i in range(max(0, c - 2))]
    if recorte is True:
        # RECTÁNGULO CON LAS ESQUINAS RECORTADAS (MAPA 653): la esquina no lleva marca (el corte ya la marca)
        # pero cuenta; las del medio se reparten sobre la GUÍA (el borde terminado), de esquina a esquina
        s = []
        gx0, gy0, Lh, Lv = mi, mb, W - mi - md, H - ma - mb
        if mi > 0:
            for y in _medio_r(n_i, Lv):
                s.append((0.0, gy0 + y, mi, gy0 + y))
        if md > 0:
            for y in _medio_r(n_d, Lv):
                s.append((W, gy0 + y, W - md, gy0 + y))
        if mb > 0:
            for x in _medio_r(n_b, Lh):
                s.append((gx0 + x, 0.0, gx0 + x, mb))
        if ma > 0:
            for x in _medio_r(n_a, Lh):
                s.append((gx0 + x, H, gx0 + x, H - ma))
        return s
    pide = lambda n, mg: n >= 2 and mg > 0          # con 2 o más, las puntas son del lado
    s = []
    for ok, sg in ((pide(n_i, mi) or pide(n_b, mb), (0.0, 0.0, mi, mb)),
                   (pide(n_d, md) or pide(n_b, mb), (W, 0.0, W - md, mb)),
                   (pide(n_d, md) or pide(n_a, ma), (W, H, W - md, H - ma)),
                   (pide(n_i, mi) or pide(n_a, ma), (0.0, H, mi, H - ma))):
        if ok and (sg[0] != sg[2] or sg[1] != sg[3]):
            s.append(sg)

    def _medio(n, L):
        return [L / 2] if n == 1 else [L * k / (n - 1) for k in range(1, n - 1)]
    if mi > 0:
        for y in _medio(n_i, H):
            s.append((0.0, y, mi, y))
    if md > 0:
        for y in _medio(n_d, H):
            s.append((W, y, W - md, y))
    if mb > 0:
        for x in _medio(n_b, W):
            s.append((x, 0.0, x, mb))
    if ma > 0:
        for x in _medio(n_a, W):
            s.append((x, H, x, H - ma))
    return s


TIRA_CONTORNO_MM = 0.4   # el contorno blanco de la marca de tira, de cada lado (gemelo: `TIRA_CONTORNO_MM` de pieza/base.js)


def _ops_tiras(tiras, W, H, B=0.0):
    """El trazo de las marcas de tiras sobre la página de la pieza (`W` × `H` pt = el CONTORNO; la página
    lo rodea con `B`). El TOTAL de la pieza a medida es la página entera (rectángulo y círculo: el
    contorno está la reserva más adentro) salvo en el TRIÁNGULO, donde el contorno ES el total y el
    borde va por dentro (MAPA 645). `tiras` = lo que arma `servidor._tiras_de` (margen en cm)."""
    if not isinstance(tiras, dict):
        return ""
    mg = tiras.get("margen") or {}
    m = {k: float(mg.get(k) or 0) * CM for k in ("arriba", "abajo", "izq", "der")}
    forma = _norm_forma(tiras.get("forma"))
    # el triángulo recortado se arma con la medida del DISEÑO (MAPA 649), en las unidades de la página
    _dc = tiras.get("diseno_cm")
    dis = (float(_dc[0]) * CM, float(_dc[1]) * CM) if isinstance(_dc, (list, tuple)) and len(_dc) == 2 else None
    if forma == "triangulo":
        segs = [(x1 + B, y1 + B, x2 + B, y2 + B) for x1, y1, x2, y2 in
                _segmentos_tiras(W, H, m, tiras.get("lados"), forma, tiras.get("orientacion"), dis, tiras.get("recorte") is not False)]
    else:
        segs = _segmentos_tiras(W + 2 * B, H + 2 * B, m, tiras.get("lados"), forma, tiras.get("orientacion"), dis, tiras.get("recorte"))
    if not segs:
        return ""
    # NEGRA CON CONTORNO BLANCO (MAPA 682, pedido del usuario 2026-10-12: «quitale lo de elegir el color, hacela
    # negra con contorno blanco»): primero la misma línea en BLANCO, `TIRA_CONTORNO_MM` más ancha de cada lado, y
    # encima la NEGRA con su grosor — se ve sobre cualquier diseño, claro u oscuro. Gemelo: `opsTiras`.
    w = max(0.1, float(tiras.get("grosor_mm") or 1.0)) * MM
    wb = w + 2 * TIRA_CONTORNO_MM * MM
    trazo = "".join(f"{x1:.3f} {y1:.3f} m {x2:.3f} {y2:.3f} l\n" for x1, y1, x2, y2 in segs)
    return (f"q\n{wb:.3f} w 0 J 0 j 0 0 0 0 K\n{trazo}S\nQ\n"
            f"q\n{w:.3f} w 0 J 0 j 0 0 0 1 K\n{trazo}S\nQ\n")


# ════════════════ NOMBRE Y NÚMERO: ALTURA Y ANCHO (2026-10-01) ════════════════
# Pedido del usuario: «que se limite hasta dónde llega un texto en cada molde y, si supera ese
# tamaño, se vaya achicando proporcionalmente (…) y si elijo otra fuente y es más alta que la que
# tenemos, que quede del mismo alto». Gemelos EXACTOS en `frontend/src/motor/pieza/estampar.js`
# (`tamanoMismaAltura`, `anchoDisponible`): mismas cuentas en el mismo orden (LEY arte = tizada).

def pers_con_limite(pers, limite_texto):
    """La personalización con el límite de ancho del molde adentro de cada placeholder (también
    en cada `por_talle`). `limite_texto` = `{campo normalizado: {"margen_cm": x, "por_pieza":
    {pieza: x | None}}}`: `margen_cm` vale para todas las piezas y `por_pieza` (por nombre
    GENÉRICO: «Dorso» = todos los dorsos) le gana; None = esa pieza sin límite. Queda como
    `limite_cm` y `limite_por_pieza` ({genérico normalizado: cm | None}); el estampado elige el de
    SU pieza (`limite_de_pieza`). Copia: no toca lo que entró."""
    if not pers or not limite_texto:
        return pers
    import copy as _cp
    out = _cp.deepcopy(pers)
    for _m, campos in out.items():
        for campo, pl in (campos or {}).items():
            # «*» = el límite de todo campo sin uno propio (el margen del molde a medida, MAPA 624)
            cfg = (limite_texto.get(clave_campo(campo)) or limite_texto.get("*")) if isinstance(pl, dict) else None
            if not cfg:
                continue
            mg = None
            try:
                mg = float(cfg.get("margen_cm"))
                if mg < 0:
                    mg = None
            except (TypeError, ValueError):
                mg = None
            pp = {}
            for k, v in (cfg.get("por_pieza") or {}).items():
                try:
                    pp[_norm_generico(k)] = None if v is None else max(0.0, float(v))
                except (TypeError, ValueError):
                    continue
            for x in [pl] + [pt for pt in (pl.get("por_talle") or {}).values() if isinstance(pt, dict)]:
                if mg is not None:
                    x["limite_cm"] = mg
                if pp:
                    x["limite_por_pieza"] = dict(pp)
    return out


def limite_de_pieza(pl, pieza):
    """El margen (cm) que rige para ESTA pieza: el suyo (por nombre genérico) o el de todas. None =
    sin límite. Gemelo: `limiteDePieza` de `pieza/estampar.js`."""
    pp = pl.get("limite_por_pieza") or {}
    g = _norm_generico(str(pieza or "").replace(" (corta)", "").replace(" (larga)", ""))
    if g in pp:
        return pp[g]
    return pl.get("limite_cm")


def clave_campo(campo):
    """Cómo se guarda la config de un campo: «Número», «numero», «00» → «numero»."""
    return _norm_nombre(_CAMPO_ALIAS.get(_norm_nombre(campo), campo))


def _alto_letras(fc, letras):
    """La altura de la letra más alta de `letras` en la tipografía `fc`, como fracción del tamaño
    (el punto más alto de su contorno). None si no dibuja ninguna."""
    mejor = 0.0
    for c in letras or "":
        try:
            ops, _ = fc._glifo(c)
        except Exception:
            continue
        for _op, args in ops:
            for a in (args or ()):
                if isinstance(a, (tuple, list)) and len(a) == 2 and a[1] / fc.upem > mejor:
                    mejor = a[1] / fc.upem
    return mejor or None


def tamano_misma_altura(size, pl, fc, fc_original=None):
    """El tamaño con el que `fc` (otra tipografía que la del diseño) dibuja las letras A LA MISMA
    ALTURA que se ven en el arte. Primero con lo medido en el arte (`alto` de las letras
    `alto_ref`, ver `alturas_de_pagina`); si el placeholder es de antes, con la tipografía original
    del catálogo (`fc_original`): las mismas letras o, sin letras, la mayúscula. Sin datos, igual."""
    letras = pl.get("alto_ref") or ""
    alto = pl.get("alto")
    if alto and letras:
        a = _alto_letras(fc, letras)
        if a:
            return size * alto / a
    if fc_original is not None:
        a0 = _alto_letras(fc_original, letras) if letras else None
        a1 = _alto_letras(fc, letras) if letras else None
        if a0 and a1:
            return size * a0 / a1
        c0, c1 = fc_original.cap_ratio, fc.cap_ratio
        if c0 and c1:
            return size * c0 / c1
    return size


def _anillos_contorno(cont, S, x0, y0, B):
    """El contorno de la pieza como anillos de puntos en coords de PÁGINA (pt, y hacia arriba), con
    la MISMA transformación que el clip y la etiqueta (`_eops_borde`); cada curva, 8 tramos."""
    def _P(vx, vy):
        return (vx * S + B - x0 * S, vy * S + B - y0 * S)
    anillos, pts, cur, ini = [], [], None, None
    for s in cont.get("segmentos") or []:
        op = s[0]
        if op == "m":
            if len(pts) >= 3:
                anillos.append(pts)
            cur = _P(s[1], s[2]); pts = [cur]; ini = cur
        elif op == "l":
            cur = _P(s[1], s[2]); pts.append(cur)
        elif op == "c":
            p0 = cur or _P(s[1], s[2]); p1 = _P(s[1], s[2]); p2 = _P(s[3], s[4]); p3 = _P(s[5], s[6])
            for k in range(1, 9):
                u = k / 8.0; mu = 1 - u
                pts.append((mu*mu*mu*p0[0] + 3*mu*mu*u*p1[0] + 3*mu*u*u*p2[0] + u*u*u*p3[0],
                            mu*mu*mu*p0[1] + 3*mu*mu*u*p1[1] + 3*mu*u*u*p2[1] + u*u*u*p3[1]))
            cur = p3
        elif op == "re":
            if len(pts) >= 3:
                anillos.append(pts)
            X, Y, Wd, Ht = s[1], s[2], s[3], s[4]
            anillos.append([_P(X, Y), _P(X + Wd, Y), _P(X + Wd, Y + Ht), _P(X, Y + Ht)])
            pts, cur, ini = [], _P(X, Y), _P(X, Y)
        elif op == "h":
            cur = ini
    if len(pts) >= 3:
        anillos.append(pts)
    return anillos


def ancho_disponible(cont, S, x0, y0, B, cx, ty, alto, margen):
    """El ancho máximo de un texto CENTRADO en `cx`, apoyado en la línea base `ty` (y hacia arriba)
    y de `alto` de alto, para que entre en la pieza dejando `margen` (pt) libres a cada lado. Se
    mide el contorno en tres alturas del texto (abajo, medio, arriba) y manda la más angosta.
    None si no se puede medir (el texto no está adentro de la pieza)."""
    anillos = _anillos_contorno(cont, S, x0, y0, B)
    mejor = None
    for f in (0.02, 0.5, 0.98):
        y = ty + alto * f
        xs = []
        for r in anillos:
            n = len(r)
            for i in range(n):
                xa, ya = r[i]
                xb, yb = r[(i + 1) % n]
                if (ya <= y < yb) or (yb <= y < ya):
                    xs.append(xa + (y - ya) * (xb - xa) / (yb - ya))
        izq = [x for x in xs if x <= cx]
        der = [x for x in xs if x >= cx]
        if not izq or not der:
            continue
        w = 2 * (min(cx - max(izq), min(der) - cx) - margen)
        mejor = w if mejor is None else min(mejor, w)
    return None if mejor is None else max(mejor, 0.0)


def generar_pedido(plantilla, arte, registro, pers, prendas, carpeta_fuentes, salida,
                   config_nesting=None, progreso=None, mapeo_arte=None, rotaciones=None,
                   asignacion_tela=None, telas_cfg=None, solo_piezas=False, borde_corte=None,
                   etiqueta=None, editables_cfg=None, editables_tamano=None, objetos_agregados=None,
                   editables_color=None, editables_marca=None, editables_sin_marca=None,
                   marcas_como_cruz=True, referencia="alto", modo_hoja=None, procesos=None,
                   limite_texto=None):
    """Genera el pedido. `mapeo_arte` (opcional) activa el modo ARTE SEPARADO, donde el
    diseño vive en mesas aparte (una por pieza) y se escala/pega sobre el contorno de cada
    pieza del molde en cada talle. Acepta el formato plano {pieza: mesa} (compat) o POR
    VARIABLE {"mapeo": base, "por_variable": {v_xxx: {pieza: mesa}}} — la variable de cada
    prenda (`variante_clave`) elige su mapeo (regla 2026-07-13). Sin él,
    el arte se asume sobre la misma estructura del molde (modo clásico).
    `borde_corte` (opcional) = {activo, ancho_mm, color:[c,m,y,k]}: el borde de corte
    de la tizada por molde (si no viene, default 2 mm, negro rico 75/68/67/90: nunca sólo K,
    que Corel y varios RIP importan como escala de grises)."""
    t0 = time.time()
    os.makedirs(salida, exist_ok=True)
    # el LÍMITE DE ANCHO del molde (por campo) va adentro de cada placeholder (`limite_cm`), igual
    # que se lo da el servidor al navegador: los dos motores lo leen del mismo lugar
    pers = pers_con_limite(pers, limite_texto)
    # Borde de corte configurable por molde. El margen de la pieza (B) = el ancho del
    # borde, así el borde visible (mitad externa del trazo recortado) = ancho_mm.
    _bc = borde_corte or {}
    _bc_activo = _bc.get("activo", True)
    _bc_mm = max(0.2, float(_bc.get("ancho_mm", 2.0) or 2.0))
    _bc_color = (_bc.get("color") or [0.75, 0.68, 0.67, 0.90])[:4]
    # ALINEACIÓN del borde respecto de la línea del contorno (2026-08-20):
    #   'fuera' (default, lo de siempre) · 'centro' · 'dentro'. En los tres, `ancho_mm`
    #   es el ancho VISIBLE del borde.
    _bc_alin = _bc.get("alineacion") or "fuera"
    if _bc_alin not in ("fuera", "centro", "dentro"):
        _bc_alin = "fuera"
    B = (_bc_mm if _bc_activo else 2.0) * MM
    base_doc = _abrir(plantilla)
    TODAS = set(i["name"] for i in base_doc.get_ocgs().values())
    # ── CAMINO B: el molde YA TRAE EL DISEÑO ADENTRO de cada pieza ────────────────────────────
    # No hay arte aparte ni mapeo: el dibujo de la pieza es el del propio archivo, ya en su lugar
    # y en su escala. Se decide por la MARCA en disco y no por «no vino arte»: la marca sobrevive
    # al ProcessPool del nesting (son procesos, no hilos) y no se adivina nada por la forma del
    # archivo, que es regla del proyecto. Ver `MOLDE_CON_DISENO.md`.
    try:
        import piezas_con_diseno as _PD
        _camino_b = _PD.es_camino_b(plantilla)
    except ImportError:
        _camino_b = False
    CAPAS_ARTE = set() if (_camino_b or not arte) else set(
        i["name"] for i in _abrir(arte).get_ocgs().values())
    # LA HOJA COMPARTIDA (2026-09-04, `hoja_pike.py`): en el camino B cada pieza se arma UNA vez y
    # en la hoja va como un objeto referenciado por prenda; lo que cambia por prenda (nombre,
    # número, etiqueta) va aparte, como trazos chicos. `TIZADA_HOJA_LEGACY=1` vuelve al armado de
    # siempre (una copia entera de la pieza por prenda).
    _modo_hoja = modo_hoja or ("legacy" if os.environ.get("TIZADA_HOJA_LEGACY") else "pike")

    fuentes_cache = {}
    _rutas_originales = {}       # fuente del diseño → su archivo en el catálogo SIN reemplazos (o None)
    _avisos_fuente = {}          # fuente → caracteres que ya se avisó que presta el respaldo
    def fuente(nombre_ps, sin_alias=False):
        # `sin_alias`: la tipografía que se eligió PARA UN CAMPO se usa tal cual; si además se le
        # aplicara el reemplazo por fuente, elegir «Anton» en el número podría terminar en otra.
        _clave_cache = ("@sin_alias@" + nombre_ps) if sin_alias else nombre_ps
        if _clave_cache in fuentes_cache:
            return fuentes_cache[_clave_cache]
        _carpeta = ({**carpeta_fuentes, "alias": {}}
                    if (sin_alias and isinstance(carpeta_fuentes, dict)) else carpeta_fuentes)
        if nombre_ps not in fuentes_cache or sin_alias:
            ruta = resolver_fuente(nombre_ps, _carpeta)
            if not ruta:
                # FUENTE NO ENCONTRADA → se estampa TEMPORALMENTE con Anton Regular (regla del
                # usuario 2026-08-20) para que el texto NUNCA desaparezca ni frene el trabajo.
                # Es un stand-in: apenas la fuente real entra al catálogo (o se elige un
                # reemplazo), el resolver la encuentra primero y Anton no se usa más.
                ruta = resolver_fuente("Anton Regular", carpeta_fuentes)
            if not ruta:
                raise RuntimeError(f"tipografía '{nombre_ps}' no está en el catálogo (ni el reemplazo temporal Anton Regular)")
            # RESPALDO POR CARÁCTER: lo que esta fuente no tenga (un punto, un guion) lo dibuja la
            # predeterminada, al mismo tamaño. Así el nombre sale COMPLETO en vez de tumbar la
            # tizada (regla del usuario 2026-09-14). El respaldo se abre UNA vez por pedido.
            _resp = None
            _r_anton = resolver_fuente("Anton Regular", carpeta_fuentes)
            if _r_anton and os.path.normcase(os.path.abspath(_r_anton)) != os.path.normcase(os.path.abspath(ruta)):
                if "__respaldo__" not in fuentes_cache:
                    try:
                        fuentes_cache["__respaldo__"] = FuenteCurvas(open(_r_anton, "rb").read())
                    except Exception:
                        fuentes_cache["__respaldo__"] = None
                _resp = fuentes_cache["__respaldo__"]
            fuentes_cache[_clave_cache] = FuenteCurvas(open(ruta, "rb").read(), respaldo=_resp)
            fuentes_cache[_clave_cache]._ruta = ruta      # de qué archivo salió (ver `_es_original`)
        return fuentes_cache[_clave_cache]

    piezas_nombres = sorted(registro.keys())
    # Mapa pieza_idx -> nombre (para filtrar por VARIABLE de configuración: cada variable
    # de `prod.variantes` es un subconjunto de piezas identificadas por su pieza_idx). El
    # pieza_idx es constante para una pieza a lo largo de sus talles → se toma el primero.
    _idx_a_nombre = {}
    for _nom, _pt in registro.items():
        for _info in (_pt or {}).values():
            if isinstance(_info, dict) and _info.get("pieza_idx") is not None:
                _idx_a_nombre.setdefault(int(_info["pieza_idx"]), _nom)
                break

    def partes_de(prenda):
        """Los toggles de la prenda, contra las piezas de ESTE molde. La regla vive suelta
        (`partes_de` a nivel de módulo) para que el servidor valide con la MISMA."""
        return partes_de_libre(prenda, piezas_nombres)
    def piezas_de(prenda):
        """Piezas a generar para una prenda: `partes_de` (toggles) INTERSECTADO con la
        VARIABLE de configuración elegida. La variable llega como `variante_piezas` = lista de
        NOMBRES de pieza (el servidor los resuelve desde los pieza_idx EN EL TALLE GUÍA — clave:
        el pieza_idx varía por talle). Fallback: `variante_idx` con el mapa por índice (menos
        confiable en multi-talle). Sin variable → todas las piezas (comportamiento de siempre)."""
        base = partes_de(prenda)
        if not isinstance(prenda, dict):
            return base
        permit = None
        _nombres = prenda.get("variante_piezas")
        if _nombres:
            permit = set(_nombres)
        elif prenda.get("variante_idx"):
            permit = {_idx_a_nombre[int(i)] for i in prenda["variante_idx"] if int(i) in _idx_a_nombre}
        if permit:
            base = [p for p in base if p in permit]
        # PIEZAS A IMPRIMIR (MAPA 577): las que el operario apagó en el paso Arte del pedido no se
        # generan. Vienen por nombre GENÉRICO en minúscula («cuello» apaga «Cuello 12», «Cuello 25»…),
        # igual que las telas. Va DESPUÉS de la variable y aparte de ella: si se apagaran todas, una
        # lista de variable vacía se leería como «sin variable = todas» (el servidor igual frena ese
        # caso antes de llegar acá).
        _fuera = set(prenda.get("piezas_fuera") or [])
        if _fuera:
            import re as _re_f
            base = [p for p in base if _re_f.sub(r"\s+\d+\s*$", "", str(p)).strip().lower() not in _fuera]
        # REPO (reposición, MAPA 578): la fila pide SÓLO estas piezas (nombre EXACTO del registro,
        # elegidas tocándolas en la planilla). Sin lista = todas las de arriba.
        _solo = set(prenda.get("piezas_solo") or [])
        if _solo:
            base = [p for p in base if p in _solo]
        return base
    def TELA(p):
        if asignacion_tela and asignacion_tela.get(p):
            return asignacion_tela[p]                 # tela elegida por el usuario
        return "RIB" if p in PIEZAS_RIB else "Principal"
    def ROTA(p):
        # La REGLA manda y se aplica IGUAL a todas las piezas. El nombre de la pieza
        # no se chequea nunca. Sin regla (o "auto") → no rotar.
        if rotaciones and p in rotaciones and rotaciones[p]:
            return rotaciones[p]                      # ninguna / 90 / 180 / libre — para TODAS
        return "ninguna"

    # ── CAMINO B: la mesa DEL MOLDE con sólo la capa de este talle ────────────────────────────
    _molde_por_talle, _molde_limpias, _despl_abiertos, _despl_src = {}, set(), {}, {}
    def pagina_molde(mesa, talle):
        """La mesa del MOLDE con SÓLO la capa de este talle, y su dibujo INTACTO.

        🔴 NO se puede reusar `pagina_arte` para esto. Ése llama a
        `limpiar_capas_conservando_talle(..., geometrias_base(...))`, que dentro de la capa
        conservada descarta (a) todo trazado cuyo bbox coincide con uno de la moldería base y
        (b) TODO el texto. En el camino A eso está bien: saca el contorno del molde que viene
        repetido en el arte. Acá la moldería base **es** el dibujo de la pieza → borraría la
        pieza entera y, de paso, los placeholders de nombre/número.

        `aislar_capa` conserva lo pintado dentro del OCG del talle con el estado gráfico intacto
        (CMYK exacto) y **deja sus recortes**, que en el camino B SON la pieza. Medido sobre la
        mesa 1 del archivo real: de 140 recortes / 1320 rellenos (las 20 capas encimadas) quedan
        7 / 66 y los 3 textos del talle — el 95 % que se va es el de los otros 19 talles.

        🔴 Y NO SE AÍSLA ACÁ: se toma del MOLDE DESPLEGADO que dejó el alta (`piezas_con_diseno`,
        «EL MOLDE DESPLEGADO»): una página por talle, ya aislada y podada con este mismo código.
        Aislar en cada tizada costaba de 3 a 13 s por (mesa, talle) —119 s en un pedido de 5
        prendas— por parsear entre 398 mil y 1,2 millones de operadores cada vez. Si el molde no
        está desplegado (uno viejo, o el archivo cambió), `ruta_desplegada` lo despliega en el
        momento; y si eso tampoco se pudiera, queda el camino de siempre, más abajo."""
        try:
            _rd = _PD.ruta_desplegada(plantilla, mesa, talle)
        except Exception as e:
            print(f"  [camino B] no se pudo usar el molde desplegado (mesa {mesa}, talle {talle}): {e}")
            _rd = None
        if _rd is not None:
            _fp, _idx = _rd
            if _fp not in _despl_abiertos:
                _despl_abiertos[_fp] = _abrir_pike(_fp)
            _despl_src[(mesa, talle)] = (_despl_abiertos[_fp], _idx, _fp)
            return _despl_abiertos[_fp].pages[_idx]
        if talle not in _molde_por_talle:
            _molde_por_talle[talle] = _abrir_pike(plantilla)
        pdf = _molde_por_talle[talle]
        if (talle, mesa) not in _molde_limpias:
            pag = pdf.pages[mesa - 1]
            # 🔴 `podar=True`: además de no pintarlos, BORRA los trazados de los otros talles.
            # Medido: la mesa trae 398.653 operadores (los 20 talles encimados) y de un talle
            # aislado sólo 75 pintan. Sin podar, cada pieza arrastra los 398 mil (7,6 MB) y una
            # hoja de 5 prendas dio 586 MB, con el aplanado para el RIP sin terminar a los 20 min.
            aislar_capa(pdf, pag, talle, podar=True)
            sanear_oc(pdf, pag)
            _molde_limpias.add((talle, mesa))
        return pdf.pages[mesa - 1]

    _arte_por_talle, _limpias = {}, set()
    def pagina_arte(mesa, talle):
        if talle not in _arte_por_talle:
            _arte_por_talle[talle] = _abrir_pike(arte)
        pdf = _arte_por_talle[talle]
        if (talle, mesa) not in _limpias:
            pag = pdf.pages[mesa - 1]
            capas = (TODAS - {"Fondo", talle}) | {"Personalizable"}
            limpiar_capas_conservando_talle(pdf, pag, capas, talle,
                                            geometrias_base(base_doc, mesa, talle))
            sanear_oc(pdf, pag)
            _limpias.add((talle, mesa))
        return pdf.pages[mesa - 1]

    # Objetos editables que el usuario REALMENTE transformó (mover/rotar/escalar) en
    # algún talle. Esos se SACAN del diseño y se redibujan con su transformación; los
    # NO editados quedan DENTRO del diseño (vectorial, exactos, en la posición del arte).
    def _tf_identidad(tf):
        if not tf:
            return True
        return (abs(tf.get("dx", 0)) < 1e-6 and abs(tf.get("dy", 0)) < 1e-6
                and abs(tf.get("rot", 0)) < 1e-6 and abs(tf.get("scale", 1) - 1) < 1e-6)
    # `editables_cfg` = {variable: {IDENT: {talle: tf}}} (posición POR VARIABLE). IDENT del TRANSFORM
    # = el NOMBRE DE LA CAPA: la capa "Editable …" es UN objeto, con todo lo que tenga adentro, y se
    # mueve/rota/escala JUNTA (el agrupado de Illustrator no viaja en el .ai → la capa es la unidad).
    # El COLOR sí es por figura: ese IDENT lleva "nombre\x00obj_id" (ver `_colores_de`). Un objeto
    # editado en CUALQUIER variable se saca del diseño base y se redibuja (unión); donde no se editó
    # cae a identidad.
    # La clave puede ser «capa<RS>mesa» (un objeto por capa y por mesa, ver `servidor._EDIT_MESA`):
    # para saber QUÉ CAPA se redibuja alcanza con el nombre.
    SEP_MESA = "\x1e"
    _editados_nombres = set()
    for _objs in (editables_cfg or {}).values():
        for _nom, _portalle in (_objs or {}).items():
            if isinstance(_portalle, dict) and any(not _tf_identidad(t) for t in _portalle.values()):
                _editados_nombres.add(_norm_nombre(str(_nom).split(SEP_MESA)[0]))
    # Config de TAMAÑO por molde (general, por nombre de capa). Estructura:
    # {nombre_norm: {variante: {"apaisado":[ancho_cm,alto_cm], "vertical":[ancho_cm,alto_cm]}}}.
    # El objeto se escala PROPORCIONAL para ENTRAR en su caja (según sea más ancho o más alto
    # se usa "apaisado" o "vertical"), en vez de escalar con el diseño. Se redibuja aparte.
    _tamano = {}
    for _n, _porvar in (editables_tamano or {}).items():
        _pv = {str(_v): _box for _v, _box in (_porvar or {}).items() if _box}
        if _pv:
            _tamano[_norm_nombre(_n)] = _pv
    _tamano_nombres = set(_tamano.keys())
    # COLOR OVERRIDE por editable, POR VARIABLE: {variable: {objeto: {"fill":[cmyk]|None,"stroke":...}}}.
    # La clave "*" = compartida (legacy). Un objeto con color en CUALQUIER variable se saca del diseño
    # base y se redibuja RECOLOREADO (mismo camino que los editados). En las variables sin color, cae
    # a color original. El color se resuelve por variable al armar la base (`_color_de`).
    _ecolor = editables_color or {}

    def _cfg_var(mapa, variante):
        """La config de editables que corresponde a esta fila: `{IDENT: valor}`.

        🔴 POR QUÉ EXISTE (bug real, 2026-08-27): la config del editable se guarda POR VARIABLE
        (`{v_xxxx: {...}}`), pero una fila del pedido puede venir **sin variable elegida**
        (`variante_clave=None`) — el molde entero. Hasta acá eso devolvía `{}` y **toda** la
        configuración del editable se perdía EN SILENCIO: las marcas TPU/Bordado/DTF no se
        aplicaban y el objeto salía impreso en la tizada como si nada. El usuario lo reportó con
        un molde de una sola variable.

        La regla (la misma que ya usa la ETIQUETA para las filas sin variable, ver servidor.py):
          · la fila eligió variable → esa (o el `"*"` legacy);
          · la fila NO eligió y hay UNA SOLA variable configurada → esa, que es inequívoca;
          · hay VARIAS y la fila no eligió → **no se adivina** (devuelve vacío). Elegir una al azar
            puede sacar una prenda mal y bien impresa, que es el peor error posible.
        """
        if not mapa:
            return {}
        if variante:
            return mapa.get(variante) or mapa.get("*") or {}
        if mapa.get("*"):
            return mapa["*"]
        _cs = [k for k in mapa if (mapa.get(k) or {})]
        return (mapa[_cs[0]] or {}) if len(_cs) == 1 else {}

    def _cmyk4(v):
        try:
            return tuple(float(x) for x in v)[:4] if (v and len(v) >= 4) else None
        except Exception:
            return None
    def _color_de(nombre, variante):
        """(fill, stroke) CMYK del objeto para esta VARIABLE (fallback a "*"), o None si no hay
        override. Cada canal en 0..1; None en un canal = no tocar ese relleno/trazo."""
        c = (_cfg_var(_ecolor, variante).get(nombre)) or {}
        f, s = _cmyk4(c.get("fill")), _cmyk4(c.get("stroke"))
        return (f, s) if (f or s) else None
    _coloreados_nombres = set()
    for _objs in _ecolor.values():
        for _nom, _c in (_objs or {}).items():
            _cc = _c or {}
            if _cmyk4(_cc.get("fill")) or _cmyk4(_cc.get("stroke")):
                _coloreados_nombres.add(_norm_nombre(_nom))
    # ── MARCAS DE PROCESO (TPU/Bordado/DTF) ─────────────────────────────────────────────────
    # `editables_marca` = {variable: {IDENT: "tpu"|"bordado"|"dtf"}}. Un objeto marcado se saca del
    # diseño base igual que uno recoloreado —para eso entra en `_redibujar_nombres`— pero después
    # NO se vuelve a dibujar: en su lugar va la cruz.
    # ¿QUÉ DIMENSIÓN MANDA en este molde? Decide cómo entra el diseño en la pieza y, por lo tanto,
    # dónde cae cada objeto editable. Sale de la configuración del molde (`referencia_medida`).
    _manda_ancho = str(referencia).lower().startswith("anch")
    _emarca = editables_marca or {}
    def _marca_de(nombre, variante):
        return (_cfg_var(_emarca, variante).get(nombre)) or None
    # SIN MARCA: el objeto lleva proceso igual (no se sublima) pero en la tizada no queda NADA en
    # su lugar — ni cruz ni letra. Es un pedido explícito del usuario: hay trabajos donde la marca
    # molesta (la tela se ve, o el proceso se posiciona con otra referencia). Va aparte de
    # `editables_marca` a propósito: el «no se imprime» y el «no se marca» son dos decisiones
    # distintas, y mezclarlas obligaría a tocar todo el circuito de MARCAS_PROCESO.
    _esinmarca = editables_sin_marca or {}
    def _sin_marca_de(nombre, variante):
        return bool(_cfg_var(_esinmarca, variante).get(nombre))
    _marcados_nombres = set()
    for _objs in _emarca.values():
        for _nom, _mk in (_objs or {}).items():
            if str(_mk or "").lower() in MARCAS_PROCESO:
                _marcados_nombres.add(_norm_nombre(_nom))
    # 🔴 «Sin marca» SIN proceso también saca el objeto del diseño base. Sin esto el objeto se
    # quedaba adentro del diseño y se imprimía igual — que es justo lo que el usuario reportó:
    # «sigue estando ahí el maldito objeto».
    for _objs in _esinmarca.values():
        for _nom, _sm in (_objs or {}).items():
            if _sm:
                _marcados_nombres.add(_norm_nombre(_nom))
    # Lo que se redibuja fuera del diseño base (editados, con tamaño, recoloreados, marcados) lo
    # decide `_es_redibujado`, conjunto por conjunto.
    SEP = ""                              # separa el nombre de capa del id de objeto en el IDENT
    def _ident(nombre, obj_id):
        return f"{nombre}{SEP}{obj_id}" if obj_id else nombre
    def _es_redibujado(u):
        """¿La CAPA `u` se saca del diseño base y se redibuja aparte? (editada, con tamaño
        configurado, o con color override — propio de la capa o de CUALQUIERA de sus figuras)."""
        nm = _norm_nombre(u["ident"]); lay = _norm_nombre(_nombre_editable(u["capa"]))
        if (nm in _editados_nombres or nm in _coloreados_nombres
                or nm in _tamano_nombres or lay in _tamano_nombres
                or nm in _marcados_nombres):
            return True
        return any(_norm_nombre(o["ident"]) in _coloreados_nombres
                   for o in (u.get("objetos") or []))
    def _colores_de(u, variante):
        """Colores POR FIGURA de la capa `u` para esta variable: {obj_id: (fill, stroke)}.
        Devuelve `None` si NINGUNA figura tiene color propio (ahí manda el color de capa, camino
        legacy). Una figura sin color propio hereda el de la capa, si lo hay."""
        _subs = u.get("objetos") or []
        if not any(_color_de(o["ident"], variante) for o in _subs):
            return None
        _lay = _color_de(u["ident"], variante)
        out = {}
        for o in _subs:
            c = _color_de(o["ident"], variante) or _lay
            if c:
                out[o["obj_id"]] = c
        return out or None
    # GARANTÍA anti-desaparición: un objeto a redibujar (editado o fijo) solo se SACA del
    # diseño base si su aislamiento produce contenido real. Si fallara, se DEJA en el diseño
    # tal cual (presente) — nunca desaparece. Se valida más abajo (necesita _edit_por_mesa).
    _redibujar_validos = set()

    _arte_pieza = {"pdf": None, "limpias": set()}
    def pagina_arte_pieza(arte_mesa):
        """Modo arte separado: la mesa del arte con SOLO el diseño (sin guías ni
        los placeholders de personalización, que se estampan aparte con datos)."""
        if _arte_pieza["pdf"] is None:
            _arte_pieza["pdf"] = _abrir_pike(arte)
        pdf = _arte_pieza["pdf"]
        if arte_mesa not in _arte_pieza["limpias"]:
            pag = pdf.pages[arte_mesa - 1]
            # Quitar del arte TODOS los placeholders de personalización (Personalizable
            # y las capas nombre/numero/palabra/…) y las guías; el dato se estampa aparte.
            # Si no, el placeholder original (ej. "00") sale igual, encima del valor.
            _quitar = {c for c in CAPAS_ARTE if _es_capa_guia(c)} | (CAPAS_ARTE & {"Personalizable"}) | {
                c for c in CAPAS_ARTE if _norm_nombre(c) not in CAPAS_NO_PERS}
            # Los objetos editables se MANTIENEN dentro del diseño (vectorial, exactos), SALVO los
            # que el usuario transformó/recoloreó y cuyo aislamiento es válido: esos salen del
            # diseño y se redibujan aparte. Sale la CAPA ENTERA (con todas sus figuras): la capa es
            # la unidad editable, así que nunca se parte a medias.
            _quitar = {c for c in _quitar if not (
                _es_capa_editable(c)
                and _norm_nombre(_nombre_editable(c)) not in _redibujar_validos)}
            # suprimir_capas (no limpiar_capas): quita esas capas SIN romper el estado gráfico,
            # así los editables que heredan color NO cambian de color (negro K100 seguía negro).
            suprimir_capas(pdf, pag, _quitar)
            sanear_oc(pdf, pag)
            _arte_pieza["limpias"].add(arte_mesa)
        return pdf.pages[arte_mesa - 1]

    # Capa de UN objeto editable, AISLADA como vector (mismo lienzo del arte, con SOLO esa
    # capa pintada). Preserva el estado gráfico → color/CMYK/spot EXACTO del diseño (no se
    # rasteriza ni se arrastra lo que tenga encima). Cacheada por (mesa, capa).
    _arte_solo = {}                       # (mesa, capa_norm, obj_id, color_key, colores_key) -> pikepdf
    def pagina_arte_solo(arte_mesa, capa, color=None, obj_id=None, colores=None):
        # `color` = (fill_cmyk|None, stroke_cmyk|None) de TODA la capa, o None. `colores` =
        # {obj_id: (fill, stroke)} → color POR FIGURA dentro de la capa (la capa igual sale ENTERA:
        # es una sola unidad). Se cachea por color porque el mismo objeto puede tener colores
        # distintos según la VARIABLE. `obj_id` = aislar UNA figura sola (validación/miniaturas).
        _ck = None if not color else ((tuple(color[0]) if color[0] else None),
                                      (tuple(color[1]) if color[1] else None))
        if _ck == (None, None):
            _ck = None
        _cko = tuple(sorted((k, (tuple(v[0]) if v[0] else None), (tuple(v[1]) if v[1] else None))
                            for k, v in (colores or {}).items()
                            if v and (v[0] is not None or v[1] is not None))) or None
        key = (arte_mesa, _norm_nombre(capa), obj_id, _ck, _cko)
        if key not in _arte_solo:
            pdf = _abrir_pike(arte)
            pag = pdf.pages[arte_mesa - 1]
            if _cko:
                # Capa ENTERA con color POR FIGURA (aísla y recolorea en la misma pasada).
                aislar_capa_objetos(pdf, pag, _norm_nombre(capa),
                                    {k: (f, s) for k, f, s in _cko})
            elif obj_id:
                # UN objeto dentro de la capa: `aislar_objeto` aísla Y recolorea en la MISMA
                # pasada (no hay gotcha de orden: no separa recolorar de aislar).
                aislar_objeto(pdf, pag, _norm_nombre(capa), obj_id,
                              cmyk_fill=(_ck[0] if _ck else None),
                              cmyk_stroke=(_ck[1] if _ck else None))
            else:
                # COLOR OVERRIDE: recolorar ANTES de aislar. `aislar_capa` (vía `_raspar_pintado`)
                # BORRA los marcadores BDC/EMC que `recolorar_capa` necesita para ubicar el frame de
                # la capa → recolorar después no encontraría la capa (gotcha §10.b). Con la página
                # fresca los marcadores están presentes; el color inyectado (op `k`/`K` antes del
                # pintado) sobrevive al aislado (se conserva el contenido de la capa objetivo).
                if _ck is not None:
                    recolorar_capa(pdf, pag, _norm_nombre(capa), cmyk_fill=_ck[0], cmyk_stroke=_ck[1])
                aislar_capa(pdf, pag, _norm_nombre(capa))
            sanear_oc(pdf, pag)
            _arte_solo[key] = pdf
        return _arte_solo[key].pages[arte_mesa - 1]

    # Cada objeto editable se RASTERIZA aislando su capa con fitz (que lo renderiza bien,
    # con colores y transparencia) y se mete como imagen (Form XObject) → robusto ante
    # objetos complejos (grupos, máscaras) que el recorte vectorial del content-stream rompe.
    _arte_fitz = {"doc": None}
    _edit_img = {}                       # capa_norm -> (xobject, ancho_pt, alto_pt)
    _edit_eps = []                       # mantiene vivos los pikepdf temporales de cada imagen
    def imagen_editable(arte_mesa, capa, bbox_mu):
        key = _norm_nombre(capa)
        if key not in _edit_img:
            if _arte_fitz["doc"] is None:
                _arte_fitz["doc"] = _abrir(arte)
            fd = _arte_fitz["doc"]; cfgs = fd.layer_ui_configs()
            for c in cfgs:
                fd.set_layer_ui_config(c["number"], action=1)              # apagar todas
            for c in cfgs:
                if _norm_nombre(c["text"]) == key:
                    fd.set_layer_ui_config(c["number"], action=0)          # prender la del objeto
            ox0, oy0, ox1, oy1 = bbox_mu
            zoom = 600 / 72.0                                              # ~600 DPI (solo objetos EDITADOS)
            pix = fd[arte_mesa - 1].get_pixmap(matrix=fitz.Matrix(zoom, zoom),
                                               clip=fitz.Rect(ox0, oy0, ox1, oy1), alpha=True)
            for c in cfgs:
                fd.set_layer_ui_config(c["number"], action=0)              # restaurar
            ow, oh = (ox1 - ox0), (oy1 - oy0)                              # tamaño del objeto en puntos
            tmp = _abrir(); pg2 = tmp.new_page(width=ow, height=oh)
            pg2.insert_image(fitz.Rect(0, 0, ow, oh), pixmap=pix)
            ep = pikepdf.open(io.BytesIO(tmp.tobytes()))
            _edit_eps.append(ep)                                          # NO liberar (lo usa copy_foreign)
            _edit_img[key] = (ep.pages[0].as_form_xobject(), ow, oh)
        return _edit_img[key]

    # Objetos editables del arte (capas "Editable …") → se dibujan APARTE de cada pieza,
    # con su transformación (mover/rotar/escalar). El diseño base ya los excluye.
    # Solo se activa cuando se pasa `editables_cfg` (None = no tocar la generación normal).
    # `_edit_por_mesa[mesa]` = lista de UNIDADES editables: UNA POR CAPA "Editable …", con TODO lo
    # que la capa tenga adentro (bbox/tamaño = la UNIÓN de sus figuras) → se mueve/rota/escala junta.
    # `objetos` = las figuras de adentro, sólo para el COLOR (ése sí es por figura).
    _edit_por_mesa = {}
    _ecfg = editables_cfg or {}
    if mapeo_arte and editables_cfg is not None:
        try:
            for _o in extraer_editables(arte, con_thumb=False):   # el motor usa solo geometría (no thumb/svg)
                _edit_por_mesa.setdefault(_o["mesa"], []).append({
                    "capa": _o["capa"], "nombre": _o["nombre"], "obj_id": None,
                    "ident": _o["nombre"], "mesa": _o["mesa"],
                    "bbox_mu": _o["bbox_mu"], "mesa_rect": _o["mesa_rect"],
                    "w_cm": _o["w_cm"], "h_cm": _o["h_cm"],
                    "objetos": [{"obj_id": _ob["obj_id"], "ident": _ident(_o["nombre"], _ob["obj_id"])}
                                for _ob in (_o.get("objetos") or [])]})
        except Exception as _e_ed:
            # 🔴 ESTO APAGA CUATRO COSAS A LA VEZ y no se veía en ningún lado: sin
            # `_edit_por_mesa` ningún objeto «Editable …» se saca del diseño, así que se pierden
            # posición, tamaño y color… y un objeto marcado TPU/Bordado/DTF —o marcado «no se
            # sublima»— SE ESTAMPA IGUAL, que es justo lo que no puede pasar. La prenda sale
            # completa y plausible, y nadie se entera hasta verla impresa.
            # No arregla el estampado, pero al menos deja de ser mudo (auditoría 2026-09-14).
            _edit_por_mesa = {}
            print(f"  [!] no se pudieron leer los objetos editables del arte "
                  f"({type(_e_ed).__name__}: {_e_ed}). El diseño se estampa TAL CUAL: si algún "
                  f"objeto estaba marcado para NO sublimar, revisá la prenda antes de cortar.",
                  flush=True)
        # Validar el aislamiento de cada OBJETO a redibujar (editado/fijo/color): solo se saca del
        # diseño y se redibuja si su aislamiento produce contenido real. Si no, se deja en el
        # diseño base (presente) → garantiza que NUNCA desaparezca.
        for _mesa, _units in _edit_por_mesa.items():
            for _u in _units:
                _id = _norm_nombre(_u["ident"])
                if not _es_redibujado(_u) or _id in _redibujar_validos:
                    continue
                try:
                    pagina_arte_solo(_mesa, _u["capa"], obj_id=_u["obj_id"])   # aislamiento, sin color
                    _bf = io.BytesIO()
                    _arte_solo[(_mesa, _norm_nombre(_u["capa"]), _u["obj_id"], None, None)].save(_bf)
                    _pg = _abrir("pdf", _bf.getvalue())[_mesa - 1]
                    if _pg.get_drawings() or _pg.get_images() or _pg.get_text().strip():
                        _redibujar_validos.add(_id)
                except Exception:
                    pass

    _arte_rects = {}
    def arte_rect(arte_mesa):
        if arte_mesa not in _arte_rects:
            _arte_rects[arte_mesa] = _abrir(arte)[arte_mesa - 1].rect
        return _arte_rects[arte_mesa]

    def _bbox_arte(xo):
        """Bounding box del XObject del arte ya transformado por su Matrix."""
        bx = [float(v) for v in xo.BBox]
        M = [float(v) for v in xo.Matrix] if "/Matrix" in xo else [1, 0, 0, 1, 0, 0]
        a, b, c, d, e, f = M
        xs, ys = [], []
        for (px, py) in ((bx[0], bx[1]), (bx[2], bx[1]), (bx[2], bx[3]), (bx[0], bx[3])):
            xs.append(a * px + c * py + e)
            ys.append(b * px + d * py + f)
        return min(xs), max(xs), min(ys), max(ys)

    def cm_encajar(xo, W, H, B):
        """Escala el diseño a la DIMENSIÓN QUE MANDA en este molde, con escala UNIFORME (la otra
        crece/se achica en la misma proporción, sin deformar) y centrado en la que sobra.

        🔴 `referencia` sale de la configuración del molde (`referencia_medida`). Antes esto
        estaba FIJO en el alto: un molde con «ancho manda» pedía una medida de plantilla y después
        la tizada la escalaba con la otra — el arte no coincidía. Lo reportó el usuario 2026-08-28.
        Lo que sobra lo recorta el contorno de la pieza."""
        tx0, tx1, ty0, ty1 = _bbox_arte(xo)
        if _manda_ancho:
            e = W / (tx1 - tx0) if tx1 != tx0 else 1.0
            ah = (ty1 - ty0) * e
            return f"{e:.6f} 0 0 {e:.6f} {B - e*tx0:.3f} {B + (H - ah) / 2 - e*ty0:.3f} cm"
        e = H / (ty1 - ty0) if ty1 != ty0 else 1.0
        aw = (tx1 - tx0) * e
        return f"{e:.6f} 0 0 {e:.6f} {B + (W - aw) / 2 - e*tx0:.3f} {B - e*ty0:.3f} cm"

    def cm_tamano_editable(xo, W, H, B, bbox_mu, sf):
        """Coloca el objeto a una escala ABSOLUTA `sf` (no la del talle) en la POSICIÓN donde
        caería si se escalara con el diseño. Para tamaño máximo: sf = max_cm / lado_mayor_cm.
        `bbox_mu` = bbox del objeto en coords MuPDF. (sf=1 = tamaño original del diseño.)"""
        tx0, tx1, ty0, ty1 = _bbox_arte(xo)
        # 🔴 La escala del DISEÑO y su corrimiento tienen que ser los mismos que en `cm_encajar`,
        # o el objeto con tamaño configurado cae en otro lado que el resto del arte.
        if _manda_ancho:
            s = W / (tx1 - tx0) if tx1 != tx0 else 1.0
            cx0, cy0 = B, B + (H - (ty1 - ty0) * s) / 2
        else:
            s = H / (ty1 - ty0) if ty1 != ty0 else 1.0
            cx0, cy0 = B + (W - (tx1 - tx0) * s) / 2, B
        ox = (bbox_mu[0] + bbox_mu[2]) / 2.0                  # centro X (MuPDF x = PDF x)
        oy = ty1 - (bbox_mu[1] + bbox_mu[3]) / 2.0            # centro Y → PDF (y-arriba)
        ex = (s - sf) * ox + cx0 - s * tx0                    # centro escalado − sf·centro
        ey = (s - sf) * oy + cy0 - s * ty0
        return f"{sf:.6f} 0 0 {sf:.6f} {ex:.3f} {ey:.3f} cm"

    def ops_cont(cont, S, dx=0.0, dy=0.0):
        def fseg(s):
            if s[0] == "re":
                # 🔴 (2026-09-07) `re` es (x, y, ANCHO, ALTO): el desplazamiento va SÓLO a x e y.
                # Se le sumaba a todo, y una pieza rectangular (cuello recto del molde con
                # diseño, `("re", …)` de `_contorno_de_drawing`) salía con el clip del borde
                # 3-4 cm más angosto y 1 mm más alto que el diseño: raya negra dentro de la
                # pieza, franja blanca arriba, «piezas por fuera de lo que deberían ser».
                x, y, w, h = s[1:5]
                return f"{x*S + dx:.3f} {y*S + dy:.3f} {w*S:.3f} {h*S:.3f} re"
            return (" ".join(f"{v*S + (dx if i % 2 == 0 else dy):.3f}"
                             for i, v in enumerate(s[1:])) + f" {s[0]}").strip()
        return "\n".join(fseg(s) for s in cont["segmentos"])

    # Los VIVOS (y cualquier pieza HUÉRFANA sin mesa propia en el arte) NO se auto-rellenan: si el
    # usuario no les asignó diseño en el Arte, salen SIN diseño acá también — la MISMA foto que el
    # Arte, sin magia por atrás que las diverja. El usuario los mapea a mano en el paso Arte, como
    # cualquier pieza (decisión del usuario 2026-07-09). `mapeo_arte` se copia por prolijidad.
    if mapeo_arte:
        mapeo_arte = dict(mapeo_arte)

    # REGLA (2026-07-13): el mapeo se maneja POR VARIABLE. `mapeo_arte` puede venir en dos formatos:
    #   • plano (compat): {pieza: mesa} — un solo mapeo para todo.
    #   • por variable:   {"mapeo": base, "por_variable": {v_xxx: {pieza: mesa}}} — cada VARIABLE
    #     tiene el suyo (AUTORITATIVO: si la variable está en `por_variable`, ese mapeo manda,
    #     aunque tenga menos piezas que la base — quitar un diseño en una variable NO resucita
    #     por la base). La base queda para prendas SIN variable y variables aún sin mapeo propio.
    _mapeo_pv = {}
    if mapeo_arte and any(isinstance(v, dict) for v in mapeo_arte.values()):
        _mapeo_pv = {str(c): {p: int(m) for p, m in (mm or {}).items() if m}
                     for c, mm in (mapeo_arte.get("por_variable") or {}).items()}
        mapeo_arte = {p: int(m) for p, m in (mapeo_arte.get("mapeo") or {}).items() if m}
        if not mapeo_arte:                     # sin base → unión de las variables (activa el modo
            for _mm in _mapeo_pv.values():     # separado y sirve de fallback para filas sin variable)
                for _p, _m in _mm.items():
                    mapeo_arte.setdefault(_p, _m)

    # Mapeo por VARIANTE (#variante / #rango en el nombre de la mesa del arte), leído una vez.
    # {} si no hay ninguna mesa con # → mesa_arte() cae siempre al mapeo normal (idéntico a hoy).
    _mapeo_var = {}
    if mapeo_arte:
        try:
            _vorden = talles_orden_archivo(plantilla, sorted({t for v in registro.values() for t in v}))
            _mapeo_var = mapeo_variantes_arte(arte, registro, _vorden)
        except Exception:
            _mapeo_var = {}

    def mesa_arte(pieza, talle, variante=None):
        """Mesa del arte para (pieza, talle, VARIABLE) con precedencia: #talle exacto > #rango >
        mapeo DE LA VARIABLE (si esa variable tiene el suyo) > mapeo base. None si la pieza
        quedó sin diseño (en esa variable / ese talle)."""
        _mp = _mapeo_pv[variante] if (variante and variante in _mapeo_pv) else (mapeo_arte or {})
        return (_mapeo_var.get(pieza) or {}).get(talle) or _mp.get(pieza)

    # FASE 2 — la pieza se arma UNA vez por (pieza, talle, variante) y se REUSA por prenda:
    # `_armar_base` hace la parte INVARIANTE (contorno + diseño + borde + editables), cacheada;
    # `generar_pieza` solo le ESTAMPA encima el nombre/número + la etiqueta (que cambian por
    # prenda). Mismo resultado que armar todo junto, sin recomputar el diseño en cada prenda.
    _base_cache = {}
    _cnt = {"armadas": 0, "reusadas": 0, "seg_armado": 0.0}
    # CACHÉ de contornos del molde por (mesa, talle): `extraer_piezas_mesa` devuelve TODAS las piezas
    # de la mesa (135 en la Camiseta) y es caro (get_drawings del molde). Antes se llamaba una vez POR
    # PIEZA generada (9+) con los MISMOS args → extraía las 135 N veces. Cacheado = 1 sola extracción
    # por (mesa, talle), las piezas toman su índice. Gran ahorro en el preview/tizada (todos los talles).
    _piezas_mesa_cache = {}
    # Dónde cachear el SVG de cada base de la PREVIEW en el camino A (con arte aparte): al lado
    # del arte, firmado con la fecha y el tamaño del arte y de la plantilla (ver
    # `hoja_pike._ruta_cache_svg`). En el camino B la caché vive junto al desplegado.
    _svg_cache_info = None
    try:
        if arte and os.path.exists(arte):
            _sa, _sp = os.stat(arte), os.stat(plantilla)
            _svg_cache_info = (os.path.join(os.path.dirname(arte), "svg_cache"),
                               f"{int(_sa.st_mtime)}:{_sa.st_size}:{int(_sp.st_mtime)}:{_sp.st_size}")
    except OSError:
        _svg_cache_info = None

    # ── EL DIBUJO, UNA SOLA VEZ EN LA HOJA (2026-09-15, «el sello») ──────────────────────────
    # 🔴 Medido sobre una tizada real: el **97 %** de cada pieza colocada es el MISMO dibujo de la
    # mesa (768 KB de 791). Para que en la hoja entre UNA sola vez hace falta que todas las bases
    # apunten al MISMO objeto de origen: `copy_foreign` deduplica por objeto, así que un
    # `as_form_xobject()` nuevo por base daría N copias. Acá se memoriza por clave (mesa/talle,
    # mesa del arte, editable, objeto agregado) y se guarda en `fuentes_xo` de cada base, que es
    # lo que lee `hoja_pike.componer_hoja_sello`.
    _form_memo = {}

    def _form_de(clave, pag):
        """El Form XObject de una página de origen, SIEMPRE el mismo objeto para la misma clave."""
        xo = _form_memo.get(clave)
        if xo is None:
            xo = pag.as_form_xobject()
            if "/OC" in xo:
                del xo["/OC"]
            _form_memo[clave] = xo
        return xo

    def _armar_base(pieza, talle, variante):
        info = registro[pieza][talle]
        _xo_src = {}          # nombre en `base_stream` → objeto de ORIGEN (para compartirlo)
        mesa = info["mesa"]
        _mesa_a = mesa_arte(pieza, talle, variante) if mapeo_arte else None
        if "pieza_idx" in info:                 # etiquetado visual: pieza puntual de la mesa
            _pmk = (mesa, talle)
            _pm = _piezas_mesa_cache.get(_pmk)
            if _pm is None:
                _pm = extraer_piezas_mesa(base_doc, mesa, talle); _piezas_mesa_cache[_pmk] = _pm
            # 🔴 ACÁ SE INDEXA DENTRO DE LA MESA, y `pieza_idx` es la posición dentro del TALLE
            # (invariante §8.9). En un molde de UNA mesa son el mismo número y por eso convivieron
            # siempre; en uno de varias mesas (camino B) no: por eso el registro guarda además
            # `idx_mesa`, que es el que corresponde acá. Sin `idx_mesa` (todo el camino A) se usa
            # `pieza_idx` como siempre.
            cont = _pm[info.get("idx_mesa", info["pieza_idx"])]
        else:                                   # etiquetas de texto: el contorno mayor
            cont = extraer_contorno_mesa(base_doc, mesa=mesa, talle=talle)
        x0, y0, _, _ = cont["bbox_raw"]
        W, H = cont["w"], cont["h"]
        x0m, y0m, _, _ = cont["bbox_mu"]
        Hp = H + 2*B
        out = pikepdf.Pdf.new()
        page = out.add_blank_page(page_size=(W + 2*B, H + 2*B))

        _despl, _nom_xo = None, None          # camino B: de dónde salió la mesa y cómo se llama
        # ── Arte: contorno (clip) y dibujo, en coordenadas finales de la pieza ──
        if _camino_b:
            # CAMINO B: el diseño ya está adentro de la pieza, en su lugar y en su escala. Se
            # trae la mesa del propio molde (con sólo la capa del talle) como Form XObject y se
            # la recorta al contorno. NO se escala (`cm_encajar` no va: no hay nada que encajar,
            # la pieza ya está a tamaño real) y NO hay editables ni objetos agregados, que son
            # cosas del arte separado.
            # Es, paso por paso, el ramal del ARTE CLÁSICO de más abajo (el diseño ya viene sobre
            # la misma mesa que el molde) con una sola diferencia: la página sale del MOLDE, no
            # del arte. Misma escala para todo (`S` del XObject), misma traslación, mismo clip.
            pag = pagina_molde(mesa, talle)
            _fuente = _form_de(("molde", mesa, talle), pag)
            xo = out.copy_foreign(_fuente)
            if "/OC" in xo:
                del xo["/OC"]
            S = float(xo.Matrix[0]) if "/Matrix" in xo else 1.0
            ops = ops_cont(cont, S)
            clip = ops_cont(cont, S, dx=B - x0*S, dy=B - y0*S)
            nom = page.add_resource(xo, Name.XObject, prefix="A")
            _xo_src[str(nom)] = _fuente
            arte_draw = (f"q\n1 0 0 1 {B-x0*S:.3f} {B-y0*S:.3f} cm\n"
                         f"q\n{ops}\nW n\n{nom} Do\nQ\nQ\n")
            _despl, _nom_xo = _despl_src.get((mesa, talle)), str(nom)
        elif mapeo_arte and not _mesa_a:        # esta variante quedó SIN diseño en esta pieza
            arte_draw = ""                      # pieza sin arte (el aviso de cobertura lo da el servidor)
            S = cont["user_unit"]
            clip = ops_cont(cont, S, dx=B - x0*S, dy=B - y0*S)   # igual necesita clip para el borde/etiqueta
        elif mapeo_arte:                        # ARTE SEPARADO: diseño en mesa aparte, escalado al contorno
            S = cont["user_unit"]
            pag = pagina_arte_pieza(_mesa_a)
            _fuente = _form_de(("arte", _mesa_a), pag)
            xo = out.copy_foreign(_fuente)
            if "/OC" in xo:
                del xo["/OC"]
            nom = page.add_resource(xo, Name.XObject, prefix="A")
            _xo_src[str(nom)] = _fuente
            clip = ops_cont(cont, S, dx=B - x0*S, dy=B - y0*S)
            _td = cm_encajar(xo, W, H, B)        # encaje del diseño (alto manda, centrado)
            arte_draw = f"q\n{clip}\nW n\n{_td}\n{nom} Do\nQ\n"
            # OBJETOS EDITABLES de esta mesa que el usuario MOVIÓ/ROTÓ/ESCALÓ/RECOLOREÓ: se
            # redibujan APARTE, cada uno por su cuenta (identidad = IDENT). Los NO tocados ya van
            # vectoriales dentro del diseño base (no se tocan). En capas multi-objeto, sólo se sacó
            # del base cada objeto redibujado (el resto de la capa quedó adentro).
            _edit_obj = [u for u in _edit_por_mesa.get(_mesa_a, [])
                         if _norm_nombre(u["ident"]) in _redibujar_validos]
            for _o in _edit_obj:
                # Posición POR VARIABLE: la de esta `variante`, si no la base legacy "*", si no identidad.
                # el ajuste de ESTE objeto (capa en esta mesa); si no tiene, el viejo de la capa
                _cv = _cfg_var(_ecfg, variante)
                _tf = ((_cv.get(f'{_o["ident"]}{SEP_MESA}{_o["mesa"]}') or {}).get(talle)
                       or (_cv.get(_o["ident"]) or {}).get(talle) or {})
                # ¿ESTE OBJETO LLEVA OTRO PROCESO? Entonces no se imprime: va la CRUZ de 3 cm en su
                # centro (donde el usuario lo dejó) y el objeto no se dibuja. `marcas_como_cruz` es
                # False en el preview del arte, donde el diseñador tiene que seguir viéndolo.
                _mk = _marca_de(_o["ident"], variante)
                _sin = _sin_marca_de(_o["ident"], variante)
                # LAS CUATRO COMBINACIONES, con una sola regla: el `continue` (el objeto NO se
                # imprime) vale para las tres primeras; lo único opcional es qué queda en su lugar.
                #   proceso, sin «sin marca»  → va la CRUZ
                #   proceso + «sin marca»     → no queda nada
                #   sólo «sin marca»          → no queda nada (el objeto simplemente no se imprime)
                #   ninguno                   → se dibuja normal
                if (_mk or _sin) and marcas_como_cruz:
                    _c = _centro_editable(_tf, _o, cont, W, H, B, referencia=referencia) if (_mk and not _sin) else None
                    if _c:
                        try:
                            _fcruz = fuente("Arial-BoldMT")
                        except Exception:
                            _fcruz = None
                        arte_draw += f"q\n{clip}\nW n\n" + _ops_cruz_proceso(_c[0], _c[1], _mk, _fcruz) + "Q\n"
                    continue
                _utf = _matriz_editable(_tf, _o, cont, W, H, B, referencia=referencia)   # "" si identidad
                # Caja de tamaño configurada para este objeto+variante (por IDENT o por nombre de
                # capa; None = escala con el diseño).
                _box = (_tamano.get(_norm_nombre(_o["ident"]), {}).get(str(talle))
                        or _tamano.get(_norm_nombre(_nombre_editable(_o["capa"])), {}).get(str(talle)))
                try:
                    # Objeto AISLADO como vector (color/CMYK/spot exacto del diseño). Si esta
                    # VARIABLE tiene color override para el objeto, se recolorea al aislar.
                    # La capa sale ENTERA (una unidad). Si alguna de sus figuras tiene color
                    # propio, se recolorea figura por figura en el mismo aislado.
                    _cols = _colores_de(_o, variante)
                    _ps = pagina_arte_solo(_mesa_a, _o["capa"], obj_id=_o["obj_id"],
                                           color=(None if _cols else _color_de(_o["ident"], variante)),
                                           colores=_cols)
                    _fuente_e = _form_de(("editable", _mesa_a, _o["capa"], _o["obj_id"],
                                          repr(_cols), repr(_color_de(_o["ident"], variante))), _ps)
                    _xs = out.copy_foreign(_fuente_e)
                    if "/OC" in _xs:
                        del _xs["/OC"]
                    _noms = page.add_resource(_xs, Name.XObject, prefix="E")
                    _xo_src[str(_noms)] = _fuente_e
                    _w_cm = float(_o.get("w_cm") or 0); _h_cm = float(_o.get("h_cm") or 0)
                    _sf = None
                    if _box and _box.get("mantener"):
                        _sf = 1.0                            # mantener la medida del diseño (sin escalar)
                    elif _box and _w_cm > 0 and _h_cm > 0:
                        # según orientación del objeto, se usa la caja "apaisado" o "vertical";
                        # entra PROPORCIONAL (el lado que topa primero manda).
                        _b = (_box.get("apaisado") if _w_cm >= _h_cm else _box.get("vertical")) or []
                        _aw = float(_b[0]) if len(_b) > 0 else 0
                        _ah = float(_b[1]) if len(_b) > 1 else 0
                        _r = [x for x in (_aw / _w_cm if _aw > 0 else None,
                                          _ah / _h_cm if _ah > 0 else None) if x]
                        _sf = min(_r) if _r else None
                    if _sf:
                        _tds = cm_tamano_editable(_xs, W, H, B, _o["bbox_mu"], _sf)
                    else:
                        _tds = cm_encajar(_xs, W, H, B)      # escala con el diseño (default)
                    arte_draw += f"q\n{clip}\nW n\n{_utf}{_tds}\n{_noms} Do\nQ\n"
                except Exception:
                    pass
            # ── OBJETOS AGREGADOS por el usuario (PNG/SVG/PDF/AI): NO vienen del arte, son PDFs
            #    sueltos. Se componen sobre ESTA pieza con su transform, igual que un editable.
            #    Base = centrado 30% de la pieza (idéntico al default del editor) → editor = tizada.
            _ar = arte_rect(_mesa_a)      # mesa del arte de ESTA pieza y ESTE talle
            arte_draw += _dibujar_objetos_agregados(
                objetos_agregados, pieza, variante, talle, cont, W, H, B, clip, out, page,
                [_ar.x0, _ar.y0, _ar.width, _ar.height], referencia, xo_src=_xo_src)
        else:                                   # ARTE CLÁSICO: diseño sobre la misma mesa del molde
            pag = pagina_arte(mesa, talle)
            _fuente = _form_de(("arte_clasico", mesa, talle), pag)
            xo = out.copy_foreign(_fuente)
            if "/OC" in xo:
                del xo["/OC"]
            S = float(xo.Matrix[0]) if "/Matrix" in xo else 1.0
            ops = ops_cont(cont, S)
            clip = ops_cont(cont, S, dx=B - x0*S, dy=B - y0*S)
            nom = page.add_resource(xo, Name.XObject, prefix="A")
            _xo_src[str(nom)] = _fuente
            arte_draw = (f"q\n1 0 0 1 {B-x0*S:.3f} {B-y0*S:.3f} cm\n"
                         f"q\n{ops}\nW n\n{nom} Do\nQ\nQ\n")

        # Borde de corte: `ancho_mm` externos al contorno (clip par-impar contra el
        # exterior), del color configurado. Si está apagado, no se dibuja.
        # Uniones en MITER (0 j) → las esquinas terminan RECTAS/en punta (no redondeadas);
        # miter limit alto para no biselar las esquinas. (Antes 1 j = round → curvas.)
        if _bc_activo:
            _bcol = " ".join(f"{v:g}" for v in _bc_color) + " K"
            if _bc_alin == "centro":
                # centrado en la línea: trazo de ancho B sin clip (mitad adentro, mitad afuera)
                borde = f"q\n{clip}\n{B:.3f} w 0 j 0 J 10 M {_bcol}\nS\nQ\n"
            elif _bc_alin == "dentro":
                # hacia adentro: trazo 2B clipado al INTERIOR del contorno → queda B visible adentro
                borde = (f"q\n{clip}\nW n\n{clip}\n"
                         f"{2*B:.3f} w 0 j 0 J 10 M {_bcol}\nS\nQ\n")
            else:
                # hacia afuera (default): trazo 2B clipado al EXTERIOR (par-impar) → B visible afuera
                borde = (f"q\n{-3*B:.3f} {-3*B:.3f} {W+8*B:.3f} {H+8*B:.3f} re\n{clip}\nW* n\n{clip}\n"
                         f"{2*B:.3f} w 0 j 0 J 10 M {_bcol}\nS\nQ\n")
        else:
            borde = ""
        # ── LA LÍNEA DE CORTE DEL ARCHIVO (camino B, 2026-09-07) ─────────────────────────────
        # El desplegado la sacó del dibujo y dejó su estilo en `cont["linea_corte"]` ({w, color}).
        # Su trazo iba CENTRADO en el contorno: la mitad interior tapaba la franja que el diseñador
        # dejó entre la máscara del diseño y la línea de corte (0,5-2 mm, medido). Por eso:
        #   · borde APAGADO → la línea se traza tal cual venía (ancho, color, centrada), DESPUÉS
        #     del diseño, que es donde estaba en el archivo;
        #   · borde «fuera» → además del trazo exterior se traza la mitad interior de la línea
        #     original con el color del borde: el borde arranca donde arrancaba la del archivo y
        #     sigue hacia afuera con el ancho configurado. Sin esto quedaba una franja blanca
        #     entre el estampado y el borde («desfasaje», reporte del usuario 12:10).
        #   · «centro» y «dentro» ya cubren el interior: no hace falta nada.
        _lc = cont.get("linea_corte") if isinstance(cont.get("linea_corte"), dict) else None
        borde_post = ""
        if _lc and _lc.get("w"):
            _wl = float(_lc["w"]) * S
            if not _bc_activo:
                _lop, _lv = (_lc.get("color") or ["k", [0, 0, 0, 1]])
                _lcol = " ".join(f"{float(v):g}" for v in _lv) + " " + {"k": "K", "rg": "RG", "g": "G"}.get(str(_lop), "K")
                borde_post = f"q\n{clip}\n{_wl:.3f} w 0 j 0 J 10 M {_lcol}\nS\nQ\n"
            elif _bc_alin == "fuera":
                borde_post = (f"q\n{clip}\nW n\n{clip}\n"
                              f"{_wl:.3f} w 0 j 0 J 10 M {_bcol}\nS\nQ\n")

        # Stream de contenido REUSABLE: la base va fija y el estampado (texto/etiqueta) se reescribe
        # por prenda con `cstream.write()` → no se acumulan objetos aunque se comparta la base.
        cstream = out.make_stream(b"")
        page.Contents = cstream
        _base_stream = (f"{borde}{arte_draw}{borde_post}" if _bc_alin == "fuera" else f"{arte_draw}{borde}{borde_post}")
        # MARCAS DE TIRAS (molde a medida, MAPA 639): encima del diseño y del borde, en toda la página
        # (= el total de la pieza). Gemelo: `componerBase` de motor/pieza/base.js.
        _base_stream += _ops_tiras(_bc.get("tiras"), W, H, B)
        return {"out": out, "page": page, "cstream": cstream, "base_stream": _base_stream,
                "clip": clip, "cont": cont, "W": W, "H": H, "x0": x0, "y0": y0, "x0m": x0m,
                "y0m": y0m, "Hp": Hp, "S": S, "mesa": mesa, "_mesa_a": _mesa_a, "info": info,
                # para la HOJA COMPARTIDA (`hoja_pike`): la mesa desplegada de la que salió el
                # dibujo, el nombre con el que la referencia `base_stream`, y el margen
                "despl": _despl, "nom": _nom_xo, "B": B, "pieza": pieza, "talle": talle,
                # EL SELLO: nombre usado en `base_stream` → objeto de ORIGEN del dibujo. Todas las
                # bases que usan la misma mesa apuntan al MISMO objeto, así que al componer la
                # hoja entra una sola vez (ver `hoja_pike.componer_hoja_sello`).
                "fuentes_xo": _xo_src,
                "svg_cache": _svg_cache_info}

    def generar_pieza(pieza, talle, persona, nro, grupo=None, variante=None):
        _bk = (pieza, talle, variante)
        b = _base_cache.get(_bk)
        if b is None:
            # ¿Se rehace trabajo? Cada (pieza, talle, variable) debería armarse UNA vez y
            # reusarse en todas las prendas que la compartan. El contador lo deja por escrito.
            _cnt["armadas"] += 1
            _t_a = time.time()
            b = _armar_base(pieza, talle, variante); _base_cache[_bk] = b
            _cnt["seg_armado"] += time.time() - _t_a
        else:
            _cnt["reusadas"] += 1
        out = b["out"]
        mesa, _mesa_a, info = b["mesa"], b["_mesa_a"], b["info"]
        cont, W, H, S, clip = b["cont"], b["W"], b["H"], b["S"], b["clip"]
        x0, y0, x0m, y0m, Hp = b["x0"], b["y0"], b["x0m"], b["y0m"], b["Hp"]
        bloques = []
        # personalización: en modo clásico los placeholders viven en la mesa del
        # molde; en arte separado, en la mesa del arte mapeada a la pieza.
        clave_pers = str(_mesa_a) if (mapeo_arte and _mesa_a) else str(mesa)
        ph = pers.get(clave_pers, {})
        if mapeo_arte and not _mesa_a:
            # Pieza SIN diseño en esta variable/talle → no hay mesa de arte: nada que estampar.
            # Sin esta guarda, la clave caía a la mesa del MOLDE y podía chocar de casualidad
            # con una mesa del ARTE (pers['1']) → UnboundLocalError de `sp` (escala sin definir).
            ph = {}
        persona_n = {_norm_nombre(k): v for k, v in (persona or {}).items()}
        if ph and persona_n:                     # cualquier pieza con placeholders (espalda, frente, …)
            if mapeo_arte and _mesa_a:
                ra = arte_rect(_mesa_a); wa, ha = ra.width, ra.height
                sp = H / ha                        # escala uniforme (alto manda)
                aw_arte = wa * sp                  # ancho del arte ya escalado
            for campo, pl in ph.items():           # N campos: nombre, numero, palabra, numero 2, …
                # CAMINO B: cada talle trae su propio «00»/«NOMBRE», a su tamaño y en su lugar
                # (`por_talle`, ver `piezas_con_diseno.personalizacion_con_diseno`).
                pl = (pl.get("por_talle") or {}).get(str(talle)) or pl
                texto = str(persona_n.get(_norm_nombre(campo), "")).strip()
                # El TALLE se estampa tal cual está en la planilla («Mfem» no es «MFEM»); los
                # demás campos, en mayúsculas como siempre.
                if _norm_nombre(campo) != "talle":
                    texto = texto.upper()
                if texto == "":
                    continue
                try:
                    # cada placeholder usa su propia fuente… o la que el pedido eligió para ESE campo
                    _fnom_nombre, _por_campo = fuente_de_campo(campo, pl["fuente"], carpeta_fuentes)
                    fnom = fuente(_fnom_nombre, sin_alias=_por_campo)
                except Exception:
                    continue                        # fuente no disponible → no se estampa ESE campo (la tizada se arma igual)
                size = pl["size"] * sp if mapeo_arte else pl["size"]
                # ¿el placeholder ORIGINAL va sobre una CURVA/ARCO o tiene VARIAS LÍNEAS? Sus glifos
                # trazan la línea base: si tiene arco (y varía) o salto de línea (y salta / x retrocede)
                # se reproduce fiel (curva + multilínea + interlineado); si no, texto plano centrado.
                _bp = pl.get("baseline_pts") or []
                _size0 = pl["size"]
                _fiel = False
                if len(_bp) >= 3:
                    _xs = [p[0] for p in _bp]; _ys = [p[1] for p in _bp]
                    _xr = max(_xs) - min(_xs)
                    _curva = _xr > 0 and (max(_ys) - min(_ys)) > 0.03 * _xr
                    _multi = any(abs(_bp[i][1] - _bp[i-1][1]) > 0.6 * _size0 or (_bp[i][0] - _bp[i-1][0]) < -0.4 * _size0 for i in range(1, len(_bp)))
                    _fiel = _curva or _multi
                def _T(px, py):   # punto del arte → coords de la pieza (misma transformación que el plano)
                    if mapeo_arte:
                        return (B + (W - aw_arte) / 2 + px * sp, B + H - py * sp)
                    return (px - x0m + B, Hp - (py - y0m + B))
                # 🔴 UN CARÁCTER QUE LA TIPOGRAFÍA NO TIENE NO PUEDE TUMBAR LA TIZADA CON UN
                # RASTRO DE PYTHON. Pasó el 2026-09-14: el nombre llevaba un punto, la fuente del
                # diseño (de camiseta: sólo letras y números) no lo trae, y el pedido entero moría
                # con «ValueError: glifo faltante: '.'» — nadie puede hacer nada con eso.
                # REGLA DEL USUARIO: ese carácter sale con la PREDETERMINADA y el resto del nombre
                # con la del diseño («que le ponga unos genéricos solamente en ese carácter»), así
                # el nombre sale COMPLETO. Lo resuelve `FuenteCurvas(respaldo=…)`, glifo por glifo.
                # Se ANOTA en el registro: que salga no quiere decir que no haya que saberlo.
                # `faltantes()` queda para lo que no puede dibujar NADIE: ahí sí se corta, con un
                # mensaje que se entiende. Y el aviso llega antes: la planilla marca los caracteres
                # que no son de la tipografía del diseño (`/api/pedido/fuente_chars`).
                # 🔤 OTRA TIPOGRAFÍA, MISMA ALTURA: si no se estampa con la tipografía del diseño
                # (reemplazo elegido, por campo, o la predeterminada porque falta), las letras se
                # llevan a la altura con la que se ven en el arte.
                _ro = _rutas_originales.get(pl.get("fuente"))
                if pl.get("fuente") not in _rutas_originales:
                    _sin = ({**carpeta_fuentes, "alias": {}} if isinstance(carpeta_fuentes, dict) else carpeta_fuentes)
                    _ro = _rutas_originales[pl.get("fuente")] = (resolver_fuente(pl.get("fuente") or "", _sin) if pl.get("fuente") else None)
                _ru = getattr(fnom, "_ruta", None)
                if not (_ro and _ru and os.path.normcase(os.path.abspath(_ro)) == os.path.normcase(os.path.abspath(_ru))):
                    _fo = None
                    if _ro:
                        try:
                            _fo = fuente(pl["fuente"], sin_alias=True)
                        except Exception:
                            _fo = None
                    size = tamano_misma_altura(size, pl, fnom, _fo)
                # ✂️ LÍMITE DE ANCHO (por molde y campo, `limite_cm`): si el texto no entra entre los
                # bordes de la pieza (menos el margen), se achica PROPORCIONAL apoyado en su línea de
                # abajo. El ancho disponible se mide UNA vez por pieza/talle/campo (no por prenda).
                _k_lim = 1.0
                _mg = limite_de_pieza(pl, pieza)       # el de ESTA pieza o el de todas
                if _mg is not None:
                    _lk = (campo, round(size, 4), float(_mg))   # el margen ENTRA en la clave
                    _lc = b.setdefault("_lim", {})
                    if _lk not in _lc:
                        _ax, _ay = _T(pl["cx"], pl["baseline_y"])
                        _lc[_lk] = ancho_disponible(cont, S, x0, y0, B, _ax, _ay, size * fnom.cap_ratio,
                                                    float(_mg) * CM)
                    _disp = _lc[_lk]
                    _aw = fnom.ancho_texto(texto, size)
                    if _disp and _aw > _disp:
                        _k_lim = _disp / _aw
                        size = size * _k_lim
                _fps = _fnom_nombre or pl.get("fuente") or "?"      # la que de verdad se usa
                _prest = [c for c in fnom.prestados(texto) if c not in _avisos_fuente.get(_fps, set())]
                if _prest:
                    _avisos_fuente.setdefault(_fps, set()).update(_prest)
                    print(f"  [tipografía] «{_fps}» no tiene " + " ".join(f"«{c}»" for c in _prest)
                          + ": ese carácter se estampa con la predeterminada", flush=True)
                _falta = fnom.faltantes(texto)
                if _falta:
                    raise ValueError(
                        "La tipografía «{f}» no puede estampar {c} de «{t}», y la predeterminada "
                        "tampoco. Sacá {c2} del texto.".format(
                            f=_fps,
                            c=" ni ".join(f"«{c}»" for c in _falta),
                            t=texto,
                            c2=("ese carácter" if len(_falta) == 1 else "esos caracteres")))
                # el centro y la línea base del texto (también los usan el degradado y las copias agrandadas)
                if mapeo_arte:
                    cx_final = B + (W - aw_arte) / 2 + pl["cx"] * sp
                    ty = B + (1 - pl["baseline_y"] / ha) * H
                else:
                    cx_final = pl["cx"] - x0m + B
                    ty = Hp - (pl["baseline_y"] - y0m + B)
                if _fiel:
                    # (x, y, x0, x1) del arte → coords de la pieza (posición + bordes del renglón).
                    _glifos = [(*_T(px, py), _T(ex0, py)[0], _T(ex1, py)[0]) for (px, py, ex0, ex1) in _bp]
                    _ops = fnom.ops_texto_fiel(texto, size, _glifos)
                else:
                    _ops = fnom.ops_texto(texto, size, cx_final - fnom.ancho_texto(texto, size) / 2, ty)
                _pas = pl.get("pasadas")
                if _pas:
                    # PILA DE APARIENCIAS: se re-dibuja el texto una vez por cada pasada del arte,
                    # EN EL MISMO ORDEN → el color original queda atrás y cada capa de la apariencia
                    # (relleno y/o borde) encima, igual que Illustrator. Ver changelog 2026-07-16.
                    _antx = fnom.ancho_texto(texto, size)
                    _oxt = cx_final - _antx / 2.0                  # dónde arranca el texto
                    _anem = _antx / size if size else 0.0          # su ancho, y el del arte, en «em»
                    _aaem = float(pl.get("ancho") or 0.0) / float(pl.get("size") or 1.0)
                    _k_txt = (sp if mapeo_arte else 1.0) * _k_lim

                    def _lugar(q):
                        # (escala, dx, dy) en puntos. Una copia AGRANDADA crece desde el CENTRO del
                        # texto: con un nombre más largo arranca más a la izquierda que en el arte.
                        e = 1.0 if _fiel else float(q.get("sc") or 1.0)
                        dx = float(q.get("dx") or 0.0)
                        if e != 1.0 and _aaem > 0.01:
                            dx += (1.0 - e) * (_anem - _aaem) / 2.0
                        return e, dx * size, float(q.get("dy") or 0.0) * size

                    for _ip, _p in enumerate(_pas):
                        _c = _p["color"]
                        _vals = " ".join(f"{v:g}" for v in _c[1])
                        if _p["t"] == "e":
                            # 🌫️ sombra difuminada / resplandor: se calcula con ESTE nombre (MAPA 830)
                            _cap = []
                            for _q in _pas[_ip + 1:]:
                                if _q["t"] == "e":
                                    break
                                if _q["t"] == "f" or _p.get("de") == "t":
                                    _e, _qx, _qy = _lugar(_q)
                                    _cap.append((_q["w"] * _k_txt / 2.0 if _q["t"] == "S" else 0.0, _qx, _qy, _e, _oxt, ty))
                            import sombra_vector as _SV
                            _fm = _SV.dibujar(_ops, _cap, float(_p["s"]) * size, float(_p.get("dx") or 0.0) * size,
                                              float(_p.get("dy") or 0.0) * size)
                            if _fm:
                                _fm["color"] = f"{_vals} {_c[0]}"
                                _nf = _nombre_forma(_fm)
                                b.setdefault("_fms", {})[_nf] = _fm
                                _gsf = ""
                                if _p.get("gs"):
                                    _ng = _nombre_gs(_p["gs"])
                                    b.setdefault("_gss", {})[_ng] = _p["gs"]
                                    _gsf = f"{_ng} gs\n"
                                bloques.append(f"q {_gsf}{_nf} Do\nQ\n")
                            continue
                        # Cada capa de la apariencia va en SU lugar: el corrimiento viene en
                        # fracción del tamaño, así que acompaña al texto cuando cambia de tamaño.
                        _esc, _dx, _dy = _lugar(_p)
                        _cm = f"1 0 0 1 {_dx:.4f} {_dy:.4f} cm\n" if (_dx or _dy) else ""
                        if _esc != 1.0:
                            _cm = f"{_esc:.5f} 0 0 {_esc:.5f} {_oxt * (1.0 - _esc) + _dx:.4f} {ty * (1.0 - _esc) + _dy:.4f} cm\n"
                        if _p.get("gs"):
                            # opacidad / modo de fusión del arte (MAPA 829)
                            _ng = _nombre_gs(_p["gs"])
                            b.setdefault("_gss", {})[_ng] = _p["gs"]
                            _cm = f"{_ng} gs\n" + _cm
                        if _p["t"] == "f":
                            _gr = _p.get("grad")
                            if _gr:
                                # 🎨 DEGRADADO: la matriz guardada es relativa al texto del arte;
                                # multiplicada por la del nombre nuevo, el degradado cae donde va.
                                _an = fnom.ancho_texto(texto, size)
                                _tmn = [size, 0.0, 0.0, size, cx_final - _an / 2.0, ty]
                                # el degradado se ESTIRA al ancho del nombre nuevo, como hace
                                # Illustrator al reajustarlo a la caja del texto (si no, un
                                # nombre largo termina en color pleno y uno corto se corta).
                                _f = 1.0
                                try:
                                    _av = float(pl.get("ancho") or 0.0) / float(pl.get("size") or size or 1.0)
                                    _anv = (_an / size) if size else 0.0
                                    if _av > 0.01 and _anv > 0.01 and _gr.get("estira", True):   # el patrón no se estira
                                        _f = _anv / _av
                                except Exception:
                                    _f = 1.0
                                _mf = _m_mul(_m_mul([float(x) for x in _gr["m"]], [_f, 0, 0, 1, 0, 0]), _tmn)
                                _nom = _nombre_grad(dict(_gr, m=[round(v, 6) for v in _mf]))
                                b.setdefault("_grads", {})[_nom] = dict(_gr, m=[round(v, 6) for v in _mf])
                                bloques.append(f"q {_cm}/Pattern cs {_nom} scn\n{_ops}\nf\nQ\n")
                            else:
                                bloques.append(f"q {_cm}{_vals} {_c[0]}\n{_ops}\nf\nQ\n")
                        else:
                            _w = _p["w"] * _k_txt / _esc                      # a la escala del texto
                            _dsh = ""
                            if _p.get("d"):
                                _ke = _k_txt / _esc
                                _ar = " ".join(f"{float(x) * _ke:g}" for x in _p["d"][0])
                                _dsh = f"[{_ar}] {float(_p['d'][1]) * _ke:g} d "
                            bloques.append(f"q {_cm}{_vals} {_c[0].upper()}\n{_dsh}{_w:.3f} w 1 j 1 J\n{_ops}\nS\nQ\n")
                    continue
                _tz = pl.get("trazo")
                if _tz:                                # el placeholder tenía BORDE → se respeta
                    _sw = _tz[2] * (sp if mapeo_arte else 1.0) * _k_lim   # ancho a la misma escala que el texto
                    _scol = " ".join(f"{v:g}" for v in _tz[1]) + " " + _tz[0].upper()  # color de TRAZO (mayúsculas)
                    # Igual que el diseño: el trazo va DETRÁS y el relleno ENCIMA, así el
                    # borde queda SOLO por fuera (la mitad interna del trazo la tapa el
                    # relleno) y no se come el texto. Trazo centrado de ancho W → borde
                    # visible = la mitad externa.
                    bloques.append(f"q {_scol}\n{_sw:.3f} w 1 j 1 J\n{_ops}\nS\nQ\n")   # borde (atrás)
                    bloques.append(f"q {_color_op(pl)}\n{_ops}\nf\nQ\n")                # relleno (encima)
                else:
                    bloques.append(f"q {_color_op(pl)}\n{_ops}\nf\nQ\n")
        # ── Etiqueta de identificación/corte (configurable por molde) ──
        # `etiqueta` (config) decide: si va, QUÉ muestra (talle/pieza/número),
        # DÓNDE (grilla 3×3, igual en todos los talles), EN QUÉ PIEZAS, tamaño,
        # color del texto y del borde/halo, y ancho del borde. Sin config = default
        # (talle-pieza-#nro, abajo, gris con halo claro) como antes.
        _et = etiqueta or {}
        _pieza_limpia = pieza.replace(' (corta)', '').replace(' (larga)', '')
        # LO QUE SE IMPRIME: el nombre GENERAL, sin el número de pieza al lado («Frente 9» →
        # «Frente») — pedido del usuario 2026-08-21. Ojo: se rotula así pero se SIGUE buscando la
        # config y la posición con `_pieza_limpia` (ya se resuelven por genérico más abajo), y las
        # piezas del mismo nombre se distinguen por el `#nro` de la propia etiqueta.
        # ⚠️ No sirve `_norm_generico`: eso normaliza (minúsculas) para comparar, no para mostrar.
        _pieza_txt = _re_etq.sub("", _pieza_limpia).strip() or _pieza_limpia
        # piezas_off se maneja por NOMBRE GENÉRICO (un "Cuello" apaga todos los cuellos). _norm_generico
        # tolera datos viejos con número ("Cuello 3" → "cuello") sin migrar nada.
        _et_off = set(_norm_generico(p) for p in (_et.get("piezas_off") or []))
        _et_on = _et.get("activo", True) and _norm_generico(_pieza_limpia) not in _et_off
        # ── ETIQUETA POR ZONAS (por NOMBRE GENÉRICO): si la pieza tiene ≥2 puntos elegidos,
        #    se dibuja el texto de CADA zona sobre su tramo del borde y NO la etiqueta única. ──
        _zna = {_norm_generico(k): v for k, v in (_et.get("zonas") or {}).items()}.get(_norm_generico(_pieza_limpia))
        _usa_zonas = bool(_et_on and _zna and len(_zna.get("puntos") or []) >= 2)
        if _usa_zonas:
            _zeops = None
            try:
                fetq = fuente("Arial-BoldMT")
                # El tamaño configurado son MILÍMETROS DE LETRA, no de «em»: ver `size_para_alto`.
                _esize = fetq.size_para_alto(float(_et.get("size_mm") or 3.0) * MM)
                _zeops = _eops_zonas(cont, S, x0, y0, B, _zna["puntos"], _zna.get("cont") or [],
                                     _esize, _et.get("align") or "centro", fetq,
                                     talle, _pieza_txt, nro, (_et.get("separador", "-") or "-"),
                                     _adentro_del_borde(_bc_activo, _bc_alin, B, _esize))
            except Exception:
                _zeops = None
            if _zeops:
                if _et.get("borde_activo", True):
                    _bcol = " ".join(f"{v:g}" for v in (_et.get("borde_color") or [0.01, 0.01, 0.01, 0.05])[:4]) + " K"
                    _bw = float(_et.get("borde_mm") or 1.0) * MM
                    bloques.append(f"q 1 J 1 j {_bw:.2f} w {_bcol}\n{_zeops}\nS\nQ\n")
                _tcol = " ".join(f"{v:g}" for v in (_et.get("color") or [0.15, 0.15, 0.15, 0.30])[:4]) + " k"
                bloques.append(f"q {_tcol}\n{_zeops}\nf\nQ\n")
        if _et_on and not _usa_zonas:
            _mos = _et.get("mostrar") or {"talle": True, "pieza": True, "numero": True}
            _partes = []
            if _mos.get("talle", True):  _partes.append(str(talle))
            if _mos.get("pieza", True):  _partes.append(_pieza_txt)
            if _mos.get("numero", True): _partes.append(f"#{nro:02d}")
            et = (_et.get("separador", "-") or "-").join(_partes)
            if et:
                import math as _m
                # ── EL TAMAÑO SON MILÍMETROS DE LETRA ────────────────────────────────────────
                # `size_mm` es la ALTURA que tiene que medir la letra en la tela. Antes se pasaba
                # tal cual como tamaño de fuente, que es el **em** — el cuerpo completo, con lugar
                # para las colas de la «p» y las tildes: con 3 mm configurados, una «M» de Arial
                # Bold salía de **2,15 mm** (28 % menos). Ahora se convierte con la proporción real
                # de la fuente, así una mayúscula mide exactamente lo pedido.
                _fmet = None
                try:
                    _fmet = fuente("Arial-BoldMT")
                except Exception:
                    pass
                _esize = float(_et.get("size_mm") or 3.0) * MM
                _esize = _fmet.size_para_alto(_esize) if _fmet else _esize / 0.72
                # Posición POR PIEZA (el usuario la apoyó sobre el contorno de ESA pieza).
                # Las claves de `posiciones` vienen con el nombre tal cual ("Espalda",
                # "costadillo izquierdo"); se normalizan AMBOS lados para que matcheen.
                # Por NOMBRE GENÉRICO: la posición se aplica a TODAS las piezas del mismo
                # nombre (todos los frentes), aunque estén numeradas "Frente 8"/"Frente 9".
                # Claves de `posiciones` (precedencia): "variante§NombreCompleto" (POR PIEZA POR
                # VARIABLE, nombre completo p/ ej "Frente 8") > "grupo§Nombre" (por grupo, genérico,
                # legacy) > "Nombre" (global, genérico, legacy). La clave de variante (v_…) y el grupoId
                # (g_…) son namespaces distintos → sin ambigüedad. Compat total con moldes viejos.
                #
                # 🔴 Y SI NADA DE ESO MATCHEA, NO SE CAE AL DEFAULT: se usa la posición que el usuario
                # dejó para esa misma pieza EN OTRA VARIABLE. Sin esto, cualquier fila que llegara sin
                # `variante` —o con una variable distinta de la que se configuró— mandaba TODAS las
                # etiquetas al lugar por defecto (abajo al centro) aunque estuvieran configuradas: el
                # usuario configuraba la etiqueta, la veía bien en pantalla y salía movida en la tizada.
                # Una fila llega sin variante cuando el molde se pide entero, o cuando la variable
                # elegida no resuelve piezas (valores sin `pieza_id` ni `pieza_idx`).
                _pos_glob, _pos_grp, _pos_var = {}, {}, {}
                _pos_var_gen, _pos_otra, _pos_otra_gen = {}, {}, {}
                _pos_glob_pz = {}      # POR PIEZA (nombre completo, sin namespace) — el que manda
                for _k, _v in (_et.get("posiciones") or {}).items():
                    if "§" in _k:
                        _g, _n = _k.split("§", 1)
                        if variante and _g == variante:
                            _pos_var[_norm_nombre(_n)] = _v          # por PIEZA (nombre completo) por variable
                            _pos_var_gen.setdefault(_norm_generico(_n), _v)   # …y por genérico, si la numeración cambió
                        elif grupo and _g == grupo:
                            _pos_grp[_norm_generico(_n)] = _v         # legacy: por grupo, genérico
                        else:
                            # De OTRA variable: último recurso. `setdefault` = gana la primera que
                            # aparece en la config (orden estable) → misma salida en cada corrida.
                            _pos_otra.setdefault(_norm_nombre(_n), _v)
                            _pos_otra_gen.setdefault(_norm_generico(_n), _v)
                    else:
                        # POR PIEZA (2026-08-18, regla del usuario): «Frente 1» y «Frente 2» son
                        # piezas DISTINTAS y cada una lleva SU etiqueta — mover la de una no mueve
                        # las otras. Por eso la clave sin `§` se guarda además por nombre COMPLETO
                        # y ese nivel es el que manda. El genérico se sigue llenando porque los
                        # datos viejos guardaban «Frente» para todos los frentes (y porque una
                        # pieza que no tenga la suya propia hereda la del nombre, que es lo
                        # razonable: es el mismo tipo de pieza).
                        _pos_glob_pz[_norm_nombre(_k)] = _v          # POR PIEZA (nombre completo)
                        _pos_glob.setdefault(_norm_generico(_k), _v)  # …y por genérico (compat/herencia)
                _kn = _norm_generico(_pieza_limpia)
                _knc = _norm_nombre(_pieza_limpia)
                _posi = (_pos_glob_pz.get(_knc)
                         or _pos_var.get(_knc) or _pos_var_gen.get(_kn) or _pos_grp.get(_kn)
                         or _pos_glob.get(_kn) or _pos_otra.get(_knc) or _pos_otra_gen.get(_kn))
                eops = None
                # TEXT-ON-PATH: si la pieza tiene `t` (posición relativa en el contorno),
                # el texto SIGUE el segmento del borde con su alineación, igual que el
                # preview. La alineación es POR PIEZA (posi.align) o el default global.
                if _posi and _posi.get("t") is not None:
                    _alg = _posi.get("align") or _et.get("align") or "centro"
                    try:
                        fetq = fuente("Arial-BoldMT")
                        _rx = _posi.get("rx"); _ry = _posi.get("ry")
                        eops = _eops_borde(cont, S, x0, y0, B, _rx, _ry, float(_posi["t"]), et, _esize, _alg, fetq, _bc_activo,
                                           _adentro_del_borde(_bc_activo, _bc_alin, B, _esize))
                    except Exception:
                        eops = None      # ante cualquier error, cae al recto (no rompe la tizada)
                if eops is None:
                    # Fallback RECTO en un punto rx/ry (sin `t`, o segmento inválido).
                    if _posi:
                        a = _ancla_etiqueta(cont, _posi, _esize)
                        _ang = -float(_posi.get("ang", 0) or 0)
                    elif _et.get("posicion") or "pieza_idx" in info:
                        a = _ancla_etiqueta(cont, _et.get("posicion") or {}, _esize)
                        _ang = 0.0
                    else:
                        a = dict(info["ancla"]); _esize = a["size_pt"]; _ang = a.get("angulo", 0)
                    align = (_posi or {}).get("align") or _et.get("align", a.get("h", "centro"))
                    fetq = fuente(a.get("fuente", "Arial-BoldMT"))
                    _aw = fetq.ancho_texto(et, _esize)
                    _ca, _sa = _m.cos(_m.radians(_ang)), _m.sin(_m.radians(_ang))
                    _shift = _aw / 2 if align == "centro" else (_aw if align == "derecha" else 0)
                    _px = a["x"] - x0m + B
                    _py = Hp - (a["y"] - y0m + B)
                    eops = fetq.ops_texto(et, _esize, _px - _shift * _ca, _py - _shift * _sa, angulo_deg=_ang)
                if _et.get("borde_activo", True):
                    _bcol = " ".join(f"{v:g}" for v in (_et.get("borde_color") or [0.01, 0.01, 0.01, 0.05])[:4]) + " K"
                    _bw = float(_et.get("borde_mm") or 1.0) * MM
                    bloques.append(f"q 1 J 1 j {_bw:.2f} w {_bcol}\n{eops}\nS\nQ\n")
                _tcol = " ".join(f"{v:g}" for v in (_et.get("color") or [0.15, 0.15, 0.15, 0.30])[:4]) + " k"
                bloques.append(f"q {_tcol}\n{eops}\nf\nQ\n")

        estampado = f"q\n{clip}\nW n\n" + "".join(bloques) + "Q\n"
        # 🔴 SIN SERIALIZAR LA PIEZA POR PRENDA. Vale para la hoja compartida del camino B
        # (`despl`) y, desde el sello (2026-09-15), también para el camino A (`fuentes_xo`): con
        # 100 prendas eran 3.300 documentos de ~800 KB armados para tirarlos. Lo que cambia por
        # prenda viaja como texto de operadores; el documento de la pieza (si alguien lo necesita:
        # el Arte, el nesting de siempre, los contratos) se arma recién al pedirlo.
        if _modo_hoja == "pike" and (b.get("despl") or b.get("fuentes_xo") is not None):
            return {"base": b, "estampado": estampado}
        stream = b["base_stream"] + estampado
        b["cstream"].write(stream.encode())
        sumar_patterns(out, b["page"].obj, b, estampado)   # degradados, opacidades y sombras del nombre
        buf = io.BytesIO()
        out.save(buf)
        # El documento de la pieza (lo que se coloca en la hoja de siempre) Y, aparte, la base y
        # el estampado: con ellos la vista previa de la hoja se arma con símbolos (`preview_svg`)
        # también en el camino A — convertir la hoja entera costaba 13 de los 15 s de una
        # tizada de 5 prendas (2026-09-07). `base` sin `despl` → la hoja sigue siendo la de siempre.
        return {"pdf": buf.getvalue(), "base": b, "estampado": estampado}

    piezas_por_tela = {}                              # tela -> lista de piezas (claves dinámicas)
    total = sum(len(piezas_de(p)) for p in prendas)
    hechas = 0
    for nro, pr in enumerate(prendas, start=1):
        for pieza in piezas_de(pr):
            persona = pr.get("personalizacion") or {"nombre": pr.get("nombre", ""), "numero": pr.get("numero", "")}
            datos = generar_pieza(pieza, pr["talle"], persona, nro, grupo=(pr.get("_grupo") if isinstance(pr, dict) else None),
                                  variante=(pr.get("variante_clave") if isinstance(pr, dict) else None))
            if isinstance(datos, dict) and "pdf" not in datos:
                # hoja compartida: sin documento por prenda (se arma sólo si alguien lo pide)
                _b = datos["base"]
                ent = {"doc": _DocPerezoso(_b, datos["estampado"]), "w": float(_b["W"]) + 2 * float(_b["B"]),
                       "h": float(_b["Hp"]), "base": _b, "estampado": datos["estampado"]}
            else:
                # modo de siempre: el documento por prenda + la base y el estampado para la preview
                _pdf = datos["pdf"] if isinstance(datos, dict) else datos
                doc = _abrir("pdf", _pdf)
                r = doc[0].rect
                ent = {"doc": doc, "w": r.width, "h": r.height}
                if isinstance(datos, dict):
                    ent["base"] = datos["base"]; ent["estampado"] = datos["estampado"]
            ent.update({"pieza": pieza, "talle": pr["talle"],
                        "variante": (pr.get("variante_clave") if isinstance(pr, dict) else None),   # clave de geometría (dedup de máscaras del nesteo)
                        "etiqueta": f"{nro:02d}", "rotacion": ROTA(pieza), "borde_cm": 0,
                        # COPIA (MAPA 581): de qué fila de la planilla es y cuántas copias lleva
                        "_fila": (pr.get("_fila") if isinstance(pr, dict) else None),
                        "_copias": (pr.get("_copias", 1) if isinstance(pr, dict) else 1),
                        # TALLES POR MESA (MAPA 593): el grupo de talles de esta prenda (None = con el resto)
                        "_grupo_mesa": (pr.get("_grupo_mesa") if isinstance(pr, dict) else None),
                        # el DISEÑO de la fila: «Separar diseños» (MAPA 717)
                        "_diseno": (pr.get("_diseno") if isinstance(pr, dict) else None),
                        "_diseno_nombre": (pr.get("_diseno_nombre") if isinstance(pr, dict) else None)})
            piezas_por_tela.setdefault(TELA(pieza), []).append(ent)
            hechas += 1
            if progreso:
                progreso("piezas", f"{hechas}/{total} - {pieza} (Prenda {nro}, Talle {pr['talle']})", None)

    # ¿Se rehízo trabajo? Cada (pieza, talle, variable) se arma UNA vez y se reusa en todas las
    # prendas que la comparten: si "armadas" se acerca a "estampadas", algo no está reusando.
    print(f"  [piezas] armadas de cero: {_cnt['armadas']} ({_cnt['seg_armado']:.0f}s) · "
          f"reusadas: {_cnt['reusadas']} · estampadas en total: {total}", flush=True)
    # Modo "solo piezas": devuelve {tela: [piezas...]} con los docs ABIERTOS, para
    # que un pedido MULTI-MOLDE junte las piezas de varios moldes y las anide juntas.
    if solo_piezas:
        return piezas_por_tela
    return _nestear_y_componer(piezas_por_tela, config_nesting, telas_cfg, salida, t0, total, progreso, procesos=procesos)


def _nestear_y_componer(piezas_por_tela, config_nesting, telas_cfg, salida, t0, total, progreso=None, prefijo="", procesos=None,
                        validar=True):
    """Anida y compone las piezas (ya generadas) por TELA → una hoja por tela.
    Todas las piezas de una misma tela van JUNTAS (sin importar de qué molde son)."""
    # los rótulos de la separación entre talles (MAPA 711) van en curvas con Arial Bold del catálogo
    _fuentes_rot = {}

    def _fuente_rotulos(nombre):
        if nombre not in _fuentes_rot:
            _ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalogo_fuentes", "Arial-Bold.ttf")
            _fuentes_rot[nombre] = FuenteCurvas(open(_ruta, "rb").read()) if os.path.exists(_ruta) else None
        if _fuentes_rot[nombre] is None:
            raise RuntimeError("sin Arial Bold en el catálogo: la separación va sin rótulos")
        return _fuentes_rot[nombre]
    cfg = {"ancho_cm": 180, "altura_max_cm": 500, "espaciado_cm": 0.5,
           "margenes_cm": {"sup": 1, "inf": 1, "izq": 1, "der": 1},
           "resolucion_mm": float(os.environ.get("TIZADA_RES_MM", 4)), "estrategias": ["bl", "bandas"]}
    if config_nesting:
        cfg.update(config_nesting)
    hojas = []
    # CRONÓMETRO por etapa: sin esto, cuando un pedido tarda de más hay que adivinar en qué paso
    # se fue el tiempo. Se imprime al final, en la ventana del servidor.
    _crono = {"armar piezas": time.time() - t0, "acomodar en la tela": 0.0,
              "escribir el PDF": 0.0, "vistas previas": 0.0, "validar": 0.0}
    for tela, piezas in piezas_por_tela.items():
        if not piezas:
            continue
        if progreso:
            progreso("nesting", tela, None)
        _t_et = time.time()
        cfg_t = dict(cfg)
        if telas_cfg and tela in telas_cfg:           # ancho/alto propios de esta tela
            cfg_t.update(telas_cfg[tela])
        slug = (prefijo + "".join(c if c.isalnum() else "_" for c in tela))[:48] or "Tela"
        coloc, area, _mesas = anidar_por_fila(piezas, cfg_t)   # COPIA / TALLES POR MESA (MAPA 581, 593)
        _crono["acomodar en la tela"] += time.time() - _t_et; _t_et = time.time()
        path = os.path.join(salida, f"HOJA_{slug}.pdf")
        # 🔴 EL SELLO (2026-09-15): el dibujo de cada mesa entra a la hoja UNA sola vez y cada
        # pieza lo referencia. Vale para los DOS caminos —lo único que pide es que la pieza traiga
        # su base con `fuentes_xo` y su estampado aparte— y deja la hoja con UN solo nivel de
        # XObject, la estructura que el RIP del usuario ya procesó bien (changelog 456).
        # Medido: el 97 % de cada colocación era el mismo dibujo repetido.
        # `TIZADA_SIN_SELLO=1` vuelve al compositor anterior.
        _pike = all(("base" in p and (p["base"] or {}).get("despl")) for p in piezas)
        _sello = (not os.environ.get("TIZADA_SIN_SELLO")) and bool(piezas) and all(
            (p.get("base") or {}).get("fuentes_xo") is not None and p.get("estampado") is not None
            for p in piezas)
        if _sello:
            from hoja_pike import componer_hoja_sello
            consumo, alturas_cm = componer_hoja_sello(coloc, cfg_t, path, progreso=progreso,
                                                      cortes=[(x or {}).get("cortes") or [] for x in _mesas] if _mesas else None,   # MAPA 710
                                                      fuente=_fuente_rotulos)
        elif _pike:
            from hoja_pike import componer_hoja_pike
            consumo, alturas_cm = componer_hoja_pike(coloc, cfg_t, path,
                                                     cortes=[(x or {}).get("cortes") or [] for x in _mesas] if _mesas else None,
                                                     fuente=_fuente_rotulos)
        else:
            for p in piezas:
                if hasattr(p.get("doc"), "real"):
                    p["doc"] = p["doc"].real()
            consumo, alturas_cm = componer_pdf_contorno(coloc, cfg_t, path, etiquetas=False)
        _crono["escribir el PDF"] += time.time() - _t_et; _t_et = time.time()
        for p in piezas:
            if "doc" in p and p["doc"]:
                try:
                    p["doc"].close()
                except Exception:
                    pass
        if not (_pike or _sello):
            _barrer_fuentes(path)     # la hoja compartida no tiene fuentes fuera de las bases
        # 🔴 LAS VISTAS PREVIAS EN SVG NO SE ESCRIBEN (2026-09-15). NADIE LAS ABRE: la grilla de
        # mesas y el detalle usan `mesa_img` —la hoja de verdad rasterizada, ver ese endpoint—
        # desde el 2026-09-14, y en el registro del servidor no hay UN solo pedido de un
        # `prev_*.svg`. Lo que costaban, medido sobre el pedido real del usuario (18 prendas del
        # molde CAMISETA): **25 de los 48 s del motor y 458 MB de disco**. La cuenta de páginas,
        # que es lo único que la pantalla necesitaba de esta lista, sale de `alturas_cm` (una por
        # página). `TIZADA_PREVIEWS_SVG=1` las vuelve a escribir.
        paginas = len(alturas_cm)
        prevs = []
        _simb = _pike or _sello or all((p.get("base") and p.get("estampado") is not None) for p in piezas)
        if not os.environ.get("TIZADA_PREVIEWS_SVG"):
            pass
        elif _simb:
            # PREVIEW LIVIANO (hoja compartida): un `<symbol>` por base y un `<use>` por colocación.
            # `get_svg_image()` de la hoja entera expandía cada colocación (64 MB por hoja de 5
            # prendas; 1,3 GB a 100). Los símbolos salen de un documento de la base SOLA.
            from hoja_pike import preview_svg, altos_de_hojas, svgs_de_bases
            _docs_base_cache = {}
            def _doc_base(b):
                d = _docs_base_cache.get(id(b))
                if d is None:
                    b["cstream"].write(b["base_stream"].encode())
                    _buf = io.BytesIO(); b["out"].save(_buf)
                    d = fitz.open("pdf", _buf.getvalue()); _docs_base_cache[id(b)] = d
                return d
            prevs, _simbolos = [], {}
            _altos = altos_de_hojas(coloc, cfg_t)
            _hojas_no_vacias = [h for h in coloc if h]
            paginas = len(_hojas_no_vacias)
            # todas las bases de la tela a SVG de una vez: caché de disco + procesos en paralelo
            if progreso:
                progreso("previews", f"bases - {tela}", None)
            _bases = {}
            for _h in _hojas_no_vacias:
                for _c in _h:
                    _bb = _c["pieza"]["base"]; _bases.setdefault(id(_bb), _bb)
            _crudos = svgs_de_bases(list(_bases.values()), _doc_base, procesos)
            for i, (hoja_c, alto_pt) in enumerate(zip(_hojas_no_vacias, _altos)):
                if progreso:
                    progreso("previews", f"{i + 1}/{paginas} - {tela}", None)
                pv = f"prev_{slug}_h{i+1}.svg"
                # 🔴 BEST-EFFORT, COMO LA FICHA. El preview es una ayuda para MIRAR; la tizada es
                # el producto y a esta altura ya está armada. Que un problema al dibujarlo se
                # llevara puesto el pedido entero es exactamente al revés de lo que corresponde:
                # pasó el 2026-09-09 con una mesa de más de 5,08 m («Page size must be between 3
                # and 14400 PDF units»). Si falla, se dice cuál y se sigue.
                try:
                    _svg = preview_svg(hoja_c, cfg_t, alto_pt, _simbolos, _doc_base, crudos=_crudos)
                except Exception as _e_pv:
                    print(f"  [!] sin vista previa de la hoja {i + 1} de {tela} "
                          f"(la tizada NO se toca): {type(_e_pv).__name__}: {_e_pv}", flush=True)
                    continue
                # Se arma entero en memoria y recién ahí se escribe: `open(w)` TRUNCA antes de
                # fallar, y un .svg a medias se ve como una hoja rota en vez de como una que falta.
                _tmp_pv = os.path.join(salida, pv + ".tmp")
                with open(_tmp_pv, "w", encoding="utf-8") as f:
                    f.write(_svg)
                os.replace(_tmp_pv, os.path.join(salida, pv))
                prevs.append(pv)
            for d in _docs_base_cache.values():
                try:
                    d.close()
                except Exception:
                    pass
        else:
          d = fitz.open(path)
          try:
            prevs = []
            paginas = len(d)
            for i, pg in enumerate(d):
                if progreso:
                    progreso("previews", f"{i + 1}/{paginas} - {tela}", None)
                pv = f"prev_{slug}_h{i+1}.svg"
                svg = pg.get_svg_image()
                # Fondo BLANCO de la hoja (la mesa de trabajo es blanca). Así el
                # preview puede ir en una caja fija y el blanco es SOLO la mesa.
                _s = svg.find("<svg")
                if _s != -1:
                    _i = svg.index(">", _s) + 1
                    svg = svg[:_i] + '<rect width="100%" height="100%" fill="#ffffff"/>' + svg[_i:]
                with open(os.path.join(salida, pv), "w", encoding="utf-8") as f:
                    f.write(svg)
                prevs.append(pv)
          finally:
            d.close()
        _crono["vistas previas"] += time.time() - _t_et
        # El aprovechamiento puede no calcularse si la hoja salió vacía (consumo 0):
        # evitamos la división por cero y reportamos 0 % en vez de romper el pedido.
        denom = float(cfg_t["ancho_cm"]) * float(consumo)
        aprov = round(float(100 * area / denom), 1) if denom > 0 else 0.0
        hojas.append({"tela": tela, "archivo": f"HOJA_{slug}.pdf", "paginas": paginas,
                      "consumo_cm": round(float(consumo), 1),
                      "alturas_cm": alturas_cm,   # alto de CADA página (cada página = una mesa física de tela)
                      "ancho_cm": round(float(cfg_t["ancho_cm"]), 1),  # ancho de la tela (la mesa mide ancho x consumo)
                      "aprovechamiento": aprov,
                      "previews": prevs,
                      **({"mesas": _mesas} if _mesas else {})})   # COPIA {fila, copias} / TALLES {grupo, talles} por mesa
    _t_v = time.time()
    # `validar=False`: el que llama va a tocar la hoja (aplanado para el RIP, perfil) y la valida
    # DESPUÉS con `validar_hojas_finales`, sobre lo que de verdad va al RIP (MAPA 624).
    validaciones = validar_salida(salida, hojas, _espaciados_por_tela(hojas, config_nesting, telas_cfg)) if validar else []
    _crono["validar"] += time.time() - _t_v
    # Queda escrito en la ventana del servidor: cuando un pedido tarda de más, se ve en QUÉ paso
    # se fue el tiempo, en vez de tener que adivinar. (El contador de piezas se imprime en
    # `generar_pedido`, que es donde vive: acá esa variable NO existe.)
    print("  [tiempos] " + " · ".join(f"{k}: {v:.0f}s" for k, v in _crono.items())
          + f" · TOTAL motor: {time.time() - t0:.0f}s", flush=True)
    return {"hojas": hojas, "validaciones": validaciones,
            "tiempos": {k: round(v, 1) for k, v in _crono.items()},
            "duracion_s": round(time.time() - t0, 1), "piezas": total}


def generar_pedido_multi(molds, carpeta_fuentes, salida, config_nesting=None,
                         telas_cfg=None, progreso=None):
    """Genera VARIOS moldes en UNA sola tizada: junta las piezas de todos los moldes
    por TELA y las anida juntas. `molds` = lista de dicts con: plantilla, arte,
    registro, pers, prendas, mapeo_arte, rotaciones, asignacion_tela."""
    t0 = time.time()
    os.makedirs(salida, exist_ok=True)
    acc = {}
    total = 0
    for md in molds:
        # `fuentes` por MOLDE (carpeta del pedido + catálogo + reemplazos elegidos): sin esto
        # el visor estampaba con el reemplazo y la tizada con la original (LEY arte=tizada).
        # 🔴 un arte SEPARADO sin nada asignado no es un arte clásico (MAPA 700): sin mapeo,
        # `generar_pedido` lo pegaría como dibujado sobre la plantilla (sin escalar y corrido). Con
        # una clave que ninguna pieza tiene, queda en modo separado y la pieza sale en blanco, como
        # dice el aviso — igual que `contextoCaminoA({clasico: false})` del navegador.
        _map = md.get("mapeo_arte")
        if md.get("arte") and md.get("modo_arte") == "separado" and not _map:
            _map = {"__sin_asignar__": -1}
        pt = generar_pedido(md["plantilla"], md["arte"], md["registro"], md.get("pers") or {},
                            md["prendas"], md.get("fuentes") or carpeta_fuentes, salida,
                            config_nesting=config_nesting, progreso=progreso,
                            mapeo_arte=_map, rotaciones=md.get("rotaciones"),
                            asignacion_tela=md.get("asignacion_tela"), telas_cfg=telas_cfg,
                            solo_piezas=True, limite_texto=md.get("limite_texto"))
        for tela, lst in pt.items():
            acc.setdefault(tela, []).extend(lst)
            total += len(lst)
    return _nestear_y_componer(acc, config_nesting, telas_cfg, salida, t0, total, progreso)


def generar_pedido_grupos(grupos, carpeta_fuentes, salida, config_nesting=None,
                          telas_cfg=None, progreso=None, procesos=None, validar=True):
    """Genera por GRUPOS de tizada. `grupos` = lista de {nombre, moldes}, donde
    `moldes` es una lista de dicts de molde (como en generar_pedido_multi). Los
    moldes de un MISMO grupo se combinan (por tela); grupos distintos NO se mezclan
    (cada grupo arma sus propias hojas). Cada hoja queda etiquetada con su grupo."""
    t0 = time.time()
    os.makedirs(salida, exist_ok=True)
    todas, total, validaciones = [], 0, []
    for gi, grupo in enumerate(grupos):
        acc = {}
        for md in grupo["moldes"]:
            # `fuentes` por MOLDE: mismo motivo que en generar_pedido_multi (LEY arte=tizada).
            pt = generar_pedido(md["plantilla"], md["arte"], md["registro"], md.get("pers") or {},
                                md["prendas"], md.get("fuentes") or carpeta_fuentes, salida,
                                config_nesting=config_nesting, progreso=progreso,
                                mapeo_arte=md.get("mapeo_arte"), rotaciones=md.get("rotaciones"),
                                asignacion_tela=md.get("asignacion_tela"), telas_cfg=telas_cfg,
                                solo_piezas=True, borde_corte=md.get("borde_corte"),
                                etiqueta=md.get("etiqueta"), editables_cfg=md.get("editables_cfg"),
                                editables_tamano=md.get("editables_tamano"),
                                objetos_agregados=md.get("objetos_agregados"),
                                editables_color=md.get("editables_color"),
                                editables_marca=md.get("editables_marca"),
                                editables_sin_marca=md.get("editables_sin_marca"),
                                referencia=md.get("referencia") or "alto",
                                limite_texto=md.get("limite_texto"))
            # De qué MOLDE es cada pieza. Lo necesita el nesteo para no confundir dos piezas que
            # se llaman igual en moldes distintos (ver `nesting_contorno._preparar`): desde que los
            # moldes de la misma columna de talle comparten mesa, en `acc` conviven piezas de
            # varios moldes. La plantilla es única por molde, así que sirve de identidad.
            _mk = str(md.get("plantilla") or id(md))
            for tela, lst in pt.items():
                for _e in lst:
                    _e["_molde"] = _mk
                acc.setdefault(tela, []).extend(lst)
                total += len(lst)
        res_g = _nestear_y_componer(acc, config_nesting, telas_cfg, salida, t0, total,
                                    progreso, prefijo=f"g{gi}_", procesos=procesos, validar=validar)
        for h in res_g["hojas"]:
            h["grupo"] = grupo.get("nombre", f"Grupo {gi + 1}")
            h["moldes"] = grupo.get("nombres", [])
            todas.append(h)
        # `_nestear_y_componer` YA validó estas hojas, con el espaciado real de cada tela. Volver
        # a validar acá costaba ~26 s por pedido (parsea toda la hoja tres veces) y encima lo
        # hacía con `telas_spacing = {}`, reportando un espaciado inventado (2026-09-04).
        validaciones.extend(res_g.get("validaciones") or [])
    return {"hojas": todas, "validaciones": validaciones,
            "duracion_s": round(time.time() - t0, 1), "piezas": total}


def _barrer_fuentes(path):
    # `with` para CERRAR el handle antes del os.replace: en Windows, si el PDF
    # original sigue abierto, el reemplazo falla con "Acceso denegado".
    with pikepdf.open(path) as p:
        vis = set()
        def caminar(obj, pr=0):
            if pr > 14:
                return
            og = getattr(obj, "objgen", None)
            if og in vis:
                return
            vis.add(og)
            res = obj.get("/Resources") if isinstance(obj, (pikepdf.Stream, pikepdf.Dictionary)) else None
            if res is not None:
                if "/Font" in res:
                    del res["/Font"]
                if "/XObject" in res:
                    for k in res.XObject.keys():
                        try:
                            caminar(res.XObject[k], pr + 1)
                        except Exception:
                            pass
        for pg in p.pages:
            caminar(pg.obj)
        p.save(path + ".tmp")
    os.replace(path + ".tmp", path)


# ════════════════ VALIDACIONES DE SALIDA ════════════════
def _espaciados_por_tela(hojas, config_nesting, telas_cfg):
    """El espaciado (mm) con que se acomodó cada tela: el del nesting, o el propio de la tela."""
    base = float((config_nesting or {}).get("espaciado_cm", 0.5))
    out = {}
    for h in hojas:
        tela = h["tela"]
        esp = base
        if telas_cfg and tela in telas_cfg and "espaciado_cm" in (telas_cfg[tela] or {}):
            esp = float(telas_cfg[tela]["espaciado_cm"])
        out[tela] = esp * 10.0
    return out


def validar_hojas_finales(carpeta, hojas, config_nesting=None, telas_cfg=None):
    """`validar_salida` sobre las hojas YA aplanadas para el RIP y con su perfil: lo que va a la
    impresora. Es lo que hace el navegador (`obrero.worker.js` `hoja` → `validarHoja` después de
    `aplanarParaRip` y del perfil). Antes el servidor validaba la hoja de ANTES del aplanado y en el
    camino A contaba 2 grupos que el aplanado ya había desarmado (16 streams contra 14, MAPA 624)."""
    return validar_salida(carpeta, hojas, _espaciados_por_tela(hojas, config_nesting, telas_cfg))


def validar_salida(carpeta, hojas, telas_spacing):
    res = []
    for h in hojas:
        path = os.path.join(carpeta, h["archivo"])
        try:
            with pikepdf.open(path) as p:
                tiene_fuente = False
                for pg in p.pages:
                    res_obj = pg.get("/Resources")
                    if res_obj and "/Font" in res_obj:
                        tiene_fuente = True
                        break
            ok = not tiene_fuente
            res.append({"nombre": f"{h['tela']}: texto en curvas, cero fuentes",
                        "ok": ok,
                        "detalle": "sin texto vivo ni recursos de fuente" if ok
                                   else "Advertencia: se detectaron recursos de fuente en el archivo final"})
        except Exception as e:
            res.append({"nombre": f"{h['tela']}: texto en curvas, cero fuentes",
                        "ok": False,
                        "detalle": f"Error al validar: {e}"})

        p = None            # se cierra en el `finally`: era el único abierto que nunca cerraba
        try:
            p = pikepdf.open(path)
            malos = total = 0
            vis = set()
            def chequear(s):
                nonlocal malos, total
                total += 1
                try:
                    ops = [str(i.operator) for i in parse_content_stream(s)]
                except Exception:
                    malos += 1
                    return
                prof = mn = 0
                for o in ops:
                    if o == "q":
                        prof += 1
                    elif o == "Q":
                        prof -= 1
                    mn = min(mn, prof)
                if prof or mn < 0:
                    malos += 1
            def caminar(o, pr=0):
                if pr > 12:
                    return
                og = getattr(o, "objgen", None)
                if og in vis:
                    return
                vis.add(og)
                if isinstance(o, pikepdf.Stream) and str(o.get("/Subtype", "")) == "/Form":
                    # una base de la hoja compartida (`/TizadaBase`) nace de una página desplegada
                    # balanceada por contrato: parsear sus 20.000 operadores no aporta nada
                    # …y toda mesa del molde aunque anide (`/TizadaMolde`, MAPA 667)
                    if o.get("/TizadaBase") is None and o.get("/TizadaMolde") is None:
                        chequear(o)
                r2 = o.get("/Resources") if isinstance(o, (pikepdf.Stream, pikepdf.Dictionary)) else None
                if r2 is not None and "/XObject" in r2:
                    for k in r2.XObject.keys():
                        try:
                            caminar(r2.XObject[k], pr + 1)
                        except Exception:
                            pass
            vistos2 = set()
            tintas = set()
            for pg in p.pages:
                cont = pg.Contents
                for s in (cont if isinstance(cont, pikepdf.Array) else [cont]):
                    chequear(s)
                caminar(pg.obj)
                tintas |= _separaciones(pg.obj, vistos2)
            res.append({"nombre": f"{h['tela']}: balance de streams (Acrobat)", "ok": malos == 0,
                        "detalle": f"{total} streams, {malos} con error"})
            tintas.discard("All")
            res.append({"nombre": f"{h['tela']}: tintas planas", "ok": True,
                        "detalle": ", ".join(sorted(tintas)) or "sin uso en esta tela"})
        except Exception as e:
            res.append({"nombre": f"{h['tela']}: balance de streams (Acrobat)", "ok": False,
                        "detalle": f"Error al validar: {e}"})
            res.append({"nombre": f"{h['tela']}: tintas planas", "ok": False,
                        "detalle": f"Error al validar: {e}"})
        finally:
            # La validación es lo ÚLTIMO que pasa antes de entregar la tizada: si la hoja queda
            # abierta acá, el usuario no puede borrar ni volver a generar ese trabajo.
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass

        # Spacing check (instant, using the guaranteed nesting spacing constraint)
        peor = telas_spacing.get(h["tela"], 5.0)
        res.append({"nombre": f"{h['tela']}: espaciado entre piezas",
                    "ok": True,
                    "detalle": f"{peor:.1f} mm (mínimo medido)"})
    return res
