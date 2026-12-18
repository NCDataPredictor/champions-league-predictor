"""Lectura del partido (18-dic-2026, pedido de Nicolas): un resumen corto que mezcla los datos del modelo con cómo
juega cada equipo (entrenador, sistema, presión, transiciones, balón parado, estado), para decir cómo se
desarrollaría el partido y qué eventos y líneas favorece.

La escribe un analista (Claude, con la prensa de la semana) en futbol/<liga>/lectura/<id>.json:
  {"escrita": "2026-12-18", "titulo": "…", "como_juegan": {"FRO": "…", "LAZ": "…"}, "desarrollo": "…",
   "lineas": [{"tipo": "resultado", "stat": "btts", "lado": "si", "por": "…"},
              {"tipo": "equipo", "jugador": "FRO", "stat": "corners", "lado": "over", "linea": 5.5, "por": "…"},
              {"tipo": "jugador", "jugador": "Marcus Thuram", "equipo": "INT", "stat": "remates", "lado": "over", "linea": 2.5}],
   "fuentes": [{"t": "Calcionews24", "u": "https://…"}]}
La probabilidad de cada línea se toma del modelo en cada corrida (así se mueve con alineaciones y cuotas). Una línea
que el modelo ya no publica se deja fuera.
"""
import json
import os

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _over(ov, linea):
    for l, p in ov or []:
        if abs(l - linea) < 1e-9:
            return p
    return None


def prob(res, x):
    pa = res["partido"]
    lado = x.get("lado")
    if x["tipo"] == "resultado":
        s = x["stat"]
        if s == "1x2":
            i = {"1": 0, "X": 1, "2": 2}.get(lado)
            return pa["1x2"][i] if i is not None else None
        if s == "doble":
            return (pa.get("doble_oportunidad") or {}).get(lado)
        if s == "btts":
            return pa["ambos_marcan"] if lado == "si" else 1 - pa["ambos_marcan"]
        if s == "marcador":
            return dict(pa.get("marcadores") or []).get(lado)
        return None
    if x["tipo"] == "equipo":
        q = x["jugador"]
        ov = ((pa.get("totales") or {}).get(x["stat"]) if q == "partido" else (res["equipos"].get(q) or {}).get(x["stat"])) or {}
        po = _over(ov.get("over"), x["linea"])
    elif x["tipo"] == "jugador":
        j = next((j for j in res["jugadores"].get(x.get("equipo"), []) if j["nombre"] == x["jugador"]), None)
        if j and x["stat"] == "goles":   # gol del jugador (anotador): prob. del modelo de que marque si juega
            return j.get("p_gol") if lado == "over" and x["linea"] == 0.5 else None
        st = j and j["stats"].get(x["stat"])
        po = _over(st.get("titular_over") or st.get("over"), x["linea"]) if st else None
    else:
        return None
    if po is None:
        return None
    return po if lado == "over" else 1 - po


def para(liga, res):
    f = os.path.join(RAIZ, "futbol", liga, "lectura", res["id"] + ".json")
    if not os.path.exists(f):
        return None
    with open(f, encoding="utf-8") as fh:
        lec = json.load(fh)
    lineas = []
    for x in lec.get("lineas", []):
        p = prob(res, x)
        if p is not None:
            lineas.append({**x, "p": round(p, 3)})
    out = {**lec, "lineas": lineas}
    if lec.get("me_arriesgo"):   # la apuesta más atrevida de la lectura
        p = prob(res, lec["me_arriesgo"])
        out["me_arriesgo"] = {**lec["me_arriesgo"], "p": round(p, 3)} if p is not None else None
    return out


def _goles_de(p, t, j):
    return sum(1 for e in p.get("eventos", []) if e.get("tipo") == "goles" and e.get("equipo") == t and not e.get("propia")
               and e.get("jugador") in (j["id"], j["nombre"]))


def figuras(res, hist, temporada, n=2):
    """Jugadores clave de cada equipo (18-dic, pedido de Nicolas): prob. de marcar del modelo, goles en sus últimos 5
    partidos jugados, racha, goles en la temporada y goles contra el rival de hoy (todos los cruces del histórico)."""
    L, V = res["match"]["local"], res["match"]["visitante"]
    fecha = res["match"]["fecha"]
    out = {}
    for t, rival in ((L, V), (V, L)):
        ps = sorted((p for p in hist if t in (p.get("local"), p.get("visitante")) and p.get("fecha", "") < fecha), key=lambda p: p["fecha"])
        cands = sorted((j for j in res["jugadores"].get(t, []) if j.get("p_titular", 0) >= .6 and j.get("p_gol")), key=lambda j: -j["p_gol"])[:4]
        filas = []
        for j in cands:
            jugo = [p for p in ps if any(x.get("jugo") and (x.get("id") == j["id"] or x.get("nombre") == j["nombre"])
                                         for x in (p.get("jugadores") or {}).get(t, []))]
            ult = jugo[-5:]
            gs = [_goles_de(p, t, j) for p in ult]
            racha = 0
            for g in reversed(gs):
                if not g:
                    break
                racha += 1
            temp = [p for p in jugo if p.get("temporada") == temporada]
            vs = [p for p in jugo if rival in (p.get("local"), p.get("visitante"))]
            filas.append({"nombre": j["nombre"], "pos": j.get("pos"), "p_gol": j["p_gol"], "g5": sum(gs), "n5": len(ult),
                          "racha": racha, "g_temp": sum(_goles_de(p, t, j) for p in temp), "pj_temp": len(temp),
                          "g_rival": sum(_goles_de(p, t, j) for p in vs), "pj_rival": len(vs)})
        filas.sort(key=lambda f: (-(f["p_gol"] + 0.04 * f["g5"])))
        out[t] = filas[:n]
    return out
