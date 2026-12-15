import hmac
import io
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta
from urllib.parse import quote

import pandas as pd
from flask import (
    Flask,
    redirect,
    render_template_string,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

# ---------------------------------------------------------------------------
# Instellingen (via omgevingsvariabelen op Render)
#   APP_PASSWORD  = het gedeelde wachtwoord (verplicht)
#   SECRET_KEY    = lange willekeurige tekst voor de sessie (aanbevolen)
#   DATA_DIR      = map voor database en foto's (bv. /var/data bij een Render-schijf)
# ---------------------------------------------------------------------------
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
DATA_DIR = os.environ.get("DATA_DIR", ".")
DB_PATH = os.path.join(DATA_DIR, "database.db")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
OUDE_UPLOAD_DIR = os.path.join("static", "uploads")  # foto's uit de eerste versie

KLANTEN = ["Jansens", "Molse Bouwmachines"]
STANDAARD_VOERTUIG = "2-JNU-629"
TOEGESTANE_FOTOS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
SCHEIDING = " | "  # tussen meerdere adressen in één cel/Excel-kolom

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or ("rittenblad-" + APP_PASSWORD),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,  # max 25 MB per upload
)

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with closing(db()) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ritten (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                datum TEXT,
                voertuig TEXT,
                klant TEXT,
                vertrek_depot TEXT,
                aankomst_laden TEXT,
                vertrek_laden TEXT,
                aankomst_lossen TEXT,
                vertrek_lossen TEXT,
                aankomst_depot TEXT,
                startadres TEXT,
                laadadres TEXT,
                losadres TEXT,
                km_vertrek INTEGER,
                km_aankomst INTEGER,
                foto TEXT
            )
            """
        )
        # Eén regel per laad- of losadres, met eigen tijden
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rit_id INTEGER NOT NULL,
                type TEXT NOT NULL,          -- 'laden' of 'lossen'
                volgorde INTEGER NOT NULL,
                adres TEXT,
                aankomst TEXT,
                vertrek TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stops_rit ON stops (rit_id)")
        conn.commit()


init_db()


# ---------------------------------------------------------------------------
# Beveiliging: één gedeeld wachtwoord voor alles
# ---------------------------------------------------------------------------
@app.before_request
def vereis_login():
    if request.endpoint == "login":
        return None
    if not session.get("ingelogd"):
        return redirect(url_for("login"))
    return None


@app.after_request
def geen_cache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------------
# Opmaak
# ---------------------------------------------------------------------------
CSS = """
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{font-family:Arial,sans-serif;max-width:500px;margin:auto;padding:15px;background:#f4f4f4;}
.kaart{background:white;padding:15px;border-radius:10px;margin-bottom:15px;}
input,select{width:100%;padding:12px;margin-top:5px;margin-bottom:12px;box-sizing:border-box;font-size:16px;}
button{font-size:18px;border:none;border-radius:8px;}
button.opslaan{width:100%;padding:16px;background:#0066cc;color:white;}
button.plus{width:100%;padding:12px;background:#e8f1fb;color:#0066cc;font-size:16px;}
button.weg{width:48px;margin-top:5px;margin-bottom:12px;background:#f3d6d6;color:#a00;padding:0;}
.rij{display:flex;gap:8px;align-items:flex-start;}
.rij input{flex:1;}
.stop{border:1px solid #ddd;border-radius:8px;padding:10px;margin:8px 0;background:#fafafa;}
.stop .titel{font-weight:bold;margin-bottom:4px;}
.tijden{display:flex;gap:8px;}
.tijden label{flex:1;font-size:14px;color:#444;}
h1{text-align:center;}
.klein{color:#666;font-size:14px;}
.fout{color:#b00020;margin-bottom:10px;}
a{color:#0066cc;}
.stoprij{margin:3px 0;}
.tijd{color:#555;white-space:nowrap;}
.chip{background:#eef6ee;color:#2a6b2a;font-size:14px;padding:7px 12px;margin:0 6px 8px 0;border-radius:16px;}
#sugg{position:absolute;z-index:50;background:white;border:1px solid #ccc;border-radius:8px;box-shadow:0 4px 12px rgba(0,0,0,.18);display:none;max-height:260px;overflow-y:auto;}
#sugg div{padding:11px 12px;border-bottom:1px solid #eee;font-size:15px;}
#sugg div:last-child{border-bottom:none;}
</style>
"""

LOGIN = (
    """<!DOCTYPE html><html><head><title>Inloggen</title>"""
    + CSS
    + """</head><body>
<h1>🚛 Digitaal Rittenblad</h1>
<form method="post" class="kaart">
  {% if fout %}<div class="fout">{{ fout }}</div>{% endif %}
  Wachtwoord
  <input type="password" name="wachtwoord" autofocus autocomplete="current-password">
  <button class="opslaan" type="submit">🔓 Inloggen</button>
</form>
</body></html>"""
)

MELDING = (
    """<!DOCTYPE html><html><head><title>Rittenblad</title>"""
    + CSS
    + """</head><body>
<h2>{{ titel }}</h2>
<p>{{ tekst }}</p>
<a href="{{ link }}">{{ linktekst }}</a>
</body></html>"""
)

FORMULIER = (
    """<!DOCTYPE html><html><head><title>Digitaal Rittenblad</title>"""
    + CSS
    + """</head><body>
<h1>🚛 Digitaal Rittenblad</h1>

<form method="post" enctype="multipart/form-data">

<div class="kaart">
  Datum
  <input type="date" name="datum" value="{{ vandaag }}">
  Voertuig
  <input type="text" name="voertuig" value="{{ voertuig }}">
  Klant
  <input type="text" name="klant" list="klanten">
  <datalist id="klanten">
    {% for k in klanten %}<option value="{{ k }}">{% endfor %}
  </datalist>
</div>

<div class="kaart">
  <h3>🏠 Vertrek</h3>
  Vertrek depot
  <input type="time" name="vertrek_depot">
  Startadres
  <input type="text" name="startadres" class="adres" autocomplete="off" placeholder="Straat nr, plaats">
</div>

<div class="kaart">
  <h3>📦 Laden</h3>
  <div id="laad-lijst"></div>
  <button type="button" class="plus" onclick="voegToe('laad-lijst','laad','Laadadres')">➕ Laadadres toevoegen</button>
</div>

<div class="kaart">
  <h3>🏁 Lossen</h3>
  <div id="los-lijst"></div>
  <button type="button" class="plus" onclick="voegToe('los-lijst','los','Losadres')">➕ Losadres toevoegen</button>
</div>

<div class="kaart">
  <h3>🏠 Terug</h3>
  Aankomst depot
  <input type="time" name="aankomst_depot">
  KM vertrek
  <input type="number" name="km_vertrek" inputmode="numeric">
  KM aankomst
  <input type="number" name="km_aankomst" inputmode="numeric">
</div>

<h3>📸 Foto</h3>
<input type="file" name="foto" accept="image/*" capture="environment">

<button class="opslaan" type="submit">💾 Rit opslaan</button>
</form>

<p><a href="/ritten">📋 Bekijk ritten</a></p>
<p><a href="/excel" target="_blank">📊 Excel downloaden</a></p>
<p class="klein"><a href="/uitloggen">Uitloggen</a></p>

<script>
function hernummer(lijstId, label) {
  var stops = document.getElementById(lijstId).children;
  for (var i = 0; i < stops.length; i++) {
    stops[i].querySelector(".titel").textContent = label + " " + (i + 1);
  }
}

// Knoppen "Zelfde als laadadres N" onder elk losadres
function laadAdressen() {
  var velden = document.querySelectorAll('#laad-lijst input[name="laad_adres"]');
  return Array.prototype.map.call(velden, function (v) { return v.value.trim(); });
}

function ververKopieKnoppen() {
  var adressen = laadAdressen();
  document.querySelectorAll("#los-lijst .kopie").forEach(function (box) {
    var veld = box.parentNode.querySelector('input[name="los_adres"]');
    box.innerHTML = "";
    adressen.forEach(function (adres, i) {
      if (!adres) { return; }
      var b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.textContent = "📋 Zelfde als laadadres " + (i + 1);
      b.onclick = function () { veld.value = adres; };
      box.appendChild(b);
    });
  });
}

function voegToe(lijstId, prefix, label) {
  var lijst = document.getElementById(lijstId);
  var stop = document.createElement("div");
  stop.className = "stop";

  var titel = document.createElement("div");
  titel.className = "titel";
  stop.appendChild(titel);

  var rij = document.createElement("div");
  rij.className = "rij";
  var adres = document.createElement("input");
  adres.type = "text";
  adres.name = prefix + "_adres";
  adres.className = "adres";
  adres.placeholder = "Straat nr, plaats";
  adres.setAttribute("autocomplete", "off");
  rij.appendChild(adres);

  // Eerste adres kan niet verwijderd worden; extra adressen wel
  if (lijst.children.length > 0) {
    var weg = document.createElement("button");
    weg.type = "button";
    weg.className = "weg";
    weg.textContent = "✕";
    weg.onclick = function () {
      stop.remove();
      hernummer(lijstId, label);
      ververKopieKnoppen();
    };
    rij.appendChild(weg);
  }
  stop.appendChild(rij);

  if (prefix === "los") {
    var kopie = document.createElement("div");
    kopie.className = "kopie";
    stop.appendChild(kopie);
  }

  var tijden = document.createElement("div");
  tijden.className = "tijden";
  [["aankomst", "Aankomst"], ["vertrek", "Vertrek"]].forEach(function (t) {
    var l = document.createElement("label");
    l.textContent = t[1];
    var i = document.createElement("input");
    i.type = "time";
    i.name = prefix + "_" + t[0];
    l.appendChild(i);
    tijden.appendChild(l);
  });
  stop.appendChild(tijden);

  lijst.appendChild(stop);
  hernummer(lijstId, label);
  ververKopieKnoppen();
  if (lijst.children.length > 1) { adres.focus(); }
}

// Adressuggesties tijdens het typen (OpenStreetMap/Photon, geen account of sleutel nodig)
var sugg = document.createElement("div");
sugg.id = "sugg";
document.body.appendChild(sugg);
var suggTimer = null;
var suggAanvraag = 0;

function verbergSugg() {
  sugg.style.display = "none";
  sugg.innerHTML = "";
}

function toonSugg(veld, items) {
  sugg.innerHTML = "";
  if (!items.length) { verbergSugg(); return; }
  items.forEach(function (tekst) {
    var d = document.createElement("div");
    d.textContent = tekst;
    d.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      veld.value = tekst;
      verbergSugg();
      if (veld.name === "laad_adres") { ververKopieKnoppen(); }
    });
    sugg.appendChild(d);
  });
  var r = veld.getBoundingClientRect();
  sugg.style.left = (r.left + window.scrollX) + "px";
  sugg.style.top = (r.bottom + window.scrollY - 8) + "px";
  sugg.style.width = r.width + "px";
  sugg.style.display = "block";
}

function adresTekst(p) {
  var delen = [];
  if (p.name && p.name !== p.street) { delen.push(p.name); }
  if (p.street) { delen.push(p.street + (p.housenumber ? " " + p.housenumber : "")); }
  var plaats = [p.postcode, p.city || p.town || p.village || p.county].filter(Boolean).join(" ");
  if (plaats) { delen.push(plaats); }
  if (p.country) { delen.push(p.country); }
  return delen.join(", ");
}

function zoekAdres(veld) {
  var q = veld.value.trim();
  if (q.length < 3) { verbergSugg(); return; }
  var nr = ++suggAanvraag;
  fetch("https://photon.komoot.io/api/?limit=6&lat=51.2&lon=5.1&q=" + encodeURIComponent(q))
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (nr !== suggAanvraag || document.activeElement !== veld) { return; }
      var gezien = {};
      var items = [];
      (data.features || []).forEach(function (f) {
        var t = adresTekst(f.properties || {});
        if (t && !gezien[t]) { gezien[t] = true; items.push(t); }
      });
      toonSugg(veld, items);
    })
    .catch(function () { /* geen internet of dienst niet bereikbaar: gewoon zelf typen */ });
}

document.addEventListener("input", function (e) {
  var t = e.target;
  if (t.name === "laad_adres") { ververKopieKnoppen(); }
  if (t.classList && t.classList.contains("adres")) {
    clearTimeout(suggTimer);
    suggTimer = setTimeout(function () { zoekAdres(t); }, 350);
  }
});

document.addEventListener("focusout", function (e) {
  if (e.target.classList && e.target.classList.contains("adres")) {
    setTimeout(verbergSugg, 150);
  }
});

voegToe("laad-lijst", "laad", "Laadadres");
voegToe("los-lijst", "los", "Losadres");
</script>
</body></html>"""
)

RITTEN = (
    """<!DOCTYPE html><html><head><title>Overzicht ritten</title>"""
    + CSS
    + """</head><body>
<h1>Overzicht ritten</h1>
{% macro stoplijst(titel, stops) %}
  {% if stops %}
  <div><b>{{ titel }}</b>
    {% for s in stops %}
    <div class="stoprij">• {% if s.kaart %}<a href="{{ s.kaart }}" target="_blank" rel="noopener">{{ s.adres }}</a>{% else %}(geen adres){% endif %}
      {% if s.tijd %}<span class="tijd">({{ s.tijd }})</span>{% endif %}</div>
    {% endfor %}
  </div>
  {% endif %}
{% endmacro %}
{% for r in ritten %}
<div class="kaart">
  <b>{{ r.datum }}</b> · {{ r.voertuig }}{% if r.klant %} · {{ r.klant }}{% endif %}
  {% if r.depot %}<div class="klein">🏠 Depot {{ r.depot }}{% if r.duur %} · ⏱️ {{ r.duur }}{% endif %}</div>{% endif %}
  {% if r.start %}<div class="klein">🏠 Start: <a href="{{ r.start_kaart }}" target="_blank" rel="noopener">{{ r.start }}</a></div>{% endif %}
  {{ stoplijst("📦 Laden", r.laden) }}
  {{ stoplijst("🏁 Lossen", r.lossen) }}
  {% if r.gereden is not none %}<div class="klein">🛣️ {{ r.gereden }} km</div>{% endif %}
  {% if r.foto %}<p><img src="{{ url_for('foto', naam=r.foto) }}" width="250" loading="lazy"></p>{% endif %}
</div>
{% else %}
<p>Nog geen ritten opgeslagen.</p>
{% endfor %}
<a href="/">← Terug</a>
</body></html>"""
)


def melding(titel, tekst, link="/", linktekst="← Terug", status=200):
    html = render_template_string(
        MELDING, titel=titel, tekst=tekst, link=link, linktekst=linktekst
    )
    return html, status


def maps_url(adres):
    """Link die het adres opent in Google Maps (app op de telefoon)."""
    return "https://www.google.com/maps/search/?api=1&query=" + quote(adres) if adres else ""


def _getal(waarde):
    try:
        return int(str(waarde).strip())
    except (TypeError, ValueError):
        return None


def _stops_uit_formulier(prefix, soort):
    """Leest de herhaalde velden <prefix>_adres/_aankomst/_vertrek als lijst van stops."""
    f = request.form
    adressen = f.getlist(prefix + "_adres")
    aankomsten = f.getlist(prefix + "_aankomst")
    vertrekken = f.getlist(prefix + "_vertrek")
    stops = []
    for i, adres in enumerate(adressen):
        adres = adres.strip()
        aankomst = aankomsten[i].strip() if i < len(aankomsten) else ""
        vertrek = vertrekken[i].strip() if i < len(vertrekken) else ""
        if adres or aankomst or vertrek:  # volledig lege regels overslaan
            stops.append(
                {"type": soort, "adres": adres, "aankomst": aankomst, "vertrek": vertrek}
            )
    return stops


def _eerste(stops, veld):
    return next((s[veld] for s in stops if s[veld]), "")


def _laatste(stops, veld):
    return next((s[veld] for s in reversed(stops) if s[veld]), "")


def _tijd_tekst(aankomst, vertrek):
    if aankomst and vertrek:
        return f"{aankomst} → {vertrek}"
    if aankomst:
        return f"aankomst {aankomst}"
    if vertrek:
        return f"vertrek {vertrek}"
    return ""


def _duur(van, tot):
    try:
        t1 = datetime.strptime(van, "%H:%M")
        t2 = datetime.strptime(tot, "%H:%M")
    except (TypeError, ValueError):
        return ""
    minuten = int((t2 - t1).total_seconds() // 60)
    if minuten < 0:  # rit over middernacht
        minuten += 24 * 60
    return f"{minuten // 60}u {minuten % 60:02d}m"


# ---------------------------------------------------------------------------
# Pagina's
# ---------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    fout = None
    if request.method == "POST":
        if not APP_PASSWORD:
            fout = "Er is nog geen wachtwoord ingesteld op de server (APP_PASSWORD)."
        else:
            ingevuld = request.form.get("wachtwoord", "")
            if hmac.compare_digest(ingevuld.encode(), APP_PASSWORD.encode()):
                session.clear()
                session["ingelogd"] = True
                session.permanent = True
                return redirect(url_for("home"))
            time.sleep(1)  # remt het uitproberen van wachtwoorden
            fout = "Onjuist wachtwoord."
    return render_template_string(LOGIN, fout=fout)


@app.route("/uitloggen")
def uitloggen():
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        f = request.form

        km_vertrek = _getal(f.get("km_vertrek"))
        km_aankomst = _getal(f.get("km_aankomst"))
        if km_vertrek is not None and km_aankomst is not None and km_aankomst < km_vertrek:
            return melding(
                "⚠️ Controleer de kilometers",
                "KM aankomst is lager dan KM vertrek. Ga terug en pas het aan.",
                link="javascript:history.back()",
                linktekst="← Terug naar het formulier",
                status=400,
            )

        bestandsnaam = ""
        foto = request.files.get("foto")
        if foto and foto.filename:
            ext = os.path.splitext(foto.filename)[1].lower()
            if ext not in TOEGESTANE_FOTOS:
                return melding(
                    "⚠️ Dit fotoformaat wordt niet ondersteund",
                    "Gebruik een JPG-, PNG-, WEBP- of HEIC-foto.",
                    link="javascript:history.back()",
                    linktekst="← Terug naar het formulier",
                    status=400,
                )
            bestandsnaam = uuid.uuid4().hex + ext  # unieke naam: geen overschrijven
            foto.save(os.path.join(UPLOAD_DIR, bestandsnaam))

        laden = _stops_uit_formulier("laad", "laden")
        lossen = _stops_uit_formulier("los", "lossen")

        with closing(db()) as conn:
            cur = conn.execute(
                """
                INSERT INTO ritten (
                    datum, voertuig, klant,
                    vertrek_depot, aankomst_laden, vertrek_laden,
                    aankomst_lossen, vertrek_lossen, aankomst_depot,
                    startadres, laadadres, losadres,
                    km_vertrek, km_aankomst, foto
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.get("datum", ""),
                    f.get("voertuig", ""),
                    f.get("klant", ""),
                    f.get("vertrek_depot", ""),
                    # samenvatting: eerste aankomst en laatste vertrek per soort
                    _eerste(laden, "aankomst"),
                    _laatste(laden, "vertrek"),
                    _eerste(lossen, "aankomst"),
                    _laatste(lossen, "vertrek"),
                    f.get("aankomst_depot", ""),
                    f.get("startadres", ""),
                    SCHEIDING.join(s["adres"] for s in laden if s["adres"]),
                    SCHEIDING.join(s["adres"] for s in lossen if s["adres"]),
                    km_vertrek,
                    km_aankomst,
                    bestandsnaam,
                ),
            )
            rit_id = cur.lastrowid
            for soort_lijst in (laden, lossen):
                for volgorde, s in enumerate(soort_lijst, start=1):
                    conn.execute(
                        "INSERT INTO stops (rit_id, type, volgorde, adres, aankomst, vertrek)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (rit_id, s["type"], volgorde, s["adres"], s["aankomst"], s["vertrek"]),
                    )
            conn.commit()

        return melding("✅ Rit opgeslagen", "", link="/", linktekst="Nieuwe rit")

    return render_template_string(
        FORMULIER,
        vandaag=date.today().isoformat(),
        voertuig=STANDAARD_VOERTUIG,
        klanten=KLANTEN,
    )


@app.route("/ritten")
def ritten():
    with closing(db()) as conn:
        rijen = conn.execute("SELECT * FROM ritten ORDER BY id DESC LIMIT 200").fetchall()
        ids = [r["id"] for r in rijen]
        stops_per_rit = {}
        if ids:
            vraagtekens = ",".join("?" * len(ids))
            for s in conn.execute(
                f"SELECT * FROM stops WHERE rit_id IN ({vraagtekens}) ORDER BY type, volgorde",
                ids,
            ):
                stops_per_rit.setdefault((s["rit_id"], s["type"]), []).append(
                    {
                        "adres": s["adres"],
                        "kaart": maps_url(s["adres"]),
                        "tijd": _tijd_tekst(s["aankomst"], s["vertrek"]),
                    }
                )

    def oude_stops(tekst, aankomst, vertrek):
        # Ritten van vóór de stops-tabel: adressen uit de samengevoegde kolom
        adressen = [a for a in (tekst or "").split(SCHEIDING) if a]
        tijd = _tijd_tekst(aankomst, vertrek)
        return [
            {"adres": a, "kaart": maps_url(a), "tijd": tijd if len(adressen) == 1 else ""}
            for a in adressen
        ]

    lijst = []
    for r in rijen:
        gereden = None
        if r["km_vertrek"] is not None and r["km_aankomst"] is not None:
            gereden = r["km_aankomst"] - r["km_vertrek"]
        laden = stops_per_rit.get((r["id"], "laden")) or oude_stops(
            r["laadadres"], r["aankomst_laden"], r["vertrek_laden"]
        )
        lossen = stops_per_rit.get((r["id"], "lossen")) or oude_stops(
            r["losadres"], r["aankomst_lossen"], r["vertrek_lossen"]
        )
        depot = _tijd_tekst(r["vertrek_depot"], r["aankomst_depot"])
        lijst.append(
            {
                "datum": r["datum"],
                "voertuig": r["voertuig"],
                "klant": r["klant"],
                "depot": depot,
                "start": r["startadres"],
                "start_kaart": maps_url(r["startadres"]),
                "duur": _duur(r["vertrek_depot"], r["aankomst_depot"]),
                "laden": laden,
                "lossen": lossen,
                "gereden": gereden,
                "foto": r["foto"],
            }
        )
    return render_template_string(RITTEN, ritten=lijst)


@app.route("/foto/<path:naam>")
def foto(naam):
    # Foto's staan achter de login; oude foto's (eerste versie) blijven ook zichtbaar
    if os.path.exists(os.path.join(UPLOAD_DIR, naam)):
        return send_from_directory(UPLOAD_DIR, naam)
    return send_from_directory(OUDE_UPLOAD_DIR, naam)


@app.route("/excel")
def excel():
    conn = sqlite3.connect(DB_PATH)
    try:
        ritten_df = pd.read_sql_query("SELECT * FROM ritten ORDER BY id", conn)
        stops_df = pd.read_sql_query(
            """
            SELECT s.rit_id, r.datum, r.voertuig, r.klant,
                   s.type, s.volgorde, s.adres, s.aankomst, s.vertrek
            FROM stops s JOIN ritten r ON r.id = s.rit_id
            ORDER BY s.rit_id, s.type, s.volgorde
            """,
            conn,
        )
    finally:
        conn.close()

    stops_df["google_maps"] = stops_df["adres"].apply(lambda a: maps_url(a) if a else "")

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        ritten_df.to_excel(writer, sheet_name="Ritten", index=False)
        stops_df.to_excel(writer, sheet_name="Stops", index=False)
    buffer.seek(0)
    return send_file(
        buffer,
        as_attachment=True,
        download_name="ritten.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
