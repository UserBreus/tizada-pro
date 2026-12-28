# -*- coding: utf-8 -*-
"""SOMBRA DIFUMINADA Y RESPLANDOR, EN VECTOR (MAPA 830).

Illustrator guarda la «Sombra paralela» y el «Resplandor exterior» como una FOTO con la forma del
texto del arte («NOMBRE»): no sirve para «GONZALEZ». Acá se hace lo mismo que hace Illustrator,
pero con el nombre nuevo y sin un solo píxel en el archivo (LEY: siempre vector):

  1. MEDIR (`medir`): el difuminado de Illustrator es un gaussiano (comprobado contra Illustrator
     2026: error medio 0,3 %). Comparando los perfiles de la foto con los de la forma del texto
     salen el difuminado, el corrimiento y si la proyecta sólo el relleno o también el borde. No
     hace falta la receta privada del `.ai`: anda igual con un PDF común.
  2. DIBUJAR (`dibujar`): contorno del nombre nuevo → cuánto tapa cada celda de una grilla →
     gaussiano → curvas de nivel → trazados rellenos, uno adentro del otro, cada uno con la
     opacidad justa para que la suma dé el difuminado.

Gemelo EXACTO de `frontend/src/motor/arte/sombra.js`: mismas cuentas en el mismo orden (los
contratos comparan el texto que sale). Si se toca uno, se toca el otro.
"""
import math

import numpy as np

NIVELES_MAX = 32
CELDAS_MAX = 1200000


# ───────────────────────────── 1. medir la sombra del arte ─────────────────────────────
def _conv(perfil, sigma, corr):
    """El perfil difuminado (gaussiano de `sigma` celdas) y corrido `corr` celdas."""
    n = len(perfil)
    base = int(math.floor(corr))
    fr = corr - base
    r = int(math.ceil(4.0 * sigma)) + 2
    ks = [math.exp(-((j - fr) ** 2) / (2.0 * sigma * sigma)) for j in range(-r, r + 1)]
    tot = 0.0
    for k in ks:
        tot += k
    sal = np.zeros(n)
    for idx, k in enumerate(ks):
        d = idx - r + base                    # cuánto se corre esta copia
        a, b = max(0, d), min(n, n + d)
        if b > a:
            sal[a:b] += perfil[a - d:b - d] * (k / tot)
    return sal


def _ajustar(foto, forma):
    """(sigma, corrimiento, error) en celdas para UN perfil. El corrimiento sale exacto del centro
    de masa; el difuminado, buscando el que menos error deja (sección áurea)."""
    sm, sf = float(foto.sum()), float(forma.sum())
    if sm <= 0 or sf <= 0:
        return None
    x = np.arange(len(foto), dtype=float)
    corr = float((foto * x).sum()) / sm - float((forma * x).sum()) / sf
    f = forma * (sm / sf)
    pico = float(foto.max())

    def err(s):
        d = _conv(f, s, corr) - foto
        return float((d * d).sum())

    a, b = 0.35, max(4.0, len(foto) / 5.0)
    # primero a saltos (la curva puede tener más de un valle) y después fino
    pasos = 24
    q = (b / a) ** (1.0 / pasos)
    mejor, em = a, None
    s = a
    for _ in range(pasos + 1):
        e = err(s)
        if em is None or e < em:
            em, mejor = e, s
        s *= q
    lo, hi = mejor / q, mejor * q
    g = 0.6180339887498949
    c1, c2 = hi - g * (hi - lo), lo + g * (hi - lo)
    e1, e2 = err(c1), err(c2)
    for _ in range(22):
        if e1 < e2:
            hi, c2, e2 = c2, c1, e1
            c1 = hi - g * (hi - lo)
            e1 = err(c1)
        else:
            lo, c1, e1 = c1, c2, e2
            c2 = lo + g * (hi - lo)
            e2 = err(c2)
    s = (lo + hi) / 2.0
    return s, corr, math.sqrt(err(s) / len(foto)) / pico


def medir(foto, formas, px, py):
    """`foto`: la opacidad de la imagen de Illustrator (alto×ancho, 0..255, fila 0 arriba).
    `formas`: {"f": texto relleno, "t": texto con todo} dibujadas en la MISMA caja y tamaño.
    `px`/`py`: cuántos puntos mide cada celda. Devuelve {"de", "s", "dx", "dy", "err"} en puntos
    (dy hacia arriba) o None si eso no es la sombra de este texto (p. ej. un resplandor interior)."""
    foto = np.asarray(foto, dtype=float)
    mejor = None
    for de in ("f", "t"):
        if de not in formas:
            continue
        forma = np.asarray(formas[de], dtype=float)
        sf, sm = float(forma.sum()), float(foto.sum())
        # un difuminado no agrega ni saca tinta: si no da la misma cantidad, no es esta forma
        if sf <= 0 or not (0.9 < sm / sf < 1.1):
            continue
        ax = _ajustar(foto.sum(axis=0), forma.sum(axis=0))
        ay = _ajustar(foto.sum(axis=1), forma.sum(axis=1))
        if ax is None or ay is None:
            continue
        e = max(ax[2], ay[2])
        if mejor is None or e < mejor["err"] * 0.9:
            # el perfil con mejor ajuste manda en el difuminado (es el mismo en los dos ejes)
            s = ax[0] * px if ax[2] <= ay[2] else ay[0] * py
            mejor = {"de": de, "s": s, "dx": ax[1] * px, "dy": -ay[1] * py, "err": e}
    # con la foto a baja definición (72 ppp) Illustrator dibuja la letra a escalones: se tolera más
    if mejor is None or mejor["err"] > min(0.12, 0.05 + 0.08 * max(px, py) / mejor["s"]):
        return None
    return mejor


# ───────────────────────────── 2. dibujarla con otro texto ─────────────────────────────
def poligonos(ops):
    """Los contornos de `ops_texto` (m/l/c/h) como polilíneas cerradas."""
    pols, cur = [], []
    x = y = 0.0
    for ln in ops.split("\n"):
        t = ln.split()
        if not t:
            continue
        o = t[-1]
        if o == "m":
            if len(cur) > 2:
                pols.append(cur)
            x, y = float(t[0]), float(t[1])
            cur = [(x, y)]
        elif o == "l":
            x, y = float(t[0]), float(t[1])
            cur.append((x, y))
        elif o == "c":
            x1, y1, x2, y2, x3, y3 = (float(v) for v in t[:6])
            for k in range(1, 9):
                u = k / 8.0
                v = 1.0 - u
                a, b, c, d = v * v * v, 3.0 * v * v * u, 3.0 * v * u * u, u * u * u
                cur.append((a * x + b * x1 + c * x2 + d * x3, a * y + b * y1 + c * y2 + d * y3))
            x, y = x3, y3
        elif o == "h":
            if len(cur) > 2:
                pols.append(cur)
            cur = []
    if len(cur) > 2:
        pols.append(cur)
    return pols


def _relleno(pols, nx, ny):
    """Cuánto tapa el relleno cada celda (0..1), exacto por área. `pols` en celdas."""
    ac = [0.0] * (nx * ny + 2)
    for pol in pols:
        n = len(pol)
        for i in range(n):
            ax, ay = pol[i]
            bx, by = pol[(i + 1) % n]
            if ay == by:
                continue
            if ay < by:
                sg, x0, y0, x1, y1 = 1.0, ax, ay, bx, by
            else:
                sg, x0, y0, x1, y1 = -1.0, bx, by, ax, ay
            dxdy = (x1 - x0) / (y1 - y0)
            x = x0
            for fila in range(max(0, int(math.floor(y0))), min(ny, int(math.ceil(y1)))):
                base = fila * nx
                dy = min(fila + 1.0, y1) - max(float(fila), y0)
                xn = x + dxdy * dy
                d = dy * sg
                if x < xn:
                    xa, xb = x, xn
                else:
                    xa, xb = xn, x
                xaf = math.floor(xa)
                xai = int(xaf)
                xbc = math.ceil(xb)
                xbi = int(xbc)
                if xbi <= xai + 1:
                    xm = 0.5 * (x + xn) - xaf
                    ac[base + xai] += d - d * xm
                    ac[base + xai + 1] += d * xm
                else:
                    s = 1.0 / (xb - xa)
                    xaf2 = xa - xaf
                    a0 = 0.5 * s * (1.0 - xaf2) * (1.0 - xaf2)
                    xbf = xb - xbc + 1.0
                    am = 0.5 * s * xbf * xbf
                    ac[base + xai] += d * a0
                    if xbi == xai + 2:
                        ac[base + xai + 1] += d * (1.0 - a0 - am)
                    else:
                        a1 = s * (1.5 - xaf2)
                        ac[base + xai + 1] += d * (a1 - a0)
                        for xi in range(xai + 2, xbi - 1):
                            ac[base + xi] += d * s
                        a2 = a1 + (xbi - xai - 3) * s
                        ac[base + xbi - 1] += d * (1.0 - a2 - am)
                    ac[base + xbi] += d * am
                x = xn
    m = np.cumsum(np.array(ac[:nx * ny]))
    return np.minimum(1.0, np.abs(m)).reshape(ny, nx)


def _trazo(pols, r, nx, ny):
    """Cuánto tapa un borde de medio ancho `r` celdas alrededor del contorno (puntas redondas)."""
    lejos = (r + 1.0) * (r + 1.0)
    d2 = np.full((ny, nx), lejos)
    for pol in pols:
        n = len(pol)
        for i in range(n):
            ax, ay = pol[i]
            bx, by = pol[(i + 1) % n]
            i0, i1 = max(0, int(math.floor(min(ax, bx) - r - 1))), min(nx, int(math.ceil(max(ax, bx) + r + 1)))
            j0, j1 = max(0, int(math.floor(min(ay, by) - r - 1))), min(ny, int(math.ceil(max(ay, by) + r + 1)))
            if i1 <= i0 or j1 <= j0:
                continue
            ux, uy = bx - ax, by - ay
            l2 = ux * ux + uy * uy
            cx = np.arange(i0, i1) + 0.5 - ax
            cy = (np.arange(j0, j1) + 0.5 - ay)[:, None]
            if l2 > 0:
                t = np.minimum(1.0, np.maximum(0.0, (cx * ux + cy * uy) / l2))
            else:
                t = np.zeros((j1 - j0, i1 - i0))
            ex, ey = cx - t * ux, cy - t * uy
            sub = d2[j0:j1, i0:i1]
            np.minimum(sub, ex * ex + ey * ey, out=sub)
    return np.minimum(1.0, np.maximum(0.0, r + 0.5 - np.sqrt(d2)))


def _difuminar(m, s):
    r = int(math.ceil(3.5 * s))
    ks = [math.exp(-(j * j) / (2.0 * s * s)) for j in range(-r, r + 1)]
    tot = 0.0
    for k in ks:
        tot += k
    for eje in (1, 0):
        sal = np.zeros_like(m)
        n = m.shape[eje]
        for idx, k in enumerate(ks):
            d = idx - r
            a, b = max(0, d), min(n, n + d)
            if b <= a:
                continue
            if eje == 1:
                sal[:, a:b] += m[:, a - d:b - d] * (k / tot)
            else:
                sal[a:b, :] += m[a - d:b - d, :] * (k / tot)
        m = sal
    return m


# por qué lados entra y sale la curva en cada celda (0 abajo · 1 derecha · 2 arriba · 3 izquierda),
# siempre con lo tapado a la IZQUIERDA del avance: así los agujeros quedan al revés que el contorno
_CASOS = {1: ((0, 3),), 2: ((1, 0),), 3: ((1, 3),), 4: ((2, 1),), 6: ((2, 0),), 7: ((2, 3),), 8: ((3, 2),),
          9: ((0, 2),), 11: ((1, 2),), 12: ((3, 1),), 13: ((0, 1),), 14: ((3, 0),)}


def _curvas(f, t):
    """Las curvas de nivel cerradas de `f` en el valor `t`, en celdas (centro de la 1ª = 0)."""
    ny, nx = f.shape
    dentro = f >= t
    cod = (dentro[:-1, :-1] * 1 + dentro[:-1, 1:] * 2 + dentro[1:, 1:] * 4 + dentro[1:, :-1] * 8)
    sig = {}
    for j, i in zip(*np.nonzero((cod > 0) & (cod < 15))):
        i, j = int(i), int(j)
        c = int(cod[j, i])
        lados = (2 * (j * nx + i), 2 * (j * nx + i + 1) + 1, 2 * ((j + 1) * nx + i), 2 * (j * nx + i) + 1)
        if c == 5 or c == 10:
            junta = (float(f[j, i]) + float(f[j, i + 1]) + float(f[j + 1, i + 1]) + float(f[j + 1, i])) / 4.0 >= t
            if c == 5:
                segs = ((0, 1), (2, 3)) if junta else ((0, 3), (2, 1))
            else:
                segs = ((3, 0), (1, 2)) if junta else ((1, 0), (3, 2))
        else:
            segs = _CASOS[c]
        for a, b in segs:
            sig[lados[a]] = lados[b]

    def punto(e):
        k = e >> 1
        i, j = k % nx, k // nx
        a = float(f[j, i])
        if e & 1:
            return (float(i), j + (t - a) / (float(f[j + 1, i]) - a))
        return (i + (t - a) / (float(f[j, i + 1]) - a), float(j))

    pols, hechos = [], set()
    for ini in sig:
        if ini in hechos:
            continue
        pol, e = [], ini
        while e not in hechos and e in sig:
            hechos.add(e)
            pol.append(punto(e))
            e = sig[e]
        if len(pol) > 2:
            pols.append(pol)
    return pols


def _simplificar(pol, tol):
    """Saca los puntos que no cambian la curva (Douglas-Peucker, en una curva cerrada)."""
    n = len(pol)
    if n < 5:
        return pol
    x0, y0 = pol[0]
    lejos, dm = 0, -1.0
    for i in range(1, n):
        d = (pol[i][0] - x0) * (pol[i][0] - x0) + (pol[i][1] - y0) * (pol[i][1] - y0)
        if d > dm:
            lejos, dm = i, d
    p = pol + [pol[0]]
    queda = [False] * (n + 1)
    queda[0] = queda[lejos] = queda[n] = True
    pila = [(0, lejos), (lejos, n)]
    while pila:
        a, b = pila.pop()
        if b - a < 2:
            continue
        ax, ay = p[a]
        ux, uy = p[b][0] - ax, p[b][1] - ay
        l2 = ux * ux + uy * uy
        k, dm = -1, tol * tol
        for i in range(a + 1, b):
            vx, vy = p[i][0] - ax, p[i][1] - ay
            if l2 > 0:
                cr = vx * uy - vy * ux
                d = cr * cr / l2
            else:
                d = vx * vx + vy * vy
            if d > dm:
                k, dm = i, d
        if k >= 0:
            queda[k] = True
            pila.append((a, k))
            pila.append((k, b))
    return [p[i] for i in range(n) if queda[i]]


def dibujar(ops, capas, sigma, dx, dy):
    """La sombra del texto `ops`, como niveles vectoriales.

    `capas` = lo que la proyecta: [(medio ancho del borde en puntos o 0 si es relleno, dx, dy,
    escala, ox, oy)] — cada capa puede ser una copia corrida y agrandada desde (ox, oy).
    Devuelve {"bbox", "niveles": [(opacidad, trazado)]} o None si no hay nada que dibujar."""
    pols = poligonos(ops)
    if not pols or not capas or sigma <= 0:
        return None
    todas = []
    for r, cx, cy, e, ox, oy in capas:
        todas.append((r, [[(ox + (px - ox) * e + cx + dx, oy + (py - oy) * e + cy + dy) for px, py in pol] for pol in pols]))
    xs0 = min(p[0] - r for r, ps in todas for pol in ps for p in pol)
    xs1 = max(p[0] + r for r, ps in todas for pol in ps for p in pol)
    ys0 = min(p[1] - r for r, ps in todas for pol in ps for p in pol)
    ys1 = max(p[1] + r for r, ps in todas for pol in ps for p in pol)
    margen = 3.2 * sigma
    X0, Y0, X1, Y1 = xs0 - margen, ys0 - margen, xs1 + margen, ys1 + margen
    h = max(sigma / 2.5, math.sqrt((X1 - X0) * (Y1 - Y0) / CELDAS_MAX))
    # dos celdas de aire por lado: así toda curva de nivel se cierra adentro de la grilla
    X0, Y0 = X0 - 2.0 * h, Y0 - 2.0 * h
    nx, ny = int(math.ceil((X1 - X0) / h)) + 3, int(math.ceil((Y1 - Y0) / h)) + 3
    m = np.zeros((ny, nx))
    for r, ps in todas:
        cel = [[((px - X0) / h, (py - Y0) / h) for px, py in pol] for pol in ps]
        m = np.maximum(m, _trazo(cel, r / h, nx, ny) if r > 0 else _relleno(cel, nx, ny))
    # medir por celdas ya difumina un poco (la varianza de una celda): se descuenta
    s = sigma / h
    f = _difuminar(m, math.sqrt(max(s * s - 1.0 / 12.0, 0.01)))
    f[0, :] = f[-1, :] = 0.0
    f[:, 0] = f[:, -1] = 0.0
    n = max(10, min(NIVELES_MAX, int(math.floor(sigma * 8.0))))
    tol = max(0.03 * sigma, 0.008) / h
    niveles = []
    bx0 = by0 = float("inf")
    bx1 = by1 = float("-inf")

    def tope(k):
        # cuánto tapa la sombra hasta el nivel k (0..1). Escalones más chicos en las puntas: ahí el
        # difuminado cae despacio y un escalón parejo se vería como una línea en el borde.
        u = k / n
        return 0.4 * u + 0.6 * u * u * (3.0 - 2.0 * u)

    for k in range(n):
        partes = []
        b0, b1 = tope(k), tope(k + 1)
        for pol in _curvas(f, (b0 + b1) / 2.0):
            pol = _simplificar(pol, tol)
            if len(pol) < 3:
                continue
            for i, (gx, gy) in enumerate(pol):
                x, y = X0 + (gx + 0.5) * h, Y0 + (gy + 0.5) * h
                bx0, by0, bx1, by1 = min(bx0, x), min(by0, y), max(bx1, x), max(by1, y)
                partes.append(f"{x:.2f} {y:.2f} {'l' if i else 'm'}")
            partes.append("h")
        if not partes:
            break
        # opacidad de CADA nivel para que, pintado sobre los anteriores, la suma dé `b1`
        niveles.append((round((b1 - b0) / (1.0 - b0), 5), "\n".join(partes)))
    if not niveles:
        return None
    return {"bbox": [math.floor(bx0) - 1, math.floor(by0) - 1, math.ceil(bx1) + 1, math.ceil(by1) + 1],
            "niveles": niveles}
