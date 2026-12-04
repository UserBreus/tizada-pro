# -*- coding: utf-8 -*-
"""
CONTRATO: «2XL» Y «2xl» SON EL MISMO TALLE PARA LA BASE — `py verificar_talle_mayusculas.py`.

Qué pasó (2026-12-03, MAPA 822): en el servidor publicado, nombrar una pieza de un molde daba
«error interno del servidor: la base de datos rechazó el dato (ya existe uno igual)» — y no había
nada igual a la vista. El registro del servidor decía:

    IntegrityError en /api/plantilla/grupo_pieza
    Violation of UNIQUE KEY constraint 'UQ_talle' ... duplicate key value is (2258, 2xl)

La base es `Modern_Spanish_CI_AS`: NO distingue mayúsculas e ignora los espacios del final. El
molde ya tenía una fila de talle escrita «2XL» (o «2xl »); el código buscaba «2xl» en un dict de
Python (que SÍ distingue), no la encontraba, la insertaba y la base cortaba. Cada nombrado de pieza
de ese molde fallaba igual, todo el día.

Cómo se prueba SIN tocar la base: una base de mentira EN MEMORIA que compara como SQL Server
(`UQ_talle`, `UQ_variable`, `UQ_diseno_nombre` sin mayúsculas ni espacios finales, y la PK de
`pieza_talle`) y corta con IntegrityError igual que la real. Se corre el `db.py` de VERDAD contra ella.

⚠️ No toca MSSQL ni datos del usuario.
"""
import os
import re
import sys
import tempfile

os.environ["TIZADA_DB_SERVER"] = "localhost\\NO_EXISTE_ES_UNA_PRUEBA"
os.environ["TIZADA_DATOS"] = tempfile.mkdtemp(prefix="verif_talle_may_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db   # noqa: E402   ← el de VERDAD: lo que se prueba es su SQL

sys.stdout.reconfigure(encoding="utf-8")
FALLOS = []


def ok(cond, msg):
    if not cond:
        FALLOS.append(msg)
    print(("  OK    " if cond else "  FALLA ") + msg)


class IntegrityError(Exception):
    pass


def ci(s):
    """Cómo compara Modern_Spanish_CI_AS (lo que se está imitando, no el código bajo prueba)."""
    return str(s).rstrip(" ").lower()


class Base:
    """Lo justo de las tablas que tocan `guardar_registro` y `_proyectar_un_producto`."""

    def __init__(self):
        self.sig = 100
        self.talle = {}      # id -> [producto_id, nombre, orden]
        self.variable = {}   # id -> [producto_id, clave, label]
        self.diseno = {}     # id -> [producto_id, nombre]
        self.pieza = {}      # id -> [producto_id, id_en_molde, nombre]
        self.pieza_talle = set()

    def nuevo(self):
        self.sig += 1
        return self.sig

    def _unico(self, tabla, pid, nombre, menos=None):
        for i, f in tabla.items():
            if i != menos and f[0] == pid and ci(f[1]) == ci(nombre):
                raise IntegrityError(f"Violation of UNIQUE KEY constraint. duplicate key ({pid}, {nombre})")


BASE = Base()


class Cursor:
    def __init__(self):
        self._filas = []
        self.rowcount = 1
        self.description = None
        self.fast_executemany = False

    def fetchone(self):
        return self._filas.pop(0) if self._filas else None

    def fetchall(self):
        f, self._filas = self._filas, []
        return f

    def executemany(self, sql, filas):
        for f in filas:
            self.execute(sql, *f)

    def execute(self, sql, *a):
        if len(a) == 1 and isinstance(a[0], (list, tuple)):
            a = tuple(a[0])
        s = " ".join(sql.split())
        B = BASE
        self._filas = []
        if s.startswith("SELECT id FROM producto WITH"):
            self._filas = [(7,)]
        elif s.startswith("SELECT id, nombre FROM talle WHERE producto_id=?"):
            self._filas = [(i, f[1]) for i, f in B.talle.items() if f[0] == a[0]]
        elif s.startswith("INSERT INTO talle"):
            B._unico(B.talle, a[0], a[1])
            i = B.nuevo()
            B.talle[i] = [a[0], a[1], a[2]]
            self._filas = [(i,)]
        elif s.startswith("UPDATE talle SET nombre=?"):
            B._unico(B.talle, B.talle[a[1]][0], a[0], menos=a[1])
            B.talle[a[1]][1] = a[0]
        elif s.startswith("UPDATE talle SET orden=?"):
            B.talle[a[1]][2] = a[0]
        elif s.startswith("SELECT id, clave FROM variable"):
            self._filas = [(i, f[1]) for i, f in B.variable.items() if f[0] == a[0]]
        elif s.startswith("INSERT INTO variable"):
            B._unico(B.variable, a[0], a[1])
            i = B.nuevo()
            B.variable[i] = [a[0], a[1], a[2]]
            self._filas = [(i,)]
        elif s.startswith("UPDATE variable SET clave=?"):
            B._unico(B.variable, B.variable[a[4]][0], a[0], menos=a[4])
            B.variable[a[4]][1] = a[0]
        elif s.startswith("SELECT id, nombre FROM diseno"):
            self._filas = [(i, f[1]) for i, f in B.diseno.items() if f[0] == a[0]]
        elif s.startswith("INSERT INTO diseno"):
            B._unico(B.diseno, a[0], a[1])
            i = B.nuevo()
            B.diseno[i] = [a[0], a[1]]
            self._filas = [(i,)]
        elif s.startswith("UPDATE diseno SET nombre=?"):
            B._unico(B.diseno, B.diseno[a[3]][0], a[0], menos=a[3])
            B.diseno[a[3]][1] = a[0]
        elif s.startswith("INSERT INTO pieza ("):
            i = B.nuevo()
            B.pieza[i] = [a[0], a[1], a[2]]
            self._filas = [(i,)]
        elif s.startswith("DELETE FROM pieza WHERE producto_id=?"):
            B.pieza = {i: f for i, f in B.pieza.items() if f[0] != a[0]}
        elif s.startswith("DELETE FROM pieza_talle WHERE pieza_id IN"):
            vivas = {i for i, f in B.pieza.items() if f[0] == a[0]}
            B.pieza_talle = {k for k in B.pieza_talle if k[0] not in vivas}
        elif s.startswith("INSERT INTO pieza_talle"):
            if (a[0], a[1]) in B.pieza_talle:
                raise IntegrityError("Violation of PRIMARY KEY constraint 'PK_pieza_talle'")
            B.pieza_talle.add((a[0], a[1]))
        elif s.startswith("SELECT COL_LENGTH"):
            self._filas = [(4,)]
        elif s.startswith("SELECT id, legacy_id FROM pieza"):
            self._filas = []
        elif s.startswith("SELECT TOP 1 1 FROM pieza_talle WHERE talle_id=?"):
            self._filas = [(1,)] if any(k[1] == a[0] for k in B.pieza_talle) else []
        # el resto (DELETE de mapeo/junta/variable_pieza, UPDATE producto…) no cambia lo que se mira


class Conexion:
    autocommit = False

    def cursor(self):
        return Cursor()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


db.conectar = lambda *a, **k: Conexion()
db._producto_id = lambda cur, legacy, crear=False, nombre=None: 7
db._PT_IDX_MESA = True


def nombres_talle():
    return sorted(f[1] for f in BASE.talle.values() if f[0] == 7)


def guardar(reg):
    piezas = [{"id": i + 1, "clave": c} for i, c in enumerate(reg)]
    try:
        db.guardar_registro("prod_prueba", piezas, reg)
        return None
    except Exception as e:
        return e


print("\n1) La fila ya está «2XL» y el registro trae «2xl» (el caso del publicado)")
BASE.talle[1] = [7, "2XL", 0]
BASE.talle[2] = [7, "M", 1]
e = guardar({"Frente": {"2xl": {"mesa": 1}, "M": {"mesa": 1}}, "Espalda": {"2xl": {"mesa": 1}}})
ok(e is None, f"🔴 nombrar una pieza ya no choca contra UQ_talle ({type(e).__name__ if e else 'sin error'})")
ok(nombres_talle() == ["2xl", "M"], f"no se crea un talle repetido y queda escrito como lo trae el registro: {nombres_talle()}")
ok(1 in BASE.talle, "se reusa la MISMA fila (los editables/pedidos que la apuntan no quedan huérfanos)")

print("\n2) Espacio al final: «2xl » en la base, «2xl» en el registro")
BASE.talle[1][1] = "2xl "
e = guardar({"Frente": {"2xl": {"mesa": 1}}})
ok(e is None and nombres_talle() == ["2xl", "M"], f"tampoco choca y no duplica: {nombres_talle()}")

print("\n3) El registro trae las DOS grafías («2XL» y «2xl») de la misma pieza")
e = guardar({"Frente": {"2XL": {"mesa": 1}, "2xl": {"mesa": 1}}, "Manga": {"2xl": {"mesa": 1}}})
ok(e is None, f"ni UQ_talle ni la PK de pieza_talle cortan ({type(e).__name__ if e else 'sin error'})")
ok(len([n for n in nombres_talle() if ci(n) == "2xl"]) == 1, f"una sola fila para las dos grafías: {nombres_talle()}")

print("\n4) Guardar el CATÁLOGO con la config en otra grafía que el registro")
BASE.talle[1][1] = "2xl"
try:
    db._proyectar_un_producto(7, {"talles": ["2XL", "M", "L"],
                                  "variantes": [{"clave": "Remera"}, {"clave": "remera "}],
                                  "disenos": [{"nombre": "Liso"}, {"nombre": "LISO"}]}, Cursor())
    e = None
except Exception as ex:
    e = ex
ok(e is None, f"🔴 la proyección del catálogo no choca contra UQ_talle/UQ_variable/UQ_diseno ({type(e).__name__ if e else 'sin error'})")
ok(nombres_talle() == ["2xl", "L", "M"], f"«2XL» de la config reusa «2xl» del registro (no lo renombra: manda la geometría): {nombres_talle()}")
ok(len([f for f in BASE.variable.values() if f[0] == 7]) == 1, "variables «Remera»/«remera »: una sola fila")
ok(len([f for f in BASE.diseno.values() if f[0] == 7]) == 1, "diseños «Liso»/«LISO»: una sola fila")

print("\n5) Re-proyectar con la variable renombrada sólo en mayúsculas")
try:
    db._proyectar_un_producto(7, {"talles": ["2XL", "M", "L"], "variantes": [{"clave": "REMERA"}],
                                  "disenos": [{"nombre": "Liso"}]}, Cursor())
    e = None
except Exception as ex:
    e = ex
_cl = [f[1] for f in BASE.variable.values() if f[0] == 7]
ok(e is None and _cl == ["REMERA"], f"la misma fila, con la clave como la tiene la config ahora: {_cl}")

print()
if FALLOS:
    print(f"FALLAN {len(FALLOS)}:")
    for f in FALLOS:
        print("  · " + f)
    sys.exit(1)
print("TODO OK: talles, variables y diseños se buscan como compara la base (sin mayúsculas ni espacios finales)")
