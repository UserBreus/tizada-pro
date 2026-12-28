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
import { pyRound, pyStrip } from '../py.js'
import { instrucciones, contenidoCrudo } from '../pdf/contenido.js'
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
            } else if (base === '/DeviceN' && o.length > 1) {
              n = o.get(1).length
            } else n = { '/CalRGB': 3, '/CalGray': 1, '/Separation': 1 }[base] ?? null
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
      if (base === '/DeviceN' && o.length > 1) return o.get(1).length
      return { '/CalRGB': 3, '/CalGray': 1, '/Separation': 1 }[base] ?? null
    }
    return { '/DeviceCMYK': 4, '/DeviceRGB': 3, '/DeviceGray': 1 }[o.isName() ? '/' + o.asName() : ''] ?? null
  } catch { return null }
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
             m: (_nulo(m) || m.length !== 6) ? [1, 0, 0, 1, 0, 0] : nums(m) }
  } catch { return null }
}

function colorPrimerParo(deg) {
  try {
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

function recorrerMesa(page) {
  let res
  try { res = page.getObject().get('Resources') } catch { res = null }
  const bolsa = {}
  for (const c of RES_CATS) bolsa[c] = new Map()
  for (const c of RES_CATS) {
    try {
      const d = res.get(c)
      if (_nulo(d) || !d.isDictionary()) continue
      d.forEach((v, k) => bolsa[c].set(String(k), v))
    } catch { /* sin esa categoría */ }
  }
  const insts = instsPlanas(contenidoCrudo(page), res, '', 0, new Set(), bolsa)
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
            const dg = _nulo(pat) ? null : degradadoDe(pat)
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

const mismaPasada = (a, b) => a.t === b.t && a.w === b.w && a.color[0] === b.color[0] &&
  a.color[1].length === b.color[1].length && a.color[1].every((v, i) => v === b.color[1][i])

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

/**
 * Lo que el arte le pide al nombre/número y el sistema NO puede repetir en otro texto
 * (gemelo de `apariencias_no_reproducibles`, MAPA 829).
 */
export function aparienciasNoReproducibles(doc) {
  const halla = new Map()
  try {
    for (let i = 1; i <= doc.countPages(); i++) {
      const page = doc.loadPage(i - 1)
      try {
        const { insts, nombresDe, res: recursos } = recorrerMesa(page)
        let dentro = 0
        for (const ins of insts) {
          const op = ins.op
          if (op === 'BDC' && ins.args.length === 2 && ins.args[0].n === 'OC') {
            const nn = nombresDe(ins) || []
            if (nn.some((n) => !CAPAS_GRAFICAS.has(n)) || dentro) dentro += 1
          } else if ((op === 'BDC' || op === 'BMC') && dentro) dentro += 1
          else if (op === 'EMC' && dentro) dentro -= 1
          else if (dentro && (op === 'scn' || op === 'sc') && ins.args.length && ins.args[ins.args.length - 1].n !== undefined) {
            try {
              const pat = recursos.Pattern.get(ins.args[ins.args.length - 1].n)
              const pt = _nulo(pat) ? null : pat.get('PatternType')
              if (!_nulo(pt) && Math.trunc(pt.asNumber()) === 1) {
                if (!halla.has('patrón de mosaico')) halla.set('patrón de mosaico', new Set())
                halla.get('patrón de mosaico').add(i)
              }
            } catch { /* sin patrón */ }
          } else if (dentro && op === 'Do' && ins.args.length) {
            try {
              const xo = recursos.XObject.get(ins.args[0].n)
              const st = _nulo(xo) ? null : xo.get('Subtype')
              if (!_nulo(st) && st.isName() && st.asName() === 'Image') {
                const k = 'efecto rasterizado (sombra paralela o desenfoque)'
                if (!halla.has(k)) halla.set(k, new Set())
                halla.get(k).add(i)
              }
            } catch { /* sin imagen */ }
          }
        }
      } finally { try { page.destroy() } catch { /* nada */ } }
    }
  } catch { return [] }
  return [...halla.entries()].sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .map(([k, v]) => `${k} (mesa ${[...v].sort((x, y) => x - y).join(', ')})`)
}

export function pasadasPersonalizable(doc) {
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
      const add = (p, nueva = false) => {
        if (pl.length && mismaPasada(pl[pl.length - 1], p) && !nueva) return
        pl.push(p)
        org.push([tm[4], tm[5], Math.hypot(tm[0], tm[1]) || 1])
      }
      for (const ins of insts) {
        const op = ins.op
        if (op === 'q') { gstack.push([fcol, fcsN, scol, scsN, sw, tr, fdeg, sd, fgs, grupo]); continue }
        if (op === 'Q') { if (gstack.length) [fcol, fcsN, scol, scsN, sw, tr, fdeg, sd, fgs, grupo] = gstack.pop(); continue }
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
              fdeg = degradadoDe(pat)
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
              const [x0_, y0_, esc] = org[0]
              pl.forEach((pp, k) => {
                const ddx = (org[k][0] - x0_) / esc
                const ddy = (org[k][1] - y0_) / esc
                if (Math.abs(ddx) > 0.002 || Math.abs(ddy) > 0.002) { pp.dx = pyRound(ddx, 5); pp.dy = pyRound(ddy, 5) }
              })
            }
            const _cp = (p) => {
              const o = { t: p.t, color: [p.color[0], [...p.color[1]]], w: p.w }
              if (p.dx !== undefined) { o.dx = p.dx; o.dy = p.dy }
              if (p.grad !== undefined) o.grad = JSON.parse(JSON.stringify(p.grad))
              if (p.d !== undefined) o.d = [[...p.d[0]], p.d[1]]
              if (p.gs !== undefined) o.gs = { ...p.gs }
              return o
            }
            if (t && pl.length && !per.has(t)) per.set(t, pl.map(_cp))
            if (capa && pl.length && !per.has(CLAVE_CAPA + capa)) per.set(CLAVE_CAPA + capa, pl.map(_cp))
            acum = ''; pl = []; org = []
          }
          continue
        }
        if (!dentro) continue
        if (op === 'Tj' || op === 'TJ' || op === "'" || op === '"') {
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
          add(pasadaTrazo(scol, sw, sd, fgs))
        } else if (op === 'B' || op === 'B*' || op === 'b' || op === 'b*') {
          if (fcol !== null) add({ t: 'f', color: [fcol[0], [...fcol[1]]], w: 0.0 })
          if (scol !== null && sw && sw > 0) add(pasadaTrazo(scol, sw, sd, fgs))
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
  try { return fn(d) } finally { d.destroy() }
}
