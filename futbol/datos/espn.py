"""Resultados de partidos jugados desde la API pública de ESPN (respaldo de FotMob para el histórico y el recuento).

Desde el 2-dic-2026 FotMob responde 401 a /api/data/* (exige un encabezado firmado), así que `fotmob historico` ya no
trae los partidos nuevos y el recuento de picks se quedaba sin resultados. ESPN da, sin claves, el marcador, las
estadísticas de equipo (córners, tarjetas, faltas, remates, posesión, pases) y las de cada jugador (remates, a puerta,
faltas cometidas y recibidas, tarjetas, atajadas), que es lo que liquida los picks. No trae xG, mapa de remates ni
árbitro: esos campos se omiten (FORMATO.md: nunca se inventan).

    python -m futbol.datos.espn premier              # partidos terminados de los últimos 4 días que falten
    python -m futbol.datos.espn serie_a --dias 10

Escribe futbol/<liga>/historico/espn_<temporada>.json solo con los partidos que no están en otro archivo del
histórico (si FotMob vuelve a responder, su versión manda y la de ESPN se borra). Los jugadores se emparejan por
nombre con los ids de FotMob del histórico, para que sus últimos partidos y los picks de jugador sigan cuadrando.
"""
import argparse
import glob
import json
import os
import sys
import time
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, RAIZ)

from futbol.datos.fotmob import codigo, dibujo_espn  # noqa: E402
from futbol.modelo.contexto import nombre_derbi  # noqa: E402

# liga → (slug de ESPN, carpeta de la web, "competicion" en el histórico)
LIGAS = {"premier": ("eng.1", "premier", "liga"), "serie_a": ("ita.1", "serie-a", "liga"),
         "champions": ("uefa.champions", "champions", "Champions League")}
BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
PAUSA = 1.0
TERMINADO = {"STATUS_FULL_TIME", "STATUS_FINAL", "STATUS_FINAL_AET", "STATUS_FINAL_PEN", "STATUS_END_OF_EXTRATIME"}

STAT_EQ = {"wonCorners": "corners", "offsides": "offsides", "yellowCards": "amarillas", "redCards": "rojas",
           "foulsCommitted": "faltas", "totalShots": "remates", "shotsOnTarget": "remates_puerta",
           "totalPasses": "pases", "possessionPct": "posesion"}
STAT_JUG = {"totalShots": "remates", "shotsOnTarget": "remates_puerta", "foulsCommitted": "faltas_cometidas",
            "foulsSuffered": "faltas_recibidas", "yellowCards": "amarillas", "redCards": "rojas", "saves": "atajadas",
            "totalGoals": "goles"}
# posición de ESPN (sin el sufijo -L/-R) → la nuestra; el lado sale del sufijo
POS = {"G": "POR", "GK": "POR", "CD": "DFC", "D": "DFC", "LB": "LI", "LWB": "LI", "RB": "LD", "RWB": "LD",
       "DM": "MCD", "CM": "MC", "M": "MC", "AM": "MCO", "LM": "MI", "RM": "MD", "LW": "EI", "LF": "EI",
       "RW": "ED", "RF": "ED", "F": "DC", "CF": "DC", "ST": "DC", "S": "DC"}


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join("".join(c if c.isalnum() else " " for c in s).split())


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else round(f, 1)


def _min(ev):
    txt = ((ev.get("clock") or {}).get("displayValue") or "").split("'")[0]
    try:
        return min(90, int(txt))
    except ValueError:
        return min(90, int(((ev.get("clock") or {}).get("value") or 0) // 60))


def _temporada(fecha):
    a = fecha.year if fecha.month >= 7 else fecha.year - 1
    return f"{a}-{str(a + 1)[-2:]}"


# --------------------------------------------------------------------------------------- jugadores FotMob
class Plantillas:
    """Nombre → (id, nombre) de FotMob por equipo, sacado del histórico, para reusar los mismos ids y nombres."""

    def __init__(self, partidos):
        self.eq = {}
        for p in sorted(partidos, key=lambda x: x.get("fecha", "")):
            if p.get("fuente") == "espn":
                continue
            for t, js in (p.get("jugadores") or {}).items():
                d = self.eq.setdefault(t, {})
                for j in js:
                    if j.get("id") and j.get("nombre"):
                        d[_norm(j["nombre"])] = (j["id"], j["nombre"], j.get("pos"), j.get("lado"))

    def buscar(self, t, nombre):
        d = self.eq.get(t) or {}
        n = _norm(nombre)
        if n in d:
            return d[n]
        tk = set(n.split())
        cand = [v for k, v in d.items() if set(k.split()) <= tk or tk <= set(k.split())]
        if len(cand) == 1:
            return cand[0]
        ap = n.split()[-1] if n else ""
        cand = [v for k, v in d.items() if k.split() and k.split()[-1] == ap]
        return cand[0] if len(cand) == 1 else None


# ---------------------------------------------------------------------------------------------- normalizar
def normalizar(s, ev, liga, plant, jornada=None, competicion="liga"):
    comp = ev["competitions"][0]
    eqs = {c["homeAway"]: c for c in comp["competitors"]}
    L, V = codigo(eqs["home"]["team"]["displayName"]), codigo(eqs["away"]["team"]["displayName"])
    por_nombre = {eqs["home"]["team"]["displayName"]: L, eqs["away"]["team"]["displayName"]: V}
    por_id = {str(eqs["home"]["team"]["id"]): L, str(eqs["away"]["team"]["id"]): V}
    utc = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
    fecha = utc.date().isoformat()
    equipos = {L: {}, V: {}}
    for t in (s.get("boxscore") or {}).get("teams") or []:
        c = por_id.get(str(t["team"]["id"]))
        if not c:
            continue
        for x in t.get("statistics") or []:
            if x["name"] in STAT_EQ and _num(x.get("displayValue")) is not None:
                equipos[c][STAT_EQ[x["name"]]] = _num(x["displayValue"])
    equipos[L]["goles"] = _num(eqs["home"].get("score")) or 0
    equipos[V]["goles"] = _num(eqs["away"].get("score")) or 0

    # jugadores
    ros = {}
    dib, formaciones = {}, {}
    for r in s.get("rosters") or []:
        c = por_id.get(str(r["team"]["id"]))
        if c:
            ros[c] = r.get("roster") or []
            # dibujo táctico: formación y sitio [profundidad, ancho] de cada titular (lo usa la web en Alineaciones)
            form, xy, pos_xi = dibujo_espn(r)
            if form:
                formaciones[c] = form
            dib[c] = (xy, pos_xi)
    ids = {}            # (equipo, nombre ESPN) → id nuestro
    info = {}
    for t, lst in ros.items():
        for p in lst:
            nom = (p.get("athlete") or {}).get("displayName") or ""
            fm = plant.buscar(t, nom)
            jid = fm[0] if fm else f"{t}-e{(p.get('athlete') or {}).get('id')}"
            ids[(t, _norm(nom))] = jid
            ab = ((p.get("position") or {}).get("abbreviation") or "").upper()
            base, _, suf = ab.partition("-")
            lado = {"L": "izq", "R": "der"}.get(suf) or ("izq" if base in ("LB", "LWB", "LM", "LW", "LF") else
                                                         "der" if base in ("RB", "RWB", "RM", "RW", "RF") else "centro")
            pos = POS.get(base)
            if not pos or not p.get("starter"):
                pos, lado = (fm[2] or pos or "MC", fm[3] or lado) if fm else (pos or "MC", lado)
            st = {x["name"]: x.get("value") for x in p.get("stats") or []}
            aid = str((p.get("athlete") or {}).get("id"))
            xy, pos_xi = dib.get(t, ({}, {}))
            info[jid] = {"t": t, "nombre": fm[1] if fm else nom, "pos": pos, "lado": lado,
                         **({"xy": xy[aid], "pos_xi": pos_xi.get(aid)} if p.get("starter") and aid in xy else {}),
                         "dorsal": _num(p.get("jersey")), "titular": bool(p.get("starter")),
                         "entro": bool(p.get("subbedIn")), "st": st}

    def jid_de(nom, t=None):
        n = _norm(nom)
        for c in ([t] if t else []) + [L, V]:
            if (c, n) in ids:
                return ids[(c, n)]
        return None

    eventos, cambios = [], {L: [], V: []}
    salida, entrada = {}, {}
    for k in s.get("keyEvents") or []:
        tipo = ((k.get("type") or {}).get("text") or "").lower()
        t = por_nombre.get((k.get("team") or {}).get("displayName"))
        if not t:
            continue
        m = _min(k)
        ps = [(a.get("athlete") or {}).get("displayName") or "" for a in k.get("participants") or []]
        if tipo.startswith("substitution") and len(ps) >= 2:
            entra, sale = jid_de(ps[0], t), jid_de(ps[1], t)   # participants[0] entra, [1] sale (verificado 3-dic)
            if entra and sale:
                entrada[entra], salida[sale] = m, m
                cambios[t].append({"min": m, "sale": sale, "entra": entra})
        elif "red card" in tipo or "second yellow" in tipo:
            j = jid_de(ps[0], t) if ps else None
            eventos.append({"min": m, "equipo": t, "tipo": "rojas", **({"jugador": j} if j else {})})
            if j:
                salida.setdefault(j, m)
        elif "yellow card" in tipo:
            j = jid_de(ps[0], t) if ps else None
            eventos.append({"min": m, "equipo": t, "tipo": "amarillas", **({"jugador": j} if j else {})})
        elif any(x in tipo for x in ("disallow", "missed", "saved", "kick")):
            continue
        elif "goal" in tipo or ("penalty" in tipo and "scored" in tipo):
            j = jid_de(ps[0]) if ps else None
            eventos.append({"min": m, "equipo": t, "tipo": "goles", **({"jugador": j} if j else {})})
    eventos.sort(key=lambda e: e["min"])

    jugadores = {L: [], V: []}
    for jid, inf in info.items():
        st = inf["st"]
        jugo = inf["titular"] or inf["entro"] or (st.get("appearances") or 0) > 0
        if inf["titular"]:
            e0, e1 = 0, salida.get(jid, 90)
        else:
            e0 = entrada.get(jid, 0) if jugo else 0
            e1 = salida.get(jid, 90) if jugo else 0
        j = {"id": jid, "nombre": inf["nombre"], "pos": inf["pos"], "lado": inf["lado"], "dorsal": inf["dorsal"],
             "titular": inf["titular"], "min_entra": e0, "min_sale": e1, "jugo": jugo,
             **{k: inf[k] for k in ("xy", "pos_xi") if inf.get(k)}}
        for k, campo in STAT_JUG.items():
            if campo == "atajadas" and (inf["pos"] != "POR" or k not in st):
                continue
            j[campo] = int(st.get(k) or 0)
        jugadores[inf["t"]].append(j)

    return {"id": f"{fecha}-{L}-{V}", "fuente": "espn", "fuente_id": str(ev["id"]), "liga": liga,
            "temporada": _temporada(utc), "jornada": jornada, "fecha": fecha, "competicion": competicion,
            "local": L, "visitante": V, "arbitro": None, "derbi": bool(nombre_derbi(L, V)),
            "equipos": equipos, "eventos": eventos, "jugadores": jugadores, "cambios": cambios,
            **({"formaciones": formaciones} if formaciones else {})}


# ---------------------------------------------------------------------------------------------- comandos
def _cargar(f, defecto):
    try:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return defecto


def _jornadas(web):
    """id del partido → jornada, de las páginas de partido publicadas (docs/<web>/data/20*.json)."""
    out = {}
    for f in glob.glob(os.path.join(RAIZ, "docs", web, "data", "20*.json")):
        d = _cargar(f, None) or {}
        m = d.get("match") or {}
        if d.get("id") and m.get("jornada") is not None:
            out[d["id"]] = m["jornada"]
    return out


def _resultados(web, ps):
    """Suma los partidos de ESPN a docs/<web>/data/resultados.json (con él la web liquida "Mis picks"); la jornada lo
    rehace entero desde el histórico, pero el recuento no simula y sin esto los partidos nuevos no aparecerían."""
    f = os.path.join(RAIZ, "docs", web, "data", "resultados.json")
    r = _cargar(f, None)
    if not isinstance(r, dict) or not ps:
        return
    try:
        from futbol.build_site_futbol import STATS_RESULTADO, jugadores_resultado
    except Exception:  # noqa: BLE001
        STATS_RESULTADO = ("goles", "corners", "amarillas", "rojas", "remates", "remates_puerta", "faltas", "offsides")
        jugadores_resultado = lambda p: {}  # noqa: E731
    jug = r.setdefault("partidos", {})
    antes = len(jug)
    for p in ps:
        if p["id"] not in jug:
            jug[p["id"]] = {"local": p["local"], "visitante": p["visitante"],
                            "equipos": {t: {k: v for k, v in e.items() if k in STATS_RESULTADO} for t, e in p["equipos"].items()}}
            if jugadores_resultado(p):
                jug[p["id"]]["jugadores"] = jugadores_resultado(p)
    if len(jug) > antes:
        r["actualizado"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(r, fh, ensure_ascii=False, separators=(",", ":"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("liga", choices=sorted(LIGAS))
    ap.add_argument("--dias", type=int, default=4, help="días hacia atrás a revisar (incluye hoy)")
    ap.add_argument("--hasta", help="último día a revisar (AAAA-MM-DD, UTC); por defecto hoy")
    ap.add_argument("--comparar", action="store_true", help="no escribe: compara con los partidos que ya trae FotMob")
    a = ap.parse_args()
    slug, web, competicion = LIGAS[a.liga]
    dir_h = os.path.join(RAIZ, "futbol", a.liga, "historico")
    os.makedirs(dir_h, exist_ok=True)

    otros, propios = [], {}
    for f in glob.glob(os.path.join(dir_h, "*.json")):
        d = _cargar(f, [])
        d = d if isinstance(d, list) else [d]
        if os.path.basename(f).startswith("espn_"):
            for p in d:
                propios[p["id"]] = p
        elif not os.path.basename(f).startswith("ejemplo_"):
            otros.extend(d)
    ya = {p["id"] for p in otros}
    por_id = {p["id"]: p for p in otros}
    plant = Plantillas(otros)
    jornadas = _jornadas(web)

    hoy = datetime.fromisoformat(a.hasta + "T12:00:00+00:00") if a.hasta else datetime.now(timezone.utc)
    dif = []
    nuevos = 0
    for i in range(a.dias - 1, -1, -1):
        dia = (hoy - timedelta(days=i)).strftime("%Y%m%d")
        try:
            evs = _get(f"{BASE}/{slug}/scoreboard?dates={dia}").get("events") or []
        except Exception as e:  # noqa: BLE001
            print(f"::warning::ESPN {slug} {dia}: {e}")
            continue
        time.sleep(PAUSA)
        for ev in evs:
            stt = ((ev.get("status") or {}).get("type") or {})
            if not stt.get("completed") or stt.get("name") not in TERMINADO:
                continue
            comp = ev["competitions"][0]
            eqs = {c["homeAway"]: c for c in comp["competitors"]}
            fecha = ev["date"][:10]
            pid = f'{fecha}-{codigo(eqs["home"]["team"]["displayName"])}-{codigo(eqs["away"]["team"]["displayName"])}'
            if a.comparar:
                if pid not in por_id:
                    print(f"{pid}: no está en FotMob")
                    continue
                h = normalizar(_get(f"{BASE}/{slug}/summary?event={ev['id']}"), ev, a.liga, plant)
                time.sleep(PAUSA)
                fm = por_id[pid]
                for t in (h["local"], h["visitante"]):
                    for k in ("goles", "corners", "amarillas", "rojas", "faltas", "remates", "remates_puerta", "offsides"):
                        x, y = fm["equipos"][t].get(k), h["equipos"][t].get(k)
                        dif.append((k, x, y))
                        if x != y:
                            print(f"{pid} {t} {k}: FotMob {x} · ESPN {y}")
                jf = {_norm(j["nombre"]): j for js in fm["jugadores"].values() for j in js}
                for js in h["jugadores"].values():
                    for j in js:
                        o = jf.get(_norm(j["nombre"]))
                        if not o:
                            if j["jugo"]:
                                print(f"{pid} jugador sin pareja: {j['nombre']}")
                            continue
                        for k in ("remates", "remates_puerta", "faltas_cometidas", "atajadas"):
                            if k in o and k in j:
                                dif.append(("j_" + k, o[k], j[k]))
                        if o["id"] != j["id"]:
                            print(f"{pid} id distinto {j['nombre']}: {o['id']} {j['id']}")
                continue
            if pid in ya or pid in propios:
                continue
            try:
                s = _get(f"{BASE}/{slug}/summary?event={ev['id']}")
                time.sleep(PAUSA)
                h = normalizar(s, ev, a.liga, plant, jornadas.get(pid), competicion)
            except Exception as e:  # noqa: BLE001
                print(f"::warning::ESPN {pid} ({ev['id']}): {e}")
                continue
            propios[h["id"]] = h
            nuevos += 1
            eq = h["equipos"]
            sin_fm = sum(1 for js in h["jugadores"].values() for j in js if "-e" in j["id"])
            print(f"{h['id']}: {eq[h['local']]['goles']}-{eq[h['visitante']]['goles']} · jornada {h['jornada']} · "
                  f"{sum(len(js) for js in h['jugadores'].values())} jugadores ({sin_fm} sin id de FotMob)")

    if a.comparar:
        from collections import defaultdict
        c = defaultdict(lambda: [0, 0, 0.0])
        for k, x, y in dif:
            if x is None or y is None:
                continue
            c[k][0] += 1
            c[k][1] += x == y
            c[k][2] += abs(x - y)
        for k, (n, ig, d) in sorted(c.items()):
            print(f"{k}: {ig}/{n} iguales, diferencia media {d / n:.2f}")
        return
    # lo que ya trae otra fuente (FotMob) sale del archivo de ESPN
    por_temp = {}
    for p in propios.values():
        if p["id"] not in ya:
            por_temp.setdefault(p["temporada"], []).append(p)
    for f in glob.glob(os.path.join(dir_h, "espn_*.json")):
        if os.path.basename(f)[5:-5] not in por_temp:
            os.remove(f)
    for temp, ps in por_temp.items():
        ps.sort(key=lambda p: (p["fecha"], p["id"]))
        with open(os.path.join(dir_h, f"espn_{temp}.json"), "w", encoding="utf-8") as fh:
            json.dump(ps, fh, ensure_ascii=False, separators=(",", ":"))
    _resultados(web, [p for ps in por_temp.values() for p in ps])
    print(f"ESPN {a.liga}: {nuevos} partidos nuevos; {sum(len(v) for v in por_temp.values())} en historico/espn_*.json")


if __name__ == "__main__":
    main()
