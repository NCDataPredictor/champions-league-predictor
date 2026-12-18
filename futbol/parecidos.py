"""Contra rivales parecidos (18-dic-2026, pedido de Nicolas): cómo le fue a cada equipo, esta temporada, contra los
rivales cuyo estilo más se parece al del rival de hoy. Ayuda cuando no se han enfrentado en la temporada.

Estilo de un equipo (como contexto._estilo_equipo): posesión, presión (pases que deja dar), dureza (faltas y
amarillas), cuánto ataca de contragolpe y de balón parado, y su nivel (goles a favor y en contra por partido).
Cada rasgo se pasa a puntaje z entre los equipos de la liga y se mide la distancia ponderada.
"""
import math

from futbol.modelo import contexto

PESOS = {"posesion": 1.0, "presion": 1.0, "dureza": 0.7, "contragolpe": 0.7, "balon_parado": 0.7, "gf": 0.8, "gc": 0.8}
N_PARECIDOS = 4
MIN_PJ = 3


def _rasgos(e, liga):
    est = contexto._estilo_equipo(e, liga)
    pj = max(1, e["pj"])
    return {"posesion": est["posesion"], "presion": est["presion"], "dureza": est["dureza"],
            "contragolpe": est["sit_ataque"]["contragolpe"], "balon_parado": est["sit_ataque"]["balon_parado"],
            "gf": e["favor"]["goles"] / pj, "gc": e["contra"]["goles"] / pj}


def _fila(p, t):
    r = p["visitante"] if p["local"] == t else p["local"]
    a, b = p["equipos"].get(t, {}), p["equipos"].get(r, {})
    tj = lambda x: (x.get("amarillas") or 0) + (x.get("rojas") or 0)
    return {"fecha": p["fecha"], "rival": r, "local": p["local"] == t, "gf": a.get("goles"), "gc": b.get("goles"),
            "goles": (a.get("goles") or 0) + (b.get("goles") or 0), "corners": (a.get("corners") or 0) + (b.get("corners") or 0),
            "tarjetas": tj(a) + tj(b), "remates": a.get("remates"), "remates_rival": b.get("remates")}


def _medias(filas):
    n = len(filas)
    if not n:
        return None
    m = lambda k: round(sum(f[k] or 0 for f in filas) / n, 2)
    return {"n": n, "g": sum(f["gf"] > f["gc"] for f in filas), "e": sum(f["gf"] == f["gc"] for f in filas),
            "p": sum(f["gf"] < f["gc"] for f in filas), "goles": m("goles"), "corners": m("corners"),
            "tarjetas": m("tarjetas"), "remates": m("remates"), "remates_rival": m("remates_rival"),
            "ambos": round(sum((f["gf"] or 0) > 0 and (f["gc"] or 0) > 0 for f in filas) / n, 2),
            "over25": round(sum(f["goles"] > 2.5 for f in filas) / n, 2)}


def calcular(db, L, V, temporada):
    E = db["equipos"]
    liga = db["liga"]
    ps = [p for p in db["partidos"] if p.get("temporada") == temporada and p.get("equipos")
          and all(t in p["equipos"] for t in (p["local"], p["visitante"]))]
    eqs = {t for p in ps for t in (p["local"], p["visitante"])}
    R = {t: _rasgos(E[t], liga) for t in eqs if t in E and E[t].get("pj", 0) >= MIN_PJ}
    if L not in R or V not in R or len(R) < 6:
        return None
    z = {}
    for k in PESOS:
        xs = [r[k] for r in R.values() if r[k] is not None]
        mu = sum(xs) / len(xs)
        sd = math.sqrt(sum((x - mu) ** 2 for x in xs) / len(xs)) or 1
        z[k] = (mu, sd)
    zs = {t: {k: ((r[k] if r[k] is not None else z[k][0]) - z[k][0]) / z[k][1] for k in PESOS} for t, r in R.items()}

    def dist(a, b):
        return math.sqrt(sum(PESOS[k] * (zs[a][k] - zs[b][k]) ** 2 for k in PESOS))

    out = {}
    for t, rival in ((L, V), (V, L)):
        mios = [p for p in ps if t in (p["local"], p["visitante"])]
        jugados = {}
        for p in mios:
            r = p["visitante"] if p["local"] == t else p["local"]
            if r != rival and r in zs:
                jugados.setdefault(r, []).append(p)
        cerca = sorted(jugados, key=lambda r: dist(r, rival))[:N_PARECIDOS]
        filas = [_fila(p, t) for r in cerca for p in jugados[r]]
        filas.sort(key=lambda f: f["fecha"], reverse=True)
        out[t] = {"rival_hoy": rival, "parecidos": [{"eq": r, "dist": round(dist(r, rival), 2)} for r in cerca],
                  "partidos": filas, "resumen": _medias(filas), "temporada": _medias([_fila(p, t) for p in mios])}
    return out
