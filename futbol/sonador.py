"""Soñadora por partido: partido a partido, 1 o 2 líneas que la casa ofrece muy por debajo (o muy por encima, si es
"Menos de") de lo que proyecta el modelo, y con ellas la combinada del día.

Pedido de Nicolas (23-dic-2026), igual que en la NBA. Reemplaza al parlay soñador del 24-nov (cuota total 50-200, muchas
patas), que casi nunca salía ni entraba. Entran líneas de equipo, totales del partido (más y menos) y props de jugador.

Reglas (margen = distancia entre la proyección y la línea, a favor del pick, en desviaciones: (media - línea) / √media):
  - solo cuotas REALES de la casa, entre CUOTA[0] y CUOTA[1], y sin perder demasiado valor (EV ≥ EV_MIN);
  - equipo y total: el margen debe ser ≥ MARGEN con la media del modelo Y con el promedio de los partidos recientes de los
    dos equipos; cuenta el menor de los dos;
  - jugador: como mucho 1 por partido, casi seguro titular (≥ MIN_TITULAR) y con P_JUGADOR según el modelo. Van más
    exigentes porque en la prueba las props de jugador pierden contra la casa;
  - hasta 2 por partido (con más de MUCHOS partidos ese día, el 2.º solo si su margen es ≥ FUERTE); un 3.º si hay mucho
    valor (≥ EXTRA). Nunca dos de la misma estadística: serían casi la misma apuesta. Si la proyección casi iguala las
    líneas, el partido se salta;
  - combinada del día (`patas`): el mejor pick de cada partido, los PATAS de más margen; hacen falta 2 partidos. El resto
    de los picks va en `resto`, y `todas` es la cuota de juntarlos todos.
Se rehace en cada corrida hasta que empieza el primer partido del día; ahí queda congelada con lo publicado antes.
"""
import json
import math
import os
from datetime import datetime, timezone

ESTILO = "proyeccion"
P_MIN = 0.60                 # líneas que se guardan en el JSON de cada partido (`lineas_casa`)
CUOTA_GUARDAR = (1.15, 3.0)
CUOTA = (1.20, 1.60)
EV_MIN = -0.05
MARGEN = 0.50
FUERTE = 0.80
EXTRA = 1.20
MUCHOS = 8
PATAS = 5
MIN_TITULAR = 0.75           # la prob. de una prop es "si juega"
P_JUGADOR = 0.80


def _margen(x, media):
    if media is None or media <= 0:
        return None
    return (1 if x["lado"] == "over" else -1) * (media - x["linea"]) / math.sqrt(media)


def margen(x):
    """Margen del pick, o None si no se puede medir: en equipo y total, el menor entre modelo e historial."""
    m = _margen(x, x.get("media"))
    if x["tipo"] == "jugador" or m is None:
        return m
    h = _margen(x, x.get("prom"))
    return None if h is None else min(m, h)


def del_partido(lineas, titular, n_partidos):
    """Los picks de un partido, de mayor a menor margen (0 a 3)."""
    cands = []
    for x in lineas:
        m = margen(x)
        if m is None or m < MARGEN or not CUOTA[0] <= x["cuota"] <= CUOTA[1] or x["ev"] < EV_MIN:
            continue
        if x["tipo"] == "jugador" and (x["p_modelo"] < P_JUGADOR or titular.get((x["equipo"], x["jugador"]), 0) < MIN_TITULAR):
            continue
        cands.append({**x, "margen": round(m, 2)})
    cands.sort(key=lambda x: (-x["margen"], -x["p"]))
    out, stats, jug = [], set(), 0
    for x in cands:
        minimo = (MARGEN, FUERTE if n_partidos > MUCHOS else MARGEN, EXTRA)[len(out)]
        if x["margen"] < minimo:
            break
        if x["stat"] in stats or (x["tipo"] == "jugador" and jug):
            continue
        out.append(x)
        stats.add(x["stat"])
        jug += x["tipo"] == "jugador"
        if len(out) == 3:
            break
    return out


def _juntar(ks):
    q, p = math.prod(k["cuota"] for k in ks), math.prod(k["p"] for k in ks)
    return {"n": len(ks), "cuota": round(q, 2), "p": round(p, 5), "ev": round(p * q - 1, 3)}


def armar(partidos):
    """partidos: [{id, game, fecha, hora, lineas, titular, cuotas}] de un mismo día. Devuelve la soñadora o None."""
    por_partido, saltados = [], []
    for g in partidos:
        ks = del_partido(g["lineas"], g["titular"], len(partidos))
        if ks:
            por_partido.append([{**k, **{c: g[c] for c in ("id", "game", "fecha", "hora")}} for k in ks])
        else:
            saltados.append({"id": g["id"], "game": g["game"], "por": "margen" if g["cuotas"] else "cuotas"})
    if not por_partido:
        return None
    mejores = sorted((ks[0] for ks in por_partido), key=lambda k: -k["margen"])[:PATAS]
    patas = mejores if len(mejores) >= 2 else []
    resto = [k for ks in por_partido for k in ks if not any(k is x for x in patas)]
    orden = lambda ks: sorted(ks, key=lambda k: (k.get("hora") or "", k["game"], -k["margen"]))  # noqa: E731
    return {"estilo": ESTILO, **_juntar(patas), "patas": orden(patas), "resto": orden(resto),
            "todas": _juntar(patas + resto), "saltados": saltados}


def armar_jornada(outdir, lista, previos):
    """Una soñadora por fecha con los partidos de index.json; respeta las ya congeladas (su día ya empezó)."""
    ahora = datetime.now(timezone.utc)
    por_dia = {}
    for r in lista:
        por_dia.setdefault(r["fecha"], []).append(r)
    out = {}
    for fecha, rs in sorted(por_dia.items()):
        datos = []
        for r in rs:
            try:
                with open(os.path.join(outdir, r["id"] + ".json"), encoding="utf-8") as fh:
                    datos.append(json.load(fh))
            except OSError:
                pass
        inicios = [datetime.fromisoformat(d["match"]["utc"].replace("Z", "+00:00")) for d in datos if d["match"].get("utc")]
        empezo = bool(inicios) and min(inicios) <= ahora
        if empezo and fecha in previos:
            out[fecha] = {**previos[fecha], "congelado": True}
            continue
        if empezo:
            continue   # nunca se publicó antes de empezar: no se inventa una a posteriori
        s = armar([{"id": d["id"], "game": d["match"]["local"] + "–" + d["match"]["visitante"],
                    "fecha": d["match"]["fecha"], "hora": d["match"].get("hora_bogota"),
                    "lineas": d.get("lineas_casa") or [], "cuotas": bool(d.get("lineas_casa") or d.get("cuotas_casa")),
                    "titular": {(t, j["nombre"]): j.get("p_titular") or 0
                                for t, js in (d.get("jugadores") or {}).items() for j in js}} for d in datos])
        if s:
            s["armado"] = ahora.strftime("%Y-%m-%dT%H:%MZ")
            out[fecha] = s
    return out
