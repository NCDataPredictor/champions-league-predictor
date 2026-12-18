"""Muestra de las simulaciones de cada partido para la web (Mi combinada → probabilidad conjunta y sugerencias).

Pedido de Nicolas (18-dic-2026), igual que en la NBA: con las mismas simulaciones del partido la web cuenta cuántas
veces salen juntas las patas de una combinada del mismo partido (en vez de multiplicarlas como si fueran
independientes) y sugiere cambios de pata que suban la probabilidad del ticket.

Formato de docs/<liga>/data/sims/<id>.bin:
  uint32 (little-endian) largo del encabezado JSON · encabezado {"n", "L", "V", "c16": [...], "cols": [...]} ·
  relleno hasta posición par · columnas uint16 (n valores cada una, c16) · columnas uint8 (n valores cada una, cols).
Columnas: "<EQ>|<stat>" por equipo (goles, córners, tarjetas…; pases en uint16) y, por jugador con
p_juega >= MIN_JUEGA, "<EQ>|<nombre>|on" (1 si jugó) y "<EQ>|<nombre>|<stat>" para sus props.
Las simulaciones salen con semilla fija por partido: si nada cambió, el archivo queda idéntico (git no lo duplica).
"""
import json
import os
import struct
from datetime import date, timedelta

import numpy as np

from futbol.modelo import params as P
from futbol.modelo.mercados import STATS_PROP

N_WEB = 2000          # simulaciones que se publican (de las 20.000): sobra para contar correlaciones entre patas
MIN_JUEGA = 0.25      # jugadores que casi nunca juegan no entran (achica el archivo)
DIAS_GUARDA = 2       # se borran las muestras de partidos de hace más de 2 días (ya no se arman combinadas)


def exportar(sim, eqs, res, outdir):
    n = min(N_WEB, sim["N"])
    L, V = res["match"]["local"], res["match"]["visitante"]
    c8, c16 = {}, {}
    for i, t in enumerate((L, V)):
        st = sim["team"][i]
        for s in P.STATS_EQUIPO:
            (c16 if s == "pases" else c8)[f"{t}|{s}"] = st[s][:n]
        mins = sim["minutos"][i]
        J = sim["jug"][i]
        pj = {x["nombre"]: x["p_juega"] for x in res["jugadores"][t]}
        for j, x in enumerate(eqs[t].jug):
            if pj.get(x["nombre"], 0) < MIN_JUEGA:
                continue
            k = f'{t}|{x["nombre"]}|'
            c8[k + "on"] = (mins[:n, j] > 0).astype(np.uint8)
            for s in STATS_PROP:
                if (s == "atajadas") != (x["grupo"] == "POR"):
                    continue
                c8[k + s] = J[s][:n, j]
    head = json.dumps({"n": n, "L": L, "V": V, "c16": list(c16), "cols": list(c8)}, ensure_ascii=False,
                      separators=(",", ":")).encode()
    partes = [struct.pack("<I", len(head)), head]
    if (4 + len(head)) % 2:
        partes.append(b"\0")
    partes += [np.clip(a, 0, 65535).astype("<u2").tobytes() for a in c16.values()]
    partes += [np.clip(a, 0, 255).astype(np.uint8).tobytes() for a in c8.values()]
    d = os.path.join(outdir, "sims")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, res["id"] + ".bin"), "wb") as fh:
        fh.write(b"".join(partes))


def podar(outdir, hoy=None):
    """Borra las muestras de partidos viejos (la web solo sugiere en partidos por jugarse)."""
    d = os.path.join(outdir, "sims")
    if not os.path.isdir(d):
        return
    corte = ((hoy or date.today()) - timedelta(days=DIAS_GUARDA)).isoformat()
    for f in os.listdir(d):
        if f.endswith(".bin") and f[:10] < corte:
            os.remove(os.path.join(d, f))
