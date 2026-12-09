"""Próxima jornada desde la API pública de ESPN (respaldo de `fotmob proximos`, que da 401 desde el 2-dic-2026).

Escribe futbol/<liga>/partidos/<id>.json con el mismo formato que `fotmob proximos` (FORMATO.md §7.4): fecha, horas,
estadio, jornada y, cuando ESPN publica los titulares (~1 h antes), la alineación oficial con su formación. Así la
jornada sigue simulando los partidos nuevos y el aviso "Alineaciones confirmadas" sigue saliendo.

    python -m futbol.datos.espn_proximos premier
    python -m futbol.datos.espn_proximos serie_a --jornada 15
    python -m futbol.datos.espn_proximos champions --una-vez <idEvento>   # solo dice si ya hay alineación oficial

Lo que ESPN no trae (comprobado el 3-dic-2026): bajas (su endpoint de lesiones sale vacío en fútbol), árbitro antes
del partido y clima. No se inventan: si el archivo del partido ya existía (bajado de FotMob antes del bloqueo), se
conservan su árbitro y su clima; si no, quedan vacíos. Bajas: la Premier las toma de FPL (fpl_bajas.py); en las ligas
sin otra fuente, los partidos que ya se habían bajado de FotMob conservan sus bajas y los nuevos quedan sin bajas.

ESPN no da el número de jornada: se cuenta por equipo. Cada partido nuevo es la jornada siguiente a la última conocida
de sus dos equipos (histórico + partidos/ + páginas publicadas), la mayor de las dos. Un partido aplazado que se juega
semanas después quedaría con un número más alto que el real (no pasa casi nunca y solo cambia la agrupación).

Los ids de jugador son los de FotMob (emparejados por nombre con el histórico, como en espn.py), para que el modelo
los reconozca; los que no aparecen quedan como <EQ>-e<id ESPN>.
"""
import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, RAIZ)

from futbol.datos import espn  # noqa: E402
from futbol.datos import fotmob  # noqa: E402

codigo = espn.codigo
EMPEZADO = {"in", "post"}
NO_SE_JUEGA = {"STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED", "STATUS_FORFEIT"}


def _hora_local(utc):
    f = getattr(fotmob, "hora_uk", None) or getattr(fotmob, "hora_italia", None)
    return f(utc) if f else utc


def _utc(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _iso(utc):
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------------------------------------- jornadas
def jornadas_conocidas(liga, web):
    """[(fecha, local, visitante, jornada)] de todo lo que ya tiene número de jornada."""
    out = {}
    comp = espn.LIGAS[liga][2]      # en el histórico de la Champions también hay partidos de las ligas locales
    for f in glob.glob(os.path.join(RAIZ, "futbol", liga, "historico", "*.json")):
        if os.path.basename(f).startswith("ejemplo_"):
            continue
        d = espn._cargar(f, [])
        for p in d if isinstance(d, list) else [d]:
            if isinstance(p, dict) and p.get("jornada") is not None and p.get("competicion", comp) == comp:
                out[p["id"]] = (p["fecha"], p["local"], p["visitante"], int(p["jornada"]))
    for f in glob.glob(os.path.join(RAIZ, "futbol", liga, "partidos", "*.json")):
        m = (espn._cargar(f, {}) or {}).get("match") or {}
        if m.get("jornada") is not None:
            pid = os.path.basename(f)[:-5]
            out[pid] = (m["fecha"], m["local"], m["visitante"], int(m["jornada"]))
    for pid, j in espn._jornadas(web).items():
        partes = pid.split("-")
        if len(partes) >= 5 and pid not in out:
            out[pid] = ("-".join(partes[:3]), partes[3], partes[4], int(j))
    return out


def asignar_jornadas(eventos, conocidas):
    """eventos: [(id, fecha, L, V)] ordenados por hora → {id: jornada}."""
    conocidas = dict(conocidas)
    res = {}
    for pid, fecha, L, V in eventos:
        if pid in conocidas:
            res[pid] = conocidas[pid][3]
            continue
        y = int(fecha[:4]) if fecha[5:7] >= "07" else int(fecha[:4]) - 1
        ini = f"{y}-07-01"          # solo la temporada del partido
        ult = {t: max([j for (f, a, b, j) in conocidas.values() if ini <= f < fecha and t in (a, b)] or [0])
               for t in (L, V)}
        res[pid] = max(ult.values()) + 1
        conocidas[pid] = (fecha, L, V, res[pid])
    return res


# ----------------------------------------------------------------------------------------------- alineación
def _dibujo(r):
    """(formación, {athleteId: [profundidad, ancho]}, {athleteId: puesto}) del XI de un equipo de rosters[]."""
    f = getattr(fotmob, "dibujo_espn", None)
    if f:
        try:
            return f(r)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::dibujo_espn: {e}")
    pos = {}
    for p in r.get("roster") or []:
        if p.get("starter"):
            base = ((p.get("position") or {}).get("abbreviation") or "").upper().partition("-")[0]
            if base in espn.POS:
                pos[str((p.get("athlete") or {}).get("id"))] = espn.POS[base]
    return r.get("formation"), {}, pos


def alineacion(summary, L, V, plant):
    """Alineación oficial si ESPN ya trae los titulares de los dos equipos; si no, {"estado": None}."""
    por_id = {}
    for c in ((summary.get("header") or {}).get("competitions") or [{}])[0].get("competitors") or []:
        por_id[str(c["team"]["id"])] = L if c.get("homeAway") == "home" else V
    al = {"estado": None}
    listos = {}
    for r in summary.get("rosters") or []:
        t = por_id.get(str((r.get("team") or {}).get("id"))) or (L if r.get("homeAway") == "home" else V)
        ros = r.get("roster") or []
        tit = [p for p in ros if p.get("starter")]
        if len(tit) < 11:
            continue

        def jid(p):
            nom = (p.get("athlete") or {}).get("displayName") or ""
            fm = plant.buscar(t, nom)
            return fm[0] if fm else f"{t}-e{(p.get('athlete') or {}).get('id')}"

        ids = {str((p.get("athlete") or {}).get("id")): jid(p) for p in ros}
        x = {"titulares": [ids[str(p["athlete"]["id"])] for p in tit],
             "banco": [ids[str(p["athlete"]["id"])] for p in ros if not p.get("starter")]}
        form, xy, pos = _dibujo(r)
        if form:
            x["formacion"] = form
        if xy:
            x["xy"] = {ids[k]: v for k, v in xy.items() if k in ids}
        if pos:
            x["pos"] = {ids[k]: v for k, v in pos.items() if k in ids}
        listos[t] = x
    if L in listos and V in listos:
        al = {"estado": "oficial", **listos}
    return al


def alineacion_oficial(liga, fuente_id):
    """True si ESPN ya trae los titulares de los dos equipos (para la vigía de alineaciones)."""
    slug = espn.LIGAS[liga][0]
    s = espn._get(f"{espn.BASE}/{slug}/summary?event={fuente_id}")
    return sum(1 for r in s.get("rosters") or [] if sum(1 for p in r.get("roster") or [] if p.get("starter")) >= 11) == 2


# ------------------------------------------------------------------------------------------------------ bajas
def _bajas(plant):
    """Bajas de otra fuente si la liga tiene una (Premier: futbol/datos/fpl_bajas.py, la API del Fantasy). Sin fuente o
    si falla: None, y los partidos quedan sin bajas (decisión de Nicolas del 3-dic: mejor sin bajas que con viejas)."""
    try:
        from futbol.datos import fpl_bajas
    except ImportError:
        return None
    try:
        b = fpl_bajas.bajas(plant)
        print(f"Bajas de FPL: {sum(len(v) for v in b.values())} jugadores en {len(b)} equipos")
        return b
    except Exception as e:  # noqa: BLE001
        print(f"::warning::FPL (bajas) no respondió: {e}")
        return None


# -------------------------------------------------------------------------------------------------- comando
def proximos(liga, dias=10, jornada=None):
    slug, web, competicion = espn.LIGAS[liga]
    dir_liga = os.path.join(RAIZ, "futbol", liga)
    hoy = datetime.now(timezone.utc)
    evs = {}
    for i in range(-1, dias + 1):
        dia = (hoy + timedelta(days=i)).strftime("%Y%m%d")
        try:
            for ev in espn._get(f"{espn.BASE}/{slug}/scoreboard?dates={dia}").get("events") or []:
                evs[ev["id"]] = ev
        except Exception as e:  # noqa: BLE001
            print(f"::warning::ESPN {slug} {dia}: {e}")
        time.sleep(espn.PAUSA)
    if not evs:
        raise SystemExit(f"ESPN no devolvió partidos de {slug}")

    filas = []
    for ev in sorted(evs.values(), key=lambda e: e["date"]):
        st = (ev.get("status") or {}).get("type") or {}
        if st.get("name") in NO_SE_JUEGA:
            continue
        eqs = {c["homeAway"]: c for c in ev["competitions"][0]["competitors"]}
        L, V = codigo(eqs["home"]["team"]["displayName"]), codigo(eqs["away"]["team"]["displayName"])
        utc = _utc(ev["date"])
        filas.append((f"{utc.date().isoformat()}-{L}-{V}", utc.date().isoformat(), L, V, utc, ev, st.get("state")))
    js = asignar_jornadas([f[:4] for f in filas], jornadas_conocidas(liga, web))
    pend = [f for f in filas if f[6] not in EMPEZADO]
    if not pend:
        print("No quedan partidos por jugar en los próximos días")
        return
    j = int(jornada) if jornada else js[pend[0][0]]

    hist = []
    for f in glob.glob(os.path.join(dir_liga, "historico", "*.json")):
        if not os.path.basename(f).startswith(("ejemplo_", "espn_")):
            d = espn._cargar(f, [])
            hist.extend(d if isinstance(d, list) else [d])
    plant = espn.Plantillas(hist)
    bajas = _bajas(plant)
    temp = espn._temporada(pend[0][4])
    os.makedirs(os.path.join(dir_liga, "partidos"), exist_ok=True)
    for pid, fecha, L, V, utc, ev, _ in [f for f in pend if js[f[0]] == j]:
        try:
            s = espn._get(f"{espn.BASE}/{slug}/summary?event={ev['id']}")
            time.sleep(espn.PAUSA)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::ESPN resumen {pid} ({ev['id']}): {e}")
            s = {}
        al = alineacion(s, L, V, plant)
        comp = ev["competitions"][0]
        venue = comp.get("venue") or ev.get("venue") or {}
        out = {"id": pid, "fuente": "espn", "fuente_id": str(ev["id"]),
               "match": {"liga": liga, "temporada": temp, "jornada": j, "fecha": fecha,
                         "hora_local": _hora_local(utc).strftime("%H:%M"),
                         "hora_bogota": (utc - timedelta(hours=5)).strftime("%H:%M"), "utc": _iso(utc),
                         "local": L, "visitante": V, "estadio": venue.get("fullName"),
                         "neutral": bool(comp.get("neutralSite")), "competicion": "liga"},
               "contexto": {"arbitro": None, "arbitro_fotmob": None, "clima": None},
               "alineaciones": al,
               "bajas": {L: bajas.get(L, []), V: bajas.get(V, [])} if bajas is not None else {L: [], V: []}, "cuotas": {"casas": []}, "props": {}}
        f = os.path.join(dir_liga, "partidos", f"{pid}.json")
        if os.path.exists(f):
            viejo = espn._cargar(f, {}) or {}
            for k in ("cuotas", "props"):
                if viejo.get(k):
                    out[k] = viejo[k]
            if bajas is None and viejo.get("bajas"):
                # sin fuente de bajas (o FPL falló esta vez): las que ya tenía el partido, de FotMob antes del bloqueo
                # o de la corrida anterior. Solo para partidos ya bajados: los nuevos quedan sin bajas.
                out["bajas"] = viejo["bajas"]
            # lo que solo trae FotMob (árbitro con sus promedios, clima) se conserva si ya estaba
            ctx = viejo.get("contexto") or {}
            for k in ("arbitro", "arbitro_fotmob", "clima"):
                if ctx.get(k) is not None:
                    out["contexto"][k] = ctx[k]
            for k in ("estadio",):
                if not out["match"].get(k) and (viejo.get("match") or {}).get(k):
                    out["match"][k] = viejo["match"][k]
            if not al["estado"] and (viejo.get("alineaciones") or {}).get("estado"):
                out["alineaciones"] = viejo["alineaciones"]
        # Con alineación oficial, quien está en el XI o en el banco no es baja: las bajas conservadas de FotMob son
        # de antes del bloqueo (2-dic) y borraban titulares del XI (Como, Slovan y Shakhtar el 9-dic-2026).
        if out["alineaciones"].get("estado") == "oficial":
            for t in (L, V):
                conv = set((out["alineaciones"].get(t) or {}).get("titulares") or []) | \
                    set((out["alineaciones"].get(t) or {}).get("banco") or [])
                if conv and out["bajas"].get(t):
                    out["bajas"][t] = [b for b in out["bajas"][t] if b.get("jugador") not in conv]
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1)
        b = out["bajas"]
        print(f"partidos/{pid}.json · jornada {j} · {out['match']['hora_bogota']} Bogotá · árbitro "
              f"{out['contexto']['arbitro']} · bajas {len(b.get(L, []))}+{len(b.get(V, []))} · alineación "
              f"{out['alineaciones'].get('estado') or 'sin publicar'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("liga", choices=sorted(espn.LIGAS))
    ap.add_argument("--jornada", type=int)
    ap.add_argument("--dias", type=int, default=10, help="días hacia adelante a mirar en el calendario de ESPN")
    ap.add_argument("--una-vez", metavar="ID_EVENTO", help="solo dice si ESPN ya trae la alineación oficial")
    a = ap.parse_args()
    if a.una_vez:
        print("oficial" if alineacion_oficial(a.liga, a.una_vez) else "sin alineación")
        return
    proximos(a.liga, a.dias, a.jornada)


if __name__ == "__main__":
    main()
