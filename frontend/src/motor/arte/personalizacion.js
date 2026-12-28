// LOS PLACEHOLDERS DE PERSONALIZACIÓN DEL ARTE (Nombre, Número, Palabra…) — PLAN_NAVEGADOR.md,
// etapa 3, camino A. Traducción de `motor_pedido.extraer_personalizacion` y de sus tres lectores
// del content-stream: `_colores_personalizable` (relleno nativo), `_trazo_personalizable`
// (borde) y `_pasadas_personalizable` (la PILA de apariencias ordenada, que es la que manda).
//
// Devuelve EXACTAMENTE lo que devuelve Python: `{mesa: {campo: {cx, baseline_y, size, fuente,
// ancho, color, colorn, trazo, pasadas, baseline_pts}}}`, con los mismos redondeos (`pyRound`).
// El contrato `verificar_navegador_arte.py` lo compara valor por valor.
//
// 🔴 La clave que manda es la CAPA (`CLAVE_CAPA`), no el texto del `Tj`: con una fuente CID el
// texto son ids de glifo y nunca coincide con «nombre»/«00» (ver MAPA, 2026-09-10). Las claves
// por texto se mantienen igual que en Python para los desempates.
import { pyRound, pyFixed, pyG, pyStrip } from '../py.js'
import { instrucciones, contenidoCrudo, escribir } from '../pdf/contenido.js'
import { medir } from './sombra.js'
import { abrir, capasUi, configurarCapa, nombresOc, normNombre, textoDict, alturasDePagina, strOperando, floatOperando } from './texto.js'

import { CAPAS_NO_PERS, CAPAS_GRAFICAS, esCapaEditable } from '../nombres.js'
export { CAPAS_NO_PERS, CAPAS_GRAFICAS, esCapaEditable }
export const CLAVE_CAPA = '\x00capa:'
export const CAMPO_ALIAS = { '00': 'numero', nro: 'numero', num: 'numero', jugador: 'nombre', apellido: 'nombre', texto: 'nombre' }   // «texto» = el campo Nombre (2026-10-06)

/** `_texto_de_tj`: el texto de un Tj/TJ/'/" tal como lo decodifica pikepdf. */
export function textoDeTj(ins) {
  const op = ins.op
  try {
    if (op === 'TJ') {
      const arr = ins.args[0]
      if (!Array.isArray(arr)) throw new Error('TJ')
      const partes = []
      for (const x of arr) {
        try { floatOperando(x) } catch { partes.push(strOperando(x)) }
      }
      return partes.join('')
    }
    if (!ins.args.length) return ''
    return strOperando(ins.args[ins.args.length - 1])
  } catch {
    return ''
  }
}

/** `_n_de_cs` de los tres lectores: nº de componentes de un ColorSpace de la página, por nombre. */
function nDeColorSpaces(bolsa) {
  const cache = new Map()
  const nulo = (o) => !o || o.isNull()
  return (nombreConBarra) => {
    if (cache.has(nombreConBarra)) return cache.get(nombreConBarra)
    let n = null
    try {
      if (nombreConBarra.startsWith('/')) {
        const o = bolsa.ColorSpace.get(nombreConBarra.slice(1))
        if (!nulo(o)) {
          if (o.isArray()) {
            const base = '/' + o.get(0).asName()
            if (base === '/ICCBased' && o.length > 1) {
              const nO = o.get(1).get('N')
              n = (nulo(nO) ? 0 : Math.trunc(nO.asNumber())) || null
            } else if (tintaDe(o)) n = { tinta: tintaDe(o) }        // por tintas: lo resuelve `tintaCmyk`
            else n = { '/CalRGB': 3, '/CalGray': 1 }[base] ?? null
          } else {
            n = { '/DeviceCMYK': 4, '/DeviceRGB': 3, '/DeviceGray': 1 }[o.isName() ? '/' + o.asName() : ''] ?? null
          }
        }
      }
    } catch { n = null }
    cache.set(nombreConBarra, n)
    return n
  }
}

// ─── DEGRADADOS (gemelos de `_degradado_de`, `_fn_shading`, `_m_rel` en motor_pedido.py) ──────
// Un texto con degradado se pinta con `/Pattern cs` + `scn /P0`: el relleno no es un número, es
// un recurso. Antes esa pasada no existía y el nombre salía NEGRO (MAPA 829).
function mInv(m) {
  const [a, b, c, d, e, f] = m
  const det = a * d - b * c
  if (Math.abs(det) < 1e-12) return null
  return [d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det]
}

export function mMul(m1, m2) {
  const [a1, b1, c1, d1, e1, f1] = m1
  const [a2, b2, c2, d2, e2, f2] = m2
  return [a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
          c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
          e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2]
}

function mRel(mPat, tm) {
  const inv = mInv([...tm])
  if (!inv) return [...mPat]
  return mMul([...mPat], inv).map((v) => pyRound(v, 6))
}

/** El número con 6 cifras: mupdf lee en precisión simple (446.64 → 446.640015). Gemelo de `_seis`. */
const seis = (v) => Number(v.toPrecision(6))

function nums(o) {
  // 6 decimales: mupdf devuelve float32 y pikepdf el decimal exacto (ver `_fn_shading`)
  const out = []
  for (let i = 0; i < o.length; i++) out.push(pyRound(o.get(i).asNumber(), 6))
  return out
}

function fnShading(fn) {
  try {
    const t = Math.trunc(fn.get('FunctionType').asNumber())
    if (t === 2) {
      const c0 = fn.get('C0'), c1 = fn.get('C1'), nO = fn.get('N'), dom = fn.get('Domain')
      return { t: 2, c0: _nulo(c0) ? [0] : nums(c0), c1: _nulo(c1) ? [1] : nums(c1),
               n: _nulo(nO) ? 1 : pyRound(nO.asNumber(), 6), dom: _nulo(dom) ? [0, 1] : nums(dom) }
    }
    if (t === 3) {
      const fns = fn.get('Functions'), subs = []
      for (let i = 0; i < fns.length; i++) {
        const d2 = fnShading(fns.get(i))
        if (!d2) return null
        subs.push(d2)
      }
      const bd = fn.get('Bounds'), en = fn.get('Encode'), dom = fn.get('Domain')
      return { t: 3, fns: subs, bounds: _nulo(bd) ? [] : nums(bd), enc: _nulo(en) ? [] : nums(en),
               dom: _nulo(dom) ? [0, 1] : nums(dom) }
    }
  } catch { /* no se puede reescribir */ }
  return null
}

function nCompCs(o) {
  try {
    if (o.isArray()) {
      const base = '/' + o.get(0).asName()
      if (base === '/ICCBased' && o.length > 1) return Math.trunc(o.get(1).get('N').asNumber()) || null
      return { '/CalRGB': 3, '/CalGray': 1 }[base] ?? null     // Separation/DeviceN: ver `tintaCmyk`
    }
    return { '/DeviceCMYK': 4, '/DeviceRGB': 3, '/DeviceGray': 1 }[o.isName() ? '/' + o.asName() : ''] ?? null
  } catch { return null }
}

const PROCESO = { Cyan: 0, Magenta: 1, Yellow: 2, Black: 3 }

/** Un color por TINTAS (`/Separation`, `/DeviceN`) como datos sueltos {noms, fn}; null si no es de esos.
 *  `fn` = la receta CMYK que trae el archivo para una tinta plana. Va suelto para poder cruzar de hilo. */
export function tintaDe(o) {
  try {
    if (!o.isArray()) return null
    const base = o.get(0).asName()
    if (base !== 'Separation' && base !== 'DeviceN') return null
    const noms = []
    if (base === 'Separation') noms.push(o.get(1).asName())
    else for (let i = 0; i < o.get(1).length; i++) noms.push(o.get(1).get(i).asName())
    let fn = null
    if (noms.length === 1 && nCompCs(o.get(2)) === 4) {
      const d = fnShading(o.get(3))
      if (d && d.t === 2 && d.c0.length === 4 && d.c1.length === 4) fn = d
    }
    return { noms, fn }
  } catch { return null }
}

/** Esa tinta llevada a CMYK, `['k', [c, m, y, k]]`; null si no se puede (gemelo de `_tinta_cmyk`).
 *  🔴 Antes una tinta plana (Pantone) se leía como gris y el nombre salía BLANCO. */
export function tintaCmyk(tinta, vals) {
  const { noms, fn } = tinta
  if (noms.length !== vals.length) return null
  if (noms.every((n) => PROCESO[n] !== undefined || n === 'None')) {
    const r = [0, 0, 0, 0]
    noms.forEach((n, i) => { if (PROCESO[n] !== undefined) r[PROCESO[n]] = pyRound(vals[i], 4) })
    return ['k', r]
  }
  if (!fn) return null
  const t = Math.max(0, Math.min(1, vals[0])) ** fn.n
  return ['k', fn.c0.map((a, i) => pyRound(a + (fn.c1[i] - a) * t, 4))]
}

/** Opacidad y modo de fusión de un `/ExtGState` (gemelo de `_gs_de`). */
function gsDe(gs) {
  try {
    const d = {}
    for (const [k, c] of [['ca', 'ca'], ['CA', 'CA']]) {
      const v = gs.get(k)
      if (!_nulo(v)) {
        const n = pyRound(v.asNumber(), 4)
        if (n < 1.0) d[c] = n
      }
    }
    let bm = gs.get('BM')
    if (!_nulo(bm)) {
      if (bm.isArray() && bm.length) bm = bm.get(0)
      const nm = bm.isName() ? bm.asName() : ''
      if (nm && nm !== 'Normal' && nm !== 'Compatible') d.bm = nm
    }
    return Object.keys(d).length ? d : null
  } catch { return null }
}

function degradadoDe(pat) {
  try {
    if (Math.trunc(pat.get('PatternType').asNumber()) !== 2) return null
    const sh = pat.get('Shading')
    const tipo = Math.trunc(sh.get('ShadingType').asNumber())
    if (tipo !== 2 && tipo !== 3) return null
    const ncomp = nCompCs(sh.get('ColorSpace'))
    if (ncomp !== 1 && ncomp !== 3 && ncomp !== 4) return null
    let fn = sh.get('Function')
    if (fn.isArray()) fn = fn.length === 1 ? fn.get(0) : null
    const d = fn ? fnShading(fn) : null
    if (!d) return null
    const m = pat.get('Matrix')
    const ext = sh.get('Extend')
    return { tipo, coords: nums(sh.get('Coords')), ncomp, fn: d,
             ext: (_nulo(ext) || ext.length !== 2) ? [true, true] : [!!ext.get(0).asBoolean(), !!ext.get(1).asBoolean()],
             m: (_nulo(m) || m.length !== 6) ? [1, 0, 0, 1, 0, 0] : [0, 1, 2, 3, 4, 5].map((i) => seis(m.get(i).asNumber())) }
  } catch { return null }
}

const ARBOL_NO = new Set(['Length', 'Filter', 'DecodeParms', 'DL', 'Metadata', 'PieceInfo', 'Properties', 'ProcSet',
  'StructParent', 'StructParents', 'LastModified'])
const ARBOL_TOPE = 800000        // bytes: un patrón más pesado que esto no viaja con cada nombre
const SIN_PERDIDA = new Set(['FlateDecode', 'LZWDecode', 'ASCII85Decode', 'ASCIIHexDecode', 'RunLengthDecode'])

const latin1 = (b) => {
  let s = ''
  for (let i = 0; i < b.length; i += 8192) s += String.fromCharCode(...b.subarray(i, i + 8192))
  return s
}

/** Un objeto del PDF con todo lo que cuelga de él, como datos sueltos (gemelo de `_arbol`; lo vuelve a
 *  escribir `deArbol` en pieza/base.js). Tira error si no se puede copiar entero. */
function arbol(o, queda, hondo = 0) {
  if (hondo > 20) throw new Error('demasiado hondo')
  if (_nulo(o)) return null
  if (o.isBoolean()) return o.asBoolean()
  if (o.isNumber()) return seis(o.asNumber())
  if (o.isName()) return { N: o.asName() }
  if (o.isString()) return { S: latin1(o.asByteString()) }
  if (o.isArray()) {
    if (o.length > 1 && o.get(0).isName() && o.get(0).asName() === 'ICCBased') {
      const n = { 4: 'DeviceCMYK', 3: 'DeviceRGB', 1: 'DeviceGray' }[Math.trunc(o.get(1).get('N').asNumber())]
      if (!n) throw new Error('perfil')
      return { N: n }
    }
    const r = []
    for (let i = 0; i < o.length; i++) r.push(arbol(o.get(i), queda, hondo + 1))
    return r
  }
  if (!o.isDictionary() && !o.isStream()) throw new Error('objeto desconocido')
  const claves = []
  o.forEach((v, k) => { if (!ARBOL_NO.has(String(k)) && !_nulo(v)) claves.push(String(k)) })
  const D = {}
  for (const k of claves.sort()) D[k] = arbol(o.get(k), queda, hondo + 1)
  const r = { D }
  if (o.isStream()) {
    const fl = o.get('Filter')
    const fs = []
    if (!_nulo(fl)) { if (fl.isArray()) for (let i = 0; i < fl.length; i++) fs.push(fl.get(i).asName()); else fs.push(fl.asName()) }
    if (fs.some((f) => !SIN_PERDIDA.has(f))) throw new Error('comprimido con pérdida')
    r.B = latin1(o.readStream().asUint8Array())
    queda[0] -= r.B.length
    if (queda[0] < 0) throw new Error('demasiado grande')
  }
  return r
}

function canonArbol(t) {
  if (t === true) return 't'
  if (t === false) return 'f'
  if (t === null) return '?'
  if (Array.isArray(t)) return '[' + t.map(canonArbol).join(',') + ']'
  if (typeof t === 'number') return pyG(t)
  if (t.N !== undefined) return '/' + t.N
  if (t.S !== undefined) return '(' + t.S + ')'
  return '<' + Object.keys(t.D).sort().map((k) => k + ':' + canonArbol(t.D[k])).join(',') + '>' + (t.B ?? '')
}

/** FNV-1a de 32 bits (gemelo de `_fnv1a`): el nombre de los recursos del estampado. */
export function fnv1a(txt) {
  const bytes = new TextEncoder().encode(txt)
  let h = 0x811C9DC5
  for (let i = 0; i < bytes.length; i++) h = Math.imul(h ^ bytes[i], 0x01000193) >>> 0
  return h.toString(16).padStart(8, '0')
}

/** Un PATRÓN (dibujito que se repite), o un degradado que no es de los simples, copiado ENTERO
 *  (gemelo de `_patron_de`, MAPA 830). null si no se puede: eso queda con aviso. */
function patronDe(pat) {
  try {
    const tipo = Math.trunc(pat.get('PatternType').asNumber())
    const pt = pat.get('PaintType')
    if ((tipo !== 1 && tipo !== 2) || (tipo === 1 && !_nulo(pt) && Math.trunc(pt.asNumber()) !== 1)) return null
    const mo = pat.get('Matrix')
    const mat = !_nulo(mo) && mo.length === 6 ? [0, 1, 2, 3, 4, 5].map((i) => seis(mo.get(i).asNumber())) : [1, 0, 0, 1, 0, 0]
    if (Math.abs(mat[0] * mat[3] - mat[1] * mat[2]) < 1e-9) return null
    let plano = null                    // un color liso del patrón, para donde sólo entra uno
    if (tipo === 2) {
      const sh = pat.get('Shading')
      const fn = sh.get('Function')
      let d = _nulo(fn) ? null : fnShading(fn.isArray() && fn.length === 1 ? fn.get(0) : fn)
      while (d && d.t === 3) d = d.fns[0]
      const cs = sh.get('ColorSpace')
      if (d && tintaDe(cs)) plano = tintaCmyk(tintaDe(cs), d.c0)
      else if (d && nCompCs(cs) === d.c0.length) plano = [OP_N[d.c0.length], d.c0.map((v) => pyRound(v, 4))]
    } else {
      const { insts } = aplanar(pat.readStream().asUint8Array().slice(), pat.get('Resources'))
      const c = insts.find((i) => i.op === 'k' || i.op === 'rg' || i.op === 'g')
      if (c) plano = [c.op, c.args.map((x) => pyRound(floatOperando(x), 4))]
    }
    const arb = arbol(pat, [ARBOL_TOPE])
    delete arb.D.Matrix
    return { pat: arb, h: fnv1a(canonArbol(arb)), estira: tipo === 2, plano: plano || ['k', [0, 0, 0, 1]], m: mat }
  } catch { return null }
}

/** El relleno que NO es un color liso: degradado simple, o cualquier otro copiado entero. */
const rellenoDe = (pat) => degradadoDe(pat) || patronDe(pat)

function colorPrimerParo(deg) {
  try {
    if (deg.pat !== undefined) return [deg.plano[0], [...deg.plano[1]]]
    let fn = deg.fn
    while (fn.t === 3 && fn.fns && fn.fns.length) fn = fn.fns[0]
    const vals = (fn.c0 || []).map((v) => pyRound(Number(v), 4))
    const op = { 4: 'k', 3: 'rg', 1: 'g' }[vals.length]
    return op ? [op, vals] : null
  } catch { return null }
}

const OP_N = { 4: 'k', 3: 'rg', 1: 'g' }
const N_OP = { k: 4, rg: 3, g: 1 }

function colorDevice(op, args) {
  // `(op, tuple(round(float(x), 4) for x in operands))`; con un operando no numérico → None
  try { return [op, args.map((x) => pyRound(floatOperando(x), 4))] } catch { return null }
}

function colorNombrado(nCs, args) {
  // `scn`/`sc` (o SCN/SC): sólo si son números y la cantidad coincide con k/rg/g
  let vals
  try { vals = args.map(floatOperando) } catch { return undefined }
  if (nCs && nCs.tinta) return tintaCmyk(nCs.tinta, vals)
  const o2 = OP_N[nCs || vals.length]
  if (o2 && vals.length === N_OP[o2]) return [o2, vals.map((v) => pyRound(v, 4))]
  return undefined
}

// MODO DE PINTADO DEL TEXTO (`Tr`): el borde «detrás del relleno» de CORELDRAW es el mismo texto
// en modo 1 (sólo trazo). Ver `_TR_RELLENA` en motor_pedido.py. Con Illustrator (siempre 0) nada cambia.
const TR_RELLENA = new Set([0, 2, 4, 6])
const TR_TRAZA = new Set([1, 2, 5, 6])
function trDe(ins, actual) {
  try { const v = Math.trunc(floatOperando(ins.args[0])); return Number.isFinite(v) ? v : actual } catch { return actual }
}

/** El estado común de los tres lectores: `q`/`Q`, colores, ancho de trazo, y la pila de capas OC. */
// Categorías de recursos que nombra cada operador (para renombrar al expandir un form).
const RES_DE_OP = { cs: 'ColorSpace', CS: 'ColorSpace', gs: 'ExtGState', Do: 'XObject',
                    sh: 'Shading', Tf: 'Font', scn: 'Pattern', SCN: 'Pattern', BDC: 'Properties' }
const RES_CATS = ['ColorSpace', 'ExtGState', 'XObject', 'Shading', 'Font', 'Pattern', 'Properties']
const _nulo = (o) => !o || o.isNull()

/**
 * Las instrucciones con los Form XObject EXPANDIDOS EN LÍNEA, y los recursos de todos ellos
 * juntos. Gemelo de `_insts_planas` (motor_pedido.py).
 *
 * 🔴 POR QUÉ (MAPA 829): Illustrator mete el texto con OPACIDAD, MODO DE FUSIÓN o un efecto
 * adentro de un Form XObject. Sin entrar, ese texto no existe para el motor: el nombre salía con
 * un color aproximado y sin su apariencia.
 */
function instsPlanas(bytes, res, prefijo, prof, vistos, bolsa) {
  const salida = []
  const renombrar = (ins) => {
    if (!prefijo || !ins.args.length) return ins
    const cat = RES_DE_OP[ins.op]
    if (!cat) return ins
    const args = ins.args.map((o, i) => {
      if (!o || o.n === undefined) return o
      if (ins.op === 'BDC' && i === 0) return o            // el /OC es la etiqueta, no el recurso
      const nuevo = prefijo + o.n
      return bolsa[cat].has(nuevo) ? { n: nuevo } : o
    })
    return { op: ins.op, args }
  }
  for (const ins of instrucciones(bytes)) {
    if (ins.op === 'Do' && ins.args.length && ins.args[0].n !== undefined && prof < 6) {
      let xo
      try { xo = bolsa.XObject.get(prefijo ? (prefijo + ins.args[0].n) : ins.args[0].n) } catch { xo = null }
      if (_nulo(xo)) { try { xo = bolsa.XObject.get(ins.args[0].n) } catch { xo = null } }
      let esForm
      try { const st = xo.get('Subtype'); esForm = !_nulo(st) && st.isName() && st.asName() === 'Form' } catch { esForm = false }
      if (esForm) {
        const clave = (() => { try { return String(xo) } catch { return ins.args[0].n } })()
        if (vistos.has(clave)) continue                    // un form que se contiene a sí mismo
        const pref2 = `${prefijo}${ins.args[0].n}_${prof}_`
        let res2
        try { res2 = xo.get('Resources') } catch { res2 = null }
        const propios = !_nulo(res2) && res2.isDictionary()
        if (propios) {
          for (const c of RES_CATS) {
            try {
              const d = res2.get(c)
              if (_nulo(d) || !d.isDictionary()) continue
              d.forEach((v, k) => bolsa[c].set(pref2 + String(k), v))
            } catch { /* sin esa categoría */ }
          }
        }
        let crudo
        try { crudo = xo.readStream().asUint8Array().slice() } catch { crudo = null }
        if (crudo) {
          const hijas = instsPlanas(crudo, res2, propios ? pref2 : prefijo, prof + 1,
                                    new Set([...vistos, clave]), bolsa)
          let mat
          try {
            const m = xo.get('Matrix')
            if (!_nulo(m) && m.isArray() && m.length === 6) {
              mat = []
              for (let i = 0; i < 6; i++) mat.push(m.get(i).asNumber())
            }
          } catch { mat = null }
          salida.push({ op: 'q', args: [] })
          let esGrupo
          try { esGrupo = !_nulo(xo.get('Group')) } catch { esGrupo = false }
          // marca propia: adentro de un grupo de transparencia la opacidad MULTIPLICA
          if (esGrupo) salida.push({ op: 'TZgrupo', args: [] })
          if (mat && !(mat[0] === 1 && mat[1] === 0 && mat[2] === 0 && mat[3] === 1 && mat[4] === 0 && mat[5] === 0)) {
            salida.push({ op: 'cm', args: mat.map((v) => ({ r: v })) })
          }
          for (const h of hijas) salida.push(h)
          salida.push({ op: 'Q', args: [] })
          continue
        }
      }
    }
    salida.push(prefijo ? renombrar(ins) : ins)
  }
  return salida
}

/** Las instrucciones de un contenido con sus forms adentro, y los recursos de todos juntos. */
function aplanar(bytes, res) {
  const bolsa = {}
  for (const c of RES_CATS) bolsa[c] = new Map()
  for (const c of RES_CATS) {
    try {
      const d = res.get(c)
      if (_nulo(d) || !d.isDictionary()) continue
      d.forEach((v, k) => bolsa[c].set(String(k), v))
    } catch { /* sin esa categoría */ }
  }
  return { insts: instsPlanas(bytes, res, '', 0, new Set(), bolsa), bolsa }
}

function recorrerMesa(page) {
  let res
  try { res = page.getObject().get('Resources') } catch { res = null }
  const { insts, bolsa } = aplanar(contenidoCrudo(page), res)
  const nCs = nDeColorSpaces(bolsa)
  const nombresDe = (ins) => (ins.args.length === 2 && ins.args[0].n === 'OC')
    ? nombresOcDe(page, bolsa, ins.args[1]).map(normNombre) : null
  return { insts, nCs, nombresDe, res: bolsa }
}

/** El/los nombre(s) de capa de un `BDC /OC`, buscando también en los recursos de los forms. */
function nombresOcDe(page, bolsa, operando) {
  const propios = nombresOc(page, operando)
  if (propios && propios.length) return propios
  try {
    const obj = bolsa.Properties.get(operando.n)
    if (_nulo(obj)) return []
    const tipo = obj.get('Type')
    if (_nulo(tipo) || !tipo.isName()) return []
    if (tipo.asName() === 'OCG') {
      const nm = obj.get('Name')
      return _nulo(nm) ? [] : [nm.asString()]
    }
    if (tipo.asName() === 'OCMD') {
      const ocgs = obj.get('OCGs')
      if (_nulo(ocgs)) return []
      if (ocgs.isArray()) {
        const out = []
        for (let i = 0; i < ocgs.length; i++) {
          const nm = ocgs.get(i).get('Name')
          if (_nulo(nm)) return []
          out.push(nm.asString())
        }
        return out
      }
      const nm = ocgs.get('Name')
      return _nulo(nm) ? [] : [nm.asString()]
    }
  } catch { /* sin Properties */ }
  return []
}

/** `_colores_personalizable`: {mesa: {texto_norm | CLAVE_CAPA+capa: [op, [vals]]}}. */
export function coloresPersonalizable(doc) {
  const res = {}
  const n = doc.countPages()
  for (let i = 0; i < n; i++) {
    const page = doc.loadPage(i)
    try {
      const { insts, nCs, nombresDe, res: recursos } = recorrerMesa(page)
      let dentro = 0, cur = null, curCsN = null, capa = '', tr = 0
      const per = new Map()
      const gstack = []
      for (const ins of insts) {
        const op = ins.op
        if (op === 'q') { gstack.push([cur, curCsN, tr]); continue }
        if (op === 'Q') { if (gstack.length) [cur, curCsN, tr] = gstack.pop(); continue }
        if (op === 'Tr') { tr = trDe(ins, tr); continue }
        if (op === 'cs') curCsN = ins.args.length ? nCs(strOperando(ins.args[0])) : null
        else if (op === 'k' || op === 'rg' || op === 'g') cur = colorDevice(op, ins.args)
        else if (op === 'scn' || op === 'sc') {
          const ult = ins.args.length ? ins.args[ins.args.length - 1] : null
          if (ult && ult.n !== undefined) {              // 🎨 DEGRADADO: el color del primer paro
            let pat = null
            try { pat = recursos.Pattern.get(ult.n) } catch { pat = null }
            const dg = _nulo(pat) ? null : rellenoDe(pat)
            const c1 = dg ? colorPrimerParo(dg) : null
            if (c1) cur = c1
          } else {
            const c = colorNombrado(curCsN, ins.args)
            if (c !== undefined) cur = c
          }
        }
        if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
          const nombres = nombresDe(ins)
          if (nombres.some((x) => !CAPAS_GRAFICAS.has(x))) {
            if (dentro === 0) capa = nombres.find((x) => !CAPAS_GRAFICAS.has(x)) || ''
            dentro += 1; continue
          } else if (dentro) dentro += 1
        } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
        else if (op === 'EMC' && dentro) { dentro -= 1; continue }
        // sólo si el `Tj` RELLENA: el borde de Corel (modo 1) no es el relleno
        if (dentro && (op === 'Tj' || op === 'TJ' || op === "'" || op === '"') && cur !== null && TR_RELLENA.has(tr)) {
          const k = normNombre(textoDeTj(ins))
          if (k && !per.has(k)) per.set(k, [cur[0], [...cur[1]]])
          if (capa && !per.has(CLAVE_CAPA + capa)) per.set(CLAVE_CAPA + capa, [cur[0], [...cur[1]]])
        }
      }
      if (per.size) res[String(i + 1)] = per
    } finally {
      page.destroy()
    }
  }
  return res
}

/** `_trazo_personalizable`: {mesa: {clave: [op, [vals], ancho]}}. */
export function trazoPersonalizable(doc) {
  const res = {}
  const n = doc.countPages()
  for (let i = 0; i < n; i++) {
    const page = doc.loadPage(i)
    try {
      const { insts, nCs, nombresDe } = recorrerMesa(page)
      let dentro = 0, scol = null, scsN = null, sw = null, ultTxt = '', capa = '', tr = 0
      const per = new Map()
      const gstack = []
      for (const ins of insts) {
        const op = ins.op
        if (op === 'q') { gstack.push([scol, scsN, sw, tr]); continue }
        if (op === 'Q') { if (gstack.length) [scol, scsN, sw, tr] = gstack.pop(); continue }
        if (op === 'Tr') { tr = trDe(ins, tr); continue }
        if (op === 'CS') scsN = ins.args.length ? nCs(strOperando(ins.args[0])) : null
        else if (op === 'K' || op === 'RG' || op === 'G') scol = colorDevice(op.toLowerCase(), ins.args)
        else if (op === 'SCN' || op === 'SC') { const c = colorNombrado(scsN, ins.args); if (c !== undefined) scol = c }
        else if (op === 'w') { try { sw = floatOperando(ins.args[0]) } catch { /* pass */ } }
        if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
          const nombres = nombresDe(ins)
          if (nombres.some((x) => !CAPAS_GRAFICAS.has(x))) {
            if (dentro === 0) { capa = nombres.find((x) => !CAPAS_GRAFICAS.has(x)) || '' }   // el trazo vigente se hereda (ver pasadas)
            dentro += 1; continue
          } else if (dentro) dentro += 1
        } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
        else if (op === 'EMC' && dentro) { dentro -= 1; continue }
        if (dentro && (op === 'Tj' || op === 'TJ' || op === "'" || op === '"')) {
          const t = normNombre(textoDeTj(ins))
          if (t) ultTxt = t
          // CORELDRAW: el borde es el MISMO texto en modo trazo, no contornos trazados
          if (TR_TRAZA.has(tr) && scol !== null && sw && sw > 0) {
            if (t && !per.has(t)) per.set(t, [scol[0], [...scol[1]], pyRound(sw, 3)])
            if (capa && !per.has(CLAVE_CAPA + capa)) per.set(CLAVE_CAPA + capa, [scol[0], [...scol[1]], pyRound(sw, 3)])
          }
        }
        if (dentro && (op === 'S' || op === 's' || op === 'B' || op === 'B*' || op === 'b' || op === 'b*') && scol !== null && sw && sw > 0) {
          if (ultTxt && !per.has(ultTxt)) per.set(ultTxt, [scol[0], [...scol[1]], pyRound(sw, 3)])
          if (capa && !per.has(CLAVE_CAPA + capa)) per.set(CLAVE_CAPA + capa, [scol[0], [...scol[1]], pyRound(sw, 3)])
        }
      }
      if (per.size) res[String(i + 1)] = per
    } finally {
      page.destroy()
    }
  }
  return res
}

const mismaPasada = (a, b) => JSON.stringify(a) === JSON.stringify(b)

/** `_pasadas_personalizable`: la pila de apariencias {mesa: {clave: [{t, color, w}, …]}}. */
/** Una pasada de TRAZO; con `sd` (el `d` del PDF) sale punteada igual que en el arte. */
function pasadaTrazo(scol, sw, sd, fgs = null) {
  const p = { t: 'S', color: [scol[0], [...scol[1]]], w: pyRound(sw, 3) }
  if (sd) p.d = [[...sd[0]], sd[1]]
  if (fgs && (fgs.CA !== undefined || fgs.bm)) {
    p.gs = {}
    if (fgs.CA !== undefined) p.gs.CA = fgs.CA
    if (fgs.bm) p.gs.bm = fgs.bm
  }
  return p
}

// ─── SOMBRA DIFUMINADA Y RESPLANDOR (MAPA 830, gemelo de `_sombras_de_mesa`) ─────────────────
const OPS_COLOR = new Set(['k', 'K', 'rg', 'RG', 'g', 'G', 'cs', 'CS', 'scn', 'SCN', 'sc', 'SC', 'gs', 'sh', 'Do', 'ri',
  'BDC', 'BMC', 'EMC', 'MP', 'DP', 'TZgrupo', 'INLINE IMAGE'])
const OPS_PINTA = new Set(['f', 'F', 'f*', 'S', 's', 'B', 'B*', 'b', 'b*'])
const OPS_TEXTO = new Set(['Tj', 'TJ', "'", '"'])
const esImagen = (xo) => { try { const st = xo.get('Subtype'); return !_nulo(st) && st.isName() && st.asName() === 'Image' } catch { return false } }

/** El color de una imagen de UN SOLO color, mirando sólo donde se ve (`_color_de_imagen`). */
function colorDeImagen(xo, opaco) {
  const bpc = xo.get('BitsPerComponent')
  if (!_nulo(bpc) && bpc.asNumber() !== 8) return null
  const datos = xo.readStream().asUint8Array()
  const cs = xo.get('ColorSpace')
  const indexado = cs.isArray() && cs.get(0).asName() === 'Indexed'
  const base = indexado ? cs.get(1) : cs
  const tinta = tintaDe(base)
  const n = tinta ? tinta.noms.length : nCompCs(base)
  const op = tinta ? 'k' : OP_N[n], por = indexado ? 1 : n
  if (!op || datos.length < opaco.length * por) return null
  let v = null
  for (let i = 0; i < opaco.length; i++) {
    if (!opaco[i]) continue
    if (v === null) v = [...datos.subarray(i * por, i * por + por)]
    else for (let k = 0; k < por; k++) if (datos[i * por + k] !== v[k]) return null
  }
  if (v === null) return null
  if (indexado) {
    const t = cs.get(3)
    const tabla = t.isStream() ? t.readStream().asUint8Array() : t.asByteString()
    v = [...tabla.slice(v[0] * n, v[0] * n + n)]
    if (v.length !== n) return null
  }
  if (tinta) return tintaCmyk(tinta, v.map((x) => x / 255.0))
  return [op, v.map((x) => pyRound(x / 255.0, 4))]
}

/** La tinta (0..255) de lo que se pinta entre `desde` y `hasta`, en negro liso: sólo para MEDIR. */
function formaDeTexto(mupdf, insts, desde, hasta, bolsa, caja, ancho, alto, soloRelleno) {
  const ops = [], pila = []
  let tr = 0, abre = 0
  insts.forEach((ins, i) => {
    const op = ins.op
    if (OPS_COLOR.has(op)) return
    const en = desde <= i && i < hasta
    if (op === 'q') { pila.push(tr); abre++ }
    else if (op === 'Q') { if (pila.length) tr = pila.pop(); abre-- }
    else if (op === 'Tr') { tr = trDe(ins, tr); return }
    if (OPS_PINTA.has(op)) {
      if (!en || (soloRelleno && (op === 'S' || op === 's'))) ops.push({ op: 'n', args: [] })
      else if (soloRelleno && /^[Bb]/.test(op)) ops.push({ op: 'f', args: [] })
      else ops.push(ins)
      return
    }
    if (OPS_TEXTO.has(op)) {
      let m = en ? tr : 3
      if (en && soloRelleno) m = { 1: 3, 2: 0, 5: 7, 6: 4 }[tr] ?? tr
      ops.push({ op: 'Tr', args: [{ i: String(m) }] })
    }
    ops.push(ins)
  })
  for (; abre > 0; abre--) ops.push({ op: 'Q', args: [] })
  const [x0, y0, x1, y1] = caja
  // dibujada `ss` veces más grande y promediada: MuPDF apoya cada letra en un píxel entero
  const ss = Math.max(1, Math.min(6, Math.floor(1800 / Math.max(ancho, alto))))
  const kx = ancho * ss / (x1 - x0), ky = alto * ss / (y1 - y0)
  const cab = `q ${pyFixed(kx, 8)} 0 0 ${pyFixed(ky, 8)} ${pyFixed(-x0 * kx, 6)} ${pyFixed(-y0 * ky, 6)} cm\n`
  const cuerpo = escribir(ops)
  const enc = new TextEncoder()
  const a = enc.encode(cab), z = enc.encode('\nQ\n')
  const cont = new Uint8Array(a.length + cuerpo.length + z.length)
  cont.set(a, 0); cont.set(cuerpo, a.length); cont.set(z, a.length + cuerpo.length)
  const doc = new mupdf.PDFDocument()
  let mapa = null, pg = null, px = null
  try {
    mapa = doc.newGraftMap()
    const fts = doc.newDictionary()
    for (const [k, v] of bolsa.Font) if (v.isIndirect()) fts.put(k, mapa.graftObject(v))
    const res = doc.newDictionary()
    res.put('Font', fts)
    doc.insertPage(-1, doc.addPage([0, 0, ancho * ss, alto * ss], 0, res, cont))
    pg = doc.loadPage(0)
    px = pg.toPixmap(mupdf.Matrix.identity, mupdf.ColorSpace.DeviceGray, false, false)
    const pix = px.getPixels(), paso = px.getStride()
    const sal = new Float64Array(ancho * alto)
    for (let j = 0; j < alto * ss; j++) for (let i = 0, o = Math.floor(j / ss) * ancho; i < ancho * ss; i++) sal[o + Math.floor(i / ss)] += 255 - pix[j * paso + i]
    if (ss > 1) for (let i = 0; i < sal.length; i++) sal[i] /= ss * ss
    return sal
  } finally {
    for (const o of [px, pg, mapa, doc]) { try { if (o) o.destroy() } catch { /* nada */ } }
  }
}

/** Las imágenes de las capas de personalización que son la SOMBRA (o el resplandor) de su texto:
 *  Map(índice del Do → {color, de, s, dx, dy, esc} | null). null = no se pudo reconocer. */
function sombrasDeMesa(mupdf, insts, bolsa, nombresDe) {
  const ims = []
  let dentro = 0, ctm = [1, 0, 0, 1, 0, 0], tam = 1.0, tm = 1.0, abierta = null
  const pila = []
  insts.forEach((ins, i) => {
    const op = ins.op
    try {
      if (op === 'q') pila.push([ctm, tam])
      else if (op === 'Q') { if (pila.length) [ctm, tam] = pila.pop() }
      else if (op === 'cm') ctm = mMul(ins.args.map(floatOperando), ctm)
      else if (op === 'BT') tm = 1.0
      else if (op === 'Tf') tam = floatOperando(ins.args[1])
      else if (op === 'Tm') tm = Math.hypot(floatOperando(ins.args[0]), floatOperando(ins.args[1]))
      else if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
        if (dentro || (nombresDe(ins) || []).some((n) => !CAPAS_GRAFICAS.has(n))) dentro += 1
      } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
      else if (op === 'EMC' && dentro) {
        dentro -= 1
        if (!dentro && abierta) { abierta.hasta = i; abierta = null }
      } else if (dentro && OPS_TEXTO.has(op)) {
        if (abierta && abierta.esc === null) abierta.esc = Math.abs(tam) * tm * Math.hypot(ctm[0], ctm[1])
      } else if (dentro && op === 'Do' && ins.args.length) {
        const xo = bolsa.XObject.get(ins.args[0].n)
        if (_nulo(xo) || !esImagen(xo)) return
        if (abierta) abierta.hasta = i          // la sombra anterior llega hasta donde empieza ésta
        abierta = { i, xo, m: [...ctm], hasta: insts.length, esc: null }
        ims.push(abierta)
      }
    } catch { /* un operando raro no corta el recorrido */ }
  })
  const res = new Map()
  for (const im of ims) {
    res.set(im.i, null)
    try {
      const [a, b, c, d, e, f] = im.m
      const sm = im.xo.get('SMask')
      if (_nulo(sm) || !im.esc || a <= 0 || d <= 0 || Math.abs(b) > 1e-6 * a || Math.abs(c) > 1e-6 * d) continue
      const w = sm.get('Width').asNumber(), h = sm.get('Height').asNumber()
      const bpc = sm.get('BitsPerComponent')
      if ((!_nulo(bpc) && bpc.asNumber() !== 8) || w * h > 60000000) continue
      if (im.xo.get('Width').asNumber() !== w || im.xo.get('Height').asNumber() !== h) continue
      const cruda = sm.readStream().asUint8Array().slice(0, w * h)
      const color = colorDeImagen(im.xo, cruda)
      if (!color) continue
      // con más de 1200 celdas por lado no se mide mejor, sólo se tarda más
      const k = Math.max(1, Math.ceil(Math.max(w, h) / 1200.0))
      const w2 = Math.floor(w / k), h2 = Math.floor(h / k)
      const foto = new Float64Array(w2 * h2)
      for (let j = 0; j < h2 * k; j++) for (let i = 0, o = Math.floor(j / k) * w2; i < w2 * k; i++) foto[o + Math.floor(i / k)] += cruda[j * w + i]
      if (k > 1) for (let i = 0; i < foto.length; i++) foto[i] /= k * k
      const caja = [e, f + d * (h - h2 * k) / h, e + a * (w2 * k) / w, f + d]
      const formas = {}
      for (const q of ['f', 't']) formas[q] = formaDeTexto(mupdf, insts, im.i + 1, im.hasta, bolsa, caja, w2, h2, q === 'f')
      const r = medir(foto, formas, w2, h2, (caja[2] - caja[0]) / w2, (caja[3] - caja[1]) / h2)
      if (r) res.set(im.i, { ...r, color, esc: im.esc })
    } catch (ex) { console.warn('[apariencia] no se pudo medir un efecto del nombre/número:', ex) }
  }
  return res
}

/**
 * Lo que el arte le pide al nombre/número y el sistema NO puede repetir en otro texto
 * (gemelo de `apariencias_no_reproducibles`; desde la 830 la sombra, el resplandor y los patrones
 * se copian solos: acá queda sólo lo que de verdad no se pudo).
 */
export function aparienciasNoReproducibles(mupdf, doc) {
  const halla = new Map()
  const anota = (k, i) => { if (!halla.has(k)) halla.set(k, new Set()); halla.get(k).add(i) }
  try {
    for (let i = 1; i <= doc.countPages(); i++) {
      const page = doc.loadPage(i - 1)
      try {
        const { insts, nombresDe, res: recursos } = recorrerMesa(page)
        let dentro = 0, fotos = 0, textos = 0, sombras = null
        // MÁSCARA de opacidad vigente (brillo interior, desvanecido): la de este nivel y la del grupo
        let mask = false, maskG = false
        const pila = []
        insts.forEach((ins, k) => {
          const op = ins.op
          if (op === 'q') pila.push([mask, maskG])
          else if (op === 'Q') { if (pila.length) [mask, maskG] = pila.pop() }
          else if (op === 'TZgrupo') { maskG = mask || maskG; mask = false }
          else if (op === 'gs' && ins.args.length) {
            const g = recursos.ExtGState.get(ins.args[0].n)
            const sm = _nulo(g) ? null : g.get('SMask')
            if (!_nulo(sm)) mask = sm.isDictionary()
          } else if (dentro && (mask || maskG) && (OPS_PINTA.has(op) || OPS_TEXTO.has(op) || op === 'sh')) {
            anota('brillo interior o borde desvanecido que no se pudo copiar: el texto sale sin él', i)
          }
          if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
            const nn = nombresDe(ins) || []
            if (nn.some((n) => !CAPAS_GRAFICAS.has(n)) || dentro) {
              if (!dentro) { fotos = 0; textos = 0 }
              dentro += 1
            }
          } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
          else if (op === 'EMC' && dentro) {
            dentro -= 1
            if (!dentro && fotos) {
              anota(textos ? 'sombra o brillo que no se pudo copiar: el texto sale sin él'
                : 'texto con desenfoque: en el archivo quedó como una foto y no se puede cambiar', i)
            }
          } else if (dentro && OPS_TEXTO.has(op)) textos += 1
          else if (dentro && /^scn?$/i.test(op) && ins.args.length && ins.args[ins.args.length - 1].n !== undefined) {
            const pat = recursos.Pattern.get(ins.args[ins.args.length - 1].n)
            if (_nulo(pat)) return
            if (op === 'SCN' || op === 'SC') anota('borde con degradado o patrón: sale de un color liso', i)
            else if (!rellenoDe(pat)) anota('relleno con un patrón o degradado que no se pudo copiar', i)
          } else if (dentro && op === 'Do' && ins.args.length) {
            const xo = recursos.XObject.get(ins.args[0].n)
            if (_nulo(xo) || !esImagen(xo)) return
            if (sombras === null) sombras = sombrasDeMesa(mupdf, insts, recursos, nombresDe)
            if (!sombras.get(k)) fotos += 1
          }
        })
      } finally { try { page.destroy() } catch { /* nada */ } }
    }
  } catch { return [] }
  return [...halla.entries()].sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .map(([k, v]) => `${k} (mesa ${[...v].sort((x, y) => x - y).join(', ')})`)
}

export function pasadasPersonalizable(doc, mupdf) {
  const res = {}
  const n = doc.countPages()
  for (let i = 0; i < n; i++) {
    const page = doc.loadPage(i)
    try {
      const { insts, nCs, nombresDe, res: recursos } = recorrerMesa(page)
      let fcol = null, fcsN = null, scol = null, scsN = null, sw = null, tr = 0
      let fdeg = null          // el degradado del relleno vigente (va con `fcol` en el q/Q)
      let sd = null            // el punteado del trazo vigente (`d`)
      let fgs = null           // opacidad / modo de fusión vigentes (`gs`)
      let grupo = 0            // ¿adentro de un grupo de transparencia? (ver `TZgrupo`)
      let ultTj = null         // dónde arrancó el `Tj` anterior (¿el texto vuelve atrás?)
      let vuelve = false
      let tfs = 1.0            // tamaño del `Tf` (Illustrator pone 1 y la escala en `Tm`; Corel, no)
      let sombras = null       // las fotos que son la sombra de su texto (`sombrasDeMesa`)
      let dentro = 0, capa = '', acum = '', pl = []
      // DÓNDE empieza cada pasada: la apariencia «sombra dura / relieve» de Illustrator es el mismo
      // texto dibujado dos veces con un `Td` en el medio. Sin ese corrimiento las dos se pintan en
      // el mismo lugar y la de arriba TAPA a la de abajo (ver `_pasadas_personalizable` en Python).
      let org = []
      let tm = [1, 0, 0, 1, 0, 0], tlm = [1, 0, 0, 1, 0, 0], tl = 0
      const per = new Map()
      const gstack = []
      // El corrimiento NO entra en la comparación (dentro de una pasada cada glifo avanza): se
      // guarda aparte, en `org`, y sólo para la pasada que entra.
      // `nueva`: el texto volvió al principio del renglón, así que es otra capa de la
      // apariencia aunque tenga el mismo color (la sombra dura del mismo color se perdía).
      const add = (p, nueva = false, contorno = false) => {
        if (pl.length && mismaPasada(pl[pl.length - 1], p) && !nueva) return
        pl.push(p)
        const previos = org.filter((o) => o)
        if (p.t === 'e') org.push(null)                 // la sombra va siempre con lo que tiene encima
        // el borde viene como CONTORNOS, no como texto: es el del texto que tiene debajo
        else if (contorno && previos.length) org.push(previos[previos.length - 1])
        else org.push([tm[4], tm[5], Math.hypot(tm[0], tm[1]) * Math.abs(tfs) || 1])
      }
      for (let ii = 0; ii < insts.length; ii++) {
        const ins = insts[ii]
        const op = ins.op
        if (op === 'q') { gstack.push([fcol, fcsN, scol, scsN, sw, tr, fdeg, sd, fgs, grupo, tfs]); continue }
        if (op === 'Q') { if (gstack.length) [fcol, fcsN, scol, scsN, sw, tr, fdeg, sd, fgs, grupo, tfs] = gstack.pop(); continue }
        if (op === 'Tf') { try { tfs = floatOperando(ins.args[1]) || 1.0 } catch { /* queda el anterior */ } continue }
        if (op === 'TZgrupo') { grupo += 1; continue }
        if (op === 'Tr') { tr = trDe(ins, tr); continue }
        if (op === 'BT') { tm = [1, 0, 0, 1, 0, 0]; tlm = [1, 0, 0, 1, 0, 0]; continue }
        if (op === 'Tm' || op === 'Td' || op === 'TD' || op === 'T*' || op === 'TL') {
          try {
            if (op === 'Tm') { tlm = ins.args.map((x) => floatOperando(x)); tm = [...tlm] }
            else if (op === 'TL') tl = floatOperando(ins.args[0])
            else {
              let tx, ty
              if (op === 'T*') { tx = 0; ty = -tl }
              else { tx = floatOperando(ins.args[0]); ty = floatOperando(ins.args[1]); if (op === 'TD') tl = -ty }
              const [a_, b_, c_, d_, e_, f_] = tlm
              tlm = [a_, b_, c_, d_, tx * a_ + ty * c_ + e_, tx * b_ + ty * d_ + f_]
              tm = [...tlm]
            }
          } catch { /* pass */ }
          continue
        }
        if (op === 'cs') fcsN = ins.args.length ? nCs(strOperando(ins.args[0])) : null
        else if (op === 'CS') scsN = ins.args.length ? nCs(strOperando(ins.args[0])) : null
        else if (op === 'k' || op === 'rg' || op === 'g') { fcol = colorDevice(op, ins.args); fdeg = null }
        else if (op === 'K' || op === 'RG' || op === 'G') scol = colorDevice(op.toLowerCase(), ins.args)
        else if (op === 'scn' || op === 'sc') {
          const ult = ins.args.length ? ins.args[ins.args.length - 1] : null
          if (ult && ult.n !== undefined) {                 // 🎨 DEGRADADO (o patrón): un recurso
            fdeg = null
            let pat = null
            try { pat = recursos.Pattern.get(ult.n) } catch { pat = null }
            if (!_nulo(pat)) {
              fdeg = rellenoDe(pat)
              fcol = fdeg ? (colorPrimerParo(fdeg) || ['k', [0, 0, 0, 1]]) : null
            }
          } else {
            fdeg = null
            const c = colorNombrado(fcsN, ins.args)
            if (c !== undefined) fcol = c
          }
        }
        else if (op === 'SCN' || op === 'SC') { const c = colorNombrado(scsN, ins.args); if (c !== undefined) scol = c }
        else if (op === 'w') { try { sw = floatOperando(ins.args[0]) } catch { /* pass */ } }
        else if (op === 'gs') {
          // opacidad y modo de fusión (un nombre al 50 % salía pleno)
          try {
            const g = recursos.ExtGState.get(ins.args[0].n)
            const nv = _nulo(g) ? null : gsDe(g)
            if (grupo && fgs) {
              const mez = { ...fgs }
              for (const k of ['ca', 'CA']) if (nv && nv[k] !== undefined) mez[k] = pyRound(Number(fgs[k] ?? 1) * Number(nv[k]), 4)
              if (nv && nv.bm) mez.bm = nv.bm
              fgs = mez
            } else if (!_nulo(g)) fgs = nv
          } catch { /* sin ExtGState */ }
        }
        else if (op === 'd') {
          // trazo PUNTEADO: sin esto el contorno del arte salía pleno
          try {
            const ar = (ins.args[0] || []).map((x) => pyRound(floatOperando(x), 3))
            sd = ar.length ? [ar, pyRound(floatOperando(ins.args[1]), 3)] : null
          } catch { sd = null }
        }

        if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
          const nombres = nombresDe(ins)
          if (nombres.some((x) => !CAPAS_GRAFICAS.has(x))) {
            // el trazo vigente se HEREDA, como en el PDF (ver `_pasadas_personalizable`, 2026-09-21)
            if (dentro === 0) { acum = ''; pl = []; org = []; capa = nombres.find((x) => !CAPAS_GRAFICAS.has(x)) || '' }
            dentro += 1; continue
          } else if (dentro) dentro += 1
        } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
        else if (op === 'EMC' && dentro) {
          dentro -= 1
          if (!dentro) {
            // AL SALIR DE LA CAPA se vuelca todo (no depende del `ET`, ver Python)
            const t = normNombre(acum)
            // Corrimiento de cada capa respecto de la primera, en fracción del tamaño (el `Td` de
            // Illustrator ya viene así: su `Tf` es 1 y la escala va en el `Tm`).
            if (pl.length && org.length === pl.length) {
              const [x0_, y0_, esc] = org.find((o) => o) || [0, 0, 1]
              pl.forEach((pp, k) => {
                if (!org[k]) return
                const ddx = (org[k][0] - x0_) / esc
                const ddy = (org[k][1] - y0_) / esc
                if (Math.abs(ddx) > 0.002 || Math.abs(ddy) > 0.002) { pp.dx = pyRound(ddx, 5); pp.dy = pyRound(ddy, 5) }
                // copia AGRANDADA (efecto Transformar con escala): cuánto respecto de la 1ª
                const sc = org[k][2] / esc
                if (Math.abs(sc - 1.0) > 0.002) pp.sc = pyRound(sc, 5)
              })
            }
            const _cp = (p) => JSON.parse(JSON.stringify(p))
            if (t && pl.length && !per.has(t)) per.set(t, pl.map(_cp))
            if (capa && pl.length && !per.has(CLAVE_CAPA + capa)) per.set(CLAVE_CAPA + capa, pl.map(_cp))
            acum = ''; pl = []; org = []
          }
          continue
        }
        if (!dentro) continue
        if (op === 'Do' && ins.args.length) {
          // 🌫️ SOMBRA DIFUMINADA / RESPLANDOR: la foto se mide y se guarda la receta (ver Python)
          const xo = recursos.XObject.get(ins.args[0].n)
          if (!_nulo(xo) && esImagen(xo)) {
            if (sombras === null) sombras = sombrasDeMesa(mupdf, insts, recursos, nombresDe)
            const so = sombras.get(ii)
            if (so) {
              const pp = { t: 'e', color: [so.color[0], [...so.color[1]]], w: 0.0, s: pyRound(so.s / so.esc, 4),
                           dx: pyRound(so.dx / so.esc, 4), dy: pyRound(so.dy / so.esc, 4), de: so.de }
              if (fgs && (fgs.ca !== undefined || fgs.bm)) {
                pp.gs = {}
                if (fgs.ca !== undefined) pp.gs.ca = fgs.ca
                if (fgs.bm) pp.gs.bm = fgs.bm
              }
              add(pp, true)
            }
          }
        } else if (op === 'Tj' || op === 'TJ' || op === "'" || op === '"') {
          acum += textoDeTj(ins) || ''
          vuelve = false
          if (ultTj) {
            const ex = tm[4] - ultTj[0], ey = tm[5] - ultTj[1]
            const n = Math.hypot(tm[0], tm[1])
            if (n > 1e-9) vuelve = ((ex * tm[0] + ey * tm[1]) / n) < -0.05 * n
          }
          ultTj = [tm[4], tm[5]]
          // según el modo `Tr`: el borde de Corel es este texto en modo trazo → pasada «S»
          if (fcol !== null && TR_RELLENA.has(tr)) {
            const pp = { t: 'f', color: [fcol[0], [...fcol[1]]], w: 0.0 }
            if (fdeg) pp.grad = { ...fdeg, m: mRel(fdeg.m, tm) }
            if (fgs && (fgs.ca !== undefined || fgs.bm)) {
              pp.gs = {}
              if (fgs.ca !== undefined) pp.gs.ca = fgs.ca
              if (fgs.bm) pp.gs.bm = fgs.bm
            }
            add(pp, vuelve)
          }
          if (TR_TRAZA.has(tr) && scol !== null && sw && sw > 0) add(pasadaTrazo(scol, sw, sd, fgs), vuelve)
        } else if ((op === 'S' || op === 's') && scol !== null && sw && sw > 0) {
          add(pasadaTrazo(scol, sw, sd, fgs), false, true)
        } else if (op === 'B' || op === 'B*' || op === 'b' || op === 'b*') {
          if (fcol !== null) add({ t: 'f', color: [fcol[0], [...fcol[1]]], w: 0.0 }, false, true)
          if (scol !== null && sw && sw > 0) add(pasadaTrazo(scol, sw, sd, fgs), false, true)
        }
      }
      if (per.size) res[String(i + 1)] = per
    } finally {
      page.destroy()
    }
  }
  return res
}

/** `_match_texto`: primero por capa, después por texto (exacto, contención, único). */
function matchTexto(dmesa, tn, capa) {
  if (!dmesa || !dmesa.size) return null
  if (capa) {
    const v = dmesa.get(CLAVE_CAPA + capa)
    if (v !== undefined) return v
    // LA CAPA MANDA: si hay capas anotadas y la de este campo no está, su capa no tiene eso
    // (ver `_match_texto` en motor_pedido.py, 2026-09-30)
    if ([...dmesa.keys()].some((k) => String(k).startsWith(CLAVE_CAPA))) return null
  }
  const txt = [...dmesa].filter(([k]) => !String(k).startsWith(CLAVE_CAPA))
  let v = txt.find(([k]) => k === tn)?.[1]
  if (v === undefined) v = txt.find(([k]) => k && (tn.includes(k) || k.includes(tn)))?.[1]
  if (v === undefined && txt.length === 1) v = txt[0][1]
  return v === undefined ? null : v
}

const copia = (v) => (v === null || v === undefined) ? null : JSON.parse(JSON.stringify(v))

/**
 * `extraer_personalizacion(path_arte, campos=None)` sobre los bytes del arte. `campos` = lista de
 * nombres de campo a buscar; sin ella se auto-descubren las capas que no son de sistema ni
 * «Editable …» (en un arte separado no hay talles como capas: eso es del camino B).
 */
export function extraerPersonalizacion(mupdf, bytes, campos = null) {
  const sys = CAPAS_NO_PERS
  if (campos === null) {
    const d = abrir(mupdf, bytes)
    try {
      // una vez cada capa: Corel la repite en cada página (ver `_orden_capas_archivo`)
      campos = [...new Set(capasUi(d).map((c) => c.text).filter((t) => t))].filter((t) => !sys.has(normNombre(t)) && !esCapaEditable(t))
    } finally { d.destroy() }
  }
  const nativos = leerConDoc(mupdf, bytes, coloresPersonalizable)
  const trazos = leerConDoc(mupdf, bytes, trazoPersonalizable)
  const pasadas = leerConDoc(mupdf, bytes, pasadasPersonalizable)
  const pers = {}

  // `_alto_de_linea`: la altura de la letra más alta del renglón (fracción del tamaño) y qué letras
  const altoDeLinea = (alturas, l) => {
    const s0 = l.spans[0]
    const size = Number(s0.size) || 1.0
    const [bx0, , bx1] = l.bbox
    let alto = 0.0, letras = ''
    for (const s of l.spans) {
      const oy = Number(s.origin[1])
      for (const [c, x, y, tope] of alturas) {
        if (Math.abs(y - oy) <= 0.05 * size && bx0 - 0.5 <= x && x <= bx1 + 0.5) {
          alto = Math.max(alto, (y - tope) / size)
          if (!letras.includes(c)) letras += c
        }
      }
    }
    return [alto > 0 ? pyRound(alto, 4) : null, Array.from(letras).sort().join('').slice(0, 12)]
  }
  const alturasMesa = new Map()        // mesa → letras con su altura real (con la capa aislada)

  const registrar = (mesa, campo, l, capa) => {
    const s0 = l.spans[0]
    const bb = l.bbox
    const txt = pyStrip(l.spans.map((s) => s.text).join(''))
    const tn = normNombre(txt)
    const m = String(mesa)
    if (!pers[m]) pers[m] = {}
    if (!pers[m][campo]) {
      pers[m][campo] = {
        cx: pyRound((bb[0] + bb[2]) / 2, 1), baseline_y: pyRound(s0.origin[1], 1),
        size: pyRound(s0.size, 1), fuente: s0.font.split('+').pop(),
        ancho: pyRound(Math.max(0, bb[2] - bb[0]), 1), color: s0.color,
        colorn: copia(matchTexto(nativos[m], tn, capa)), trazo: copia(matchTexto(trazos[m], tn, capa)),
        pasadas: copia(matchTexto(pasadas[m], tn, capa)),
        alto: null, alto_ref: '',
        baseline_pts: [], _txt: '', _capa: capa,
      }
    }
    const d = pers[m][campo]
    const [a, ref] = altoDeLinea(alturasMesa.get(mesa) || [], l)
    if (a && (d.alto === null || a > d.alto)) d.alto = a
    d.alto_ref = [...new Set(Array.from(d.alto_ref + ref))].sort().join('').slice(0, 12)
    for (const s of l.spans) {
      if (pyStrip(s.text)) d.baseline_pts.push([pyRound(s.origin[0], 1), pyRound(s.origin[1], 1), pyRound(bb[0], 1), pyRound(bb[2], 1)])
    }
    d._txt += txt
  }

  // 1) Por CAPA: aislar cada capa-campo (mostrarla sola) y leer su texto.
  // FANTASMAS (arte de CorelDRAW): lo que se lee con TODAS las capas apagadas es la copia invisible
  // (modo 3) que MuPDF no oculta; al aislar una capa se descuenta una vez cada una. Ver el Python.
  const claveLinea = (l) => [l.spans.map((s) => s.text).join(''), pyRound(l.spans[0].origin[0], 1), pyRound(l.spans[0].origin[1], 1)].join('|')
  const d0 = abrir(mupdf, bytes)
  let capas
  const fantasmas = new Map()
  try {
    capas = capasUi(d0).map((c) => [c.text, c.number])
    for (const c of capasUi(d0)) configurarCapa(d0, c.number, 1)
    const n0 = d0.countPages()
    for (let mesa = 1; mesa <= n0; mesa++) {
      const page = d0.loadPage(mesa - 1)
      try {
        for (const b of textoDict(page)) {
          for (const l of b.lines) {
            if (l.spans.length && pyStrip(l.spans.map((s) => s.text).join(''))) {
              if (!fantasmas.has(mesa)) fantasmas.set(mesa, new Map())
              const f = fantasmas.get(mesa), k = claveLinea(l)
              f.set(k, (f.get(k) || 0) + 1)
            }
          }
        }
      } finally { page.destroy() }
    }
  } finally { d0.destroy() }
  for (const campo of campos) {
    const cn = normNombre(campo)
    if (!capas.some(([name]) => normNombre(name) === cn)) continue
    const campoCanon = CAMPO_ALIAS[cn] || campo
    const d = abrir(mupdf, bytes)
    try {
      for (const c of capasUi(d)) configurarCapa(d, c.number, normNombre(c.text) === cn ? 0 : 1)
      const n = d.countPages()
      for (let mesa = 1; mesa <= n; mesa++) {
        const page = d.loadPage(mesa - 1)
        const fant = new Map(fantasmas.get(mesa) || [])
        alturasMesa.set(mesa, alturasDePagina(page))     // con ESTA capa sola
        try {
          for (const b of textoDict(page)) {
            for (const l of b.lines) {
              if (pyStrip(l.spans.map((s) => s.text).join(''))) {
                if (fant.size) {
                  const k = claveLinea(l)
                  if ((fant.get(k) || 0) > 0) { fant.set(k, fant.get(k) - 1); continue }   // la copia invisible
                }
                registrar(mesa, campoCanon, l, cn)
              }
            }
          }
        } finally { page.destroy() }
      }
    } finally { d.destroy() }
  }

  // Limpiar la línea base (deduplicar, ordenar por x) y RE-MATCHEAR borde/color por el texto completo
  for (const mk of Object.keys(pers)) {
    for (const pl of Object.values(pers[mk])) {
      const bp = pl.baseline_pts || []
      const vistos = new Set(), uniq = []
      for (const p of [...bp].sort((a, b) => a[0] - b[0])) {
        const k = pyRound(p[0], 0) + ',' + pyRound(p[1], 0)
        if (!vistos.has(k)) { vistos.add(k); uniq.push(p) }
      }
      pl.baseline_pts = uniq
      const tn = normNombre(pl._txt || '')
      const cp = pl._capa || null
      if (tn || cp) {
        pl.trazo = copia(matchTexto(trazos[mk], tn, cp)) || pl.trazo
        pl.colorn = copia(matchTexto(nativos[mk], tn, cp)) || pl.colorn
      }
      delete pl._txt
      delete pl._capa
    }
  }
  return pers
}

function leerConDoc(mupdf, bytes, fn) {
  const d = abrir(mupdf, bytes)
  try { return fn(d, mupdf) } finally { d.destroy() }
}
