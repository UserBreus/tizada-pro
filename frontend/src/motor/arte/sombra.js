// SOMBRA DIFUMINADA Y RESPLANDOR, EN VECTOR (MAPA 830). Gemelo EXACTO de `sombra_vector.py`: mismas
// cuentas en el mismo orden (los contratos comparan el texto que sale). Si se toca uno, se toca el otro.
//
// Illustrator guarda la «Sombra paralela» y el «Resplandor exterior» como una FOTO con la forma del
// texto del arte («NOMBRE»): no sirve para «GONZALEZ». Acá se MIDE esa foto (cuánto difumina, cuánto
// corre) y se DIBUJA de nuevo con el nombre que toque, como trazados rellenos uno adentro del otro:
// ni un píxel en el archivo (LEY: siempre vector). El porqué de cada paso está en el Python.
import { pyRound, pyFixed } from '../py.js'

const NIVELES_MAX = 32
const CELDAS_MAX = 1200000

// ─── 1. medir la sombra del arte ─────────────────────────────────────────────────────────────
/** El perfil difuminado (gaussiano de `sigma` celdas) y corrido `corr` celdas. */
function conv(perfil, sigma, corr) {
  const n = perfil.length
  const base = Math.floor(corr), fr = corr - base
  const r = Math.ceil(4.0 * sigma) + 2
  const ks = []
  let tot = 0.0
  for (let j = -r; j <= r; j++) { const k = Math.exp(-((j - fr) ** 2) / (2.0 * sigma * sigma)); ks.push(k); tot += k }
  const sal = new Float64Array(n)
  for (let idx = 0; idx < ks.length; idx++) {
    const d = idx - r + base, w = ks[idx] / tot
    const a = Math.max(0, d), b = Math.min(n, n + d)
    for (let i = a; i < b; i++) sal[i] += perfil[i - d] * w
  }
  return sal
}

const suma = (v) => { let s = 0.0; for (let i = 0; i < v.length; i++) s += v[i]; return s }

/** [sigma, corrimiento, error] en celdas para UN perfil (`_ajustar`). */
function ajustar(foto, forma) {
  const sm = suma(foto), sf = suma(forma)
  if (sm <= 0 || sf <= 0) return null
  const n = foto.length
  let c1m = 0.0, c1f = 0.0, pico = 0.0
  for (let i = 0; i < n; i++) { c1m += foto[i] * i; c1f += forma[i] * i; if (foto[i] > pico) pico = foto[i] }
  const corr = c1m / sm - c1f / sf
  const f = Float64Array.from(forma, (v) => v * (sm / sf))
  const err = (s) => {
    const d = conv(f, s, corr)
    let e = 0.0
    for (let i = 0; i < n; i++) e += (d[i] - foto[i]) * (d[i] - foto[i])
    return e
  }
  const a = 0.35, b = Math.max(4.0, n / 5.0)
  const pasos = 24
  const q = (b / a) ** (1.0 / pasos)
  let mejor = a, em = null, s = a
  for (let i = 0; i <= pasos; i++) {
    const e = err(s)
    if (em === null || e < em) { em = e; mejor = s }
    s *= q
  }
  let lo = mejor / q, hi = mejor * q
  const g = 0.6180339887498949
  let c1 = hi - g * (hi - lo), c2 = lo + g * (hi - lo)
  let e1 = err(c1), e2 = err(c2)
  for (let i = 0; i < 22; i++) {
    if (e1 < e2) { hi = c2; c2 = c1; e2 = e1; c1 = hi - g * (hi - lo); e1 = err(c1) }
    else { lo = c1; c1 = c2; e1 = e2; c2 = lo + g * (hi - lo); e2 = err(c2) }
  }
  s = (lo + hi) / 2.0
  return [s, corr, Math.sqrt(err(s) / n) / pico]
}

function perfiles(m, w, h) {
  const x = new Float64Array(w), y = new Float64Array(h)
  for (let j = 0, k = 0; j < h; j++) for (let i = 0; i < w; i++, k++) { x[i] += m[k]; y[j] += m[k] }
  return [x, y]
}

/**
 * `medir`: `foto` = la opacidad de la imagen de Illustrator (w·h, 0..255, fila 0 arriba) y `formas` =
 * {f: texto relleno, t: texto con todo}, dibujadas en la MISMA caja. Devuelve {de, s, dx, dy, err} en
 * puntos (dy hacia arriba), o null si eso no es la sombra de este texto.
 */
export function medir(foto, formas, w, h, px, py) {
  const [fx, fy] = perfiles(foto, w, h)
  const sm = suma(fx)
  let mejor = null
  for (const de of ['f', 't']) {
    if (!formas[de]) continue
    const [gx, gy] = perfiles(formas[de], w, h)
    const sf = suma(gx)
    // un difuminado no agrega ni saca tinta: si no da la misma cantidad, no es esta forma
    if (sf <= 0 || !(sm / sf > 0.9 && sm / sf < 1.1)) continue
    const ax = ajustar(fx, gx), ay = ajustar(fy, gy)
    if (!ax || !ay) continue
    const e = Math.max(ax[2], ay[2])
    if (mejor === null || e < mejor.err * 0.9) {
      const s = ax[2] <= ay[2] ? ax[0] * px : ay[0] * py
      mejor = { de, s, dx: ax[1] * px, dy: -ay[1] * py, err: e }
    }
  }
  if (mejor === null || mejor.err > Math.min(0.12, 0.05 + 0.08 * Math.max(px, py) / mejor.s)) return null
  return mejor
}

// ─── 2. dibujarla con otro texto ─────────────────────────────────────────────────────────────
/** Los contornos de `opsTexto` (m/l/c/h) como polilíneas cerradas. */
function poligonos(ops) {
  const pols = []
  let cur = [], x = 0.0, y = 0.0
  for (const ln of ops.split('\n')) {
    const t = ln.split(/\s+/).filter(Boolean)
    if (!t.length) continue
    const o = t[t.length - 1]
    if (o === 'm') {
      if (cur.length > 2) pols.push(cur)
      x = Number(t[0]); y = Number(t[1])
      cur = [[x, y]]
    } else if (o === 'l') {
      x = Number(t[0]); y = Number(t[1])
      cur.push([x, y])
    } else if (o === 'c') {
      const [x1, y1, x2, y2, x3, y3] = t.slice(0, 6).map(Number)
      for (let k = 1; k < 9; k++) {
        const u = k / 8.0, v = 1.0 - u
        const a = v * v * v, b = 3.0 * v * v * u, c = 3.0 * v * u * u, d = u * u * u
        cur.push([a * x + b * x1 + c * x2 + d * x3, a * y + b * y1 + c * y2 + d * y3])
      }
      x = x3; y = y3
    } else if (o === 'h') {
      if (cur.length > 2) pols.push(cur)
      cur = []
    }
  }
  if (cur.length > 2) pols.push(cur)
  return pols
}

/** Cuánto tapa el relleno cada celda (0..1), exacto por área. */
function relleno(pols, nx, ny) {
  const ac = new Float64Array(nx * ny + 2)
  for (const pol of pols) {
    const n = pol.length
    for (let i = 0; i < n; i++) {
      const [ax, ay] = pol[i], [bx, by] = pol[(i + 1) % n]
      if (ay === by) continue
      let sg, x0, y0, x1, y1
      if (ay < by) { sg = 1.0; x0 = ax; y0 = ay; x1 = bx; y1 = by } else { sg = -1.0; x0 = bx; y0 = by; x1 = ax; y1 = ay }
      const dxdy = (x1 - x0) / (y1 - y0)
      let x = x0
      for (let fila = Math.max(0, Math.floor(y0)); fila < Math.min(ny, Math.ceil(y1)); fila++) {
        const base = fila * nx
        const dy = Math.min(fila + 1.0, y1) - Math.max(fila, y0)
        const xn = x + dxdy * dy
        const d = dy * sg
        const xa = x < xn ? x : xn, xb = x < xn ? xn : x
        const xai = Math.floor(xa), xbi = Math.ceil(xb)
        if (xbi <= xai + 1) {
          const xm = 0.5 * (x + xn) - xai
          ac[base + xai] += d - d * xm
          ac[base + xai + 1] += d * xm
        } else {
          const s = 1.0 / (xb - xa)
          const xaf = xa - xai
          const a0 = 0.5 * s * (1.0 - xaf) * (1.0 - xaf)
          const xbf = xb - xbi + 1.0
          const am = 0.5 * s * xbf * xbf
          ac[base + xai] += d * a0
          if (xbi === xai + 2) ac[base + xai + 1] += d * (1.0 - a0 - am)
          else {
            const a1 = s * (1.5 - xaf)
            ac[base + xai + 1] += d * (a1 - a0)
            for (let xi = xai + 2; xi < xbi - 1; xi++) ac[base + xi] += d * s
            const a2 = a1 + (xbi - xai - 3) * s
            ac[base + xbi - 1] += d * (1.0 - a2 - am)
          }
          ac[base + xbi] += d * am
        }
        x = xn
      }
    }
  }
  const m = new Float64Array(nx * ny)
  let s = 0.0
  for (let i = 0; i < m.length; i++) { s += ac[i]; m[i] = Math.min(1.0, Math.abs(s)) }
  return m
}

/** Cuánto tapa un borde de medio ancho `r` celdas alrededor del contorno (puntas redondas). */
function trazo(pols, r, nx, ny) {
  const d2 = new Float64Array(nx * ny).fill((r + 1.0) * (r + 1.0))
  for (const pol of pols) {
    const n = pol.length
    for (let i = 0; i < n; i++) {
      const [ax, ay] = pol[i], [bx, by] = pol[(i + 1) % n]
      const i0 = Math.max(0, Math.floor(Math.min(ax, bx) - r - 1)), i1 = Math.min(nx, Math.ceil(Math.max(ax, bx) + r + 1))
      const j0 = Math.max(0, Math.floor(Math.min(ay, by) - r - 1)), j1 = Math.min(ny, Math.ceil(Math.max(ay, by) + r + 1))
      const ux = bx - ax, uy = by - ay
      const l2 = ux * ux + uy * uy
      for (let j = j0; j < j1; j++) {
        const cy = j + 0.5 - ay
        for (let k = i0; k < i1; k++) {
          const cx = k + 0.5 - ax
          const t = l2 > 0 ? Math.min(1.0, Math.max(0.0, (cx * ux + cy * uy) / l2)) : 0.0
          const ex = cx - t * ux, ey = cy - t * uy
          const d = ex * ex + ey * ey
          if (d < d2[j * nx + k]) d2[j * nx + k] = d
        }
      }
    }
  }
  for (let i = 0; i < d2.length; i++) d2[i] = Math.min(1.0, Math.max(0.0, r + 0.5 - Math.sqrt(d2[i])))
  return d2
}

function difuminar(m0, s, nx, ny) {
  const r = Math.ceil(3.5 * s)
  const ks = []
  let tot = 0.0
  for (let j = -r; j <= r; j++) { const k = Math.exp(-(j * j) / (2.0 * s * s)); ks.push(k); tot += k }
  let m = m0
  for (const eje of [1, 0]) {
    const sal = new Float64Array(nx * ny)
    const n = eje ? nx : ny
    for (let idx = 0; idx < ks.length; idx++) {
      const d = idx - r, w = ks[idx] / tot
      const a = Math.max(0, d), b = Math.min(n, n + d)
      if (b <= a) continue
      if (eje) for (let j = 0; j < ny; j++) for (let i = a, o = j * nx; i < b; i++) sal[o + i] += m[o + i - d] * w
      else for (let j = a; j < b; j++) for (let i = 0, o = j * nx, q = (j - d) * nx; i < nx; i++) sal[o + i] += m[q + i] * w
    }
    m = sal
  }
  return m
}

// por qué lados entra y sale la curva en cada celda (0 abajo · 1 derecha · 2 arriba · 3 izquierda),
// siempre con lo tapado a la IZQUIERDA del avance
const CASOS = { 1: [[0, 3]], 2: [[1, 0]], 3: [[1, 3]], 4: [[2, 1]], 6: [[2, 0]], 7: [[2, 3]], 8: [[3, 2]],
                9: [[0, 2]], 11: [[1, 2]], 12: [[3, 1]], 13: [[0, 1]], 14: [[3, 0]] }

/** Las curvas de nivel cerradas de `f` en el valor `t`, en celdas (centro de la 1ª = 0). */
function curvas(f, t, nx, ny) {
  const sig = new Map()
  for (let j = 0; j < ny - 1; j++) {
    for (let i = 0; i < nx - 1; i++) {
      const o = j * nx + i
      const c = (f[o] >= t ? 1 : 0) + (f[o + 1] >= t ? 2 : 0) + (f[o + nx + 1] >= t ? 4 : 0) + (f[o + nx] >= t ? 8 : 0)
      if (c === 0 || c === 15) continue
      const lados = [2 * o, 2 * (o + 1) + 1, 2 * (o + nx), 2 * o + 1]
      let segs = CASOS[c]
      if (c === 5 || c === 10) {
        const junta = (f[o] + f[o + 1] + f[o + nx + 1] + f[o + nx]) / 4.0 >= t
        if (c === 5) segs = junta ? [[0, 1], [2, 3]] : [[0, 3], [2, 1]]
        else segs = junta ? [[3, 0], [1, 2]] : [[1, 0], [3, 2]]
      }
      for (const [a, b] of segs) sig.set(lados[a], lados[b])
    }
  }
  const punto = (e) => {
    const k = e >> 1, i = k % nx, j = Math.floor(k / nx)
    const a = f[k]
    return (e & 1) ? [i, j + (t - a) / (f[k + nx] - a)] : [i + (t - a) / (f[k + 1] - a), j]
  }
  const pols = [], hechos = new Set()
  for (const ini of sig.keys()) {
    if (hechos.has(ini)) continue
    const pol = []
    let e = ini
    while (!hechos.has(e) && sig.has(e)) { hechos.add(e); pol.push(punto(e)); e = sig.get(e) }
    if (pol.length > 2) pols.push(pol)
  }
  return pols
}

/** Saca los puntos que no cambian la curva (Douglas-Peucker, en una curva cerrada). */
function simplificar(pol, tol) {
  const n = pol.length
  if (n < 5) return pol
  const [x0, y0] = pol[0]
  let lejos = 0, dm = -1.0
  for (let i = 1; i < n; i++) {
    const d = (pol[i][0] - x0) * (pol[i][0] - x0) + (pol[i][1] - y0) * (pol[i][1] - y0)
    if (d > dm) { lejos = i; dm = d }
  }
  const p = [...pol, pol[0]]
  const queda = new Uint8Array(n + 1)
  queda[0] = queda[lejos] = queda[n] = 1
  const pila = [[0, lejos], [lejos, n]]
  while (pila.length) {
    const [a, b] = pila.pop()
    if (b - a < 2) continue
    const [ax, ay] = p[a]
    const ux = p[b][0] - ax, uy = p[b][1] - ay
    const l2 = ux * ux + uy * uy
    let k = -1
    dm = tol * tol
    for (let i = a + 1; i < b; i++) {
      const vx = p[i][0] - ax, vy = p[i][1] - ay
      let d
      if (l2 > 0) { const cr = vx * uy - vy * ux; d = cr * cr / l2 } else d = vx * vx + vy * vy
      if (d > dm) { k = i; dm = d }
    }
    if (k >= 0) { queda[k] = 1; pila.push([a, k]); pila.push([k, b]) }
  }
  return pol.filter((_, i) => queda[i])
}

/**
 * `dibujar`: la sombra del texto `ops` como niveles vectoriales. `capas` = lo que la proyecta:
 * [[medio ancho del borde (0 = relleno), dx, dy, escala, ox, oy]]. Devuelve {bbox, niveles:
 * [[opacidad, trazado]]} o null.
 */
export function dibujar(ops, capas, sigma, dx, dy) {
  const pols = poligonos(ops)
  if (!pols.length || !capas.length || sigma <= 0) return null
  const todas = capas.map(([r, cx, cy, e, ox, oy]) =>
    [r, pols.map((pol) => pol.map(([px, py]) => [ox + (px - ox) * e + cx + dx, oy + (py - oy) * e + cy + dy]))])
  let X0 = Infinity, Y0 = Infinity, X1 = -Infinity, Y1 = -Infinity
  for (const [r, ps] of todas) for (const pol of ps) for (const [x, y] of pol) {
    X0 = Math.min(X0, x - r); X1 = Math.max(X1, x + r); Y0 = Math.min(Y0, y - r); Y1 = Math.max(Y1, y + r)
  }
  const margen = 3.2 * sigma
  X0 -= margen; Y0 -= margen; X1 += margen; Y1 += margen
  const h = Math.max(sigma / 2.5, Math.sqrt((X1 - X0) * (Y1 - Y0) / CELDAS_MAX))
  // dos celdas de aire por lado: así toda curva de nivel se cierra adentro de la grilla
  X0 -= 2.0 * h; Y0 -= 2.0 * h
  const nx = Math.ceil((X1 - X0) / h) + 3, ny = Math.ceil((Y1 - Y0) / h) + 3
  const m = new Float64Array(nx * ny)
  for (const [r, ps] of todas) {
    const cel = ps.map((pol) => pol.map(([px, py]) => [(px - X0) / h, (py - Y0) / h]))
    const c = r > 0 ? trazo(cel, r / h, nx, ny) : relleno(cel, nx, ny)
    for (let i = 0; i < m.length; i++) if (c[i] > m[i]) m[i] = c[i]
  }
  // medir por celdas ya difumina un poco (la varianza de una celda): se descuenta
  const s = sigma / h
  const f = difuminar(m, Math.sqrt(Math.max(s * s - 1.0 / 12.0, 0.01)), nx, ny)
  for (let i = 0; i < nx; i++) { f[i] = 0; f[(ny - 1) * nx + i] = 0 }
  for (let j = 0; j < ny; j++) { f[j * nx] = 0; f[j * nx + nx - 1] = 0 }
  const n = Math.max(10, Math.min(NIVELES_MAX, Math.floor(sigma * 8.0)))
  const tol = Math.max(0.03 * sigma, 0.008) / h
  // escalones más chicos en las puntas: ahí el difuminado cae despacio y uno parejo se vería
  const tope = (k) => { const u = k / n; return 0.4 * u + 0.6 * u * u * (3.0 - 2.0 * u) }
  const niveles = []
  let bx0 = Infinity, by0 = Infinity, bx1 = -Infinity, by1 = -Infinity
  for (let k = 0; k < n; k++) {
    const partes = []
    const b0 = tope(k), b1 = tope(k + 1)
    for (const cruda of curvas(f, (b0 + b1) / 2.0, nx, ny)) {
      const pol = simplificar(cruda, tol)
      if (pol.length < 3) continue
      pol.forEach(([gx, gy], i) => {
        const x = X0 + (gx + 0.5) * h, y = Y0 + (gy + 0.5) * h
        bx0 = Math.min(bx0, x); by0 = Math.min(by0, y); bx1 = Math.max(bx1, x); by1 = Math.max(by1, y)
        partes.push(`${pyFixed(x, 2)} ${pyFixed(y, 2)} ${i ? 'l' : 'm'}`)
      })
      partes.push('h')
    }
    if (!partes.length) break
    niveles.push([pyRound((b1 - b0) / (1.0 - b0), 5), partes.join('\n')])
  }
  if (!niveles.length) return null
  return { bbox: [Math.floor(bx0) - 1, Math.floor(by0) - 1, Math.ceil(bx1) + 1, Math.ceil(by1) + 1], niveles }
}
