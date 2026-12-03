"""Tabla de posiciones de la liga para la web (docs/<web>/data/tabla.json): contexto de cada partido.

    python -m futbol.tabla premier          # FotMob; si falla, ESPN; si también falla, se calcula con el histórico
    python -m futbol.tabla premier --sin-fotmob

Fuente principal: la tabla oficial de FotMob (/api/data/leagues, la misma respuesta que usa `fotmob proximos`), que
trae los desempates oficiales y las zonas (Champions, Europa, descenso...). Si FotMob no responde, se arma con los
partidos de liga de la temporada en futbol/<liga>/historico/ (orden: puntos, diferencia de gol, goles a favor) y las
zonas por defecto de abajo. En la Champions el histórico solo guarda los últimos partidos de cada equipo, así que ahí
no hay respaldo: sin FotMob se deja la tabla anterior.

Solo se reescribe el archivo si cambia algo más que la hora (para no forzar commits en cada corrida).
"""
import argparse
import glob
import json
import os
import sys
from datetime import datetime, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

# competicion: la del histórico que cuenta para la tabla (None = sin respaldo con el histórico)
# zonas: por defecto, si FotMob no las da. tipo → color y texto en la web.
LIGAS = {
    "premier": {"web": "premier", "temporada": "2026-27", "jornadas": 38, "competicion": "liga",
                "zonas": [("ucl", "Champions League", 1, 4), ("uel", "Europa League", 5, 5),
                          ("uecl", "Conference League", 6, 6), ("descenso", "Descenso", 18, 20)]},
    "serie_a": {"web": "serie-a", "temporada": "2026-27", "jornadas": 38, "competicion": "liga",
                "zonas": [("ucl", "Champions League", 1, 4), ("uel", "Europa League", 5, 5),
                          ("uecl", "Conference League", 6, 6), ("descenso", "Descenso", 18, 20)]},
    "champions": {"web": "champions", "temporada": "2026-27", "jornadas": 8, "competicion": None,
                  "zonas": [("octavos", "Octavos de final", 1, 8), ("playoff", "Play-off de octavos", 9, 24),
                            ("fuera", "Eliminado", 25, 36)]},
}


def _tipo_zona(titulo):
    """Título de la leyenda de FotMob → tipo nuestro (inglés o español)."""
    t = (titulo or "").lower()
    if "releg" in t or "descenso" in t or "retroc" in t:
        return "descenso"
    if "conference" in t:
        return "uecl"
    if "europa" in t:
        return "uel"
    if "1/8" in t or "round of 16" in t or "octavos" in t:
        return "octavos"
    if "playoff" in t or "play-off" in t or "knockout" in t or "1/16" in t:
        return "playoff"
    if "champions" in t:
        return "ucl"
    if "eliminat" in t:
        return "fuera"
    return "otra"


NOMBRE_ZONA = {"ucl": "Champions League", "uel": "Europa League", "uecl": "Conference League", "descenso": "Descenso",
               "octavos": "Octavos de final", "playoff": "Play-off de octavos", "fuera": "Eliminado"}


def _codigos_fm(web):
    """{id de FotMob: código} desde docs/<web>/data/equipos.json."""
    f = os.path.join(RAIZ, "docs", web, "data", "equipos.json")
    try:
        with open(f, encoding="utf-8") as fh:
            return {str(v.get("fm")): k for k, v in json.load(fh).items() if v.get("fm")}
    except (OSError, ValueError):
        return {}


def desde_fotmob(cfg):
    from futbol.datos import fotmob
    lg = fotmob.liga()
    bloques = lg.get("table") or []
    if isinstance(bloques, dict):
        bloques = [bloques]
    data = (bloques[0] or {}).get("data") or {} if bloques else {}
    tabla = data.get("table") or {}
    if not tabla and data.get("tables"):   # formato de grupos: solo sirve si hay uno
        ts = data["tables"]
        tabla = ts[0].get("table") or {} if len(ts) == 1 else {}
    filas_fm = tabla.get("all") or []
    if not filas_fm:
        raise ValueError("FotMob no trajo tabla")
    ids = _codigos_fm(cfg["web"])
    filas = []
    for r in filas_fm:
        gf, gc = (int(x) for x in str(r.get("scoresStr") or "0-0").replace("–", "-").split("-")[:2])
        filas.append({"pos": int(r["idx"]), "eq": ids.get(str(r.get("id"))) or fotmob.codigo(r["name"]),
                      "nombre": r.get("name"), "fm": r.get("id"), "pj": int(r.get("played") or 0),
                      "g": int(r.get("wins") or 0), "e": int(r.get("draws") or 0), "p": int(r.get("losses") or 0),
                      "gf": gf, "gc": gc, "dg": gf - gc, "pts": int(r.get("pts") or 0)})
    zonas = []
    for z in data.get("legend") or []:
        idx = sorted(int(i) for i in z.get("indices") or [])
        if not idx:
            continue
        tipo = _tipo_zona(z.get("title"))
        zonas.append({"tipo": tipo, "nombre": NOMBRE_ZONA.get(tipo) or z.get("title"), "desde": idx[0], "hasta": idx[-1]})
    return sorted(filas, key=lambda x: x["pos"]), zonas


def desde_espn(liga, cfg):
    """Tabla oficial de ESPN (sin clave; FotMob da 401 a los scripts desde el 2-dic-2026), con las zonas de sus notas."""
    from futbol.datos import espn
    slug = espn.LIGAS[liga][0]
    d = espn._get(f"https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings")
    grupos = d.get("children") or []
    if len(grupos) != 1:
        raise ValueError(f"ESPN trajo {len(grupos)} tablas")
    entradas = ((grupos[0].get("standings") or {}).get("entries")) or []
    if not entradas:
        raise ValueError("ESPN no trajo tabla")
    fm = {}
    try:
        with open(os.path.join(RAIZ, "docs", cfg["web"], "data", "equipos.json"), encoding="utf-8") as fh:
            fm = {k: v.get("fm") for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        pass
    filas, notas = [], {}
    for e in entradas:
        st = {x["name"]: x.get("value") for x in e.get("stats") or []}
        c = espn.codigo(e["team"]["displayName"])
        gf, gc = int(st.get("pointsFor") or 0), int(st.get("pointsAgainst") or 0)
        pos = int(st.get("rank") or len(filas) + 1)
        filas.append({"pos": pos, "eq": c, "nombre": e["team"]["displayName"], "fm": fm.get(c),
                      "pj": int(st.get("gamesPlayed") or 0), "g": int(st.get("wins") or 0),
                      "e": int(st.get("ties") or 0), "p": int(st.get("losses") or 0),
                      "gf": gf, "gc": gc, "dg": gf - gc, "pts": int(st.get("points") or 0)})
        if (e.get("note") or {}).get("description"):
            notas[pos] = e["note"]["description"]
    filas.sort(key=lambda x: x["pos"])
    zonas = []
    for pos in sorted(notas):           # posiciones seguidas con la misma nota = una zona
        tipo = _tipo_zona(notas[pos])
        if zonas and zonas[-1]["tipo"] == tipo and zonas[-1]["hasta"] == pos - 1:
            zonas[-1]["hasta"] = pos
        else:
            zonas.append({"tipo": tipo, "nombre": NOMBRE_ZONA.get(tipo) or notas[pos], "desde": pos, "hasta": pos})
    return filas, zonas


def desde_historico(liga, cfg):
    if not cfg["competicion"]:
        raise ValueError("sin respaldo con el histórico para esta liga")
    t = {}
    for f in glob.glob(os.path.join(RAIZ, "futbol", liga, "historico", "*.json")):
        with open(f, encoding="utf-8") as fh:
            ps = json.load(fh)
        for p in ps:
            if p.get("temporada") != cfg["temporada"] or p.get("competicion", "liga") != cfg["competicion"]:
                continue
            L, V = p["local"], p["visitante"]
            gl, gv = p["equipos"][L].get("goles"), p["equipos"][V].get("goles")
            if gl is None or gv is None:
                continue
            for c, a, b in ((L, gl, gv), (V, gv, gl)):
                r = t.setdefault(c, {"eq": c, "pj": 0, "g": 0, "e": 0, "p": 0, "gf": 0, "gc": 0})
                r["pj"] += 1
                r["gf"] += a
                r["gc"] += b
                r["g" if a > b else "e" if a == b else "p"] += 1
    if not t:
        raise ValueError("histórico vacío")
    for r in t.values():
        r["dg"], r["pts"] = r["gf"] - r["gc"], 3 * r["g"] + r["e"]
    filas = sorted(t.values(), key=lambda r: (-r["pts"], -r["dg"], -r["gf"], r["eq"]))
    for i, r in enumerate(filas, 1):
        r["pos"] = i
    return filas, []


def forma(liga, cfg, codigos):
    """Últimos 5 resultados de liga de cada equipo (más reciente al final): 'G', 'E', 'P'."""
    comp = cfg["competicion"] or "Champions League"
    ps = []
    for f in glob.glob(os.path.join(RAIZ, "futbol", liga, "historico", "*.json")):
        with open(f, encoding="utf-8") as fh:
            ps += [p for p in json.load(fh) if p.get("temporada") == cfg["temporada"]
                   and p.get("competicion", "liga") == comp]
    vistos, out = set(), {c: [] for c in codigos}
    for p in sorted(ps, key=lambda x: x["fecha"]):
        if p["id"] in vistos:
            continue
        vistos.add(p["id"])
        L, V = p["local"], p["visitante"]
        gl, gv = p["equipos"][L].get("goles"), p["equipos"][V].get("goles")
        if gl is None or gv is None:
            continue
        for c, a, b in ((L, gl, gv), (V, gv, gl)):
            if c in out:
                out[c].append("G" if a > b else "E" if a == b else "P")
    return {c: "".join(v[-5:]) for c, v in out.items() if v}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("liga", choices=list(LIGAS))
    ap.add_argument("--sin-fotmob", action="store_true")
    a = ap.parse_args()
    cfg = LIGAS[a.liga]
    fuente = None
    if not a.sin_fotmob:
        try:
            filas, zonas = desde_fotmob(cfg)
            fuente = "FotMob"
        except Exception as e:  # noqa: BLE001 — FotMob cambia sin aviso: se cae al respaldo
            print(f"Tabla de FotMob no disponible: {e}")
    if not fuente:
        try:
            filas, zonas = desde_espn(a.liga, cfg)
            fuente = "ESPN"
        except Exception as e:  # noqa: BLE001
            print(f"Tabla de ESPN no disponible: {e}")
    if not fuente:
        try:
            filas, zonas = desde_historico(a.liga, cfg)
            fuente = "resultados"
        except ValueError as e:
            print(f"Sin tabla: {e}. Se deja la anterior.")
            return
    n = len(filas)
    if not zonas:
        zonas = [{"tipo": t, "nombre": nom, "desde": d, "hasta": min(h, n)} for t, nom, d, h in cfg["zonas"] if d <= n]
    fm = forma(a.liga, cfg, [r["eq"] for r in filas])
    for r in filas:
        if fm.get(r["eq"]):
            r["forma"] = fm[r["eq"]]
    out = {"liga": a.liga, "temporada": cfg["temporada"], "jornadas": cfg["jornadas"], "fuente": fuente,
           "filas": filas, "zonas": zonas}
    f = os.path.join(RAIZ, "docs", cfg["web"], "data", "tabla.json")
    try:
        with open(f, encoding="utf-8") as fh:
            viejo = json.load(fh)
        viejo.pop("actualizado", None)
        if viejo == out:
            print("Tabla sin cambios")
            return
    except (OSError, ValueError):
        pass
    out["actualizado"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    with open(f, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"tabla.json ({fuente}): {n} equipos · líder {filas[0]['eq']} {filas[0]['pts']} pts")


if __name__ == "__main__":
    main()
