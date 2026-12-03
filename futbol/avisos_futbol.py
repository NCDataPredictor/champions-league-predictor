"""Avisos al celular de las ligas de fútbol (OneSignal, el mismo proyecto que la NBA; tema por liga).

Lo corre .github/workflows/avisos.yml en cada push a main que cambie docs/<liga>/data/index.json:
    python -m futbol.avisos_futbol --before <sha de main antes del push>
Compara el index.json de antes y el de ahora y manda:
  · (29-nov) Ya no manda "Jornada N lista" (AVISO_JORNADA = False): en su lugar, la víspera de cada día con partidos
    (5-7 pm Bogotá) .github/workflows/aviso-dia.yml corre `python -m futbol.avisos_futbol --manana` y avisa los
    partidos de mañana con sus horas y picks. Un aviso por día (idempotency_key por fecha).
  · "Jornada N lista": cuando aparece una jornada nueva o la jornada pasa a tener picks (se cargaron las cuotas).
  · "Alineaciones confirmadas": por cada partido cuyos dos equipos pasan a alineación oficial.
A todos los suscritos del sitio salvo quien desactivó esta liga (tag champions = 0): NBA, Serie A, Premier y
Champions comparten el mismo OneSignal y cada liga manda en paralelo (30-nov). Sin el secreto ONESIGNAL_REST_API_KEY no envía nada.
A mano: python -m futbol.avisos_futbol --test "texto"
"""
import argparse
import hashlib
import json
import os
import subprocess
import urllib.request
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(RAIZ, "docs", "push.json")
# Cada liga con su tag, su emoji en el título y su ícono (docs/<web>/icons/icon-192.png): así se distingue el aviso
# de un vistazo. Para una liga nueva: una entrada más aquí + su ícono.
LIGAS = {"champions": {"tag": "champions", "nombre": "Champions", "emoji": "🏆"}}

AVISO_JORNADA = False   # 29-nov: Nicolas prefiere un aviso por día de partidos (ver aviso_manana)


def _cargar(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _git(ref, rel):
    try:
        out = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=RAIZ, capture_output=True, check=True).stdout
        return json.loads(out.decode("utf-8"))
    except (subprocess.CalledProcessError, ValueError):
        return {}


def enviar(tag, titulo, texto, url, ident, icono=None):
    conf = _cargar(CONF, {})
    app, key = conf.get("onesignal_app_id"), os.environ.get("ONESIGNAL_REST_API_KEY")
    if not app or not key:
        print(f"[sin envío] {titulo} · {texto}")
        return
    uid = hashlib.md5(ident.encode()).hexdigest()
    payload = {"app_id": app, "target_channel": "push",
               "filters": [{"field": "tag", "key": tag, "relation": "not_exists"}, {"operator": "OR"},
                           {"field": "tag", "key": tag, "relation": "=", "value": "1"}],
               "headings": {"en": titulo, "es": titulo}, "contents": {"en": texto, "es": texto}, "web_url": url,
               "chrome_web_icon": icono or conf.get("site", "") + "icons/icon-192.png", "firefox_icon": icono or conf.get("site", "") + "icons/icon-192.png", "web_push_topic": ident[:60],
               "idempotency_key": f"{uid[:8]}-{uid[8:12]}-4{uid[13:16]}-a{uid[17:20]}-{uid[20:32]}"}
    req = urllib.request.Request("https://api.onesignal.com/notifications", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Key {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"Enviado: {titulo} → {r.read().decode()[:200]}")
    except Exception as e:  # no debe tumbar la acción
        print(f"No se pudo enviar «{titulo}»: {e} {e.read().decode(errors='replace')[:300] if hasattr(e, 'read') else ''}")


def avisos(web, antes, ahora):
    """Lista de (titulo, texto, ancla, ident) a partir de dos index.json."""
    cfg = LIGAS[web]
    out = []
    pa, pb = {p["id"]: p for p in antes.get("partidos", [])}, {p["id"]: p for p in ahora.get("partidos", [])}
    jornadas = sorted({p.get("jornada") for p in pb.values() if p.get("jornada") is not None})
    for j in (jornadas if AVISO_JORNADA else []):
        ids = [i for i, p in pb.items() if p.get("jornada") == j]
        n_ahora = sum(pb[i].get("n_picks", 0) for i in ids)
        n_antes = sum((pa.get(i) or {}).get("n_picks", 0) for i in ids)
        nueva = not any(i in pa for i in ids)
        if nueva or (n_ahora and not n_antes):
            ne = sum(pb[i].get("n_errores", 0) for i in ids)
            texto = f"{len(ids)} partidos simulados" + (f" · {n_ahora} picks con valor" if n_ahora else " · picks cuando lleguen las cuotas") + (f" · {ne} errores de cuota" if ne else "")
            out.append((f"{cfg['emoji']} {cfg['nombre']} · Jornada {j} lista", texto, "", f"{web}-j{j}-{'picks' if n_ahora else 'sim'}"))
    for i, p in pb.items():
        ofi = all(v == "oficial" for v in (p.get("alineacion") or {}).values()) and p.get("alineacion")
        antes_ofi = all(v == "oficial" for v in ((pa.get(i) or {}).get("alineacion") or {}).values()) and (pa.get(i) or {}).get("alineacion")
        if ofi and not antes_ofi:
            texto = f"{p['local']}–{p['visitante']} · {p.get('hora_bogota', '')} Bogotá. Revisa titulares y picks antes del partido" + (f" ({p.get('n_picks')} picks)." if p.get("n_picks") else ".")
            out.append((f"{cfg['emoji']} {cfg['nombre']} · Alineaciones confirmadas", texto, "#" + i, f"{web}-xi-{i}"))
    return out


DIAS_SEM = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
BOGOTA = timezone(timedelta(hours=-5))   # Colombia no cambia de hora
VENTANA_MANANA = (17, 20)                # se manda entre 5:00 y 7:59 pm de Bogotá (los cron de GitHub se atrasan)


def _hora12(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def aviso_manana(web, idx, ahora_utc):
    """(titulo, texto, ident) con los partidos de mañana (fecha de Bogotá), o None si mañana no hay partidos."""
    cfg = LIGAS[web]
    hoy = ahora_utc.astimezone(BOGOTA).date()
    manana = hoy + timedelta(days=1)
    ps = sorted((p for p in idx.get("partidos", []) if p.get("fecha") == manana.isoformat()),
                key=lambda p: p.get("hora_bogota") or "")
    if not ps:
        return None
    n_picks = sum(p.get("n_picks") or 0 for p in ps)
    # ¿cuándo salen los picks de los que aún no los tienen? (Serie A: picks_salen; Premier/Champions: picks_desde)
    salen = sorted({p.get("picks_salen") or p.get("picks_desde") for p in ps if not p.get("n_picks")} - {None})
    salen = [t for t in salen if datetime.fromisoformat(t.replace("Z", "+00:00")) > ahora_utc]
    partidos = " · ".join(f"{p['local']}–{p['visitante']} {_hora12(p['hora_bogota'])}" if p.get("hora_bogota")
                          else f"{p['local']}–{p['visitante']}" for p in ps)
    if n_picks:
        cola = f"{n_picks} picks con valor"
    elif salen:
        t = datetime.fromisoformat(salen[0].replace("Z", "+00:00")).astimezone(BOGOTA)
        cola = "picks " + ("hoy" if t.date() == hoy else "mañana") + f" desde las {_hora12(t.strftime('%H:%M'))}"
    else:
        cola = "sin picks con valor por ahora"
    n = len(ps)
    titulo = f"{cfg['emoji']} {cfg['nombre']} · Mañana {DIAS_SEM[manana.weekday()]} {manana.day}: {n} partido{'s' if n != 1 else ''}"
    texto = f"{partidos} (hora Bogotá) · {cola}"
    return titulo, texto, f"{web}-dia-{manana.isoformat()}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before")
    ap.add_argument("--test")
    ap.add_argument("--manana", action="store_true", help="aviso de la víspera con los partidos de mañana")
    ap.add_argument("--forzar", action="store_true", help="con --manana: mandar aunque no sea de 5 a 8 pm en Bogotá")
    a = ap.parse_args()
    site = _cargar(CONF, {}).get("site", "https://ncdatapredictor.pages.dev/")
    if a.test is not None:
        enviar("champions", "🏆 Champions · NCData Predictor", a.test or "Prueba: así te llegará un aviso de la Champions.", site + "champions/", "prueba-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"), site + "champions/icons/icon-192.png")
        return
    if a.manana:
        ahora = datetime.now(timezone.utc)
        h = ahora.astimezone(BOGOTA).hour
        if not a.forzar and not (VENTANA_MANANA[0] <= h < VENTANA_MANANA[1]):
            print(f"Son las {h}:xx en Bogotá: el aviso de mañana solo sale de {VENTANA_MANANA[0]} a {VENTANA_MANANA[1]} h.")
            return
        for web, cfg in LIGAS.items():
            av = aviso_manana(web, _cargar(os.path.join(RAIZ, "docs", web, "data", "index.json"), {}), ahora)
            if not av:
                print(f"{cfg['nombre']}: mañana no hay partidos.")
                continue
            titulo, texto, ident = av
            enviar(cfg["tag"], titulo, texto, site + web + "/", ident, site + web + "/icons/icon-192.png")
        return
    for web, cfg in LIGAS.items():
        rel = f"docs/{web}/data/index.json"
        antes = _git(a.before, rel) if a.before and set(a.before) != {"0"} else {}
        ahora = _cargar(os.path.join(RAIZ, rel), {})
        for titulo, texto, ancla, ident in avisos(web, antes, ahora):
            enviar(cfg["tag"], titulo, texto, site + web + "/" + ancla, ident, site + web + "/icons/icon-192.png")


if __name__ == "__main__":
    main()
