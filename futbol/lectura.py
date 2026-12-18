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
    return {**lec, "lineas": lineas}
