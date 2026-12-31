"""FastAPI-Backend für den Transkribor-Editor (Stufe 1)."""
import errno
import glob
import hashlib
import io
import json
import os
import shutil
import sys
import threading
import time
import uuid
import zipfile
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from urllib.parse import urlparse

from av.error import FFmpegError
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, StrictInt, TypeAdapter, ValidationError

from . import auth
# `as _correct` ist PFLICHT, nicht Stil: weiter unten steht `def correct(project)` (der
# Endpunkt). Ein unaliasiertes `from . import correct` wuerde davon ueberschrieben, und
# `correct.diarize_enabled()` liefe erst zur REQUEST-Zeit in einen AttributeError — kein
# Fehler beim Import, kein roter Test beim Start, ein 500er im Betrieb. Nicht "aufraeumen".
#
# Was dieser Import NEU aufmacht: `correct.py` wurde bisher NUR im Subprozess geladen — ein
# Import- oder Syntaxfehler dort kostete einen fehlgeschlagenen Korrekturjob. Jetzt haengt der
# SERVERSTART daran (Editor, Upload, Einstellungen inklusive). Gemessen und deshalb vertretbar:
# 8,2 ms marginal (llm/paths/settings/edit_model/render_md sind ohnehin geladen), kein Faden,
# kein Dateizugriff beim Import. Eine Falle bleibt: `CLAUDE_PARALLEL` liest
# `TRANSKRIBOR_PARALLEL` beim Import, also VOR `settings.load_env()` weiter unten — der Wert
# wird im Serverprozess nirgends benutzt, wer ihn hier je liest, liest an der `.env` vorbei.
from . import correct as _correct
from . import device
from . import diarize as _diarize
from . import nemotron_setup
from . import fehlerberichte
from . import fetch as fetch_mod
from . import jobs
from . import llm
from . import paths
from . import projekt as _projekt
from . import settings
from . import sperre
from . import sprachen as _sprachen
from . import ytdlp_update
from . import waveform
from .edit_model import build_edit_doc
from .render_md import render_md
from .render_srt import render_srt

# `as _transcribe` aus demselben Grund wie `correct as _correct` oben: weiter unten
# steht `def transcribe(project)` (der Endpunkt), ein blanker `import transcribe`
# wuerde davon still ueberschrieben. Der Aufruf hier ist nur ein sys.modules-Treffer:
# fetch_mod laedt das Modul ohnehin (fetch.py importiert es am Kopf), und
# transcribe.py importiert am Kopf nur stdlib — es gibt also nichts neu zu laden.
# Gebraucht wird `_autocorrect_an`, die EINE Quelle des Kill-Switches (#441):
# Server und Lauf sehen dieselbe Variable.
import transcribe as _transcribe

# Vor allem anderen: die .env kann TRANSKRIBOR_PROJEKTE & Co. setzen, und die liest
# jeder folgende Zugriff aus os.environ. Frueher taten das die Launcher (webtool.ps1,
# electron/backend.js) — damit sah ein von Hand gestartetes uvicorn die Datei nie.
for _name in settings.load_env():
    print(f"[.env] {_name}", flush=True)


# Der zuletzt gestartete Aufraeumfaden — nur damit ein Test ihn abwarten kann. Die
# `client`-Fixture wartet im Teardown ausschliesslich auf ytdlps Faden; ein zweiter, der noch
# laeuft, waere sonst nicht einholbar.
_weg_faden: "threading.Thread | None" = None


def _weg_aufraeumen_starten() -> "threading.Thread":
    """Den `.weg`-Aufraeumlauf im Hintergrund anstossen (#459).

    EIGENER Faden, nicht `ytdlp_update.starte_hintergrund`: das ist keine wiederverwendbare
    Hausform, sondern ytdlps eigene Zustandsmaschine (`_lauf`, `_lauf_sperre`, ein
    `finally`-Vertrag). Der Lifespan-Kommentar sagt selbst „Im Faden laeuft nur das pip".

    DIE WURZEL WIRD HIER AUFGELOEST, vor dem Start — nicht im Faden. `paths.projekte_root()`
    liest `os.environ` bei jedem Aufruf; ein Faden, der einen `monkeypatch`-Teardown ueberlebt,
    sähe sonst die ECHTE Projektwurzel und loeschte darin. Das war der schwerste Befund des
    kalten Plan-Reviews.

    WARUM UEBERHAUPT EIN FADEN, obwohl es billig ist — und die Zahl dazu ist NACHFAHRBAR,
    nicht behauptet: `scripts/weg_benchmark.py` baut 300 Projekte mit 3605 Dateien und misst
    GENAU DIESE Funktion. Auf dieser Maschine (Py 3.13.15, win32, warme lokale Platte,
    Median aus drei Laeufen): **36 ms**, wenn nichts wegzuraeumen ist, **139 ms** im
    schlechtesten Fall mit 605 Loeschungen in einem Durchgang.

    Der Normalfall ist der Alltag — ein Start findet in aller Regel null Reste —, und er
    liegt unter `list_projects` mit seinen 50-115 ms, das bei JEDEM Poll laeuft.

    ZUR HERKUNFT DIESER ZEILE, weil sie eine Lehre traegt: hier standen zuerst 31 ms,
    gemessen an einem NACHBAU aus der Planphase. Der Plan hatte die Nachmessung gegen die
    echte Funktion ausdruecklich zugesagt; sie unterblieb. Aufgefallen ist es dem
    Bot-Vorabcheck „Behauptung oder Messung", nicht dem Autor. Die alte Zahl war fuer den
    Normalfall sogar richtig — der schlechteste Fall, das Vierfache, stand nirgends. Darum
    liegt die Messung jetzt als Skript im Repo: eine Zahl im Kommentar ohne Skript daneben
    driftet unsichtbar (#463).

    Alles auf einer warmen lokalen Platte. `TRANSKRIBOR_PROJEKTE` darf aber auf eine Netzfreigabe zeigen (dieselbe Annahme,
    die `sperre.py` bei `O_NONBLOCK` traegt), und dort ist dieselbe Schleife um
    Groessenordnungen teurer. Ein Startpfad, der auf ein Netz wartet, ist genau der Fehler,
    den `beim_start` schon einmal gemacht hat.

    Der Faden ist `daemon=True`: stirbt er beim Interpreter-Ende mittendrin, bleibt nichts
    Halbes zurueck — er loescht nur, `os.remove` ist je Datei atomar, und was uebrig ist, holt
    der naechste Start.
    """
    global _weg_faden
    root = paths.projekte_root()

    def lauf() -> None:
        # Der Rumpf faengt ALLES, und das ist die Bedingung dafuer, dass er hier stehen darf:
        # ein Wurf im Daemon-Faden endet als Traceback ohne Adressaten, und der Rest des
        # Durchgangs — alle weiteren Projekte dieses Starts — faellt still aus. `os.scandir`
        # kann auf einer Netzfreigabe werfen, und `_weg_alter` bekommt seinen Namen vom
        # Dateisystem, nicht von uns. Dieselbe Regel wie `beim_start()`: ein kaputter
        # Nebenlauf laesst den Server trotzdem hochkommen.
        try:
            n = _weg_reste_aufraeumen(root)
        except Exception as e:                                    # noqa: BLE001 — siehe oben
            print(f"[aufraeumen] uebersprungen ({type(e).__name__}: {e})", flush=True)
            return
        if n:
            print(f"[aufraeumen] {n} liegengebliebene Datei(en) aus abgebrochenen "
                  f"Loeschvorgaengen entfernt", flush=True)

    # DER START SELBST GEHOERT IN DEN try, nicht nur der Rumpf — und das ist ein
    # Bot-Befund (Major), keine Vorsicht. Der `try` in `lauf()` deckt den RUMPF; ein
    # `threading.Thread(...).start()` kann selbst werfen (`RuntimeError: can't start new
    # thread`), und dieser Aufruf steht im Lifespan VOR dem `yield`: der Server kaeme dann
    # gar nicht erst hoch — wegen reiner Aufraeumarbeit. Genau die Klasse, die
    # `ytdlp_update.starte_hintergrund` eine Datei weiter schon ausbuchstabiert
    # („die Kosten des Fehlers, nicht seine Wahrscheinlichkeit"); dort wird der Wurf
    # weitergereicht, weil ein Endpunkt ihn melden soll, hier geschluckt, weil niemand auf
    # das Ergebnis wartet.
    #
    # Der Riegel sitzt HIER und nicht am Aufrufort: die Zusage „ein kaputter Nebenlauf
    # laesst den Server trotzdem hochkommen" steht im Docstring DIESER Funktion, also muss
    # sie an ihrer Grenze halten — sonst traegt sie nur der eine Aufrufer, der daran
    # gedacht hat. Dieselbe Regel wie bei `sperre`: eine Wache wirkt nur, wenn sie nicht
    # jeder Aufrufer neu setzen muss.
    #
    # `_weg_faden` bleibt None, wenn der Start scheitert — das Feld heisst „ein Faden, der
    # LAEUFT", und ein nie gestartetes Thread-Objekt darin liesse den Verdrahtungstest
    # gruen fuer einen Durchgang, den es nicht gibt.
    faden = threading.Thread(target=lauf, name="weg-reste", daemon=True)
    try:
        faden.start()
    except Exception as e:                                        # noqa: BLE001 — siehe oben
        # NICHT `BaseException`: ein `KeyboardInterrupt` waehrend des Starts ist eine
        # Abbruchentscheidung und gehoert weitergereicht, kein Aufraeumfehler.
        print(f"[aufraeumen] nicht angestossen ({type(e).__name__}: {e})", flush=True)
        _weg_faden = None
        return None
    _weg_faden = faden
    return _weg_faden


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # #530b: Opt-in-Fehlerberichte — VOR allem anderen, damit auch Ausnahmen in den folgenden
    # Startschritten ankommen. Vertrag wie beim_start: wirft nie; ohne alle drei Env-Variablen
    # (DSN, Fassung, Schalterpfad — reicht die Electron-Huelle durch) ist es ein no-op.
    fehlerberichte.init()
    # #253: die faellige yt-dlp-Kalenderpruefung gehoert HIERHER, nicht vor jeden URL-Import.
    # Dort (`fetch._hole_yt_dlp()`) lag sie zwischen „Adresse eingefuegt" und „Download
    # beginnt" und kostete den Wartenden bis zu 120 s pip.
    #
    # **Im Faden laeuft nur das pip.** `auto_an()` und `faellig()` laufen HIER, auf dem
    # Event-Loop, vor dem `yield` — gemessen 54,7 ms kalt, danach ~6 ms (zwei
    # Metadaten-Zugriffe von der Platte). Folgenlos, aber „laeuft im Faden" waere eine
    # Behauptung, die der Kontrollfluss nicht deckt; wer hier ein drittes Tor dazunimmt,
    # misst wieder.
    #
    # `beim_start()` wirft nie — Bedingung dafuer, dass das hier stehen darf: ein kaputter
    # Selbstaktualisierer laesst den Server trotzdem hochkommen.
    if ytdlp_update.beim_start():
        print("[ytdlp] Kalenderpruefung faellig — aktualisiere im Hintergrund", flush=True)
    if settings.load()["diarization_model"] == "nemotron3":
        nemotron_setup.starten()
    _weg_aufraeumen_starten()
    yield
    # Beim Herunterfahren die Kinder mitnehmen. Die Desktop-App schickt dem Server beim
    # Beenden ein SIGTERM — das erreicht auf POSIX nur uvicorn, whisper/claude sitzen in
    # eigenen Sitzungen und blieben sonst als Waisen mit belegter GPU zurueck.
    for jid in jobs.cancel_all():
        print(f"[shutdown] Job {jid} abgebrochen", flush=True)
    # #224: laeuft die Selbstaktualisierung noch, ueberlebt ihr pip-Kind uns (POSIX: SIGTERM
    # erreicht nur uvicorn) — der `daemon=True`-Faden stirbt dabei ohne sein `finally`.
    # Nach `cancel_all()`, weil die Jobs die GPU halten und das die dringendere Aufraeumarbeit
    # ist; auf einen Wurf kommt es dabei nicht an (`beim_ende()` ist best effort).
    #
    # Die Zeile sagt, was BEKANNT ist, nicht was vermutet wird: `True` heisst „der eigene Lauf
    # war noch als laufend vermerkt", nicht „pip laeuft in dieser Sekunde" — der Faden kann
    # schon in `_merken()` stehen.
    if ytdlp_update.beim_ende():
        print("[ytdlp] Selbstaktualisierung lief noch — Sperre bleibt, bis die Frist sie "
              "freigibt", flush=True)
    if nemotron_setup.beim_ende():
        print("[nemotron] Paketinstallation lief noch — Sperre bleibt bis zur Frist", flush=True)


app = FastAPI(title="Transkribor Editor", lifespan=_lifespan)

# Trust-Boundary Browser. Der Server hoert nur auf 127.0.0.1 — aus dem Netz ist er nicht
# erreichbar. Aber JEDE Seite, die der Nutzer im Browser offen hat, darf ihm "simple"
# Cross-Origin-Requests schicken: multipart-Upload und POST ohne Body loesen keinen
# Preflight aus. Ohne diese Pruefung koennte eine besuchte Fremdseite Audio in ein Projekt
# legen (upload_audio legt den Ordner sogar an) und GPU-Jobs starten. Lesen kann sie die
# Antwort nie — es gibt keine CORS-Header —, es geht ausschliesslich um Schreibzugriffe.
#
# Warum der Origin-Header reicht: der Browser setzt ihn selbst, eine Seite kann ihn nicht
# faelschen. Same-Origin-Aufrufe des eigenen Frontends tragen einen Loopback-Origin (oder
# bei GET gar keinen), der Vite-Dev-Server auf :5173 ebenfalls — beide bleiben nutzbar.
# Nicht-Browser-Aufrufe (curl, die Tests) schicken keinen Origin und laufen unveraendert.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@app.middleware("http")
async def _nur_lokale_herkunft(request: Request, call_next):
    origin = request.headers.get("origin")
    # "null" (sandboxed iframe, file://) hat keinen Hostnamen -> faellt korrekt durch.
    if origin and (urlparse(origin).hostname or "").lower() not in _LOOPBACK_HOSTS:
        return JSONResponse({"detail": "fremde Herkunft"}, status_code=403)
    return await call_next(request)


AUDIO_EXT = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".mp4")
MAX_FETCH_URLS = 20
# Je Whisper-Stufe einmal pro Serverlauf ermittelt: der torch-Import kostet Sekunden,
# und die Antwort aendert sich zur Laufzeit nicht — eine neue GPU erfordert ohnehin einen
# Neustart. Ein Wechsel der Stufe kann die Engine wechseln (device.asr_engine), darum
# ein dict statt eines einzelnen Werts.
_HARDWARE = {}


def _bases(project: str):
    return paths.transcript_bases(project)


def _audio_bases(project: str) -> set:
    """Basisnamen der Audiodateien. Damit sind Dateien im Workspace schon nach dem
    Upload/Download sichtbar — nicht erst, wenn Whisper die Roh-JSON geschrieben hat."""
    adir = paths.audio_dir(project)
    if not os.path.isdir(adir):
        return set()
    return {os.path.splitext(f)[0] for f in os.listdir(adir) if f.lower().endswith(AUDIO_EXT)}


def find_audio(project: str, base: str):
    adir = paths.audio_dir(project)
    for ext in AUDIO_EXT:
        cand = os.path.join(adir, base + ext)
        if os.path.exists(cand):
            return cand
    return None


def _raw_path(project, base):
    return os.path.join(paths.transkripte_dir(project), base + ".json")


def _edit_path(project, base):
    return os.path.join(paths.transkripte_dir(project), base + ".edit.json")


def _md_path(project, base):
    return os.path.join(paths.transkripte_dir(project), base + ".md")


def _dateistand(pfad: str) -> str:
    """Zustand der Datei als Zeichenkette — die Grundlage des optimistischen Sperrens (#160).

    Aus dem DATEIZUSTAND, nicht aus einem Merker im Serverprozess: die `edit.json` hat drei
    Schreiber, und einer davon (`correct.cmd_apply`) laeuft in einem EIGENEN PROZESS. Ein
    prozessinterner Zaehler bekaeme dessen Schreibvorgang nie zu sehen — er ist aber genau
    der, gegen den hier gesperrt wird.

    **`st_ino` traegt die Eindeutigkeit, nicht die Zeit — und das ist gemessen.** `_ns` ist die
    Breite des FELDES, nicht die Aufloesung des Dateisystems: ueber `paths.atomic_write` auf
    NTFS liegt der kleinste beobachtete Schritt bei rund einer Millisekunde. In 400 dicht
    aufeinanderfolgenden Schreibvorgaengen gleicher Groesse ergaben `mtime_ns`+`size`
    **237 Kollisionen**, mit `st_ino` **null**. Der Dateiindex ist exakt, weil beide Schreiber
    ueber `os.replace` einer Temp-Datei gehen (`paths.atomic_write`, `correct.cmd_apply`) —
    jeder Schreibvorgang bringt also einen neuen Index mit. Er kostet nichts: derselbe
    `os.stat`.

    `st_mtime_ns` und `st_size` bleiben daneben stehen. Sie erkennen den Fall, in dem ein
    Dateisystem Indizes wiederverwendet (POSIX vergibt frei gewordene Inodes neu), und
    `st_mtime` allein waere ohnehin zu grob — an der Sekunden-Aufloesung scheitert Pythons
    eigene .pyc-Invalidierung, der Vorfall steht in der Wurzel-CLAUDE.md.

    **Die leere Zeichenkette heisst „die Datei gibt es nicht" und ist eine ECHTE Erwartung,
    kein „egal".** Sie deckt den Fall, in dem der Korrekturlauf die `edit.json` erst ANLEGT,
    waehrend der Editor sie noch nicht kannte — ohne das bliebe genau die Haelfte von #160
    offen (jede frisch transkribierte Datei). „Egal" ist das FEHLEN des Schluessels, siehe
    `save_file`.

    **Nur `FileNotFoundError` faellt auf `""` zurueck, jeder andere `OSError` fliegt weiter.**
    `except OSError` deckte auch `PermissionError`, `EIO` und einen zu langen Pfad — und machte
    daraus „die Datei gibt es nicht". Damit kippte die Sperre in die falsche Richtung: haelt
    ein Client `""` und ist die vorhandene Datei gerade nicht abfragbar, vergleicht `save_file`
    `"" != ""`, findet keine Abweichung und schreibt darueber. „Nicht ermittelbar" wuerde zu
    „nicht geschuetzt" — genau die Rueckfallrichtung, die bei einer Schutzflagge nie gelten
    darf (dieselbe Regel wie `_is_human_edited`: wer die Zusage nicht LESEN kann, darf sie
    nicht ueberschreiben).

    Der Preis ist benannt: ein Virenscanner-Handle auf der `edit.json` macht Laden und
    Speichern zu einem 500 statt zu einem stillen Verlust. Ein Editor, der sagt „ich kann
    gerade nicht", ist besser als einer, der eine Korrektur wegwirft.
    """
    try:
        st = os.stat(pfad)
    except FileNotFoundError:
        return ""
    return f"{st.st_mtime_ns}-{st.st_size}-{st.st_ino}"


def _srt_path(project, base):
    return os.path.join(paths.transkripte_dir(project), base + ".srt")


def _validate(project: str, *bases: str) -> None:
    try:
        paths.safe_name(project)
        for base in bases:
            paths.safe_aufnahmename(base)
    except ValueError:
        raise HTTPException(status_code=400, detail="ungültiger Name")


def _sicherer_projektname(roh: str) -> str:
    """Namensraum-Riegel als 400 (K1 Glied 1, #416): ein Projektname, der einer
    Protokoll-Marke gleicht ([active], [done], [scope], [scope+], [fetch]) oder
    eckige Klammern trägt, macht Job-Zeilen für die Konsumenten mehrdeutig.

    Nur auf ANLEGE-/UMBENENNWEGEN (diese Funktion) — der Lesepfad bleibt bei
    ``_validate``/``safe_name``, sonst sperrte ein Altprojekt ``active`` den
    Nutzer von seinen eigenen Daten aus. Reparaturweg für Altprojekte:
    Umbenennen auf einen sauberen Namen (rename_project prüft nur das Ziel).
    """
    try:
        name = paths.sicherer_projektname(roh)
        if _ist_lifecycle_lock_ordner(name):
            raise ValueError("Projektname ist fuer interne Sperren reserviert")
        return name
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _ist_lifecycle_lock_ordner(name: str, *, eintrag=None, lock_root_stat=None) -> bool:
    """Vergleicht den internen Ordner so, wie Windows Projektnamen aufloest."""
    if name.casefold() == _LIFECYCLE_LOCK_ORDNER.casefold():
        return True
    try:
        if eintrag is not None:
            return lock_root_stat is not None and os.path.samestat(
                eintrag.stat(), lock_root_stat)
        kandidat = paths.project_dir(name)
        lock_root = os.path.join(paths.projekte_root(), _LIFECYCLE_LOCK_ORDNER)
        return os.path.samefile(kandidat, lock_root)
    except FileNotFoundError as e:
        if eintrag is not None:
            return False  # der bereits gelistete Eintrag ist verschwunden
        # `samefile` nennt nicht, WELCHER Pfad fehlt. Fehlt Kandidat oder Lockwurzel
        # wirklich, kann noch kein Alias bestehen; existieren beide, ist die Identitaet
        # wegen eines Rennens unklar und darf nicht als "kein Alias" gelten.
        try:
            os.stat(kandidat)
            os.stat(lock_root)
        except FileNotFoundError:
            return False
        except OSError as prueffehler:
            raise HTTPException(
                status_code=503,
                detail="Interner Projekt-Lockordner kann nicht sicher identifiziert werden",
            ) from prueffehler
        raise HTTPException(
            status_code=503,
            detail="Interner Projekt-Lockordner kann nicht sicher identifiziert werden",
        ) from e
    except (OSError, ValueError) as e:
        raise HTTPException(
            status_code=503,
            detail="Interner Projekt-Lockordner kann nicht sicher identifiziert werden",
        ) from e


def _json_objekt(pfad: str) -> dict:
    """`json.load`, aber ein Nicht-Objekt gilt als kaputt — als `ValueError`.

    Gueltiges JSON ist noch lange kein Dokument: eine Liste kommt durch `json.load` und stirbt
    erst am `.update`/`.get` des Aufrufers — mit `AttributeError`, also glatt an dessen
    Rueckfall vorbei. Gemessen an einer `edit.json` mit `["kein Objekt"]`: `GET …/files/S1`
    lieferte **200 mit der Liste**, und das Umbenennen endete mit **500 NACH dem `os.rename`**.
    Dieselbe Wache wie `correct._load` (#190).
    """
    with open(pfad, encoding="utf-8") as fh:
        daten = json.load(fh)
    if not isinstance(daten, dict):
        raise ValueError(f"{pfad}: JSON-Objekt erwartet, {type(daten).__name__} gelesen")
    return daten


def _ist_unlesbar(pfad: str) -> bool:
    """Liegt dort eine Datei, die sich NICHT als JSON-Objekt lesen laesst?

    Eine fehlende Datei ist nicht „unlesbar", sondern nichts zu retten (`False`) — dieselbe
    Trennung wie beim `FileNotFoundError`-Vorbehalt in `settings.load`.
    """
    if not os.path.exists(pfad):
        return False
    try:
        _json_objekt(pfad)
    except (OSError, ValueError):
        return True
    return False


def load_or_build_doc(project: str, base: str) -> dict:
    epath = _edit_path(project, base)
    geheilt = ""
    # VOR dem Lesen, nicht danach (#160): faellt ein fremder Schreibvorgang dazwischen, ist der
    # Stand damit AELTER als der gelieferte Inhalt — ein spaeterer PUT bekommt 409, obwohl der
    # Client nichts falsch gemacht hat. Andersherum (erst lesen, dann stat) waere der Stand
    # JUENGER als der Inhalt, und derselbe PUT ginge durch: der Client ueberschriebe eine
    # Fassung, die er nie gesehen hat. Von den beiden Fehlern ist die ueberfluessige Rueckfrage
    # der harmlose.
    stand = _dateistand(epath)
    if os.path.exists(epath):
        try:
            return {**_json_objekt(epath), "dateistand": stand}
        except (OSError, ValueError) as e:
            # OSError deckt das Fenster zwischen `os.path.exists` und dem `open`: `_datei_weg`
            # (Loeschen, Neu-Transkribieren) raeumt die edit.json weg, waehrend ein offener
            # Editor pollt. Der Rueckfall unten ist fuer "keine edit.json" ohnehin der
            # richtige Weg — vorher gab genau dieses Rennen 500.
            # ValueError, nicht JSONDecodeError: sind die BYTES nicht als UTF-8 dekodierbar,
            # wirft schon das Lesen im Textmodus einen UnicodeDecodeError — ebenfalls ein
            # ValueError, aber KEIN JSONDecodeError (#190, gemessen). Vorher gab genau diese
            # Datei 500 statt der Selbstheilung, die zwei Zeilen weiter unten steht.
            # Selbstheilung ja, aber nicht STILL (#197): der Nutzer sieht sonst ein sauberes
            # Transkript und haelt es fuer seines — die Korrekturen und Sprechernamen, an
            # denen er gearbeitet hat, fehlen darin schlicht. Das Feld reist mit dem Dokument
            # in den Editor (Hinweis) und mit dem naechsten PUT zurueck, wo es das
            # Beiseitelegen ausloest. `pass` genuegte fuer den Rueckfall, nicht fuer die Zusage.
            geheilt = type(e).__name__
    rpath = _raw_path(project, base)
    if not os.path.exists(rpath):
        raise HTTPException(status_code=404, detail=f"kein Roh-Transkript: {base}")
    try:
        raw = _json_objekt(rpath)
    except (OSError, ValueError) as e:
        # Hier gibt es KEINEN Rueckfall — die Roh-JSON ist die Quelle, aus der die
        # Selbstheilung oben baut. 500 bleibt also 500, aber mit Namen statt als
        # AttributeError-Traceback (`build_edit_doc` auf einer Liste): der Nutzer soll
        # sehen, WELCHE Datei kaputt ist, statt "Internal Server Error" zu lesen.
        raise HTTPException(status_code=500,
                            detail=f"Roh-Transkript unlesbar: {base} "
                                   f"({type(e).__name__})") from None
    audio = find_audio(project, base)
    doc = build_edit_doc(raw, base=base, project=project,
                         audio=os.path.basename(audio) if audio else "")
    if geheilt:
        doc["selbstgeheilt"] = geheilt
    doc["dateistand"] = stand
    return doc


def _projekt_dateien(project: str):
    """Die Dateiliste eines Projekts. Steht nur noch hier — list_projects zaehlt
    seit Task 3 selbst (eigene Basisnamen-Regel), statt sie ueber diese Funktion
    fuer jedes Projekt einzeln aufzubauen."""
    audio = _audio_bases(project)
    return [
        {
            "base": base,
            "has_audio": base in audio,
            "has_raw": os.path.exists(_raw_path(project, base)),
            "has_edit": os.path.exists(_edit_path(project, base)),
            "has_md": os.path.exists(_md_path(project, base)),
        }
        for base in sorted(set(_bases(project)) | audio)
    ]


@app.get("/api/projects")
def list_projects():
    """Nur die Zusammenfassung: die Galerie zeigt zwei Zahlen je Projekt, die
    Dateiliste holt sich, wer sie braucht, ueber /api/projects/{project}.
    Gemessen an 300 Projekten (am gebauten Code, nicht am Entwurf): 310 -> ~50-115 ms
    (streut mit der Rechnerlast), 13691 -> 902 Zugriffe, 394 -> ~30 KB."""
    root = paths.projekte_root()
    out = []
    if not os.path.isdir(root):
        return {"projects": out}
    lock_root = os.path.join(root, _LIFECYCLE_LOCK_ORDNER)
    try:
        lock_root_stat = os.stat(lock_root)
    except FileNotFoundError:
        lock_root_stat = None
    except OSError as e:
        raise HTTPException(
            status_code=503,
            detail="Interner Projekt-Lockordner kann nicht sicher gelesen werden",
        ) from e
    for eintrag in os.scandir(root):
        if not eintrag.is_dir() or _ist_lifecycle_lock_ordner(
                eintrag.name, eintrag=eintrag, lock_root_stat=lock_root_stat):
            continue
        try:
            _validate(eintrag.name)
        except (ValueError, HTTPException):
            continue          # un-nennbaren Ordner ueberspringen, nicht die Liste 500en
        # edit_basen separat sammeln statt fertig direkt hochzuzaehlen: eine verwaiste
        # <base>.edit.json (Rohtranskript geloescht, Editordatei stehengeblieben) darf nicht in
        # fertig zaehlen, ohne auch in dateien mitzuzaehlen -- sonst fertig > dateien, im
        # Widerspruch zu _projekt_dateien (die pruefen has_edit nur fuer tatsaechlich
        # existierende Basen). Erst nach beiden Durchlaeufen die Schnittmenge bilden.
        basen, edit_basen, neuste = set(), set(), 0.0
        try:
            for f in os.scandir(paths.transkripte_dir(eintrag.name)):
                # DirEntry.stat() kommt auf Windows aus dem Verzeichnislisting und
                # kostet keinen zusaetzlichen Zugriff (gemessen: 301 Zugriffe mit wie ohne).
                neuste = max(neuste, f.stat().st_mtime)
                n = f.name
                # spiegelt paths.transcript_bases; auseinanderlaufen faengt
                # test_zusammenfassung_zaehlt_dasselbe_wie_die_dateiliste
                if n.startswith("_") or not n.endswith(".json"):
                    continue
                if n.endswith(".edit.json"):
                    edit_basen.add(n[:-len(".edit.json")])
                    continue
                if n.endswith((".correction.json", ".diar.json")):
                    continue
                basen.add(n[:-len(".json")])
        except FileNotFoundError:
            pass
        try:
            for f in os.scandir(paths.audio_dir(eintrag.name)):
                neuste = max(neuste, f.stat().st_mtime)
                stamm, ext = os.path.splitext(f.name)
                if ext.lower() in AUDIO_EXT:
                    basen.add(stamm)
        except FileNotFoundError:
            pass
        out.append({
            "name": eintrag.name,
            "dateien": len(basen),
            "fertig": len(edit_basen & basen),
            # Ordner-mtime nur als Rueckfall: sie bewegt sich NICHT, wenn eine
            # vorhandene Datei ueberschrieben wird (gemessen) — und genau das tut
            # der Editor. Fuer ein leeres Projekt ist sie aber das Einzige, was es gibt.
            "geaendert": neuste or eintrag.stat().st_mtime,
        })
    aktive_jobs = jobs.active_for_known_projects(p["name"] for p in out)
    for projekt in out:
        projekt["active_jobs"] = aktive_jobs[projekt["name"]]
    return {"projects": out}


@app.get("/api/projects/{project}")
def get_project(project: str):
    _validate(project)
    if not os.path.isdir(os.path.join(paths.projekte_root(), project)):
        raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
    return {"name": project, "files": _projekt_dateien(project)}


class EinstellungenBody(BaseModel):
    sprache: str | None = None
    korrektur: str | None = None
    # `mehrsprachig` ist die Ankersprach-Ergaenzung: die gewaehlte Sprache bleibt die
    # Hauptsprache, weitere werden im Verlauf erkannt. None = Feld nicht gesendet.
    mehrsprachig: bool | None = None


class ProjektKontextBody(BaseModel):
    text: str
    dateistand: str
    projektinstanz: str


def _projektkontext_lesen(project: str) -> dict:
    """Unter dem Projekt-Lock lesen; unlesbarer Inhalt darf kein leerer Entwurf werden."""
    instanz = _projektinstanz(project)
    pfad = os.path.join(paths.project_dir(project), "kontext.md")
    stand = _dateistand(pfad)
    try:
        with open(pfad, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeError) as exc:
        raise HTTPException(status_code=500, detail="Projektwissen lässt sich nicht lesen") from exc
    return {"text": text, "dateistand": stand, "projektinstanz": instanz}


@app.get("/api/projects/{project}/kontext")
def projektkontext(project: str):
    # Nur der Traversal-Riegel: Case-, Junction- und Symlink-Aliase loest seit #624
    # _projektlebenszyklus selbst auf (_projekt_lock_schluessel + _ist_projekt_alias).
    _validate(project)
    with _projektlebenszyklus(project):
        return _projektkontext_lesen(project)


@app.put("/api/projects/{project}/kontext")
def projektkontext_speichern(project: str, body: ProjektKontextBody):
    _validate(project)   # Aliase: siehe GET oben
    # Groessengrenze, und sie ist keine Formsache: dieser Text reist als `context` in
    # JEDEN Korrektur- und Verify-Prompt JEDER Datei des Projekts — auf dem Abo-Weg in
    # einen `claude -p`-Lauf mit `acceptEdits` und Read/Write. Ohne Grenze gingen 5,4 MB
    # Browsertext durch (gemessen) und landeten vervielfacht in den Prompts. Eine Liste
    # von Namen und Fachbegriffen braucht Kilobytes, nicht Megabytes.
    if len(body.text.encode("utf-8")) > _correct.KONTEXT_MAX_BYTES:
        raise HTTPException(status_code=400,
                            detail=f"Projektwissen ist zu lang (höchstens {_correct.KONTEXT_MAX_BYTES // 1024} KB). "
                                   "Es geht in jede Korrektur ein — bitte auf Namen und Fachbegriffe kürzen.")
    with _projektlebenszyklus(project):
        current = _projektkontext_lesen(project)
        if body.projektinstanz != current["projektinstanz"]:
            raise HTTPException(status_code=409, detail="Projekt wurde inzwischen gelöscht und neu angelegt")
        if body.dateistand != current["dateistand"]:
            raise HTTPException(status_code=409,
                                detail="Projektwissen wurde inzwischen geändert. Bitte den Dialog erneut öffnen und die Änderungen zusammenführen.")
        try:
            paths.atomic_write(os.path.join(paths.project_dir(project), "kontext.md"), body.text)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="Projektwissen lässt sich nicht speichern") from exc
        return _projektkontext_lesen(project)


class DateiEinstellungenBody(EinstellungenBody):
    """Der Datei-PUT kann eines mehr als der Projekt-PUT: die Sprecherzahl.

    Eigenes Modell, statt das Feld ins geteilte zu legen — dort naehme der Projekt-Endpunkt es
    entgegen und wuerfe es weg, also ein Schalter, der nichts tut und nichts sagt. So faellt es
    dort unter die normale Behandlung unbekannter Felder (Pydantic ignoriert sie), und es gibt
    nur EINE Stelle, an der `sprecher` ueberhaupt vorkommt.
    """
    # StrictInt, nicht int: Pydantic wandelt `true` sonst nach `1` um (bool ist eine
    # int-Subklasse) — ein versehentlich gesendeter Haken landete als „1 Sprecher" in der
    # Datei, waehrend `projekt._sprecher_wert` denselben Wert VERWIRFT. Zwei Schichten mit
    # verschiedener Auffassung davon, was gueltig ist, ist die Divergenz-Falle; strikt
    # gelesen sagen beide dasselbe. Kostet ausserdem `"5"` als String — richtig so, das
    # Frontend schickt eine Zahl.
    sprecher: StrictInt | None = None


def _projekt_body(d: dict) -> dict:
    """Die EINE Antwortform beider Projekt-Einstellungs-Endpunkte.

    Vorher bauten GET und PUT je ein eigenes Literal, und dem PUT fehlten `sprach_choices`
    und `tiefen` — waehrend `api.saveProjektEinstellungen` seinen Rueckgabewert als denselben
    Typ tippt. Dieselbe Falle wie `_settings_body` (#239): es knallt nicht, solange der
    Aufrufer die Antwort zusammenmischt, und faellt beim ersten auf, der es nicht tut.

    `sprecher_max` ist ein reiner SERVER-Wert (wie im Datei-Endpunkt): die Vorschau beim
    Hinzufuegen prueft den Bereich selbst, und `sprachen.SPRECHER_MAX` soll dafuer nicht ein
    zweites Mal im Frontend stehen. Ein Projekt-STANDARD fuer die Sprecherzahl entsteht damit
    NICHT — es gibt bewusst keinen (#264, die Zahl gehoert der Aufnahme); hier reist nur die
    Obergrenze.
    """
    return {"sprache": d["sprache"], "korrektur": d["korrektur"],
            "mehrsprachig": d["mehrsprachig"],
            "sprach_choices": _sprachen.fuer_frontend(), "tiefen": _sprachen.TIEFEN,
            "sprecher_max": _sprachen.SPRECHER_MAX}


@app.get("/api/projects/{project}/einstellungen")
def projekteinstellungen(project: str):
    _validate(project)
    return _projekt_body(_projekt.laden(project))


@app.put("/api/projects/{project}/einstellungen")
def projekteinstellungen_speichern(project: str, body: EinstellungenBody):
    _validate(project)
    _sicherer_projektname(project)   # speichern() legt den Projektordner selbst an
    fehler = _sprachen.pruef_fehler(sprache=body.sprache, korrektur=body.korrektur,
                                    mehrsprachig=body.mehrsprachig)
    if fehler:
        raise HTTPException(status_code=400, detail=fehler)
    # speichern() ueberspringt None-Werte (isinstance-Pruefung je Feld) -> leerer Body ist
    # sicher, und ein PUT ohne `mehrsprachig` laesst den Haken stehen (Partial-Update).
    with _vorhandener_projektlebenszyklus(project):
        d = _projekt.speichern(project, {"sprache": body.sprache, "korrektur": body.korrektur,
                                         "mehrsprachig": body.mehrsprachig})
    return _projekt_body(d)


@app.get("/api/projects/{project}/files/{base}/einstellungen")
def dateieinstellungen(project: str, base: str):
    """Effektive Sprache + Korrektur-Tiefe EINER Datei (Override, sonst Projekt-Standard) plus
    die Auswahlen — das Datei-Pendant des Projekt-Endpunkts (s. projekteinstellungen)."""
    _validate(project, base)
    if not find_audio(project, base) and not os.path.exists(_raw_path(project, base)):
        raise HTTPException(status_code=404, detail=f"keine Datei: {base}")
    # Drei Werte statt einem: `mehrsprachig` ist der EFFEKTIVE Wert (was die Transkription
    # nimmt), `mehrsprachig_eigen` der Datei-Override (`null` = folgt dem Projekt) und
    # `mehrsprachig_projekt` der Standard, den sie dann erbt. Ohne die letzten beiden kann die
    # Oberflaeche „folgt dem Projekt" nicht von einem gleichlautenden Override unterscheiden
    # und den Rueckweg nicht beschriften (#166).
    #
    # EIN Lesevorgang (`datei_ansicht`), nicht fuenf Einzelabfragen: sonst koennen `mehrsprachig`
    # und `mehrsprachig_eigen` aus verschiedenen Staenden stammen, wenn daneben geschrieben wird.
    # `sprecher_max` reist mit den uebrigen Auswahlen: das Eingabefeld prueft den Bereich
    # selbst (sonst laese der Nutzer den 400er des Servers), und eine zweite Zahl im Frontend
    # waere genau die Divergenz, gegen die `pruef_fehler` die EINE Quelle ist.
    # `diarisierung_aktiv` reist wie `sprecher_max` als reiner Server-Wert mit: das Feld
    # „Anzahl Sprecher" ist ohne Diarisierung ein toter Schalter (#266). Die Auskunft ist
    # belastbar, weil `settings.job_env()` `TRANSKRIBOR_DIARIZE` NICHT anfasst — der
    # correct-Subprozess liest exakt denselben Wert wie dieser Server. (Hier stand die
    # Aufzaehlung „nur WHISPER_MODEL/WHISPER_LANG"; sie wurde mit `TRANSKRIBOR_PARALLEL`
    # falsch, ohne dass die Zusicherung selbst gelitten haette. Die Eigenschaft, auf die es
    # ankommt, ist die Abwesenheit DIESES Schluessels — nicht die Laenge der Liste.)
    #
    # Sie beantwortet AUSDRUECKLICH nur den Kill-Switch. Ob pyannote wirklich rechnen
    # wuerde, sagt das SCHWESTERFELD `pyannote_da` (#270): gecacht je Serverlauf, ohne
    # torch im Request-Pfad (find_spec + Dateistat, Details in diarize.verfuegbar).
    # Offen bleibt dort der Laufzeitfall (GPU voll) — best-effort beim Lauf wie bisher.
    nemotron = nemotron_setup.zustand()
    return {**_projekt.datei_ansicht(project, base),
            "sprach_choices": _sprachen.fuer_frontend(), "tiefen": _sprachen.TIEFEN,
            "sprecher_max": _sprachen.SPRECHER_MAX,
            "diarisierung_aktiv": _correct.diarize_enabled(),
            "pyannote_da": _diarize.verfuegbar(),
            "nemotron_da": nemotron["bereit"] and nemotron["geeignet"],
            "diarization_model": settings.load()["diarization_model"]}


@app.put("/api/projects/{project}/files/{base}/einstellungen")
def dateieinstellungen_speichern(project: str, base: str, body: DateiEinstellungenBody):
    """Schreibt den Datei-Override (sprache/korrektur). Reiner Schreibpfad — kein Job-Start,
    keine 409-Sperre: derselbe sperrfreie Weg wie ``upload_audio`` (``setze_datei``), denn ein
    laufender Job hat seine Sprache beim Start bereits gelesen. Die Trigger (Neu-Transkription
    bei Sprache-Wechsel, Neu-Korrektur bei Tiefe-Wechsel) stößt das Frontend über die
    bestehenden ``…/transcribe``/``…/correct``-Endpunkte an — die ihrerseits ``_keine_jobs``
    prüfen. Siehe Spec #135."""
    _validate(project, base)
    _sicherer_projektname(project)   # setze_datei legt den Projektordner selbst an
    fehler = _sprachen.pruef_fehler(sprache=body.sprache, korrektur=body.korrektur,
                                    mehrsprachig=body.mehrsprachig, sprecher=body.sprecher)
    if fehler:
        raise HTTPException(status_code=400, detail=fehler)
    # `sprache: null` / `mehrsprachig: null` AUSDRUECKLICH gesendet heisst „Override entfernen"
    # (die Datei folgt wieder dem Projekt, #166/#234); das Feld GAR NICHT zu senden laesst ihn
    # stehen (Partial-Update, der bestehende Vertrag). Beides ist `None` im Modell —
    # unterschieden wird an `model_fields_set`, also wieder an der ANWESENHEIT des Schluessels
    # statt an seinem Wert. **`korrektur` bleibt bewusst aussen vor:** dort gibt es den Rueckweg
    # schon als echten Wert (`auto`), ein zweiter Weg zum selben Ziel waere eine zweite Wahrheit.
    def _erben(wert, feld):
        return _projekt.ERBEN if wert is None and feld in body.model_fields_set else wert

    # `sprecher: null` heisst hier nicht „folgt dem Projekt" (den Standard gibt es bewusst
    # nicht), sondern „wieder automatisch" — derselbe Mechanismus, s. `projekt.setze_datei`.
    with _vorhandener_projektlebenszyklus(project):
        _projekt.setze_datei(project, base, sprache=_erben(body.sprache, "sprache"),
                             korrektur=body.korrektur,
                             mehrsprachig=_erben(body.mehrsprachig, "mehrsprachig"),
                             sprecher=_erben(body.sprecher, "sprecher"))
        return _projekt.datei_ansicht(project, base)  # EIN Lesevorgang, s. GET oben


class NewProject(BaseModel):
    name: str


_PROJEKTINSTANZ_DATEI = ".projektinstanz"
_LIFECYCLE_LOCK_ORDNER = ".transkribor-project-locks"
_LIFECYCLE_LOCK_WARTE_S = 5.0


def _projektinstanz_pfad(project: str) -> str:
    return os.path.join(paths.project_dir(project), _PROJEKTINSTANZ_DATEI)


def _projekt_lock_schluessel(project: str) -> str:
    """Kanonischer Dateisystempfad fuer case-, Junction- und Symlink-Aliasse."""
    try:
        name = paths.vorhandener_projektname(project)
    except OSError as e:
        raise HTTPException(status_code=503,
                            detail="Projektlebenszyklus kann nicht sicher gesperrt werden") from e
    pdir = os.path.abspath(paths.project_dir(name))
    return os.path.normcase(os.path.realpath(pdir))


def _ist_projekt_alias(project: str) -> bool:
    """Erkennt Projektpfade, die auf einen anderen Dateisystemort verweisen."""
    pdir = paths.project_dir(project)
    ist_junction = getattr(os.path, "isjunction", None)
    return os.path.islink(pdir) or bool(ist_junction and ist_junction(pdir))


def _projektinstanz(project: str) -> str:
    """Liefert die dauerhafte Kennung dieser Projektinstanz.

    Der Name darf nach DELETE wiederverwendet werden, die Instanz nicht. Alte Projekte
    bekommen ihren Merker beim ersten GET unter dem Lifecycle-Lock; eine kaputte Markierung
    wird als neue Instanz behandelt, damit ein alter Browser-Tab niemals weiterschreiben kann.
    """
    pdir = paths.project_dir(project)
    if not os.path.isdir(pdir):
        raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
    try:
        with open(_projektinstanz_pfad(project), encoding="utf-8") as fh:
            kennung = fh.read().strip()
        uuid.UUID(kennung)
        return kennung
    except (FileNotFoundError, ValueError):
        pass
    except OSError as e:
        raise HTTPException(status_code=503,
                            detail="Projektinstanz kann nicht sicher gelesen werden") from e
    kennung = uuid.uuid4().hex
    paths.atomic_write(_projektinstanz_pfad(project), kennung)
    return kennung


def _lifecycle_lock_root():
    """Liefert die beschreibbare Sperrablage ausserhalb einzelner Projektbaeume."""
    # Innerhalb der konfigurierten Projektwurzel ist die Ablage ueberall dort beschreibbar,
    # wo Transkribor Projekte anlegen darf. Sie liegt weiterhin ausserhalb jedes einzelnen,
    # loeschbaren Projektbaums und wird von list_projects() ausgeblendet.
    lock_root = os.path.join(paths.projekte_root(), _LIFECYCLE_LOCK_ORDNER)
    try:
        os.makedirs(lock_root, exist_ok=True)
    except OSError as e:
        raise HTTPException(status_code=503,
                            detail="Projektlebenszyklus kann nicht sicher gesperrt werden") from e
    return lock_root


@contextmanager
def _projektwurzel_lebenszyklus():
    """Serialisiert die Vergabe neuer Projektnamen auf der gesamten Projektwurzel."""
    lock_pfad = os.path.join(_lifecycle_lock_root(), "namenvergabe.lifecycle")
    with sperre.datei(lock_pfad, erzwinge_uebernahme=False,
                      wartezeit=_LIFECYCLE_LOCK_WARTE_S) as gehalten:
        if not gehalten:
            raise HTTPException(status_code=503,
                                detail="Projektnamen koennen gerade nicht sicher vergeben werden")
        yield


@contextmanager
def _projektlebenszyklus(project: str):
    """Serialisiert GET, Save, Create und Delete ausserhalb des loeschbaren Baums."""
    if _ist_lifecycle_lock_ordner(project):
        raise HTTPException(status_code=400, detail="Projektname ist fuer interne Sperren reserviert")
    lock_root = _lifecycle_lock_root()
    # Der NTFS-Kurzname des Lockordners kann erst aufloesbar werden, nachdem der Ordner
    # gerade oben angelegt wurde. Darum dieselbe Reservierung unter dem neuen Zustand.
    if _ist_lifecycle_lock_ordner(project):
        raise HTTPException(status_code=400,
                            detail="Projektname ist fuer interne Sperren reserviert")
    lock_id = hashlib.sha256(_projekt_lock_schluessel(project).encode("utf-8")).hexdigest()
    lock_pfad = os.path.join(lock_root, f"{lock_id}.lifecycle")
    # Ein Projekt-Lifecycle darf nie neben einem noch lebenden Delete weiterlaufen. Anders als
    # die allgemeinen Best-Effort-Locks endet der Request deshalb sicher mit 503, statt den
    # Halter nach einer Zeitgrenze zu uebernehmen.
    with sperre.datei(lock_pfad, erzwinge_uebernahme=False,
                      wartezeit=_LIFECYCLE_LOCK_WARTE_S) as gehalten:
        if not gehalten:
            raise HTTPException(status_code=503,
                                detail="Projektlebenszyklus kann nicht sicher gesperrt werden")
        if _ist_projekt_alias(project):
            raise HTTPException(status_code=400, detail="Projekt-Aliasse werden nicht unterstuetzt")
        yield


@contextmanager
def _vorhandener_projektlebenszyklus(project: str):
    """Haelt den Lebenszyklus und laesst keinen Schreiber ein geloeschtes Projekt anlegen."""
    with _projektlebenszyklus(project):
        if not os.path.isdir(paths.project_dir(project)):
            raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
        yield


@contextmanager
def _projektlebenszyklen(*projects: str):
    """Haelt mehrere Projekt-Lebenszyklen ohne gegenlaeufige Lock-Reihenfolge."""
    with ExitStack() as stack:
        with _projektwurzel_lebenszyklus():
            namen: dict[str, str] = {}
            for project in projects:
                name = paths.safe_name(project)
                schluessel = _projekt_lock_schluessel(name)
                namen.setdefault(schluessel, name)
            for schluessel in sorted(namen):
                stack.enter_context(_projektlebenszyklus(namen[schluessel]))
        yield


@contextmanager
def _gebundene_projektinstanz(project: str, erwartet: str):
    """Haelt den Lifecycle und meldet, ob noch dieselbe Projektinstanz existiert."""
    with _projektlebenszyklus(project):
        if not os.path.isdir(paths.project_dir(project)):
            yield False
            return
        try:
            aktuell = _projektinstanz(project)
        except HTTPException as e:
            if e.status_code in (404, 410):
                yield False
                return
            raise
        yield aktuell == erwartet


@app.post("/api/projects")
def create_project(body: NewProject):
    name = _sicherer_projektname(body.name)   # strip macht der Riegel selbst
    with _projektwurzel_lebenszyklus(), _projektlebenszyklus(name):
        pdir = paths.project_dir(name)
        if os.path.exists(pdir):
            raise HTTPException(status_code=409, detail="Projekt existiert bereits")
        audio = os.path.join(pdir, "audio")
        try:
            os.makedirs(audio)
            _projektinstanz(name)
        except (OSError, HTTPException):
            # Nur Artefakte dieses noch nicht erfolgreichen Aufrufs entfernen. os.rmdir
            # verweigert nichtleere Ordner, sodass fremd entstandene Daten stehenbleiben.
            with suppress(OSError):
                os.remove(_projektinstanz_pfad(name) + ".tmp")
            with suppress(OSError):
                os.rmdir(audio)
            with suppress(OSError):
                os.rmdir(pdir)
            raise
    return {"ok": True, "name": name}


@app.delete("/api/projects/{project}")
def delete_project(project: str):
    _validate(project)
    with _projektlebenszyklus(project):
        if jobs.active_for(project):
            raise HTTPException(status_code=409, detail="Job läuft — erst abbrechen")
        pdir = paths.project_dir(project)
        if not os.path.isdir(pdir):
            raise HTTPException(status_code=404, detail="kein Projekt")
        shutil.rmtree(pdir)
    return {"ok": True}


# Kurze Wiederholung beim abschliessenden Loeschen: ein voruebergehender `PermissionError` ist
# auf Windows unter Konkurrenz der Normalfall (dieselbe Regel und dieselbe Groessenordnung wie
# `sperre._HAKELIG_S`). HERGELEITET, nicht gemessen: als Ausloeser gilt uns ein Scanner, der
# die eben umbenannte Datei greift — belegt ist nur, DASS ein voruebergehender
# `PermissionError` auf Windows unter Konkurrenz vorkommt (`sperre.py` hat die Zahlen dazu),
# nicht wie oft und wie lange. Deshalb ein Budget und keine feste Wartezeit.
_WEG_VERSUCHE, _WEG_PAUSE_S = 3, 0.1
# Gesamtbudget ueber ALLE Dateien einer Aufnahme, weil die Wiederholungen unter der Sperre von
# `delete_file` laufen. Wie lange ein fremder Griff eine Datei haelt, ist hier NICHT gemessen —
# gewaehlt ist der Wert an der einzigen Zahl, die feststeht: er liegt um Groessenordnungen unter
# `sperre.STALTES_ALTER` (60 s), der Frist, ab der ein Warter das Lock erzwungen uebernimmt.
# Reicht er nicht, ist die Antwort 409 „in Benutzung" — kein Verlust, ein zweiter Versuch.
_WEG_GESAMT_S = 2.0


def _umbenennen_oder_keines(paare: list, base: str) -> None:
    """Alle Paare umbenennen — oder KEINES. Bei einer belegten Datei 409, ohne Spur.

    Der Basisname ist die einzige Verbindung zwischen Ton und Transkript. Eine Schleife, die
    auf halbem Weg abbricht, zerreisst sie: gemessen am echten Pfad (#451) blieb nach einem
    fehlgeschlagenen Umbenennen `A_fremd_neu.json` neben `A_fremd.raw.txt` liegen — die
    Aufnahme gab es danach zweimal halb. Beim Loeschen dasselbe Bild mit der Roh-JSON.

    WARUM Umbenennen die richtige Reservierung ist, gemessen statt angenommen: Windows
    verweigert Umbenennen UND Loeschen einer offen gehaltenen Datei mit demselben
    `PermissionError [WinError 32]` — im eigenen wie im fremden Prozess, und ohne Griff
    gelingt beides. Das Umbenennen stellt also GENAU dieselbe Frage wie die Tat, ist aber
    umkehrbar. Gelingt es fuer alle Dateien, gehoert die Aufnahme uns; scheitert eines,
    drehen wir die schon gemachten zurueck und niemand sieht einen halben Zustand.

    `os.rename`, NICHT `os.replace` — aber der Unterschied traegt nur auf EINER Plattform, und
    das gehoert dazugesagt: `os.replace` ueberschreibt ein vorhandenes Ziel ueberall still,
    `os.rename` tut das auf POSIX GENAUSO und wirft nur auf Windows `FileExistsError`.
    `rename_file` hat seine Kollisionspruefung (`_ziel_frei`) davor; zwischen Pruefung und Tat
    liegt ein Fenster, und eine dort entstandene Zieldatei endet auf Windows im Fehlschlag samt
    Ruecklauf, auf macOS/Linux dagegen still ueberschrieben. Das ist keine Verschlechterung
    (der Altcode rief dasselbe `os.rename`), aber auch keine Zusage, die ueberall gilt.

    AUF POSIX gibt es diese Sperre nicht: ein offener Griff verhindert dort weder rename noch
    unlink, die Schleife gelingt immer, und das Problem existiert gar nicht. Deshalb ist das
    hier KEIN Plattform-Zweig — derselbe Code, der nur auf Windows ueberhaupt ausloesen kann.
    Die CI (ubuntu) sieht diesen Pfad also nie scharf; der plattformunabhaengige Test
    faelscht deshalb `os.rename`, statt sich auf ein echtes Handle zu verlassen.

    GETRAGENER PREIS, benannt: zwischen zwei Umbenennungen kann ein neuer Griff entstehen.
    Dann laeuft der Ruecklauf — und scheitert der ebenfalls, ist der Zustand nicht schlimmer
    als vor diesem Fix. Dass er seltener eintritt, ist HERGELEITET und nicht gemessen: ein
    `os.rename` atomar ueber mehrere Dateien gibt es nicht, das Fenster schrumpft aber von der
    ganzen Lesedauer auf zwei benachbarte Systemaufrufe.
    """
    gemacht = []
    for p, ziel in paare:
        try:
            os.rename(p, ziel)
        except OSError as e:
            # Eine noch laufende alte App kann ihre stempellose Reservierung nach dem Glob
            # selbst entfernen. Der Startlauf tut das seit #509 nicht mehr, aber dieser
            # fremde Abschluss ist erlaubt: ein bereits verschwundener Rest darf das
            # Umbenennen der sichtbaren Aufnahme nicht mit 500 abbrechen.
            if (isinstance(e, FileNotFoundError) and p.endswith(".weg")
                    and _weg_alter(p) is None and not os.path.exists(p)
                    and os.path.isdir(os.path.dirname(ziel))):
                continue
            for q, qziel in reversed(gemacht):
                # NUR zurueckbenennen, wenn der alte Platz noch frei ist. Auf POSIX ersetzt
                # `os.rename` ein vorhandenes Ziel STILL — GEMESSEN in WSL: Ziel trug
                # "FRISCH-getippt", nach `os.rename(alt, ziel)` steht "ALT" darin, keine
                # Ausnahme. Auf Windows wirft dieselbe Zeile `FileExistsError`. Steht dort
                # wieder etwas, ist das ein FREMDER Schreibvorgang, und der Ruecklauf wuerde
                # ihn ueberbuegeln — ein Autosave (alle 800 ms) kann in genau dieses Fenster
                # eine frische `edit.json` schreiben. Dann ist die `.weg`-Datei der bessere
                # Aufbewahrungsort als ein stilles Ueberschreiben.
                #
                # Der Weg ueber `retranscribe_file` stand hier bis zur dritten Bot-Runde als
                # Beispiel, `rename_file` bis zur siebten — beide halten jetzt dieselbe
                # `sperre.datei` wie `delete_file`. Was bleibt, ist der Autosave: der schreibt
                # nicht gegen ein Lock, sondern gegen den PFAD, und ein Schreiber ausserhalb
                # dieses Prozesses (Virenscanner, Explorer) ohnehin.
                if not os.path.exists(q):
                    with suppress(OSError):           # best effort — mehr geht hier nicht
                        os.rename(qziel, q)
                elif not qziel.endswith(".weg"):
                    # Der alte Platz ist belegt, ABER `rename_file` gibt Ziele ohne `.weg`
                    # herein: `qziel` traegt hier den NEUEN Namen und bliebe als SICHTBARE
                    # halbe Aufnahme in jeder Auflistung stehen — genau der Zustand, den diese
                    # Funktion ausschliesst. Also in den unsichtbaren Namensraum legen statt
                    # liegenlassen, und den Fall MELDEN: die Datei ist danach unsichtbar, die
                    # Protokollzeile ist die einzige Spur, die von ihr bleibt. (Aus `_datei_weg`
                    # traegt `qziel` schon `.weg` — dort ist
                    # es bereits unsichtbar und bleibt, wo es ist.)
                    #
                    # WIE LANGE sie bleibt, sagt dieser Kommentar seit #459 dazu — vorher hiess
                    # sie „der bessere Aufbewahrungsort" ohne Frist, und das stimmte auch nicht:
                    # `_datei_weg` raeumte sie schon immer beim naechsten Loeschen DERSELBEN
                    # Aufnahme weg. Seit dem Aufraeumlauf ist die Haltedauer benannt statt
                    # zufaellig: `_WEG_REST_ALTER` (10 min), danach der naechste Serverstart.
                    # Ein Name fuer beide Rollen — Entscheidung Marcus, 2026-09-02.
                    with suppress(OSError):
                        os.rename(qziel, q + _weg_suffix())
                    print(f"[dateiop] {os.path.basename(q)} war beim Ruecklauf wieder belegt — "
                          f"{os.path.basename(qziel)} beiseitegelegt", flush=True)
            # Der RUECKLAUF gilt jedem `OSError` — Atomik darf nicht von der Ursache abhaengen.
            # Die BESCHRIFTUNG dagegen nur dem belegten Zugriff: „bitte warten" ist ein Rat, und
            # ein Rat, der nie hilft, ist schlimmer als ein ehrlicher Fehler. Diese Datei hat die
            # Lehre schon einmal bezahlt (`_dateistand`: „`except OSError` deckte auch
            # `PermissionError`, `EIO` und einen zu langen Pfad").
            #
            # Konkret hinge sonst genau EIN Fall dauerhaft: die Reservierung haengt 24 Zeichen an
            # (`.<epoch>.<8hex>.weg`), eine Datei nahe der 260er-Pfadgrenze liess sich vorher loeschen und
            # scheiterte danach bei JEDEM Versuch — mit dem Rat zu warten. Das waere die einzige
            # Stelle, an der dieser Fix etwas WEGNIMMT, was vorher ging.
            if not isinstance(e, PermissionError):
                print(f"[loeschpfad] {type(e).__name__} (errno={e.errno}) auf "
                      f"{os.path.basename(p)} — zurueckgedreht, kein 409", flush=True)
                raise
            raise HTTPException(
                status_code=409,
                detail=f"„{base}“ ist gerade in Benutzung ({os.path.basename(p)}) — "
                       f"bitte warten und noch einmal versuchen") from None
        gemacht.append((p, ziel))


# Windows meldet einen unbrauchbaren Zielnamen NICHT als `ENAMETOOLONG` — der POSIX-Code kommt
# dort gar nicht vor. GEMESSEN auf dieser Maschine (Python 3.13.15, Windows 11, `os.rename` auf
# eine 300-Zeichen-Komponente): `errno=22 (EINVAL)`, `winerror=123 (ERROR_INVALID_NAME)` — also
# weder mein urspruengliches `ENAMETOOLONG` noch die im Review vorgeschlagene 206. Fuer einen
# Gesamtpfad ueber MAX_PATH nennt CPythons `PC/errmap.h` `ERROR_FILENAME_EXCED_RANGE` (206) mit
# `errno=ENOENT`; das ist HERGELEITET und hier NICHT reproduzierbar (ein 276-Zeichen-Ziel gelingt
# auf dieser Maschine). Beide Codes stehen aufgenommen, weil sie dasselbe heissen.
#
# Warum 123 hier „zu lang" heisst und nicht „ungueltiges Zeichen", obwohl der Code beides deckt:
# die Quellpfade kommen aus einem `glob` ueber vorhandene Dateien, sind also gueltige Namen;
# unbrauchbar wird erst das um 24 Zeichen laengere Ziel. Ein anderer Weg zu 123 existiert an
# dieser Stelle nicht.
_ZU_LANG_WINERROR = (123, 206)


def _name_zu_lang(e: OSError) -> bool:
    """Heisst `e` „der ZIELNAME geht nicht" (Laenge) statt „die Datei ist belegt"?

    Getrennte Funktion, weil die Antwort plattformabhaengig ist und an genau EINER Stelle
    stehen soll: ein zweiter Vergleich anderswo wuerde beim naechsten Umbau auseinanderlaufen.
    """
    return e.errno == errno.ENAMETOOLONG or getattr(e, "winerror", None) in _ZU_LANG_WINERROR


# Zeichen, die Windows in Dateinamen verbietet, `paths.safe_name` aber durchlaesst — bewusst,
# denn auf POSIX sind sie gueltig, und ein Riegel machte dort legale Namen unmoeglich.
_WIN_VERBOTEN = '?*<>|"'

# Wie lange ein unsichtbarer `.weg`-Name als „koennte noch in Arbeit sein" gilt (#459).
# HERGELEITET, nicht gegriffen: das Fenster zwischen Reservierung und Loeschen ist durch
# `_WEG_GESAMT_S` (2 s) gedeckelt, die umgebende Sperre durch `sperre.frist()` (60 + 5 s).
# Zehn Minuten liegen eine Groessenordnung darueber und decken auch einen Prozess, der
# zwischendurch schlaeft.
_WEG_REST_ALTER = 600.0


def _weg_suffix() -> str:
    """Der unsichtbare Namenszusatz: `.<epoch>.<uuid8>.weg`.

    EINE Quelle fuer beide Erzeuger — die Reservierung in `_datei_weg` und das Beiseitelegen im
    Ruecklauf von `_umbenennen_oder_keines`. Zwei Literale liefen beim naechsten Umbau
    auseinander, und der Aufraeumlauf kennte dann eine der beiden Formen nicht.

    WARUM DIE ZEIT IM NAMEN STEHT und nicht aus dem Dateisystem kommt: `os.rename` behaelt die
    mtime. Gemessen auf beiden Wirten —

        NTFS (Windows)   mtime geaendert = False   ctime geaendert = False
        ext4 (WSL)       mtime geaendert = False   ctime geaendert = True

    — eine frische Reservierung sieht ueber die mtime also beliebig alt aus, und die
    naheliegende Ausweichloesung `st_ctime` liefe auf Linux und fiele auf WINDOWS still aus,
    also auf der Hauptplattform. Genau die Fehlerform „Plattform traegt die Wache anders":
    gruen im einen Wirt, wirkungslos im anderen, ohne dass ein Test es zeigt.

    Wanduhrzeit, nicht `monotonic`: der Wert muss einen Prozessneustart ueberdauern.
    """
    return f".{int(time.time())}.{uuid.uuid4().hex[:8]}.weg"


def _weg_alter(pfad: str, jetzt: float | None = None) -> float | None:
    """Wie alt ist der Stempel in diesem `.weg`-Namen — oder None, wenn keiner lesbar ist.

    RECHTSVERANKERT gelesen (`[-3]`), nicht „der erste Zahlenabschnitt": ein Rest wandert beim
    Umbenennen der Aufnahme MIT und heisst danach `Neu.json.<epoch>.<uuid>.weg` — der Stempel
    bleibt am Ende, der Basisname davor darf beliebig viele Punkte tragen.

    None bedeutet unbekanntes Alter: bei alten Namen (`<name>.<uuid>.weg`) fehlt der Stempel,
    bei beschaedigten Namen kann er unlesbar sein. Beide bleiben bei automatischen Laeufen
    erhalten, weil auch alte App-Versionen noch Sicherungen erzeugen koennen (#509).
    """
    teile = os.path.basename(pfad).split(".")
    if len(teile) < 3 or not teile[-3].isdecimal():
        return None
    return (time.time() if jetzt is None else jetzt) - int(teile[-3])


def _weg_aufnahme(pfad: str) -> str | None:
    """Ordne einen `.weg`-Rest nur bei erkennbarem Artefaktnamen einer Aufnahme zu.

    Ein blosses `<base>.*.weg` ist mehrdeutig: `S1.2026.edit.json.cafe1234.weg`
    kann nicht allein wegen des Praefix `S1.` zu `S1` gehoeren. Auch
    `S1.edit.json.cafe1234.weg` passt als Edit-Artefakt zu `S1` und als
    Rohtranskript zu `S1.edit`. Bei mehr als einer moeglichen Basis bleibt der
    Rest erhalten, selbst bei gezieltem Loeschen (#509).
    """
    name = os.path.basename(pfad)
    if not name.endswith(".weg"):
        return None
    vor_uuid, punkt, uuid8 = name[:-4].rpartition(".")
    if not punkt or len(uuid8) != 8 or any(z not in "0123456789abcdef" for z in uuid8.lower()):
        return None

    def basen(artefakt: str) -> set[str]:
        moeglich = set()
        if artefakt.endswith(".correction.json"):
            davor = artefakt[:-len(".correction.json")]
            stamm, part, nummer = davor.rpartition(".part")
            if part and nummer.isdecimal() and stamm:
                moeglich.add(stamm)
        endungen = (".raw.txt", ".segments.txt", ".tagged.json",
                    *paths._TRANSKRIPT_ENDUNGEN, *AUDIO_EXT)
        for endung in endungen:
            if artefakt.endswith(endung) and len(artefakt) > len(endung):
                moeglich.add(artefakt[:-len(endung)])
        return moeglich

    # Namen neuer Bauform haben vor der UUID noch einen Zeitstempel. Auch ein
    # unlesbarer Stempel darf als solcher erkannt werden, sofern davor ein bekanntes
    # Artefakt steht. Beide Lesarten pruefen: ein altes Artefakt kann zufaellig
    # genauso heissen wie ein neuer Name mit unlesbarem Stempel.
    moeglich = basen(vor_uuid)
    davor, punkt, _stempel = vor_uuid.rpartition(".")
    if punkt:
        moeglich.update(basen(davor))
    return next(iter(moeglich)) if len(moeglich) == 1 else None


def _unbrauchbarer_zielname(e: OSError, name: str) -> str | None:
    """Beschriftung fuer einen Zielnamen, den das Dateisystem ablehnt — oder None.

    `_name_zu_lang` heisst im LOESCHpfad wirklich „zu lang", und der Kommentar an
    `_ZU_LANG_WINERROR` sagt auch warum: die Quellpfade kommen dort aus einem `glob` ueber
    vorhandene Dateien, sind also gueltig, und unbrauchbar wird erst das laengere Ziel.

    BEIM UMBENENNEN GILT DAS NICHT — hier ist der Zielname NUTZEREINGABE. Gemessen auf NTFS
    (Py 3.13.15, Datei UND Verzeichnis): `os.rename` auf `Na?me.json`, `Na*me`, `Na<me`,
    `Na|me`, `Na"me` wirft jeweils `errno=22 / winerror=123` — exakt den Code, den
    `_name_zu_lang` als Laenge liest. Wer eine Aufnahme in „Was?" umbenennt, bekaeme also
    400 mit der falschen Begruendung. Gefunden vom kalten Plan-Reviewer.

    Die Zeichen deshalb ABZULEHNEN waere die schlechtere Antwort: auf POSIX sind sie gueltig,
    ein Riegel machte einen legalen Namen plattformabhaengig unmoeglich — und ein Projekt, das
    auf Linux entsteht, waere nach einem Plattformwechsel nicht mehr zu oeffnen. Also nicht
    ablehnen, sondern richtig beschriften: wo wir den Fall unterscheiden koennen, sagen wir ihn.
    """
    if not _name_zu_lang(e):
        return None
    schlecht = sorted({z for z in name if z in _WIN_VERBOTEN})
    if schlecht and os.name == "nt":
        return ("Name enthält ein Zeichen, das Windows in Dateinamen nicht erlaubt: "
                + " ".join(schlecht))
    return "Name zu lang"


def _weg_reste_aufraeumen(root: str, max_alter: float = _WEG_REST_ALTER) -> int:
    """Liegengebliebene `.weg`-Dateien aller Projekte entfernen; gibt zurueck, wie viele (#459).

    DIE WURZEL KOMMT ALS ARGUMENT, nicht aus `paths.projekte_root()` — und das ist kein Stil.
    Die Funktion liest `os.environ` bei JEDEM Aufruf (`paths.py`), und dieser Lauf haengt an
    einem Hintergrundfaden: laeuft der nach einem `monkeypatch`-Teardown noch, zeigte sein
    naechster Aufruf auf die ECHTE Projektwurzel. Genau dieser Weg war im Plan-Review der
    schwerste Befund — der eine Test, der den Lifespan betritt
    (`test_start_stoesst_die_ytdlp_kalenderpruefung_an`), nahm die `client`-Fixture bewusst
    NICHT und setzte `TRANSKRIBOR_PROJEKTE` nicht; die Wurzel fiel dort auf `<repo>/projekte`
    zurueck. Ein Loeschlauf in echten Daten, gruen bis er einmal trifft. Einmal aufgeloest und
    weitergereicht ist der Faden von der Umgebung entkoppelt.
    Der Fall selbst ist repariert (der Test setzt die Wurzel), die KLASSE seit #459 auch:
    `webtool/conftest.py` legt sie fuer JEDEN Test auf ein Wegwerf-Verzeichnis, damit der
    naechste Lifespan-Test von sich aus sicher ist statt sich erinnern zu muessen.

    WAS ER ANFASST: ausschliesslich Namen auf `.weg` in `transkripte/`, `audio/` und im
    Projektstamm. Lesbar gestempelte Namen, die aelter als `max_alter` sind, fallen weg.
    Namen ohne lesbaren Stempel bleiben erhalten: alte App-Versionen koennen sie noch heute
    als Sicherung von Nutzertext erzeugen (#509).

    GETRAGENE GRENZE, hergeleitet und benannt: der Stempel vergleicht die Uhr des SCHREIBERS
    mit der des LESERS. Liegt die Projektwurzel auf einer Netzfreigabe und laufen zwei Rechner
    mit ueber zehn Minuten Uhrversatz darauf, kann dieser Lauf eine noch laufende Reservierung
    wegnehmen. Trifft es den Ruecklauf, endet das in einem geschluckten `FileNotFoundError`
    und der Nutzer sieht 409 „bitte warten" fuer eine Datei, die weg ist. Nicht gemessen —
    zwei Rechner auf einer Freigabe sind hier kein bekannter Aufbau.

    ZWEI ROLLEN, EINE REGEL (Entscheidung Marcus, 2026-09-02): der Name traegt nicht nur
    Reservierungen, sondern auch die Sicherungskopie aus dem Ruecklauf von
    `_umbenennen_oder_keines` — eine aeltere Fassung des Nutzertexts, wenn der alte Platz
    inzwischen wieder belegt war. Auch sie verfaellt nach der Frist. Der Kommentar dort sagt
    das jetzt, statt einen unbefristeten Aufbewahrungsort zu behaupten.

    `isdir`-Wache wie in `list_projects`: eine fehlende Wurzel (frische Installation) laesst
    `os.scandir` sonst werfen, und im Daemon-Faden endet das als Traceback ohne Adressaten.
    Das `suppress` je Datei deckt das NICHT — es sitzt eine Ebene tiefer.

    Das `_validate`-Ueberspringen un-nennbarer Ordner aus `list_projects` wird BEWUSST NICHT
    uebernommen, und der erste Docstring behauptete es faelschlich mit (kalter Diff-Leser).
    Dort schuetzt es die Antwort vor einem 500er; hier gibt es nichts zu schuetzen — ein Glob
    fragt nicht nach der Nennbarkeit —, und Ueberspringen hiesse, die Reste eines Altprojekts
    mit unzulaessigem Namen nie wieder loszuwerden.
    """
    entfernt = 0
    if not os.path.isdir(root):
        return entfernt
    for eintrag in os.scandir(root):
        if not eintrag.is_dir():
            continue
        # DREI Ebenen, nicht zwei — der Projektstamm gehoert dazu, und das ist gemessen:
        # `_datei_weg` legt die Audio-Reservierung ueber `paths.audio_dir` an, und das faellt
        # bei einem Projekt OHNE `audio/`-Unterordner auf den PROJEKTSTAMM zurueck
        # (`paths.py`; `find_audio` unterstuetzt diese von Hand angelegte Form). Zwei Ebenen
        # liessen dort ausgerechnet die groesste Datei der Aufnahme fuer immer liegen — also
        # genau den Fall, den README und Release-Notiz als behoben melden. Der erste Kommentar
        # hier nannte das „fuer `*.weg` folgenlos"; der kalte Diff-Leser hat es widerlegt und
        # den liegenbleibenden Rest vorgefuehrt.
        #
        # Direkt zusammengesetzt statt ueber `paths.audio_dir`: sonst liefe derselbe Glob
        # zweimal ueber dieselbe Ebene, und die Zaehlung stimmte nicht mehr.
        for unter in ("transkripte", "audio", ""):
            for p in glob.glob(os.path.join(glob.escape(os.path.join(eintrag.path, unter)),
                                            "*.weg")):
                alter = _weg_alter(p)
                # `0 <= alter` ist kein Feinschliff: ein Stempel in der ZUKUNFT ergibt ein
                # negatives Alter, und ohne die Untergrenze waere die Datei DAUERHAFT immun —
                # jeder kuenftige Start uebersprænge sie, also genau das Leck, das #459
                # schliessen soll, nur festgeschrieben. Erreichbar ohne fremdes Zutun: die
                # RTC steht beim Hochfahren vor, NTP korrigiert danach nach unten; ein
                # ausgesetzter Laptop oder eine VM tut dasselbe. Gemessen vom
                # Was-erlaubt-Reviewer: zwei Laeufe hintereinander, beide Male blieb sie liegen.
                #
                # Ein Stempel in der Zukunft schuetzt also NICHT. Ein unlesbarer oder fehlender
                # Stempel hat dagegen unbekanntes Alter und bleibt erhalten (#509).
                # Der Preis der Zukunftsregel steht im Docstring:
                # schreibt ein zweiter Rechner mit vorlaufender Uhr auf dieselbe Freigabe, kann
                # das eine laufende Reservierung treffen. Das ist die seltenere Lage.
                if alter is None or 0 <= alter < max_alter:
                    continue                  # Alter unbekannt oder noch innerhalb der Frist
                with suppress(OSError):
                    os.remove(p)
                    entfernt += 1
    return entfernt


_SICHTBARE_ENDUNGEN = tuple(e for e in paths._TRANSKRIPT_ENDUNGEN
                           if e != ".segments.json") + (".raw.txt", ".segments.txt", ".tagged.txt")


def _transkript_basen(name: str) -> set[str]:
    """Moegliche Aufnahmebasen aus bekannten, sichtbaren Artefakt-Endungen."""
    basen = {name[:-len(endung)] for endung in _SICHTBARE_ENDUNGEN
             if name.endswith(endung) and len(name) > len(endung)}
    if name.endswith(".correction.json"):
        davor = name[:-len(".correction.json")]
        stamm, punkt, nummer = davor.rpartition(".part")
        if punkt and stamm and nummer.isdecimal():
            basen.add(stamm)
    return basen


def _bekannte_aufnahmebasen(project: str) -> set[str]:
    """Auch Transkripte und Sidecars ohne Audio koennen eigene Aufnahmen belegen."""
    basen = _audio_bases(project) | set(paths.transcript_bases(project))
    tdir = paths.transkripte_dir(project)
    if not os.path.isdir(tdir):
        return {paths.namensform(base) for base in basen}
    for name in os.listdir(tdir):
        for endung in (".raw.txt", ".segments.txt", ".tagged.txt", ".md", ".srt", ".vtt"):
            if name.endswith(endung) and len(name) > len(endung):
                basen.add(name[:-len(endung)])
                break
    return {paths.namensform(base) for base in basen}


def _transkript_gehoert_zu(pfad: str, base: str, bekannte_basen: set[str]) -> bool:
    """Bekanntes Artefakt zuordnen; bei belegter Mehrdeutigkeit vor Mutation 409."""
    name = os.path.basename(pfad)
    moeglich = _transkript_basen(name)
    if not moeglich and any(name.casefold().endswith(e.casefold())
                            for e in _SICHTBARE_ENDUNGEN):
        raise HTTPException(status_code=409,
                            detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
    if os.path.normcase(base) not in {os.path.normcase(b) for b in moeglich}:
        # Auf macOS kann das Volume Gross-/Kleinschreibung ignorieren, obwohl
        # os.path.normcase sie unveraendert laesst. Uneinheitliche Schreibweisen
        # lassen dann keine sichere Zuordnung von Ton und Text zu.
        if paths.namensform(base) in {paths.namensform(b) for b in moeglich}:
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
        return False
    andere = {paths.namensform(b) for b in moeglich} & bekannte_basen
    andere.discard(paths.namensform(base))
    if andere:
        raise HTTPException(status_code=409,
                            detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
    if len(moeglich) > 1 and name.endswith(".json"):
        try:
            with open(pfad, encoding="utf-8") as datei:
                doc = json.load(datei)
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}") from exc
        if not isinstance(doc, dict):
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
        dokument_base = doc.get("base")
        ist_roh = all(k in doc for k in ("language", "text", "segments"))
        if dokument_base is not None and not isinstance(dokument_base, str):
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
        # Fremd ist nur ein Name, den eine ANDERE vorhandene Aufnahme traegt. Ein Name ohne
        # Aufnahme ist meist der Rest eines Umbenennens vor #686 (#685); er bleibt beim
        # Umbenennen unveraendert stehen, damit cmd_apply eine fremde Korrektur weiter abweist.
        if (isinstance(dokument_base, str)
                and paths.namensform(dokument_base) != paths.namensform(base)
                and paths.namensform(dokument_base) in bekannte_basen):
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name} "
                                       f"(gehoert laut Inhalt zu {dokument_base!r})")
        if name.endswith(".edit.json") and not isinstance(dokument_base, str) and not ist_roh:
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
        if dokument_base is None and ist_roh and paths.namensform(base) != paths.namensform(name[:-5]):
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")
    return True


def _abweichende_schreibweise_pruefen(tdir: str, base: str) -> None:
    """Case-insensitive Volumes duerfen keine zum Glob unsichtbaren Dateien verlieren."""
    if not os.path.isdir(tdir):
        return
    praefix = base + "."
    for name in os.listdir(tdir):
        if (paths.namensform(name).startswith(paths.namensform(praefix))
                and not name.startswith(praefix)
                and not name.endswith((".lock", ".weg"))):
            raise HTTPException(status_code=409,
                                detail=f"Transkriptdatei nicht eindeutig zuordenbar: {name}")


def _datei_weg(project: str, base: str, mit_audio: bool) -> int:
    """Alle Dateien EINER Aufnahme entfernen; gibt zurueck, wie viele es waren.

    Die Zahl meint die Dateien der AUFNAHME. Beim ausdruecklichen Loeschen raeumt die Funktion
    eindeutig zugeordnete `.weg`-Reste weg; mehrdeutige bleiben erhalten. Beim
    Neu-Transkribieren bleiben Reste ohne lesbaren Stempel erhalten.
    Die entfernten Reste zaehlen NICHT mit, denn an der Zahl haengt
    ausser der Antwort auch die 404-Entscheidung in `delete_file`, und eine Aufnahme, von der
    nur noch Reste dalagen, ist keine Aufnahme mehr.

    Das Glob findet Kandidaten; nur bekannte Artefakt-Endungen gehoeren wirklich zur
    Aufnahme. Sonst wuerde `S1.*` auch das Rohtranskript `S1.2026.json` loeschen.

    glob.escape() ist Pflicht, nicht Vorsicht: paths.safe_name laesst `[` und `*` durch, und
    der URL-Import legt Dateien wie `Video [dQw4w9].m4a` an — ohne Escape liest glob das `[`
    als Zeichenklasse und findet die Datei nicht. Der literale Punkt im Muster trennt
    sauber: "Timeline 1.*" trifft `Timeline 1.json`, aber nicht `Timeline 10.json`."""
    _abweichende_schreibweise_pruefen(paths.transkripte_dir(project), base)
    muster = os.path.join(paths.transkripte_dir(project), glob.escape(base) + ".*")
    # `sorted`, weil `glob.glob` laut Doku eine BELIEBIGE Reihenfolge liefert — sie haengt am
    # Dateisystem. GEMESSEN (WSL/ext4, 5 frische Verzeichnisse, Dateien in der Reihenfolge
    # `S1.json`, `S1.edit.json` angelegt): glob liefert **5/5** `['S1.json', 'S1.edit.json']`,
    # also die ANLAGE-Reihenfolge; NTFS liefert dieselben zwei alphabetisch, also umgekehrt.
    # Fuer die Produktion ist das gleichgueltig; fuer einen Test, der eine bestimmte Datei
    # belegt, nicht: er waere auf einer Plattform gruen und auf der anderen rot, ohne dass sich
    # am Verhalten etwas aendert. Deterministisch ist billiger als ein Test, der nach Wirt
    # schwankt.
    gefunden = [p for p in glob.glob(muster) if os.path.isfile(p) and not p.endswith(".lock")]
    # `.weg`-Reste sind KEINE Dateien der Aufnahme mehr, sondern Ueberbleibsel eines frueheren,
    # abgebrochenen Laufs. Sie wandern in `reste` statt in `treffer`, und das ist keine Kosmetik:
    # `len(treffer)` ist der Rueckgabewert, und `delete_file` liest ihn ZWEIMAL — als Zahl in der
    # Antwort („geloescht: N") und als 404-Entscheidung. In `treffer` gezaehlt meldete eine
    # Aufnahme, von der nur noch Reste da sind, ein munteres „1 geloescht" statt des richtigen
    # 404, und die Zahl behauptete Dateien, die es als Aufnahme nicht mehr gab.
    bekannte_basen = _bekannte_aufnahmebasen(project)
    treffer = sorted(p for p in gefunden if _transkript_gehoert_zu(p, base, bekannte_basen))
    reste = sorted(p for p in gefunden if p.endswith(".weg") and _weg_aufnahme(p) == base)
    if mit_audio:
        adir = paths.audio_dir(project)
        treffer += [os.path.join(adir, base + ext) for ext in AUDIO_EXT
                    if os.path.isfile(os.path.join(adir, base + ext))]
        # Liegengebliebene Reservierungen der AUDIO-Seite aus einem abgestuerzten Lauf: das
        # `<base>.*`-Glob oben erreicht sie NICHT (anderer Ordner), und `find_audio` sucht
        # exakte `base + ext`-Namen. Ohne diese Zeile bliebe eine grosse Tonspur unsichtbar und
        # dauerhaft liegen — der teuerste Rest von allen.
        reste += sorted(p for p in glob.glob(os.path.join(adir, glob.escape(base) + ".*.weg"))
                        if os.path.isfile(p) and _weg_aufnahme(p) == base)
        # Ein 404 darf keinen versteckten Nutzertext zerstoeren: ohne sichtbare Aufnahme
        # gibt es nichts gezielt zu loeschen, selbst wenn alte Sicherungen uebrig sind.
        if not treffer:
            return 0
    # Reste erst NACH erfolgreichem Entfernen der sichtbaren Aufnahme loeschen. Sonst kann
    # schon eine blockierte Reservierung mit 409 enden, waehrend die alte Sicherung verloren
    # ist. Beim Neu-Transkribieren bleiben Reste mit unbekanntem Alter weiter erhalten.
    def reste_entfernen():
        for p in reste:
            if not mit_audio and _weg_alter(p) is None:
                continue
            with suppress(OSError):
                os.remove(p)
    # Zweistufig: erst ALLE beiseitebenennen (das ist die Reservierung und die Probe in einem),
    # dann loeschen. Der Suffix ist je Aufruf eindeutig, damit ein liegengebliebener Rest aus
    # einem frueheren Lauf das `os.rename` nicht mit FileExistsError kippt — der waere hier als
    # „in Benutzung" beschriftet und damit eine falsche Auskunft.
    weg = _weg_suffix()
    try:
        _umbenennen_oder_keines([(p, p + weg) for p in treffer], base)
    except OSError as e:
        if not _name_zu_lang(e):
            raise
        # Der Suffix haengt 24 Zeichen an (gemessen: '.1788314009.9e5252e2.weg'; seit #459
        # traegt er den Zeitstempel, vorher waren es 13). Der Ausweichpfad hier oeffnet damit
        # 11 Zeichen FRUEHER als bisher — benannt, weil an ihm die Alles-oder-nichts-Zusage
        # haengt. Nahe der 260er-Pfadgrenze kippt damit das
        # `os.rename`, waehrend `os.remove` noch ginge — vor diesem Fix liess sich die Aufnahme
        # also loeschen und danach nie wieder. Deshalb hier direkt loeschen.
        # GETRAGENER PREIS, benannt statt versteckt: fuer diesen einen Fall degradiert die
        # Alles-oder-nichts-Zusage zu best effort. Das ist die richtige Richtung — die
        # Alternative ist eine Aufnahme, die der Nutzer dauerhaft nicht loeschen kann.
        print(f"[loeschpfad] Pfad zu lang fuer die Reservierung ({base}) — direkt geloescht, "
              f"ohne Alles-oder-nichts", flush=True)
        # Gezaehlt wird hier, was WIRKLICH verschwunden ist — anders als im Hauptpfad unten.
        # Dort tragen Reste schon einen `.weg`-Namen, den keine Auflistung kennt; die Zahl
        # beschreibt also weiterhin die Sicht des Nutzers. HIER behalten sie ihre SICHTBAREN
        # Namen: `len(treffer)` meldete 200 und „geloescht: N", waehrend alles noch dasteht.
        # Mit der echten Zahl fuehrt ein vollstaendiger Fehlschlag ueber `delete_file` zu 404.
        entfernt = 0
        for p in treffer:
            with suppress(OSError):
                os.remove(p)
                entfernt += 1
        if entfernt == len(treffer):
            reste_entfernen()
        return entfernt
    # Die Wiederholungen unten laufen UNTER der Sperre von `delete_file`, und `stale` ist eine
    # Zusage ueber die HALTEDAUER (#207): wer sie ueberzieht, dem nimmt ein Warter das Lock
    # erzwungen ab — dann sind zwei Prozesse im kritischen Abschnitt, also genau der Schaden,
    # gegen den es die Sperre gibt. Ein Deckel JE DATEI reicht dafuer nicht: die Zahl der
    # Artefakte ist durch `<base>.*` unbegrenzt (`.partN.correction.json` je Block, dazu Reste),
    # und 0,2 s mal genug Dateien sprengen die 60 s aus `sperre.STALTES_ALTER`. Deshalb ein
    # GESAMTbudget ueber alle Dateien, geprueft vor jedem Schlafen.
    schluss = time.monotonic() + _WEG_GESAMT_S
    alle_geloescht = True
    for p in treffer:
        # Ab hier ist die Aufnahme aus Sicht des Nutzers weg: die Dateien liegen unter einem
        # Namen, den keine Auflistung kennt (`transcript_bases`, `_audio_bases`, `find_audio`
        # und die Galerie filtern alle auf echte Endungen). Schiefgehen kann trotzdem etwas —
        # ein Virenscanner greift eine eben umbenannte Datei moeglicherweise genau jetzt
        # (HERGELEITET — die Haeufigkeit ist hier nicht gemessen).
        #
        # Deshalb NICHT nur `suppress`: erst ein paar kurze Versuche (dieselbe Regel wie in
        # `sperre.py` — ein voruebergehender `PermissionError` ist auf Windows unter Konkurrenz
        # der NORMALFALL, kein Defekt). Bleibt danach eine liegen, faengt sie ein spaeterer
        # `_datei_weg`-Lauf DERSELBEN Aufnahme ein (`<base>.*` im transkripte-Ordner, das
        # `.weg`-Muster im audio-Ordner) — nach einem vollstaendigen `delete_file` gibt es
        # diesen Basisnamen aber nicht mehr, also nie.
        #
        # SEIT #459 laeuft `_weg_reste_aufraeumen` beim Serverstart ueber ALLE Projekte.
        # Lesbar gestempelte Reste fallen nach `_WEG_REST_ALTER` beim naechsten Start weg;
        # Reste ohne lesbaren Stempel bleiben seit #509 bis zur bewussten Bereinigung erhalten.
        geloescht = False
        for versuch in range(_WEG_VERSUCHE):
            try:
                os.remove(p + weg)
                geloescht = True
                break
            except OSError:
                if versuch + 1 == _WEG_VERSUCHE or time.monotonic() >= schluss:
                    break                     # aufgeben — die Aufnahme ist trotzdem weg
                time.sleep(_WEG_PAUSE_S)
        if not geloescht:
            alle_geloescht = False
    if alle_geloescht:
        reste_entfernen()
    return len(treffer)


# „Verarbeitung" fuer transcribe, nicht „Transkription" (#442). Der Job traegt seit der
# gestaffelten Pipeline (v0.48.0) BEIDE Arbeiten: er transkribiert und korrigiert danach
# selbst. Die Sperrmeldung sagte deshalb „Transkription laeuft", waehrend die Transkription
# laengst fertig war und gerade korrigiert wurde — wer eine falsch hochgeladene Aufnahme
# loswerden wollte, las etwas Falsches.
#
# Eine phasengenaue Meldung waere kein Wortwechsel, sondern neuer Serverzustand: hier ist nur
# die Job-ART bekannt, die Phase steht allein im Zeilenstrom und wird im Frontend geparst.
# `correct` und `fetch` behalten ihre genauen Woerter, weil die dort stimmen.
_KIND_TEXT = {"transcribe": "Verarbeitung", "correct": "Korrektur", "fetch": "Import"}


def _keine_jobs(project: str, base: str = None, active_only: bool = False,
                fertige_frei: bool = False) -> None:
    """Dateien wegzuraeumen, waehrend ein Lauf sie schreibt, ist ein Datenrennen: die
    Korrektur haelt Pfade ueber Minuten offen und schriebe die geloeschte edit.json neu.

    Mit `base` gilt die Sperre nur fuer diese Aufnahme — die uebrigen bleiben bedienbar,
    auch waehrend eine Korrektur ueber ein grosses Projekt zwanzig Minuten laeuft.
    Mit `active_only=True` (beim Loeschen) wird nur blockiert, wenn genau diese Datei
    in diesem Moment aktiv gerechnet/geschrieben wird.

    Der Text nennt den Grund und rät NICHT zum Abbrechen — bei einem Lauf, der die Aufnahme
    gerade schreibt, ist Warten fast immer die richtige Reaktion."""
    if base is None:
        offen = jobs.active_for(project)
        laufend = offen[0] if offen else jobs.vorgemerkt_fuer(project)
        wen = "Im Projekt wird"
    else:
        laufend, wen = (jobs.betrifft(project, base, active_only=active_only,
                                      fertige_frei=fertige_frei), f"„{base}“ wird")
    if laufend:
        was = _KIND_TEXT.get(laufend["kind"], laufend["kind"])
        raise HTTPException(status_code=409,
                            detail=f"{wen} gerade bearbeitet ({was} läuft) — bitte warten")


def _laeuft_mitkorrektur(project: str) -> None:
    """#441, projektweite Haelfte: seit der gestaffelten Pipeline (v0.48.0) korrigiert der
    transcribe-Job selbst mit, und die Job-Dedupe je (Projekt, Art) sieht den Konflikt
    nicht — ein manueller Korrekturlauf startete parallel auf dieselben Dateien, und
    mitten im Schreiben gibt es noch keine correction.json, also griff auch kein Skip.

    Gesperrt wird NUR, wenn der Lauf selbst korrigieren WILL: `_autocorrect_an` ist
    dieselbe Quelle, die der Lauf befragt (ihre Docstring traegt die Praemisse — der
    Server sieht dieselbe Variable). Mit TRANSKRIBOR_AUTOCORRECT=0 bleibt der manuelle
    Korrekturlauf neben der laufenden Transkription der VORGESEHENE Weg (GPU_KINDS in
    jobs.py) und wird nicht ueberblockiert. Die Anbieterlage zaehlt bewusst nicht: sie
    wird je Datei neu gefragt (#414) und waere ein Rennen — konservativ sperren, wenn
    der Lauf korrigieren will; der Fall „Kill-Switch an, aber kein Anbieter" scheitert
    ohnehin an _require_ai, sobald der Lauf vorbei ist.

    Kein drittes Flag an _keine_jobs: base=None bedeutet dort „jeder Job sperrt"
    (rename_project-Semantik), und diese Bedingung hier ist eine andere.

    **Seit #496 zaehlt auch der VORGEMERKTE Nachlauf.** `active_for` liest nur `_active`; ein
    bei belegtem Slot vorgemerkter transcribe-Lauf steht dort nicht, und ein Korrekturlauf
    konnte genau in dieses Fenster hineinstarten — er traf den Nachlauf dann spaeter an. Das
    ist der einzige Teil von #496, der nach der Praemisse-Pruefung uebrig bleibt; warum die
    Entwaffnung NICHT kam, steht in `_start_transcribe`.

    **Der Text sagt „oder ist vorgemerkt", und das ist kein Wortgeklingel** (Reviewbefund B5):
    im Vormerkungsfall zeigt `GET /api/projects` fuer dieses Projekt `active_jobs: []` — der
    Blocker ist der Whisper-Lauf eines FREMDEN Projekts. „Laeuft gerade" waere eine Absage,
    die die Oberflaeche nicht stuetzt, und sie kann so lange gelten wie der fremde Lauf."""
    if not _transcribe._autocorrect_an():
        return
    if jobs.transcribe_laeuft_oder_wartet(project):
        raise HTTPException(status_code=409,
                            detail="Im Projekt läuft oder wartet eine Transkription, die selbst "
                                   "korrigiert — bitte warten")


@app.delete("/api/projects/{project}/files/{base}")
def delete_file(project: str, base: str):
    """Eine einzelne Aufnahme samt Audio loeschen (das Projekt bleibt)."""
    _validate(project, base)
    _sicherer_projektname(project)   # sonst legt das makedirs unten ein Geisterprojekt an
    with _vorhandener_projektlebenszyklus(project):
        try:
            project = paths.vorhandener_projektname(project)
            base = paths.vorhandener_aufnahmename(project, base)
        except OSError as e:
            raise HTTPException(status_code=503,
                                detail="Dateiname kann nicht sicher aufgeloest werden") from e
        epath = _edit_path(project, base)
        tdir = paths.transkripte_dir(project)
        os.makedirs(tdir, exist_ok=True)
        with sperre.datei(epath) as gehalten:
            if not gehalten:
                raise HTTPException(status_code=503,
                                    detail="Datei kann gerade nicht sicher gelöscht werden")
            _keine_jobs(project, base, active_only=True)
            n = _datei_weg(project, base, mit_audio=True)
            if not n:
                raise HTTPException(status_code=404, detail=f"keine Datei: {base}")
            jobs.remove_base(project, base)
            # Bei zu langen Pfaden kann _datei_weg nur einen Teil entfernt haben.
            # Solange der Ton noch da ist, gehoeren ihm seine Einstellungen.
            try:
                if find_audio(project, base) is None:
                    _projekt.entferne_datei(project, base)
            except Exception as e:
                # Wie beim Umbenennen ist die Dateiaenderung bereits vollzogen.
                print(f"⚠ Datei-Einstellungen fuer „{base}“ nicht entfernt "
                      f"({type(e).__name__}: {e})", flush=True)
    return {"ok": True, "geloescht": n}


@app.post("/api/projects/{project}/files/{base}/transcribe")
def retranscribe_file(project: str, base: str):
    """Transkript neu erzeugen: Artefakte weg, dann gezielter Einzeldatei-Lauf.

    Die abgeleiteten Dateien MUESSEN mit weg: load_or_build_doc bevorzugt <base>.edit.json
    vor der Roh-JSON, ein Neu-Transkribieren zeigte sonst weiter den alten Text.

    DIESELBE `sperre.datei` wie `delete_file` — und sie ist hier erst mit dem `.weg`-Namensraum
    noetig geworden. `_keine_jobs` schuetzt gegen laufende JOBS, nicht gegen den anderen
    ENDPUNKT: zwei HTTP-Anfragen auf dieselbe Aufnahme teilten sich bis hierher kein Schloss.
    Seit `_datei_weg` liegengebliebene `.weg`-Dateien einsammelt, kann ein gleichzeitiges
    `DELETE` die laufende RESERVIERUNG dieser Neu-Transkription wegraeumen — und der Ruecklauf
    findet dann nichts mehr, was er zurueckbenennen koennte. Eine Alterspruefung waere kein
    Ersatz: `os.rename` behaelt die alte mtime (gemessen), eine frische Reservierung sieht also
    beliebig alt aus.
    Preis, benannt: der Endpunkt kann jetzt 503 antworten, wenn die Sperre nicht zu holen ist —
    genau wie `delete_file` seit je."""
    _validate(project, base)
    _sicherer_projektname(project)   # ein Lauf ERZEUGT den vergifteten Strom (#416)
    with _vorhandener_projektlebenszyklus(project):
        if not find_audio(project, base):
            raise HTTPException(status_code=404, detail=f"kein Audio: {base}")
        # `sperre.datei` legt sein Lock NEBEN die Datei und braucht das Elternverzeichnis —
        # `create_project` legt aber nur `audio/` an. Ein Projekt mit Ton, aber ohne
        # `transkripte/` braucht den Ordner vor der Dateisperre.
        os.makedirs(paths.transkripte_dir(project), exist_ok=True)
        with sperre.datei(_edit_path(project, base)) as gehalten:
            if not gehalten:
                raise HTTPException(
                    status_code=503,
                    detail="Aufnahme kann gerade nicht sicher neu transkribiert werden")
            _keine_jobs(project, base)
            _datei_weg(project, base, mit_audio=False)
            job_id, started, vorgang = _start_transcribe(project, base=base)
    return {"job_id": job_id, "started": started, "vorgang": vorgang}


class RenameBody(BaseModel):
    name: str


# Wie viele Namen (`Name`, `Name-2`, … `Name-99`) das Umbenennen einer Aufnahme durchprobiert,
# bevor es mit 409 aufgibt. Eine Obergrenze, damit ein Verzeichnis voller Dubletten keine
# unbegrenzte Schleife unter der Dateisperre bedeutet.
_UMBENENNEN_VERSUCHE = 99


def _neuer_name(roh: str) -> str:
    try:
        return paths.safe_aufnahmename(roh.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="ungültiger Name")


def _ziel_frei(alt: str, neu: str) -> bool:
    """Ist `neu` als Ziel frei?

    `not os.path.exists(neu)` allein reicht auf Windows NICHT: das Dateisystem ist dort
    case-insensitiv, beim reinen Gross-/Kleinschreibungswechsel ("weistannen" ->
    "Weisstannen") zeigt exists() also auf genau den Ordner, den man gerade umbenennt —
    und die Aktion scheiterte mit „gibt es schon“. samefile() trennt die beiden Faelle."""
    if not os.path.exists(neu):
        return True
    return os.path.exists(alt) and os.path.samefile(alt, neu)


def _doc_felder(pfad: str, **felder: str) -> None:
    """`base`/`project`/`audio` in einer edit.json nachziehen.

    Die drei stehen IM Dokument (edit_model.build_edit_doc), und render_md macht aus `base`
    den Titel — ohne das truege der naechste Markdown-Export den alten Namen. Fehlt die Datei
    oder ist sie kaputt, bleibt sie unangetastet: ein Umbenennen soll nicht daran scheitern,
    die Dateien auf der Platte sind der wichtigere Teil."""
    try:
        doc = _json_objekt(pfad)          # Nicht-Objekt = kaputt, sonst wirft `.update`
        doc.update(felder)
        # Der Schreibvorgang gehoert MIT in den try: `json.dumps` stirbt an einem einzelnen
        # Surrogat im Dokument (UnicodeEncodeError, auch ein ValueError). Diese Funktion
        # laeuft in `rename_file` NACH dem `os.rename` — ein Wurf hier meldete dem Aufrufer
        # einen Fehler fuer ein bereits erledigtes Umbenennen. Die Zusage im Docstring gilt
        # jetzt fuer beide Haelften, nicht nur fuers Lesen (#190-Review).
        paths.atomic_write(pfad, json.dumps(doc, ensure_ascii=False, indent=1))
    except (OSError, ValueError) as e:     # ValueError deckt auch UnicodeDecodeError (#190)
        print(f"⚠ {os.path.basename(pfad)} nicht nachgezogen ({type(e).__name__}: {e})",
              flush=True)
        return


@app.post("/api/projects/{project}/rename")
def rename_project(project: str, body: RenameBody):
    """Projekt umbenennen = Ordner umbenennen. Die Aufnahmen wandern mit, nichts wird neu
    gerechnet — der Projektname steht nirgends ausser im Ordnernamen und in `project` der
    edit.json."""
    _validate(project)
    if _ist_lifecycle_lock_ordner(project):
        raise HTTPException(status_code=400, detail="Projektname ist fuer interne Sperren reserviert")
    neu = _sicherer_projektname(body.name)   # Zielname im Markenraum? (#416)
    with _projektlebenszyklen(project, neu):
        if not os.path.isdir(paths.project_dir(project)):
            raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
        return _rename_project_unter_projektlebenszyklus(project, neu)


def _rename_project_unter_projektlebenszyklus(project: str, neu: str):
    """Benennt ein Projekt um; der Aufrufer haelt Quelle und Ziel."""
    _keine_jobs(project)
    alt_dir = paths.project_dir(project)
    if not os.path.isdir(alt_dir):
        raise HTTPException(status_code=404, detail="kein Projekt")
    neu_dir = paths.project_dir(neu)
    if not _ziel_frei(alt_dir, neu_dir):
        raise HTTPException(status_code=409, detail="Projekt existiert bereits")
    if neu != project:
        # Dieselbe Wache wie beim Umbenennen einer Aufnahme (#467) — die NACHBARSTELLE, denn
        # ein Fix an einer Stelle ist kein Fix der Klasse: auch hier ist der Zielname
        # Nutzereingabe, auch hier lief der `OSError` bisher ungefangen in einen 500er.
        # Gemessen: ein zu langer VERZEICHNISname wirft auf NTFS denselben `errno=22 /
        # winerror=123` wie ein Dateiname, auf ext4 dasselbe `ENAMETOOLONG` — der Fall
        # verhaelt sich also nicht anders, nur die Wache fehlte.
        try:
            os.rename(alt_dir, neu_dir)
        except OSError as e:
            grund = _unbrauchbarer_zielname(e, neu)
            if grund is None:
                raise
            raise HTTPException(status_code=400, detail=grund) from None
    for b in paths.transcript_bases(neu):
        _doc_felder(_edit_path(neu, b), project=neu)
    return {"ok": True, "name": neu}


@app.post("/api/projects/{project}/files/{base}/rename")
def rename_file(project: str, base: str, body: RenameBody):
    """Eine Aufnahme umbenennen: Audio UND alle abgeleiteten Dateien in einem Zug.

    Der Basisname IST die Verbindung zwischen Ton und Transkript — eines allein umzubenennen
    zerreisst sie. Erst wird die ganze Liste auf Kollisionen geprueft und dann umbenannt:
    auf halbem Weg abzubrechen liesse eine Aufnahme zurueck, die es zweimal halb gibt."""
    _validate(project, base)
    _sicherer_projektname(project)   # sonst legt das makedirs unten ein Geisterprojekt an
    neu = _neuer_name(body.name)
    with _vorhandener_projektlebenszyklus(project):
        return _rename_file_unter_projektlebenszyklus(project, base, neu)


def _rename_file_unter_projektlebenszyklus(project: str, base: str, neu: str):
    """Benennt eine Aufnahme um; der Aufrufer haelt den Projekt-Lebenszyklus."""
    # DIESELBE `sperre.datei` wie `delete_file` und `retranscribe_file` — der dritte Endpunkt
    # fehlte, und `_keine_jobs` schuetzt nur gegen JOBS, nicht gegen den Nachbar-ENDPUNKT.
    # Konkret: ein gleichzeitiges DELETE raeumt eine Datei zwischen `_ziel_frei` und dem
    # `os.rename` weg; das Umbenennen scheitert dann mit `FileNotFoundError` — ein `OSError`,
    # aber KEIN `PermissionError`, also 500 statt 409 — und der Ruecklauf schriebe in einen
    # Platz zurueck, den der andere Endpunkt gerade freigegeben hat.
    # `os.makedirs` VOR der Sperre ist die Lehre aus Runde 6: `sperre.datei` braucht das
    # Elternverzeichnis, und `create_project` legt nur `audio/` an.
    os.makedirs(paths.transkripte_dir(project), exist_ok=True)
    with sperre.datei(_edit_path(project, base)) as gehalten:
        if not gehalten:
            raise HTTPException(status_code=503,
                                detail="Aufnahme kann gerade nicht sicher umbenannt werden")
        # INNERHALB der Sperre, wie bei `delete_file` und `retranscribe_file` — und das ist
        # keine Kosmetik, sondern die Antwort auf „was erlaubt die Reparatur NEU?": VOR der
        # Sperre gefragt lag zwischen Antwort und `os.rename` frueher nur die Trefferliste,
        # seit der Sperre aber eine Wartezeit von bis zu `sperre.STALTES_ALTER` (60 s). In
        # diesem Fenster kann ein Lauf fuer denselben Basisnamen starten, und dann benennt
        # `_umbenennen_oder_keines` Dateien um, die ein Job gerade schreibt — genau das
        # Rennen, das `_keine_jobs` ausschliessen soll. Die Sperre hat das Fenster also erst
        # geschaffen; sie schliesst es nur, wenn die Frage INNERHALB gestellt wird.
        # Die `HTTPException` verlaesst das `with` und gibt die Sperre frei — dasselbe
        # Verhalten wie bei den zwei Nachbarn, nichts Neues.
        # `fertige_frei`: eine im laufenden Lauf schon ganz erledigte Aufnahme darf umbenannt
        # werden (siehe `jobs.betrifft`) — nur hier, `retranscribe_file` behaelt den weiten Bereich.
        _keine_jobs(project, base, fertige_frei=True)
        tdir = paths.transkripte_dir(project)
        # glob.escape wie in _datei_weg: safe_name laesst `[` durch, der URL-Import legt
        # "Video [dQw4w9].m4a" an, und ungeschuetzt liest glob das `[` als Zeichenklasse.
        # `sorted` aus demselben Grund wie in `_datei_weg` — und diese Zeile fehlte dort zuerst:
        # der Fix ging in EINE der beiden Globs und liess die andere zufaellig. Auf ext4 liefert
        # `glob.glob` die Anlage-Reihenfolge (5/5 gemessen), auf NTFS die alphabetische; damit
        # entschied das Dateisystem, WELCHE Datei zuerst umbenannt wird und welche bei einem
        # Fehlschlag im Ruecklauf landet. Der eigene Test fiel darueber im ubuntu-Bein der CI um.
        # Es haengt aber mehr daran als ein Test: zwei gleichzeitige Anfragen auf dieselbe Aufnahme
        # enden nur dann sauber, wenn BEIDE dieselbe Reihenfolge gehen — der Verlierer scheitert
        # dann an Datei 1 mit leerem `gemacht`. Bei zufaelliger Reihenfolge ist das nicht zugesichert.
        # Derselbe Filter wie in `_datei_weg`: `.lock` gehoert der Sperre und keiner Aufnahme, und
        # ein VERZEICHNIS mit passendem Namen wuerde hier mitumbenannt.
        #
        # Gestempelte `.weg`-Reste bleiben seit #459 draussen: der Startlauf raeumt sie nach
        # der Frist auf. Eindeutig zuordenbare Reste ohne lesbaren Stempel wandern seit #509
        # mit, damit ein spaeteres gezieltes Loeschen sie noch findet. Mehrdeutige bleiben
        # an ihrem Platz, statt moeglicherweise den Text einer Nachbaraufnahme mitzunehmen.
        #
        # Gestempelte Reste mitwandern zu lassen waere schaedlich: der Startlauf darf sie ohne
        # diese `sperre.datei` loeschen, auch zwischen Glob und `os.rename`. Bei unbekanntem
        # Alter tut er das nicht; nur fuer diese Reste ist das Mitwandern sicher.
        _abweichende_schreibweise_pruefen(tdir, base)
        bekannte_basen = _bekannte_aufnahmebasen(project)
        treffer = sorted(p for p in glob.glob(os.path.join(tdir, glob.escape(base) + ".*"))
                         if os.path.isfile(p) and _transkript_gehoert_zu(p, base, bekannte_basen))
        adir = paths.audio_dir(project)
        treffer += [os.path.join(adir, base + ext) for ext in AUDIO_EXT
                    if os.path.exists(os.path.join(adir, base + ext))]
        if not treffer:
            raise HTTPException(status_code=404, detail=f"keine Datei: {base}")
        # Die Sicherung gehoert zur Aufnahme, auch wenn ihr Name aus einer alten Version
        # stammt. Im selben Alles-oder-nichts-Rename mitnehmen, damit DELETE unter dem neuen
        # Basisnamen sie spaeter erreicht; fuer `umbenannt` zaehlt sie weiterhin nicht.
        for ordner in (tdir, adir):
            treffer += sorted(p for p in glob.glob(os.path.join(
                ordner, glob.escape(base) + ".*.weg"))
                if os.path.isfile(p) and _weg_alter(p) is None
                and _weg_aufnahme(p) == base)
        def paare_fuer(kandidat: str):
            """(Paare, None), wenn `kandidat` als Name frei ist, sonst (None, belegter Dateiname)."""
            # Eine fremde Aufnahme, die nur Artefakte traegt, deren Endung die eigene nicht hat
            # (nur `Antonia.json` ohne Ton, oder nur `Antonia.wav` ohne Transkript), kollidiert mit
            # keiner eigenen Zieldatei — sie ist trotzdem eine Aufnahme der Dateiliste, und der
            # eigene Ton wanderte daneben (zwei Toene bzw. fremder Text ueber fremdem Ton).
            # Dieselbe Menge, die `_transkript_gehoert_zu` fuer die Zuordnung benutzt. Sie kennt
            # NICHT jedes Sidecar (`.edit.json`, `.correction.json`, `.diar.json` zaehlen nicht,
            # belegt durch `test_bekannte_aufnahmebasen_kennt_nur_manche_endungen`) — die
            # Einzelpruefung unten bleibt deshalb fuer genau diese Faelle.
            form = paths.namensform(kandidat)
            if form != paths.namensform(base) and form in bekannte_basen:
                return None, kandidat
            paare = []
            for p in treffer:
                rest = os.path.basename(p)[len(base):]      # ".edit.json", ".mp3", ".part1.correction.json"
                ziel = os.path.join(os.path.dirname(p), kandidat + rest)
                if not _ziel_frei(p, ziel):
                    return None, kandidat + rest
                paare.append((p, ziel))
            # `_doc_felder` schreibt nach dem Umbenennen `base`/`audio` in `<kandidat>.edit.json`.
            # Hat die eigene Aufnahme kein edit.json, steht dieses Ziel nicht in `paare` — ein
            # vorhandenes, verwaistes (CodeRabbit, major) gehoert dann einer fremden Aufnahme und
            # darf nicht umgeschrieben werden. `.edit.json` zaehlt nicht zu den Endungen, an denen
            # `bekannte_basen` eine Aufnahme erkennt, die Pruefung oben sieht es also nicht.
            doc = _edit_path(project, kandidat)
            if os.path.exists(doc) and not any(os.path.samefile(doc, z) for _, z in paare
                                               if os.path.exists(z)):
                return None, kandidat + ".edit.json"
            return paare, None

        # Ein belegter Name ist kein Fehler, den der Nutzer ausbaden soll: zwei verschiedene
        # Menschen heissen Antonia. Dasselbe Schema wie `fetch.unique_base` (`Name-2`, `Name-3`),
        # und die Antwort traegt den VERGEBENEN Namen — das Frontend sagt ihn an.
        wunsch = neu
        for versuch in range(1, _UMBENENNEN_VERSUCHE + 1):
            kandidat = wunsch if versuch == 1 else f"{wunsch}-{versuch}"
            if versuch > 1 and paths.namensform(kandidat) == paths.namensform(base):
                # Die Durchnummerierung ist bei der Aufnahme SELBST angekommen (`Antonia-2`
                # wuenscht sich `Antonia`, das belegt ist): der Name bleibt. Sonst wuerde sie auf
                # sich selbst umbenannt (`_ziel_frei` meldet die eigene Datei per samefile als
                # frei), das Dokument neu geschrieben — der naechste Autosave liefe in einen
                # falschen 409 — und die weiterlebende Aufnahme im Lauf als geloescht gebucht.
                return {"ok": True, "name": base, "umbenannt": 0, "durchnummeriert": True}
            paare, belegt = paare_fuer(kandidat)
            if paare is not None:
                neu = kandidat
                break
        else:
            raise HTTPException(status_code=409, detail=f"gibt es schon: {belegt}")
        # Die Kollisionspruefung oben beantwortet „ist der Zielname frei?" — sie sieht keine
        # offenen Griffe. Genau daran zerbrach die Schleife: gemessen blieb `A_fremd_neu.json`
        # neben `A_fremd.raw.txt` liegen, die Aufnahme gab es zweimal halb (#451). Alles oder
        # nichts, mit Ruecklauf.
        # #467: ohne diesen Fang reicht `_umbenennen_oder_keines` jeden Nicht-`PermissionError`
        # durch, und der Endpunkt antwortet 500 — „im Server ist etwas kaputt", obwohl der
        # Nutzer nur einen Namen eingegeben hat, den das Dateisystem nicht annimmt. Der
        # Rueckzug ist zu diesem Zeitpunkt bereits gelaufen (die Funktion dreht vor dem
        # `raise` zurueck), es liegt also nichts halb um. `HTTPException` ist kein `OSError`
        # und faellt an diesem Fang vorbei — der 409 aus dem belegten Zugriff bleibt.
        try:
            _umbenennen_oder_keines(paare, base)
        except OSError as e:
            grund = _unbrauchbarer_zielname(e, neu)
            if grund is None:
                raise
            raise HTTPException(status_code=400, detail=grund) from None
        audio = find_audio(project, neu)
        _doc_felder(_edit_path(project, neu), base=neu,
                    audio=os.path.basename(audio) if audio else "")
        # Korrekturen und Sprechertrennung tragen `base` ebenfalls; mit dem alten Namen
        # darin weist `_transkript_gehoert_zu` jedes weitere Umbenennen, Loeschen und
        # Neu-Transkribieren mit 409 ab.
        # Geprueft wird die ENDUNG (`rest`), nicht der Zielname: eine Aufnahme namens
        # `B.diar` hat sonst ihre Roh-JSON `B.diar.json` hier mitgetroffen.
        # Die mtime bleibt stehen: correct.py vergleicht sie mit der Roh-JSON, um
        # veraltete Sidecars zu verwerfen — ein Umbenennen darf sie nicht verjuengen.
        for p, ziel in paare:
            rest = os.path.basename(p)[len(base):]
            if rest.endswith(".correction.json"):
                felder = {"base": neu}
            elif rest == ".diar.json":
                felder = {"base": neu, "audio": os.path.basename(audio) if audio else ""}
            else:
                continue
            try:
                st = os.stat(ziel)
                bisher = _json_objekt(ziel).get("base")
            except (OSError, ValueError):
                continue
            # Nur den EIGENEN Namen umschreiben. Ein verwaister fremder Name (#685) bleibt
            # stehen: sonst wuerde eine von cmd_apply als fremd abgelehnte Korrektur durch
            # das Umbenennen zur eigenen und beim naechsten Lauf uebernommen.
            if isinstance(bisher, str) and paths.namensform(bisher) != paths.namensform(base):
                print(f"↷ {os.path.basename(ziel)}: base \"{bisher}\" bleibt (verwaist)",
                      flush=True)
                continue
            _doc_felder(ziel, **felder)
            with suppress(OSError):
                os.utime(ziel, ns=(st.st_atime_ns, st.st_mtime_ns))
        # Die Datei-Einstellungen (Sprache, Sprecherzahl, Tiefe) liegen in `projekt.json` unter dem
        # NAMEN der Aufnahme (#714): ohne diesen Schritt blieb der Eintrag beim alten Namen liegen,
        # und die umbenannte Aufnahme fiel still auf die Projekt-Standards zurueck. Mit dem
        # VERGEBENEN Namen (`neu` ist nach der Durchnummerierung `Antonia-2`, nicht der getippte).
        # Ein Fehler hier laesst das Umbenennen NICHT scheitern: die Dateien liegen schon um, ein
        # Fehlschlag waere eine falsche Auskunft (ein zweiter Versuch fuende die Aufnahme unter dem
        # alten Namen gar nicht mehr: 404), und er liesse das Umhaengen im laufenden Job darunter
        # aus. Deshalb `Exception` und nicht nur `OSError`/`ValueError` wie bei `_doc_felder`:
        # `json.load` wirft bei tief verschachteltem JSON einen `RecursionError` (am Review gemessen,
        # 500 nach vollzogenem Umbenennen). Der Eintrag bleibt dann unter dem alten Namen liegen —
        # derselbe Zustand wie vor diesem Fix.
        try:
            _projekt.umbenennen_datei(project, base, neu)      # bei gleichem Namen ein No-op
        except Exception as e:
            print(f"⚠ Datei-Einstellungen nicht nach „{neu}“ uebernommen "
                  f"({type(e).__name__}: {e})", flush=True)
        # Ein laufender Job fuehrt die Aufnahme unter dem neuen Namen weiter (umgehaengt, nicht
        # entfernt: sonst kennte er `neu` nicht, und „Neu transkribieren“ ginge daneben durch), und
        # der ALTE Name wird dort eine entfernte Identitaet (#479/#489). Erst NACH dem gelungenen
        # Umbenennen, wie beim Loeschen.
        if neu != base:
            jobs.rename_base(project, base, neu)
        # `umbenannt` nennt dem Nutzer die Dateien SEINER Aufnahme, nicht unsichtbare
        # Ueberbleibsel — dieselbe Regel wie `geloescht` in `_datei_weg`.
        #
        # Seit #509 stehen alte Sicherungen ebenfalls in `paare`, bleiben fuer die Anzahl aber
        # unsichtbar: `umbenannt` beschreibt die sichtbaren Dateien der Aufnahme.
        return {"ok": True, "name": neu,
                "umbenannt": sum(1 for p, _ in paare if not p.endswith(".weg")),
                # Der Server sagt selbst, ob er durchnummeriert hat: das Frontend vergleichen zu
                # lassen, ginge bei Namen schief, die Pythons strip() und JavaScripts trim()
                # verschieden behandeln.
                "durchnummeriert": neu != wunsch}


@app.get("/api/projects/{project}/files/{base}")
def get_file(project: str, base: str):
    _validate(project, base)
    with _projektlebenszyklus(project):
        return {**load_or_build_doc(project, base), "projektinstanz": _projektinstanz(project)}


@app.get("/api/projects/{project}/audio/{base}")
def get_audio(project: str, base: str):
    _validate(project, base)
    audio = find_audio(project, base)
    if not audio:
        raise HTTPException(status_code=404, detail="kein Audio")
    return FileResponse(audio)  # Starlette FileResponse unterstützt HTTP-Range


@app.get("/api/projects/{project}/audio/{base}/waveform")
def get_audio_waveform(project: str, base: str):
    _validate(project, base)
    audio = find_audio(project, base)
    if not audio:
        raise HTTPException(status_code=404, detail="kein Audio")
    try:
        return waveform.get_waveform(audio)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="kein Audio") from None
    except (ValueError, OSError, FFmpegError):
        raise HTTPException(status_code=422, detail="Wellenform konnte nicht geladen werden") from None


# Sentinel fuer „der Client hat gar keinen Stand mitgeschickt" — unterscheidbar von `""`
# („noch keine Datei"), denn das ist eine echte Erwartung. Ein eigenes Objekt statt `None`,
# damit ein durchgereichtes `None` aus einem JSON-Rumpf nicht als Verzicht durchginge.
_KEIN_VORBEHALT = object()


def _pruefe_und_schreibe(project: str, base: str, doc: dict, erwartet, projektinstanz: str) -> str:
    """Bindet den Save an dieselbe Projektinstanz, die der Client geladen hat."""
    with _projektlebenszyklus(project):
        pdir = paths.project_dir(project)
        if not os.path.isdir(pdir):
            raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
        if projektinstanz != _projektinstanz(project):
            raise HTTPException(status_code=410,
                                detail="Projekt wurde inzwischen gelöscht und neu angelegt")
        return _pruefe_und_schreibe_unter_projektlock(project, base, doc, erwartet)


def _pruefe_und_schreibe_unter_projektlock(project: str, base: str, doc: dict, erwartet) -> str:
    """Stand pruefen UND schreiben unter EINER Sperre — sonst bleibt #160 als schmales
    Fenster offen (CodeRabbit an PR #278).

    Zwischen `_dateistand()` und `atomic_write()` liegen `json.dumps` des ganzen Dokuments und
    ein vollstaendiges `render_md` — bei einem langen Transkript **Millisekunden**, nicht
    Mikrosekunden. Landet `correct.cmd_apply` genau darin, hat der Vergleich schon zugestimmt
    und der Schreibvorgang ueberbuegelt die frische Korrektur: exakt der Schaden aus #160, nur
    durch ein schmaleres Tor. Das Issue selbst nennt diesen Weg („der Sperrgedanke aus #134,
    eine Ebene hoeher").

    **Die Sperre wirkt nur, weil `correct.cmd_apply` dieselbe nimmt** — eine Sperre, die nicht
    alle Schreiber nehmen, ist keine (dieselbe Regel wie bei `settings.save`). Beide sperren
    auf denselben Pfad, die `edit.json`.

    Laeuft synchron und wird vom Handler ueber `run_in_threadpool` gerufen: `sperre.datei`
    wartet mit `sleep`, und das im Ereignisfaden zu tun hielte den ganzen Server an. Der
    sync-`def`-Weg von `put_settings` geht denselben Weg, nur ueber FastAPIs Automatik.

    `stale` bleibt beim Standard: der Abschnitt ist ein Render plus zwei Schreibvorgaenge und
    nimmt KEINE weitere Sperre — die #207-Rechnung („`stale` ist die Zusage ueber die eigene
    Haltedauer") geht also ohne Zuschlag auf.
    """
    epath = _edit_path(project, base)
    # VOR der Sperre: `sperre.datei` verlangt ein vorhandenes Elternverzeichnis.
    tdir = paths.transkripte_dir(project)
    pdir = paths.project_dir(project)
    if not os.path.isdir(pdir):
        raise HTTPException(status_code=404, detail="Projekt nicht gefunden")
    try:
        # Nur das Blatt anlegen: ein spaeter PUT darf die geloeschte Projektwurzel
        # auch dann nicht wiederherstellen, wenn DELETE nach der Pruefung oben endet.
        try:
            os.mkdir(tdir)
        except FileExistsError:
            if not os.path.isdir(tdir):
                raise
        with sperre.datei(epath):
            if erwartet is not _KEIN_VORBEHALT and erwartet != _dateistand(epath):
                raise HTTPException(
                    status_code=409,
                    detail="Die Datei wurde inzwischen von aussen geändert "
                           "(vermutlich ist eine Korrektur fertig geworden).")
            # Hier drin, nicht davor: der Zweig legt eine Datei beiseite, und die erste Rettung
            # gewinnt — ein abgelehnter Schreibvorgang darf keinen Seiteneffekt hinterlassen.
            if doc.pop("selbstgeheilt", None) and _ist_unlesbar(epath):
                paths.beiseitelegen(epath)
            doc["human_edited"] = True
            paths.atomic_write(epath, json.dumps(doc, ensure_ascii=False, indent=1))
            paths.atomic_write(_md_path(project, base), render_md(doc))
            return _dateistand(epath)
    except FileNotFoundError as e:
        if not os.path.isdir(pdir):
            raise HTTPException(status_code=404, detail="Projekt nicht gefunden") from e
        raise


@app.put("/api/projects/{project}/files/{base}")
async def save_file(project: str, base: str, request: Request):
    _validate(project, base)
    # Die Namensregel gilt auch fuer alte Editor-Tabs auf reservierten Projektnamen.
    _sicherer_projektname(project)
    doc = await request.json()
    # Trust-Boundary: der Rumpf kommt vom Client. Ein JSON-Array kam bisher bis zum
    # `doc["human_edited"] = True` durch und endete als 500 (TypeError) — dieselbe Wache wie
    # `_json_objekt` beim Lesen, nur auf der Schreibseite.
    if not isinstance(doc, dict):
        raise HTTPException(status_code=400,
                            detail=f"JSON-Objekt erwartet, {type(doc).__name__} bekommen")
    # Die Kennung kommt ausschliesslich aus GET und darf nie in der edit.json landen. Ein
    # fehlender oder alter Browser-Tab kann nach DELETE + gleichnamigem POST sonst seine alte
    # Fassung in die neue Projektinstanz schreiben.
    projektinstanz = doc.pop("projektinstanz", None)
    if not isinstance(projektinstanz, str) or not projektinstanz:
        raise HTTPException(status_code=410,
                            detail="Projektinstanz fehlt oder ist nicht mehr gültig")
    # Optimistisches Sperren (#160). Der Editor speichert 800 ms nach dem letzten Tastendruck;
    # wird eine Korrektur fertig, waehrend ein PUT schon unterwegs ist, landete er DANACH und
    # ersetzte die frische edit.json — ein kompletter Lauf weg, ohne eine Zeile im Protokoll.
    # Der Browser kann eine laufende Anfrage nicht zurueckholen, also muss der Server ablehnen.
    #
    # `pop`, nicht `get` — dieselbe Regel wie bei `selbstgeheilt`: das Feld beschreibt den
    # ZUSTAND der Datei, geschrieben stuende es in der Datei, deren Zustand es beschreibt.
    #
    # **Fehlender dateistand-Schluessel heisst „ohne Vorbehalt schreiben"** und ist kein
    # Versehen: Aufrufer mit gueltiger `projektinstanz` koennen so bewusst ueberschreiben.
    # Wer im Editor „meine Fassung behalten" waehlt, schickt das Feld einfach nicht mehr
    # mit. Ein eigenes Kraft-Flag waere ein zweiter Schalter fuer dieselbe Aussage — und
    # einer, der haengenbleiben kann.
    # Unterschieden wird am SCHLUESSEL, nicht am Wert: `""` ist eine Erwartung („noch keine
    # Datei"), nur das Fehlen ist der Verzicht.
    #
    # Vor dem `selbstgeheilt`-Zweig, denn der legt eine Datei beiseite: ein abgelehnter
    # Schreibvorgang darf keinen Seiteneffekt hinterlassen.
    erwartet = doc.pop("dateistand", _KEIN_VORBEHALT)
    # Der Editor gibt zurueck, was `load_or_build_doc` ihm mitgegeben hat: „deine gespeicherte
    # Fassung war nicht lesbar" (#197). Dann liegt auf der Platte noch die unlesbare Datei, und
    # der Schreibvorgang unten wuerde sie ersetzen — dieselbe Konstellation wie bei
    # settings.json (#192), nur mit der Handarbeit eines Menschen darin. Erst beiseitelegen.
    #
    # Der Merker ist ein HINWEIS, keine Anweisung: nachgesehen wird auf der Platte
    # (`_ist_unlesbar`). Das kostet einen Parse — aber nur, wenn der Merker gesetzt ist, also
    # hoechstens einmal je geheilter Datei; unbesehen zu folgen liesse einen erfundenen Merker
    # eine GESUNDE edit.json beiseiteschieben, und weil die erste Rettung gewinnt, waere der
    # Platz danach belegt: eine spaetere, echte Beschaedigung liesse sich nicht mehr retten.
    # (CodeRabbit-CLI an PR #204 — der Weg ueber die Pruefung ist billig genug, das Argument
    # „einmal pro Tipppause waere zu teuer" galt nur fuer eine Pruefung OHNE Merker.)
    #
    # `pop`, nicht `get`: das Feld ist eine Meldung ueber den Ladevorgang, kein Bestandteil des
    # Dokuments — geschrieben gaelte die Datei beim naechsten Oeffnen fuer immer als geheilt.
    # Der neue Stand MUSS zurueck: sonst liefe der naechste Autosave gegen die eigene
    # Schreibung von gerade eben und bekaeme 409 — die Sperre schluege bei jedem zweiten
    # Speichern zu, ohne dass irgendein fremder Schreiber beteiligt waere.
    stand = await run_in_threadpool(_pruefe_und_schreibe, project, base, doc, erwartet,
                                    projektinstanz)
    return {"ok": True, "dateistand": stand}


@app.post("/api/projects/{project}/files/{base}/export")
def export_file(project: str, base: str):
    _validate(project, base)
    with _vorhandener_projektlebenszyklus(project):
        doc = load_or_build_doc(project, base)
        md = render_md(doc)
        paths.atomic_write(_md_path(project, base), md)
        return {"md": md}


@app.post("/api/projects/{project}/files/{base}/export/srt")
def export_srt(project: str, base: str, sprecher: bool = True):
    """Untertitel fuer den YouTube-Upload. Eigener Endpoint statt ?fmt= am Zwilling darueber:
    der muesste dafuer seinen Rueckgabeschluessel `md` aufgeben.

    `?sprecher=false` blendet die Sprechernamen aus. Beide Fassungen schreiben dieselbe
    `<base>.srt` — die Datei ist eine Kopie des Downloads, kein zweites Artefakt."""
    _validate(project, base)
    with _vorhandener_projektlebenszyklus(project):
        srt = render_srt(load_or_build_doc(project, base), sprecher)
        paths.atomic_write(_srt_path(project, base), srt)
        return {"srt": srt}


def _get_or_render_md(project: str, base: str) -> str | None:
    """Rendert aus lesbarem Transkript; bewahrt Alt-Markdown bei kaputter Quelle."""
    # AIRLOCK-OHNE-PLANWERKZEUG: Chat-Plan wurde vorgelegt und am 28.09.2026 freigegeben.
    md_p = _md_path(project, base)
    cached = None
    if os.path.exists(md_p):
        try:
            with open(md_p, encoding="utf-8") as fh:
                cached = fh.read()
        except OSError:
            pass
    if cached is not None:
        epath = _edit_path(project, base)
        if os.path.exists(epath):
            try:
                doc = _json_objekt(epath)
            except (OSError, ValueError):
                return cached
            if doc.get("base") != base or not isinstance(doc.get("segments"), list):
                return cached
        elif os.path.exists(_raw_path(project, base)):
            try:
                raw = _json_objekt(_raw_path(project, base))
                if not isinstance(raw.get("segments"), list) or not raw["segments"]:
                    return cached
                doc = build_edit_doc(raw, base=base, project=project, audio="")
            except (OSError, ValueError, TypeError, AttributeError):
                return cached
        else:
            return cached
        # Ein GET darf eine vorhandene, moeglicherweise handbearbeitete .md nicht ersetzen.
        try:
            return render_md(doc)
        except (AttributeError, TypeError):
            return cached
    if os.path.exists(_edit_path(project, base)) or os.path.exists(_raw_path(project, base)):
        doc = load_or_build_doc(project, base)
        md = render_md(doc)
        try:
            paths.atomic_write(md_p, md)
        except OSError:
            pass
        return md
    return None


@app.get("/api/projects/{project}/files/{base}/export/md")
def export_file_md(project: str, base: str):
    """Direkter Download der Markdown-Fassung einer einzelnen Datei."""
    _validate(project, base)
    with _vorhandener_projektlebenszyklus(project):
        return _export_file_md_unter_projektlebenszyklus(project, base)


def _export_file_md_unter_projektlebenszyklus(project: str, base: str):
    """Liefert Markdown; der Aufrufer haelt den Projekt-Lebenszyklus."""
    md = _get_or_render_md(project, base)
    if md is None:
        raise HTTPException(status_code=404, detail=f"kein Transkript vorhanden: {base}")
    filename = f"{paths.safe_aufnahmename(base)}.md"
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/projects/{project}/export/downloads")
def export_project_downloads(project: str):
    """Exportiert alle Markdown-Dateien des Projekts direkt in den Downloads-Ordner."""
    _validate(project)
    with _vorhandener_projektlebenszyklus(project):
        return _export_project_downloads_unter_projektlebenszyklus(project)


def _export_project_downloads_unter_projektlebenszyklus(project: str):
    """Exportiert Downloads; der Aufrufer haelt den Projekt-Lebenszyklus."""
    dateien = _projekt_dateien(project)
    target_dir = os.path.join(paths.downloads_dir(), paths.safe_name(project))
    os.makedirs(target_dir, exist_ok=True)
    exported = []
    for f in dateien:
        base = f["base"]
        md = _get_or_render_md(project, base)
        if md is not None:
            safe_base = paths.safe_aufnahmename(base)
            dest = os.path.join(target_dir, f"{safe_base}.md")
            paths.atomic_write(dest, md)
            exported.append(f"{safe_base}.md")
    return {
        "ok": True,
        "ziel": target_dir,
        "anzahl": len(exported),
        "dateien": exported,
    }


@app.get("/api/projects/{project}/export/zip")
def export_project_zip(project: str):
    """Packt alle Markdown-Dateien des Projekts in ein ZIP-Archiv zum Download."""
    _validate(project)
    with _vorhandener_projektlebenszyklus(project):
        return _export_project_zip_unter_projektlebenszyklus(project)


def _export_project_zip_unter_projektlebenszyklus(project: str):
    """Baut das ZIP; der Aufrufer haelt den Projekt-Lebenszyklus."""
    dateien = _projekt_dateien(project)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in dateien:
            base = f["base"]
            md = _get_or_render_md(project, base)
            if md is not None:
                safe_base = paths.safe_aufnahmename(base)
                zf.writestr(f"{safe_base}.md", md.encode("utf-8"))
    buf.seek(0)
    filename = f"{paths.safe_name(project)}_markdown.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _start_transcribe(project: str, base: str | None = None, vorgang: str | None = None):
    """Transkription anstossen; danach automatisch korrigieren via Streaming-Pipeline.

    `vorgang` ist die VORAB angelegte Nummer des URL-Imports (#557). Sie reist unveraendert
    nach `jobs.request` durch — dort ist der Parameter seit #381 der Weg durch die Rekursion,
    und er tut hier genau dasselbe: der Aufruf ist der Nachlauf DIESER Vormerkung, also traegt
    ihr Eintrag danach die Kennung des Laufs statt einer neuen Nummer. Alle anderen Aufrufer
    lassen ihn weg und bekommen das Verhalten von vorher.

    `--autocorrect` haengt hier bedingungslos dran, und das ist Absicht: ueber den Kill-Switch
    `TRANSKRIBOR_AUTOCORRECT` und den Anbieter entscheidet der LAUF (#406). Ein hier
    weggelassenes Flag waere fuer den Nutzer ununterscheidbar von "es lief einfach nichts";
    der Lauf schreibt stattdessen den Grund ins Protokoll.

    **BEWUSST NICHT entwaffnet, wenn im Projekt ein Korrekturlauf laeuft (#496,**
    **Entscheidung Marcus 2026-09-03 nach dem Review).** Der Entwurf tat genau das; die
    Praemisse traegt aber nicht: `correct.cmd_run` nimmt nur Aufnahmen MIT Roh-JSON in seinen
    Bereich (`paths.transcript_bases`, einmal fixiert), die Mitkorrektur fasst nur Aufnahmen
    OHNE an (`transcribe_project`s `offen`). Die Schreibmengen sind disjunkt — der einzige
    Weg, auf dem sie sich treffen, ist Loeschen plus gleichnamiges Neu-Anlegen, und den
    schliesst seit #523 die Identitaetspruefung in `cmd_run.one()`. Ein geteiltes
    `_glossar.json` gibt es nicht: `transcribe_project` uebergibt `correct_ai_single` kein
    `gjson` (gemessen), und ohne `gjson` baut sie keines.

    Entwaffnen haette also keinen Konflikt verhindert und einen Preis gehabt: die waehrend
    eines Korrekturlaufs hochgeladene Aufnahme bliebe roh liegen, bis jemand von Hand
    korrigiert — und das ist der Standardweg des Programms (Hochladen IST der Startschuss).
    Gefunden vom Reviewer-Subagenten (`review-buendel-a-neuweg.md`, B3), am Code nachgemessen.

    Was von #496 bleibt, steht in `_laeuft_mitkorrektur`: die VORMERKUNG."""
    cmd = [sys.executable, os.path.join(paths.ROOT, "transcribe.py"), project]
    if base:
        cmd.extend(["--only", base])
    cmd.append("--autocorrect")
    projektinstanz = _projektinstanz(project)
    return jobs.request(
        project, cmd, paths.ROOT, "transcribe", base=base, vorgang=vorgang,
        wiederholung=lambda: _gebundene_projektinstanz(project, projektinstanz),
        bindung=projektinstanz,
    )


@app.post("/api/projects/{project}/transcribe")
def transcribe(project: str):
    _validate(project)
    _sicherer_projektname(project)   # ein Lauf ERZEUGT den vergifteten Strom (#416)
    with _vorhandener_projektlebenszyklus(project):
        job_id, started, vorgang = _start_transcribe(project)
        return {"job_id": job_id, "started": started, "vorgang": vorgang}


def _require_ai():
    """Kein Korrektur-Job ohne nutzbaren Anbieter — der Riegel des automatischen Wegs steht
    seit #406 in `transcribe._autocorrect_an` bzw. direkt vor der KI-Phase in
    `transcribe.transcribe_project`.

    Ohne ihn laeuft erst `cmd_diarize` (pyannote, GPU, Minuten) und `cmd_prep` durch, bevor
    der erste LLM-Aufruf scheitert: Rechenzeit fuer ein Ergebnis, das nach der ersten Zeile
    feststand. Der Lauf endet dann zwar ehrlich rot (`correct.main` -> SystemExit(1)), aber
    eben spaet und mit dem Grund irgendwo mitten im Job-Protokoll.

    Das Gate im Frontend (`useAiReady`) ersetzt das nicht: es fragt genau einmal beim Laden
    und laesst die Knoepfe bei einem Fehler der Abfrage bewusst aktiv.

    409, nicht 400: die Anfrage ist in Ordnung, der Serverzustand nicht."""
    ok, grund = llm.available()
    if not ok:
        raise HTTPException(status_code=409, detail=grund)


@app.post("/api/projects/{project}/correct")
def correct(project: str):
    _validate(project)
    _sicherer_projektname(project)   # ein Lauf ERZEUGT den vergifteten Strom (#416)
    # Vor _require_ai wie beim Einzeldatei-Riegel: der laufende Konflikt ist die
    # aktuellere Auskunft als die Anbieterfrage (#441, projektweite Haelfte).
    with _vorhandener_projektlebenszyklus(project):
        _laeuft_mitkorrektur(project)
        _require_ai()
        projektinstanz = _projektinstanz(project)
        job_id, started, vorgang = jobs.request(
            project, [sys.executable, "-m", "webtool.correct", "run", project],
            paths.ROOT, "correct",
            wiederholung=lambda: _gebundene_projektinstanz(project, projektinstanz),
            bindung=projektinstanz)
        return {"job_id": job_id, "started": started, "vorgang": vorgang}


@app.post("/api/projects/{project}/files/{base}/correct")
def correct_file(project: str, base: str, force: bool = False):
    _validate(project, base)
    _sicherer_projektname(project)   # ein Lauf ERZEUGT den vergifteten Strom (#416)
    with _vorhandener_projektlebenszyklus(project):
        return _correct_file_unter_projektlebenszyklus(project, base, force)


def _correct_file_unter_projektlebenszyklus(project: str, base: str, force: bool):
    """Startet die Einzelkorrektur; der Aufrufer haelt den Projekt-Lebenszyklus."""
    # Zwei Schreiber auf derselben edit.json verhindern (#441, Einzeldatei-Haelfte):
    # seit der gestaffelten Pipeline (v0.48.0) korrigiert der transcribe-Job selbst mit,
    # und die Job-Dedupe je (Projekt, Art) sieht keinen Konflikt zwischen "transcribe"
    # und "correct". active_only=True wie beim Loeschen: die Datei ist nur gesperrt,
    # WAHREND der Lauf sie schreibt — der vorgesehene Parallelweg mit
    # TRANSKRIBOR_AUTOCORRECT=0 (neben einer laufenden Transkription korrigieren)
    # bleibt frei. Die projektweite Haelfte dieses Schutzes traegt der Endpunkt oben
    # als _laeuft_mitkorrektur (#441, Glied 4): Merkmal ist der Kill-Switch, nicht
    # die aktive Datei.
    #
    # Der Riegel steht VOR dem 404 (wie bei delete_file): waehrend der Lauf die Datei
    # aktiv schreibt, existiert die Roh-JSON noch NICHT — "gerade bearbeitet" ist die
    # genauere Auskunft, "kein Roh-Transkript" hiesse "erst transkribieren", waehrend
    # genau das laeuft. Am echten Pfad gemessen (Beleglauf 08-30): der 404 schlug den
    # 409 und machte den Riegel im einzigen Fenster, das er decken soll, unerreichbar.
    _keine_jobs(project, base, active_only=True)
    if not os.path.exists(_raw_path(project, base)):
        raise HTTPException(status_code=404, detail=f"kein Roh-Transkript: {base}")
    _require_ai()
    cmd = [sys.executable, "-m", "webtool.correct", "run", project, base]
    if force:
        cmd.append("--force")                     # nur nach expliziter UI-Bestätigung (human_edited)
    job_id, started = jobs.start(project, cmd, paths.ROOT, "correct", base=base)
    return {"job_id": job_id, "started": started}


class FetchBody(BaseModel):
    urls: list[str]
    # Index-parallel zu `urls` — ODER ein einzelner String, der fuer alle gilt. Die zweite
    # Form ist die bisherige Bedeutung und bleibt gueltig; sie wird VOR dem `zip` expandiert.
    # Ein Auftrag mischt Aufnahmen mit verschiedenen Sprachen (`projekt.json` haelt `sprache`
    # je Base — gemischtsprachige Projekte sind ausdruecklich vorgesehen).
    # `null` heisst „nicht gesetzt"; `""` ist ein FEHLER (400 aus `pruef_fehler`), kein Weg
    # zum Zuruecksetzen — umgekehrt zur Env-Schicht, wo `""` genau „nicht gesetzt" bedeutet.
    # Absicht: im Rumpf ist explizit besser als raten, in der Umgebung gibt es kein `null`.
    sprache: str | list[str | None] | None = None
    mehrsprachig: bool | None = None
    # Index-parallel zu `urls`; `None` = automatisch. Eine LISTE statt eines Wertes, weil ein
    # Auftrag Aufnahmen mit verschiedenen Sprecherzahlen mischt — ein Wert fuer alle waere fuer
    # die Haelfte falsch, und `num_speakers` ist exakt, keine Obergrenze (#264).
    # `StrictInt` aus demselben Grund wie in `DateiEinstellungenBody`: sonst naehme Pydantic
    # `"5"` und `5.0` an, waehrend `projekt._sprecher_wert` denselben Wert VERWIRFT.
    sprecher: list[StrictInt | None] | None = None


@app.post("/api/projects/{project}/fetch")
def fetch_urls(project: str, body: FetchBody):
    """URL-Import: laedt Audio von YouTube/Instagram und transkribiert genau diese Dateien."""
    _validate(project)
    _sicherer_projektname(project)   # der Subprozess legt den Projektordner an (fetch.py)
    # Laenge VOR dem Filtern pruefen: danach ist die Zuordnung schon verloren.
    sprecher_roh = body.sprecher if body.sprecher is not None else [None] * len(body.urls)
    if len(sprecher_roh) != len(body.urls):
        raise HTTPException(status_code=400,
                            detail="sprecher muss so viele Eintraege haben wie urls")
    # Erst EXPANDIEREN, dann filtern. Ein einzelner String gilt fuer alle URLs (die bisherige
    # Bedeutung); andersherum braeche `strict=True` unten, und ohne `strict` waere es
    # schlimmer — still gekuerzt heisst hier verschobene Zuordnung.
    if isinstance(body.sprache, list):
        sprache_roh = body.sprache
    else:
        sprache_roh = [body.sprache] * len(body.urls)
    if len(sprache_roh) != len(body.urls):
        raise HTTPException(status_code=400,
                            detail="sprache muss so viele Eintraege haben wie urls")
    # PAARWEISE filtern: leere URL-Zeilen fielen sonst nur auf der einen Seite weg und
    # verschoeben ab da JEDE Zuordnung — die 5 des Teamgespraechs landete beim 2er-Interview.
    # `strict=True` kann nach der Laengenpruefung darueber nicht mehr feuern — es steht als
    # Zusicherung da, nicht als Schutz: wer die Pruefung eines Tages verschiebt, bekommt einen
    # lauten Fehler statt einer still gekuerzten Liste, und still gekuerzt hiesse hier
    # verschobene Zuordnung (CodeRabbit-CLI).
    paare = [(u.strip(), spk, spr) for u, spk, spr
             in zip(body.urls, sprecher_roh, sprache_roh, strict=True) if u.strip()]
    urls = [u for u, _, _ in paare]
    sprecher = [spk for _, spk, _ in paare]
    sprachen_liste = [spr for _, _, spr in paare]
    if not urls:
        raise HTTPException(status_code=400, detail="keine URL angegeben")
    if len(urls) > MAX_FETCH_URLS:
        raise HTTPException(status_code=400,
                            detail=f"maximal {MAX_FETCH_URLS} URLs pro Auftrag")
    try:
        urls = [fetch_mod.check_url(u) for u in urls]   # zweite Instanz: fetch.py prueft erneut
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Sprache am Endpoint pruefen: fetch.py traegt sie erst im Subprozess ein, ein spaetes
    # Scheitern liesse den Download erst laufen. gleiche Quelle wie die PUT-Endpunkte (#139).
    # Je Eintrag, NICHT `pruef_fehler(sprache=body.sprache)`: mit einer Liste ist
    # `sprache not in SPRACHEN` ein dict-Lookup mit einer Liste -> `TypeError: unhashable
    # type` -> 500 statt 400, ausgerechnet an der Stelle, deren Zweck eine saubere Meldung
    # ist. Die alte Einzelpruefung ist deshalb ERSETZT, nicht ergaenzt.
    fehler = None
    for l in sprachen_liste:
        fehler = fehler or _sprachen.pruef_fehler(sprache=l)
    for s in sprecher:
        fehler = fehler or _sprachen.pruef_fehler(sprecher=s)
    if fehler:
        raise HTTPException(status_code=400, detail=fehler)
    # Eigene Job-Art: der Download braucht keine GPU. Als "transcribe" gefuehrt wuerde er von
    # jeder laufenden Transkription blockiert — und die laeuft seit dem Auto-Trigger oft.
    # Sprache pro geladener Base: fetch.py liest TRANSKRIBOR_FETCH_SPRACHE und traegt sie ein,
    # sobald der Basisname feststeht (die Basen kennen wir hier noch nicht).
    cmd = [sys.executable, "-m", "webtool.fetch", "--download-only", project, *urls]
    # IMMER gesetzt, auch leer — dieselbe Trust-Boundary wie bei TRANSKRIBOR_FETCH_SPRECHER
    # darunter (#298): `jobs._run_proc` baut {**os.environ, **job_env(), **env}, das explizite
    # `env` gewinnt. FEHLT der Schluessel, ueberlebt ein Altwert aus der `.env` in os.environ
    # und schlaegt auf jeden Browser-Import durch. Mit der Liste waere der Schaden groesser
    # als vorher: ein Altwert kollabierte ALLE Datei-Entscheidungen auf einen Wert.
    # `fetch._sprache_aus_env("")` liest das sauber als „nicht gesetzt" zurueck.
    env_sprache = {"TRANSKRIBOR_FETCH_SPRACHE": ",".join(l or "" for l in sprachen_liste)}
    # Als "1"/"0", weil eine Env-Variable nur Strings kennt; fetch.py liest sie zurueck.
    # IMMER gesetzt, auch leer (#298) — dieselbe Trust-Boundary wie bei SPRACHE und SPRECHER:
    # fehlt der Schluessel im expliziten `env`, ueberlebt eine `.env`-Altlast in `os.environ`
    # und schlaegt auf jeden Browser-Import durch. `""` heisst „nicht gesetzt"; eine
    # Env-Variable kennt kein `null`. Die Leseseite ist dafuer MITGEAENDERT — sie las `""`
    # bisher als `False` und haette daraus einen echten Datei-Override gemacht (#166).
    env_sprache["TRANSKRIBOR_FETCH_MEHRSPRACHIG"] = (
        "" if body.mehrsprachig is None else ("1" if body.mehrsprachig else "0"))
    # Komma-Liste, index-parallel zu den URLs; ein leeres Feld heisst „automatisch".
    #
    # IMMER gesetzt, auch wenn keine einzige Zahl dabei ist — und das ist kein Schoenheits-
    # fehler, sondern eine Trust-Boundary: `jobs._run_proc` baut die Subprozess-Umgebung als
    # `{**os.environ, **job_env(), **env}`, der Lauf erbt also alles, was beim Server steht.
    # Eine `TRANSKRIBOR_FETCH_SPRECHER`-Zeile in der `.env` (Ueberbleibsel eines CLI-Tests;
    # die Datei GEWINNT gegen die gesetzte Variable) schlaege sonst auf jeden Browser-Import
    # durch, und ein plausibler Altwert wie „3" kommt durch jede Bereichspruefung — falsche
    # Cluster, GPU-Minuten, kein Fehler. Ein leerer Wert neutralisiert das:
    # `_sprecher_aus_env("")` liefert None. Wer im Browser nichts eintraegt, meint
    # „automatisch", und diese Entscheidung schlaegt eine Altlast in der Umgebung.
    # Der CLI-Weg (`python -m webtool.fetch`) bleibt unberuehrt — dort setzt niemand `env`.
    #
    # `TRANSKRIBOR_FETCH_SPRACHE` und `TRANSKRIBOR_FETCH_MEHRSPRACHIG` gehen denselben Weg
    # (beide oben, unbedingt gesetzt). Bei MEHRSPRACHIG war es NICHT derselbe Einzeiler und
    # kam deshalb erst mit #298: `_mehrsprachig_aus_env("")` lieferte `False`, nicht `None`,
    # ein leerer Wert haette dort also einen echten Datei-Override erzeugt. Der Parser ist
    # jetzt auf dieselbe Null-Richtung umgestellt.
    env_sprache["TRANSKRIBOR_FETCH_SPRECHER"] = ",".join(
        "" if s is None else str(s) for s in sprecher)
    with _vorhandener_projektlebenszyklus(project):
        return _fetch_starten_unter_projektlebenszyklus(project, cmd, env_sprache)


def _fetch_starten_unter_projektlebenszyklus(project: str, cmd: list[str], env_sprache: dict):
    """Registriert Import und Nachlauf; der Aufrufer haelt den Projekt-Lebenszyklus."""
    # DIE NUMMER ENTSTEHT VOR DEM JOB (#557) — das ist der ganze Trick, und der Vorgaenger
    # scheiterte genau daran, es andersherum zu versuchen.
    #
    # Der `then`-Rueckruf ist der fuenfte Weg, auf dem eine Vormerkung entstehen kann, und der
    # einzige, dessen RUECKGABEWERT niemand lesen kann: er laeuft, lange nachdem die Antwort
    # beim Browser war. Ein erster Anlauf schrieb die Nummer deshalb NACHTRAEGLICH auf den
    # fetch-Job — wirkungslos, wie der kalte Pruefer gezeigt hat: der Provider nimmt einen Job
    # beim ersten terminalen Poll aus der Abfrage und fragt ihn nie wieder, und der Rueckruf
    # laeuft ERST danach. Es gaebe genau eine Antwort, in der die Nummer stehen koennte, und
    # die kann vor dem Schreiben liegen.
    #
    # Vorher angelegt gibt es das Fenster gar nicht: die Nummer steht schon, bevor der erste
    # Prozess laeuft, und geht in DIESER Antwort mit.
    projektinstanz = _projektinstanz(project)
    nummer = jobs.vormerken(project, "transcribe")
    # Wirft `jobs.start`, bliebe die eben angelegte Nummer liegen — und eine offene Vormerkung
    # ist prune-immun (`_prune_locked` wirft sie NIE, mit Absicht). Seit die Nummer je IMPORT
    # entsteht statt je `_pending`-Schluessel, kostet so ein Leck einen Eintrag pro Anfrage
    # statt einen pro Schluessel; das ist der einzige Weg dieser Art, den dieser Endpunkt
    # selbst schliessen kann. Der Wurf geht unveraendert weiter — er ist ein echter Fehler.
    try:
        job_id, started = jobs.start(project, cmd, paths.ROOT, "fetch",
                                     then=lambda: _fetch_nachlauf(
                                         project, nummer, projektinstanz),
                                     sonst=lambda: jobs.vorgang_verwerfen(nummer),
                                     env=env_sprache)
    except BaseException:
        jobs.vorgang_verwerfen(nummer)
        raise
    # Getrennte Variable, nicht `nummer = None`: die Nummer EXISTIERT intern immer (die
    # Rueckrufe unten brauchen sie), nur die ANTWORT laesst sie im belegten Fall weg. Ein
    # nachtraegliches `None` auf `nummer` machte daraus ein `str | None`, das sich durch jeden
    # weiteren Aufruf zoege — mypy hat das mit vier `arg-type`-Fehlern gemeldet, und der
    # Riegel hatte recht: die beiden Dinge sind wirklich nicht dasselbe.
    antwort_nummer: str | None = nummer
    if not started:
        # `jobs.start` gibt bei belegtem `(projekt, fetch)` den laufenden Job zurueck und
        # verwirft `cmd`, `then` UND `sonst` — es wird also nie etwas heruntergeladen, nie
        # etwas nachlaufen und nie ein Rueckruf feuern. Eine Nummer, die niemand aufloest,
        # waere genau der Dauerpoll, den #381 gerade beseitigt hat: die Oberflaeche fragte
        # sie fuer die Lebensdauer des Tabs alle 1,5 s ab.
        #
        # DAS IST DER EINZIGE AUSGANG, den dieser Endpunkt noch selbst schliessen muss (der
        # Wurf oben ist der zweite, und auch dort laeuft kein `_run`). Jeden anderen traegt
        # `sonst`: es liegt seit `jobs.start` unter dem Lock im Datensatz und wandert mit dem
        # `then` mit, wenn `_run` es an einen Folge-Job weiterreicht. Hier stand bis #579 ein
        # `when_done`-Rueckruf, der beides nicht konnte — er hing am Ausgang DIESES Jobs,
        # waehrend das `then` laengst am Ausgang eines anderen hing, und er brauchte einen
        # eigenen Zweig fuer den Fall, dass der Job schon terminal war, bevor der Endpunkt
        # ihn anhaengen konnte.
        jobs.vorgang_verwerfen(nummer)
        antwort_nummer = None
    return {"job_id": job_id, "started": started, "vorgang": antwort_nummer}


def _fetch_nachlauf(project: str, nummer: str, projektinstanz: str):
    """Startet den URL-Nachlauf nur fuer die Instanz, die den Import angenommen hat."""
    with _gebundene_projektinstanz(project, projektinstanz) as aktuell:
        if not aktuell:
            jobs.vorgang_verwerfen(nummer)
            return None
        return _start_transcribe(project, vorgang=nummer)


class AuthCodeBody(BaseModel):
    code: str


class SettingsBody(BaseModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None          # weggelassen = gespeicherten Key behalten
    whisper_model: str | None = None    # Qualitaetsstufe der Transkription
    diarization_model: str | None = None
    parallel: str | None = None          # gleichzeitige LLM-Aufrufe der Korrektur, "1".."16"
    ytdlp_auto: str | None = None        # "1"/"0" — yt-dlp automatisch aktualisieren
    # whisper_lang fehlt hier bewusst: es hat keine UI, und ein ueber die API gesetztes
    # "Deutsch" statt "de" liesse jeden kuenftigen Lauf scheitern, ohne dass der Browser
    # eine Moeglichkeit haette, das zurueckzunehmen. Env und Handbearbeitung bleiben.
    # `ytdlp_geprueft` fehlt aus demselben Grund: der Merker ist Buchhaltung des Servers,
    # ein vom Browser gesetztes Datum koennte die Aktualisierung auf Jahre stilllegen.
    # (Seit #281 ist er ohnehin eine venv-eigene Datei und nicht mehr in settings.json.)


def _settings_body(cfg: dict | None = None) -> dict:
    """Der EINE Bauweg fuer beide Einstellungs-Endpunkte (#239).

    Vorher baute jeder Handler seinen Rumpf selbst, und der PUT lieferte fuenf Felder
    weniger (`providers`, `env_key`, `whisper_choices`, `ai_ready`, `ai_reason`) — waehrend
    das Frontend beide als vollstaendige `Settings` tippt. Es knallte nur deshalb nicht, weil
    `SettingsPage.speichern` zusammenmischte und die fehlenden Felder aus dem vorigen Stand
    ueberlebten. Der Typ war trotzdem eine Falschaussage, und sie laedt zu genau dem Fehler
    ein, den der Merge verdeckt: `(await saveSettings(...)).providers` ist `undefined` mit
    einem Typ, der Sicherheit behauptet.

    Ein handgeschriebenes `Pick<Settings, …>` im Frontend waere die falsche Richtung gewesen —
    eine zweite Feldliste neben `settings.public()`, die beim naechsten neuen Feld
    auseinanderlaeuft. Dieselbe Regel wie bei den Anbieter-Modellen und den Sprachen: eine
    fest verdrahtete Liste waere in drei Monaten falsch.

    Der Preis ist benannt, nicht uebersehen: der PUT zahlt jetzt `llm.available()`, und das
    startet bei den Abo-CLIs einen Subprozess (0,09 s codex / 0,26 s claude, gemessen). Die
    Seite speichert bei `onBlur`, das ist also einmal je Feldwechsel. Vertretbar, weil der
    GET denselben Aufruf laengst macht — und ihn waehrend einer yt-dlp-Aktualisierung alle
    1,5 s zahlt (der Poll der Einstellungsseite).

    `projekte_pfad` gehoert HIER hin und nicht in `settings.public()`: `public()` ist „die
    Einstellungen ohne die Geheimnisse", die Projektwurzel ist keine Einstellung, sondern
    Umgebung. In `public()` gelegt reiste sie ausserdem in jede Antwort, die Einstellungen
    meint.
    """
    # EIN Lesevorgang fuer die ganze Antwort. Vorher las `settings.public()` den uebergebenen
    # Snapshot und `llm.available()` die Datei neu — unter zwei gleichzeitigen Schreibern trug
    # dieselbe Antwort dann `provider` aus dem einen und `ai_reason` aus dem anderen, und der
    # Nutzer las „Anbieter: Anthropic" neben „claude ist nicht installiert".
    # (`ytdlp_update.zustand()` liest weiterhin selbst — es beantwortet eine Frage an die
    # UMGEBUNG, nicht an die Einstellungen, und dass `ytdlp_auto` und `ytdlp.auto` auseinander
    # liegen koennen, sagt die Antwort ohnehin ausdruecklich.)
    cfg = cfg if cfg is not None else settings.load()
    ai_ready, ai_reason = llm.available(cfg)
    # Einmal fragen: `bereit` und der Rest stammen so aus DEMSELBEN Blick auf die Pakete
    # (zweimal kostete ~11 ms je Aufruf, und dazwischen konnte ein Installationslauf enden).
    nemotron = nemotron_setup.zustand()
    return {**settings.public(cfg), "providers": llm.provider_list(),
            "env_key": llm.env_key_hint(),
            "whisper_choices": list(settings.WHISPER_CHOICES),
            "nemotron_da": nemotron["bereit"] and nemotron["geeignet"],
            "nemotron": nemotron,
            # Wo die Arbeit des Nutzers liegt (#218). Der Server ist die richtige Quelle: in
            # der gepackten App setzt `electron/backend.js` `TRANSKRIBOR_PROJEKTE` aus
            # `P.projekte`, und `paths.projekte_root()` liest genau das — Anzeige und
            # „Ordner oeffnen" zeigen damit per Konstruktion auf dasselbe Verzeichnis.
            "projekte_pfad": paths.projekte_root(),
            # Ob `TRANSKRIBOR_PARALLEL` den gespeicherten Deckel ueberstimmt: der EINGETRAGENE
            # Wert (roh, "" = kein Override) und die Zahl, die daraus WIRKLICH wird. Beide,
            # weil sie auseinanderfallen koennen — `200` ergibt 16, `viele` ergibt 3 —, und
            # eine Anzeige, die den rohen Wert als wirksam ausgibt, waere falsch (genau das
            # hat die Klemmung neu moeglich gemacht). Gehoert HIER hin und nicht in
            # `settings.public()`: das sind „die Einstellungen ohne die Geheimnisse", die
            # Umgebung ist keine Einstellung — dieselbe Abgrenzung wie `projekte_pfad`.
            "parallel_env": settings.parallel_env(),
            "parallel_env_wirksam": (str(settings.parallel_wirksam(settings.parallel_env()))
                                     if settings.parallel_env() else ""),
            # Installierte yt-dlp-Fassung + Merker + WIRKSAMER Schalter. Letzterer kann von
            # `ytdlp_auto` abweichen, wenn TRANSKRIBOR_YTDLP_UPDATE gesetzt ist — das Frontend
            # vergleicht beides und sagt es, statt einen Haken zu zeigen, der nichts tut.
            "ytdlp": ytdlp_update.zustand(),
            "ai_ready": ai_ready, "ai_reason": ai_reason}


@app.get("/api/settings")
def get_settings():
    """Nie den Key ausliefern — nur, OB einer hinterlegt ist."""
    return _settings_body()


@app.put("/api/settings")
def put_settings(body: SettingsBody):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if "provider" in patch and patch["provider"] not in llm.PROVIDERS:
        raise HTTPException(status_code=400, detail=f"unbekannter Anbieter: {patch['provider']}")
    if "whisper_model" in patch and patch["whisper_model"] not in settings.KNOWN_WHISPER_MODELS:
        raise HTTPException(status_code=400,
                            detail=f"unbekanntes Whisper-Modell: {patch['whisper_model']}")
    if "diarization_model" in patch and patch["diarization_model"] not in settings.DIARIZATION_MODELS:
        raise HTTPException(status_code=400, detail="unbekanntes Diarisierungsmodell")
    if patch.get("diarization_model") == "nemotron3":
        geeignet, grund = device.nemotron_eignung()
        if not geeignet:
            raise HTTPException(status_code=400, detail=grund)
    if "parallel" in patch and not settings.parallel_ok(patch["parallel"]):
        raise HTTPException(
            status_code=400,
            detail=f"parallel muss zwischen 1 und {settings.PARALLEL_MAX} liegen: {patch['parallel']!r}")
    if "ytdlp_auto" in patch and patch["ytdlp_auto"] not in ("0", "1"):
        raise HTTPException(status_code=400,
                            detail=f"ytdlp_auto muss '0' oder '1' sein: {patch['ytdlp_auto']!r}")
    # Derselbe Rumpf wie der GET (#239) — „ein Aufruf, eine Wahrheit". Der Gedanke stand hier
    # schon fuer den `ytdlp`-Block, galt aber nur fuer ihn; fuenf weitere Felder fehlten
    # weiterhin. Jetzt entscheidet EIN Bauweg, was in einer Einstellungs-Antwort steht, und
    # der Typ im Frontend ist fuer beide Endpunkte wahr. Warum das die 0,26 s wert ist, steht
    # bei `_settings_body`.
    #
    # `ungeschuetzt` bleibt der einzige Zusatz, und bewusst NUR hier (#194): geschrieben wurde,
    # aber ohne Sperre — ein gleichzeitiger Schreiber kann den gerade eingetragenen Key
    # ueberbuegelt haben (#192). Es beschreibt diesen einen Schreibvorgang, nicht den Zustand
    # des Servers; im GET waere es sinnlos, und im `Settings`-Typ bliebe die Warnung bis zum
    # Neuladen stehen. Kein 5xx: geschrieben IST worden, ein Fehler waere die zweite Unwahrheit.
    cfg, gehalten = settings.save(patch)
    if patch.get("diarization_model") == "nemotron3":
        nemotron_setup.starten()
    return {**_settings_body(cfg), "ungeschuetzt": not gehalten}


class NemotronUpdateBody(BaseModel):
    # "geprueft" richtet die gepruefte Fassung ein (auch am Tag eines Fehlschlags),
    # "neuester" holt den ungeprueften NVIDIA-Stand. Ohne Rumpf: "neuester", wie bisher.
    ziel: str = "neuester"


@app.post("/api/settings/nemotron/update")
def settings_nemotron_update(body: NemotronUpdateBody | None = None):
    geeignet, grund = device.nemotron_eignung()
    if not geeignet:
        raise HTTPException(status_code=400, detail=grund)
    ziel = (body or NemotronUpdateBody()).ziel
    if ziel not in ("geprueft", "neuester"):
        raise HTTPException(status_code=400, detail="unbekanntes Ziel")
    gestartet = nemotron_setup.starten(force=True, neuester=ziel == "neuester")
    return {"gestartet": gestartet, **nemotron_setup.zustand()}


@app.get("/api/settings/nemotron/status")
def settings_nemotron_status():
    """Cheap poll for installation progress and the shared pip lock's visible state."""
    return {"nemotron": nemotron_setup.zustand(), "ytdlp": ytdlp_update.zustand()}


@app.delete("/api/settings/kaputt")
def settings_kaputt_weg():
    """Die beiseitegelegte Einstellungsdatei entfernen — der Knopf unter dem Hinweis (#192).

    Ohne ihn stuende der Hinweis fuer immer: der Pfad liegt im Benutzerprofil, und wer die
    App benutzt, um nicht mit Dateien hantieren zu muessen, faengt dafuer keinen Explorer an.
    Der Pfad kommt aus `settings.path()`, nicht aus dem Request — es gibt hier nichts zu
    validieren, und es darf auch nichts anderes geloescht werden koennen.
    """
    p = settings.kaputt_pfad()
    if not p:
        raise HTTPException(status_code=404, detail="keine beiseitegelegte Datei")
    try:
        os.remove(p)
    except OSError as e:
        # `from None` wie in `load_or_build_doc`: der Grund steht bereits im `detail`, die
        # Kette darunter faende ohnehin niemand (Starlette protokolliert eine behandelte
        # HTTPException ohne Traceback). Nachtrag zu PR #203, wo ich die Stelle mit dem
        # Argument „alle Geschwister werfen bare" verteidigt hatte — das stimmte nicht.
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}") from None
    return {"ok": True, "kaputt": ""}


@app.post("/api/settings/ytdlp/update")
def settings_ytdlp_update():
    """Der Knopf 'Jetzt aktualisieren'. Stoesst pip an und kehrt SOFORT zurueck (#174).

    Vorher lief pip synchron im Request. Der Docstring bezifferte den schlimmsten Fall auf
    „rund 250 s" und begruendete das mit „PIP_TIMEOUT (120 s) Warten auf die Sperre" — beides
    falsch (#219): gewartet wird `sperre.frist(stale)`, und `stale` ist am pip-Lock seit #207
    `PIP_TIMEOUT + 30 + sperre.frist()` = 215 s, macht **220 s** Wartezeit plus 120 s eigenes
    pip = **>=340 s**. Zwei Minuten ohne Lebenszeichen liest ein Nutzer als Absturz; ein
    Proxy- oder Browser-Timeout schnitt den Request ausserdem ab, ohne dass der pip-Lauf
    davon etwas merkte — das Ergebnis sah dann niemand.

    **Kein eigener Job-Typ.** Der kostete ein neues `kind` samt Label in `_KIND_TEXT`,
    `jobPhases.ts` und der Fusszeile — fuer eine Arbeit, die zu keiner Datei gehoert und
    deren Fortschritt niemanden interessiert. Ein Faden plus zwei Felder in `zustand()`
    reicht: das Frontend fragt beim naechsten `GET /api/settings` nach.

    **`gestartet: false`** heisst „es laeuft schon einer" — kein Fehler, sondern die
    Antwort auf den zweiten Klick. Das Frontend haengt sich dann an denselben Lauf.
    """
    gestartet = ytdlp_update.starte_hintergrund()
    return {"gestartet": gestartet, **ytdlp_update.zustand()}


@app.get("/api/hardware")
def hardware():
    """Worauf gerechnet wird. 'Warum dauert das so lange' ist die haeufigste Frage —
    wer sieht, dass 'cpu' laeuft, hat die Antwort ohne Support."""
    # Je Whisper-Stufe gecacht, nicht global: auf Apple Silicon haengt die Engine an der
    # Stufe (device.asr_engine), ein einmal gemerktes Ergebnis wuerde nach einem Wechsel
    # das falsche Rechenwerk melden. Der teure Teil ist der torch-Import, und den zahlt
    # man so hoechstens einmal pro Stufe.
    modell = settings.load()["whisper_model"]
    if modell not in _HARDWARE:
        _HARDWARE[modell] = device.describe(modell)
    return _HARDWARE[modell]


@app.get("/api/settings/models")
def settings_models():
    """Modellliste live beim Anbieter holen — eine fest verdrahtete Liste waere in drei Monaten falsch."""
    try:
        return {"models": llm.list_models()}
    except llm.LLMError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/settings/test")
def settings_test():
    try:
        return llm.check()
    except llm.LLMError as e:
        diag = llm.diagnose_fehler(e)
        detail = f"{diag['titel']}: {diag['hinweis']}" if diag["kategorie"] != "unbekannt" else str(e)
        return {"ok": False, "detail": detail}


@app.get("/api/settings/auth")
def settings_auth():
    """Anmeldezustand des eingestellten Abo-Anbieters. Fuer API-Anbieter `unterstuetzt: false`
    — dort IST der Key die Anmeldung."""
    return auth.status(settings.load()["provider"])


@app.post("/api/settings/auth/login")
def settings_auth_login():
    try:
        return auth.start(settings.load()["provider"])
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/settings/auth/login")
def settings_auth_login_state():
    # Auf den eingestellten Anbieter gefiltert: sonst zeigt ein Wechsel waehrend eines
    # laufenden Vorgangs dessen URL unter der Ueberschrift des neuen Anbieters.
    return auth.zustand(settings.load()["provider"])


@app.post("/api/settings/auth/login/code")
def settings_auth_login_code(body: AuthCodeBody):
    """Den aus dem Browser zurueckgebrachten Code an die wartende CLI reichen."""
    try:
        return auth.code(body.code)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/settings/auth/login/cancel")
def settings_auth_login_cancel():
    return auth.abbrechen()


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    r = jobs.get(job_id)
    if r is None:
        raise HTTPException(status_code=404, detail="kein Job")
    return r


@app.get("/api/vorgaenge/{nummer}")
def vorgang_status(nummer: str):
    """Der Zustand einer Vormerkung (#381).

    Antwortet ein Lauf mit `started: false`, ist die mitgelieferte Job-Kennung die des
    BLOCKERS — und der KANN ueber die Einzel-GPU-Sperre einem fremden Projekt gehoeren. Die
    Vorgangsnummer gehoert dagegen dem Anfordernden; unter ihr steht die Kennung des
    Nachlaufs, sobald er existiert. Reiner Lesepfad, wie `job_status`."""
    v = jobs.vorgang(nummer)
    if v is None:
        raise HTTPException(status_code=404, detail="kein Vorgang")
    return v


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    if jobs.cancel(job_id) is None:
        raise HTTPException(status_code=404, detail="kein aktiver Job")
    return {"cancelled": True}


@app.post("/api/projects/{project}/audio")
def upload_audio(project: str, file: UploadFile = File(...), sprache: str | None = Form(None),
                 mehrsprachig: str | None = Form(None), sprecher: int | None = Form(None)):
    # Als Text annehmen: fastapi >= 0.147 liest ein FEHLENDES bool-Formfeld als nicht
    # angehaktes Kaestchen (False) und schriebe so einen Datei-Override fest (#687).
    if mehrsprachig is not None:
        try:
            mehrsprachig = TypeAdapter(bool).validate_python(mehrsprachig)
        except ValidationError:
            raise HTTPException(status_code=422, detail="mehrsprachig: kein Wahrheitswert") from None
    _validate(project)
    _sicherer_projektname(project)   # VOR makedirs: Upload legt sonst still ein Projekt an
    name = os.path.basename(file.filename or "")           # vom Browser mitgesendete Pfade entfernen
    base, ext = os.path.splitext(name)
    ext = ext.lower()
    _validate(project, base)
    if ext not in AUDIO_EXT:
        raise HTTPException(status_code=400, detail=f"nicht unterstützte Endung: {ext or '(keine)'}")
    # Sprache VOR dem Datei-Schreiben pruefen — sonst laege bei 400 eine orphan-Audiodatei.
    fehler = _sprachen.pruef_fehler(sprache=sprache, mehrsprachig=mehrsprachig,
                                    sprecher=sprecher)
    if fehler:
        raise HTTPException(status_code=400, detail=fehler)
    with _vorhandener_projektlebenszyklus(project):
        adir = os.path.join(paths.project_dir(project), "audio")
        os.makedirs(adir, exist_ok=True)
        dest = os.path.join(adir, base + ext)
        try:
            with open(dest, "xb") as out:  # exklusiv: FileExistsError statt TOCTOU
                shutil.copyfileobj(file.file, out)
        except FileExistsError:
            raise HTTPException(status_code=409, detail="Datei existiert bereits")
        # Sprache und Sprecherzahl fuer diese Datei eintragen, BEVOR der Job laeuft — sonst
        # transkribiert er auf Projekt-Standard und diarisiert ohne die Zahl. Fehlt ein Feld,
        # greift der Projekt-Default bzw. „automatisch" (Legacy-Verhalten).
        #
        # Der Zeitpunkt ist der ganze Grund, warum die Vorschau VOR dem Upload sitzt und nicht
        # daneben: der Upload startet die Pipeline selbst, wer die Zahl danach eintraegt, rennt
        # gegen die eigene Korrektur. Ein Test misst deshalb den Zeitpunkt, nicht nur das Ergebnis.
        if sprache or mehrsprachig is not None or sprecher is not None:
            _projekt.setze_datei(project, base, sprache=sprache, mehrsprachig=mehrsprachig,
                                 sprecher=sprecher)
        # Hochladen IST der Startschuss: Transkription (und danach Korrektur) laufen von selbst an.
        # jobs.request() sorgt dafuer, dass ein Mehrfach-Upload hoechstens EINEN Nachlauf anhaengt.
        job_id, started, vorgang = _start_transcribe(project)
        return {"ok": True, "base": base, "file": base + ext, "job_id": job_id,
                "started": started, "vorgang": vorgang}


_STATIC = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(_STATIC, exist_ok=True)  # Build-loser Checkout: Verzeichnis muss existieren
_INDEX = os.path.join(_STATIC, "index.html")


@app.get("/{full_path:path}")
def spa(full_path: str):
    # Unbekannte API-Pfade -> echtes 404 (nicht das SPA-HTML zurueckgeben).
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="kein Endpoint")
    # Existierende statische Datei ausliefern, aber nur INNERHALB von _STATIC
    # (Path-Traversal-Schutz: realpath darf _STATIC nicht verlassen).
    if full_path:
        target = os.path.realpath(os.path.join(_STATIC, full_path))
        if target.startswith(os.path.realpath(_STATIC) + os.sep) and os.path.isfile(target):
            return FileResponse(target)
    # Sonst index.html -> der Client-Router (BrowserRouter) uebernimmt die Route.
    if os.path.isfile(_INDEX):
        return FileResponse(_INDEX)
    raise HTTPException(status_code=404, detail="Frontend nicht gebaut")
