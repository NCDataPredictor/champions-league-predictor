"""Recuento de los picks publicados de una liga contra los resultados reales.

Uso:  python -m futbol.recuento champions

Lee lo publicado (docs/<web>/data/<partido>.json: picks, 1X2 del modelo y consenso de casas) y el histórico de
FotMob (futbol/<liga>/historico/*.json). Cada pick de un partido ya jugado se liquida a 1 unidad y se guarda en
futbol/<liga>/recuento/picks.json, que se va acumulando (un pick liquidado no se vuelve a tocar aunque el JSON
del partido cambie o desaparezca). Escribe docs/<web>/data/recuento.json para la sección Rendimiento de la web:
resumen, por estadística, por casa, por jornada, picks y calibración del 1X2 (modelo vs mercado). El resumen
general cuenta todo lo acumulado; el detalle (jornadas, picks y partidos) solo llega a las últimas JORNADAS_WEB.
"""
import glob
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = {"champions": "champions"}
JORNADAS_WEB = 10   # jornadas con detalle en la web; lo anterior solo suma al resumen general
STAT_JUG = {"faltas": "faltas_cometidas"}   # nombre del stat del pick -> campo del histórico de jugadores


def _cargar(p, defecto):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return defecto


def _norm(s):
    import unicodedata
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().strip()


def clave(pid, k):
    return f'{pid}|{k["tipo"]}|{k["jugador"]}|{k["stat"]}|{k["linea"]}|{k["lado"]}'


def real_de(k, h):
    """Valor real de la estadística del pick en el partido h (histórico) o None si no se puede saber."""
    if k["tipo"] == "equipo":
        def v(t):
            e = h["equipos"].get(t) or {}
            if k["stat"] == "tarjetas":
                return None if "amarillas" not in e else e.get("amarillas", 0) + e.get("rojas", 0)
            return e.get(k["stat"])
        if k["jugador"] == "partido":
            a, b = v(h["local"]), v(h["visitante"])
            return None if a is None or b is None else a + b
        return v(k["jugador"])
    js = (h.get("jugadores") or {}).get(k.get("equipo"), [])
    j = next((x for x in js if _norm(x["nombre"]) == _norm(k["jugador"])), None)
    if not j or not j.get("jugo"):
        return "no jugó"
    campo = STAT_JUG.get(k["stat"], k["stat"])
    if k["stat"] == "atajadas" and campo not in j:
        # el histórico viejo no trae atajadas: remates a puerta del rival − goles recibidos, solo si el portero
        # jugó todo el partido (si no, no se sabe cuáles le tocaron a él)
        if not (j.get("titular") and (j.get("min_sale") or 0) >= 90):
            return None
        rival = h["visitante"] if k.get("equipo") == h["local"] else h["local"]
        er = h["equipos"].get(rival) or {}
        if er.get("remates_puerta") is None or er.get("goles") is None:
            return None
        return max(0, er["remates_puerta"] - er["goles"])
    if k["stat"] == "tarjetas":
        return j.get("amarillas", 0) + j.get("rojas", 0)
    return j.get(campo)


def liquidar(k, h):
    real = real_de(k, h)
    if real == "no jugó":
        return {"estado": "nulo", "real": None, "u": 0.0}
    if real is None:
        return None
    gana = real > k["linea"] if k["lado"] == "over" else real < k["linea"]
    return {"estado": "ganado" if gana else "perdido", "real": real, "u": round(k["cuota"] - 1, 3) if gana else -1.0}


def _resumen(xs):
    hechos = [x for x in xs if x["estado"] in ("ganado", "perdido")]
    g = sum(x["estado"] == "ganado" for x in hechos)
    u = sum(x["u"] for x in hechos)
    return {"n": len(hechos), "ganados": g, "perdidos": len(hechos) - g, "acierto": round(g / len(hechos), 4) if hechos else None,
            "unidades": round(u, 2), "roi": round(u / len(hechos), 4) if hechos else None,
            "cuota_media": round(sum(x["cuota"] for x in hechos) / len(hechos), 2) if hechos else None,
            "p_media": round(sum(x.get("p") or 0 for x in hechos) / len(hechos), 4) if hechos else None}


def _logloss(p, i):
    return -math.log(max(1e-6, p[i]))


def main(liga):
    web = WEB[liga]
    dd = os.path.join(RAIZ, "docs", web, "data")
    hist = {}
    for f in glob.glob(os.path.join(RAIZ, "futbol", liga, "historico", "*.json")):
        for h in _cargar(f, []):
            if h.get("equipos"):
                hist[h["id"]] = h
    f_acum = os.path.join(RAIZ, "futbol", liga, "recuento", "picks.json")
    acum = _cargar(f_acum, {"picks": {}, "partidos": {}})
    jmap = {}   # id del partido -> jornada (del JSON publicado o, si ya no está, del histórico)

    for f in sorted(glob.glob(os.path.join(dd, "20*.json"))):
        d = _cargar(f, None)
        if not d or d.get("ejemplo"):
            continue
        pid = d["id"]
        jmap[pid] = d["match"].get("jornada")
        h = hist.get(pid)
        if not h:
            continue
        m = d["match"]
        for k in d.get("picks") or []:
            ck = clave(pid, k)
            if ck in acum["picks"]:
                continue
            r = liquidar(k, h)
            if r is None:
                continue
            acum["picks"][ck] = {"id": pid, "jornada": m.get("jornada"), "fecha": m["fecha"], "local": m["local"], "visitante": m["visitante"],
                                 **{c: k.get(c) for c in ("tipo", "jugador", "equipo", "stat", "linea", "lado", "cuota", "casa",
                                                          "p", "p_modelo", "p_casa", "ev", "error_cuota", "suplente_oro")},
                                 **r}
        if pid not in acum["partidos"]:
            gl, gv = h["equipos"][h["local"]].get("goles"), h["equipos"][h["visitante"]].get("goles")
            if gl is None or gv is None:
                continue
            i = 0 if gl > gv else 1 if gl == gv else 2
            cons = (d.get("consenso") or {}).get("1x2") or {}
            acum["partidos"][pid] = {"id": pid, "jornada": m.get("jornada"), "fecha": m["fecha"], "local": m["local"], "visitante": m["visitante"],
                                     "marcador": f"{gl}-{gv}", "resultado": i, "modelo": d["partido"]["1x2"],
                                     "mercado": cons.get("consenso"), "pinnacle": cons.get("pinnacle"),
                                     "over25_modelo": d["partido"]["total_goles"]["over"] and next(
                                         (p for l, p in d["partido"]["total_goles"]["over"] if l == 2.5), None),
                                     "goles": gl + gv}

    for pid, x in acum["partidos"].items():   # partidos acumulados antes de guardar id/jornada
        x.setdefault("id", pid)
    for x in list(acum["picks"].values()) + list(acum["partidos"].values()):
        if x.get("jornada") is None:
            x["jornada"] = jmap.get(x["id"]) or (hist.get(x["id"]) or {}).get("jornada")

    os.makedirs(os.path.dirname(f_acum), exist_ok=True)
    with open(f_acum, "w", encoding="utf-8") as fh:
        json.dump(acum, fh, ensure_ascii=False, indent=1)

    sonador = _sonador(liga, dd, hist)

    picks = sorted(acum["picks"].values(), key=lambda x: (x["fecha"], x["id"]), reverse=True)
    por = lambda campo: {k: _resumen(v) for k, v in sorted(_grupo(picks, campo).items())}
    partidos = sorted(acum["partidos"].values(), key=lambda x: x["fecha"])
    cal = {"n": len(partidos)}
    if partidos:
        cal["acierto_favorito_modelo"] = round(sum(max(range(3), key=lambda j: p["modelo"][j]) == p["resultado"] for p in partidos) / len(partidos), 4)
        cal["logloss_modelo"] = round(sum(_logloss(p["modelo"], p["resultado"]) for p in partidos) / len(partidos), 4)
        conm = [p for p in partidos if p.get("mercado")]
        if conm:
            cal["n_mercado"] = len(conm)
            cal["logloss_modelo_mismos"] = round(sum(_logloss(p["modelo"], p["resultado"]) for p in conm) / len(conm), 4)
            cal["logloss_mercado"] = round(sum(_logloss(p["mercado"], p["resultado"]) for p in conm) / len(conm), 4)
            cal["acierto_favorito_mercado"] = round(sum(max(range(3), key=lambda j: p["mercado"][j]) == p["resultado"] for p in conm) / len(conm), 4)
    out = {"actualizado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "resumen": _resumen(picks),
           "errores_cuota": _resumen([x for x in picks if x.get("error_cuota")]),
           "por_stat": por("stat"), "por_casa": por("casa"), "por_fecha": por("fecha"),
           "calibracion_1x2": cal, **_jornadas(picks, list(reversed(partidos))), "sonador": sonador}
    with open(os.path.join(dd, "recuento.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    r = out["resumen"]
    print(f"Recuento {liga}: {r['n']} picks liquidados, {r['ganados']} ganados, {r['unidades']:+} u (ROI {r['roi']}); "
          f"{cal['n']} partidos en la calibración del 1X2")


def _liquidar_varias(patas, hist):
    """Liquida unas patas y su combinada: (patas con resultado, estado, cuota final, unidades). Una pata "no jugó" se
    anula (cuota 1); la combinada se gana si todas las demás se ganan."""
    out = []
    for k in patas:
        h = hist.get(k["id"])
        r = liquidar(k, h) if h else None
        out.append({**k, **(r or {"estado": "pendiente", "real": None})})
    est = [k["estado"] for k in out]
    cuota = math.prod(k["cuota"] for k in out if k["estado"] != "nulo")
    estado = "perdida" if "perdido" in est else "pendiente" if "pendiente" in est else "nula" if est and set(est) == {"nulo"} else "ganada"
    return out, estado, round(cuota, 2), round(cuota - 1, 2) if estado == "ganada" else -1.0 if estado == "perdida" else None


def _sonador(liga, dd, hist):
    """Liquida las soñadoras congeladas (index.json["sonador"]) y las guarda en futbol/<liga>/recuento/sonador.json,
    porque index.json las pierde cuando cambia la jornada. Desde el 23-dic son "por partido" (estilo "proyeccion"):
    `patas` es la combinada del día y `resto` los demás picks; cada pick cuenta además suelto, a 1 unidad."""
    f = os.path.join(RAIZ, "futbol", liga, "recuento", "sonador.json")
    acum = _cargar(f, {})
    idx = _cargar(os.path.join(dd, "index.json"), {})
    for fecha, s in (idx.get("sonador") or {}).items():
        viejo = acum.get(fecha) or {}
        if not s.get("congelado") or (viejo.get("estado") and not _falta(viejo)):
            continue
        patas, estado, cuota, u = _liquidar_varias(s["patas"], hist)
        x = {**{c: s.get(c) for c in ("cuota", "p", "ev", "n", "armado")}, "fecha": fecha, "patas": patas,
             "estado": estado, "cuota_final": cuota, "ganadas": sum(k["estado"] == "ganado" for k in patas), "u": u}
        if s.get("estilo"):
            resto = _liquidar_varias(s.get("resto") or [], hist)[0]
            todas = _liquidar_varias(s["patas"] + (s.get("resto") or []), hist)
            if not patas:   # un solo partido con picks: ese día no hay combinada
                x.update(estado="sin combinada", u=None)
            x.update(estilo=s["estilo"], resto=resto, todas={**s["todas"], "estado": todas[1], "cuota_final": todas[2], "u": todas[3]})
        acum[fecha] = x
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "w", encoding="utf-8") as fh:
        json.dump(acum, fh, ensure_ascii=False, indent=1)
    return sorted(acum.values(), key=lambda x: x["fecha"], reverse=True)


def _falta(x):
    """¿Queda algún pick por liquidar? Las de antes del 23-dic se cierran con la primera pata perdida."""
    if not x.get("estilo"):
        return x["estado"] == "pendiente"
    return any(k["estado"] == "pendiente" for k in x["patas"] + x["resto"])


def _jkey(x):
    """Jornada de un pick o partido, separada por temporada (ago-jul) para que la 1 de este año no se junte con
    la del anterior. Sin jornada (eliminatorias) se agrupa por día."""
    y, mes = int(x["fecha"][:4]), int(x["fecha"][5:7])
    t = y if mes >= 7 else y - 1
    return (t, x.get("jornada") if x.get("jornada") is not None else x["fecha"])


def _jornadas(picks, partidos):
    """Detalle por jornada de las últimas JORNADAS_WEB (de la más reciente a la más vieja) y las listas de picks y
    partidos recortadas a esas jornadas."""
    g = defaultdict(lambda: {"picks": [], "partidos": []})
    for x in picks:
        g[_jkey(x)]["picks"].append(x)
    for x in partidos:
        g[_jkey(x)]["partidos"].append(x)
    orden = sorted(g, key=lambda k: max(x["fecha"] for x in g[k]["picks"] + g[k]["partidos"]), reverse=True)[:JORNADAS_WEB]
    js = []
    for k in orden:
        xs, ps = g[k]["picks"], g[k]["partidos"]
        fechas = sorted(x["fecha"] for x in xs + ps)
        fav = [p for p in ps if max(range(3), key=lambda j: p["modelo"][j]) == p["resultado"]]
        conm = [p for p in ps if p.get("mercado")]
        js.append({"jornada": k[1], "temporada": k[0], "desde": fechas[0], "hasta": fechas[-1], "resumen": _resumen(xs),
                   "errores_cuota": _resumen([x for x in xs if x.get("error_cuota")]),
                   "por_stat": {s: _resumen(v) for s, v in sorted(_grupo(xs, "stat").items())},
                   "partidos_1x2": {"n": len(ps), "favorito_modelo": len(fav),
                                    "n_mercado": len(conm), "favorito_mercado": sum(
                                        max(range(3), key=lambda j: p["mercado"][j]) == p["resultado"] for p in conm)}})
    dentro = set(orden)
    return {"jornadas": js, "partidos": [x for x in partidos if _jkey(x) in dentro],
            "picks": [x for x in picks if _jkey(x) in dentro]}


def _grupo(xs, campo):
    g = defaultdict(list)
    for x in xs:
        g[x.get(campo) or "–"].append(x)
    return g


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "champions")
