# -*- coding: utf-8 -*-
"""QUÉ APARIENCIA TRAE UNA CAPA DEL ARTE — `py ver_apariencias_arte.py <arte.ai|pdf> <página> <capa>`

Volcado CRUDO de los operadores de esa capa, tal cual los exportó Illustrator/Corel. Es la
herramienta para contestar «el sistema no me reconoce esta apariencia»: se mira el content stream
y se ve de qué está hecha (dos `Tj` con un `Td` en el medio = sombra dura; `scn /P0` = patrón;
`gs` = opacidad; `Do` = efecto rasterizado…). Ver MAPA 828 y la neurona `apariencias`.

Ejemplo:  py ver_apariencias_arte.py "C:/…/BASKET VIALE AZUL.ai" 1 Texto
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pikepdf
from pikepdf import parse_content_stream

ruta, pagina, quiere = sys.argv[1], int(sys.argv[2]), sys.argv[3].lower()
pdf = pikepdf.open(ruta)
pg = pdf.pages[pagina - 1]

def nombres_oc(ref, pg):
    out = []
    try:
        o = (pg.get('/Resources', {}).get('/Properties', {}) or {}).get(str(ref))
        if o is None: return out
        if '/OCGs' in o:
            g = o['/OCGs']; gs = list(g) if isinstance(g, pikepdf.Array) else [g]
            for x in gs:
                try: out.append(str(x.get('/Name', '')))
                except Exception: pass
        elif '/Name' in o: out.append(str(o['/Name']))
    except Exception: pass
    return out

prof, dentro = 0, False
for inst in parse_content_stream(pg):
    op = str(inst.operator)
    if op == 'BDC' and len(inst.operands) == 2 and str(inst.operands[0]) == '/OC':
        nms = [n.lower() for n in nombres_oc(inst.operands[1], pg)]
        if any(quiere in n for n in nms):
            dentro, prof = True, 1
            print(f'--- ENTRA capa {nms} ---'); continue
        if dentro: prof += 1
    elif op in ('BDC', 'BMC') and dentro: prof += 1
    elif op == 'EMC' and dentro:
        prof -= 1
        if prof <= 0: print('--- SALE ---'); dentro = False
        continue
    if dentro:
        ops = []
        for x in inst.operands:
            s = str(x)
            ops.append(s[:60] + ('…' if len(s) > 60 else ''))
        print(f'  {op:<4} {" ".join(ops)}')
