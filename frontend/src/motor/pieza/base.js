// LA BASE DE UNA PIEZA DEL CAMINO B — PLAN_NAVEGADOR.md, etapa 3 (y la reusa la 4).
//
// Traducción de `motor_pedido._armar_base` (ramal `_camino_b`): la página de la pieza mide el
// contorno más el margen `B`, el dibujo es la mesa del molde desplegada (sólo la capa del talle)
// como Form XObject, recortada al contorno, y encima el borde de corte y la línea de corte que
// traía el archivo. Todo son OPERADORES de texto: acá se arman las mismas cadenas que arma
// Python (mismos `:.3f`, mismo orden), y el contrato las compara letra por letra.
//
// Coordenadas: el contorno viene en «crudas» del lienzo (y hacia arriba, `bbox_raw`); `S` es la
// escala del XObject (= `/UserUnit` de la mesa, `cont.user_unit`), `x0/y0` la esquina del contorno
// en crudas y `x0m/y0m` en coordenadas de dispositivo (`bbox_mu`, y hacia abajo), que es lo que
// usan los placeholders y las etiquetas.
import { guardarPdf } from '../pdf/guardar.js'
import { pyFixed, pyG } from '../py.js'
import { segmentosTiras } from '../molde/tiras.js'
import { normForma } from '../molde/formas.js'

export const MM = 2.83465            // puntos por mm (molde_real.MM)
export const CM = 28.3465            // puntos por cm (motor_pedido.CM)

/** `ops_cont`: el contorno como operadores de trazado, escalado por `S` y desplazado (dx, dy). */
export function opsCont(cont, S, dx = 0.0, dy = 0.0) {
  const fseg = (s) => {
    if (s[0] === 're') {
      // `re` es (x, y, ANCHO, ALTO): el desplazamiento va SÓLO a x e y (changelog 2026-09-07)
      const [x, y, w, h] = s.slice(1, 5)
      return `${pyFixed(x * S + dx, 3)} ${pyFixed(y * S + dy, 3)} ${pyFixed(w * S, 3)} ${pyFixed(h * S, 3)} re`
    }
    const nums = s.slice(1).map((v, i) => pyFixed(v * S + (i % 2 === 0 ? dx : dy), 3))
    return (nums.join(' ') + ' ' + s[0]).trim()
  }
  return cont.segmentos.map(fseg).join('\n')
}

/** `" ".join(f"{v:g}" for v in color) + " K"` */
const colorOp = (vals, op) => vals.map((v) => pyG(Number(v))).join(' ') + ' ' + op

/**
 * Arma la base: `{baseStream, clip, W, H, Hp, x0, y0, x0m, y0m, S, B, nom}`.
 *   · `cont`   — el contorno (`piezas_de_mesa`, con `segmentos`, `bbox_raw`, `bbox_mu`, `w`, `h`,
 *                `user_unit` y, si el archivo la traía, `linea_corte`);
 *   · `S`      — la escala del XObject de la mesa (el `/UserUnit` de la página desplegada);
 *   · `borde`  — `{activo, ancho_mm, color: [c,m,y,k], alineacion: 'fuera'|'centro'|'dentro'}`;
 *   · `nom`    — el nombre del XObject en la página de la pieza (`/A0`, como `add_resource(prefix="A")`).
 * `B` = margen y mitad del ancho del borde: `(ancho_mm si activo, si no 2.0) * MM`.
 */
export function armarBase(cont, S, borde, nom = '/A0') {
  const bc = configBorde(borde)
  const { B } = bc
  const [x0, y0] = cont.bbox_raw
  const W = cont.w, H = cont.h
  const [x0m, y0m] = cont.bbox_mu
  const Hp = H + 2 * B
  const ops = opsCont(cont, S)
  const clip = opsCont(cont, S, B - x0 * S, B - y0 * S)
  const arteDraw = `q\n1 0 0 1 ${pyFixed(B - x0 * S, 3)} ${pyFixed(B - y0 * S, 3)} cm\n` +
                   `q\n${ops}\nW n\n${nom} Do\nQ\nQ\n`
  const baseStream = componerBase(bc, cont, S, clip, W, H, arteDraw)
  return { baseStream, clip, W, H, Hp, x0, y0, x0m, y0m, S, B, nom,
           bcActivo: bc.bcActivo, bcColor: bc.bcColor, bcAlin: bc.bcAlin, cont }
}

/**
 * La configuración del borde de corte como la lee `generar_pedido` (`_bc_*`, `B`): `{bcActivo,
 * bcMm, bcColor, bcAlin, B}`. `B` = margen de la pieza y mitad del ancho del borde.
 */
export function configBorde(borde) {
  const bc = borde || {}
  // `_bc.get("activo", True)`: sin la clave, prendido; con ella, su verdad (0/None/false apagan)
  const bcActivo = bc.activo === undefined ? true : !!bc.activo
  const bcMm = Math.max(0.2, Number(bc.ancho_mm ?? 2.0) || 2.0)
  const bcColor = (bc.color || [0.75, 0.68, 0.67, 0.90]).slice(0, 4)
  let bcAlin = bc.alineacion || 'fuera'
  if (!['fuera', 'centro', 'dentro'].includes(bcAlin)) bcAlin = 'fuera'
  const B = (bcActivo ? bcMm : 2.0) * MM
  // las MARCAS DE TIRAS del molde a medida viajan con el borde (`servidor._borde_de`, MAPA 639)
  const tiras = (bc.tiras && typeof bc.tiras === 'object') ? bc.tiras : null
  return { bcActivo, bcMm, bcColor, bcAlin, B, tiras }
}

/**
 * El borde de corte y la línea de corte del archivo, como en `_armar_base` (compartido por los
 * dos caminos): `{bordeOps, bordePost}`. `bc` = `configBorde(...)`.
 */
export function bloqueBorde(bc, cont, S, clip, W, H) {
  const { bcActivo, bcColor, bcAlin, B } = bc
  let bordeOps = ''
  const bcol = colorOp(bcColor, 'K')
  if (bcActivo) {
    if (bcAlin === 'centro') {
      bordeOps = `q\n${clip}\n${pyFixed(B, 3)} w 0 j 0 J 10 M ${bcol}\nS\nQ\n`
    } else if (bcAlin === 'dentro') {
      bordeOps = `q\n${clip}\nW n\n${clip}\n${pyFixed(2 * B, 3)} w 0 j 0 J 10 M ${bcol}\nS\nQ\n`
    } else {
      // hacia afuera (default): trazo 2B recortado al EXTERIOR (par-impar) → queda B visible afuera
      bordeOps = `q\n${pyFixed(-3 * B, 3)} ${pyFixed(-3 * B, 3)} ${pyFixed(W + 8 * B, 3)} ${pyFixed(H + 8 * B, 3)} re\n${clip}\nW* n\n${clip}\n` +
                 `${pyFixed(2 * B, 3)} w 0 j 0 J 10 M ${bcol}\nS\nQ\n`
    }
  }
  // La línea de corte que traía el archivo (`cont.linea_corte = {w, color}`), como en Python.
  const lc = (cont.linea_corte && typeof cont.linea_corte === 'object') ? cont.linea_corte : null
  let bordePost = ''
  if (lc && lc.w) {
    const wl = Number(lc.w) * S
    if (!bcActivo) {
      const [lop, lv] = lc.color || ['k', [0, 0, 0, 1]]
      const lcol = lv.map((v) => pyG(Number(v))).join(' ') + ' ' + ({ k: 'K', rg: 'RG', g: 'G' }[String(lop)] || 'K')
      bordePost = `q\n${clip}\n${pyFixed(wl, 3)} w 0 j 0 J 10 M ${lcol}\nS\nQ\n`
    } else if (bcAlin === 'fuera') {
      bordePost = `q\n${clip}\nW n\n${clip}\n${pyFixed(wl, 3)} w 0 j 0 J 10 M ${bcol}\nS\nQ\n`
    }
  }
  return { bordeOps, bordePost }
}

/**
 * `_ops_tiras`: el trazo de las MARCAS DE TIRAS (molde a medida, MAPA 639) sobre la página de la pieza
 * (`W` × `H` pt = el total: contorno + la reserva del borde). `tiras` = `servidor._tiras_de` (margen en cm).
 */
/** El contorno blanco de la marca de tira, de cada lado, en mm (gemelo: `TIRA_CONTORNO_MM` de motor_pedido). */
export const TIRA_CONTORNO_MM = 0.4

export function opsTiras(tiras, W, H, B = 0) {
  if (!tiras || typeof tiras !== 'object') return ''
  const mg = tiras.margen || {}
  const m = {}
  for (const k of ['arriba', 'abajo', 'izq', 'der']) m[k] = (Number(mg[k]) || 0) * CM
  // el TOTAL es la página entera (rectángulo y círculo) salvo en el TRIÁNGULO: ahí el contorno ES el
  // total y la página lo rodea con `B` (MAPA 645). Gemelo: `_ops_tiras`.
  const forma = normForma(tiras.forma)
  // el triángulo recortado se arma con la medida del DISEÑO (MAPA 649), en las unidades de la página
  const dis = Array.isArray(tiras.diseno_cm) ? [Number(tiras.diseno_cm[0]) * CM, Number(tiras.diseno_cm[1]) * CM] : null
  const segs = forma === 'triangulo'
    ? segmentosTiras(W, H, m, tiras.lados, forma, tiras.orientacion, dis, tiras.recorte !== false).map(([a, b, c, d]) => [a + B, b + B, c + B, d + B])
    : segmentosTiras(W + 2 * B, H + 2 * B, m, tiras.lados, forma, tiras.orientacion, dis, tiras.recorte ?? null)
  if (!segs.length) return ''
  // NEGRA CON CONTORNO BLANCO (MAPA 682): la misma línea en blanco, más ancha, y encima la negra. Gemelo: `_ops_tiras`.
  const w = Math.max(0.1, Number(tiras.grosor_mm) || 1.0) * MM
  const wb = w + 2 * TIRA_CONTORNO_MM * MM
  let trazo = ''
  for (const [x1, y1, x2, y2] of segs) trazo += `${pyFixed(x1, 3)} ${pyFixed(y1, 3)} m ${pyFixed(x2, 3)} ${pyFixed(y2, 3)} l\n`
  return `q\n${pyFixed(wb, 3)} w 0 J 0 j 0 0 0 0 K\n${trazo}S\nQ\n` + `q\n${pyFixed(w, 3)} w 0 J 0 j 0 0 0 1 K\n${trazo}S\nQ\n`
}

/** `_base_stream`: el orden del borde respecto del dibujo depende de la alineación; las marcas de tiras
 *  (molde a medida) van encima de todo, en la página entera. */
export function componerBase(bc, cont, S, clip, W, H, arteDraw) {
  const { bordeOps, bordePost } = bloqueBorde(bc, cont, S, clip, W, H)
  const base = bc.bcAlin === 'fuera' ? `${bordeOps}${arteDraw}${bordePost}` : `${arteDraw}${bordeOps}${bordePost}`
  return base + opsTiras(bc.tiras, W, H, bc.B)
}

// ─── el documento de UNA pieza (para la vista previa y los contratos) ────────────────────────
function leerCaja(pageObj, clave) {
  const v = pageObj.get(clave)
  if (!v || !v.isArray || !v.isArray()) return null
  const out = []
  for (let i = 0; i < 4; i++) out.push(Number(v.get(i).asNumber()))
  return out
}

/**
 * La mesa desplegada (página `pagina` de `mesaDoc`, un `PDFDocument`) como Form XObject dentro
 * de `out`, igual que `pikepdf.Page.as_form_xobject()` (qpdf `getFormXObjectForPage` con
 * transformaciones): `/BBox` = TrimBox → CropBox → MediaBox, `/Matrix` = la escala de `/UserUnit`
 * (los moldes no traen `/Rotate`), `/Resources` los de la página, y sin `/OC`.
 * Devuelve el objeto del XObject (ya agregado a `out`).
 */
export function formDeMesa(mupdf, out, mesaDoc, pagina) {
  const pageObj = mesaDoc.findPage(pagina)
  const caja = leerCaja(pageObj, 'TrimBox') || leerCaja(pageObj, 'CropBox') || leerCaja(pageObj, 'MediaBox') || [0, 0, 612, 792]
  const uu = pageObj.get('UserUnit')
  const U = (uu && uu.isNumber && uu.isNumber()) ? Number(uu.asNumber()) : 1.0
  // el contenido de la página: uno o varios streams, concatenados con un salto de línea
  const cont = pageObj.get('Contents')
  let bytes
  if (cont && cont.isArray && cont.isArray()) {
    const partes = []
    for (let i = 0; i < cont.length; i++) partes.push(cont.get(i).readStream())
    let n = 0
    for (const p of partes) n += p.length + 1
    bytes = new Uint8Array(n)
    let k = 0
    for (const p of partes) { bytes.set(p, k); k += p.length; bytes[k++] = 10 }
  } else {
    bytes = cont ? cont.readStream() : new Uint8Array(0)
  }
  const dict = out.newDictionary()
  dict.put('Type', out.newName('XObject'))
  dict.put('Subtype', out.newName('Form'))
  const bbox = out.newArray()
  for (const v of caja) bbox.push(out.newReal(v))
  dict.put('BBox', bbox)
  if (U !== 1.0) {
    const m = out.newArray()
    for (const v of [U, 0, 0, U, 0, 0]) m.push(out.newReal(v))
    dict.put('Matrix', m)
  }
  const res = pageObj.get('Resources')
  if (res) dict.put('Resources', out.graftObject(res))
  const grupo = pageObj.get('Group')
  if (grupo) dict.put('Group', out.graftObject(grupo))
  const xo = out.addStream(bytes, dict)
  return { xo, U }
}

/**
 * El PDF de una pieza: una página de `(W+2B) × (H+2B)` con el XObject de la mesa como `/A0` y
 * el contenido `baseStream + estampado`. Devuelve los bytes.
 */
/** La función de color del degradado, como objeto PDF (gemelo de `_fn_pdf`). */
function fnPdf(doc, d) {
  const o = doc.newDictionary()
  const arr = (xs) => { const a = doc.newArray(); for (const x of xs) a.push(Number(x)); return a }
  if (d.t === 2) {
    o.put('FunctionType', 2)
    o.put('Domain', arr(d.dom || [0, 1]))
    o.put('C0', arr(d.c0))
    o.put('C1', arr(d.c1))
    o.put('N', Number(d.n ?? 1))
    return doc.addObject(o)
  }
  const fns = doc.newArray()
  for (const f of (d.fns || [])) fns.push(fnPdf(doc, f))
  o.put('FunctionType', 3)
  o.put('Domain', arr(d.dom || [0, 1]))
  o.put('Functions', fns)
  o.put('Bounds', arr(d.bounds || []))
  o.put('Encode', arr(d.enc || []))
  return doc.addObject(o)
}

/** Vuelve a escribir en `doc` lo que guardó `arbol` (gemelo de `_de_arbol`). */
function deArbol(doc, t, extra = null) {
  if (t === null) return doc.newNull()
  if (typeof t === 'boolean') return doc.newBoolean(t)
  if (typeof t === 'number') return Number.isInteger(t) ? doc.newInteger(t) : doc.newReal(t)
  if (Array.isArray(t)) { const a = doc.newArray(); for (const x of t) a.push(deArbol(doc, x)); return a }
  if (t.N !== undefined) return doc.newName(t.N)
  if (t.S !== undefined) return doc.newByteString(Uint8Array.from(t.S, (c) => c.charCodeAt(0)))
  const d = doc.newDictionary()
  for (const [k, v] of Object.entries(t.D)) if (v !== null) d.put(k, deArbol(doc, v))
  for (const [k, v] of Object.entries(extra || {})) d.put(k, v)
  if (t.B !== undefined) return doc.addStream(Uint8Array.from(t.B, (c) => c.charCodeAt(0)), d)
  return extra ? doc.addObject(d) : d
}

/**
 * Los degradados que usa el estampado de esta pieza, como diccionario `/Pattern` del documento
 * nuevo. Sin esto, el `scn /TZG…` del estampado apunta a un recurso que no existe y el nombre
 * no se dibuja (MAPA 829). Gemelo de `patterns_pdf` en motor_pedido.py.
 */
function patternsDeBase(doc, base) {
  const g = (base || {})._grads
  if (!g || !Object.keys(g).length) return null
  const d = doc.newDictionary()
  for (const [nom, deg] of Object.entries(g)) {
    try {
      if (deg.pat !== undefined) {                 // patrón copiado entero (MAPA 830)
        const m = doc.newArray()
        for (const x of deg.m) m.push(Number(x))
        d.put(nom.replace(/^\//, ''), deArbol(doc, deg.pat, { Matrix: m }))
        continue
      }
      const cs = { 4: 'DeviceCMYK', 3: 'DeviceRGB', 1: 'DeviceGray' }[Number(deg.ncomp)]
      const sh = doc.newDictionary()
      sh.put('ShadingType', Math.trunc(deg.tipo))
      sh.put('ColorSpace', doc.newName(cs))
      const co = doc.newArray()
      for (const x of deg.coords) co.push(Number(x))
      sh.put('Coords', co)
      sh.put('Function', fnPdf(doc, deg.fn))
      const ex = doc.newArray()
      ex.push(doc.newBoolean(!!deg.ext[0]))
      ex.push(doc.newBoolean(!!deg.ext[1]))
      sh.put('Extend', ex)
      const pat = doc.newDictionary()
      pat.put('Type', doc.newName('Pattern'))
      pat.put('PatternType', 2)
      pat.put('Shading', sh)
      const m = doc.newArray()
      for (const x of deg.m) m.push(Number(x))
      pat.put('Matrix', m)
      d.put(nom.replace(/^\//, ''), doc.addObject(pat))
    } catch { /* un degradado que no se puede escribir no rompe la pieza */ }
  }
  return d
}

/**
 * Las opacidades / modos de fusión que usa el estampado, como diccionario `/ExtGState`.
 * Gemelo de `extgstates_pdf` en motor_pedido.py (MAPA 829).
 */
function extGStatesDeBase(doc, base) {
  const gg = (base || {})._gss
  if (!gg || !Object.keys(gg).length) return null
  const d = doc.newDictionary()
  for (const [nom, g] of Object.entries(gg)) {
    try {
      const o = doc.newDictionary()
      o.put('Type', doc.newName('ExtGState'))
      if (g.ca !== undefined) o.put('ca', Number(g.ca))
      if (g.CA !== undefined) o.put('CA', Number(g.CA))
      if (g.bm) o.put('BM', doc.newName(String(g.bm)))
      d.put(nom.replace(/^\//, ''), doc.addObject(o))
    } catch { /* una opacidad que no se puede escribir no rompe la pieza */ }
  }
  return d
}

/**
 * Las SOMBRAS DIFUMINADAS del estampado: `{nombre: Form XObject}` (gemelo de `formas_pdf`, MAPA 830).
 * Cada una es un grupo de transparencia: los niveles se suman ADENTRO y recién después el conjunto se
 * mezcla con el fondo, con la opacidad y el modo del arte (igual que lo arma Illustrator).
 */
function formasDeBase(doc, base) {
  const out = {}
  for (const [nom, f] of Object.entries((base || {})._fms || {})) {
    const gs = doc.newDictionary(), partes = [f.color]
    f.niveles.forEach(([al, traz], i) => {
      const o = doc.newDictionary()
      o.put('Type', doc.newName('ExtGState'))
      o.put('ca', Number(al))
      gs.put(`A${i}`, o)
      partes.push(`/A${i} gs\n${traz}\nf`)
    })
    const x = doc.newDictionary(), res = doc.newDictionary(), gr = doc.newDictionary(), bb = doc.newArray()
    for (const v of f.bbox) bb.push(Number(v))
    gr.put('Type', doc.newName('Group'))
    gr.put('S', doc.newName('Transparency'))
    gr.put('I', doc.newBoolean(true))
    gr.put('K', doc.newBoolean(false))
    res.put('ExtGState', gs)
    x.put('Type', doc.newName('XObject'))
    x.put('Subtype', doc.newName('Form'))
    x.put('BBox', bb)
    x.put('Group', gr)
    x.put('Resources', res)
    x.put('TizadaGrupo', doc.newBoolean(true))          // el aplanado para el RIP no le saca el grupo
    out[nom] = doc.addStream(new TextEncoder().encode(partes.join('\n')), x)
  }
  return out
}

const CLAVES_REC = ['_grads', '_gss', '_fms']

/** De lo que juntó la base, SÓLO lo que nombra este estampado (degradados y patrones, opacidades,
 *  sombras). null si no usa nada. */
export function recursosDe(base, estampado) {
  const noms = new Set(String(estampado || '').match(/\/TZ[GSF][0-9a-f]{8}/g) || [])
  if (!noms.size) return null
  const rec = {}
  for (const k of CLAVES_REC) {
    const v = Object.entries((base || {})[k] || {}).filter(([n]) => noms.has(n))
    if (v.length) rec[k] = Object.fromEntries(v)
  }
  return rec
}

/** Lo mismo, y la base queda vacía: vive entre prendas y pedidos, y cada nombre deja su sombra. */
export function sacarRecursos(base, estampado) {
  const rec = recursosDe(base, estampado)
  for (const k of CLAVES_REC) delete base[k]
  return rec
}

/**
 * Escribe en `res` (los /Resources de una página) lo que nombra el estampado.
 * 🔴 El mismo estampado se pega en varios lados (la pieza, la hoja, la guía de la ficha): si el recurso
 * falta en alguno, ese PDF nombra algo que no existe y no se dibuja. TODO el que lo escriba pasa por acá.
 */
export function ponerRecursos(doc, res, rec) {
  if (!rec) return
  const pats = patternsDeBase(doc, rec)
  if (pats) res.put('Pattern', pats)
  const gss = extGStatesDeBase(doc, rec)
  if (gss) res.put('ExtGState', gss)
  const fms = Object.entries(formasDeBase(doc, rec))
  if (!fms.length) return
  let xos = res.get('XObject')
  if (!xos || xos.isNull()) { xos = doc.newDictionary(); res.put('XObject', xos) }
  for (const [nom, xo] of fms) xos.put(nom.slice(1), xo)
}

export function documentoPieza(mupdf, mesaDoc, pagina, base, estampado = '') {
  const out = new mupdf.PDFDocument()
  const { xo } = formDeMesa(mupdf, out, mesaDoc, pagina)
  const res = out.newDictionary()
  const xos = out.newDictionary()
  xos.put(base.nom.slice(1), xo)
  res.put('XObject', xos)
  ponerRecursos(out, res, recursosDe(base, estampado))   // degradados, opacidades y sombras del nombre
  const contenido = new TextEncoder().encode(base.baseStream + estampado)
  const page = out.addPage([0, 0, base.W + 2 * base.B, base.H + 2 * base.B], 0, res, contenido)
  out.insertPage(out.countPages(), page)
  return guardarPdf(out, 'compress')
}
