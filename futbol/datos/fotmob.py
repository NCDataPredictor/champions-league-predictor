"""Descargador de FotMob para la Champions (fuente principal; probado desde el PC de Nicolas el 22-nov-2026).

Desde la nube FotMob está bloqueado: esto se corre en el PC Windows.

    python -m futbol.datos.fotmob historico                     # temporada actual + anterior → historico/
    python -m futbol.datos.fotmob historico --temporadas 2025/2026
    python -m futbol.datos.fotmob proximos                      # próxima jornada → partidos/
    python -m futbol.datos.fotmob proximos --jornada 13
    python -m futbol.datos.fotmob normalizar                    # rehace historico/ desde raw/ sin descargar

Lo crudo se guarda tal cual en futbol/champions/raw/fotmob/<matchId>.json (no se sube a git) para poder
rehacer la normalización. Va a 1 petición cada 1,5 s y solo baja los partidos que no tiene.

Estructura de las respuestas verificada el 22-nov-2026; fuentes probadas en futbol/datos/FUENTES.md.
"""
import argparse
import glob
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, RAIZ)

from futbol.modelo.contexto import nombre_derbi  # noqa: E402
from futbol.datos.equipos_ucl import codigo as _codigo_ucl  # noqa: E402

LIGA_ID = 42  # Champions League en FotMob (verificar)
BASE = "https://www.fotmob.com/api/data"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
DIR_LIGA = os.path.join(RAIZ, "futbol", "champions")
DIR_RAW = os.path.join(DIR_LIGA, "raw", "fotmob")
PAUSA = 1.5

# Nombre de FotMob → código de 3 letras (el de la web). Los que falten salen con las 3 primeras letras.
CODIGOS = {
    "Inter": "INT", "AC Milan": "MIL", "Milan": "MIL", "Juventus": "JUV", "Napoli": "NAP", "AS Roma": "ROM", "Roma": "ROM",
    "Lazio": "LAZ", "Atalanta": "ATA", "Fiorentina": "FIO", "Bologna": "BOL", "Torino": "TOR", "Genoa": "GEN",
    "Udinese": "UDI", "Lecce": "LEC", "Cagliari": "CAG", "Hellas Verona": "VER", "Verona": "VER", "Parma": "PAR",
    "Como": "COM", "Sassuolo": "SAS", "Pisa": "PIS", "Cremonese": "CRE", "Monza": "MON", "Venezia": "VEN",
    "Empoli": "EMP", "Salernitana": "SAL", "Frosinone": "FRO", "Sampdoria": "SAM", "Spezia": "SPE", "Palermo": "PAL",
    "Bari": "BAR", "Cesena": "CES", "Modena": "MOD", "Catanzaro": "CTZ", "Südtirol": "SUD", "Sudtirol": "SUD",
}
# Estadísticas de equipo: key de FotMob → nuestra estadística
STAT_EQ = {"BallPossesion": "posesion", "total_shots": "remates", "ShotsOnTarget": "remates_puerta", "corners": "corners",
           "Offsides": "offsides", "yellow_cards": "amarillas", "red_cards": "rojas", "fouls": "faltas", "passes": "pases",
           "expected_goals": "xg"}
# Por jugador: título de FotMob → nuestra estadística
STAT_JUG = {"Minutes played": "minutos", "Total shots": "remates", "Shots on target": "remates_puerta",
            "Fouls committed": "faltas_cometidas", "Was fouled": "faltas_recibidas", "Accurate passes": "pases",
            "Saves": "atajadas"}
SITUACION = {"RegularPlay": "jugada", "FastBreak": "contragolpe", "FromCorner": "balon_parado", "SetPiece": "balon_parado",
             "FreeKick": "balon_parado", "ThrowInSetPiece": "balon_parado", "IndirectFreeKick": "balon_parado",
             "Penalty": "penalti"}
GRUPO_POS = {0: "POR", 1: "DEF", 2: "MED", 3: "ATA"}
# Zona del remate por la coordenada y (0-68, normalizada atacando hacia x=105). Comprobado el 22-nov-2026 con
# 2025-26 y 2026-27: y=0 es la DERECHA del atacante. Extremos izquierdos (Leão, Lang, Zaccagni, Lookman,
# Dimarco) rematan con y media 37-41; derechos (Isaksen, Politano, Orsolini, Dumfries) con y media 24-28.
INVERTIR_Y = True


def _p_juega(un):
    """Baja segura = 0; 'Doubtful' (en duda) = 0,5 hasta que salga la alineación oficial."""
    txt = f'{un.get("type", "")} {un.get("expectedReturn", "")}'.lower()
    return 0.5 if "doubt" in txt else 0.0


def codigo(nombre):
    return _codigo_ucl(nombre)


def temporada_nuestra(t):
    """'2026/2027' → '2026-27'."""
    a, b = t.split("/")
    return f"{a}-{b[-2:]}"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def liga(temporada=None):
    url = f"{BASE}/leagues?id={LIGA_ID}"
    if temporada:
        url += "&season=" + urllib.parse.quote(temporada, safe="")
    return _get(url)


def detalle(match_id, forzar=False):
    os.makedirs(DIR_RAW, exist_ok=True)
    f = os.path.join(DIR_RAW, f"{match_id}.json")
    if os.path.exists(f) and not forzar:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    d = _get(f"{BASE}/matchDetails?matchId={match_id}")
    time.sleep(PAUSA)
    if (d.get("general") or {}).get("finished"):
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
    return d


# ---------------------------------------------------------------------------------------------- horas
def _ultimo_domingo(anio, mes):
    d = datetime(anio, mes + 1, 1, tzinfo=timezone.utc) - timedelta(days=1) if mes < 12 else datetime(anio, 12, 31, tzinfo=timezone.utc)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def hora_italia(utc):
    """CET/CEST sin depender de tzdata (Windows): verano del último domingo de marzo al de octubre, 01:00 UTC."""
    ini = _ultimo_domingo(utc.year, 3).replace(hour=1)
    fin = _ultimo_domingo(utc.year, 10).replace(hour=1)
    return utc + timedelta(hours=2 if ini <= utc < fin else 1)


def _utc(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00").replace(".000+", "+"))


# ------------------------------------------------------------------------------------------ normalizar
def _num(v):
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return v
    s = str(v).split(" ")[0].replace("%", "")
    try:
        return float(s) if "." in s else int(s)
    except ValueError:
        return 0


def _stats_periodo(c, periodo):
    out = {}
    for grupo in (((c.get("stats") or {}).get("Periods") or {}).get(periodo) or {}).get("stats", []) or []:
        for st in grupo.get("stats", []) or []:
            if st.get("type") == "title" or st.get("key") not in STAT_EQ:
                continue
            k = STAT_EQ[st["key"]]
            if k in out:
                continue   # algunas vienen repetidas en varios grupos
            raw = st.get("rawStats") or []
            vals = [(r or {}).get("value") for r in raw] if raw else st.get("stats", [None, None])
            out[k] = [_num(vals[0]), _num(vals[1])]
    return out


def _zona(y):
    if y is None:
        return None
    t = 68 / 3
    z = "izq" if y < t else ("centro" if y <= 2 * t else "der")
    if INVERTIR_Y and z != "centro":
        z = "der" if z == "izq" else "izq"
    return z


def _lado_layout(y):
    """Lado por horizontalLayout.y (ancho del campo): 0 = izquierda, 1 = derecha. horizontalLayout.x es la
    profundidad (portero→delanteros), no el lado. Comprobado: Dimarco 0,11, Zaccagni 0,21, Politano 0,82."""
    if y is None:
        return "centro"
    return "izq" if y < 0.36 else ("der" if y > 0.64 else "centro")


def _pos(grupo, lado):
    if grupo == "POR":
        return "POR"
    return {("DEF", "centro"): "DFC", ("DEF", "izq"): "LI", ("DEF", "der"): "LD",
            ("MED", "centro"): "MC", ("MED", "izq"): "MI", ("MED", "der"): "MD",
            ("ATA", "centro"): "DC", ("ATA", "izq"): "EI", ("ATA", "der"): "ED"}[(grupo, lado)]


# ------------------------------------------------------------------ dibujo táctico (formación del partido)
def _xy(p):
    """(profundidad, ancho) del dibujo de FotMob: horizontalLayout.x va de la portería propia (0,1 el portero)
    a la delantera; horizontalLayout.y de la izquierda (0) a la derecha (1) del equipo."""
    h = p.get("horizontalLayout") or {}
    if h.get("x") is None or h.get("y") is None:
        return None
    return [round(float(h["x"]), 3), round(float(h["y"]), 3)]


def lineas_formacion(xy, formacion):
    """Reparte el XI en líneas según la formación ("4-2-3-1") y la profundidad de cada jugador.
    xy: {id: [x, y]} de los 11 titulares. Devuelve [[portero], [defensas izq→der], …, [delanteros]] o None.
    El portero es el más atrasado; el resto se ordena por profundidad y se corta según la formación;
    dentro de cada línea, de izquierda a derecha."""
    ids = sorted(xy, key=lambda k: xy[k][0])
    if len(ids) < 2:
        return None
    por, campo = ids[0], ids[1:]
    try:
        cuenta = [int(c) for c in str(formacion or "").split("-") if c.strip()]
    except ValueError:
        cuenta = []
    if not cuenta or sum(cuenta) != len(campo) or min(cuenta) <= 0:
        # sin formación válida (o con expulsados): líneas por saltos de profundidad
        cuenta, actual = [], None
        for k in campo:
            if actual is None or xy[k][0] - actual > 0.04:
                cuenta.append(0)
            cuenta[-1] += 1
            actual = xy[k][0]
    lineas, i = [[por]], 0
    for n in cuenta:
        lineas.append(sorted(campo[i:i + n], key=lambda k: xy[k][1]))
        i += n
    return lineas


def etiquetas_lineas(lineas):
    """Posición de cada jugador según su línea y su lugar en ella: {id: 'LD'|'DFC'|'MCD'|'EI'|…}.
    La misma regla usa la web (alineaciones) para la XI prevista."""
    out = {lineas[0][0]: "POR"}
    campo = lineas[1:]
    if not campo:
        return out
    defensa, medios, ataque = campo[0], campo[1:-1], campo[-1] if len(campo) > 1 else []
    tres_atras = len(defensa) == 3

    def anchos(lin, izq, centro, der):
        n = len(lin)
        for i, k in enumerate(lin):
            out[k] = izq if i == 0 and n > 1 else der if i == n - 1 and n > 1 else centro

    if len(defensa) >= 5:
        anchos(defensa, "CAR", "DFC", "CAR")
    elif len(defensa) == 4:
        anchos(defensa, "LI", "DFC", "LD")
    else:
        anchos(defensa, "DFC", "DFC", "DFC")
    for i, lin in enumerate(medios):
        n, ult = len(lin), i == len(medios) - 1
        if n >= 4:      # línea ancha: los de la banda son volantes (carrileros si atrás hay tres)
            lado = "CAR" if tres_atras and i == 0 else None
            anchos(lin, lado or "MI", "MC", lado or "MD")
        elif len(medios) == 1:
            anchos(lin, "MC", "MC", "MC")
        elif i == 0:
            c = "MCD" if n <= 2 else "MC"
            anchos(lin, c, c, c)
        elif ult and n == 3 and len(ataque) == 1:   # 4-2-3-1: los de fuera son extremos
            anchos(lin, "EI", "MCO", "ED")
        elif ult:
            anchos(lin, "MCO", "MCO", "MCO")
        else:
            anchos(lin, "MC", "MC", "MC")
    if len(ataque) >= 3:
        anchos(ataque, "EI", "DC", "ED")
    else:
        anchos(ataque, "DC", "DC", "DC")
    return out


def dibujo_equipo(eq):
    """Formación, coordenadas y posición en el partido de los titulares de un equipo de content.lineup."""
    xy = {str(p["id"]): v for p in eq.get("starters") or [] if (v := _xy(p))}
    form = eq.get("formation")
    lin = lineas_formacion(xy, form) if len(xy) == len(eq.get("starters") or []) else None
    return form, xy, (etiquetas_lineas(lin) if lin else {})

def xy_espn(posicion):
    """[profundidad, ancho] (0-1, como el dibujo de FotMob) a partir de la posición de ESPN en el resumen del partido
    (rosters[].roster[].position.name, p. ej. "Center Left Defender", "Attacking Midfielder Right", "Left Back").
    Solo importa el orden: la profundidad separa las líneas (que luego se cortan con la formación) y el ancho
    ordena de izquierda a derecha dentro de cada una."""
    n = str(posicion or "").lower()
    if "goalkeeper" in n:
        return [0.1, 0.5]
    if "wing back" in n:
        x = 0.36
    elif "back" in n or "defender" in n or "sweeper" in n:
        x = 0.3
    elif "defensive midfield" in n:
        x = 0.45
    elif "attacking midfield" in n:
        x = 0.68
    elif "midfield" in n:
        x = 0.52
    elif "forward" in n or "striker" in n or "winger" in n:
        x = 0.87
    else:
        x = 0.52
    centro = "center" in n or "centre" in n
    y = (0.35 if centro else 0.12) if "left" in n else (0.65 if centro else 0.88) if "right" in n else 0.5
    return [x, y]


def dibujo_espn(roster):
    """Como dibujo_equipo pero con un equipo de rosters[] del resumen de ESPN: (formación, {athleteId: xy}, {athleteId: puesto})."""
    tit = [p for p in roster.get("roster") or [] if p.get("starter")]
    xy = {str(p["athlete"]["id"]): xy_espn((p.get("position") or {}).get("name")) for p in tit if p.get("athlete")}
    form = roster.get("formation")
    lin = lineas_formacion(xy, form) if len(xy) == len(tit) and tit else None
    return form, xy, (etiquetas_lineas(lin) if lin else {})


def normalizar(d, temporada):
    """matchDetails de FotMob → formato de futbol/datos/FORMATO.md."""
    g = d["general"]
    c = d.get("content") or {}
    L, V = codigo(g["homeTeam"]["name"]), codigo(g["awayTeam"]["name"])
    id_eq = {g["homeTeam"]["id"]: L, g["awayTeam"]["id"]: V}
    utc = _utc(g["matchTimeUTCDate"])
    fecha = utc.date().isoformat()
    tot = _stats_periodo(c, "All")
    p1, p2 = _stats_periodo(c, "FirstHalf"), _stats_periodo(c, "SecondHalf")
    goles = [t.get("score", 0) for t in (d.get("header") or {}).get("teams", [{}, {}])]
    equipos = {}
    por_tiempo = {}
    for i, t in enumerate((L, V)):
        e = {k: v[i] for k, v in tot.items()}
        e["goles"] = goles[i] if i < len(goles) else 0
        if "xg" in e:
            e["xg"] = float(e["xg"])
        equipos[t] = e
        por_tiempo[t] = {"1": {k: v[i] for k, v in p1.items() if k not in ("posesion", "xg")},
                         "2": {k: v[i] for k, v in p2.items() if k not in ("posesion", "xg")}}
    # ---- jugadores
    lu = c.get("lineup") or {}
    jugadores, cambios, eventos = {L: [], V: []}, {L: [], V: []}, []
    pstats = c.get("playerStats") or {}
    info = {}
    formaciones = {}
    for lado_eq, t in (("homeTeam", L), ("awayTeam", V)):
        eq = lu.get(lado_eq) or {}
        form, xy, pos_xi = dibujo_equipo(eq)
        if form:
            formaciones[t] = form
        for titular, lst in ((True, eq.get("starters") or []), (False, eq.get("subs") or [])):
            for p in lst:
                grupo = GRUPO_POS.get(p.get("usualPlayingPositionId"), "MED")
                lado = _lado_layout((p.get("horizontalLayout") or {}).get("y")) if titular else "centro"
                info[str(p["id"])] = {"t": t, "titular": titular, "grupo": grupo, "lado": lado, "nombre": p.get("name"),
                                      "dorsal": _num(p.get("shirtNumber")) or None,
                                      **({"xy": xy[str(p["id"])]} if titular and str(p["id"]) in xy else {}),
                                      **({"pos_xi": pos_xi[str(p["id"])]} if titular and str(p["id"]) in pos_xi else {})}
    # eventos de partido: cambios, tarjetas, goles
    salida, entrada = {}, {}
    marcador = [0, 0]
    for ev in ((c.get("matchFacts") or {}).get("events") or {}).get("events", []) or []:
        t = L if ev.get("isHome") else V
        m = min(90, ev.get("time") or 0)   # 45+2 llega como time=45, overloadTime=2
        tipo = ev.get("type")
        if tipo == "Substitution":
            sw = ev.get("swap") or []
            if len(sw) >= 2:
                entra, sale = str(sw[0]["id"]), str(sw[1]["id"])   # swap[0] entra, swap[1] sale (verificado)
                salida[sale] = m
                entrada[entra] = m
                cambios[t].append({"min": m, "sale": f"{t}-{sale}", "entra": f"{t}-{entra}"})
        elif tipo == "Card":
            card = ev.get("card") or ""
            pid = str(ev.get("playerId") or "")
            if card == "Yellow":
                eventos.append({"min": m, "equipo": t, "tipo": "amarillas", "jugador": f"{t}-{pid}"})
            elif card in ("Red", "YellowRed", "SecondYellow"):
                eventos.append({"min": m, "equipo": t, "tipo": "rojas", "jugador": f"{t}-{pid}"})
                salida.setdefault(pid, m)
        elif tipo == "Goal":
            ns = ev.get("newScore")
            # el equipo que suma es el que cambia en el marcador (vale también para autogoles)
            if ns and len(ns) == 2:
                t = L if ns[0] > marcador[0] else V
                marcador = list(ns)
            eventos.append({"min": m, "equipo": t, "tipo": "goles", "jugador": f"{t}-{ev.get('playerId')}"})
    # remates (con minuto, zona y situación)
    for s in ((c.get("shotmap") or {}).get("shots") or []):
        t = id_eq.get(s.get("teamId"))
        if not t:
            continue
        m = min(90, s.get("min") or 0)
        eventos.append({"min": m, "equipo": t, "tipo": "remates", "a_puerta": bool(s.get("isOnTarget")),
                        "zona": _zona(s.get("y")), "situacion": SITUACION.get(s.get("situation"), "jugada"),
                        "jugador": f"{t}-{s.get('playerId')}", "x": s.get("x"), "y": s.get("y"),
                        "xg": s.get("expectedGoals")})
    for pid, inf in info.items():
        t = inf["t"]
        ps = pstats.get(pid) or {}
        vals = {}
        for grupo in ps.get("stats") or []:
            for titulo, st in (grupo.get("stats") or {}).items():
                if titulo in STAT_JUG and STAT_JUG[titulo] not in vals:
                    vals[STAT_JUG[titulo]] = _num((st.get("stat") or {}).get("value"))
        mins = vals.get("minutos", 0)
        jugo = mins > 0
        if inf["titular"]:
            e0, e1 = 0, salida.get(pid, 90)
        else:
            e0 = entrada.get(pid, max(0, 90 - mins)) if jugo else 0
            e1 = salida.get(pid, 90) if jugo else 0
        am = sum(1 for e in eventos if e["tipo"] == "amarillas" and e.get("jugador") == f"{t}-{pid}")
        jugadores[t].append({"id": f"{t}-{pid}", "nombre": inf["nombre"], "pos": _pos(inf["grupo"], inf["lado"]),
                             "lado": inf["lado"], "dorsal": inf["dorsal"], "titular": inf["titular"],
                             "min_entra": e0, "min_sale": e1, "jugo": jugo,
                             "remates": vals.get("remates", 0), "remates_puerta": vals.get("remates_puerta", 0),
                             "faltas_cometidas": vals.get("faltas_cometidas", 0), "faltas_recibidas": vals.get("faltas_recibidas", 0),
                             **{k: inf[k] for k in ("xy", "pos_xi") if k in inf},
                             "pases": vals.get("pases", 0), "amarillas": am,
                             **({"atajadas": vals["atajadas"]} if "atajadas" in vals else {})})
    ref = ((c.get("matchFacts") or {}).get("infoBox") or {}).get("Referee") or {}
    eventos.sort(key=lambda e: e["min"])
    return {"id": f"{fecha}-{L}-{V}", "fuente": "fotmob", "fuente_id": str(g.get("matchId")), "liga": "champions",
            "temporada": temporada, "jornada": _num(g.get("matchRound")) or None, "fecha": fecha,
            "competicion": "liga", "local": L, "visitante": V, "arbitro": ref.get("text"),
            "derbi": bool(nombre_derbi(L, V)), "equipos": equipos, "por_tiempo": por_tiempo,
            "eventos": eventos, "jugadores": jugadores, "cambios": cambios,
            **({"formaciones": formaciones} if formaciones else {})}


def arbitro_fotmob(d):
    """Promedios del árbitro que trae FotMob (solo si son de la Champions: a veces vienen de la Serie B)."""
    ref = (((d.get("content") or {}).get("matchFacts") or {}).get("infoBox") or {}).get("Referee") or {}
    if ref.get("leagueId") != LIGA_ID:
        return {"nombre": ref.get("text")} if ref else None
    st = {x["type"]: x for x in ref.get("stats") or []}
    return {"nombre": ref.get("text"), "partidos": (st.get("matches") or {}).get("value"),
            "amarillas_pp": (st.get("yellowCards") or {}).get("value"), "liga_amarillas_pp": (st.get("yellowCards") or {}).get("average"),
            "faltas_pp": (st.get("fouls") or {}).get("value"), "rojas": (st.get("redCards") or {}).get("value"),
            "penaltis": (st.get("penalties") or {}).get("value")}


# ---------------------------------------------------------------------------------------------- comandos
def cmd_historico(temporadas):
    for temp in temporadas:
        lg = liga(temp)
        time.sleep(PAUSA)
        sel = lg["details"].get("selectedSeason", temp)
        ps = [m for m in lg["fixtures"]["allMatches"] if (m.get("status") or {}).get("finished")
              and not m["status"].get("cancelled") and not m["status"].get("awarded")]
        print(f"{sel}: {len(ps)} partidos terminados")
        for i, m in enumerate(ps, 1):
            if not os.path.exists(os.path.join(DIR_RAW, f"{m['id']}.json")):
                try:
                    detalle(m["id"])
                except Exception as e:  # noqa: BLE001
                    print(f"  {m['id']}: {e}")
                if i % 20 == 0:
                    print(f"  {i}/{len(ps)}")
    cmd_normalizar()


def cmd_normalizar():
    por_temp = {}
    for f in sorted(glob.glob(os.path.join(DIR_RAW, "*.json"))):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        g = d.get("general") or {}
        if g.get("leagueId") != LIGA_ID or not g.get("finished"):
            continue
        utc = _utc(g["matchTimeUTCDate"])
        # temporada por fecha: de julio a junio
        a = utc.year if utc.month >= 7 else utc.year - 1
        temp = f"{a}-{str(a + 1)[-2:]}"
        try:
            por_temp.setdefault(temp, []).append(normalizar(d, temp))
        except Exception as e:  # noqa: BLE001
            print(f"{f}: no se pudo normalizar ({e})")
    os.makedirs(os.path.join(DIR_LIGA, "historico"), exist_ok=True)
    for temp, ps in por_temp.items():
        ps.sort(key=lambda p: p["fecha"])
        with open(os.path.join(DIR_LIGA, "historico", f"fotmob_{temp}.json"), "w", encoding="utf-8") as fh:
            json.dump(ps, fh, ensure_ascii=False, separators=(",", ":"))
        print(f"historico/fotmob_{temp}.json: {len(ps)} partidos")


def _partidos_de(obj, out):
    """Busca en la respuesta de /teams cualquier partido {id, home, away, status} (la estructura cambia a veces)."""
    if isinstance(obj, dict):
        if obj.get("id") and isinstance(obj.get("home"), dict) and isinstance(obj.get("away"), dict) and isinstance(obj.get("status"), dict):
            out[obj["id"]] = obj
        for v in obj.values():
            _partidos_de(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _partidos_de(v, out)


def cmd_equipos(n=12):
    """Champions: pocos partidos por equipo en la competición, así que el histórico se arma con los últimos `n`
    partidos de cada equipo de la jornada en TODAS las competiciones (liga local, copas, Europa).
    Escribe historico/fotmob_equipos.json (temporada actual para todos) y docs/<web>/data/equipos.json (ids de FotMob)."""
    ids = {}
    for f in sorted(glob.glob(os.path.join(DIR_LIGA, "partidos", "*.json"))):
        with open(f, encoding="utf-8") as fh:
            p = json.load(fh)
        try:
            g = detalle(p["fuente_id"], forzar=True)["general"]
        except Exception as e:  # noqa: BLE001
            print(f"{p['id']}: {e}")
            continue
        for k in ("homeTeam", "awayTeam"):
            ids[codigo(g[k]["name"])] = {"fm": g[k]["id"], "nombre": g[k]["name"]}
    print(f"{len(ids)} equipos")
    ahora = datetime.now(timezone.utc)
    vistos = {}
    n_part = len(glob.glob(os.path.join(DIR_LIGA, "partidos", "*.json")))
    if len(ids) < 0.8 * 2 * n_part:
        # FotMob a medias (8-dic-2026: 401 en casi todos los partidos y solo salió Viking): con tan pocos equipos el
        # histórico quedaba con 1 equipo y la simulación de los demás se caía. Se deja el de la corrida anterior.
        print(f"::warning::FotMob solo dio {len(ids)} de {2 * n_part} equipos: no se toca el histórico")
        return
    ok = 0
    for cod, info in sorted(ids.items()):
        try:
            d = _get(f"{BASE}/teams?id={info['fm']}")
        except Exception as e:  # noqa: BLE001
            print(f"{cod}: /teams falló ({e})")
            continue
        time.sleep(PAUSA)
        ms = {}
        _partidos_de(d, ms)
        hechos = [m for m in ms.values() if (m["status"].get("finished") and not m["status"].get("cancelled")
                  and _utc(m["status"].get("utcTime") or "2000-01-01T00:00:00Z") < ahora)]
        hechos.sort(key=lambda m: m["status"].get("utcTime") or "")
        print(f"{cod}: {len(hechos)} jugados, se toman {min(n, len(hechos))}")
        ok += bool(hechos)
        for m in hechos[-n:]:
            try:
                vistos[m["id"]] = detalle(m["id"])
            except Exception as e:  # noqa: BLE001
                print(f"  {m['id']}: {e}")
    ps = []
    for mid, d in vistos.items():
        try:
            x = normalizar(d, "2026-27")
            x["competicion"] = ((d.get("general") or {}).get("leagueName")) or "otra"
            ps.append(x)
        except Exception as e:  # noqa: BLE001
            print(f"{mid}: no se pudo normalizar ({e})")
    ps.sort(key=lambda p: p["fecha"])
    if ok < 0.8 * len(ids):
        print(f"::warning::FotMob solo dio partidos de {ok} de {len(ids)} equipos: no se toca el histórico")
        return
    if not ids or not ps:
        # FotMob no respondió (p. ej. el 401 desde el 2-dic-2026): se deja el histórico y equipos.json de la corrida
        # anterior en vez de dejarlos vacíos (el 2-dic quedaron en [] y el modelo se quedó sin partidos)
        print(f"::warning::FotMob sin datos ({len(ids)} equipos, {len(ps)} partidos): no se toca el histórico")
        return
    os.makedirs(os.path.join(DIR_LIGA, "historico"), exist_ok=True)
    with open(os.path.join(DIR_LIGA, "historico", "fotmob_equipos.json"), "w", encoding="utf-8") as fh:
        json.dump(ps, fh, ensure_ascii=False, separators=(",", ":"))
    web = os.path.join(RAIZ, "docs", "champions", "data")
    os.makedirs(web, exist_ok=True)
    with open(os.path.join(web, "equipos.json"), "w", encoding="utf-8") as fh:
        json.dump(ids, fh, ensure_ascii=False, indent=1)
    print(f"historico/fotmob_equipos.json: {len(ps)} partidos")


def cmd_proximos(jornada=None):
    lg = liga()
    time.sleep(PAUSA)
    temp = temporada_nuestra(lg["details"]["selectedSeason"])
    # solo los que no han empezado: un partido en juego ya no se predice con el modelo previo
    pend = [m for m in lg["fixtures"]["allMatches"] if not (m.get("status") or {}).get("started")
            and not m["status"].get("finished") and not m["status"].get("cancelled")]
    if not pend:
        print("No quedan partidos por jugar")
        return
    j = str(jornada) if jornada else str(pend[0]["round"])
    os.makedirs(os.path.join(DIR_LIGA, "partidos"), exist_ok=True)
    for m in [x for x in pend if str(x["round"]) == j]:
        d = detalle(m["id"], forzar=True)
        c = d.get("content") or {}
        L, V = codigo(m["home"]["name"]), codigo(m["away"]["name"])
        utc = _utc(m["status"]["utcTime"])
        it, bo = hora_italia(utc), utc - timedelta(hours=5)
        lu = c.get("lineup") or {}
        al = {"estado": None}
        bajas = {L: [], V: []}
        for lado_eq, t in (("homeTeam", L), ("awayTeam", V)):
            eq = lu.get(lado_eq) or {}
            if eq.get("starters") and lu.get("lineupType") == "standard":
                al["estado"] = "oficial"
                al[t] = {"titulares": [f"{t}-{p['id']}" for p in eq["starters"]], "banco": [f"{t}-{p['id']}" for p in eq.get("subs") or []]}
                # dibujo táctico oficial: formación y dónde juega cada titular (lo usa la web para el campo)
                form, xy, pos_xi = dibujo_equipo(eq)
                if form:
                    al[t]["formacion"] = form
                if xy:
                    al[t]["xy"] = {f"{t}-{k}": v for k, v in xy.items()}
                    al[t]["pos"] = {f"{t}-{k}": v for k, v in pos_xi.items()}
            for u in eq.get("unavailable") or []:
                un = u.get("unavailability") or {}
                bajas[t].append({"jugador": f"{t}-{u['id']}", "nombre": u.get("name"),
                                 "motivo": {"injury": "lesion", "suspension": "sancion"}.get(un.get("type"), un.get("type") or "baja"),
                                 "regreso": un.get("expectedReturn"), "p_juega": _p_juega(un)})
        arb = arbitro_fotmob(d)
        pid = f"{utc.date().isoformat()}-{L}-{V}"
        out = {"id": pid, "fuente": "fotmob", "fuente_id": str(m["id"]),
               "match": {"liga": "champions", "temporada": temp, "jornada": int(j), "fecha": utc.date().isoformat(),
                         "hora_local": it.strftime("%H:%M"), "hora_bogota": bo.strftime("%H:%M"), "utc": m["status"]["utcTime"],
                         "local": L, "visitante": V, "estadio": (((c.get("matchFacts") or {}).get("infoBox") or {}).get("Stadium") or {}).get("name"),
                         "neutral": False, "competicion": "liga"},
               "contexto": {"arbitro": (arb or {}).get("nombre"), "arbitro_fotmob": arb, "clima": c.get("weather")},
               "alineaciones": al, "bajas": bajas, "cuotas": {"casas": []}, "props": {}}
        f = os.path.join(DIR_LIGA, "partidos", f"{pid}.json")
        # conservar lo que se haya añadido a mano (cuotas, props, alineación probable de la prensa)
        if os.path.exists(f):
            with open(f, encoding="utf-8") as fh:
                viejo = json.load(fh)
            for k in ("cuotas", "props"):
                if viejo.get(k):
                    out[k] = viejo[k]
            if not al["estado"] and (viejo.get("alineaciones") or {}).get("estado"):
                out["alineaciones"] = viejo["alineaciones"]
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1)
        print(f"partidos/{pid}.json · árbitro {out['contexto']['arbitro']} · bajas {len(bajas[L])}+{len(bajas[V])} · alineación {al['estado'] or 'sin publicar'}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("historico")
    h.add_argument("--temporadas", nargs="+")
    p = sub.add_parser("proximos")
    p.add_argument("--jornada", type=int)
    sub.add_parser("normalizar")
    sub.add_parser("equipos")
    a = ap.parse_args()
    if a.cmd == "historico":
        temps = a.temporadas
        if not temps:
            lg = liga()
            time.sleep(PAUSA)
            todas = lg.get("allAvailableSeasons") or [lg["details"]["selectedSeason"]]
            temps = todas[:2]
        cmd_historico(temps)
    elif a.cmd == "equipos":
        cmd_equipos()
    elif a.cmd == "normalizar":
        cmd_normalizar()
    else:
        cmd_proximos(a.jornada)


if __name__ == "__main__":
    main()
