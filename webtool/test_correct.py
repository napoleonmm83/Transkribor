import hashlib
import json
import os
import re

import pytest

from webtool import correct, jobs, paths


@pytest.fixture(autouse=True)
def recording_evidence_stub(monkeypatch):
    # Legacy correction contracts isolate the extra analysis/model calls.
    # Real helper orchestration is covered by test_correction_pipeline.py.
    monkeypatch.setattr(correct, "_recording_evidence", lambda *a, **k: "")


def _context_answer(tdir, calls, failed_parts=None):
    def answer(prompt, inputs, output):
        match = re.search(r"\.part(\d+)\.correction\.json$", output)
        part = int(match.group(1)) if match else None
        calls.append((part, prompt))
        if failed_parts and part in failed_parts:
            return
        ids = [s["id"] for s in json.loads((tdir / "S1.json").read_text(encoding="utf-8"))["segments"]]
        if part is not None:
            ids = ids[(part - 1) * 2:part * 2]
        paths.atomic_write(output, json.dumps({"base": "S1", "speakers": ["Person"],
            "segments": [{"id": sid, "speaker": "Person", "text": f"Neu {sid}."} for sid in ids]}))
    return answer


@pytest.mark.parametrize("tiefe", ["voll_dialekt", "leicht", "zusammenfassung"])
def test_context_cache_aendern_entfernen_und_wiederverwenden(project, monkeypatch, tiefe):
    from webtool import projekt
    root, t = project
    context_file = root / "Demo" / "kontext.md"
    monkeypatch.setattr(projekt, "tiefe_effektiv", lambda *a: tiefe)
    calls = []
    monkeypatch.setattr(correct, "_ask_llm", _context_answer(t, calls))
    assert correct.prep_single("Demo", "S1")
    for context, count in [("", 1), ("", 1), ("Ort Ä", 2), ("Ort Ä", 2), ("Ort B", 3), ("", 4), ("", 4)]:
        context_file.write_text(context, encoding="utf-8")
        assert correct.correct_ai_single("Demo", "S1", gjson="", verify=False) is True
        assert len(calls) == count
        doc = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
        assert doc["_context_sha256"] == hashlib.sha256(context.encode("utf-8")).hexdigest()
        if context:
            assert context in calls[-1][1]


@pytest.mark.parametrize("datei_da,context,count", [
    (False, "", 1),              # alte Verfahrensrevision wird einmal erneuert
    (True, "", 1),               # Feld GELEERT -> alte Korrektur ist ueberholt
    (True, "Neuer Kontext", 1),  # Feld gefuellt -> ohnehin ueberholt
])
def test_context_cache_legacy_ohne_kontext(project, monkeypatch, datei_da, context, count):
    """Ein Altbestand ohne Marker sagt nicht, WOMIT er entstanden ist.

    `kontext.md` gab es schon vor dem Dialog — eine alte Korrektur kann also sehr wohl
    mit Projektwissen entstanden sein. Ein leerer Kontext allein darf sie deshalb nicht
    als passend durchwinken: wer das Feld LEERT, bekaeme sonst seine alte Korrektur
    zurueck, waehrend die README zusagt, dass geaendertes Projektwissen alte
    KI-Ergebnisse entwertet. Uebernommen wird nur, was nachweislich nie Projektwissen
    hatte — kein Kontext UND keine Datei, in der einer stuende.

    Der mittlere Fall ist der reparierte; ohne ihn bleibt die Mutation
    (Rueckfall auf `return context == ""`) gruen.
    """
    root, t = project
    if datei_da:
        (root / "Demo" / "kontext.md").write_text(context, encoding="utf-8")
    cpath = t / "S1.correction.json"
    cpath.write_text(json.dumps({"segments": [{"id": 0, "text": "Legacy."}]}), encoding="utf-8")
    fresh = (t / "S1.json").stat().st_mtime + 10
    os.utime(cpath, (fresh, fresh))
    calls = []
    monkeypatch.setattr(correct, "_ask_llm", _context_answer(t, calls))
    assert correct.prep_single("Demo", "S1")
    assert correct.correct_ai_single("Demo", "S1", gjson="", verify=False) is True
    assert len(calls) == count
    erwartet = "Legacy." if count == 0 else "Neu 0."
    assert json.loads((t / "S1.edit.json").read_text(encoding="utf-8"))["segments"][0]["text"] == erwartet


@pytest.mark.parametrize("force", [False, True])
def test_context_cache_providerfehler_erhaelt_editor_ohne_alten_erfolg(project, monkeypatch, force):
    _, t = project
    calls = []
    monkeypatch.setattr(correct, "_ask_llm", _context_answer(t, calls))
    assert correct.prep_single("Demo", "S1")
    assert correct.correct_ai_single("Demo", "S1", gjson="", context="alt", verify=False) is True
    previous = (t / "S1.edit.json").read_bytes()
    previous_cache = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
    attempts = []
    monkeypatch.setattr(correct, "_ask_llm", lambda *a: attempts.append(a))
    assert correct.correct_ai_single("Demo", "S1", gjson="", context="alt" if force else "neu", force=force) is False
    assert len(attempts) == 1
    assert (t / "S1.edit.json").read_bytes() == previous
    if force:  # Quelle und Kontext passen weiter; Fehlversuch bleibt trotzdem False.
        assert json.loads((t / "S1.correction.json").read_text(encoding="utf-8")) == previous_cache
    else:  # Ein Cache des anderen Nutzerkontexts darf nicht restauriert werden.
        assert not (t / "S1.correction.json").exists()


@pytest.mark.parametrize("context,count", [("Kontext A", 1), ("Kontext B", 2), ("", 2)])
def test_context_cache_parts_resume_und_wechsel(project, monkeypatch, context, count):
    _, t = project
    _write_raw(t, "S1", 4)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    assert correct.prep_single("Demo", "S1")
    calls, failed = [], {2}
    monkeypatch.setattr(correct, "_ask_llm", _context_answer(t, calls, failed))
    assert correct.correct_ai_single("Demo", "S1", gjson="", context="Kontext A", verify=False) is False
    assert (t / "S1.part1.correction.json").exists()
    calls.clear()
    failed.clear()
    assert correct.correct_ai_single("Demo", "S1", gjson="", context=context, verify=False) is True
    assert len(calls) == count
    assert not list(t.glob("S1.part*.correction.json"))
    calls.clear()
    assert correct.correct_ai_single("Demo", "S1", gjson="", context=context, verify=False) is True
    assert calls == []


def test_context_cache_human_edited_bleibt_unveraendert(project, monkeypatch):
    _, t = project
    previous = b'{"human_edited":true,"segments":[{"id":0,"text":"Handarbeit"}]}'
    (t / "S1.edit.json").write_bytes(previous)
    monkeypatch.setattr(correct, "_ask_llm", lambda *a: pytest.fail("Handarbeit ueberschrieben"))
    assert correct.correct_ai_single("Demo", "S1", gjson="", context="Neuer Kontext") is None
    assert (t / "S1.edit.json").read_bytes() == previous


def _glossary_cache_metadata(tdir, context=""):
    inputs = {}
    for p in sorted(tdir.glob("*.raw.txt")):
        st = p.stat()
        inputs[p.name] = [st.st_ino, st.st_mtime_ns, st.st_size]
    return {"version": 1, "context_sha256": hashlib.sha256(context.encode("utf-8")).hexdigest(), "inputs": inputs}


@pytest.mark.parametrize("tiefe", ["voll", "voll_dialekt"])
@pytest.mark.parametrize("force", [False, True])
def test_auto_full_baut_KEIN_glossar(project, monkeypatch, tiefe, force):
    """Ohne durchgereichtes Glossar wird hier KEINES gebaut — Entscheidung Marcus 2026-09-17.

    Der gestaffelte Lauf (`transcribe_project`) ruft `correct_ai_single` je fertiger
    Aufnahme einzeln, und `_glossary` liest ALLE vorhandenen `.raw.txt`. Ein Bau an
    dieser Stelle waere also ein korpusweiter LLM-Aufruf JE Datei, und die erste Datei
    bekaeme ein „gemeinsames" Glossar aus sich selbst (gemessen: Eingabemengen [A],
    [A,B], [A,B,C]). Das korpusweite Glossar bleibt `cmd_run` vorbehalten.

    Dieser Test ist die Umkehrung seines Vorgaengers `…_resolves_unsupplied_glossary`
    und damit der Waechter gegen dessen Rueckkehr.
    """
    from webtool import projekt
    _, tdir = project
    received = []
    monkeypatch.setattr(projekt, "tiefe_effektiv", lambda *a: tiefe)
    monkeypatch.setattr(correct, "_context", lambda *a: "Projektwissen")
    monkeypatch.setattr(correct, "_ziel_dialekt", lambda *a: ("Deutsch", True, False))
    monkeypatch.setattr(correct, "_glossary",
                        lambda *a: pytest.fail("korpusweites Glossar im Pro-Datei-Pfad gebaut"))
    def generated(_project, base, gjson, *args, **kwargs):
        received.append(gjson)
        _dump(tdir / f"{base}.correction.json", {"segments": [{"id": 0, "text": "Korrigiert."}]})
    monkeypatch.setattr(correct, "_correct_file", generated)
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **kw: "written")
    assert correct.correct_ai_single("Demo", "S1", force=force) is True
    # Der Kontext floss auch vorher schon hierher; NUR das Glossar bleibt leer.
    assert received == [""]


@pytest.mark.parametrize("gjson", ["", "shared glossary"])
def test_explicit_glossary_including_empty_is_not_rebuilt(project, monkeypatch, gjson):
    from webtool import projekt
    _, tdir = project
    received = []
    monkeypatch.setattr(projekt, "tiefe_effektiv", lambda *a: "voll_dialekt")
    monkeypatch.setattr(correct, "_glossary", lambda *a: pytest.fail("shared attempt repeated"))
    def generated(_project, base, glossary, *args, **kwargs):
        received.append(glossary)
        _dump(tdir / f"{base}.correction.json", {"segments": [{"id": 0, "text": "Korrigiert."}]})
    monkeypatch.setattr(correct, "_correct_file", generated)
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **kw: "written")
    assert correct.correct_ai_single("Demo", "S1", gjson=gjson, force=True) is True
    assert received == [gjson]


@pytest.mark.parametrize("mode", ["leicht", "zusammenfassung", "reuse", "human", "missing"])
def test_auto_skips_glossary_when_no_fresh_full_correction(project, monkeypatch, mode):
    from webtool import projekt
    _, tdir = project
    monkeypatch.setattr(projekt, "tiefe_effektiv", lambda *a: mode if mode in ("leicht", "zusammenfassung") else "voll")
    monkeypatch.setattr(correct, "_glossary", lambda *a: pytest.fail("unnecessary glossary"))
    monkeypatch.setattr(correct, "_ask_llm", lambda prompt, inputs, output:
                        _dump(output, {"segments": [{"id": 0, "text": "Korrigiert."}]}))
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **kw: "written")
    if mode == "reuse":
        cp = tdir / "S1.correction.json"
        cp.write_text('{"segments": [{"id": 0}]}', encoding="utf-8")
        correct._stamp_correction_context(str(cp), "", evidence="")
        newer = (tdir / "S1.json").stat().st_mtime + 10
        os.utime(cp, (newer, newer))
    elif mode == "human":
        (tdir / "S1.edit.json").write_text('{"human_edited": true}', encoding="utf-8")
    elif mode == "missing":
        (tdir / "S1.json").unlink()
    assert correct.correct_ai_single("Demo", "S1") is (None if mode in ("human", "missing") else True)


@pytest.mark.parametrize("fehler", [
    OSError(28, "No space left on device"),
    # Die zweite Haelfte des Fangs: `atomic_write` wirft bei einem einzelnen Surrogat
    # einen `UnicodeEncodeError`, und der ist ein ValueError, KEIN OSError. Der Fang wurde
    # dafuer geweitet (die Vorbild-Stelle in `_correct_one` faengt beide) — ohne diesen
    # Fall waere die Erweiterung ungetestet (CodeRabbit-CLI).
    ValueError("surrogates not allowed"),
], ids=["OSError", "ValueError"])
def test_gescheitertes_snapshot_schreiben_reisst_den_lauf_nicht_ab(project, monkeypatch, capsys, fehler):
    """Der Snapshot ist eine OPTIMIERUNG und darf den Korrekturlauf nicht mitnehmen —
    aber er darf auch nicht STUMM scheitern.

    Sein `paths.atomic_write` lag zwischen den beiden `try`-Bloecken von `_glossary` und
    in keinem: das obere `except OSError` deckt nur `_ask_llm`, das untere nur `_load`.
    Und `cmd_run` ruft `_glossary` blank auf. Ein `OSError` hier — volle Platte,
    gesperrtes Verzeichnis, WinError 32 — riss damit den GANZEN Lauf ab.

    Was der Fehlschlag WIRKLICH kostet, steht nicht in „der alte Snapshot bleibt
    stehen": den gibt es nicht, `_ask_llm` hat die Datei gerade ersetzt (daran erkennt
    `erneuert` den Neubau), auf der Platte steht danach gar keiner. Jeder Folgelauf baut
    das korpusweite Glossar dann NEU — ein bezahlter LLM-Aufruf je Lauf. Deshalb eine
    Warnzeile statt `contextlib.suppress`; alle vier Nachbar-Ausgaenge dieser Funktion
    nennen ihren Grund ebenfalls.

    Diese Kostenaussage PRUEFT der Test seit PR #628 selbst, statt sie zu behaupten: er
    zaehlt die `_ask_llm`-Aufrufe und faehrt nach dem Fehlschlag einen gewoehnlichen
    Folgelauf OHNE `force`. Davor steht die Negativkontrolle, ohne die die Zusicherung
    nichts waere — mit heilem Merker darf derselbe Lauf das Modell NICHT rufen. (Der
    Vorab-Check des Bots hatte recht: die Aussage stand vorher hier als „Gemessen", und
    der Test reproduzierte sie nicht.)

    NICHT geprueft, und deshalb steht es auch nicht mehr als Messung da: dass der
    korpusweite `[active]`-Druck das Loeschen jeder Aufnahme mit 409 beantwortet. Das
    ist aus #450 und `jobs.betrifft` HERGELEITET; es zu messen braucht den Loeschpfad
    mit mehreren Aufnahmen, also einen anderen Aufbau.
    """
    _, tdir = project
    aufrufe = []
    def answer(prompt, inputs, output):
        aufrufe.append(output)
        paths.atomic_write(output, json.dumps({"proper_nouns": [{"correct": "Bergtal"}]}))
    monkeypatch.setattr(correct, "_ask_llm", answer)

    echt = paths.atomic_write
    getroffen = []
    def wirft(pfad, inhalt):
        # Am INHALT aufgehaengt, nicht an der Reihenfolge: beide Schreibvorgaenge treffen
        # `_glossar.json` (erst der des Anbieters aus `_ask_llm`, dann der Snapshot), und
        # ein Zaehler auf den ZWEITEN ist gegen eine Substitution blind — ein
        # zusaetzliches `atomic_write` davor liess den Test gruen, waehrend der
        # Snapshot-Schreibvorgang gar nicht mehr lief (gegnerischer Pruefer, gemessen).
        if "_source_snapshot" in inhalt:
            getroffen.append(pfad)
            raise fehler
        return echt(pfad, inhalt)

    erzeugt = correct._glossary("Demo", "kontext")
    # NEGATIVKONTROLLE, und sie traegt die Zusicherung unten: mit heilem Merker nimmt ein
    # gewoehnlicher Folgelauf den Wiederverwendungs-Zweig und ruft das Modell NICHT. Ohne
    # sie belegte „nach dem Fehlschlag wird gerufen" gar nichts — ein `_glossary`, das
    # IMMER ruft, saehe genauso aus.
    correct._glossary("Demo", "kontext")
    assert len(aufrufe) == 1, "Negativkontrolle: heiler Merker spart den Aufruf"

    capsys.readouterr()
    monkeypatch.setattr(paths, "atomic_write", wirft)
    zweiter = correct._glossary("Demo", "kontext", force=True)
    assert len(getroffen) == 1, "Vorbedingung: der Snapshot-Schreibvorgang lief wirklich"
    assert len(aufrufe) == 2, "Vorbedingung: der erzwungene Lauf hat wirklich neu gebaut"

    # Der Lauf laeuft weiter und liefert dasselbe Glossar wie ohne Fehler.
    assert json.loads(zweiter)["proper_nouns"][0]["correct"] == "Bergtal"
    assert "_source_snapshot" not in json.loads(zweiter)
    assert json.loads(erzeugt) == json.loads(zweiter)
    # Und er sagt, was los war. Ein lautlos verschluckter Fehlschlag ist von einem
    # gelungenen Schreibvorgang nicht zu unterscheiden — und kostet ab dann jeden Lauf
    # einen korpusweiten Aufruf.
    ausgabe = capsys.readouterr().out
    assert "Glossar-Merker nicht geschrieben" in ausgabe
    assert type(fehler).__name__ in ausgabe

    # Und hier steht der PREIS, den die Warnzeile ankuendigt — gemessen statt behauptet:
    # ein GEWOEHNLICHER Folgelauf, kein `force`. Ohne Merker ist
    # `cached.get("_source_snapshot")` None, der Wiederverwendungs-Zweig greift nicht,
    # und das Modell wird erneut bezahlt. Die Attrappe bleibt absichtlich stehen: genau
    # das ist der Fall „dauerhaft scheiterndes Schreiben" aus der Messung im Code.
    correct._glossary("Demo", "kontext")
    assert len(aufrufe) == 3, "ohne Merker baut jeder Folgelauf das Glossar erneut"
    assert len(getroffen) == 2, "und scheitert dabei erneut am Merker"


def test_glossary_snapshot_detects_new_input_during_generation(project, monkeypatch):
    _, tdir = project
    seen = []
    def answer(prompt, inputs, output):
        seen.append([os.path.basename(p) for p in inputs])
        if len(seen) == 1:
            (tdir / "S2.raw.txt").write_text("Neue Aufnahme", encoding="utf-8")
            (tdir / "S2.json").write_text('{"segments": []}', encoding="utf-8")
        paths.atomic_write(output, json.dumps({"proper_nouns": [{"correct": str(len(seen))}]}))
    monkeypatch.setattr(correct, "_ask_llm", answer)
    first = json.loads(correct._glossary("Demo", "context"))
    second = json.loads(correct._glossary("Demo", "context"))
    third = json.loads(correct._glossary("Demo", "context"))
    assert seen == [["S1.raw.txt"], ["S1.raw.txt", "S2.raw.txt"]]
    assert first["proper_nouns"][0]["correct"] == "1"
    assert second == third
    assert second["proper_nouns"][0]["correct"] == "2"
    assert "_source_snapshot" not in first and "_source_snapshot" not in second


@pytest.mark.parametrize("change", ["context", "replace", "remove"])
def test_glossary_snapshot_invalidates_changed_inputs(project, monkeypatch, change):
    _, tdir = project
    (tdir / "S2.raw.txt").write_text("Zweite Aufnahme", encoding="utf-8")
    (tdir / "S2.json").write_text('{"segments": []}', encoding="utf-8")
    seen = []
    def answer(prompt, inputs, output):
        seen.append(list(inputs))
        paths.atomic_write(output, '{"proper_nouns": []}')
    monkeypatch.setattr(correct, "_ask_llm", answer)
    assert correct._glossary("Demo", "old")
    context = "old"
    if change == "context":
        context = "new"
    elif change == "replace":
        raw = tdir / "S1.raw.txt"
        old_stat = raw.stat()
        replacement = tdir / "replacement.tmp"
        replacement.write_text("Anderer Inhalt", encoding="utf-8")
        os.replace(replacement, raw)
        os.utime(raw, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    else:
        (tdir / "S2.json").unlink()
        (tdir / "S2.raw.txt").unlink()
    assert correct._glossary("Demo", context)
    assert len(seen) == 2


def test_glossary_failure_preserves_old_snapshot_and_retries(project, monkeypatch):
    _, tdir = project
    monkeypatch.setattr(correct, "_ask_llm", lambda p, i, o: paths.atomic_write(o, '{"proper_nouns": [{"correct": "old"}]}'))
    old = correct._glossary("Demo", "old")
    gpath = tdir / "_glossar.json"
    before = gpath.read_bytes()
    seen = []
    monkeypatch.setattr(correct, "_ask_llm", lambda *a: seen.append(a))
    assert correct._glossary("Demo", "new") == old
    assert gpath.read_bytes() == before
    assert correct._glossary("Demo", "new") == old
    assert len(seen) == 2
    assert gpath.read_bytes() == before
    assert correct._glossary("Demo", "new", force=True) == ""
    assert not gpath.exists()


# Hier standen zwei Tests der Glossar-Schreibsperre
# (test_glossary_unavailable_strict_lock_falls_back_without_writing und
# test_parallel_glossary_calls_share_one_generation). Die Sperre ist mit der
# Entscheidung vom 2026-09-17 weggefallen: sie war noetig geworden, weil der
# gestaffelte Lauf das Glossar je Aufnahme baute. Seit das nicht mehr passiert,
# hat _glossary wieder genau EINEN Aufrufer (cmd_run), und jobs.py dedupliziert
# je (Projekt, Art) — zwei gleichzeitige Glossarbauten sind damit nicht
# konstruierbar. Die Sperre schuetzte also nichts mehr und konnte bei einem
# liegengebliebenen Lock 900 s klemmen, ohne je von selbst zu heilen
# (erzwinge_uebernahme=False schaltet BEIDE Uebernahmewege ab, gemessen).
# Wer sie zurueckholt, braucht ein endliches stale nach der frist()-Rechnung
# aus #207 und beide Tests wieder dazu.

@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "0")   # hermetisch: kein Test rührt echtes pyannote an
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    # Sonst entschiede die echte Einstellungsdatei des Entwicklers, ob die Tests den Abo- oder
    # den API-Weg nehmen — und mit hinterlegtem Key gingen sie gegen einen echten Anbieter.
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    t = tmp_path / "Demo" / "transkripte"
    t.mkdir(parents=True)
    (tmp_path / "Demo" / "audio").mkdir()
    (tmp_path / "Demo" / "audio" / "S1.mp3").write_bytes(b"x")
    raw = {"language": "de", "segments": [
        {"id": 0, "start": 0.0, "end": 1.0, "text": " Ich bin Mathias.",
         "compression_ratio": 1.0, "no_speech_prob": 0.01, "avg_logprob": -0.3,
         "words": [{"word": " Mathias", "start": 0.0, "end": 0.5, "probability": 0.3}]},
    ]}
    (t / "S1.json").write_text(json.dumps(raw), encoding="utf-8")
    (t / "S1.raw.txt").write_text("Ich bin Mathias.\n", encoding="utf-8")
    return tmp_path, t


def test_einzeilig_ist_der_zwilling_von_transcribe_und_faltet_umbrueche():
    r"""Fremdtext auf EINE Zeile — und die Doppelung mit `transcribe._einzeilig` festgenagelt.

    `correct.py` kann `transcribe._einzeilig` nicht importieren: das Grundskript laeuft ohne
    das `webtool`-Paket (es hat keinen Modulimport davon), ein gemeinsames Modul dort naehme
    ihm genau diese Eigenschaft. Also zwei Fassungen — und dann muss ein Test sie
    aneinanderhalten, sonst driften sie.

    Warum es hier zaehlt: seit #405 liest `jobPhases.ts` den correct-Dialekt AUCH in einem
    Transkriptions-Job. `llm._request` uebernimmt bis zu 400 Zeichen rohen HTTP-Rumpf in die
    Fehlermeldung; ein Umbruch darin gibt Fremdtext den ZEILENANFANG, und daran haengen die
    praefixlosen Muster (`^apply:`, `^✗ FEHLT/ungueltig:`) sowie `jobs.py`s `[active]`/`[done]`.
    An einem echten Lauf gegen einen HTTP-500-Server gemessen: eine erfundene Aufnahme hing
    bis Jobende im Spinner, und eine eingeschleuste `apply:`-Zeile meldete eine fremde
    Aufnahme als fertig.

    Der Parser-Riegel `^\[[^\]]+\] ` (#413) deckt das NICHT — er gilt der anderen Klasse
    (ein `]` in einzeiligem Fremdtext).
    """
    import transcribe as _t

    faelle = [
        "harmlos",
        'HTTP 500 von http://x/v1: {\n  "error": "boom"\n}',
        "erste\n[active] GEISTERDATEI\napply: V2 -> edit.json + md (3 Segmente)",
        "\r\n  viel   Leerraum \t dazwischen  ",
        "",
        RuntimeError("mit\nUmbruch"),
    ]
    for f in faelle:
        a, b = correct._einzeilig(f), _t._einzeilig(f)
        assert a == b, f"Zwillinge driften bei {f!r}: {a!r} != {b!r}"
        assert "\n" not in a and "\r" not in a, f"Umbruch ueberlebt in {a!r}"


def test_prep_writes_tagged(project):
    _root, t = project
    n = correct.cmd_prep("Demo")
    assert n == 1
    tagged = (t / "S1.tagged.txt").read_text(encoding="utf-8")
    assert tagged.startswith("[0] ")
    assert "[[Mathias|0.30]]" in tagged


def test_prep_injects_cluster_prefix(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")     # Fixture-Default ist 0 (hermetisch) -> hier bewusst an
    (t / "S1.diar.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "Sprecher 2"}]}), encoding="utf-8")
    assert correct.cmd_prep("Demo") == 1
    tagged = (t / "S1.tagged.txt").read_text(encoding="utf-8")
    assert tagged.startswith("[0] (Sprecher 2) ")
    assert "[[Mathias|0.30]]" in tagged                # Unsicherheits-Tagging bleibt erhalten


def test_prep_no_prefix_when_diarize_disabled(project):
    _root, t = project
    # TRANSKRIBOR_DIARIZE=0 (Fixture-Default) muss auch die KONSUMPTION eines liegen
    # gebliebenen Sidecars unterdrücken, nicht nur dessen Erzeugung.
    (t / "S1.diar.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "Sprecher 2"}]}), encoding="utf-8")
    assert correct.cmd_prep("Demo") == 1
    tagged = (t / "S1.tagged.txt").read_text(encoding="utf-8")
    assert tagged.startswith("[0] ")
    assert "(Sprecher" not in tagged                   # Kill-Switch: Sidecar wird nicht konsumiert


def test_prep_without_diar_has_no_prefix(project):
    _root, t = project
    assert correct.cmd_prep("Demo") == 1
    tagged = (t / "S1.tagged.txt").read_text(encoding="utf-8")
    assert tagged.startswith("[0] ")
    assert "(Sprecher" not in tagged                   # kein Sidecar -> kein Präfix (Fallback)


def test_apply_builds_edit_and_md(project):
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps({
        "base": "S1", "context": "Test.", "speakers": ["Matthias"],
        "segments": [{"id": 0, "speaker": "Matthias", "text": "Ich bin Matthias."}],
        "annotations": [],
    }), encoding="utf-8")
    status = correct.cmd_apply("Demo", "S1")
    assert status == "written"
    doc = json.loads((t / "S1.edit.json").read_text(encoding="utf-8"))
    assert doc["segments"][0]["text"] == "Ich bin Matthias."
    assert doc["segments"][0]["speaker"] == "Matthias"
    assert doc["human_edited"] is False
    md = (t / "S1.md").read_text(encoding="utf-8")
    assert "**Matthias:** [00:00:00.000–00:00:01.000] Ich bin Matthias." in md
    # Roh unangetastet
    assert "Mathias" in (t / "S1.json").read_text(encoding="utf-8")


def test_apply_respects_human_edited(project):
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "X", "text": "Neu."}]}), encoding="utf-8")
    (t / "S1.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Von Hand."}]}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "skipped"
    # unveraendert
    assert "Von Hand." in (t / "S1.edit.json").read_text(encoding="utf-8")
    # --force ueberschreibt
    assert correct.cmd_apply("Demo", "S1", force=True) == "written"
    assert "Neu." in (t / "S1.edit.json").read_text(encoding="utf-8")


def test_apply_missing_correction_returns_missing(project):
    _root, t = project
    assert correct.cmd_apply("Demo", "S1") == "missing"
    assert not (t / "S1.edit.json").exists()


# ---- T-199: `apply` prueft die Korrektur gegen das Roh, statt sie blind anzuwenden ----

@pytest.mark.parametrize("segment", [
    pytest.param({"speaker": "Matthias", "text": "Neu."}, id="id-fehlt"),
    pytest.param({"id": "0", "speaker": "Matthias", "text": "Neu."}, id="id-als-string"),
    pytest.param({"id": 99, "speaker": "Matthias", "text": "Neu."}, id="id-halluziniert"),
])
def test_apply_verwirft_eine_korrektur_die_kein_segment_trifft(project, capsys, segment):
    """Die drei STILLSTEN Formen aus T-199 — sie luden sauber und wirkten trotzdem nie.

    `edit_model.apply_correction` baut sein `by_id` gegen die int-ids des Rohs (edit_model.apply_correction).
    Ein Modell, das `segment_id` schreibt, ids als Strings ausgibt oder Nummern erfindet,
    verliert damit die GANZE Korrektur einer Datei — und die alte Erfolgszeile zaehlte die
    Segmente der `edit.json`, nicht die angewandten Korrekturen, meldete also unveraendert
    Erfolg. Bis hierher lief `cmd_apply` ohne jede Strukturpruefung: `_valid_correction` haengt
    ausschliesslich am `run`-Pfad.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [segment]}), encoding="utf-8")
    vorher = correct._letzte_fehler
    assert correct.cmd_apply("Demo", "S1") == "missing"
    # Nichts geschrieben — beide Ausgaben, nicht nur die `edit.json`: der `.md`-Export ist die
    # Datei, die ein Mensch am Ende oeffnet.
    assert not (t / "S1.edit.json").exists()
    assert not (t / "S1.md").exists()
    assert "trifft kein Segment" in capsys.readouterr().out
    # Der Fehlerzaehler MUSS hochgehen: `main` waehlt seine Schlusszeile danach und
    # beschuldigt sonst den KI-Anbieter fuer etwas, das unsere EIGENE Pruefung verworfen hat.
    # Die Zeile war zuerst unbewacht — der gegnerische Review hat sie entfernt und 204 Tests
    # blieben gruen.
    assert correct._letzte_fehler == vorher + 1
    # OHNE das Flag bleibt der Resume-Anker liegen: das ist der CLI-Weg, dort hat ein Mensch
    # die Datei hingelegt.
    assert (t / "S1.correction.json").exists()


def test_apply_warnt_wenn_ein_getroffenes_segment_keinen_sprecher_hat(project, capsys):
    """Der TEUERSTE Fall aus T-199 — der einzige, der ein vollstaendig plausibles Dokument baut.

    Ein fehlender `speaker` wird in `apply_correction` zu `""` (edit_model.apply_correction); `render_md`
    tauft ihn auf "Befragte Person" (render_md.render_md) UND verschmilzt aufeinanderfolgende
    gleiche Sprecher (ebenfalls `render_md.render_md`). Aus Frage und Antwort wird ein Monolog, und nichts daran sieht
    kaputt aus.

    Das Dokument entsteht bewusst TROTZDEM (Entscheidung Marcus 19.09.2026): eine zu 95 %
    brauchbare Korrektur zu verwerfen liesse den Nutzer ohne jedes Ergebnis statt mit einem
    fast fertigen. Laut wird die Zeile daneben.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "text": "Ich bin Matthias."}]}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "written"
    assert (t / "S1.edit.json").exists()
    aus = capsys.readouterr().out
    assert "WARNUNG" in aus
    assert "1 von 1" in aus


def test_apply_warnt_NICHT_bei_einer_gesunden_korrektur(project, capsys):
    """Gegenkontrolle — ohne sie waere der Riegel ein Daueralarm.

    Ein Waechter, der immer anschlaegt, wird weggeklickt; dieses Repo hat schon einen
    abgeschafft, der sechs Fehlalarme an einem Tag produzierte. Die letzte Zusicherung prueft
    zugleich die zweite Haelfte des Fixes: die Erfolgsmeldung nennt jetzt die TREFFER, nicht
    nur die Segmentzahl — genau die Zahl, an der der stillste Fall nicht zu erkennen war.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps({
        "base": "S1",
        "segments": [{"id": 0, "speaker": "Matthias", "text": "Ich bin Matthias."}],
    }), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "written"
    aus = capsys.readouterr().out
    assert "WARNUNG" not in aus
    assert "trifft kein Segment" not in aus
    assert "(1 Segmente, 1 korrigiert)" in aus


def test_apply_faerbt_ein_transkript_OHNE_segmente_nicht_rot(project, capsys):
    """Ein leeres Roh-Transkript hat nichts zu treffen — das ist kein Totalausfall.

    Ohne diese Unterscheidung faerbte der Riegel eine Aufnahme rot, an der nichts falsch ist
    (eine Tonspur ohne erkannte Sprache). Der kalte Plan-Review hat den Fall als die EINE
    Abweichung benannt, in der das neue Kriterium und `_valid_correction` auseinandergehen:
    dort ist er `False`, hier bewusst kein Fehlschlag.
    """
    _root, t = project
    (t / "S1.json").write_text(json.dumps({"language": "de", "segments": []}), encoding="utf-8")
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": []}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "written"
    assert "trifft kein Segment" not in capsys.readouterr().out


def test_correct_ai_single_erlaubt_cmd_apply_das_verwerfen_der_unpassenden_korrektur(
        project, monkeypatch):
    """Die VERDRAHTUNG des Flags, nicht seine Wirkung — die misst der Test darunter.

    Der sperrende Befund des kalten Plan-Reviews lautete: bleibt eine unpassende
    `correction.json` liegen, nimmt `_correction_cache_matches` sie nach dem Kontext-Stempel
    beim naechsten projektweiten Lauf wieder an (ausgefuehrt belegt), und die Aufnahme ist bis
    zu einem `--force` dauerhaft rot.

    Geraeumt wird deshalb — aber in `cmd_apply`, wo der GRUND bekannt ist, und nur auf
    ausdrueckliche Erlaubnis. Diese Erlaubnis ist optional und damit typkonform weglassbar:
    ohne einen Test auf das ARGUMENT liesse sich der ganze Fix rueckstandslos abklemmen, und
    keine Zusicherung wuerde rot.
    """
    _root, t = project
    cpath = t / "S1.correction.json"
    monkeypatch.setattr(correct, "_correction_cache_matches", lambda *a, **k: True)
    gesehen = []
    monkeypatch.setattr(correct, "cmd_apply",
                        lambda *a, **k: (gesehen.append(k.get("verwerfe_unpassende")), "written")[1])
    cpath.write_text(json.dumps({"base": "S1", "segments": [{"id": 0}]}), encoding="utf-8")
    assert correct.correct_ai_single("Demo", "S1", context="") is True
    # Die Erlaubnis muss ANKOMMEN — geprueft wird das Argument, nicht der blosse Aufruf.
    # Ohne sie raeumt `cmd_apply` nichts weg, und der Fix waere rueckstandslos abgeklemmt,
    # ohne dass ein Test es merkte (dieselbe Lehre wie bei der Statuspille: die VERDRAHTUNG
    # braucht einen eigenen Test, die Regel reicht nicht).
    assert gesehen == [True]


def test_apply_raeumt_den_resume_anker_nur_mit_erlaubnis_weg(project):
    """Beide Richtungen der Erlaubnis — und die zweite ist die teurere.

    MIT Erlaubnis (der `run`-Pfad) muss die unpassende `correction.json` weg, sonst nimmt
    `_correction_cache_matches` sie beim naechsten projektweiten Lauf wieder an und die
    Aufnahme bleibt bis zu einem `--force` rot.

    OHNE Erlaubnis (der CLI-Weg) muss sie liegen bleiben: dort hat ein Mensch die Datei
    hingelegt, und es gibt keinen reuse-Pfad, der sie wieder einfinge. Genau diese Trennung
    ist die Korrektur eines Befundes, den beide Reviewstufen ausgefuehrt haben — die
    Loeschung hing zuerst am Rueckgabewert `"missing"`, und der heisst an fuenf Stellen
    Verschiedenes.
    """
    _root, t = project
    unpassend = json.dumps({"base": "S1", "segments": [{"id": 99, "speaker": "X", "text": "N."}]})

    (t / "S1.correction.json").write_text(unpassend, encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "missing"
    assert (t / "S1.correction.json").exists()

    (t / "S1.correction.json").write_text(unpassend, encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1", verwerfe_unpassende=True) == "missing"
    assert not (t / "S1.correction.json").exists()


def test_apply_verwirft_eine_korrektur_die_eine_ANDERE_aufnahme_nennt(project, capsys):
    """Zweites Erkennungsmerkmal fuer dieselbe Lage (CodeRabbit-CLI, zweimal gemeldet).

    Die Trefferzaehlung faengt das NICHT: Roh-ids sind `0, 1, 2, …` und passen zwischen zwei
    Transkripten zufaellig zusammen. Der Schaden ist derselbe, gegen den der ganze Riegel
    gebaut ist — ein vollstaendig plausibles Dokument mit dem Text einer FREMDEN Aufnahme.
    Erreichbar ueber ein halluziniertes Feld (alle vier Prompts schreiben `"base": "{base}"`
    vor) und ueber den dokumentierten Handweg.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps({
        "base": "S7", "segments": [{"id": 0, "speaker": "X", "text": "Text von S7."}],
    }), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "missing"
    assert not (t / "S1.edit.json").exists()
    assert "nennt eine andere Aufnahme" in capsys.readouterr().out


@pytest.mark.parametrize("segmente", [
    pytest.param([{"id": 0, "speaker": "X", "text": "echt"},
                  {"id": False, "speaker": "X", "text": "untergeschoben"}], id="int-vor-bool"),
    pytest.param([{"id": False, "speaker": "X", "text": "untergeschoben"},
                  {"id": 0, "speaker": "X", "text": "echt"}], id="bool-vor-int"),
])
def test_apply_verwirft_boolesche_kennungen_in_BEIDER_reihenfolge(project, capsys, segmente):
    """Die Reihenfolge entscheidet, ob eine Wache ueber `by_id` ueberhaupt etwas sieht.

    Ein Python-Dict behaelt bei einer Kollision den ERSTEN Schluessel und ersetzt nur den
    Wert. Ausgefuehrt gemessen: `[{"id":0},{"id":False}]` ergibt `Keys: [(0, 'int')]` — mit
    dem Wert des `false`-Eintrags. Eine Wache, die die SCHLUESSEL von `by_id` befragt, meldet
    hier `False` und laesst die untergeschobene Korrektur durch; nur die umgekehrte
    Reihenfolge haette sie gefangen. Genau so stand sie im ersten Anlauf, und der Bot hat es
    hergeleitet, bevor es jemand ausprobiert hat.

    Deshalb wird ueber die KORREKTUR-EINTRAEGE geprueft, und deshalb fahren beide
    Reihenfolgen — ein Test mit nur einer waere in der Haelfte der Faelle vacuous.
    """
    _root, t = project
    (t / "S1.json").write_text(json.dumps({"language": "de", "segments": [
        {"id": i, "start": float(i), "end": i + 1.0, "text": f" Satz {i}.", "words": []}
        for i in range(2)
    ]}), encoding="utf-8")
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": segmente}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "missing"
    assert not (t / "S1.edit.json").exists()
    assert "boolesche Segment-Kennungen" in capsys.readouterr().out


@pytest.mark.parametrize("kennung,roh_id", [
    pytest.param(False, 0, id="false-trifft-segment-0"),
    pytest.param(True, 1, id="true-trifft-segment-1"),
])
def test_apply_verwirft_boolesche_segment_kennungen(project, capsys, kennung, roh_id):
    """`True == 1` und `False == 0` — und beide teilen den Hash ihrer Zahl (CodeRabbit-CLI).

    Eine JSON-Kennung `false` landet damit in `by_id` auf demselben Platz wie `0`, und
    `apply_correction` wendet den Eintrag auf Roh-Segment 0 an. Die Trefferzaehlung sieht das
    nicht: fuer sie ist es ein Treffer wie jeder andere — das Dokument entstuende mit einer
    Korrektur an einer Stelle, die sie nie gemeint hat.

    Verworfen statt gefiltert, und das ist der Punkt: `apply_correction` laeuft VOR der
    Pruefung und hat den Eintrag schon eingewoben. Ihn aus `by_id` zu nehmen aenderte nur die
    ZAHL, nicht das Dokument.
    """
    _root, t = project
    (t / "S1.json").write_text(json.dumps({"language": "de", "segments": [
        {"id": i, "start": float(i), "end": i + 1.0, "text": f" Satz {i}.", "words": []}
        for i in range(2)
    ]}), encoding="utf-8")
    (t / "S1.correction.json").write_text(json.dumps({
        "base": "S1", "segments": [{"id": kennung, "speaker": "X", "text": "Untergeschoben."}],
    }), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "missing"
    assert not (t / "S1.edit.json").exists()
    assert "boolesche Segment-Kennungen" in capsys.readouterr().out
    # Die Positivkontrolle zur Mechanik: die Kennung WUERDE dieses Roh-Segment treffen.
    assert kennung == roh_id


@pytest.mark.parametrize("feld", [
    pytest.param({}, id="base-fehlt"),
    pytest.param({"base": ""}, id="base-leer"),
    pytest.param({"base": "   "}, id="base-nur-leerraum"),
    pytest.param({"base": 5}, id="base-kein-string"),
])
def test_apply_urteilt_NICHT_ueber_einen_unbekannten_basisnamen(project, feld):
    """Gegenkontrolle — die Fehlerrichtung des ganzen Moduls: Unbekanntes verwirft nichts.

    Der DATEINAME ist die Wahrheit; das Feld im Inhalt ist nur der Widerspruch dazu. Fehlt
    es, ist es leer oder traegt es einen fremden Typ, ist der Basisname unbekannt — und eine
    Wache, die daraus einen Fehlschlag macht, verwirft gesunde Korrekturen aelterer Modelle.
    Ohne diese vier Faelle waere die Wache in der gefaehrlichen Richtung ungeprueft.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps(dict(
        feld, segments=[{"id": 0, "speaker": "X", "text": "Neu."}])), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "written"


def test_apply_zaehlt_eine_doppelte_id_EINMAL_und_fasst_den_verlierer_nicht_an(project, capsys):
    """Gezaehlt wird ueber dieselbe Abbildung, die auch angewandt wird — sonst zweierlei.

    `apply_correction` baut `by_id` mit last-wins (edit_model.apply_correction): bei doppelter id
    gewinnt der LETZTE Eintrag, die frueheren werden nie angefasst. Der erste Entwurf dieses
    Riegels lief stattdessen ueber die rohe Liste, und der gegnerische Review hat daraus zwei
    ausgefuehrte Befunde gemacht:

    1. `.strip()` traf den `speaker` des UEBERSCHRIEBENEN Eintrags — bei einem Nicht-String
       ein `AttributeError` AUSSERHALB des `try`, auf dem CLI-Weg also ein roher Traceback.
       Das ist die Klasse, die der Fix vom 17.09.2026 gerade geschlossen hatte.
    2. Drei Eintraege mit derselben id meldeten `3 korrigiert`, angewandt wurde EINE — eine
       Zahl, die Erfolg behauptet, also genau der Fehler, den dieser Riegel behebt.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps({"base": "S1", "segments": [
        {"id": 0, "speaker": 5, "text": "verliert"},          # Nicht-String, wird ueberschrieben
        {"id": 0, "speaker": "Matthias", "text": "gewinnt"},
    ]}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "written"
    aus = capsys.readouterr().out
    assert "(1 Segmente, 1 korrigiert)" in aus
    assert "WARNUNG" not in aus
    doc = json.loads((t / "S1.edit.json").read_text(encoding="utf-8"))
    assert doc["segments"][0]["text"] == "gewinnt"


# ---- Stufe 2b: cmd_run-Orchestrierung (claude-Aufruf gefälscht) ----

def _fake_claude(t, calls):
    """Ersatz für _run_claude: schreibt kanonische Dateien wie das echte claude -p
    (Write-Tool). Zielpfad wird — wie im echten Prompt — aus dem Prompt gelesen."""
    def fake(prompt, workdir):
        calls.append(prompt)
        m = re.search(r"(\S+_glossar\.json)", prompt)
        if m:
            _dump(m.group(1), {"context_summary": "Bäckerei-Interviews.",
                               "proper_nouns": [{"correct": "Matthias"}], "likely_corrections": []})
            return
        if "TREUE-CHECK" in prompt:                      # Verifikations-Pass: prüft cpath, gibt geprüfte Fassung zurück
            cpath = re.search(r"(\S+\.correction\.json)", prompt).group(1)
            corr = json.loads(open(cpath, encoding="utf-8").read())
            corr.setdefault("annotations", []).append("verifiziert (Fake)")   # Text unverändert, nur Beleg
            _dump(cpath, corr)
            return
        m = re.search(r"(\S+\.correction\.json)", prompt)
        if m:
            cpath = m.group(1)
            base = os.path.basename(cpath)[: -len(".correction.json")]
            raw = json.loads((t / (base + ".json")).read_text(encoding="utf-8"))
            _dump(cpath, {"base": base, "context": "Kurzes Gespräch.", "speakers": ["Interviewer"],
                          "segments": [{"id": s["id"], "speaker": "Interviewer", "text": "Ich bin Matthias."}
                                       for s in raw["segments"]],
                          "annotations": [], "summary": "Vorstellung."})
    return fake


def _dump(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def test_run_full_flow(project, monkeypatch):
    _root, t = project
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    # prep + Glossar + Korrektur alle gelaufen
    assert (t / "S1.tagged.txt").exists()
    assert (t / "_glossar.json").exists()
    assert (t / "S1.correction.json").exists()
    # apply hat kanonisches edit.json + md gebaut, Korrektur eingewoben
    doc = json.loads((t / "S1.edit.json").read_text(encoding="utf-8"))
    assert doc["segments"][0]["text"] == "Ich bin Matthias."
    assert doc["segments"][0]["speaker"] == "Interviewer"
    assert doc["human_edited"] is False
    assert "**Interviewer:** [00:00:00.000–00:00:01.000] Ich bin Matthias." in (t / "S1.md").read_text(encoding="utf-8")
    # drei claude-Aufrufe: Glossar + Korrektur + Verifikation
    assert len(calls) == 3
    assert any("TREUE-CHECK" in c for c in calls)                    # Verifikations-Pass lief
    assert "verifiziert (Fake)" in (t / "S1.edit.json").read_text(encoding="utf-8")  # geprüfte Fassung gewann
    assert "verifiziert (Fake)" in (t / "S1.md").read_text(encoding="utf-8")         # -> ## Anmerkungen


def test_run_laesst_eine_ausgetauschte_aufnahme_liegen(project, monkeypatch):
    """#523: der Bereich ist ein Bereich von NAMEN, und ein Name ist wiederverwendbar.

    Loeschen ist waehrend des Laufs erlaubt (#80), Hochladen legt gleichnamig neu an — und
    bis hierher fragte `one()` nur, OB eine Roh-JSON da ist. Der Lauf korrigierte damit eine
    ANDERE Aufnahme als die, die er in seinen Bereich genommen hat, mit dem Glossar eines
    Bestands, zu dem sie nie gehoert hat. Ueber die Oberflaeche erreichbar, ohne Umbau.

    Der Austausch passiert beim Glossar-Aufruf: der laeuft NACH dem Fixieren des Bereichs
    und VOR `one()` — genau das Fenster, um das es geht. Der Zeitpunkt haengt damit an einem
    EREIGNIS im Ablauf, nicht an einer Uhr.

    Positivkontrolle ist `test_run_full_flow` daneben: dieselbe Anlage ohne Austausch
    korrigiert die Datei normal (1 statt 0). Ohne sie belegte dieser Test nur, dass
    irgendetwas nicht korrigiert wurde."""
    _root, t = project
    calls = []
    echt = _fake_claude(t, calls)

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            # Loeschen + gleichnamig neu anlegen — andere Bytes, andere Identitaet.
            roh = t / "S1.json"
            alt = json.loads(roh.read_text(encoding="utf-8"))
            roh.unlink()
            alt["segments"] = [dict(s, text="voellig andere Aufnahme") for s in alt["segments"]]
            _dump(str(roh), alt)
        return echt(prompt, workdir)

    monkeypatch.setattr(correct, "_run_claude", fake)
    assert correct.cmd_run("Demo") == 0, "die ausgetauschte Aufnahme wird nicht korrigiert"
    assert not (t / "S1.correction.json").exists()
    assert not (t / "S1.edit.json").exists(), "und es wird auch nichts angewendet"


def test_ausgetauschte_aufnahme_kippt_den_lauf_nicht_auf_rot(project, monkeypatch, capsys):
    """Befund des kalten Diff-Lesers zu #523 — dieselbe Klasse wie #524, andere Tuer.

    `main` zaehlte den Nenner des Exitcodes ueber `os.path.exists`. Eine ausgetauschte
    Aufnahme ist ANWESEND, wird von `one()` aber zu Recht uebersprungen: bei einem
    Ein-Datei-Bereich also `0 von 1 versucht` ⇒ SystemExit(1) ⇒ Job rot in der Oberflaeche,
    mit einer Begruendung, die auf den KI-Anbieter zeigt, der gar nichts damit zu tun hat.

    Der Lauf hat hier NICHTS falsch gemacht — er hat eine Aufnahme in Ruhe gelassen, die
    nicht mehr die seine war. Das ist kein Fehler, und es darf keinen melden.

    Zweite Zusicherung: der Austausch bekommt eine ZEILE. Ohne sie waere die einzige Spur
    ein fehlendes Ergebnis, und der Lauf meldete „fertig — 0/1" ohne jeden Grund.

    Mutationsprobe: `attempted` zurueck auf `os.path.exists` ⇒ SystemExit(1) ⇒ dieser Test
    rot; die `↷ SKIP`-Zeile entfernt ⇒ die zweite Zusicherung rot."""
    _root, t = project

    def anbieter_tot_mit_austausch(prompt, workdir):
        if "_glossar.json" in prompt:                    # das Fenster nach `[scope]`
            roh = t / "S1.json"
            alt = json.loads(roh.read_text(encoding="utf-8"))
            roh.unlink()
            alt["segments"] = [dict(s, text="andere Aufnahme") for s in alt["segments"]]
            _dump(str(roh), alt)
        return None                                      # der Anbieter liefert nie etwas

    monkeypatch.setattr(correct, "_run_claude", anbieter_tot_mit_austausch)
    correct.main(["run", "Demo", "S1"])                  # kein SystemExit: S1 war nicht mehr S1
    out = capsys.readouterr().out
    assert "↷ SKIP S1 (Roh-Transkript waehrend des Laufs ausgetauscht)" in out
    assert "run: FEHLER" not in out, "der Lauf hat nichts falsch gemacht"


def _austausch(t, base="S1"):
    """Dieselbe Aufnahme loeschen und gleichnamig neu anlegen — andere Bytes, andere Identitaet."""
    roh = t / f"{base}.json"
    alt = json.loads(roh.read_text(encoding="utf-8"))
    roh.unlink()
    alt["segments"] = [dict(s, text="andere Aufnahme") for s in alt["segments"]]
    _dump(str(roh), alt)


def test_identitaet_wird_auch_am_hardware_lock_geprueft(project, monkeypatch, capsys):
    """Befund des gegnerischen Pruefers (Mc): `one()` fragt an DREI Stellen, der bisherige Test
    traf nur die erste — die anderen beiden blieben unter der Mutation gruen.

    Diese hier ist Stelle 2: zwischen der ersten Pruefung und ihr liegt allein das Warten auf
    `_hardware_lock`, und genau dort kann waehrend eines echten Laufs Zeit vergehen (eine
    andere Datei diarisiert gerade). Getroffen wird sie deterministisch, indem der Austausch
    im `__enter__` des Locks passiert — kein Faden, kein Zeitfenster, kein Zufall.

    Der Sensor ist die VORBEREITUNG, nicht die `[active]`-Zeile: Stelle 2 liegt vor
    `cmd_diarize`/`prep_single`, Stelle 3 dahinter. Die `[active]`-Marke taugt dafuer NICHT —
    der projektweite Diarisierungs-Schritt vor dem Glossar druckt sein eigenes Paar fuer
    dieselbe Aufnahme, und der erste Entwurf dieses Tests ist genau darauf hereingefallen
    (gemessen: `[active] S1` stand da, obwohl Stelle 2 richtig gegriffen hatte)."""
    _root, t = project

    class LockDasTauscht:
        def __enter__(self):
            _austausch(t)                      # zwischen Pruefung 1 und Pruefung 2
            return self

        def __exit__(self, *a):
            return False

    vorbereitet = []
    monkeypatch.setattr(correct, "_hardware_lock", LockDasTauscht())
    monkeypatch.setattr(correct, "prep_single", lambda *a, **k: vorbereitet.append(1) or True)
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    assert correct.cmd_run("Demo") == 0
    out = capsys.readouterr().out
    assert "↷ SKIP S1 (Roh-Transkript waehrend des Laufs ausgetauscht)" in out
    assert vorbereitet == [], "Stelle 2 liegt VOR der Vorbereitung — sonst traf der Test Stelle 3"


def test_identitaet_wird_auch_nach_der_diarisierung_geprueft(project, monkeypatch, capsys):
    """Befund des gegnerischen Pruefers (Md) — dieselbe Luecke, Stelle 3.

    Sie liegt hinter dem Hardware-Lock: Diarisierung und Vorbereitung dieser Datei sind durch,
    die KI-Phase steht an. Das ist das LAENGSTE der drei Fenster (pyannote braucht Minuten auf
    der GPU) und damit das, in dem ein Austausch am ehesten passiert. Getroffen, indem
    `cmd_diarize` selbst tauscht.

    Gegenprobe zur Nachbarstelle: die Vorbereitung MUSS hier gelaufen sein — der Lauf war
    schon an der Datei. Lief sie nicht, hat der Test Stelle 2 getroffen und Stelle 3 wieder nicht."""
    _root, t = project
    vorbereitet = []
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **k: _austausch(t))
    monkeypatch.setattr(correct, "prep_single", lambda *a, **k: vorbereitet.append(1) or True)
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    assert correct.cmd_run("Demo") == 0
    out = capsys.readouterr().out
    assert "↷ SKIP S1 (Roh-Transkript waehrend des Laufs ausgetauscht)" in out
    assert vorbereitet == [1], "Stelle 3 liegt HINTER der Vorbereitung — sonst traf der Test Stelle 2"


def test_identitaet_wird_vor_dem_schreiben_noch_einmal_geprueft(project, monkeypatch, capsys):
    """CodeRabbit-CLI, Major — die vierte und teuerste Stelle.

    Zwischen der letzten Pruefung in `one()` und `cmd_apply` liegt die GANZE KI-Phase, also
    Minuten je Datei. Wird die Aufnahme darin ausgetauscht, schriebe `cmd_apply` die Korrektur
    der ALTEN Aufnahme in die `edit.json` der NEUEN — der Schaden aus #523 durch die letzte
    offene Tuer, und durch das mit Abstand groesste Fenster.

    Zwei Zusicherungen, und die zweite ist die, die man uebersieht: die `correction.json` muss
    WEG sein. Sie ist der Resume-Anker (`one()` ueberspringt eine Datei, die schon eine hat) —
    liegengelassen wuerde sie beim naechsten Lauf auf die neue Aufnahme angewendet, also
    dasselbe Ergebnis mit einem Lauf Verspaetung.

    Mutationsprobe: die Pruefung vor `cmd_apply` entfernt ⇒ `S1.edit.json` entsteht ⇒ rot."""
    _root, t = project
    echt = _fake_claude(t, [])

    def fake(prompt, workdir):
        ergebnis = echt(prompt, workdir)
        if ".correction.json" in prompt and "TREUE-CHECK" not in prompt:
            _austausch(t)                    # der Tausch passiert WAEHREND der KI-Phase
        return ergebnis

    monkeypatch.setattr(correct, "_run_claude", fake)
    assert correct.cmd_run("Demo") == 0
    out = capsys.readouterr().out
    assert "↷ SKIP S1 (Roh-Transkript waehrend des Laufs ausgetauscht)" in out
    assert not (t / "S1.edit.json").exists(), "die fremde Korrektur darf nicht geschrieben werden"
    assert not (t / "S1.correction.json").exists(), \
        "der Resume-Anker muss weg — sonst wendet ihn der naechste Lauf an"


def test_run_no_verify_skips_verify(project, monkeypatch):
    _root, t = project
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo", verify=False) == 1
    assert len(calls) == 2                                   # nur Glossar + Korrektur, kein Verify
    assert all("TREUE-CHECK" not in c for c in calls)
    assert "verifiziert (Fake)" not in (t / "S1.edit.json").read_text(encoding="utf-8")


def test_run_verify_invalid_restores_stage1(project, monkeypatch):
    _root, t = project

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        cpath = re.search(r"(\S+\.correction\.json)", prompt).group(1)
        if "TREUE-CHECK" in prompt:                          # Verify schreibt kaputtes JSON
            with open(cpath, "w", encoding="utf-8") as fh:
                fh.write("{ kaputt kein json")
            return
        _dump(cpath, {"base": "S1", "context": "x", "speakers": ["Interviewer"],
                      "segments": [{"id": 0, "speaker": "Interviewer", "text": "Ich bin Matthias."}],
                      "annotations": [], "summary": "ok"})
    monkeypatch.setattr(correct, "_run_claude", fake)
    assert correct.cmd_run("Demo") == 1                      # Rollback -> gültige Erst-Korrektur bleibt, apply läuft
    corr = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
    assert corr["segments"][0]["text"] == "Ich bin Matthias."   # zurückgerollt, nicht das kaputte JSON
    assert "Ich bin Matthias." in (t / "S1.edit.json").read_text(encoding="utf-8")


def test_main_no_verify_flag_and_env(project, monkeypatch):
    seen = {}
    monkeypatch.setattr(correct, "cmd_run",
                        lambda project, base=None, force=False, verify=True: seen.update(verify=verify) or 1)
    correct.main(["run", "Demo"]);                assert seen["verify"] is True   # Default an
    correct.main(["run", "Demo", "--no-verify"]); assert seen["verify"] is False  # Flag schaltet ab
    monkeypatch.setenv("TRANSKRIBOR_VERIFY", "0")
    correct.main(["run", "Demo"]);                assert seen["verify"] is False  # Env schaltet ab


def test_run_skips_human_edited(project, monkeypatch):
    _root, t = project
    (t / "S1.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Von Hand."}]}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 0
    assert not (t / "S1.correction.json").exists()      # keine Korrektur für die Datei erzeugt
    assert "Von Hand." in (t / "S1.edit.json").read_text(encoding="utf-8")  # unangetastet
    assert all(".correction.json" not in c for c in calls)  # claude nie für S1 korrigiert


def test_run_reuses_existing_correction(project, monkeypatch):
    _root, t = project
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "Schon da."}]}),
        encoding="utf-8")
    correct._stamp_correction_context(str(t / "S1.correction.json"), "", evidence="")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    assert all(".correction.json" not in c for c in calls)  # kein claude-Korrekturlauf für S1
    assert "Schon da." in (t / "S1.edit.json").read_text(encoding="utf-8")  # apply nutzte vorhandene


def test_run_reuses_fresh_glossary(project, monkeypatch):
    _root, t = project
    # vorhandenes Glossar, neuer als alle .raw.txt -> soll NICHT neu per claude gebaut werden
    gpath = t / "_glossar.json"
    gpath.write_text(json.dumps(
        {"context_summary": "vorhanden", "proper_nouns": [{"correct": "Matthias"}],
         "likely_corrections": [],
         "_source_snapshot": _glossary_cache_metadata(t)}), encoding="utf-8")
    raw_mtime = (t / "S1.raw.txt").stat().st_mtime
    os.utime(gpath, (raw_mtime + 10, raw_mtime + 10))   # deterministisch neuer als raw
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    assert all("_glossar.json" not in c for c in calls)   # Glossar wiederverwendet, kein claude-Aufruf
    assert any(".correction.json" in c for c in calls)    # Datei-Korrektur lief trotzdem


def test_run_regenerates_stale_glossary(project, monkeypatch):
    _root, t = project
    # veraltetes Glossar (aelter als eine .raw.txt, z.B. nach Neu-Transkription) -> neu bauen
    gpath = t / "_glossar.json"
    gpath.write_text(json.dumps(
        {"context_summary": "alt", "proper_nouns": [], "likely_corrections": [],
         "_source_snapshot": _glossary_cache_metadata(t)}), encoding="utf-8")
    g_mtime = gpath.stat().st_mtime
    os.utime(t / "S1.raw.txt", (g_mtime + 10, g_mtime + 10))   # raw neuer -> Glossar stale
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    assert any("_glossar.json" in c for c in calls)       # Glossar neu erzeugt (nicht stale wiederverwendet)


def test_run_reruns_stale_correction(project, monkeypatch):
    _root, t = project
    # veraltete correction.json (aelter als die Roh-JSON) -> claude muss neu laufen, nicht reusen
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "X", "text": "Veraltet."}]}), encoding="utf-8")
    c_mtime = (t / "S1.correction.json").stat().st_mtime
    os.utime(t / "S1.json", (c_mtime + 10, c_mtime + 10))   # Roh neuer -> correction stale
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    assert any("S1.correction.json" in c for c in calls)   # neu korrigiert (stale nicht wiederverwendet)
    edit = (t / "S1.edit.json").read_text(encoding="utf-8")
    assert "Ich bin Matthias." in edit and "Veraltet." not in edit


def test_run_continues_after_missing_correction(project, monkeypatch):
    _root, t = project
    # zweite Datei, deren claude-Korrektur "fehlschlägt" (keine correction.json)
    raw2 = {"language": "de", "segments": [
        {"id": 0, "start": 0.0, "end": 1.0, "text": " Test.",
         "compression_ratio": 1.0, "no_speech_prob": 0.01, "avg_logprob": -0.3, "words": []}]}
    (t / "S2.json").write_text(json.dumps(raw2), encoding="utf-8")

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        if "S1.correction.json" in prompt:
            _dump(re.search(r"(\S+\.correction\.json)", prompt).group(1),
                  {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "Ok."}]})
        # S2: schreibt nichts -> simuliert claude-Fehler
    monkeypatch.setattr(correct, "_run_claude", fake)
    assert correct.cmd_run("Demo") == 1                 # nur S1 erfolgreich, Lauf bricht nicht ab
    assert (t / "S1.edit.json").exists()
    assert not (t / "S2.edit.json").exists()


def test_run_survives_corrupt_raw(project, monkeypatch):
    _root, t = project
    (t / "S2.json").write_text("{ kaputt, kein json", encoding="utf-8")  # z.B. abgebrochene Transkription

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        cpath = re.search(r"(\S+\.correction\.json)", prompt).group(1)
        # `base` aus dem Pfad, wie es das echte `claude -p` tut — alle vier Prompts schreiben
        # `"base": "{base}"` vor. Hier stand ein Platzhalter `"x"`, und das war folgenlos,
        # solange niemand das Feld prueft; seit T-199 prueft es jemand, und die Attrappe
        # behauptete damit eine Korrektur, die zu einer fremden Aufnahme gehoert.
        _dump(cpath, {"base": os.path.basename(cpath)[: -len(".correction.json")],
                      "segments": [{"id": 0, "speaker": "Interviewer", "text": "ok"}]})
    monkeypatch.setattr(correct, "_run_claude", fake)
    # S1 wird korrigiert, S2 (korrupte Roh-JSON) übersprungen — kein Absturz des Batches
    assert correct.cmd_run("Demo") == 1
    assert (t / "S1.tagged.txt").exists()               # prep hat S1 trotz korruptem S2 getaggt
    assert (t / "S1.edit.json").exists()
    assert not (t / "S2.edit.json").exists()


def test_run_survives_falsch_geformtes_raw(project, monkeypatch, capsys):
    """Die Luecke, die `test_run_survives_corrupt_raw` daneben NICHT sieht.

    Der Nachbartest oben nimmt UNPARSEBARES JSON — das wirft `JSONDecodeError`, eine
    Unterklasse von `ValueError`, und `prep_single` fing das schon immer. Eine Roh-JSON, die
    sauber PARST aber falsche Typen traegt, wirft dagegen `AttributeError` aus
    `tag_uncertain_segments` und fiel durch alle drei Schichten: `prep_single` (enger Filter),
    `one()` (try/finally ohne except) und `ex.map`. Reproduziert am 17.09.2026: der ganze
    `cmd_run` starb, `run: fertig` wurde nie gedruckt — waehrend die gesunde Aufnahme fertig
    auf der Platte lag und niemand davon erfuhr.
    """
    _root, t = project
    (t / "S2.json").write_text(json.dumps({"language": "de", "segments": "kaputt"}),
                               encoding="utf-8")

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        cpath = re.search(r"(\S+\.correction\.json)", prompt).group(1)
        # `base` aus dem Pfad, wie es das echte `claude -p` tut — alle vier Prompts schreiben
        # `"base": "{base}"` vor. Hier stand ein Platzhalter `"x"`, und das war folgenlos,
        # solange niemand das Feld prueft; seit T-199 prueft es jemand, und die Attrappe
        # behauptete damit eine Korrektur, die zu einer fremden Aufnahme gehoert.
        _dump(cpath, {"base": os.path.basename(cpath)[: -len(".correction.json")],
                      "segments": [{"id": 0, "speaker": "Interviewer", "text": "ok"}]})
    monkeypatch.setattr(correct, "_run_claude", fake)

    assert correct.cmd_run("Demo") == 1
    out = capsys.readouterr().out
    assert (t / "S1.edit.json").exists()
    assert not (t / "S2.edit.json").exists()
    # Die Bilanz ist die eigentliche Zusicherung: ohne sie hat der Lauf die fertige Aufnahme
    # zwar geschrieben, aber nie gemeldet — genau der gemessene Schaden.
    assert "run: fertig — 1/2" in out, out
    assert "prep: SKIP S2" in out, out


@pytest.mark.parametrize("roh", [
    {"segments": "kaputt"},                                    # str statt Liste
    {"segments": {"id": 0}},                                   # dict statt Liste
    {"segments": None},                                        # null
    {"segments": [5]},                                         # Zahl statt Segment
    {"segments": [None]},                                      # null statt Segment
    {"segments": [{"id": 0, "words": "kaputt"}]},              # str statt Wortliste
    {"segments": [{"id": 0, "words": [5]}]},                   # Zahl statt Wort
    {"segments": [{"id": 0, "words": [{"word": 5}]}]},         # Zahl als Wort
    {"segments": [{"id": 0, "words": [{"word": " x", "probability": "hoch"}]}]},   # Text
    {"segments": [{"id": 0, "words": [{"word": " x", "probability": None}]}]},     # null
    {"segments": [{"id": 0, "text": 5}]},                      # Zahl als Text
])
def test_prep_single_ueberspringt_jede_falsch_geformte_roh_json(project, roh):
    """Der BELEG fuer die Reichweite des Filters — vorher stand sie als Zahl im Kommentar.

    Der Vorab-Check des Bots hatte recht: „18 Formen geprueft" war eine Messung ohne Artefakt
    im Repo (sie lag im Scratchpad eines Pruefers). Eine Zahl, die niemand nachfahren kann, ist
    in drei Monaten eine Behauptung. Jetzt steht die Reichweite als Liste da und laeuft mit.

    Alle elf parsen als JSON und sind trotzdem unbrauchbar; keine darf werfen, jede muss als
    uebersprungen gelten.
    """
    _root, t = project
    (t / "S1.json").write_text(json.dumps({"language": "de", **roh}), encoding="utf-8")

    assert correct.prep_single("Demo", "S1") is False
    assert not (t / "S1.tagged.txt").exists()


def test_prep_single_getragene_grenze_die_riesige_zahl_entkommt(project):
    """Die GRENZE des Filters, ebenfalls als Test statt als Behauptung.

    `-10**400` als Wahrscheinlichkeit ist kleiner als die Schwelle, also wird formatiert — und
    `f"{prob:.2f}"` auf einem int dieser Groesse wirft `OverflowError`, der ausserhalb des
    Filters liegt. Der Lauf stirbt daran wie vorher.

    Der Test haelt die Grenze fest, statt sie zu beschreiben: wer den Filter spaeter weitet,
    bekommt hier ein rotes Ergebnis und entscheidet bewusst. Was der Kommentar NICHT mehr
    behauptet: dass Whisper solche Werte nie schreibt — das ist eine Aussage ueber ein fremdes
    Werkzeug, die hier niemand gemessen hat.
    """
    _root, t = project
    (t / "S1.json").write_text(
        '{"language": "de", "segments": [{"id": 0, "words": '
        '[{"word": " x", "probability": -1' + "0" * 400 + '}]}]}', encoding="utf-8")

    with pytest.raises(OverflowError):
        correct.prep_single("Demo", "S1")


def test_prep_single_ueberspringt_falsch_geformte_diar_json(project, monkeypatch):
    """Zweite Quelle derselben Klasse, eine Zeile neben der ersten.

    `_load_diar_clusters` verspricht in seinem Kommentar, den prep-Batch nie zu killen — sein
    `except Exception` deckt aber nur das Laden (Zeile 212), nicht das Dict-Comprehension
    darunter (215). Eine `diar.json`, die parst und falsche Typen traegt, wirft also an dem
    `try` vorbei. Der breite Filter in `prep_single` faengt es mit; ohne diesen Test bliebe
    genau dieser Mitfang unbewacht.

    Direkt gegen `prep_single` statt ueber `cmd_run`, weil die Diarisierung dafuer AN sein
    muss und die Fixture sie bewusst abschaltet (kein Test ruehrt echtes pyannote an) —
    `prep_single` liest nur das fertige Sidecar.
    """
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    (t / "S1.diar.json").write_text(json.dumps({"segments": "kaputt"}), encoding="utf-8")

    assert correct.prep_single("Demo", "S1") is False
    assert not (t / "S1.tagged.txt").exists()


@pytest.mark.parametrize("roh", [
    # `segments` als Zeichenkette -> `seg.get` auf einem `str` -> AttributeError
    {"language": "de", "segments": "kaputt"},
    # Wort-Wahrscheinlichkeit als Text -> `prob < threshold` -> TypeError. DIESE Form ist der
    # Waechter fuer die zweite Haelfte des neuen Filters: ohne sie blieb die Mutation
    # „`TypeError` aus dem Tupel streichen" gruen (gegnerischer Pruefer, 174/174).
    {"language": "de", "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": " x",
                                     "words": [{"word": " x", "probability": "hoch"}]}]},
])
def test_cmd_prep_ueberspringt_falsch_geformtes_raw(project, capsys, roh):
    """Die ZWEITE Aufrufstelle von `prep_single` — ohne sie waere es ein Fix an einer Stelle.

    `cmd_prep` zaehlt mit `sum(1 for base in bases(project) if prep_single(...))`. Ein Wurf
    daraus toetet die Summe genauso wie er `cmd_run` toetete; ausgefuehrt gemessen vom kalten
    Plan-Pruefer am 17.09.2026 (S1 getaggt, Bilanzzeile nie gedruckt).
    """
    _root, t = project
    (t / "S2.json").write_text(json.dumps(roh), encoding="utf-8")

    assert correct.cmd_prep("Demo") == 1
    out = capsys.readouterr().out
    assert (t / "S1.tagged.txt").exists()
    assert not (t / "S2.tagged.txt").exists()
    assert "prep: 1 Datei(en) getaggt" in out, out


def test_apply_meldet_erfolg_wenn_nur_md_export_scheitert(project, monkeypatch, capsys):
    """Ein geschriebenes Ergebnis ist kein Fehlschlag — und die alte `.md` ist eine Luege.

    Die `edit.json` ist das kanonische Dokument, die `.md` ihr Export. Scheitert ALLEIN der
    Export, stand die `edit.json` bereits vollstaendig auf der Platte, gemeldet wurde aber
    `0/1` mit Exitcode 1 (reproduziert 17.09.2026) — ein roter Lauf auf einem richtigen
    Ergebnis, und die `correction.json` blieb liegen.

    Die zweite Zusicherung kommt vom kalten Plan-Pruefer: `app._get_or_render_md` liefert eine
    VORHANDENE `.md` unbesehen zurueck. Bliebe die alte stehen, bekaemen die Export-Wege eine
    veraltete Fassung zu einer neuen `edit.json`. Entfernt, rendern sie frisch aus dem Dokument.
    """
    _root, t = project
    _dump(t / "S1.correction.json",
          {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "Neu."}]})
    (t / "S1.md").write_text("ALTE FASSUNG", encoding="utf-8")

    echt = paths.atomic_write

    def md_wirft(pfad, inhalt, *a, **kw):
        if str(pfad).endswith(".md"):
            raise OSError(28, "kein Platz auf dem Geraet")
        return echt(pfad, inhalt, *a, **kw)
    monkeypatch.setattr(paths, "atomic_write", md_wirft)

    assert correct.cmd_apply("Demo", "S1") == "written"
    out = capsys.readouterr().out
    doc = json.loads((t / "S1.edit.json").read_text(encoding="utf-8"))
    assert len(doc["segments"]) == 1
    assert not (t / "S1.md").exists(), "die veraltete .md muss weg sein, sonst exportiert sie Altes"
    assert "md-Export fehlgeschlagen" in out, out


def test_apply_verspricht_keine_neuerzeugung_wenn_auch_das_entfernen_scheitert(
        project, monkeypatch, capsys):
    """Der Unterfall, in dem die Zusage falsch waere — Befund der CodeRabbit-CLI.

    Scheitern Schreiben UND Entfernen (dieselben Rechte treffen beides), bleibt die alte `.md`
    liegen, und `app._get_or_render_md` liefert eine VORHANDENE Datei unbesehen aus. Eine
    Meldung, die Neuerzeugung zusagt, ist dann genau dort falsch, wo sie zaehlt. Der Lauf
    bleibt trotzdem ein Erfolg: die `edit.json` steht vollstaendig da.
    """
    _root, t = project
    _dump(t / "S1.correction.json",
          {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "Neu."}]})
    (t / "S1.md").write_text("ALTE FASSUNG", encoding="utf-8")

    echt = paths.atomic_write

    def md_wirft(pfad, inhalt, *a, **kw):
        if str(pfad).endswith(".md"):
            raise OSError(13, "kein Zugriff")
        return echt(pfad, inhalt, *a, **kw)
    monkeypatch.setattr(paths, "atomic_write", md_wirft)
    monkeypatch.setattr(correct.os, "remove",
                        lambda p: (_ for _ in ()).throw(OSError(13, "kein Zugriff")))

    assert correct.cmd_apply("Demo", "S1") == "written"
    out = capsys.readouterr().out
    assert (t / "S1.md").read_text(encoding="utf-8") == "ALTE FASSUNG"   # sie liegt noch da
    assert "kann veraltet sein" in out, out
    assert "neu erzeugt" not in out, out


@pytest.mark.parametrize("kaputt", [
    '[]',                                     # gueltiges JSON, kein Objekt -> ValueError (_load)
    '{ kaputt',                               # unparsebar               -> JSONDecodeError
    '{"segments": [{"id": 0, "text": 5}]}',   # Zahl statt Text          -> TypeError
    '{"segments": [{"id": 0, "speaker": 5, "text": "x"}]}',   # Zahl als Sprecher -> TypeError
])
def test_apply_meldet_kaputte_correction_statt_abzustuerzen(project, capsys, kaputt):
    """Der dritte Einstiegspunkt — `correct apply` von Hand, der einzige ganz ohne Fang.

    Die beiden Ladezeilen und `apply_correction` lagen in keinem `try`: eine kaputte
    `correction.json` endete als roher Traceback statt als Meldung. Ausgefuehrt gemessen vom
    kalten Plan-Pruefer mit drei Formen — drei Abbrueche.

    VIER Formen, weil die ersten beiden den Filter nicht vollstaendig bewachen: sie werfen
    `ValueError`, und den fing er schon vorher. Die TYPFEHLER sind der Zweck der neuen Zeile,
    und ohne sie blieb die Mutation „Filter zurueck auf (OSError, ValueError)" gruen
    (gegnerischer Pruefer, 174/174 — ein Waechter, der seine eigene Erweiterung nicht prueft).
    Beide Typformen kommen durch `_valid_correction`: es prueft nur parst/dict/`segments`-
    nichtleere-Liste, keine Elementtypen. Genau deshalb ist dieser Ausgang KEIN TOCTOU-Fall,
    sondern der Regelpfad einer schlechten LLM-Antwort.
    """
    _root, t = project
    (t / "S1.correction.json").write_text(kaputt, encoding="utf-8")

    assert correct.cmd_apply("Demo", "S1") == "missing"
    out = capsys.readouterr().out
    assert not (t / "S1.edit.json").exists()
    assert "S1" in out and "KAPUTT" in out, out


def test_cli_apply_endet_rot_wenn_nichts_geschrieben_wurde(project, capsys):
    """Der Exitcode des Handwegs — er fiel ersatzlos weg, und der Fang machte daraus einen
    stillen Erfolg.

    Vor dem Fang endete eine kaputte `correction.json` hier im Traceback, also mit Exitcode 1.
    Seit `cmd_apply` sie faengt, war es eine 0 auf einem Lauf, der nichts geschrieben hat —
    wer `apply` als Assemblierschritt aufruft (ein Skript, eine Pipeline, der Handweg aus
    CLAUDE.md), lief damit weiter statt zu stoppen. Beide Pruefer haben es unabhaengig
    gemessen.
    """
    _root, t = project
    (t / "S1.correction.json").write_text('{"segments": [{"id": 0, "text": 5}]}',
                                          encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        correct.main(["apply", "Demo", "S1"])
    assert ei.value.code != 0
    assert "KAPUTT" in capsys.readouterr().out


def test_cli_apply_endet_gruen_wenn_geschrieben_wurde(project, capsys):
    """Die Gegenrichtung, ohne die der Riegel oben ein Daueralarm waere.

    Die drei `"skipped"`-Ausgaenge von `cmd_apply` sind die Schutzpfade dieses Repos und
    heissen „deine Fassung bleibt stehen" — sie duerfen NICHT rot faerben. Hier der
    Normalfall: eine gueltige Korrektur wird angewendet, der Lauf endet ohne SystemExit.
    """
    _root, t = project
    _dump(t / "S1.correction.json",
          {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "Neu."}]})
    correct.main(["apply", "Demo", "S1"])            # kein SystemExit
    assert (t / "S1.edit.json").exists()
    assert "edit.json + md" in capsys.readouterr().out


def test_run_bilanz_nennt_nicht_den_anbieter_bei_kaputter_roh_json(project, monkeypatch, capsys):
    """Der PREP-Weg — und er ist der, den dieser Umbau selbst verbreitert hat.

    Seit `prep_single` die Typfehler faengt, endet eine kaputte Roh-JSON als `False` statt als
    Wurf: NICHT mehr im `except` von `correct_ai_single`, wo der Zaehler zuerst allein sass.
    Gemessen von beiden Pruefern — der Lauf endete sauber mit einer Falschauskunft ueber einen
    Anbieter, der fuer diese Datei nie gefragt wurde.
    """
    _root, t = project
    (t / "S1.json").write_text(json.dumps({"language": "de", "segments": "kaputt"}),
                               encoding="utf-8")

    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        _dump(re.search(r"(\S+\.correction\.json)", prompt).group(1),
              {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "ok"}]})
    monkeypatch.setattr(correct, "_run_claude", fake)

    with pytest.raises(SystemExit) as ei:
        correct.main(["run", "Demo", "--no-verify"])
    out = capsys.readouterr().out
    assert ei.value.code != 0
    assert "prep: SKIP S1" in out, out
    assert "KI-Anbieter nicht erreichbar" not in out, out
    assert "siehe die Fehlerzeilen oben" in out, out


def test_run_bilanz_nennt_nicht_den_anbieter_bei_kaputter_correction(project, monkeypatch,
                                                                     capsys):
    """Der KAPUTT-Weg — die Stelle, an der zwei Teile dieses Umbaus einander aufhoben.

    `cmd_apply` faengt eine unbrauchbare `correction.json` jetzt selbst und gibt `"missing"`
    zurueck, statt zu werfen — der Fall verliesse damit genau die Zaehlung, die der Zusatzfund
    eingebaut hat. Die liegengebliebene Datei kommt ueber den reuse-Pfad, ohne dass der
    Anbieter ueberhaupt gefragt wird; `_valid_correction` winkt sie durch (es prueft keine
    Elementtypen).
    """
    _root, t = project
    (t / "S1.correction.json").write_text('{"segments": [{"id": 0, "text": 5}]}',
                                          encoding="utf-8")
    correct._stamp_correction_context(str(t / "S1.correction.json"), "", evidence="")
    monkeypatch.setattr(correct, "_run_claude", lambda prompt, workdir: None)

    with pytest.raises(SystemExit) as ei:
        correct.main(["run", "Demo", "--no-verify"])
    out = capsys.readouterr().out
    assert ei.value.code != 0
    assert "KAPUTT S1" in out, out
    assert "KI-Anbieter nicht erreichbar" not in out, out
    assert "siehe die Fehlerzeilen oben" in out, out


def test_run_bilanz_nennt_nicht_den_anbieter_bei_echtem_fehler(project, monkeypatch, capsys):
    """Die Schlusszeile beschuldigte den KI-Anbieter, auch wenn der sauber geliefert hatte.

    Gemessen 17.09.2026: ein gescheiterter Dateischreibvorgang erzeugte woertlich
    `KI-Anbieter nicht erreichbar oder ohne Ausgabe` — wer das liest, sucht an der falschen
    Stelle. Der Anbieter-Hinweis bleibt der Rueckfall fuer den Fall, in dem wirklich nichts
    zurueckkam; er darf nur nicht mehr jeden Fehler erklaeren.
    """
    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        _dump(re.search(r"(\S+\.correction\.json)", prompt).group(1),
              {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "ok"}]})
    monkeypatch.setattr(correct, "_run_claude", fake)
    monkeypatch.setattr(correct, "cmd_apply",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Platte voll")))

    with pytest.raises(SystemExit) as ei:
        correct.main(["run", "Demo", "--no-verify"])
    out = capsys.readouterr().out
    assert ei.value.code != 0
    assert "KI-Anbieter nicht erreichbar" not in out, out
    assert "siehe die Fehlerzeilen oben" in out, out


# ---- _run_claude: Vertrag (argv/cwd/stdin/timeout) + Fehlerzweige (subprocess gefälscht) ----

def test_run_claude_argv_and_confinement(project, monkeypatch):
    from webtool import paths
    captured = {}

    class _R:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        captured["kw"] = kw
        return _R()

    monkeypatch.setattr(correct, "_claude_exe", lambda: "C:/fake/claude.exe")
    monkeypatch.setattr(correct.subprocess, "run", fake_run)
    tdir = paths.transkripte_dir("Demo")
    correct._run_claude("MEIN PROMPT", tdir)
    assert captured["cmd"] == [
        "C:/fake/claude.exe", "-p", "--model", "opus",
        "--permission-mode", "acceptEdits", "--allowedTools", "Read,Write",
        # kein MCP-Server: halbiert den Startup und haelt die persoenlichen Server (Mail,
        # Notion, …) aus einem Lauf raus, der nicht vertrauenswuerdigen Text verarbeitet
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--add-dir", tdir,
    ]
    assert captured["kw"]["cwd"] == tdir                 # Confinement auf EIN Projekt
    assert captured["kw"]["input"] == "MEIN PROMPT"      # Prompt über stdin, nicht argv
    assert captured["kw"]["timeout"] == correct.CLAUDE_TIMEOUT
    # Der Projektbaum als Ganzes darf es NICHT sein: ein praepariertes Transkript koennte
    # sonst in die Transkripte jedes anderen Projekts schreiben (Prompt-Injection).
    assert captured["kw"]["cwd"] != paths.projekte_root()


def test_ask_llm_confines_claude_to_the_output_dir(project, monkeypatch):
    """_ask_llm leitet den Schreibbereich aus dem Zielpfad ab — genau EIN Projekt."""
    from webtool import paths
    _root, t = project
    gesehen = {}
    monkeypatch.setattr(correct.llm, "use_api", lambda: False)
    monkeypatch.setattr(correct, "_run_claude", lambda p, wd: gesehen.update(workdir=wd))
    correct._ask_llm("prompt", [], str(t / "S1.correction.json"))
    assert gesehen["workdir"] == str(t)
    assert gesehen["workdir"] != paths.projekte_root()


def test_run_claude_missing_exe_is_silent(project, monkeypatch):
    ran = {"subprocess": False}
    monkeypatch.setattr(correct.shutil, "which", lambda name: None)   # claude nicht auf PATH
    monkeypatch.setattr(correct.subprocess, "run",
                        lambda *a, **k: ran.__setitem__("subprocess", True))
    correct._run_claude("x", ".")                             # darf nicht crashen
    assert ran["subprocess"] is False                    # still geschluckt: kein subprocess-Aufruf


def test_run_claude_nonzero_returncode_logs(project, monkeypatch, capsys):
    class _R:
        returncode = 2
        stdout = "boom"
        stderr = ""

    monkeypatch.setattr(correct, "_claude_exe", lambda: "claude")
    monkeypatch.setattr(correct.subprocess, "run", lambda *a, **k: _R())
    correct._run_claude("x", ".")                             # kein Crash bei exit!=0
    assert "claude exit 2" in capsys.readouterr().out


def test_run_claude_fehlerausgabe_bleibt_EINE_zeile(project, monkeypatch, capsys):
    r"""Der Fehlerauszug des claude-Prozesses darf dem Parser keinen ZEILENANFANG schenken.

    NEUNTE Fremdtext-Druckstelle: die acht anderen bekamen `_einzeilig` mit dem B2-Fix,
    diese blieb uebrig (CodeRabbit an PR #433). `tail` sind bis zu 500 Zeichen roher
    stdout+stderr eines Prozesses, der nicht vertrauenswuerdigen Transkripttext verarbeitet.

    Der INVENTAR-Eintrag `'  claude exit {}: {}'` steht auf `ignoriert` und schuetzt hier
    NICHT: nicht diese Zeile ist die Gefahr, sondern der eingebettete Umbruch — danach traegt
    FREMDTEXT den Zeilenanfang, und daran haengen die praefixlosen Muster (`^apply:`) sowie
    `jobs.py`s `[done]`. Scharf ist der Weg seit v0.48.0, weil die Korrektur INNERHALB des
    Transkriptions-Jobs laeuft, dessen stdout `jobPhases.ts` liest.
    """
    class _R:
        returncode = 2
        stdout = "boom\napply: Fremd -> edit.json"
        stderr = "\n[done] Fremd"

    monkeypatch.setattr(correct, "_claude_exe", lambda: "claude")
    monkeypatch.setattr(correct.subprocess, "run", lambda *a, **k: _R())
    correct._run_claude("x", ".")
    zeilen = capsys.readouterr().out.splitlines()
    exit_zeilen = [z for z in zeilen if "claude exit 2" in z]
    assert len(exit_zeilen) == 1                       # Positivkontrolle: die Zeile kam ueberhaupt
    # Der Fremdtext steht IN der Zeile, nicht darunter — ohne `_einzeilig` waere er eine
    # eigene physische Zeile und diese Zusicherung rot.
    assert "apply: Fremd -> edit.json" in exit_zeilen[0]
    assert "[done] Fremd" in exit_zeilen[0]
    # ... und keine Zeile faengt mit einem Muster an, das ein Verbraucher liest.
    assert not any(z.startswith("apply:") or z.startswith("[done]") for z in zeilen)


def test_run_claude_timeout_is_caught(project, monkeypatch, capsys):
    def boom(*a, **k):
        raise correct.subprocess.TimeoutExpired(cmd="claude", timeout=correct.CLAUDE_TIMEOUT)

    monkeypatch.setattr(correct, "_claude_exe", lambda: "claude")
    monkeypatch.setattr(correct.subprocess, "run", boom)
    correct._run_claude("x", ".")                             # Timeout gefangen, kein Crash
    assert "Timeout" in capsys.readouterr().out


# ---- 2C: CLI-Exitcode signalisiert Total-Ausfall (sonst wird der Job faelschlich "done") ----

def test_run_cli_exits_nonzero_when_nothing_corrected(project, monkeypatch, capsys):
    # claude schreibt nie etwas (z.B. nicht auf PATH) -> jede versuchte Datei schlaegt fehl
    monkeypatch.setattr(correct, "_run_claude", lambda prompt, workdir: None)
    with pytest.raises(SystemExit) as ei:
        correct.main(["run", "Demo"])
    out = capsys.readouterr().out
    assert ei.value.code != 0                            # Job-Signal: Fehler, nicht "done"
    # Die GEGENRICHTUNG zum Fehlerzweig der Schlusszeile, und ohne sie war der Zweig nur halb
    # bewacht: hier hat der Anbieter wirklich nichts Brauchbares geliefert (`✗ FEHLT/ungueltig`,
    # wurffrei und bewusst ungezaehlt), der Anbieter-Hinweis ist also RICHTIG und muss
    # stehenbleiben. Gemessen vom gegnerischen Pruefer: `elif _letzte_fehler:` -> `elif True:`
    # liess alle 174 Tests gruen, weil nur die Richtung „Zweig tot" einen Test hatte.
    assert "KI-Anbieter nicht erreichbar" in out, out


def test_run_cli_ok_when_all_human_edited(project, monkeypatch):
    _root, t = project
    (t / "S1.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Von Hand."}]}), encoding="utf-8")
    monkeypatch.setattr(correct, "_run_claude", lambda prompt, workdir: None)
    correct.main(["run", "Demo"])                        # alles uebersprungen -> kein Fehlalarm


@pytest.mark.parametrize("fremd", [True, False], ids=["FREMD=1", "FREMD=0"])
def test_run_cli_ok_wenn_fremddatei_waehrend_des_laufs_entsteht(project, monkeypatch, fremd):
    """`main` urteilt ueber den Bereich, den `cmd_run` fixiert hat — nicht ueber einen zweiten
    Scan (#524).

    Aufbau wie im Issue: S1 ist `human_edited` (wird zu Recht uebersprungen), und WAEHREND des
    Laufs legt ein paralleler Transkriptionslauf eine fremde Roh-JSON `F.json` ab — hier am
    EREIGNIS „Glossar-Aufruf" eingeschleust (dasselbe Muster wie `mit_nachschub` weiter
    unten), nicht an einer Uhr. Vorher stand `F` im Nenner des Exitcodes („0 von 1 versuchten
    Datei(en) korrigiert") und der Job wurde rot, mit einer Begruendung, die auf den
    KI-Anbieter zeigte. FREMD=0 ist die Negativkontrolle: derselbe Lauf ohne Fremddatei war
    schon immer gruen. Die Positivkontrolle des Fehlerpfads bleibt
    `test_run_cli_exits_nonzero_when_nothing_corrected`.

    Mutationsprobe: `main` zurueck auf `present = bases(...)` — der FREMD=1-Fall wird rot.
    """
    _root, t = project
    (t / "S1.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Von Hand."}]}), encoding="utf-8")

    def anbieter_tot_mit_nachschub(prompt, workdir):
        if fremd and "_glossar.json" in prompt:          # das Fenster nach `[scope]`
            _dump(str(t / "F.json"), {"language": "de", "segments": [
                {"id": 0, "start": 0.0, "end": 1.0, "text": "Fremd."}]})
        return None                                      # der Anbieter liefert nie etwas

    monkeypatch.setattr(correct, "_run_claude", anbieter_tot_mit_nachschub)
    correct.main(["run", "Demo"])                        # kein SystemExit: F war nie im Bereich
    assert (t / "F.json").exists() == fremd              # der Nachschub kam wirklich an (bzw. nicht)


def test_main_setzt_den_bereich_selbst_zurueck(project, monkeypatch):
    """`main` liest `_letzter_bereich` — und setzt ihn VOR `cmd_run` selbst auf None (#524).

    Ersetzt ein Test `cmd_run` durch eine Attrappe (so `test_main_no_verify_flag_and_env`),
    laeuft der Reset in `cmd_run` nie; `main` urteilte dann ueber den Bereich des VORIGEN
    Laufs. Hier liegt ein liegengebliebenes `["S1"]`, S1 existiert und ist nicht
    human_edited, die Attrappe meldet 0 korrigierte Dateien: ohne den Reset waere das
    „0 von 1 versucht" und SystemExit(1). Gefunden vom gegnerischen Pruefer als Waechter ohne
    Abdeckung (die Zeile entfernt, 118 Tests weiter gruen); Mutation: den Reset in `main`
    streichen — dieser Test wird rot.
    """
    monkeypatch.setattr(correct, "_letzter_bereich", ["S1"])          # Rest eines frueheren Laufs
    monkeypatch.setattr(correct, "cmd_run", lambda project, base=None, force=False, verify=True: 0)
    correct.main(["run", "Demo"])                                     # kein SystemExit
    assert correct._letzter_bereich is None


def test_main_setzt_den_fehlerzaehler_selbst_zurueck(project, monkeypatch, capsys):
    """Derselbe Waechter fuer `_letzte_fehler` — und er fehlte, obwohl die Zeile dastand.

    Der gegnerische Pruefer hat BEIDE Resets mutiert (den in `cmd_run` und den in `main`) und
    beide Male blieben 174 Tests gruen. Ein Reset ohne roten Test ist eine Behauptung.

    Hier liegt ein Rest von 3 aus einem frueheren Lauf, `cmd_run` ist eine Attrappe (der Reset
    dort laeuft also nie) und meldet 0 korrigierte Dateien bei einer versuchten. Ohne den Reset
    in `main` gewaenne der Fehlerzweig, und die Schlusszeile spraeche von Fehlern eines Laufs,
    der nicht stattgefunden hat.
    """
    _root, t = project

    def fake_run(project, base=None, force=False, verify=True):
        # Setzt Bereich und Kennungen wie ein echter Lauf — aber NICHT `_letzte_fehler`.
        # Genau das ist die Lage, fuer die der Reset in `main` da ist. (Die Werte VOR dem
        # Aufruf vorzulegen geht nicht: `main` setzt beide selbst auf None, bevor es hier
        # landet — der #524-Reset. Erster Anlauf dieses Tests ist genau daran gescheitert.)
        correct._letzter_bereich = ["S1"]
        correct._letzte_kennungen = {"S1": paths.kennung(str(t / "S1.json"))}
        return 0

    monkeypatch.setattr(correct, "_letzte_fehler", 3)                 # Rest eines frueheren Laufs
    monkeypatch.setattr(correct, "cmd_run", fake_run)
    with pytest.raises(SystemExit):
        correct.main(["run", "Demo"])
    out = capsys.readouterr().out
    assert correct._letzte_fehler == 0
    assert "3 Datei(en) mit Fehler" not in out, out
    assert "KI-Anbieter nicht erreichbar" in out, out                 # der richtige Rueckfall


def test_cmd_run_setzt_den_fehlerzaehler_zurueck(project, monkeypatch):
    """Die zweite Haelfte: ein Rest aus einem frueheren Lauf faerbt den naechsten nicht ein.

    `cmd_run` ist der Normalweg (die Attrappe oben ist der Testweg), und auch dieser Reset war
    unbewacht — entfernt blieben 174 Tests gruen.
    """
    def fake(prompt, workdir):
        if "_glossar.json" in prompt:
            return
        _dump(re.search(r"(\S+\.correction\.json)", prompt).group(1),
              {"base": "S1", "segments": [{"id": 0, "speaker": "Interviewer", "text": "ok"}]})
    monkeypatch.setattr(correct, "_run_claude", fake)
    monkeypatch.setattr(correct, "_letzte_fehler", 7)

    assert correct.cmd_run("Demo", verify=False) == 1
    assert correct._letzte_fehler == 0


def test_run_cli_ok_on_success(project, monkeypatch):
    _root, t = project
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    correct.main(["run", "Demo"])                        # 1/1 korrigiert -> kein SystemExit


# ---- P2.1: Per-Datei-Korrektur (base-Scope + --force) ----

def _add_S2(t):
    raw2 = {"language": "de", "segments": [
        {"id": 0, "start": 0.0, "end": 1.0, "text": " Zweite Datei.",
         "compression_ratio": 1.0, "no_speech_prob": 0.01, "avg_logprob": -0.3, "words": []}]}
    (t / "S2.json").write_text(json.dumps(raw2), encoding="utf-8")
    (t / "S2.raw.txt").write_text("Zweite Datei.\n", encoding="utf-8")


def test_run_single_base_scopes_to_file_and_bypasses_reuse(project, monkeypatch):
    _root, t = project
    _add_S2(t)
    # frische correction für S1: im BATCH würde sie wiederverwendet, der explizite Einzel-Lauf soll neu korrigieren
    (t / "S1.correction.json").write_text(json.dumps(
        {"base": "S1", "segments": [{"id": 0, "speaker": "X", "text": "Alt."}]}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo", base="S1") == 1
    assert (t / "S1.edit.json").exists()
    assert not (t / "S2.edit.json").exists()                  # S2 unangetastet
    assert any("S1.correction.json" in c for c in calls)      # neu korrigiert (Reuse-Guard bypassed)
    assert all("S2.correction.json" not in c for c in calls)  # S2 nie angefasst


def test_run_single_base_unknown_returns_zero(project, monkeypatch):
    _root, t = project
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo", base="gibtsnicht") == 0
    assert all(".correction.json" not in c for c in calls)    # keine Korrektur ausgelöst


@pytest.mark.parametrize("wann,erwartet_scope,erwartet_done", [
    # POSITIVKONTROLLE: liegt S2 schon da, WENN der Bereich fixiert wird, nimmt der Lauf es
    # mit. Ohne sie belegte der Nullbefund unten nichts — der Sensor muss die zweite Datei
    # sehen KOENNEN.
    ("vorher", ["S1", "S2"], 2),
    # Die eigentliche Zusicherung: dieselbe Roh-JSON, aber erst NACH der `[scope]`-Zeile.
    ("waehrend", ["S1"], 1),
])
def test_cmd_run_fixiert_seinen_bereich_beim_start(project, monkeypatch, capsys,
                                                   wann, erwartet_scope, erwartet_done):
    """`cmd_run` fixiert seine SCHREIBmenge EINMAL — eine Haelfte der Disjunktheit (#496).

    Beide Laeufe eines Projekts koennen gleichzeitig arbeiten: fuenf Tueren stossen eine
    Transkription mit `--autocorrect` an, ohne einen laufenden Korrekturlauf zu fragen. Dass
    sie sich trotzdem meist nicht dieselbe Aufnahme teilen, ist heute EMERGENT aus zwei
    unabhaengigen Entscheidungen — `cmd_run` fixiert seine Schreibmenge beim Start (`bases()`
    = `paths.transcript_bases`, also Basen MIT Roh-JSON), und `transcribe_project` nimmt
    umgekehrt keine Base MIT Roh-JSON (Zwilling: `test_transcribe.py`,
    `test_transcribe_project_nimmt_keine_base_mit_vorhandener_roh_json`).

    Festgehalten hat das nichts. Baut jemand `cmd_run` auf Rundenscan um — spiegelbildlich zu
    `transcribe_project`, das seit der gestaffelten Pipeline genau das tut —, faellt die
    Disjunktheit STILL, und #496 ist auf einen Schlag real: zwei Laeufe korrigieren dieselbe
    Aufnahme und schreiben ihre `edit.json` uebereinander.

    DIESER TEST NAGELT DIE ZWEI STELLEN FEST — NICHT DIE DISJUNKTHEIT ALS SYSTEMEIGENSCHAFT.
    Der Unterschied ist gemessen, nicht vorsichtshalber formuliert:

    * **Der Rueckweg ist ueber `delete_file` OFFEN** (#523). Es fragt
      `_keine_jobs(..., active_only=True)`, und dieser Zweig sieht in `jobs.betrifft` nur
      `active_bases`, nie `bases` — der BEREICH eines laufenden `correct run` sperrt das
      Loeschen also nicht (bewusst so, #80). Verschwindet die Roh-JSON einer fixierten Base
      und wird die Aufnahme gleichnamig neu hochgeladen, nimmt der Transkriptionslauf sie
      (keine Roh-JSON). Vor #523 korrigierte `correct.cmd_run` sie trotzdem mit, sobald
      sie wieder da war: seine Pruefungen fragten nur nach Existenz. Heute bindet
      `correct.cmd_run.unveraendert` die Aufnahme ueber `paths.kennung`. Der frueher hier
      stehende Satz „eine Base wandert nur in EINE Richtung" war damit falsch; der
      Issue-Kommentar zu #496 hat den Weg mit dem falschen Praedikat (`active_only=False`,
      also `retranscribe_file`) als geschlossen gemessen.
    * **Es ist die SCHREIBmenge, nicht „der Lauf".** `correct._glossary` scannt selbst noch
      einmal — davon haengt ab, welche `.raw.txt` es liest und fuer welche Basen es
      `[active]` bucht; folgenlos fuer das, was geschrieben wird, aber es ist ein zweiter
      Scan. `main` scannte nach dem Lauf ein drittes Mal fuer den Exitcode — seit #524 nicht
      mehr, es urteilt ueber `_letzter_bereich` (Test
      `test_run_cli_ok_wenn_fremddatei_waehrend_des_laufs_entsteht`); dieser Test hier faehrt
      `cmd_run`, nicht `main`.

    WO DIE MESSUNGEN LIEGEN — nachpruefbar, nicht als Zusicherung hier behauptet: die
    Zwei-Lauf-Messung (zwei echte Laeufe nebeneinander, Wegwerf-Projekt im Systemtemp,
    Schreibmengen aus den `[scope]`-Zeilen, mit Positivkontrolle „`A.json` mitten im Lauf
    entfernt") steht in Issue #496, Kommentar `issuecomment-5509089921`; die Korrektur dazu
    (`delete_file` ist bereichsblind, Kommentar `issuecomment-5511239990`) nennt die Grenze
    dieser Messung. Der Test hier prueft NICHT die Kollision — er prueft die eine Eigenschaft
    von `cmd_run`, auf der sie im Normalfall scheitert, und nur die.
    """
    _root, t = project
    if wann == "vorher":
        _add_S2(t)
    calls = []
    echt = _fake_claude(t, calls)

    def mit_nachschub(prompt, workdir):
        """`_run_claude`-Ersatz, der im Fall `waehrend` eine zweite Roh-JSON einschleust.

        Der Glossar-Aufruf ist die erste lange Arbeit NACH der `[scope]`-Zeile — genau das
        Fenster, in dem ein paralleler `transcribe_project` seine Roh-JSON schreibt. Der
        Einstieg haengt damit an einem EREIGNIS, nicht an einer Uhr; ein Timer traefe das
        Fenster nur zufaellig.
        """
        if wann == "waehrend" and "_glossar.json" in prompt:
            _add_S2(t)
        return echt(prompt, workdir)

    monkeypatch.setattr(correct, "_run_claude", mit_nachschub)
    assert correct.cmd_run("Demo") == erwartet_done
    aus = capsys.readouterr().out
    assert (t / "S2.json").exists()                    # der Nachschub kam in BEIDEN Faellen an
    assert [z for z in aus.splitlines() if z.startswith("[scope] ")] == \
        ["[scope] " + "\t".join(erwartet_scope)]
    assert (t / "S2.edit.json").exists() == (wann == "vorher")
    assert any("S2.correction.json" in c for c in calls) == (wann == "vorher")
    # Der Nenner ist die Bereichsgroesse VOM START. Er darf nicht mitwachsen — sonst haette
    # der Lauf nachgescannt, und die Zeile meldete einen Bereich, den `[scope]` nie nannte.
    assert f"run: fertig — {erwartet_done}/{len(erwartet_scope)} Datei(en) korrigiert" in aus


def test_run_single_base_force_recorrects_human_edited(project, monkeypatch):
    _root, t = project
    (t / "S1.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Von Hand."}]}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo", base="S1") == 0            # ohne force: human_edited geschützt
    assert "Von Hand." in (t / "S1.edit.json").read_text(encoding="utf-8")
    assert correct.cmd_run("Demo", base="S1", force=True) == 1  # mit force: neu korrigiert + überschrieben
    assert "Von Hand." not in (t / "S1.edit.json").read_text(encoding="utf-8")


def test_run_cli_base_arg_and_force(project, monkeypatch):
    _root, t = project
    _add_S2(t)
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    correct.main(["run", "Demo", "S1"])                       # nur S1 im Scope
    assert (t / "S1.edit.json").exists() and not (t / "S2.edit.json").exists()
    (t / "S2.edit.json").write_text(json.dumps(
        {"human_edited": True, "segments": [{"id": 0, "text": "Hand."}]}), encoding="utf-8")
    correct.main(["run", "Demo", "S2", "--force"])            # --force überschreibt human_edited
    assert "Hand." not in (t / "S2.edit.json").read_text(encoding="utf-8")


# ---- Stufe 3: Diarisierung (pyannote gefälscht über webtool.diarize.diarize_file) ----

def _fake_turns(prompt=None):
    # zwei Sprecher, passend zum project-Fixture (S1.json hat 1 Segment 0.0–1.0)
    return [{"start": 0.0, "end": 1.0, "cluster": "SPEAKER_00"}]


def test_cmd_diarize_writes_sidecar(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    monkeypatch.setattr(diar, "diarize_file", lambda audio, min_speakers=2, num_speakers=None, diagnose=None: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert side["segments"] == [{"id": 0, "speaker": "Sprecher 1"}]
    assert side["turns"] and side["audio"] == "S1.mp3"


@pytest.mark.parametrize("wert, erwartet", [
    (None, ""), (5, ""), (["nemotron3"], ""), ("nemotron3", "nemotron3")])
def test_sidecar_modell_ohne_zeichenkette_passt_zu_keinem_modell(tmp_path, wert, erwartet):
    # Ein Nicht-String im Feld ist "unbekannt": das Sidecar darf dann zu KEINEM Modell
    # passen, sonst ueberspraenge der Skip eine Neu-Diarisierung.
    pfad = tmp_path / "x.diar.json"
    pfad.write_text(json.dumps({"diarization_model": wert}), encoding="utf-8")
    assert correct._sidecar_diarization_model(str(pfad)) == erwartet
    # Fehlt das Feld ganz, ist es ein Sidecar von vor Nemotron -> pyannote.
    pfad.write_text("{}", encoding="utf-8")
    assert correct._sidecar_diarization_model(str(pfad)) == "pyannote"


def test_diarization_model_switch_rebuilds_sidecar(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    from webtool import diarize, nemotron_diarize, nemotron_setup
    selected = {"diarization_model": "pyannote"}
    monkeypatch.setattr(correct.settings, "load", lambda: selected)
    monkeypatch.setattr(nemotron_setup, "zustand", lambda: {"bereit": True, "geeignet": True})
    monkeypatch.setattr(diarize, "diarize_file", lambda *a, **kw: _fake_turns())
    nemotron_calls = []
    monkeypatch.setattr(nemotron_diarize, "diarize_file", lambda audio: nemotron_calls.append(audio) or _fake_turns())

    assert correct.cmd_diarize("Demo") == 1
    assert correct.cmd_diarize("Demo") == 0
    selected["diarization_model"] = "nemotron3"
    assert correct.cmd_diarize("Demo") == 1
    assert len(nemotron_calls) == 1
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert side["diarization_model"] == "nemotron3"
    assert side["segments"] == [{"id": 0, "speaker": "Sprecher 1"}]


# Entscheidung Marcus 2026-09-24: Nemotron gewaehlt, aber nicht nutzbar -> pyannote rechnet.
# Vorher loeschte der Wechsel das gueltige pyannote-Sidecar, und die Aufnahme lief ohne jede
# Sprechertrennung (belegt vom Pruefer "was erlaubt der Fix neu", B5).
@pytest.mark.parametrize("status", [
    {"bereit": False, "geeignet": True},
    {"bereit": True, "geeignet": False},
])
def test_nicht_bereites_nemotron_behaelt_das_pyannote_sidecar(project, monkeypatch, capsys, status):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    from webtool import diarize, nemotron_diarize, nemotron_setup
    selected = {"diarization_model": "pyannote"}
    monkeypatch.setattr(correct.settings, "load", lambda: selected)
    monkeypatch.setattr(diarize, "diarize_file", lambda *a, **kw: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    vorher = (t / "S1.diar.json").read_bytes()

    selected["diarization_model"] = "nemotron3"
    monkeypatch.setattr(nemotron_setup, "zustand", lambda: status)
    aufgerufen = []
    monkeypatch.setattr(nemotron_diarize, "diarize_file", lambda audio: aufgerufen.append(audio))
    capsys.readouterr()
    assert correct.cmd_diarize("Demo") == 0          # vorhandenes pyannote-Sidecar gilt weiter
    assert aufgerufen == []
    assert (t / "S1.diar.json").read_bytes() == vorher
    assert "Nemotron 3 ist noch nicht bereit" in capsys.readouterr().out


def test_nemotron_sidecar_bleibt_waehrend_nemotron_kurz_nicht_bereit_ist(project, monkeypatch):
    # CodeRabbit-Bot an PR #645: waehrend einer Knopf-Installation ist `bereit` False. Ein
    # Projektlauf rechnete dann jede Datei mit pyannote und danach wieder mit Nemotron.
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    from webtool import diarize, nemotron_diarize, nemotron_setup
    monkeypatch.setattr(correct.settings, "load", lambda: {"diarization_model": "nemotron3"})
    bereit = {"bereit": True, "geeignet": True}
    monkeypatch.setattr(nemotron_setup, "zustand", lambda: bereit)
    monkeypatch.setattr(nemotron_diarize, "diarize_file", lambda _audio: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    vorher = (t / "S1.diar.json").read_bytes()

    bereit["bereit"] = False
    pyannote_calls = []
    monkeypatch.setattr(diarize, "diarize_file",
                        lambda *a, **kw: pyannote_calls.append(1) or _fake_turns())
    assert correct.cmd_diarize("Demo") == 0
    assert pyannote_calls == []
    assert (t / "S1.diar.json").read_bytes() == vorher


def test_scheiterndes_nemotron_faellt_auf_pyannote_zurueck(project, monkeypatch, capsys):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    from webtool import diarize, nemotron_diarize, nemotron_setup
    monkeypatch.setattr(correct.settings, "load", lambda: {"diarization_model": "nemotron3"})
    monkeypatch.setattr(nemotron_setup, "zustand", lambda: {"bereit": True, "geeignet": True})
    pyannote_calls = []
    monkeypatch.setattr(diarize, "diarize_file",
                        lambda *a, **kw: pyannote_calls.append(kw) or _fake_turns())
    monkeypatch.setattr(nemotron_diarize, "diarize_file",
                        lambda _audio: (_ for _ in ()).throw(RuntimeError("Download scheitert")))
    assert correct.cmd_diarize("Demo") == 1
    assert len(pyannote_calls) == 1
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert side["diarization_model"] == "pyannote"   # was WIRKLICH gerechnet hat
    assert side["min_speakers"] == correct.DIARIZE_MIN_SPEAKERS
    assert "Nemotron 3 fehlgeschlagen (RuntimeError)" in capsys.readouterr().out
    assert side["gewaehlt"] == "nemotron3" and side["rueckfall_am"]


def test_laufzeit_rueckfall_gilt_den_tag_ueber_und_wird_danach_neu_versucht(project, monkeypatch):
    # Kalt-Leser (belegt): ohne Bremse versuchte JEDER projektweite Lauf fuer jede Datei
    # Nemotron erneut und rechnete danach pyannote neu. Ohne Wiederversuch (CodeRabbit-
    # Vorschlag) heilte der Zustand nie. Beide Richtungen muessen halten.
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    from webtool import diarize, nemotron_diarize, nemotron_setup
    monkeypatch.setattr(correct.settings, "load", lambda: {"diarization_model": "nemotron3"})
    monkeypatch.setattr(nemotron_setup, "zustand", lambda: {"bereit": True, "geeignet": True})
    pyannote_calls, nemo_calls = [], []
    monkeypatch.setattr(diarize, "diarize_file",
                        lambda *a, **kw: pyannote_calls.append(1) or _fake_turns())

    def scheitert(_audio):
        nemo_calls.append(1)
        raise RuntimeError("Download scheitert")

    monkeypatch.setattr(nemotron_diarize, "diarize_file", scheitert)
    # Beide Tage fest, nicht die echte Uhr: sonst wackelte der Test ueber Mitternacht, und
    # der "naechste Tag" ist wirklich der Folgetag des gespeicherten Datums (CodeRabbit-CLI).
    monkeypatch.setattr(correct, "_heute", lambda: "2026-09-24")
    assert correct.cmd_diarize("Demo") == 1
    assert json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))["rueckfall_am"] == "2026-09-24"
    assert correct.cmd_diarize("Demo") == 0          # derselbe Tag: Rueckfall gilt weiter
    assert (len(nemo_calls), len(pyannote_calls)) == (1, 1)

    monkeypatch.setattr(correct, "_heute", lambda: "2026-09-25")  # Folgetag
    assert correct.cmd_diarize("Demo") == 1
    assert (len(nemo_calls), len(pyannote_calls)) == (2, 2)


def test_diagnose_landet_im_sidecar(project, monkeypatch):
    """#275: was `diarize_file` in das mitgegebene dict schreibt, steht danach in der
    `.diar.json`. Ohne diesen Weg waere die Diagnose gemessen und weggeworfen."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar

    def fake(audio, min_speakers=2, num_speakers=None, diagnose=None):
        if diagnose is not None:
            diagnose.update(pi=[0.62, 0.38, 4e-07], slots=287, durchgelassen=195)
        return _fake_turns()

    monkeypatch.setattr(diar, "diarize_file", fake)
    assert correct.cmd_diarize("Demo") == 1
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert side["diagnose"] == {"pi": [0.62, 0.38, 4e-07], "slots": 287, "durchgelassen": 195}


def test_diagnose_gehoert_der_datei_nicht_dem_lauf(project, monkeypatch):
    """Zwei Dateien in EINEM Lauf duerfen sich die Diagnose nicht teilen (CodeRabbit-Bot).

    `diagnose = {}` entsteht INNERHALB der Schleife von `cmd_diarize`. Wer es heraushebt —
    eine Zeile hoeher, sieht harmlos aus —, vererbt die Zahlen der ersten Datei an alle
    folgenden: S2 bekaeme ein `pi`, das zu S1 gehoert, und niemand saehe es an der Datei an.
    Dieselbe Klasse wie der `_Sprachschwelle`-Proxy in `transcribe.py`, nur eine Ebene hoeher.

    Die Attrappe fuellt deshalb NUR fuer S1: danach muss S1 die Zahlen tragen und S2 den
    Schluessel gar nicht haben."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    _add_S2(t)
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")   # sonst ueberspringt cmd_diarize S2
    import webtool.diarize as diar

    def nur_fuer_S1(audio, min_speakers=2, num_speakers=None, diagnose=None):
        if diagnose is not None and "S1" in os.path.basename(audio):
            diagnose.update(pi=[0.9, 0.1], slots=42, durchgelassen=40)
        return _fake_turns()

    monkeypatch.setattr(diar, "diarize_file", nur_fuer_S1)
    assert correct.cmd_diarize("Demo") == 2

    s1 = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    s2 = json.loads((t / "S2.diar.json").read_text(encoding="utf-8"))
    assert s1["diagnose"] == {"pi": [0.9, 0.1], "slots": 42, "durchgelassen": 40}
    assert "diagnose" not in s2          # NICHT geerbt


def test_ohne_diagnose_steht_der_schluessel_NICHT_im_sidecar(project, monkeypatch):
    """Die Gegenrichtung, und sie ist die wichtigere: greift der Monkeypatch nicht (fremdes
    Paket geaendert), darf KEIN leerer `diagnose`-Schluessel entstehen. Der behauptete
    „gemessen, nichts gefunden" — dieselbe Unterscheidung wie `"text": ""` gegen einen
    fehlenden Schluessel in `apply_correction`. Bestehende Sidecars bleiben damit gueltig."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert "diagnose" not in side


def test_cmd_diarize_disabled_by_env(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "0")
    import webtool.diarize as diar
    called = {"n": 0}
    monkeypatch.setattr(diar, "diarize_file", lambda *a, **k: called.__setitem__("n", called["n"] + 1) or [])
    assert correct.cmd_diarize("Demo") == 0
    assert called["n"] == 0 and not (t / "S1.diar.json").exists()


def test_cmd_diarize_best_effort_on_error(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    def boom(*a, **k):
        raise RuntimeError("pyannote kaputt")
    monkeypatch.setattr(diar, "diarize_file", boom)
    assert correct.cmd_diarize("Demo") == 0            # Fehler geschluckt, kein Crash
    assert not (t / "S1.diar.json").exists()


def test_cmd_diarize_idempotent_skip(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    # frisches Sidecar (neuer als S1.json) -> diarize_file darf nicht laufen
    (t / "S1.diar.json").write_text(json.dumps({"segments": [{"id": 0, "speaker": "Sprecher 1"}]}), encoding="utf-8")
    j_mtime = (t / "S1.json").stat().st_mtime
    os.utime(t / "S1.diar.json", (j_mtime + 10, j_mtime + 10))
    import webtool.diarize as diar
    called = {"n": 0}
    monkeypatch.setattr(diar, "diarize_file", lambda *a, **k: called.__setitem__("n", called["n"] + 1) or [])
    assert correct.cmd_diarize("Demo") == 0
    assert called["n"] == 0


def test_run_single_base_diarizes_only_that_file(project, monkeypatch):
    _root, t = project
    _add_S2(t)
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")   # Audio nötig, sonst überspringt cmd_diarize S2 eh
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    calls = {"n": 0}
    def fake_diarize(audio, min_speakers=2, num_speakers=None, diagnose=None):
        calls["n"] += 1
        return [{"start": 0.0, "end": 1.0, "cluster": "SPEAKER_00"}]
    monkeypatch.setattr(diar, "diarize_file", fake_diarize)
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    assert correct.cmd_run("Demo", base="S1") == 1
    assert calls["n"] == 1                              # nur S1 diarisiert, nicht das ganze Projekt
    assert (t / "S1.diar.json").exists()
    assert not (t / "S2.diar.json").exists()


def test_run_diarizes_before_prep_and_injects(project, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None: [{"start": 0.0, "end": 1.0, "cluster": "SPEAKER_00"}])
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    assert (t / "S1.diar.json").exists()                        # diarisiert
    assert (t / "S1.tagged.txt").read_text(encoding="utf-8").startswith("[0] (Sprecher 1) ")  # Präfix im Prep
    assert any("(Sprecher N)" in c and ".tagged.txt" in c for c in calls)  # Korrektur-Prompt erklärt das Präfix


# ---- Chunking + Parallelität ----

def _write_raw(t, base: str, n: int):
    """Roh-Transkript mit n Segmenten — genug, um CHUNK_SEGMENTS zu ueberschreiten."""
    raw = {"language": "de", "segments": [
        {"id": i, "start": float(i), "end": i + 1.0, "text": f" Satz {i}.",
         "compression_ratio": 1.0, "no_speech_prob": 0.01, "avg_logprob": -0.3,
         "words": [{"word": f" Satz{i}", "start": float(i), "end": i + 0.5, "probability": 0.3}]}
        for i in range(n)]}
    (t / f"{base}.json").write_text(json.dumps(raw), encoding="utf-8")
    (t / f"{base}.raw.txt").write_text("Text.\n", encoding="utf-8")


def _chunk_claude(t, calls, lock=None):
    """Fake-claude, der die Block-Anweisung BEACHTET (nur IDs a..b ausgeben) — sonst
    lieferte jeder Block die ganze Datei und der Merge waere blind gegen ID-Fehler."""
    # workdir hat einen Default, weil zwei Tests diesen Schreiber DIREKT aufrufen (statt ihn
    # auf _run_claude zu patchen) — dort ist der Arbeitsordner belanglos.
    def fake(prompt, workdir=None):
        if lock:
            with lock:
                calls.append(prompt)
        else:
            calls.append(prompt)
        m = re.search(r"(\S+_glossar\.json)", prompt)
        if m:
            _dump(m.group(1), {"context_summary": "x", "proper_nouns": [], "likely_corrections": []})
            return
        cpath = re.search(r"(\S+\.correction\.json)", prompt).group(1)
        if "TREUE-CHECK" in prompt:
            return                                   # Treue-Pass laesst die Datei unveraendert
        base = re.sub(r"(\.part\d+)?\.correction\.json$", "", os.path.basename(cpath))
        raw = json.loads((t / (base + ".json")).read_text(encoding="utf-8"))
        ids = [s["id"] for s in raw["segments"]]
        r = re.search(r"IDs (\d+) bis (\d+)", prompt)
        if r:
            a, b = int(r.group(1)), int(r.group(2))
            ids = [i for i in ids if a <= i <= b]
        _dump(cpath, {"base": base, "context": "", "speakers": ["Interviewer"],
                      "segments": [{"id": i, "speaker": "Interviewer", "text": f"Satz {i}."} for i in ids],
                      "annotations": [], "summary": ""})
    return fake


def test_merge_haengt_zusammenfassungen_aller_bloecke_aneinander():
    """"Erster nicht-leerer" hiesse bei einer 390-Segment-Datei, dass die Zusammenfassung des
    ganzen Gespraechs in Wahrheit nur das erste Drittel beschreibt — ohne dass man es sieht.
    Leere Bloecke duerfen dabei keine doppelten Leerzeichen hinterlassen."""
    docs = [{"summary": "Teil eins.", "verification": "nichts geaendert."},
            {"summary": "", "verification": ""},
            {"summary": "Teil drei.", "verification": "Segment 5 zurueckgeholt."}]
    m = correct._merge_parts(docs, "S1")
    assert m["summary"] == "Teil eins. Teil drei."
    assert m["verification"] == "nichts geaendert. Segment 5 zurueckgeholt."


def test_merge_parts_filtert_halluzinations_metakommentare_in_summary():
    docs = [
        {"summary": "Die Reportage begleitet den Rhyathlon 2026 am Baggersee Kriessern."},
        {"summary": "In diesem Block liefert die Tonspur allerdings keinen verwertbaren Inhalt mehr: Die Transkription besteht durchgehend aus einer Halluzinations-Schleife des Satzes «Das war's mit dem Tandem.»"},
        {"summary": "Dieser Abschnitt des Transkripts selbst enthält keinen Gesprächsinhalt mehr, sondern nur die Fortsetzung einer ASR-Halluzinationsschleife."},
    ]
    m = correct._merge_parts(docs, "S1")
    assert m["summary"] == "Die Reportage begleitet den Rhyathlon 2026 am Baggersee Kriessern."
    assert "Halluzinations" not in m["summary"]
    assert "keinen verwertbaren Inhalt" not in m["summary"]


def test_merge_parts_dedupliziert_identische_inhalte():
    docs = [
        {"summary": "Thema A.", "verification": "keine Änderung"},
        {"summary": "Thema A.", "verification": "keine Änderung"},
        {"summary": "Thema B.", "verification": "Seg 2 korrigiert."},
    ]
    m = correct._merge_parts(docs, "S1")
    assert m["summary"] == "Thema A. Thema B."
    assert m["verification"] == "keine Änderung Seg 2 korrigiert."


def test_bereinige_summary_filtert_einzelne_meta_saetze():
    roh = "Das Gespräch dreht sich um das Pokalturnier. In diesem Block liefert die Tonspur allerdings keinen verwertbaren Inhalt mehr. Die Teilnehmenden freuen sich."
    sauber = correct.bereinige_summary(roh)
    assert sauber == "Das Gespräch dreht sich um das Pokalturnier. Die Teilnehmenden freuen sich."


def test_bereinige_summary_schont_legitime_inhalte():
    roh = "Die Redakteurin erklärt, dass der Entwurf keinen Gesprächsinhalt mehr enthält."
    sauber = correct.bereinige_summary(roh)
    assert sauber == "Die Redakteurin erklärt, dass der Entwurf keinen Gesprächsinhalt mehr enthält."

    roh2 = "Der Befragte erklärt, dass der Behälter keinen Inhalt mehr hatte."
    assert correct.bereinige_summary(roh2) == "Der Befragte erklärt, dass der Behälter keinen Inhalt mehr hatte."


def test_correct_prompt_warnt_vor_halluzinations_kommentaren_in_summary():
    prompt = correct._correct_prompt("base", "tagged.txt", "c.json", "{}", "Kontext")
    assert "AUSSCHLIESSLICH den echten Gesprächsinhalt" in prompt
    assert "keine Halluzinationsschleifen" in prompt
    assert "kein Bericht über Korrekturen oder ASR-Fehler" in prompt


def test_light_und_summary_prompts_enthalten_hinweis_fuer_echten_inhalt():
    light = correct._light_prompt("base", "tagged.txt", "c.json", "Kontext")
    summ = correct._summary_prompt("base", "tagged.txt", "c.json", "Kontext")
    assert "nur echter Gesprächsinhalt, keine Berichte über ASR-Fehler oder leere Abschnitte" in light
    assert "nur echter Gesprächsinhalt, keine Berichte über ASR-Fehler oder leere Abschnitte" in summ




def test_chunked_file_merges_all_blocks(project, monkeypatch):
    _root, t = project
    _write_raw(t, "S1", 6)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)          # -> 3 Bloecke
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _chunk_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    corr = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in corr["segments"]] == [0, 1, 2, 3, 4, 5]   # vollstaendig und sortiert
    assert not list(t.glob("*.part*.correction.json"))                 # Teil-Dateien nach Merge weg


def test_first_block_is_the_anchor_for_speaker_names(project, monkeypatch):
    """Block 1 laeuft ohne Hinweis, alle spaeteren MIT — sonst taufen die parallelen
    Bloecke denselben Menschen unterschiedlich und _merge_parts zaehlt vier Personen."""
    _root, t = project
    _write_raw(t, "S1", 6)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _chunk_claude(t, calls))
    assert correct.cmd_run("Demo", verify=False) == 1
    korr = [c for c in calls if "_glossar.json" not in c]
    erster = next(c for c in korr if "IDs 0 bis 1" in c)
    spaeter = [c for c in korr if "IDs 0 bis 1" not in c]
    assert "Bereits vergebene Sprecher-Namen" not in erster
    assert len(spaeter) == 2
    assert all("Bereits vergebene Sprecher-Namen" in c and "Interviewer" in c for c in spaeter)


def test_parallel_calls_stay_under_the_global_cap(project, monkeypatch):
    """Der Deckel sitzt in _run_claude, nicht in den Executors: zwei Dateien à drei Bloecke
    duerfen NICHT 2x3 gleichzeitige claude-Prozesse ergeben."""
    import threading, time
    _root, t = project
    _write_raw(t, "S1", 6)
    _write_raw(t, "S2", 6)
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    monkeypatch.setattr(correct, "_claude_slots", threading.Semaphore(2))
    monkeypatch.setattr(correct, "_claude_exe", lambda: "C:/fake/claude.exe")

    lock, state = threading.Lock(), {"jetzt": 0, "max": 0}
    schreibe = _chunk_claude(t, [], lock)

    def fake_run(cmd, **kw):
        with lock:
            state["jetzt"] += 1
            state["max"] = max(state["max"], state["jetzt"])
        time.sleep(0.05)                     # Ueberlappung erzwingen, sonst misst der Test nichts
        schreibe(kw["input"])                # echtes claude schreibt die Datei via Write-Tool
        with lock:
            state["jetzt"] -= 1
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(correct.subprocess, "run", fake_run)
    assert correct.cmd_run("Demo", verify=False) == 2          # beide Dateien fertig
    assert state["max"] <= 2                                   # Deckel hat gehalten
    assert state["max"] > 1                                    # ... und es lief wirklich parallel


def test_der_treue_pass_laeuft_ueber_dateien_hinweg_PARALLEL(project, monkeypatch):
    """Marcus' Frage: laufen zehn Dateien auch im Treue-Pass nebeneinander, nicht nur in der
    Korrektur? Ja — `_correct_one` macht Korrektur UND Verify innerhalb des Datei-Threads,
    der Deckel gilt fuer beide Aufrufarten gleich.

    Der Wächter daneben (`test_parallel_calls_stay_under_the_global_cap`) faehrt mit
    `verify=False` und sagt darueber NICHTS. Ohne diesen Test waere die Zusicherung „der
    Treue-Pass wird mitparallelisiert" eine Behauptung — und auf ihr steht die gemessene
    Beschleunigung in `docs/superpowers/plans/2026-08-23-parallelisierung.md` (5.4), deren
    Ketten je Datei Korrektur UND Verify enthalten.

    Gemessen wird, dass zwei VERIFY-Aufrufe gleichzeitig unterwegs sind. Innerhalb EINER
    Datei geht das nicht (Verify braucht das Ergebnis der Korrektur); ueber zwei Dateien
    hinweg schon."""
    import threading, time
    _root, t = project
    _write_raw(t, "S1", 2)
    _write_raw(t, "S2", 2)
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")
    monkeypatch.setattr(correct, "_claude_slots", threading.Semaphore(4))
    monkeypatch.setattr(correct, "_claude_exe", lambda: "C:/fake/claude.exe")

    lock, state = threading.Lock(), {"verify_jetzt": 0, "verify_max": 0}
    verify_dateien = []
    schreibe = _chunk_claude(t, [], lock)

    def fake_run(cmd, **kw):
        # `TREUE-CHECK` ist der etablierte Marker — `_chunk_claude` erkennt den Verify-Pass
        # daran (Zeile 650). Ein selbst ausgedachtes "Treue" traf NICHT (Grossschreibung),
        # und ohne die Positivkontrolle unten waere das als "laeuft nicht parallel"
        # durchgegangen statt als Fehler im Test.
        ist_verify = "TREUE-CHECK" in kw["input"]
        if ist_verify:
            with lock:
                state["verify_jetzt"] += 1
                state["verify_max"] = max(state["verify_max"], state["verify_jetzt"])
                # WELCHE Datei — nicht nur wie viele. Ohne das sagt der Test nur „zwei
                # Verify gleichzeitig"; dass es VERSCHIEDENE Dateien sind (der Name
                # behauptet es), folgt sonst bloss daraus, dass hier zufaellig jede Datei
                # einen Block hat. Mit mehr Segmenten waeren zwei Bloecke DERSELBEN Datei
                # dieselbe Beobachtung (CodeRabbit-CLI).
                m = re.search(r"(\S+)\.correction\.json", kw["input"])
                if m:
                    verify_dateien.append(os.path.basename(m.group(1)))
        time.sleep(0.05)                     # Ueberlappung erzwingen, sonst misst der Test nichts
        schreibe(kw["input"])
        if ist_verify:
            with lock:
                state["verify_jetzt"] -= 1
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(correct.subprocess, "run", fake_run)
    assert correct.cmd_run("Demo", verify=True) == 2
    # Positivkontrolle: es gab ueberhaupt Verify-Aufrufe (sonst waere die Zeile darunter leer).
    assert state["verify_max"] >= 1, "kein Treue-Pass gelaufen — der Test misst nichts"
    assert state["verify_max"] > 1, "der Treue-Pass lief NICHT parallel ueber die Dateien"
    assert set(verify_dateien) == {"S1", "S2"},         f"beide Dateien muessen durch den Treue-Pass — gesehen: {sorted(set(verify_dateien))}"


def test_verify_pass_bekommt_die_schon_vergebenen_sprechernamen(project, monkeypatch):
    """Der Treue-Pass schreibt die Datei NEU und prueft dabei die Sprecherzuordnung. Ohne
    `known` taufte er Block 2..n um und machte den Anker aus Block 1 wieder zunichte."""
    _root, t = project
    _write_raw(t, "S1", 4)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _chunk_claude(t, calls))
    assert correct.cmd_run("Demo") == 1
    verifies = [c for c in calls if "TREUE-CHECK" in c]
    assert len(verifies) == 2
    spaeter = [c for c in verifies if "IDs 0 bis 1" not in c]
    assert spaeter and all("Bereits vergebene Sprecher-Namen" in c for c in spaeter)


def test_gescheiterter_block1_stoppt_die_datei(project, monkeypatch):
    """Sonst schreiben die Bloecke 2..n gueltige Teil-Dateien mit selbst erfundenen Namen,
    die der naechste Lauf als 'schon vorhanden' wiederverwendet — dauerhaft inkonsistent."""
    _root, t = project
    _write_raw(t, "S1", 6)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    schreibe = _chunk_claude(t, [])

    def nur_block1_faellt_aus(prompt, workdir=None):
        if "IDs 0 bis 1" in prompt and "TREUE-CHECK" not in prompt:
            return                                   # claude schreibt nichts -> Block 1 ungueltig
        schreibe(prompt)

    monkeypatch.setattr(correct, "_run_claude", nur_block1_faellt_aus)
    assert correct.cmd_run("Demo", verify=False) == 0
    assert not (t / "S1.correction.json").exists()
    assert not (t / "S1.part2.correction.json").exists()   # Block 2 lief gar nicht erst
    assert not (t / "S1.part3.correction.json").exists()


def test_kaputtes_TRANSKRIBOR_PARALLEL_faellt_auf_den_default(monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PARALLEL", "drei")
    import importlib
    neu = importlib.reload(correct)
    try:
        assert neu.CLAUDE_PARALLEL == 3
    finally:
        monkeypatch.delenv("TRANSKRIBOR_PARALLEL")
        importlib.reload(correct)


def test_force_ignoriert_liegengebliebene_teil_dateien(project, monkeypatch):
    """--force galt nur der zusammengefuehrten correction.json; liegengebliebene
    .partN.correction.json wurden weiter wiederverwendet. Ein Lauf nach einer
    Prompt-Aenderung uebernahm damit still Bloecke nach der ALTEN Regel."""
    _root, t = project
    _write_raw(t, "S1", 6)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)          # -> 3 Bloecke
    # Block 2 liegt als Teil-Datei vor und ist neuer als die Roh-JSON
    alt = {"base": "S1", "context": "", "speakers": [], "annotations": [], "summary": "",
           "segments": [{"id": 2, "speaker": "Alt", "text": "ALTER PROMPT"},
                        {"id": 3, "speaker": "Alt", "text": "ALTER PROMPT"}]}
    (t / "S1.part2.correction.json").write_text(json.dumps(alt), encoding="utf-8")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _chunk_claude(t, calls))

    assert correct.cmd_run("Demo", force=True, verify=False) == 1

    corr = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
    texte = {s["id"]: s["text"] for s in corr["segments"]}
    assert "ALTER PROMPT" not in texte.values(), "Teil-Datei trotz --force wiederverwendet"
    assert texte[2] == "Satz 2." and texte[3] == "Satz 3."


def test_waechter_A_raeumt_die_alte_correction_wenn_der_anbieter_nichts_schreibt(project, monkeypatch):
    """Der `os.remove(cpath)` in `correct_ai_single` — EINZELN nachgewiesen.

    Er deckte sich in der Suite mit dem `os.remove(target)` in `_correct_one`: einzeln
    mutiert blieb jeder von beiden gruen, nur beide zusammen wurden rot. Zwei Waechter,
    die einander in den Tests decken, sind in der Sache ungedeckt.

    Getrennt werden sie ueber die Tiefe `leicht` — dort laeuft `_correct_one` gar nicht,
    also kann nur Waechter A wirken. Ohne ihn gilt die ALTE Antwort als frisches
    Ergebnis, wird angewendet UND mit dem NEUEN Kontext-Stempel versehen; der falsche
    Stand gilt ab da dauerhaft als passend.
    """
    from webtool import projekt
    _root, t = project
    alt = {"base": "S1", "context": "", "speakers": [], "annotations": [], "summary": "",
           "segments": [{"id": 0, "speaker": "Alt", "text": "ALTE ANTWORT"}]}
    cpath = t / "S1.correction.json"
    cpath.write_text(json.dumps(alt), encoding="utf-8")
    # AELTER als die Roh-JSON: der Cache-Vergleich lehnt sie ab, der Lauf korrigiert frisch.
    veraltet = (t / "S1.json").stat().st_mtime - 10
    os.utime(cpath, (veraltet, veraltet))
    monkeypatch.setattr(projekt, "tiefe_effektiv", lambda *a: "leicht")
    monkeypatch.setattr(correct, "_ask_llm", lambda *a, **kw: None)   # Anbieter schreibt nichts
    assert correct.prep_single("Demo", "S1")

    assert correct.correct_ai_single("Demo", "S1", gjson="", verify=False) is False
    assert not cpath.exists(), "alte correction.json ueberlebt den Fehlschlag"
    assert not (t / "S1.edit.json").exists(), "alte Antwort wurde angewendet"


def test_waechter_B_raeumt_die_alte_teil_datei_vor_dem_anbieter_aufruf(project, monkeypatch):
    """Der `os.remove(target)` in `_correct_one` — EINZELN nachgewiesen.

    Gegenstueck zum Test darueber. Getrennt wird ueber den BLOCK-Pfad: dort ist `target`
    eine `partN.correction.json`, und die fasst Waechter A nicht an (er raeumt nur
    `cpath`). Bleibt eine alte Teil-Datei liegen und schreibt der Anbieter fuer diesen
    Block nichts, gilt ohne Waechter B der alte Block als frisches Ergebnis und wird mit
    den neuen Bloecken VERMISCHT — gemessen als Text aus zwei Kontextstaenden in einer
    Datei, gemeldet als Erfolg.
    """
    _root, t = project
    _write_raw(t, "S1", 4)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)          # -> 2 Bloecke
    alt = {"base": "S1", "context": "", "speakers": [], "annotations": [], "summary": "",
           "segments": [{"id": 2, "speaker": "Alt", "text": "ALTE ANTWORT"},
                        {"id": 3, "speaker": "Alt", "text": "ALTE ANTWORT"}]}
    ppath = t / "S1.part2.correction.json"
    ppath.write_text(json.dumps(alt), encoding="utf-8")
    # AELTER als die Roh-JSON: der Cache-Vergleich lehnt sie ab, `_correct_one` laeuft.
    veraltet = (t / "S1.json").stat().st_mtime - 10
    os.utime(ppath, (veraltet, veraltet))

    calls = []
    echter = _chunk_claude(t, calls)
    def nur_block_eins(prompt, workdir=None):
        # Block 2 bekommt keine Antwort — der Normalfall eines Anbieter-Ausfalls.
        if "part2.correction.json" in prompt and "TREUE-CHECK" not in prompt:
            calls.append(prompt)
            return
        echter(prompt, workdir)
    monkeypatch.setattr(correct, "_run_claude", nur_block_eins)

    assert correct.cmd_run("Demo", verify=False) == 0, "Lauf meldet Erfolg trotz fehlendem Block"
    assert not ppath.exists(), "alte Teil-Datei ueberlebt den Fehlschlag"
    assert not (t / "S1.correction.json").exists(), "halbe Datei zusammengefuehrt"


def test_ohne_force_bleibt_die_teil_datei_der_resume_anker(project, monkeypatch):
    """Die Kehrseite muss erhalten bleiben: ein abgebrochener Lauf ist resumbar, ein
    erneuter Lauf OHNE --force holt nur die fehlenden Bloecke nach."""
    _root, t = project
    _write_raw(t, "S1", 6)
    monkeypatch.setattr(correct, "CHUNK_SEGMENTS", 2)
    fertig = {"base": "S1", "context": "", "speakers": [], "annotations": [], "summary": "",
              "segments": [{"id": 2, "speaker": "X", "text": "SCHON FERTIG"},
                           {"id": 3, "speaker": "X", "text": "SCHON FERTIG"}]}
    (t / "S1.part2.correction.json").write_text(json.dumps(fertig), encoding="utf-8")
    correct._stamp_correction_context(str(t / "S1.part2.correction.json"), "", evidence="")
    calls = []
    monkeypatch.setattr(correct, "_run_claude", _chunk_claude(t, calls))

    assert correct.cmd_run("Demo", verify=False) == 1

    corr = json.loads((t / "S1.correction.json").read_text(encoding="utf-8"))
    texte = {s["id"]: s["text"] for s in corr["segments"]}
    assert texte[2] == "SCHON FERTIG" and texte[3] == "SCHON FERTIG"


def test_run_meldet_seinen_wirkungsbereich(project, monkeypatch, capsys):
    """Die Zeile ist ein Vertrag mit jobs.py: sie sagt, welche Aufnahmen dieser Lauf anfasst,
    und nur die bleiben fuers Loeschen/Umbenennen gesperrt (Issue #80). Geprueft wird gegen
    jobs.SCOPE_PREFIX, weil das Praefix hier als Literal steht — correct.py darf die
    Job-Registry nicht importieren, also muss ein Test die beiden Seiten zusammenhalten."""
    from webtool import jobs
    _root, t = project
    monkeypatch.setattr(correct, "_run_claude", _fake_claude(t, []))
    correct.cmd_run("Demo", verify=False)
    zeilen = [z for z in capsys.readouterr().out.splitlines() if z.startswith(jobs.SCOPE_PREFIX)]
    assert len(zeilen) == 1, "genau eine Meldung, und zwar vor der Arbeit"
    assert set(zeilen[0][len(jobs.SCOPE_PREFIX):].split("\t")) == {"S1"}


# ---- Sprachbewusste Prompts (ziel + dialekt) ----
# Die Anfuehrungszeichen im Dialekt-Hinweis sind deutsche Typografen-Quotes
# (U+201E low-9 ... U+201C high-9). Der _DIALEKT_HINT-String fuehrt sie als
# echte Unicode-Zeichen (Prompt-Literal, Unicode erlaubt); dieser Kommentar
# bleibt in Ascii, damit ein Editor mit falschem Encoding sie nicht still verbiegt.
_DIALEKT_HINT = "Schweizer „ss“"        # U+201E ss U+201C (Prompt-Literal, Unicode ok)
_EINLEITUNG_CH = "Schweizerdeutsch ->"            # (oft Schweizerdeutsch -> ...)


def test_correct_prompt_englisch_ohne_dialekt():
    p = correct._correct_prompt("b", "t.txt", "c.json", "g.json", "",
                                ziel="clear English", dialekt=False)
    assert "clear English" in p
    assert _DIALEKT_HINT not in p                  # Dialekt-Hinweis nur bei dialekt
    assert _EINLEITUNG_CH not in p


def test_correct_prompt_ch_mit_dialekt():
    # Defaults = Schweizerdeutsch: der Dialekt-Fallback-Kontext (kein kontext.md)
    # muss die urspruengliche dialektsignalisierende Prosa tragen (Constraint 4).
    p = correct._correct_prompt("b", "t.txt", "c.json", "g.json", "")
    assert "Standarddeutsch" in p
    assert _DIALEKT_HINT in p                       # CH: Dialekt-Hinweis steht
    assert _EINLEITUNG_CH in p
    # F1-Regressionsschutz: _default_context(dialekt=True) darf nicht zur neutralen
    # ziel-Prosa verkommen -- sonst geht die Dialekt-Signalisierung verloren.
    assert "Schweizerdeutsch/Dialekt" in p and "Dialektbegriffen" in p


def test_verify_prompt_nimmt_ziel_an():
    p = correct._verify_prompt("b", "t.txt", "c.json", "", ziel="clear English", dialekt=False)
    assert "clear English" in p


def test_ziel_dialekt_explicit_ch(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    os.makedirs(os.path.join(tmp_path, "p"), exist_ok=True)
    from webtool import projekt
    projekt.speichern("p", {"sprache": "ch"})
    ziel, dialekt, _ = correct._ziel_dialekt("p", "x")
    assert "Standarddeutsch" in ziel and dialekt is True


def test_ziel_dialekt_auto_nie_dialekt(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    tdir = os.path.join(tmp_path, "p", "transkripte")
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, "x.json"), "w") as fh:
        json.dump({"language": "en"}, fh)          # Whisper detektierte Englisch
    from webtool import projekt
    projekt.speichern("p", {"sprache": "auto"})
    ziel, dialekt, _ = correct._ziel_dialekt("p", "x")
    assert "English" in ziel and dialekt is False


def _auto_datei(tmp_path, projekt_sprache, erkannt):
    """Projekt mit Standard `projekt_sprache`, Datei ausdruecklich auf `auto`, Roh-JSON
    mit dem detektierten Code `erkannt`."""
    tdir = os.path.join(tmp_path, "p", "transkripte")
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, "x.json"), "w") as fh:
        json.dump({"language": erkannt}, fh)
    from webtool import projekt
    projekt.speichern("p", {"sprache": projekt_sprache})
    projekt.setze_datei("p", "x", sprache="auto")


def test_ziel_dialekt_auto_folgt_dem_projekt_standard(tmp_path, monkeypatch):
    """Spec 10.1: erkanntes `de` + Projekt-Standard `ch` ⇒ `ch`, mit Dialekt-Glaettung.

    Ohne den Vorrang gaebe `von_whisper_code` immer `de` zurueck -- `ch` waere fuer eine
    `auto`-Datei unerreichbar, obwohl der Nutzer es am Projekt eingestellt hat."""
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    _auto_datei(tmp_path, "ch", "de")
    ziel, dialekt, _ = correct._ziel_dialekt("p", "x")
    assert "Standarddeutsch" in ziel and dialekt is True


def test_ziel_dialekt_auto_uebergeht_den_projekt_standard_bei_fremder_sprache(tmp_path, monkeypatch):
    """Negativkontrolle: der Standard greift NUR bei gleichem Whisper-Code. Sonst waere
    `auto` in einem CH-Projekt ein fest verdrahtetes `ch` -- und der englische Beitrag
    liefe mit Dialekt-Glaettung durch."""
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    _auto_datei(tmp_path, "ch", "en")
    ziel, dialekt, _ = correct._ziel_dialekt("p", "x")
    assert "English" in ziel and dialekt is False


# ---- Leichte Modi: Prompt-Builder + Tiefen-Verzweigung in cmd_run ----

def test_light_prompt_produziert_zusammenfassung_und_sprecher(monkeypatch):
    p = correct._light_prompt("b", "t.txt", "c.json", "", ziel="clear English")
    assert "clear English" in p
    assert "Zusammenfassung" in p or "summary" in p.lower()
    assert "Sprecher" in p


def test_summary_prompt_ohne_text_korrektur():
    p = correct._summary_prompt("b", "t.txt", "c.json", "", ziel="clear English")
    # verlangt pro Segment NUR id+speaker, KEIN text-Feld
    assert '"id"' in p and "speaker" in p
    # "context"/"Kontext" enthalten den Teilstring "text" -- sie streifen, bevor geprueft wird,
    # ob ein echoes "text"-Feld im Schema steht (nur id+speaker erlaubt).
    stripped = p.replace("Zusammenfassung", "").replace("Kontext", "").replace("context", "")
    assert "text" not in stripped


def test_cmd_run_verzweigt_nach_tiefe(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    from webtool import projekt
    tdir = os.path.join(tmp_path, "p", "transkripte"); os.makedirs(tdir)
    # zwei Roh-Dateien, eine leicht, eine voll
    for b in ("a", "b"):
        with open(os.path.join(tdir, f"{b}.json"), "w") as fh:
            json.dump({"language": "de", "segments": [{"id": 0, "text": "x"}], "text": "x"}, fh)
        with open(os.path.join(tdir, f"{b}.tagged.txt"), "w") as fh:
            fh.write("[0] x\n")
    projekt.speichern("p", {"sprache": "de"})
    projekt.setze_datei("p", "a", korrektur="leicht")
    # b bleibt auto -> voll
    calls = []
    monkeypatch.setattr(correct, "_ask_llm", lambda prompt, inputs, output: calls.append(output) or
                        paths.atomic_write(output, '{"base":"x","speakers":[],"segments":[{"id":0,"speaker":"I","text":"x"}],"summary":"s"}'))
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **k: "written")
    correct.cmd_run("p")
    # a (leicht) -> genau 1 LLM-Aufruf auf a.correction.json (kein Verify);
    # b (voll)   -> 2 Aufrufe auf b.correction.json (Korrektur + Treue-Pass).
    # Auf den .correction.json-Basisnamen geprueft, nicht auf Einzelbuchstaben
    # (die im tmp_path ueberall stehen -- Windows \AppData, Laufwerksbuchstabe).
    bn = lambda p: os.path.basename(p)
    assert sum(1 for c in calls if bn(c) == "a.correction.json") == 1
    assert sum(1 for c in calls if bn(c) == "b.correction.json") == 2


def test_glossar_nur_wenn_voll_datei(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    from webtool import projekt
    tdir = os.path.join(tmp_path, "p", "transkripte"); os.makedirs(tdir)
    for b in ("a",):
        with open(os.path.join(tdir, f"{b}.json"), "w") as fh:
            json.dump({"language": "de", "segments": [{"id": 0, "text": "x"}], "text": "x"}, fh)
        open(os.path.join(tdir, f"{b}.raw.txt"), "w").write("x")
        open(os.path.join(tdir, f"{b}.tagged.txt"), "w").write("[0] x\n")
    projekt.speichern("p", {"sprache": "de", "korrektur": "zusammenfassung"})  # nichts voll
    glossar_calls = []
    # Der Testfunktionsname enthaelt "_glossar" und steht im tmp_path -- darum auf den
    # tatsaechlichen Dateinamen pruefen, nicht auf den Teilstring.
    monkeypatch.setattr(correct, "_ask_llm",
                        lambda prompt, inputs, output: (glossar_calls.append(output) if output.endswith("_glossar.json") else None,
                         paths.atomic_write(output, '{"speakers":[],"segments":[{"id":0,"speaker":"I","text":"x"}],"summary":"s","base":"x"}')))
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **k: "written")
    correct.cmd_run("p")
    assert not glossar_calls   # kein Glossar bei nur-zusammenfassung


# --- Mehrsprachige Aufnahmen: die Regel muss in JEDEN Prompt, der Text umschreibt ---

def test_korrektur_prompt_ohne_mehrsprachig_unveraendert():
    """Constraint: die einsprachige Pipeline laeuft WOERTLICH weiter.

    Nicht nur "MEHRSPRACHIG kommt nicht vor" — das bliebe gruen, wenn die Umstellung auf
    `norm_satz` die Wortstellung von Regel 2 aendert. Genau das ist beim Umbau einmal
    passiert (aus "…verbessern, zu X normalisieren." wurde "…verbessern. Normalisiere zu
    X."). Der Schweizerdeutsch-Prompt ist ueber Monate erprobt; er bleibt Zeichen fuer
    Zeichen, wie er war."""
    p = correct._correct_prompt("b", "t.txt", "c.json", "", "kontext")
    assert "MEHRSPRACHIG" not in p
    assert ("2) KORRIGIEREN: klare ASR-Fehler mit Kontext + Glossar verbessern, zu lesbarem "
            "Standarddeutsch normalisieren (Schweizer „ss“). BLEIB TREU:") in p
    assert "SEGMENT FÜR SEGMENT (oft Schweizerdeutsch -> lesbares Standarddeutsch)" in p


def test_leicht_prompt_ohne_mehrsprachig_unveraendert():
    """Dasselbe fuer die leichte Tiefe — auch sie hat eine `norm_satz`-Umstellung bekommen."""
    p = correct._light_prompt("b", "t.txt", "c.json", "kontext")
    assert "2) KORRIGIERE NUR offensichtliche ASR-Fehler und Eigennamen (Sprache: lesbarem Standarddeutsch)." in p


def test_mehrsprachig_prompt_widerspricht_sich_nicht():
    """Der eigentliche Befund aus dem Review: die Regel darf nicht NEBEN einer Anweisung
    stehen, die weiter EINE Zielsprache verlangt. Ueberschrift, Projekt-Kontext und Regel 2
    muessen alle drei mitziehen — sonst enthaelt der Prompt zwei Anweisungen, die sich fuer
    eine englische Passage widersprechen (dieselbe Form, an der die [Musik]-Regel hing)."""
    p = correct._correct_prompt("b", "t.txt", "c.json", "", "", mehrsprachig=True)
    assert "normalisieren" not in p.split("BLEIB TREU")[0]       # Regel 2 verlangt es nicht mehr
    assert "Schweizerdeutsch -> lesbares Standarddeutsch" not in p   # Ueberschrift zieht mit
    assert "oft Schweizerdeutsch/Dialekt" not in p                   # _default_context zieht mit
    assert "übersetze nichts" in p


def test_korrektur_prompt_traegt_die_mehrsprachig_regel():
    p = correct._correct_prompt("b", "t.txt", "c.json", "", "kontext", mehrsprachig=True)
    assert "übersetze nichts" in p


def test_verify_prompt_traegt_die_mehrsprachig_regel():
    """DER eigentliche Test dieser Aufgabe. Der Treue-Pass prueft gegen das Roh und
    schreibt ZULETZT — ohne diese Zeile dreht er eine englische Passage neben deutschem
    Kontext als Untreue zurueck. Exakt die Falle, in die die [Musik]-Regel gelaufen ist."""
    p = correct._verify_prompt("b", "t.txt", "c.json", "kontext", mehrsprachig=True)
    assert "FREMDSPRACHE" in p


def test_verify_regel_haengt_nicht_an_kontext_md():
    """`ziel` erreicht _verify_prompt NUR ueber _default_context, und der greift nur ohne
    kontext.md. Ein Projekt MIT Kontextdatei saehe die Regel sonst nie — deshalb ein
    eigenes Flag statt einer ziel-Phrase."""
    p = correct._verify_prompt("b", "t.txt", "c.json", "ein ausfuehrlicher Projektkontext",
                               mehrsprachig=True)
    assert "FREMDSPRACHE" in p


def test_light_prompt_traegt_die_regel():
    """Die leichte Tiefe schreibt ebenfalls Text um ("KORRIGIERE ... (Sprache: {ziel})") —
    ohne die Regel uebersetzt eine gemischte Datei bei Tiefe 'leicht' genauso nach
    Standarddeutsch. Derselbe Fehler ueber einen anderen Weg."""
    p = correct._light_prompt("b", "t.txt", "c.json", "kontext", mehrsprachig=True)
    assert "übersetze nichts" in p


def test_summary_prompt_bleibt_ohne_regel():
    """Bewusst NICHT: _summary_prompt liefert Segmente ohne text-Schluessel, apply_correction
    behaelt dort den Rohtext — es gibt nichts zu uebersetzen. Eine Regel gegen einen Schaden,
    den das Schema schon ausschliesst, waere Prompt-Ballast.

    Geprueft wird der GERENDERTE Prompt, nicht nur die Signatur: wer den Text direkt in den
    Rumpf schriebe, bliebe bei einer reinen Signaturpruefung gruen."""
    import inspect
    assert "mehrsprachig" not in inspect.signature(correct._summary_prompt).parameters
    p = correct._summary_prompt("b", "t.txt", "c.json", "kontext")
    assert "MEHRSPRACHIG" not in p and "übersetze nichts" not in p


def test_alle_umbenennenden_prompts_erlauben_zwei_cluster_pro_person():
    """Die Erlaubnis stand seit 328ebf2 NUR in _correct_prompt — und der Treue-Pass schreibt
    ZULETZT. Dieselbe Falle wie bei `[Musik]` und der Fremdsprachen-Regel: was der Verify-Pass
    nicht als erlaubt kennt, dreht er als Fehlzuordnung zurueck.

    `_summary_prompt` ist hier ANDERS als bei der Mehrsprachig-Regel dabei: die laesst es
    bewusst aus (seine Segmente haben keinen text-Schluessel, es gibt nichts zu uebersetzen) —
    Sprecher vergibt es aber sehr wohl, also gilt die Cluster-Regel dort.
    """
    prompts = {
        "correct": correct._correct_prompt("b", "t.txt", "c.json", "g.json", "kontext"),
        "verify":  correct._verify_prompt("b", "t.txt", "c.json", "kontext"),
        "light":   correct._light_prompt("b", "t.txt", "c.json", "kontext"),
        "summary": correct._summary_prompt("b", "t.txt", "c.json", "kontext"),
    }
    for name, p in prompts.items():
        assert correct.CLUSTER_REGEL in p, f"{name}-Prompt traegt die Cluster-Regel nicht"


def test_alle_textschreibenden_prompts_enthalten_musik_und_ansagen_regeln():
    prompts = {
        "correct": correct._correct_prompt("b", "t.txt", "c.json", "g.json", "kontext"),
        "verify": correct._verify_prompt("b", "t.txt", "c.json", "kontext"),
        "light": correct._light_prompt("b", "t.txt", "c.json", "kontext"),
    }
    richtung = {
        "correct": ("Bei GESUNGENEN Stellen", "schreibe als text exakt „[Musik]“",
                    "bekommen einen LEEREN text", "GESPROCHENE Bühnenansagen sind KEINE Musik"),
        "verify": ("„[Musik]“ steht für eine gesungene", "ein leerer text",
                   "gesprochene Bühnenansagen gehören zurück in Text"),
        "light": ("Bei eindeutig gesungenen oder sprachlosen Stellen",
                  "schreibe als text exakt „[Musik]“", "bekommen einen leeren text",
                  "GESPROCHENE Bühnenansagen bleiben Text"),
    }
    for name, prompt in prompts.items():
        for regel in richtung[name]:
            assert regel in prompt, f"{name}: {regel}"


def test_cluster_regel_nennt_den_gemessenen_grund():
    """Eine blosse Erlaubnis reichte nicht — sie stand da, und die Aufspaltung passierte
    trotzdem (#267, gemessen an Rhyathlon/00114307 mit vorgegebener Sprecherzahl 5). Die Regel
    nennt deshalb das konkrete Erkennungsmerkmal, nicht nur die Befugnis.

    Geprueft werden BEIDE Haelften. Nur das Erkennungsmerkmal zu pruefen waere eine
    Vacuity-Luecke: eine Regel, die bloss „Kameramikrofon" und „Frageform" enthaelt, liesse
    diesen Test UND den Einbettungstest gruen — und genau die Erlaubnis, um die es geht, waere
    aus allen vier Prompts verschwunden (CodeRabbit-Bot an PR #269).
    """
    # das Erkennungsmerkmal
    assert "Kameramikrofon" in correct.CLUSTER_REGEL
    assert "Frageform" in correct.CLUSTER_REGEL
    # die Erlaubnis selbst — der eigentliche Inhalt
    assert "nicht zwingend die PERSON" in correct.CLUSTER_REGEL
    assert "ERLAUBTE Entscheidung" in correct.CLUSTER_REGEL
    assert "KEINE Fehlzuordnung" in correct.CLUSTER_REGEL


def test_correct_prompt_nennt_das_cluster_praefix_nicht_mehr_die_wahrheit():
    """Die Erlaubnis stand seit 328ebf2 da und wirkte NICHT — weil zwei Saetze darueber
    „das Praefix ist die WAHRHEIT, WER spricht" stand. Dieselbe Form, gegen die
    correct.py beim Mehrsprachig-Fix ausdruecklich entschieden hat (siehe den Kommentar an
    `_correct_prompt`): die Regel ERSETZT die widersprechende Anweisung, sie steht nicht
    daneben. Ein Prompt mit zwei sich widersprechenden Anweisungen ist die Form, an der die
    [Musik]-Regel schon einmal haengengeblieben ist.
    """
    p = correct._correct_prompt("b", "t.txt", "c.json", "g.json", "kontext")
    assert "WAHRHEIT, WER spricht" not in p


def test_verify_prompt_verbietet_das_auseinanderziehen_gleich_benannter_cluster():
    """Der Gegenpart im Treue-Pass: „Fehlzuordnungen korrigieren" stand dort als PAUSCHALER
    Auftrag — und der Pass schreibt ZULETZT. Ungeschraenkt liest er zwei Cluster mit demselben
    Namen als Fehler und dreht sie zurueck.

    Der Auftrag selbst BLEIBT. Ein erster Anlauf hatte ihn durch „falsch zugeordnete EINZELNE
    Segmente korrigieren" ersetzt und dem Pass damit eine Faehigkeit genommen, die er braucht:
    einen Cluster, der DURCHGEHEND den falschen Namen traegt, umzubenennen (Reviewbefund M1).
    Eingeschraenkt ist nur die eine Richtung — auseinanderziehen.
    """
    p = correct._verify_prompt("b", "t.txt", "c.json", "kontext")
    assert "NICHT auseinanderziehen" in p
    assert "durchgehend falsch benannten Cluster" in p


def test_alle_prompts_tragen_die_widerspruch_regel():
    """#612: die Regel gilt fuer ALLE FUENF Prompt-Bauer — auch die zwei, die keinen Inhalt
    aendern duerfen (Entscheidung Marcus, 12.09.2026). `_summary_prompt` kann den Ort nicht
    korrigieren, aber sehr wohl melden; `_glossary_prompt` ist der Weg, auf dem ein falsch
    gehoerter Name in ALLE weiteren Aufnahmen desselben Projekts wandert.

    Dieser Test allein genuegt NICHT: eine ausgeweidete Konstante liesse ihn gruen, weil
    `{WIDERSPRUCH_REGEL}` per f-String immer im Prompt landet — mit `= ""` ist die Zusicherung
    `"" in p` und damit immer wahr. Die Gegenwache ist der naechste Test, und der
    Mutationsplan traegt deshalb ZWEI getrennte Mutationen.
    """
    prompts = {
        "correct": correct._correct_prompt("b", "t.txt", "c.json", "g.json", "kontext"),
        "verify":  correct._verify_prompt("b", "t.txt", "c.json", "kontext"),
        "light":   correct._light_prompt("b", "t.txt", "c.json", "kontext"),
        "summary": correct._summary_prompt("b", "t.txt", "c.json", "kontext"),
        "glossar": correct._glossary_prompt("g.json", ["a.raw.txt"], "kontext"),
    }
    for name, p in prompts.items():
        assert correct.WIDERSPRUCH_REGEL in p, f"{name}-Prompt traegt die Widerspruchs-Regel nicht"


def test_widerspruch_regel_nennt_merkmal_verbot_treue_und_belegverbot():
    """Vacuity-Wache: alle VIER Teile einzeln, sonst bewacht der Einbettungstest eine Huelse.

    Warum das Erkennungsmerkmal mitgeprueft wird: das Verbot allein haette den gemessenen Fall
    nicht gefangen. Regel 5 (wirklich unklare Stellen NICHT raten) stand bereits da — das
    Modell hielt die Stelle fuer GEKLAERT, nicht fuer unklar, und schrieb die Begruendung
    gleich mit in die Anmerkungen. Dieselbe Lehre wie beim CodeRabbit-Befund an PR #269.

    Und warum die Treue-Klammer: die Regel gilt fuer JEDEN nachpruefbaren Widerspruch, nicht
    nur fuer Orte. Ohne sie laedt sie das Modell ein, einen Irrtum der sprechenden Person
    glattzuziehen — und ein geglaetteter Satz faellt hinterher niemandem mehr auf.

    Geprueft werden GANZE AUSSAGEN, nicht Schluesselwoerter — das ist der Unterschied, den der
    gegnerische Pruefer gemessen hat: gegen eine blosse Wortliste blieben vier INVERSIONEN der
    Regel gruen (GEHOERT *oder* GESAGT, begruende mit ihm *ruhig*, *meist* ein Wortspiel).
    Eine Regel, deren Umkehrung denselben Test besteht, ist unbewacht.
    """
    r = correct.WIDERSPRUCH_REGEL
    # 1. das Erkennungsmerkmal — woran das Modell den Fall ueberhaupt bemerkt
    assert "die sich aneinander prüfen lassen" in r
    assert "Land" in r and "Wochentag" in r and "Einheit" in r
    # 2. das Verbot selbst — als Aussage, nicht als Wortliste
    assert "kein Wortspiel, kein Scherz, keine Ironie" in r
    assert "Wegerklären ist die eine verbotene Antwort" in r
    # 3. die Treue-Klammer, ganz: die Inversion mit „oder" faellt hier durch
    assert "nur, was falsch GEHÖRT wurde, nie, was falsch GESAGT wurde" in r
    assert "darf sich irren, und dann bleibt ihr Irrtum stehen" in r
    # 4. das Beleg-Verbot — die zweite Haelfte des gemessenen Schadens
    assert "ungeklärter Punkt ist KEIN Beleg: begründe mit ihm keine andere Korrektur" in r
    # 5. KEIN Imperativ zum Korrigieren: die Konstante steht auch in zwei Prompts, die den
    #    Inhalt nicht anfassen duerfen — „Du korrigierst" stuende dort neben seinem Gegenteil.
    assert "Du korrigierst" not in r
    # 6. und kein kleingeschriebenes `text`: das braeche
    #    test_summary_prompt_ohne_text_korrektur, sobald die Regel im summary-Prompt landet.
    assert "text" not in r.replace("Kontext", "")


def test_verify_prompt_dreht_den_aufgeloesten_widerspruch_nicht_zurueck():
    """Der Treue-Pass vergleicht gegen das ROH und schreibt ZULETZT: ein aufgeloester Ortsname
    steht dort zwangslaeufig anders als im Roh und liest sich als HALLUZINATION/DRIFT. Ohne
    diese Klausel dreht er genau die Korrektur zurueck, die die Regel erzeugt — dieselbe Falle
    wie bei `[Musik]` und bei der Fremdsprache, beide in dieser Datei schon gemessen.

    Geprueft werden BEIDE Ausgaenge. Ein Test nur auf den Vermerk liesse die erste Fassung
    durch, die der kalte Plan-Leser beanstandet hat: sie schuetzte die Anmerkung und liess die
    AUFLOESUNG ungedeckt — also genau den Ausgang, den die Regel neu erzeugt.

    Die ERSTE Fassung sagte, ein aufgeloester Widerspruch UND EIN VERMERK DAZU seien erlaubte
    Entscheidungen — und ein WEGERKLAERENDER Vermerk (Wortspiel) ist auch ein Vermerk dazu.
    Die Klausel haette damit ausgerechnet das Artefakt aus #612 vor dem Zurueckdrehen
    geschuetzt (gegnerischer Pruefer). Die Ausnahme haengt deshalb an einem MARKER, und beide
    Gegenrichtungen werden mitgeprueft — ohne sie ist sie ein Freibrief gegen die
    Halluzinations-Pruefung, die direkt darueber steht.
    """
    p = correct._verify_prompt("b", "t.txt", "c.json", "kontext")
    assert "nur eine unter annotations als AUFLÖSUNG vermerkte Abweichung KEINE Drift" in p
    assert "Eine Abweichung DORT ohne solchen Vermerk geht ebenfalls zurück" in p
    # Und die FOLGE bei fehlgeschlagener Pruefung: die Klausel nannte zuerst nur die Pruefung,
    # nicht ihren Ausgang — die MUSIK-Zeile zwei Punkte darueber nennt beide Folgen.
    assert "passt sie NICHT, stelle den Rohstand wieder her" in p
    assert "ist keine Auflösung: stelle den Rohstand wieder her" in p
    # Und die Begrenzung, ohne die der Satz die GANZE Korrektur zurueckdrehen liesse: der
    # Korrektur-Pass verbessert klare ASR-Fehler routinemaessig OHNE Anmerkung (Regel 2).
    # Eine Fassung ohne diese Schranke sagte „jede Abweichung ohne Vermerk geht zurueck" —
    # gefunden von der CodeRabbit-CLI, zweimal.
    assert "AN EINER SOLCHEN WIDERSPRUCHS-STELLE" in p
    assert "gewöhnliche ASR-Korrekturen ausserhalb eines Widerspruchs beurteilst du" in p


def test_beide_umschreibenden_prompts_verlangen_den_vermerk_fuer_BEIDE_ausgaenge():
    """Die Konstante sagt nur, dass Wegerklaeren verboten ist — WAS zu tun ist, sagt das Umfeld
    jedes Prompts. Genau diese Umfeld-Saetze liessen sich streichen, ohne dass ein Test rot
    wurde (gegnerischer Pruefer, gemessen ueber 12 Mutationen).

    Der Vermerk fuer die AUFLOESUNG ist dabei nicht Kosmetik, sondern der MARKER, an dem der
    Treue-Pass eine Aufloesung von einer klangaehnlichen Halluzination unterscheidet. Ohne ihn
    verliert er seine kategorische Rueckdreh-Regel fuer eine ganze Kategorie.
    """
    fuer = {
        "correct": correct._correct_prompt("b", "t.txt", "c.json", "g.json", "kontext"),
        "light": correct._light_prompt("b", "t.txt", "c.json", "kontext"),
    }
    for name, p in fuer.items():
        assert "vermerke unter annotations als AUFLÖSUNG" in p, name
        assert "vermerke sie als UNGEKLÄRT" in p, name
        # `light` hatte diesen Anker zuerst NICHT — und ausgerechnet dort gibt es weder
        # Treue-Pass noch Glossar, die eine zu mutige Aufloesung auffangen koennten.
        assert "aus Klang und Zusammenhang EINDEUTIG folgt" in p, name


def test_summary_und_glossar_sagen_was_STATT_aufloesen_zu_tun_ist():
    """Die zwei Prompts, die den Inhalt nicht anfassen, brauchen ein EIGENES Umfeld.

    Ein Aufloese-Befehl staende dort neben seinem Gegenteil — und genau diese Form beschreibt
    der Kommentar ueber CLUSTER_REGEL als wirkungslos (zweimal gemessen: Musik, Mehrsprachig).
    """
    s = correct._summary_prompt("b", "t.txt", "c.json", "kontext")
    assert "Hier änderst du nichts am Gesagten" in s
    assert "vermerke den Widerspruch unter annotations" in s
    assert "Löse ihn auf" not in s
    g = correct._glossary_prompt("g.json", ["a.raw.txt"], "kontext")
    assert "gehört MIT dem Widerspruch im note-Feld ins Glossar" in g
    assert "Löse ihn auf" not in g


@pytest.mark.parametrize("wiederverwendet", [False, True])
def test_zusammenfassung_verwirft_den_text_schluessel_auf_BEIDEN_wegen(
        tmp_path, monkeypatch, wiederverwendet):
    """Der Vertrag der Tiefe „zusammenfassung" steht seit #612 nicht mehr nur im Prompt.

    `apply_correction` entscheidet am SCHLUESSEL: steht `text` da, ersetzt es den Rohtext —
    und diese Tiefe hat weder Treue-Pass noch Glossar, die das auffangen koennten. Seit der
    Prompt neben „KEIN Text-Feld" auch Korrektur-Vokabular traegt, ist Prompt-Gehorsam als
    einziger Riegel zu duenn (beide Pruefer, #612).

    Gefahren werden BEIDE Wege. Der erste Anlauf sass im frischen Schreibweg und liess den
    WIEDERVERWENDETEN offen (CodeRabbit-CLI): eine `correction.json` aus einem Lauf vor
    diesem Riegel — oder aus einer Tiefenumstellung — traegt ihre `text`-Schluessel weiter,
    `_valid_correction` winkt sie durch, `cmd_apply` wendet sie an. Ein Riegel, der nur den
    Weg deckt, auf dem er entstanden ist, ist kein Riegel.

    Der dritte Segmenteintrag pruefte zuerst nichts: `"text": null` faellt durch jeden
    Wert-Vergleich, der Schluessel steht aber da — und genau der entscheidet im Apply-Pfad.
    """
    from webtool import projekt as _pj
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    (tdir / "b.json").write_text('{"segments": [{"id": 0, "text": "roh"}]}', encoding="utf-8")
    cpath = tdir / "b.correction.json"
    ungehorsam = json.dumps({
        "base": "b", "speakers": ["A"], "annotations": [], "summary": "s",
        "segments": [{"id": 0, "speaker": "A", "text": "umgeschrieben"},
                     {"id": 1, "speaker": "A"},
                     {"id": 2, "speaker": "A", "text": None}],
    })
    monkeypatch.setattr(_pj, "tiefe_effektiv", lambda p, b: "zusammenfassung")
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **k: "written")

    if wiederverwendet:
        cpath.write_text(ungehorsam, encoding="utf-8")
        correct._stamp_correction_context(str(cpath), "")
        frisch = os.path.getmtime(tdir / "b.json") + 60
        os.utime(cpath, (frisch, frisch))
        # Positivkontrolle fuer den Weg selbst: auf dem reuse-Zweig darf KEIN LLM laufen.
        monkeypatch.setattr(correct, "_ask_llm", lambda *a, **k: pytest.fail("kein reuse"))
    else:
        monkeypatch.setattr(correct, "_ask_llm",
                            lambda *a, **k: cpath.write_text(ungehorsam, encoding="utf-8"))

    assert correct.correct_ai_single("P", "b") is True
    segs = json.loads(cpath.read_text(encoding="utf-8"))["segments"]
    assert all("text" not in s for s in segs), segs
    # Gestrichen wird NUR der Schluessel — die Segmente bleiben vollzaehlig.
    assert [s["id"] for s in segs] == [0, 1, 2]
    assert all(s["speaker"] == "A" for s in segs)


def test_cmd_run_reicht_force_ans_glossar_durch(tmp_path, monkeypatch):
    """Die Weitergabe in `cmd_run` war UNBEWACHT — gemessen vom CodeRabbit-Bot.

    `test_force_baut_das_glossar_neu` prueft `_glossary` direkt; die beiden `cmd_run`-Tests
    ersetzen es durch `lambda *a: ""` und sehen die Argumente nie. Die Zeile
    `_glossary(project, context, force)` haette also ihr `force` verlieren koennen, ohne dass
    ein Test rot wird — und damit die ganze Wirkung des Riegels, eine Ebene ueber ihm.
    """
    from webtool import projekt as _pj
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    t = tmp_path / "Demo" / "transkripte"
    t.mkdir(parents=True)
    (t / "S1.json").write_text('{"language": "de", "segments": [{"id": 0, "text": "roh"}]}',
                               encoding="utf-8")
    (t / "S1.raw.txt").write_text("roh", encoding="utf-8")

    gesehen = []
    monkeypatch.setattr(correct, "_glossary", lambda *a: gesehen.append(a) or "")
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **k: 0)
    monkeypatch.setattr(correct, "prep_single", lambda *a, **k: True)
    monkeypatch.setattr(correct, "_correct_file", lambda *a, **k: (t / "S1.correction.json")
                        .write_text('{"segments": [{"id": 0, "text": "x"}]}', encoding="utf-8"))
    monkeypatch.setattr(correct, "cmd_apply", lambda *a, **k: "written")
    monkeypatch.setattr(_pj, "tiefe_effektiv", lambda p, b: "voll")

    correct.cmd_run("Demo", force=True)
    assert gesehen and gesehen[-1][-1] is True, f"force kam nicht am Glossar an: {gesehen}"
    # Gegenrichtung — sonst bliebe ein fest verdrahtetes True unbemerkt.
    gesehen.clear()
    correct.cmd_run("Demo", force=False)
    assert gesehen and gesehen[-1][-1] is False, f"ohne --force darf kein True ankommen: {gesehen}"


def test_gescheitertes_bereinigungsschreiben_laesst_die_datei_nicht_liegen(tmp_path, monkeypatch):
    """Der SCHREIBVORGANG ist der Riegel — ein geschluckter OSError machte ihn wirkungslos.

    Bleibt die Fassung MIT `text` liegen, winkt `_valid_correction` sie durch und `cmd_apply`
    wendet sie an; beim naechsten Lauf zaehlt sie ueber `reuse` (mtime neuer als die Roh-JSON)
    zusaetzlich als wiederverwendbar — der Schaden ueberlebte den Fehlschlag also. Gefunden von
    der CodeRabbit-CLI, zweimal an derselben Stelle.
    """
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    cpath = tdir / "b.correction.json"
    cpath.write_text(json.dumps({
        "base": "b", "speakers": ["A"], "annotations": [], "summary": "s",
        "segments": [{"id": 0, "speaker": "A", "text": "umgeschrieben"}],
    }), encoding="utf-8")
    # Positivkontrolle: GENAU so, wie sie hier liegt, waere sie gueltig — und damit anwendbar.
    # Ohne diese Zeile bewiese der Test nur, dass eine Datei weg ist, nicht dass Gefahr bestand.
    assert correct._valid_correction(str(cpath))

    def kaputter_schreiber(*a, **k):
        raise OSError("Platte voll")

    monkeypatch.setattr(correct.paths, "atomic_write", kaputter_schreiber)
    with pytest.raises(OSError):
        correct._text_schluessel_entfernen(str(cpath))
    assert not cpath.exists(), "die unbereinigte Fassung muss weg sein, sonst wird sie angewendet"


def test_force_baut_das_glossar_neu(tmp_path, monkeypatch):
    """`--force` galt bis #612 nur der `correction.json`, nicht dem gemeinsamen Glossar.

    Ein erzwungener Lauf nach einer PROMPT-Aenderung lief damit still mit dem ALTEN Glossar
    weiter — und dessen `proper_nouns` koennen genau den falsch gehoerten Namen als `correct`
    tragen, waehrend `_correct_prompt` dazu sagt „nutze es". Dieselbe Klasse wie die
    dokumentierte Lehre zum Block-Cache, eine Ebene hoeher.
    """
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    (tdir / "a.json").write_text('{"segments": []}', encoding="utf-8")
    roh = tdir / "a.raw.txt"
    roh.write_text("Dresden, Liechtenstein", encoding="utf-8")
    glossar = tdir / "_glossar.json"
    glossar.write_text(json.dumps({
        "proper_nouns": [],
        "_source_snapshot": _glossary_cache_metadata(tdir, "kontext"),
    }), encoding="utf-8")
    frisch = os.path.getmtime(roh) + 60          # neuer als JEDE .raw.txt
    os.utime(glossar, (frisch, frisch))

    gerufen = []
    monkeypatch.setattr(correct, "_ask_llm", lambda *a, **k: gerufen.append(1))
    assert correct._glossary("P", "kontext") != ""
    assert gerufen == [], "ohne --force wird ein frisches Glossar wiederverwendet"
    # Und der Fehlerpfad, auf dem `--force` am meisten zaehlt: die Erzeugung schreibt nichts
    # (die Attrappe tut nichts, genau wie ein `_ask_llm`, das `LLMError` gefangen hat). Ohne
    # das Wegraeumen laege das ALTE Glossar noch da und wuerde geladen — `--force` waere dann
    # ausgerechnet dort wirkungslos, wo es gebraucht wird (CodeRabbit-CLI).
    assert correct._glossary("P", "kontext", force=True) == ""
    assert gerufen == [1], "mit --force muss das Glossar neu gebaut werden"
    assert not glossar.exists(), "das alte Glossar darf einen erzwungenen Lauf nicht ueberleben"


def test_force_gibt_auf_wenn_das_alte_glossar_nicht_raeumbar_ist(tmp_path, monkeypatch):
    """FAIL-CLOSED statt geschluckt (CodeRabbit-Bot).

    Gelingt das Raeumen nicht und ersetzt die Erzeugung die Datei danach auch nicht, laese
    `_load(gpath)` am Ende wieder das ALTE Glossar — `--force` waere still wirkungslos, also
    genau der Zustand, gegen den der Block steht. Ein geschluckter `OSError` sieht dabei aus
    wie ein geglueckter Lauf.
    """
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("TRANSKRIBOR_YTDLP_UPDATE", "0")
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    (tdir / "a.json").write_text('{"segments": []}', encoding="utf-8")
    (tdir / "a.raw.txt").write_text("Dresden, Liechtenstein", encoding="utf-8")
    glossar = tdir / "_glossar.json"
    glossar.write_text('{"proper_nouns": [{"correct": "falsch gehoert"}]}', encoding="utf-8")

    echt = os.remove

    def zickig(pfad, *a, **k):
        if str(pfad).endswith("_glossar.json"):
            raise OSError("Zugriff verweigert")
        return echt(pfad, *a, **k)

    gerufen = []
    monkeypatch.setattr(os, "remove", zickig)
    monkeypatch.setattr(correct, "_ask_llm", lambda *a, **k: gerufen.append(1))
    assert correct._glossary("P", "kontext", force=True) == ""
    # Und der Verzicht ist SOFORT: ein Erzeugungsversuch, der die Datei doch nicht ersetzt,
    # haette den alten Stand zurueckgebracht — genau die Falle.
    assert gerufen == [], "nach einem gescheiterten Raeumen darf kein Erzeugungsversuch folgen"
    assert glossar.exists(), "die Datei selbst bleibt liegen — geraeumt werden konnte sie ja nicht"


def test_ziel_dialekt_meldet_mehrsprachig(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    from webtool import projekt
    projekt.setze_datei("p", "a", sprache="ch", mehrsprachig=True)
    ziel, dialekt, mehr = correct._ziel_dialekt("p", "a")
    assert mehr is True
    assert dialekt is True                      # Anker bleibt Schweizerdeutsch
    assert ziel == "lesbarem Standarddeutsch"   # ziel folgt UNVERAENDERT der Ankersprache


# ---- #190: nicht dekodierbare Bytes sind KEIN JSONDecodeError ----
# `json.JSONDecodeError` deckt nur das PARSEN. Sind die BYTES nicht als UTF-8 dekodierbar,
# wirft schon das Lesen im Textmodus einen `UnicodeDecodeError` — ebenfalls ein `ValueError`,
# aber KEIN `JSONDecodeError` (gemessen an einer Datei mit einem einzelnen \xe9-Byte). Jede
# dieser Stellen verspricht "kaputt ⇒ Rueckfall" und hielt es nur fuers Parsen. `write_bytes`
# ist Pflicht: mit `write_text` plus Encoding laesst sich der Fall gar nicht herstellen.

def test_ziel_dialekt_auto_ueberlebt_nicht_dekodierbare_roh_json(tmp_path, monkeypatch):
    """`auto` wird an der Roh-JSON aufgeloest. Ein Wurf hier reisst den ganzen Korrekturlauf
    mit, obwohl der Rueckfall ("de") danebensteht."""
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    tdir = os.path.join(tmp_path, "p", "transkripte")
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, "x.json"), "wb") as fh:
        fh.write(b'{"language": "\xe9n"}')
    from webtool import projekt
    projekt.speichern("p", {"sprache": "auto"})
    ziel, dialekt, _ = correct._ziel_dialekt("p", "x")
    assert "Standarddeutsch" in ziel and dialekt is False   # Rueckfall "de", nie Dialekt


def test_prep_ueberspringt_nicht_dekodierbare_roh_json(project, capsys):
    """Eine kaputte Roh-JSON darf den Batch nicht stoppen — das galt nur fuers Parsen."""
    _root, t = project
    with open(t / "S2.json", "wb") as fh:
        fh.write(b'{"segments": [{"id": 0, "text": "\xe9"}]}')
    (t / "S2.raw.txt").write_text("x\n", encoding="utf-8")
    assert correct.cmd_prep("Demo") == 1                   # S1 getaggt, S2 uebersprungen
    ausgabe = capsys.readouterr().out
    assert "SKIP S2" in ausgabe and "UnicodeDecodeError" in ausgabe
    assert (t / "S1.tagged.txt").exists() and not (t / "S2.tagged.txt").exists()


def test_apply_ueberschreibt_eine_nicht_lesbare_edit_json_NICHT(project, capsys):
    """Der schaerfste Befund des #190-Reviews, end-to-end gemessen: mit `human_edited` ⇒
    False ersetzte `cmd_apply` die Datei und der Lauf meldete "1/1 korrigiert" — Erfolg
    gemeldet, Handarbeit weg, keine Zeile im Protokoll.

    Hier liegt eine GUELTIGE `correction.json` daneben, der Schreibvorgang wird also
    wirklich erreicht (der erste Anlauf dieses Tests endete an einer fehlenden correction
    und pruefte damit die Ueberschreibrichtung ueberhaupt nicht). `--force` bleibt der Weg
    darueber hinweg — die Kehrseite gehoert mitgetestet, sonst ist die Datei fuer immer
    blockiert."""
    _root, t = project
    roh = b'{"human_edited": true, "summary": "\xe9von Hand"}'
    with open(t / "S1.edit.json", "wb") as fh:
        fh.write(roh)
    (t / "S1.correction.json").write_text(json.dumps(
        {"segments": [{"id": 0, "text": "Maschine."}]}), encoding="utf-8")
    assert correct.cmd_apply("Demo", "S1") == "skipped"
    assert (t / "S1.edit.json").read_bytes() == roh          # Bytes unangetastet
    assert "nicht lesbar" in capsys.readouterr().out         # und nicht still
    assert correct.cmd_apply("Demo", "S1", force=True) == "written"
    assert (t / "S1.edit.json").read_bytes() != roh          # --force kommt durch


def test_is_human_edited_schuetzt_eine_nicht_lesbare_datei(tmp_path, capsys):
    """Die Fehlerrichtung ist hier umgekehrt zu allen anderen Rueckfaellen des Moduls:
    nicht lesbar heisst NICHT "keine Handarbeit". Die Bytes koennen Handarbeit enthalten,
    und `cmd_apply` ersetzt die Datei gleich darauf.

    Vor #190 warf das hier, und der Catch-all in `one()` uebersprang die Datei — die
    Wirkung war also schon immer "uebersprungen", nur als Fehler getarnt (gemessen; ein
    frueherer Docstring behauptete hier "killte den Lauf", das stimmte nicht)."""
    p = tmp_path / "x.edit.json"
    p.write_bytes(b'{"human_edited": true, "summary": "\xe9"}')
    assert correct._is_human_edited(str(p)) is True
    assert "nicht lesbar" in capsys.readouterr().out


def test_is_human_edited_schweigt_bei_fehlender_datei(tmp_path, capsys):
    """Der Normalfall (noch nie korrigiert) darf weder schuetzen noch protokollieren —
    sonst stuende die Warnzeile bei JEDER ersten Korrektur im Log und waere wertlos."""
    assert correct._is_human_edited(str(tmp_path / "gibtsnicht.edit.json")) is False
    assert capsys.readouterr().out == ""


def test_valid_correction_faellt_bei_nicht_dekodierbarer_datei_auf_false(tmp_path):
    """False heisst "keine brauchbare Korrektur" — der Lauf holt sie neu. Genau dafuer ist
    das Erfolgsmass da: eine halb geschriebene Datei darf nicht als fertig durchgehen."""
    p = tmp_path / "x.correction.json"
    p.write_bytes(b'{"segments": [{"id": 0, "text": "\xe9"}]}')
    assert correct._valid_correction(str(p)) is False


def test_glossar_faellt_bei_nicht_dekodierbarer_datei_auf_leer(project, monkeypatch, capsys):
    """Ohne Glossar laeuft die Korrektur weiter (nur ohne gemeinsame Schreibweisen). Ein
    Wurf hier beendete den Lauf, bevor die erste Datei ueberhaupt drankam.

    `_ask_llm` ist gepinnt, obwohl die mtime-Ordnung den Aufruf ueberspringt: kippte sie je
    (rueckwaerts laufende Uhr), ginge dieser Test in einen ECHTEN `claude -p`-Aufruf mit bis
    zu 900 s Timeout und Kontingentverbrauch. Die Fixture pinnt Diarisierung und
    Einstellungen ausdruecklich hermetisch — das hier fehlte."""
    monkeypatch.setattr(correct, "_ask_llm", lambda *a, **k: None)
    _root, t = project
    with open(t / "_glossar.json", "wb") as fh:
        fh.write(b'{"proper_nouns": ["\xe9"]}')      # neuer als S1.raw.txt -> kein LLM-Aufruf
    assert correct._glossary("Demo", "") == ""
    assert "ohne gemeinsames Glossar" in capsys.readouterr().out


def test_kontext_md_nicht_lesbar_stoppt_den_lauf_nicht(project, capsys):
    """`kontext.md` schreibt der Nutzer von Hand — im Editor als ANSI gespeichert ist sie mit
    Umlaut nicht als UTF-8 lesbar. `_context` steht in `cmd_run` NACH diarize + prep: ein Wurf
    verwirft GPU-Minuten und den ganzen Lauf. Weiter ohne Kontext, aber LAUT — ohne ihn faellt
    die Korrektur messbar schlechter aus, das darf nicht still passieren."""
    root, _t = project
    with open(root / "Demo" / "kontext.md", "wb") as fh:
        fh.write(b"Interview mit Gr\xfcnder")          # ANSI/CP1252, kein UTF-8
    assert correct._context("Demo") == ""
    assert "kontext.md nicht lesbar" in capsys.readouterr().out


def test_zu_grosse_kontext_md_geht_gekuerzt_in_die_prompts(project, capsys):
    """Die Groessengrenze muss am LESEweg haengen, nicht nur am Endpunkt.

    Der PUT weist zu langen Text ab — aber `kontext.md` darf laut README auch von Hand
    angelegt werden, und dann kommt sie an diesem Riegel vorbei. Ohne Grenze HIER reiste
    eine beliebig grosse Datei in jeden Korrektur- und Verify-Prompt jeder Aufnahme
    (CodeRabbit-CLI, major — der Endpunkt-Riegel war an der falschen Stelle verankert).

    Beide Richtungen, sonst ist eine Kuerzung, die immer zuschlaegt, derselbe Schaden von
    der anderen Seite.
    """
    root, _t = project
    grenze = correct.KONTEXT_MAX_BYTES
    (root / "Demo" / "kontext.md").write_text("x" * (grenze + 5000), encoding="utf-8")
    gelesen = correct._context("Demo")
    assert len(gelesen.encode("utf-8")) <= grenze
    assert "groesser als" in capsys.readouterr().out

    # Knapp darunter bleibt unangetastet — und ohne Warnzeile.
    (root / "Demo" / "kontext.md").write_text("y" * (grenze - 10), encoding="utf-8")
    assert correct._context("Demo") == "y" * (grenze - 10)
    assert "groesser als" not in capsys.readouterr().out

    # Geschnitten wird an der letzten ZEILENGRENZE, nicht mitten im Wort: ein
    # Namensrumpf reist sonst als Projektwissen in jeden Prompt und sieht dort wie eine
    # belegte Schreibweise aus (kalter Zweitleser, gemessen an einem echten Schnitt, der
    # auf "Ansprechpartnerin Beatrice Sch" endete).
    zeile = "Ansprechpartnerin Beatrice Schindelholz\n"
    (root / "Demo" / "kontext.md").write_text(zeile * (grenze // len(zeile) + 40), encoding="utf-8")
    gelesen = correct._context("Demo")
    assert len(gelesen.encode("utf-8")) <= grenze
    assert gelesen.endswith("Schindelholz"), "mitten im Namen geschnitten"
    assert "Sch\n" not in gelesen and not gelesen.endswith("Sch")


def test_load_meldet_ein_nicht_objekt_als_valuerror(tmp_path):
    """Gueltiges JSON, aber kein Objekt (ein Modell antwortet auch mal mit einer Liste). Alle
    Aufrufer fangen ValueError und fallen zurueck; das `.get` daneben wuerfe AttributeError
    glatt an ihnen vorbei — dieselbe gebrochene Zusage wie #190 ueber einen anderen Typ.
    Gemessen: `_glossary` starb mit AttributeError, eine Zeile ueber der Meldung
    'Glossar fehlt/ungültig'."""
    p = tmp_path / "g.json"
    p.write_text('["Mathias"]', encoding="utf-8")
    with pytest.raises(ValueError):
        correct._load(str(p))
    assert correct._valid_correction(str(p)) is False      # Rueckfall greift jetzt wirklich


def test_ziel_dialekt_verschluckt_den_unsicheren_namen_nicht(tmp_path, monkeypatch):
    """`paths.safe_name` wirft ValueError fuer unsichere Namen — eine Vertrauensgrenze, kein
    kaputter Dateiinhalt, und der #190-Rueckfall darf sie nicht verschlucken (gemessen: er
    tat es, die Funktion lieferte klaglos Defaults).

    Der Riegel liegt NICHT hier, sondern in `projekt.laden` (ueber `datei_sprache` eine Zeile
    vor dem try). Dieser Test misst die Zusage am Ende der Kette; rot wird er, wenn dort der
    Pfadbau zurueck in den try wandert."""
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    from webtool import projekt
    projekt.speichern("p", {"sprache": "auto"})
    with pytest.raises(ValueError):
        correct._ziel_dialekt("..", "x")


# ---- Sprecheranzahl aus projekt.json -> pyannote (#264) ----

def test_diarize_reicht_die_eingestellte_sprecherzahl_durch(project, monkeypatch):
    """Ohne Durchreichung ist das Eingabefeld ein toter Schalter. Gemessen an Marcus'
    Rhyathlon-Material: pyannote fand von sich aus 2 statt 4 bzw. 3 statt 5 Sprecher, und die
    Clustering-Parameter halfen nicht (threshold 0.60→0.50 identisch, Fb=0.3 sprengte eine
    5-Personen-Aufnahme auf 9 Cluster). Die vorgegebene Zahl ist die einzige Stellschraube,
    die trifft."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    from webtool import projekt
    gesehen = {}
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None:
                        gesehen.update(min=min_speakers, num=num_speakers) or _fake_turns())
    projekt.setze_datei("Demo", "S1", sprecher=5)
    assert correct.cmd_diarize("Demo") == 1
    assert gesehen["num"] == 5
    side = json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))
    assert side["sprecher"] == 5          # das Sidecar haelt fest, WOMIT es gerechnet wurde


def test_diarize_ohne_einstellung_bleibt_beim_alten_verhalten(project, monkeypatch):
    """Die Vorgabe darf sich nicht aendern: wer nichts eintraegt, bekommt exakt den Lauf von
    vorher (min_speakers=2, kein num_speakers). Sonst waere das hier eine stille
    Verhaltensaenderung fuer jedes bestehende Projekt."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    gesehen = {}
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None:
                        gesehen.update(min=min_speakers, num=num_speakers) or _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    assert gesehen == {"min": 2, "num": None}
    assert json.loads((t / "S1.diar.json").read_text(encoding="utf-8"))["sprecher"] is None


def test_geaenderte_sprecherzahl_erzwingt_neue_diarisierung(project, monkeypatch):
    """DIE Falle dieses Features. `cmd_diarize` ueberspringt ein Sidecar, das neuer ist als die
    Roh-JSON — und genau das ist es nach jedem Lauf. Ohne diese Pruefung traegt der Nutzer die
    Zahl ein, laesst neu korrigieren, und es passiert NICHTS: die alte Clusterung wird
    weiterverwendet, der Fehler bleibt, und nichts sagt es ihm. Ein toter Schalter mit
    Bestaetigungston."""
    _root, _t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    from webtool import projekt
    laeufe = {"n": 0}
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None:
                        laeufe.__setitem__("n", laeufe["n"] + 1) or _fake_turns())
    assert correct.cmd_diarize("Demo") == 1 and laeufe["n"] == 1
    assert correct.cmd_diarize("Demo") == 0 and laeufe["n"] == 1     # unveraendert -> Skip
    projekt.setze_datei("Demo", "S1", sprecher=4)
    assert correct.cmd_diarize("Demo") == 1 and laeufe["n"] == 2     # geaendert -> neu
    assert correct.cmd_diarize("Demo") == 0 and laeufe["n"] == 2     # jetzt wieder Skip
    projekt.setze_datei("Demo", "S1", sprecher=projekt.ERBEN)
    assert correct.cmd_diarize("Demo") == 1 and laeufe["n"] == 3     # zurueck auf auto -> neu


def test_scheiternde_diarisierung_laesst_kein_veraltetes_sidecar_zurueck(project, monkeypatch):
    """Was die Sidecar-Invalidierung NEU erlaubt hat (Reviewbefund, gemessen).

    Der Skip faellt jetzt auch bei Zahl-Ungleichheit aus — geschrieben wird das Sidecar aber
    nur bei ERFOLG. Wirft `diarize_file` (GPU-OOM, pyannote fehlt), blieb das ALTE Sidecar
    liegen, die Ungleichheit bestand fort, und JEDER weitere Lauf rechnete erneut: bei einem
    dauerhaften Fehler endlos, jedes Mal GPU-Minuten. Schlimmer als die Kosten war die Luege:
    `cmd_prep` webt danach weiter die ALTE Clusterung in die tagged.txt, waehrend das
    Protokoll „Korrektur ohne Cluster" behauptet — eine stille Falschzuordnung ausgerechnet
    fuer den Nutzer, der die Zahl gerade gesetzt hat. Vor diesem Feld war der Zustand
    unerreichbar (ein gueltiges Sidecar wurde nie erneut versucht).

    Geprueft werden BEIDE Folgen: dass die Datei weg ist (sonst luege `cmd_prep`) und dass ein
    zweiter Lauf nicht schon wieder rechnet — die zweite ist die eigentliche Zusicherung, die
    erste allein bekaeme man auch mit einem `atomic_write` am Ende hin."""
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    import webtool.diarize as diar
    from webtool import projekt
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1                    # Sidecar aus dem Auto-Lauf
    assert (t / "S1.diar.json").exists()

    laeufe = {"n": 0}
    def boom(audio, min_speakers=2, num_speakers=None, diagnose=None):
        laeufe["n"] += 1
        raise RuntimeError("CUDA out of memory")
    monkeypatch.setattr(diar, "diarize_file", boom)
    projekt.setze_datei("Demo", "S1", sprecher=4)
    assert correct.cmd_diarize("Demo") == 0 and laeufe["n"] == 1
    assert not (t / "S1.diar.json").exists()                   # sonst nutzt cmd_prep die ALTE Clusterung
    # ... und der naechste Lauf faengt nicht wieder von vorn an zu rechnen? Doch — aber jetzt
    # aus dem dokumentierten „kein Sidecar"-Zustand heraus, nicht aus einer Ungleichheit, die
    # sich selbst am Leben haelt. Der Unterschied zeigt sich, sobald die GPU wieder da ist:
    monkeypatch.setattr(diar, "diarize_file",
                        lambda audio, min_speakers=2, num_speakers=None, diagnose=None: _fake_turns())
    assert correct.cmd_diarize("Demo") == 1
    assert correct.cmd_diarize("Demo") == 0                    # konvergiert, kein Dauerlauf


def test_ask_llm_loggt_diagnose_bei_fehler(capsys, monkeypatch):
    monkeypatch.setattr(correct.llm, "use_api", lambda: True)
    def fake_complete(prompt, inputs, output):
        raise correct.llm.LLMError("HTTP 429: Rate limit reached")
    monkeypatch.setattr(correct.llm, "complete_to_file", fake_complete)
    correct._ask_llm("prompt", ["in.txt"], "out.json")
    out = capsys.readouterr().out
    assert "[diagnose] ratelimit\tAnfrage-Limit erreicht" in out


def test_main_meldet_konkrete_diagnose_beim_scheitern(project, capsys, monkeypatch):
    _root, t = project
    monkeypatch.setattr(correct.llm, "use_api", lambda: True)
    def fake_complete(prompt, inputs, output):
        raise correct.llm.LLMError("HTTP 402: Payment Required (insufficient_quota)")
    monkeypatch.setattr(correct.llm, "complete_to_file", fake_complete)
    with pytest.raises(SystemExit):
        correct.main(["run", "Demo", "--force"])
    out = capsys.readouterr().out
    assert "Guthaben aufgebraucht" in out
    assert "Bitte beim Anbieter aufladen" in out


def test_diarize_meldet_active_done_und_ueberspringt_geloeschte_dateien(project, capsys, monkeypatch):
    _root, t = project
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    # S2 anlegen
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")
    raw = {"language": "de", "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": "Hallo"}]}
    (t / "S2.json").write_text(json.dumps(raw), encoding="utf-8")

    from webtool import diarize as diar
    def fake_diarize(audio, min_speakers=2, num_speakers=None, diagnose=None):
        if "S1" in audio:
            # Waehrend S1 diarisiert wird, loescht Nutzer S2
            (t / "S2.json").unlink()
            (_root / "Demo" / "audio" / "S2.mp3").unlink()
        return [{"start": 0.0, "end": 1.0, "cluster": "SPEAKER_00"}]

    monkeypatch.setattr(diar, "diarize_file", fake_diarize)
    assert correct.cmd_diarize("Demo") == 1
    out = capsys.readouterr().out
    assert "[active] S1" in out
    assert "[done] S1" in out
    assert "[active] S2" not in out


def test_correct_run_meldet_active_done_und_ueberspringt_geloeschte_dateien(project, capsys, monkeypatch):
    _root, t = project
    monkeypatch.setattr(correct.llm, "use_api", lambda: True)
    monkeypatch.setattr(correct, "CLAUDE_PARALLEL", 1)
    # S2 anlegen
    (_root / "Demo" / "audio" / "S2.mp3").write_bytes(b"x")
    raw = {"language": "de", "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": "Hallo"}]}
    (t / "S2.json").write_text(json.dumps(raw), encoding="utf-8")
    (t / "S2.raw.txt").write_text("Hallo\n", encoding="utf-8")

    def fake_correct_file(project, b, gjson, context, verify, force, **kw):
        if b == "S1" and (t / "S2.json").exists():
            (t / "S2.json").unlink()
        (t / f"{b}.correction.json").write_text(json.dumps({
            "language": "de",
            "segments": [{"id": 0, "text": "Hallo korrigiert"}]
        }), encoding="utf-8")

    monkeypatch.setattr(correct, "_correct_file", fake_correct_file)
    monkeypatch.setattr(correct, "_glossary", lambda *a: "")

    correct.cmd_run("Demo", force=True)
    out = capsys.readouterr().out
    assert "[scope] S1\tS2" in out or "[scope] S2\tS1" in out
    # Die Zeile muss VOR der Arbeit stehen, nicht bloss irgendwo — darauf ruht die 409-Sperre
    # der Endpunkte: `jobs.betrifft` kann erst antworten, wenn der Bereich bekannt ist, und
    # bis dahin gilt der Lauf als allumfassend (`bases is None`). Ein blosses `in out` liess
    # genau diese Eigenschaft unbewacht — sie stand nur im Assert-Text (#375).
    zeilen = out.splitlines()
    i_scope = next(i for i, z in enumerate(zeilen) if z.startswith(jobs.SCOPE_PREFIX))
    i_arbeit = next(i for i, z in enumerate(zeilen) if z.startswith(jobs.ACTIVE_PREFIX))
    assert i_scope < i_arbeit, f"[scope] bei {i_scope}, erste Arbeit bei {i_arbeit}"
    assert "[active] S1" in out
    assert "[done] S1" in out
    assert "[active] S2" not in out
    assert (t / "S1.edit.json").exists()
    assert not (t / "S2.correction.json").exists()
    assert not (t / "S2.edit.json").exists()


def test_streaming_pipeline_hardware_sequential_and_ai_parallel(project, monkeypatch):
    """Verifiziert das Streaming-Pipelining:
    - Lokale Hardware-Schritte (Diarisierung + Prep) laufen streng sequenziell (max_hw <= 1).
    - Sobald eine Datei fertig diarisiert ist, startet ihr LLM-Aufruf sofort parallel zu
      den folgenden Dateien (max_ai > 1)."""
    import threading
    import time
    _root, t = project
    monkeypatch.setattr(correct.llm, "use_api", lambda: True)
    monkeypatch.setattr(correct, "CLAUDE_PARALLEL", 4)
    monkeypatch.setattr(correct, "diarize_enabled", lambda: True)

    # 3 Dateien anlegen
    for b in ("S1", "S2", "S3"):
        (_root / "Demo" / "audio" / f"{b}.mp3").write_bytes(b"x")
        raw = {"language": "de", "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": f"Text {b}"}]}
        (t / f"{b}.json").write_text(json.dumps(raw), encoding="utf-8")
        (t / f"{b}.raw.txt").write_text(f"Text {b}\n", encoding="utf-8")

    hw_active = 0
    hw_max = 0
    hw_lock = threading.Lock()

    ki_trafen = threading.Barrier(2, timeout=2)
    ki_getroffen = threading.Event()

    def fake_diarize(project, only_bases=None):
        nonlocal hw_active, hw_max
        with hw_lock:
            hw_active += 1
            if hw_active > hw_max:
                hw_max = hw_active
        time.sleep(0.05)
        with hw_lock:
            hw_active -= 1
        return 1

    real_prep_single = correct.prep_single

    def fake_prep_single(project, b):
        nonlocal hw_active, hw_max
        with hw_lock:
            hw_active += 1
            if hw_active > hw_max:
                hw_max = hw_active
        time.sleep(0.02)
        res = real_prep_single(project, b)
        with hw_lock:
            hw_active -= 1
        return res

    def fake_correct_file(project, b, gjson, context, verify, force, **kw):
        # #461: Überlappung ERZWUNGEN statt per Schlafzeiten erhofft (20-ms-Fenster,
        # s. Zwilling in test_transcribe.py). BrokenBarrierError beim dritten
        # Durchhänger ist geschluckt: das Urteil trägt ki_getroffen.
        try:
            ki_trafen.wait()
            ki_getroffen.set()
        except threading.BrokenBarrierError:
            pass
        (t / f"{b}.correction.json").write_text(json.dumps({
            "language": "de",
            "segments": [{"id": 0, "text": f"Text {b} korrigiert"}]
        }), encoding="utf-8")

    monkeypatch.setattr(correct, "cmd_diarize", fake_diarize)
    monkeypatch.setattr(correct, "prep_single", fake_prep_single)
    monkeypatch.setattr(correct, "_correct_file", fake_correct_file)
    monkeypatch.setattr(correct, "_glossary", lambda *a: "")

    done = correct.cmd_run("Demo", force=True)
    assert done == 3
    # Lokale Hardware-Schritte waren exklusiv serialisiert
    assert hw_max == 1
    # KI-Korrekturen liefen überlappend/parallel — ERZWUNGEN per Barrier (#461)
    assert ki_getroffen.is_set(), "die KI-Phasen muessen sich ueberlappen"






@pytest.mark.parametrize("apply_ergebnis, erwartet", [
    ("missing", False),     # nichts geschrieben -> echter Fehlschlag
    ("written", True),
    ("skipped", True),      # SCHUTZPFAD -> kein Fehlschlag
])
def test_correct_ai_single_liest_cmd_apply_und_nur_missing_ist_ein_fehler(
        monkeypatch, tmp_path, apply_ergebnis, erwartet):
    """#412 — `cmd_apply` hatte einen Rueckgabewert, und `correct_ai_single` warf ihn weg.

    `cmd_apply` liefert "missing", wenn `{base}.correction.json` oder `{base}.json` fehlt: es
    wurde **nichts geschrieben**. `correct_ai_single` meldete trotzdem True, `cmd_run` zaehlte
    die Datei als korrigiert, und das Protokoll schloss mit `run: fertig — N/N korrigiert` ueber
    eine Aufnahme, deren `edit.json` es nicht gibt. Die Oberflaeche fuehrte dieselbe Datei seit
    #407 als gescheitert — Protokoll und Leiste im Widerspruch.

    Die ZWEITE Richtung ist der teurere Teil dieses Tests, und sie ist der eigentliche Inhalt
    von #412: die naheliegende Behebung (`!= "written"` als Fehler) waere ein SCHADEN. Die drei
    "skipped"-Zweige sind die Schutzpfade dieses Repos — `human_edited=true`, `edit.json` nicht
    lesbar (#190), Handarbeit unter der Sperre entdeckt (#278). Sie heissen „deine Fassung
    bleibt stehen"; als Fehlschlag gemeldet wuerden aus genau den Waechtern gegen stillen
    Datenverlust rote Zeilen in der Bilanz. Ohne die "skipped"-Zeile hier waere dieser Fall
    unbewacht — und er ist der, den man nicht falsch haben darf.
    """
    # Nur die Env-Variable — `paths` hat KEIN modulweites `PROJEKTE`, nur `projekte_root()`,
    # das sie liest. Ein `setattr(paths, "PROJEKTE", …, raising=False)` legte das Attribut neu
    # an, niemand laese es, und `raising=False` verdeckte genau das.
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    # Siehe CLAUDE.md: ohne diese Zeile entscheidet die echte Einstellungsdatei des
    # Entwicklers ueber den KI-Anbieter.
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    (tdir / "A.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
    gerufen = []
    monkeypatch.setattr(correct, "_correct_file", lambda *a, **kw:
                        _dump(tdir / "A.correction.json", {"segments": [{"id": 0}]}))
    monkeypatch.setattr(correct, "_context", lambda *a: "")
    monkeypatch.setattr(correct, "cmd_apply",
                        lambda *a, **kw: (gerufen.append(a), apply_ergebnis)[1])

    assert correct.correct_ai_single("P", "A", force=True) is erwartet
    assert gerufen, "cmd_apply wurde gar nicht gerufen — der Test misst nichts"


def test_cmd_run_ueberlebt_ein_nicht_versucht(monkeypatch, tmp_path):
    """`cmd_run` zaehlt mit `sum(ex.map(one, …))` — ein `None` darin waere ein TypeError.

    Seit `correct_ai_single` drei Ausgaenge hat (`True`/`False`/`None`), normalisiert `one()`
    mit `bool(...)`. Im Normalfall kann `None` dort nicht ankommen: `one()` prueft Roh-JSON und
    `human_edited` selbst, sechs Zeilen vorher. Es bleibt ein TOCTOU-Fenster — die Datei
    verschwindet dazwischen —, und ohne die Normalisierung riesse dieser seltene Fall den
    GANZEN Lauf mit, statt eine Datei zu ueberspringen.

    Ohne diesen Test waere `bool(...)` ein Waechter, den keine Mutation rot bekommt.
    """
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    tdir = tmp_path / "P" / "transkripte"
    tdir.mkdir(parents=True)
    for b in ("A", "B"):
        (tdir / f"{b}.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
        (tdir / f"{b}.raw.txt").write_text("text", encoding="utf-8")
        (tdir / f"{b}.segments.txt").write_text("[0:00 - 0:01] text", encoding="utf-8")

    monkeypatch.setattr(correct, "_glossary", lambda *a: "")
    monkeypatch.setattr(correct, "_context", lambda *a: "")
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **kw: 0)
    monkeypatch.setattr(correct, "prep_single", lambda *a, **kw: True)
    monkeypatch.setattr(correct, "correct_ai_single", lambda *a, **kw: None)

    assert correct.cmd_run("P") == 0        # kein TypeError, und nichts faelschlich gezaehlt


# ── #444: die Aufnahme bleibt gesperrt, solange `correct run` sie anfasst ────────────────────
#
# Zwillinge der #418-Tests in `test_transcribe.py`, fuer den EIGENSTAENDIGEN Korrekturlauf.
# Zwei Dinge sind hier anders als dort, und beide entscheiden ueber die Aussagekraft:
#
# 1. Die Attrappen DRUCKEN die echten Zeilenformen. `_ki_projekt` faelscht `cmd_diarize` stumm
#    (#443: 15 Attrappen im Repo, genau EINE druckt echt) — eine stumme Attrappe nimmt genau
#    den Sensor weg, um den es geht, und daran ist #418 einmal vorbeigelaufen.
# 2. Gebucht wird durch das ECHTE `jobs.buche_aktive`. Die Regel im Test nachzubauen hiesse,
#    die Attrappe gegen die Attrappe zu pruefen.
#
# Und anders als im gestaffelten Lauf ist die Aufnahme hier auf `cmd_diarize`s vier STILLEN
# Ausstiegen ebenfalls frei: `[scope]` fuellt `bases`, nicht `active_bases`, und die Menge
# startet leer. Der zweite Test faehrt genau diesen Fall.


def _sperr_projekt(monkeypatch, tmp_path, name="Sperr", welche=("S1",), mit_audio=False,
                   mit_glossar=False):
    """Kleinstes Projekt, das `cmd_run` durchlaeuft — ohne Glossar- und Kontext-Aufruf.

    `mit_glossar=True` laesst das ECHTE `_glossary` laufen (#450) — dann faelscht der Test
    stattdessen `_ask_llm`, sonst ginge er in einen echten Anbieter-Aufruf."""
    monkeypatch.setenv("TRANSKRIBOR_PROJEKTE", str(tmp_path))
    monkeypatch.setenv("TRANSKRIBOR_SETTINGS", str(tmp_path / "settings.json"))
    tdir = tmp_path / name / "transkripte"
    tdir.mkdir(parents=True)
    if mit_audio:
        (tmp_path / name / "audio").mkdir(parents=True)
    for b in welche:
        (tdir / f"{b}.json").write_text(json.dumps(
            {"language": "de", "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": "hallo"}]}),
            encoding="utf-8")
        (tdir / f"{b}.raw.txt").write_text("hallo", encoding="utf-8")
        (tdir / f"{b}.segments.txt").write_text("[0:00 - 0:01] hallo", encoding="utf-8")
        if mit_audio:
            (tmp_path / name / "audio" / f"{b}.mp3").write_bytes(b"x")
    if not mit_glossar:
        monkeypatch.setattr(correct, "_glossary", lambda *a, **kw: "")
    monkeypatch.setattr(correct, "_context", lambda *a, **kw: "")
    return tdir


def _replay(zeilen, gesehen=None):
    """[(Zeile, Zustand von `active_bases` NACH ihr)] — durch die echte Buchungsregel.

    `gesehen` ist optional und wird nur durchgereicht: die zweite, nur wachsende Menge
    (#475). Wer sie mitgibt, uebt die Zulassungs-Haelfte gegen dieselbe ECHTE Druckfolge.
    """
    aktive, verlauf = {}, []
    for z in zeilen:
        jobs.buche_aktive(aktive, z, gesehen)
        verlauf.append((z, dict(aktive)))
    return verlauf


def _zeige(verlauf):
    return chr(10).join(f"{z!r} -> {sorted(a)}" for z, a in verlauf)


def test_run_sperrt_die_aufnahme_ueber_die_vorbereitung(monkeypatch, tmp_path, capsys):
    """`cmd_diarize`s `[done]` gab die Aufnahme frei, waehrend `prep_single` noch schrieb (#444).

    Bei `cmd_diarize` heisst `[done]` „dieser SCHRITT ist fertig"; `jobs.py` liest „der Lauf ist
    mit der Datei fertig" und verwirft sie aus `active_bases`. In dem Fenster kam
    `DELETE …/files/{base}` mit 200 durch, und die gerade geschriebene `.tagged.txt` blieb als
    Waise stehen. Die Markenzeile steht fuer genau diesen Schreibvorgang.
    """
    _sperr_projekt(monkeypatch, tmp_path)
    marke = "marke: prep schreibt S1.tagged.txt"

    def diarize_wie_echt(project, only_bases=None):
        for b in (only_bases or []):
            print(f"[active] {b}", flush=True)
            print(f"→ Diarisiere {b} …", flush=True)
            print(f"[done] {b}", flush=True)          # <- gibt frei, das ist der Defekt
        return len(only_bases or [])

    def prep_mit_marke(project, b, **kw):
        print(marke, flush=True)
        return True

    def korrektur_wie_echt(project, b, **kw):
        print(f"[active] {b}", flush=True)
        print(f"apply: {b} -> edit.json + md (1 Segmente)", flush=True)
        print(f"[done] {b}", flush=True)
        return True

    monkeypatch.setattr(correct, "cmd_diarize", diarize_wie_echt)
    monkeypatch.setattr(correct, "prep_single", prep_mit_marke)
    monkeypatch.setattr(correct, "correct_ai_single", korrektur_wie_echt)

    correct.cmd_run("Sperr")
    gesehen = set()
    verlauf = _replay(capsys.readouterr().out.splitlines(), gesehen)
    zeilen = [z for z, _ in verlauf]

    # Vorbedingung: die Diarisierung hat wirklich freigegeben. Ohne sie waere die Zusicherung
    # unten vacuous — dann haette nie jemand die Aufnahme aus der Menge geworfen.
    assert zeilen.index("[done] S1") < zeilen.index(marke), _zeige(verlauf)

    # #452-Waechter: das diarize-[done] darf die Buchung UEBERHAUPT nicht leeren — `one()`s
    # `[active]` steht seit dem Zaehler-Umbau VOR `cmd_diarize`, das Paar ist ineinander
    # geschachtelt. Vor #444/#452 war genau hier das Fenster von zwei benachbarten
    # Schreibvorgaengen (gemessen 0,00 s): Menge leer zwischen diarize-done und dem
    # Wiederbewaffnen. Ein `DELETE` in diesem Fenster sah die Aufnahme als frei.
    assert "S1" in verlauf[zeilen.index("[done] S1")][1], (
        "one()s [active] muss VOR cmd_diarize stehen — das diarize-[done] darf die Buchung "
        "nicht leeren (#452). " + _zeige(verlauf))

    # DIE ZUSICHERUNG: waehrend `prep_single` schreibt, gilt die Aufnahme als bearbeitet.
    assert "S1" in verlauf[zeilen.index(marke)][1], (
        "die Aufnahme ist waehrend der Vorbereitung frei — genau das Loch aus #444."
        + chr(10) + _zeige(verlauf))
    assert verlauf[-1][1] == {}, _zeige(verlauf)    # und am Ende ist sie es nicht mehr

    # Die ZWEITE Menge (#475) gegen dieselbe echte Druckfolge: `active_bases` ist am Ende
    # leer, `gesehen` gerade NICHT — sonst haette die Aufnahme nach dem Lauf keine Zulassung
    # mehr und ihr Urteil fiele aus der Anzeige. Die beiden Zeilen nebeneinander sind der
    # Unterschied zwischen den zwei Mengen, an derselben Stelle gemessen.
    assert "S1" in gesehen, sorted(gesehen)


def test_run_gibt_die_aufnahme_frei_wenn_die_korrektur_sich_nie_meldet(monkeypatch, tmp_path,
                                                                      capsys):
    """Das `[done]` im `finally` ist UNBEDINGT — sonst bliebe die Sperre bis Jobende stehen.

    Gefahren auf einem der vier STILLEN Ausstiege von `cmd_diarize` (hier: Kill-Switch bzw.
    wiederverwendetes Sidecar — die Attrappe druckt nichts). Anders als im gestaffelten Lauf
    ist die Aufnahme dort NICHT schon eingetragen: `[scope]` fuellt `bases`, nicht
    `active_bases` (`jobs.py`), und die Menge startet leer. Das `[active]` aus dem Fix ist hier
    also die ERSTE Eintragung — und dann muss auch jemand wieder aufraeumen.

    `correct_ai_single` tut das auf ihren zwei Schutz-Ausstiegen (Roh-JSON weg, `human_edited`)
    gerade NICHT: beide liegen vor ihrem eigenen `[active]` und drucken nichts. Ohne das
    `finally` haenge die Aufnahme bis Jobende in `active_bases` — Loeschen dauerhaft 409,
    ausgerechnet dort, wo gar nichts mehr an ihr arbeitet.
    """
    _sperr_projekt(monkeypatch, tmp_path)

    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **kw: 0)      # stiller Ausstieg
    monkeypatch.setattr(correct, "prep_single", lambda *a, **kw: True)
    monkeypatch.setattr(correct, "correct_ai_single", lambda *a, **kw: None)   # meldet nichts

    correct.cmd_run("Sperr")
    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]

    # Vorbedingung: der Lauf hat die Aufnahme ueberhaupt eingetragen. Ohne sie waere die leere
    # Menge unten kein Freigeben, sondern ein „war nie drin" — dieselbe Zusicherung ohne Sensor.
    assert "[active] S1" in zeilen, _zeige(verlauf)
    assert zeilen.count("[done] S1") == 1, (
        "genau EIN [done] erwartet: die Korrektur-Attrappe meldet sich nicht, es kann nur aus "
        "dem finally kommen." + chr(10) + _zeige(verlauf))
    assert verlauf[-1][1] == {}, (
        "die Aufnahme bleibt bis Jobende gesperrt, obwohl niemand mehr an ihr arbeitet."
        + chr(10) + _zeige(verlauf))


def test_run_gibt_die_aufnahme_frei_wenn_die_vorbereitung_wirft(monkeypatch, tmp_path, capsys):
    """Die Antwort auf „was erlaubt die Reparatur NEU?" — und sie kam vom Kalt-Review.

    Der historische Anlass: `prep_single` fing bis zum 17.09.2026 nur `(OSError, ValueError)`,
    und eine Roh-JSON, die als Objekt parst aber falsche Typen traegt (`{"segments": "kaputt"}`),
    warf `AttributeError` glatt hindurch. Dieser Fall ist dort inzwischen gefangen; der Test
    faelscht `prep_single` deshalb und prueft, was er immer geprueft hat — die BUCHFUEHRUNG bei
    einem Wurf, den es weiterhin geben kann (`OverflowError`, `RecursionError`, `cmd_diarize`).
    Lag das `try` erst HINTER dem Hardware-Block, stand das
    `[active]` aus dem Fix schon im Protokoll, das `finally` lief aber nie: die Aufnahme blieb
    bis Jobende in `active_bases`, Loeschen antwortete dauerhaft 409, obwohl nichts mehr an ihr
    arbeitete. Und „bis Jobende" ist nicht „gleich" — `ex.map` hat alle Aufgaben eingereiht.

    Den Zustand gab es auf `41e40a3` NICHT: dort druckt `one()` gar kein `[active]`, es kann
    also auch nichts haengenbleiben. Reproduziert, A/B am echten `cmd_run` mit einer echten
    kaputten Roh-JSON: mit dem Fix ohne Riegel `{'S1'}`, auf `41e40a3` `set()`.
    """
    _sperr_projekt(monkeypatch, tmp_path)

    def prep_wirft(project, b, **kw):
        # Genau die Form, die `tag_uncertain_segments` bei `"segments": "kaputt"` wirft.
        raise AttributeError("'str' object has no attribute 'get'")

    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **kw: 0)
    monkeypatch.setattr(correct, "prep_single", prep_wirft)
    monkeypatch.setattr(correct, "correct_ai_single", lambda *a, **kw: True)

    with pytest.raises(AttributeError):
        correct.cmd_run("Sperr")
    verlauf = _replay(capsys.readouterr().out.splitlines())

    # Vorbedingung: der Lauf hat die Aufnahme eingetragen — sonst waere unten nichts freizugeben
    # und die Zusicherung eine Aussage ueber einen Zustand, den es gar nicht gibt.
    assert "[active] S1" in [z for z, _ in verlauf], _zeige(verlauf)
    assert verlauf[-1][1] == {}, (
        "die Vorbereitung ist geflogen und die Aufnahme bleibt gesperrt — der Weg, den erst die "
        "Reparatur aufgemacht hat." + chr(10) + _zeige(verlauf))


def test_run_meldet_nichts_wenn_die_aufnahme_vor_dem_lock_verschwindet(monkeypatch, tmp_path,
                                                                      capsys):
    """Die ZWEITE Haelfte des `if gemeldet:` — ohne diesen Test ist der Riegel Dekoration.

    Gemessen vom gegnerischen Review an genau diesem Stand: `if gemeldet:` ersatzlos entfernt
    (also IMMER drucken) ⇒ **alle 109 Tests blieben gruen**. Die Zusicherung stand im
    Kommentar, ihre Pruefung nirgends.

    Es gibt genau EINEN Ausgang, an dem `gemeldet` False bleibt und das `finally` trotzdem
    laeuft: die TOCTOU-Pruefung IM `with`. Die Aufnahme verschwindet, waehrend wir auf den
    Hardware-Lock warten — `remove_base` hat sie beim Loeschen laengst aus `active_bases`
    geworfen, und ein `[done]` waere hier eine unpaarige Zeile ueber eine Aufnahme, die dieser
    Lauf nie eingetragen hat.

    Hergestellt wird der Ausgang ueber den Lock selbst, nicht ueber ein Rennen zweier Faeden:
    das Loeschen faellt per Konstruktion zwischen die beiden `os.path.exists`-Pruefungen,
    dazwischen liegt im Original nichts anderes als das Warten auf den Lock.
    """
    tdir = _sperr_projekt(monkeypatch, tmp_path)

    class LockDerDazwischenLoescht:
        """`with`-Ersatz fuer `_hardware_lock`: das Loeschen kommt an, waehrend wir warten."""

        def __enter__(self):
            os.remove(os.path.join(tdir, "S1.json"))

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(correct, "_hardware_lock", LockDerDazwischenLoescht())
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **kw: 0)      # darf nie drankommen
    monkeypatch.setattr(correct, "prep_single", lambda *a, **kw: True)   # dito
    monkeypatch.setattr(correct, "correct_ai_single", lambda *a, **kw: True)

    assert correct.cmd_run("Sperr") == 0
    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]

    # Vorbedingungen: der Lauf ist ueberhaupt bis in `one()` gekommen UND hat den Ausgang VOR
    # dem `[active]` genommen. Ohne beide waere die Zusicherung unten eine Aussage ueber nichts.
    assert "[scope] S1" in zeilen, _zeige(verlauf)
    assert "[active] S1" not in zeilen, _zeige(verlauf)

    assert zeilen.count("[done] S1") == 0, (
        "unpaariges [done] fuer eine Aufnahme, die dieser Lauf nie eingetragen hat."
        + chr(10) + _zeige(verlauf))


def test_diarize_meldet_sich_bevor_es_das_alte_sidecar_loescht(monkeypatch, tmp_path, capsys):
    """Das zweite Fenster derselben Klasse: `cmd_diarize` schrieb vor seinem eigenen `[active]`.

    Zwischen der Audio-Pruefung und der alten Stelle des `[active]` liegt `os.remove(dpath)` —
    das ueberholte Sidecar geht dort weg (#264), und die Diarisierung schreibt danach ein neues.
    Faellt ein `DELETE` in dieses Fenster, entsteht eine verwaiste `.diar.json`: dieselbe Waise
    wie beim Fenster oben, nur mit anderem Suffix.

    Der Sensor MUSS am `os.remove` haengen, nicht an `_load`: eine Marke davor bliebe gruen,
    wenn jemand das `[active]` spaeter wieder zwischen Laden und Loeschen schoebe.
    """
    monkeypatch.setenv("TRANSKRIBOR_DIARIZE", "1")
    tdir = _sperr_projekt(monkeypatch, tmp_path, mit_audio=True)
    from webtool import diarize as _diar

    # Vorbedingung fuer den Loeschzweig: das Sidecar ist AELTER als die Roh-JSON, der
    # Wiederverwendungs-Skip greift also nicht (`mtime(dpath) >= mtime(raw_json)`).
    dpath = tdir / "S1.diar.json"
    dpath.write_text(json.dumps({"base": "S1", "turns": [], "segments": []}), encoding="utf-8")
    alt = os.path.getmtime(tdir / "S1.json") - 60
    os.utime(dpath, (alt, alt))

    echt_remove = os.remove
    marke = "marke: os.remove(S1.diar.json)"

    def remove_mit_marke(pfad, *a, **kw):
        if str(pfad).endswith(".diar.json"):
            print(marke, flush=True)
        return echt_remove(pfad, *a, **kw)

    monkeypatch.setattr(correct.os, "remove", remove_mit_marke)
    monkeypatch.setattr(_diar, "diarize_file",
                        lambda *a, **kw: [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}])
    monkeypatch.setattr(_diar, "assign_clusters", lambda raw, turns: {0: "Sprecher 1"})

    correct.cmd_diarize("Sperr", ["S1"])
    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]

    # Vorbedingung: der Loeschzweig wurde wirklich betreten — sonst misst der Test nichts.
    assert marke in zeilen, _zeige(verlauf)

    assert "S1" in verlauf[zeilen.index(marke)][1], (
        "cmd_diarize loescht das alte Sidecar, bevor es die Aufnahme als bearbeitet meldet."
        + chr(10) + _zeige(verlauf))
    assert verlauf[-1][1] == {}, _zeige(verlauf)    # `[active]`/`[done]` bleiben gepaart


# --- #450: die Klammer um den Glossar-Schritt -----------------------------------------------
# Eigener Block, weil hier eine ANDERE Menge gesperrt wird als im Rest der Datei: `_glossary`
# liest korpusweit (`bases(project)`), nicht den Umfang des Laufs. Genau deshalb fahren die
# Tests einen EINZELDATEI-Lauf — bei einem Projektlauf sind beide Mengen dieselben, und der
# Unterschied, um den es geht, waere unbeobachtbar.


def _glossar_projekt(monkeypatch, tmp_path):
    """Zwei Aufnahmen, ECHTES `_glossary`, gefaelschte Pipeline dahinter."""
    tdir = _sperr_projekt(monkeypatch, tmp_path, welche=("A_fremd", "B_lauf"), mit_glossar=True)
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a, **kw: 0)
    monkeypatch.setattr(correct, "prep_single", lambda *a, **kw: True)

    def korrektur_wie_echt(project, b, **kw):
        print(f"[active] {b}", flush=True)
        print(f"[done] {b}", flush=True)
        return True

    monkeypatch.setattr(correct, "correct_ai_single", korrektur_wie_echt)
    return tdir


def test_glossar_sperrt_alle_gelesenen_aufnahmen(monkeypatch, tmp_path, capsys):
    """Waehrend das Glossar liest, ist JEDE gelesene Aufnahme gesperrt — auch die fremde (#450).

    `_glossary` liest die `.raw.txt` des ganzen Korpus; `llm._with_files` haelt dabei je einen
    Griff offen. Ohne Marken ist `active_bases` leer (`[scope]` fuellt `bases`), `DELETE
    …/files/{base}` kommt mit `active_only=True` durch und stirbt in `app._datei_weg` am
    `PermissionError` — halb geloescht. Am echten Pfad gemessen: vorher 500 + Waise, jetzt 409.
    """
    _glossar_projekt(monkeypatch, tmp_path)
    marke = "marke: _ask_llm liest die .raw.txt"

    def ask_llm_mit_marke(prompt, inputs, output):
        print(marke, flush=True)
        with open(output, "w", encoding="utf-8") as fh:
            json.dump({"proper_nouns": [], "likely_corrections": []}, fh)

    monkeypatch.setattr(correct, "_ask_llm", ask_llm_mit_marke)

    correct.cmd_run("Sperr", "B_lauf")                    # EINZELDATEI-Lauf
    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]

    # Vorbedingung: der Lauf meldet als Wirkungsbereich NUR die eine Datei. Ohne sie waere die
    # Zusicherung unten auch dann erfuellt, wenn die Klammer bloss dem Umfang folgte — der
    # Unterschied ist die getroffene Entscheidung.
    assert "[scope] B_lauf" in zeilen, _zeige(verlauf)
    assert marke in zeilen, _zeige(verlauf)

    assert set(verlauf[zeilen.index(marke)][1]) == {"A_fremd", "B_lauf"}, (
        "die fremde Aufnahme wird gelesen, gilt aber als frei — genau das Loch aus #450."
        + chr(10) + _zeige(verlauf))
    assert verlauf[-1][1] == {}, _zeige(verlauf)       # und am Ende ist nichts mehr gesperrt


def test_glossar_os_fehler_ueberspringt_glossar_und_laeuft_weiter(monkeypatch, tmp_path, capsys):
    """#455: Ein OS-Fehler aus dem Glossar-Schreibweg (atomic_write — volle Platte, gesperrtes
    Verzeichnis) nimmt denselben Rueckfall wie der Anbieter-Fehler: Warnzeile, ohne gemeinsames
    Glossar weiter — statt den GANZEN Lauf abzubrechen (Entscheidung Marcus 09-09, Option 1).

    Das `[done]` steht im `finally` — die #444-Lehre gilt auch fuer diesen Ausgang: ohne es
    blieben BEIDE Aufnahmen bis Jobende gesperrt (Loeschen dauerhaft 409). Die Attrappe wirft
    fuer JEDEN _ask_llm-Aufruf; Datei-Korrekturen laufen hier ueber die gefaelschte
    correct_ai_single, der Wurf trifft also nur das Glossar.
    """
    _glossar_projekt(monkeypatch, tmp_path)

    def ask_llm_wirft(prompt, inputs, output):
        raise OSError("Platte voll")

    monkeypatch.setattr(correct, "_ask_llm", ask_llm_wirft)

    correct.cmd_run("Sperr", "B_lauf")  # wirft NICHT mehr — der Lauf ueberlebt (#455)
    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]

    assert "[active] A_fremd" in zeilen, _zeige(verlauf)  # Vorbedingung: gesperrt wurde ueberhaupt
    assert any(z.startswith("⚠ Glossar-Fehler (OSError)") for z in zeilen), _zeige(verlauf)
    # Weiterlauf bezeugt, nicht nur Nicht-Werfen: die ZAEHLERHALTIGE Endbilanz (Vorlage
    # test_correct.py::test_cmd_run_fixiert_seinen_bereich_beim_start) — der Praefix allein griffe auch fuer 0/1, ein Lauf, der die
    # Datei-Korrekturen ueberspringt, bliebe gruen. done=1 erfordert den True-Rueckruf
    # der gefaelschten correct_ai_single (Gegner-Review F1).
    assert "run: fertig — 1/1 Datei(en) korrigiert" in zeilen, _zeige(verlauf)
    assert verlauf[-1][1] == {}, (
        "der Glossar-Ausgang laesst die Aufnahmen gesperrt zurueck."
        + chr(10) + _zeige(verlauf))


def test_glossar_sperrt_nicht_wenn_es_wiederverwendet_wird(monkeypatch, tmp_path, capsys):
    """Negativkontrolle: der Wiederverwendungs-Zweig liest keine `.raw.txt`, nur `getmtime`.

    Eine Klammer um die ganze Funktion statt um den einen Zweig waere eine Sperre ohne Grund —
    und eine Daueralarm-Sperre ist derselbe Schaden von der anderen Seite.
    """
    tdir = _glossar_projekt(monkeypatch, tmp_path)
    gpath = tdir / "_glossar.json"
    gpath.write_text(json.dumps({
        "proper_nouns": [], "likely_corrections": [],
        "_source_snapshot": _glossary_cache_metadata(tdir),
    }), encoding="utf-8")
    neuer = max(os.path.getmtime(str(tdir / (b + ".raw.txt")))
                for b in ("A_fremd", "B_lauf")) + 10
    os.utime(str(gpath), (neuer, neuer))                  # deterministisch neuer als jede raw

    def ask_llm_verboten(*a, **kw):
        raise AssertionError("Glossar neu gebaut, obwohl es frisch ist — Test misst nichts")

    monkeypatch.setattr(correct, "_ask_llm", ask_llm_verboten)

    correct.cmd_run("Sperr", "B_lauf")
    zeilen = [z for z, _ in _replay(capsys.readouterr().out.splitlines())]

    assert any("nutze vorhandenes _glossar.json" in z for z in zeilen), zeilen  # Vorbedingung
    assert "[active] A_fremd" not in zeilen, (
        "ohne Lesevorgang gibt es nichts zu sperren." + chr(10) + chr(10).join(zeilen))


def test_glossar_sperrt_waehrend_die_datei_wirklich_gelesen_wird(monkeypatch, tmp_path, capsys):
    """Der Sensor am ECHTEN Lesevorgang — die offene Zeile aus dem Bot-Review zu PR #456.

    Der Test weiter oben nagelt die Klammer um `_ask_llm` fest, nicht um das LESEN. Zieht ein
    Umbau die `.raw.txt` vor das `[active]` (Inhalte vorab laden), bliebe er gruen, obwohl die
    Luecke aus #450 zurueck waere. GEMESSEN: die naheliegende Loesung — die Attrappe die
    `inputs` lesen zu lassen — aendert daran NICHTS, denn was die Attrappe oeffnet, ist eine
    Handlung des TESTS, keine Beobachtung der Produktion (Loch eingebaut, Test mit und ohne
    Vorschlag je gruen).

    Deshalb laeuft hier das ECHTE `_ask_llm`: gefaelscht wird eine Ebene tiefer (`llm.complete`),
    damit `llm._with_files` die Dateien wirklich oeffnet. Jedes Oeffnen einer `.raw.txt` faellt
    als Marke ins Protokoll, und `jobs.buche_aktive` sagt, ob die Aufnahme in genau dem Moment
    gesperrt war.
    """
    import builtins
    from webtool import llm as _llm

    _glossar_projekt(monkeypatch, tmp_path)
    monkeypatch.setattr(_llm, "use_api", lambda: True)
    monkeypatch.setattr(_llm, "complete",
                        lambda *a, **kw: '{"proper_nouns": [], "likely_corrections": []}')

    echt_open = builtins.open

    def open_mit_marke(datei, *a, **kw):
        # Die Marke faellt NACH dem erfolgreichen `open` — vorher gedruckt behauptete sie einen
        # Griff, den es bei einem Fehlschlag nie gab. Der GRIFF ist das Ereignis, auf das es
        # ankommt (er ist es, der auf Windows Umbenennen und Loeschen verweigert), nicht ein
        # spaeteres `read()`.
        fh = echt_open(datei, *a, **kw)
        name = os.path.basename(str(datei))
        if name.endswith(".raw.txt"):
            print(f"marke: liest {name[:-len('.raw.txt')]}", flush=True)
        return fh

    monkeypatch.setattr(builtins, "open", open_mit_marke)
    correct.cmd_run("Sperr", "B_lauf")                     # EINZELDATEI-Lauf
    monkeypatch.setattr(builtins, "open", echt_open)       # vor capsys wieder echt

    verlauf = _replay(capsys.readouterr().out.splitlines())
    zeilen = [z for z, _ in verlauf]
    marken = [i for i, z in enumerate(zeilen) if z.startswith("marke: liest ")]

    # Vorbedingung: es wurde wirklich gelesen — und zwar BEIDE Aufnahmen. `len(marken) >= 2`
    # waere auch erfuellt, wenn `B_lauf.raw.txt` zweimal geoeffnet wird und `A_fremd` nie, also
    # genau dann, wenn der korpusweite Lesevorgang kaputt ist, um den es hier geht. Gefragt ist
    # die MENGE, nicht die Anzahl (Bot-Befund an #460).
    gelesen = {zeilen[i][len("marke: liest "):] for i in marken}
    assert gelesen == {"A_fremd", "B_lauf"}, f"gelesen: {gelesen}, Zeilen: {zeilen}"

    for i in marken:
        base = zeilen[i][len("marke: liest "):]
        assert base in verlauf[i][1], (
            f"{base} wird in diesem Moment GELESEN, gilt aber als frei."
            + chr(10) + _zeige(verlauf))
    assert verlauf[-1][1] == {}, _zeige(verlauf)


def test_korrekturbilanz_bleibt_am_laufende(monkeypatch, tmp_path, capsys):
    tdir = _sperr_projekt(monkeypatch, tmp_path, welche=("A", "B", "C", "D"))
    (tdir / "C.edit.json").write_text('{"human_edited": true}', encoding="utf-8")
    monkeypatch.setattr(correct, "cmd_diarize", lambda *a: None)
    monkeypatch.setattr(correct, "_valid_correction", lambda *a: True)
    monkeypatch.setattr(correct, "_recording_evidence", lambda *a, **kw: "")

    def antwort(prompt, inputs, output):
        if str(output).endswith("A.correction.json"):
            raise RuntimeError("Testfehler")
        paths.atomic_write(output, '{"segments": []}')

    monkeypatch.setattr(correct, "_ask_llm", antwort)
    monkeypatch.setattr(correct, "cmd_apply", lambda p, b, **kw: "skipped" if b == "D" else "written")
    correct.cmd_run("Sperr", verify=False)
    zeilen = capsys.readouterr().out.splitlines()
    bilanz = [json.loads(z.removeprefix("[correction-results] ")) for z in zeilen[-3:]
              if z.startswith("[correction-results] ")]
    assert bilanz == [{"A": "failed", "B": "done", "C": "skipped", "D": "skipped"}]
