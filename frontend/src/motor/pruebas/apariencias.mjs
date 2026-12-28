// node frontend/src/motor/pruebas/apariencias.mjs <salida.json> <arte.pdf>…
// Lee con el motor del navegador la pila de Apariencias y los avisos de cada arte.
// Lo compara `verificar_apariencias.py` contra `motor_pedido`.
import fs from 'node:fs'
import * as mupdf from 'mupdf'
import { pasadasPersonalizable, coloresPersonalizable, aparienciasNoReproducibles } from '../arte/personalizacion.js'

const [, , salida, ...artes] = process.argv
const out = {}
for (const a of artes) {
  const doc = mupdf.Document.openDocument(fs.readFileSync(a), 'application/pdf').asPDF()
  out[a] = { pasadas: pasadasPersonalizable(doc, mupdf), colores: coloresPersonalizable(doc), avisos: aparienciasNoReproducibles(mupdf, doc) }
  doc.destroy()
}
fs.writeFileSync(salida, JSON.stringify(out, (k, v) => (v instanceof Map ? Object.fromEntries(v) : v)))
