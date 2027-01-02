import { describe, it, expect } from 'vitest'
import fs from 'node:fs'
import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseJobPhases } from './src/lib/jobPhases'

// ─────────────────────────────────────────────────────────────────────────────────────────
// Der Vertrag zwischen den gedruckten Statuszeilen der Laufskripte und ihrem Parser (#375).
//
// ~25 Regexe in jobPhases.ts spiegeln ~110 Meldungsformen in sechs Python-Dateien, und nichts
// hielt die beiden Seiten zusammen: wer eine Druckzeile aendert oder eine neue einfuehrt,
// bekam keinen Fehler — die Datei blieb in der Oberflaeche einfach im falschen Zustand stehen.
// Vier solche Luecken hat eine Gegenueberstellung von Hand gefunden (#374), eine fuenfte diese
// Datei beim Bau (`skip (Audio nicht mehr vorhanden)`, seit dem gestaffelten Lauf die einzige
// skip-Form, die transcribe.py ueberhaupt noch druckt).
//
// Die Formen werden hier GEERNTET, nicht abgetippt. Das ist der Kern: handgetippte Fixtures
// bestaetigen genau die Annahme, die man beim Schreiben hatte — sie koennen nicht auffallen
// lassen, dass eine fuenfte Form existiert. Die Beispielzeilen sind von Hand geschrieben, aber
// an ihre geerntete Form gebunden (dritter Test unten): aendert sich der f-String, wird das
// Beispiel rot statt still falsch.
//
// WARUM DIESE DATEI IM FRONTEND-STAMM LIEGT und nicht unter `src/`: sie liest die
// Python-Quellen ueber `node:fs`, und `tsconfig.app.json` fuehrt bewusst `"types":
// ["vite/client"]` — App-Code soll keine node-APIs importieren koennen.
// Seit #554 wird sie trotzdem typgeprueft — ueber ein DRITTES Projekt,
// `tsconfig.vertrag.json`, das `tsconfig.json` referenziert und `npm run build` (`tsc -b`)
// mitfaehrt. Bis dahin stand hier „Preis, benannt statt verschwiegen: diese Datei wird von
// `npm run build` NICHT typgeprueft"; das war richtig und ist es nicht mehr.
// `rollbalken.test.ts` liegt zwar auch hier, ist aber KEIN Praezedenzfall, sondern der
// Gegenfall: es steht in `tsconfig.node.json`s `include` — weil es nichts aus `src/`
// importiert. Diese Datei tut das (`parseJobPhases`), und sie dorthin aufzunehmen zoege
// `src/lib/jobPhases.ts` samt `./types` in das node-Projekt (TS2835, nachgemessen). Genau
// deshalb ein eigenes Projekt mit `moduleResolution: "bundler"` statt eines Eintrags dort.
//
// SIE GEHT SEIT #408 IN BEIDE RICHTUNGEN. Von der Druckseite zum Parser (erster Test) UND
// zurueck (`parserMuster`): jeder Regex-Zweig muss noch eine lebende Druckform haben. Die
// zweite Richtung fehlte, und die Luecke war keine theoretische — `skip (vorhanden)` verlor
// sein print() in 10098e4, der Zweig lebte bis #408 weiter und trug Fixtures, die eine
// Wirklichkeit beschrieben, die es nicht mehr gab. Eine Liste der Zweige von Hand braucht es
// dafuer nicht: sie werden aus dem Quelltext geerntet, wie die Formen auf der Python-Seite.
//
// DREI GRENZEN, die diese Datei NICHT deckt:
// (1) Geerntet wird, was in QUELLEN steht — seit #409 die drei Laufskripte PLUS
//     `ytdlp_update.py`, `sperre.py` und `whispercpp.py`. Draussen bleiben `paths.py`,
//     `projekt.py` und `settings.py`; die Begruendung steht bei QUELLEN. Der Waechter unten
//     sagt "jede gedruckte Form", und gemeint ist "jede aus QUELLEN".
// (2) Die Beispielzeilen setzen je Platzhalter EINEN Wert ein. Wo der Platzhalter gebunden
//     ist, ist das vollstaendig; wo fremder Text steht (Ausnahmemeldungen, Basisnamen), ist
//     es eine Stichprobe — sowohl fuer die Wirkungslosigkeit als auch fuer die Frage, ob der
//     Toast die Zeile zeigt. Seit #432 ist die teuerste Dimension gesondert: der
//     PROJEKTNAME (reservierte Altprojekt-Namen, eigener Test). Ausnahmetext und Basisnamen
//     bleiben Stichprobe.
// (3) Der Regex-Scanner liest an einer Umschreibung vorbei (#366): wer die Muster in eine
//     Tabelle legt oder per `new RegExp` baut, faellt nicht auf. Dagegen steht nur die
//     Untergrenze von 20 Mustern.
// ─────────────────────────────────────────────────────────────────────────────────────────

const HIER = path.dirname(fileURLToPath(import.meta.url))
const WURZEL = path.resolve(HIER, '..', '..')
// Die drei Laufskripte PLUS die drei Module, die nachweislich in einen Job-Strom schreiben:
// `ytdlp_update.py` erreicht den fetch-Job ueber `fetch.py` (`ytdlp_update.automatisch`),
// `sperre.py` den correct-Job ueber `cmd_apply` (`sperre.datei`), und `whispercpp.py` den
// transcribe-Job auf Apple Silicon — `transcribe._transkribiere_datei` ruft `whispercpp.transkribiere(…)`
// OHNE `onLine`, womit dessen `sag` auf sein Default `print` faellt. Vorher standen hier nur
// die drei Laufskripte, waehrend der Waechter unten „jede gedruckte Form" behauptete (#409).
//
// `ruf` ist der EMITTER der Datei, nicht immer `print(`: in `whispercpp.py` heisst er `sag`,
// und die beiden `print(` darin sind dessen Default-SENKE (`lambda z: print(z, …)`), keine
// Meldungsform. Seit #432 steht whispercpp.py ZWEIMAL in QUELLEN — `sag(` fuer die
// Meldungsformen und `print(` fuer alles, was kuenftig direkt gedruckt wird; die Senke ist
// die einzige Ausnahme (`senke`), und sie ist SELBSTUEBERWACHEND: wird die Senkenzeile
// umgebaut oder der Matcher daneben, faellt die Zeile in die Ernte, `ersteZeichenkette`
// sieht mit `print(` kein Anfuehrungszeichen (erstes Argument ist `z`) ⇒ UNLESBAR ⇒ Test rot.
// Der Ausnahme kann nicht still verfallen — genau die Tuer, die #432 hier offen fand.
//
// NICHT aufgenommen: `paths.py`, `projekt.py`, `settings.py`. Sie schreiben auch AUSSERHALB
// von Jobs (Pfad- und Einstellungsmodule laufen im Server), ihre Formen haetten mit der
// Statusanzeige nichts zu tun, und jede Aenderung dort machte diesen Test rot. Die Grenze ist
// damit eine HANDentscheidung — genau das, was diese Datei sonst vermeidet. Was sie deckt,
// deckt seit #422 der vierte Test: eine Form, die versehentlich an einem Muster haengenbleibt,
// faellt dort auf, statt nur hier gezaehlt zu werden.
// Die Default-SENKE von `sag` in whispercpp.py: der `onLine or`-Rueckfall. Eine Meldungsform
// enthaelt diese Zeichen nie; die Senke ist per Definition der Fallback des Emitters. Zeilen,
// die hierauf passen, werden NUR im `print(`-Eintrag derselben Datei uebersprungen.
// RANDFALL, benannt statt verschwiegen (Review zu #432): die Selbstueberwachung gilt in der
// gefaehrlichen Richtung — verliert der Matcher die Senke, schlaegt UNLESBAR. Verliert die
// SENKE ihr `print(` (etwa `sag = onLine or _schreibe`), altert der Matcher STILL — dann
// aber harmlos, weil nichts mehr da ist, das er ueberspringen muesste.
const SENKE = /onLine or \(?lambda/

const QUELLEN: { datei: string; ruf: string; senke?: RegExp }[] = [
  { datei: 'transcribe.py', ruf: 'print(' },
  { datei: 'webtool/correct.py', ruf: 'print(' },
  { datei: 'webtool/fetch.py', ruf: 'print(' },
  { datei: 'webtool/ytdlp_update.py', ruf: 'print(' },
  { datei: 'webtool/sperre.py', ruf: 'print(' },
  { datei: 'webtool/whispercpp.py', ruf: 'sag(' },
  { datei: 'webtool/whispercpp.py', ruf: 'print(', senke: SENKE },
]

/** Die erste Zeichenkette eines `ruf(...)` — f-String oder normal, so wie sie im Quelltext
 *  steht. `ruf` ist der Emitter der Quelle (`print(`, in whispercpp.py `sag(`).
 *  Exportiert fuer den Ernter-Test (#410): der UNLESBAR-Zweig hat sonst keinen Sensor. */
export function ersteZeichenkette(zeile: string, ruf = 'print('): string | null {
  const i = zeile.indexOf(ruf)
  if (i < 0) return null
  let j = i + ruf.length
  while (j < zeile.length && (zeile[j] === ' ' || zeile[j] === 'f')) j++
  const q = zeile[j]
  if (q !== '"' && q !== "'") return null
  const raus: string[] = []
  for (j++; j < zeile.length; j++) {
    if (zeile[j] === '\\' && j + 1 < zeile.length) { raus.push(zeile.slice(j, j + 2)); j++; continue }
    if (zeile[j] === q) return raus.join('')
    raus.push(zeile[j])
  }
  return null
}

// Was `ersteZeichenkette` nicht lesen kann, bekommt DIESE Signatur — sie steht bewusst nicht im
// INVENTAR, der Gleichheitstest wird also rot. Ohne sie waere ein `print(meldung)` oder ein
// `print(` mit der Zeichenkette in der naechsten Zeile eine Form, die der Ernter still
// ueberspringt: Test gruen, Form unklassifiziert — genau das Loch, gegen das diese Datei gebaut
// ist. Die Form gibt es im Repo (`webtool/whispercpp.py`: `lambda z: print(z, …)`) — seit #432
// sogar in einer QUELLE, aber als SENKE uebersprungen: gerade deshalb schlaegt sie KEINEN
// Sentinel an, und der Ernter-Test unten pinnt genau diese Unterscheidung. Preis, benannt: ein
// `print(` in einem Kommentar loest jetzt
// Fehlalarm aus — die umgekehrte Fehlbarkeit steckt ohnehin schon drin (ein `print("x")` in
// einem Kommentar WIRD geerntet).
const UNLESBAR = '<<print( ohne lesbare Zeichenkette>>'

/** Die Formen EINER Datei, in eine bestehende Karte hinein.
 *  Signatur = Literal mit allen Platzhaltern auf `{}` normalisiert -> stabil gegen Umbenennungen.
 *
 *  HERAUSGELOEST, damit der UNLESBAR-Zweig einen Sensor bekommt (#410): `ernte()` liest die
 *  echten Quellen, und dort loest er heute 0-mal aus — an ihnen ist er nicht pruefbar. Mit
 *  synthetischen Zeilen schon, und genau das tut der Test unten.
 *
 *  `senke` ueberspringt Zeilen, die die Default-Senke des Emitters definieren (whispercpps
 *  `sag = onLine or (lambda z: print(z, …))`, #432): sie sind kein Druck, sondern der
 *  Rueckfall, hinter dem Druck steht. Das Ueberspringen ist an die echte Senkenform
 *  gekoppelt — passt der Matcher nicht mehr, wird die Zeile geerntet und schlaegt UNLESBAR. */
export function formenAusZeilen(datei: string, zeilen: string[], formen: Map<string, string[]>,
                                ruf = 'print(', senke?: RegExp): void {
  zeilen.forEach((zeile, nr) => {
    if (senke?.test(zeile)) return
    const lit = ersteZeichenkette(zeile, ruf)
    if (lit === null) {
      if (zeile.includes(ruf)) formen.set(UNLESBAR, [...(formen.get(UNLESBAR) ?? []), `${datei}:${nr + 1}`])
      return
    }
    const sig = lit.replace(/\{[^{}]*\}/g, '{}')
    formen.set(sig, [...(formen.get(sig) ?? []), `${datei}:${nr + 1}`])
  })
}

function ernte(): Map<string, string[]> {
  const formen = new Map<string, string[]>()
  for (const { datei, ruf, senke } of QUELLEN) {
    formenAusZeilen(datei, fs.readFileSync(path.join(WURZEL, datei), 'utf-8').split(/\r?\n/), formen, ruf, senke)
  }
  return formen
}

const PARSER = 'src/lib/jobPhases.ts'

/** Die Regex-Literale, die `parseJobPhases` wirklich auf eine Zeile anwendet.
 *
 *  GEERNTET, nicht gelistet — aus demselben Grund wie auf der Python-Seite: eine Liste von
 *  Zweigen waere wieder von Hand gepflegt, also genau die Fehlerklasse, gegen die diese Datei
 *  gebaut ist. Genommen werden nur `^`-verankerte Literale (alle Zeilenmuster sind es) in
 *  einer der drei Verwendungen `.match(/…/)`, `/…/.test(…)` und `.replace(/…/)`; die letzte
 *  wird VERWORFEN — sie ist der Zeilenschnitt, kein Zweig.
 *
 *  Der Preis steht in #366: ein Quelltext-Scanner liest an einer Umschreibung vorbei. Wer die
 *  Muster kuenftig in eine Tabelle legt oder per `new RegExp` baut, faellt hier nicht auf —
 *  dagegen steht die Untergrenze in der letzten Zusicherung des Tests, nicht mehr. */
export function parserMuster(quelle: string): string[] {
  const raus: string[] = []
  for (let p = quelle.indexOf('/^'); p >= 0; p = quelle.indexOf('/^', p + 1)) {
    let k = p + 1, klasse = false
    for (; k < quelle.length; k++) {
      const c = quelle[k]
      if (c === '\\') { k++; continue }
      if (c === '[') klasse = true
      else if (c === ']') klasse = false
      else if (c === '/' && !klasse) break
    }
    if (k >= quelle.length) continue
    // Flags gehoeren zum Literal: bei `/^x/i.test(l)` zeigte `danach` sonst auf 'i.test',
    // die Verwendungspruefung schluege fehl, und der Zweig fiele STILL aus der Ernte —
    // dieselbe Verlustklasse wie beim Kommentar-Slash unten, nur unauffaelliger.
    // Heute traegt kein Muster in jobPhases.ts ein Flag (gegruept), der Pfad ist also latent.
    // Genau deshalb steht in der Probe des Tests eine Zeile MIT Flag: sonst waere die
    // Erkennung eine Wache, die erst beim ersten `i` gebraucht wird und dann nicht da ist.
    let f = k + 1
    while (f < quelle.length && 'dgimsuvy'.includes(quelle[f])) f++
    const davor = quelle.slice(Math.max(0, p - 7), p)
    const danach = quelle.slice(f, f + 7)
    if (!davor.endsWith('.match(') && !danach.startsWith('.test(')) continue
    raus.push(quelle.slice(p + 1, k))
    // Weitergesprungen wird NUR ueber einen angenommenen Fund — sonst frisst ein `/^` in
    // einem Kommentar (Prosa ueber ein Muster, ein halb zitierter Ausdruck) alles bis zum
    // naechsten Schraegstrich, und der liegt womoeglich hinter einem ECHTEN Zweig: der faellt
    // dann still aus der Ernte, und der Waechter oben prueft ihn nie wieder. Gemessen an
    // genau so einer Kommentarzeile — der `fertig`-Zweig verschwand.
    p = k
  }
  return raus
}

// Eine Ausnahmeliste („Zweig ohne Druckform, aus diesem Grund") gibt es BEWUSST NICHT — und
// das ist ein Befund, kein Weglassen. Sie stand hier kurz, mit genau einem Eintrag fuer den
// tqdm-Zweig `^(\d+)%\|` und der Begruendung „kein print() in unseren Quellen". Die war
// FALSCH: `whispercpp.py` druckt genau diese Form (siehe INVENTAR), sie stand nur nicht in
// QUELLEN. Der Eintrag haette also eine echte Abdeckungsluecke als geprueft ausgewiesen.
// Dazu kam die strukturelle Schwaeche: eine Ausnahme fuer einen LEBENDEN Zweig faellt nicht
// auf (gemessen — Test blieb gruen), die Liste waere damit der bequeme Weg, einen toten
// Zweig am Waechter vorbeizubekommen. Wer sie wieder braucht, misst zuerst nach, ob die
// Druckform wirklich fehlt, und sichert dann die exakte Schluesselmenge zu.

/** Begruendung der 16 Formen, die `useJobAusgang.grund()` ueber seinen generischen Filter in
 *  den Toast zieht (#422/B5). Sie sind fuer `parseJobPhases` wirkungslos — aber NICHT
 *  ungelesen, und `ignoriert` behauptete genau das. Wer eine davon umformuliert und dabei
 *  „FEHLER"/„Fehler"/„Error"/„Traceback" verliert, nimmt dem Nutzer im Fehlerfall die einzige
 *  Auskunft (am Hook end-to-end gemessen). Welche Formen es sind, entscheidet nicht diese
 *  Liste, sondern ein Test — siehe „was der Toast dem Nutzer zeigt". */
const GRUND = 'useJobAusgang.grund(): steht als Begruendung im Toast, wenn ein Lauf ohne '
  + 'bekannte Dateinamen scheitert (generischer /FEHLER|Fehler|Error|Traceback/-Filter)'

type Art = 'gelesen' | 'gelesen_anderswo' | 'ignoriert' | 'luecke'
type Eintrag = {
  art: Art
  /** Nur bei 'gelesen': eine konkrete Zeile, die im Parser etwas bewirken MUSS. */
  beispiel?: string
  kind?: string
  /** Erwarteter Basisname im Ergebnis. Ohne ihn genuegte dem Wirkungstest JEDE Aenderung —
   *  auch eine unter dem FALSCHEN Schluessel, und genau das war #374 Punkt 1. */
  basis?: string
  /** Zeilen davor/danach, ohne die die Wirkung nicht sichtbar waere (Blockfortschritt, Sweeps). */
  vor?: string[]
  nach?: string[]
  notiz?: string
}

// Klassifikation aller gedruckten Formen. Wer eine Zeile aendert oder hinzufuegt, traegt sie
// hier ein — und beantwortet damit die Frage, die bisher niemand gestellt hat: liest das jemand?
const INVENTAR: Record<string, Eintrag> = {
  '[correction-results] {}': {
    art: 'gelesen', beispiel: '[correction-results] {"A":"failed"}', basis: 'A', vor: ['[scope] A'],
  },
  '[correction-stage] {}': {
    art: 'gelesen', beispiel: '[correction-stage] {"base":"A","stage":"context"}', basis: 'A',
  },
  // ── gelesen von parseJobPhases ────────────────────────────────────────────────────────
  '[scope] ': { art: 'gelesen', beispiel: '[scope] A\tB' },
  // Der Nachtrag zum Wirkungsbereich. `vor` ist PFLICHT und nicht Kosmetik: beide Leser
  // ergaenzen nur einen BESTEHENDEN Bereich (`scope !== undefined` bzw. `bases is not None`) —
  // ohne die `[scope]`-Zeile davor ist die Zeile folgenlos und der Wirkungstest waere rot,
  // obwohl der Zweig lebt. Dieselbe Bauart wie bei `[done] ` mit seinem `→ Diarisiere`.
  '[scope+] ': { art: 'gelesen', beispiel: '[scope+] C', vor: ['[scope] A\tB'] },
  '[{}] -> transkribiere {} …': { art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] -> transkribiere A …', basis: 'A' },
  '[{}] fertig {}: {}s, {} Segmente, ': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] fertig A: 12s, 30 Segmente, 1.2x Echtzeit', basis: 'A',
  },
  '[{}] FEHLER {}: {}': { art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] FEHLER A: kaputt', basis: 'A' },
  '[{}] skip (Audio nicht mehr vorhanden): {}': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] skip (Audio nicht mehr vorhanden): A', basis: 'A',
    notiz: 'seit 10098e4 die einzige skip-Form; transcribe.py zaehlt sie in failed_bases -> failed',
  },
  // Die beiden Prozentformen von whisper.cpp (macOS) — DIE Druckform des tqdm-Zweigs.
  // `whispercpp.modell_datei` traegt dazu den Kommentar „Format wie jobPhases.ts es liest", die
  // Kopplung ist dort also beabsichtigt und stand hier bis #409 trotzdem nicht drin. Auf
  // Windows/Linux fuellt Whispers tqdm-Balken (stderr, in jobs.py nach stdout gemergt)
  // dieselbe Regex — DER hat kein print() bei uns, aber ein Zweig braucht nur EINE lebende
  // Druckform, und diese beiden sind es.
  // `vor` ist Pflicht: der Zweig schreibt in `active[cursor]`, ohne laufende Datei ist er
  // folgenlos — und der Wirkungstest bliebe rot, obwohl der Zweig lebt.
  '{}%| Sprachmodell': {
    art: 'gelesen', kind: 'transcribe', beispiel: '45%| Sprachmodell', basis: 'A',
    vor: ['[Demo] -> transkribiere A …'],
  },
  '{}%| {}': {
    art: 'gelesen', kind: 'transcribe', beispiel: '45%| large-v3', basis: 'A',
    vor: ['[Demo] -> transkribiere A …'],
  },
  'Lade Sprachmodell {} …': {
    art: 'ignoriert', beispiel: 'Lade Sprachmodell ggml-large-v3-q5_0.bin …',
  },
  '[fetch] {} von {} geladen': { art: 'gelesen', kind: 'fetch', beispiel: '[fetch] 2 von 3 geladen' },
  '[fetch] lade {} …': { art: 'gelesen', kind: 'fetch', beispiel: '[fetch] lade Video …' },
  '[fetch] FEHLER {}: {}': { art: 'gelesen', kind: 'fetch', beispiel: '[fetch] FEHLER https://x/y: tot' },
  '[fetch] fertig {}': { art: 'gelesen', kind: 'fetch', beispiel: '[fetch] fertig Video' },
  '[fetch] roh ({}, extraktor-verdacht=': {
    art: 'gelesen', kind: 'fetch', beispiel: '[fetch] roh (DownloadError, extraktor-verdacht=True)',
  },
  '[fetch] yt-dlp aktualisiert — versuche {} noch einmal': {
    art: 'gelesen', kind: 'fetch', beispiel: '[fetch] yt-dlp aktualisiert — versuche https://x noch einmal',
  },
  '[done] {}': {
    art: 'gelesen', beispiel: '[done] A', vor: ['→ Diarisiere A …'],
    notiz: 'einziges Terminal je Datei in der Diarisierungsphase; jobs.py liest es ausserdem',
  },
  // Die Uebergabe an den Korrektur-Pool (#442) — die einzige Zeile, die das Wartefenster
  // zwischen `fertig A:` und `→ Korrigiere A` benennt. Sie setzt KEINE Phase (es arbeitet
  // niemand an der Datei), nur die Reihenfolge der Schlange.
  // KEIN `basis`, und das ist eine Aussage, kein Vergessen: der Wirkungstest prueft `basis`
  // gegen `active` und `perBase`, und in KEINEM von beiden darf diese Zeile etwas anlegen —
  // es arbeitet niemand an der Datei, und ein Urteil hat sie auch nicht. Ihr Basisname landet
  // in `eingereiht`, was der Vertragstest nicht ausdruecken kann. Die Wirkung selbst ist
  // gedeckt (`fest(mit) !== fest(ohne)` serialisiert den ganzen Zustand).
  '→ Eingereiht {} (Korrektur) …': {
    art: 'gelesen', kind: 'transcribe', beispiel: '→ Eingereiht A (Korrektur) …',
    vor: ['[scope] A\tB'],
  },
  '→ Diarisiere {}{} …': { art: 'gelesen', beispiel: '→ Diarisiere A (5 Sprecher) …', basis: 'A' },
  '→ Korrigiere {}{} …': { art: 'gelesen', beispiel: '→ Korrigiere A · Block 1/4 …', basis: 'A' },
  '→ Verifiziere {}{} (Treue gegen Roh) …': { art: 'gelesen', beispiel: '→ Verifiziere A (Treue gegen Roh) …', basis: 'A' },
  '→ Leichte Korrektur {} …': { art: 'gelesen', beispiel: '→ Leichte Korrektur A …', basis: 'A' },
  '→ Nur Zusammenfassung {} …': { art: 'gelesen', beispiel: '→ Nur Zusammenfassung A …', basis: 'A' },
  '→ Glossar (gemeinsame Namen/Begriffe) …': { art: 'gelesen', beispiel: '→ Glossar (gemeinsame Namen/Begriffe) …' },
  '✓ Glossar: {} Eigennamen, ': { art: 'gelesen', beispiel: '✓ Glossar: 4 Eigennamen, 2 Korrekturen' },
  '↷ nutze vorhandenes _glossar.json': { art: 'gelesen', beispiel: '↷ nutze vorhandenes _glossar.json' },
  '  {}: {} Segmente → {} Blöcke à max. {}': {
    art: 'gelesen', beispiel: '  A: 540 Segmente → 4 Blöcke à max. 150', basis: 'A',
    nach: ['→ Korrigiere A · Block 1/4 …'],
  },
  '  ✓ {}{} fertig': {
    art: 'gelesen', beispiel: '  ✓ A · Block 1/4 fertig', basis: 'A',
    vor: ['  A: 540 Segmente → 4 Blöcke à max. 150'], nach: ['→ Korrigiere A · Block 2/4 …'],
  },
  '  ✗ {}{} ohne gültiges Ergebnis': {
    art: 'gelesen', beispiel: '  ✗ A · Block 1/4 ohne gültiges Ergebnis', basis: 'A',
    vor: ['  A: 540 Segmente → 4 Blöcke à max. 150'], nach: ['→ Korrigiere A · Block 2/4 …'],
  },
  '  ↷ {}{} schon vorhanden': {
    art: 'gelesen', beispiel: '  ↷ A · Block 1/4 schon vorhanden', basis: 'A',
    vor: ['  A: 540 Segmente → 4 Blöcke à max. 150'], nach: ['→ Korrigiere A · Block 2/4 …'],
  },
  'apply: {} -> edit.json + md ({} Segmente, ': {
    art: 'gelesen',
    beispiel: 'apply: A -> edit.json + md (12 Segmente, 7 korrigiert)',
    basis: 'A',
    notiz: 'Die zweite Zahl kam mit T-199 dazu und ist der Punkt: die erste zaehlt die '
      + 'Segmente der edit.json, nicht die ANGEWANDTEN Korrekturen — daran war der stillste '
      + 'Fall (ids passen nicht, die ganze Korrektur verfaellt) nicht zu erkennen. Der '
      + 'Parser-Zweig ^apply: (.+) -> edit\\.json matcht nur bis edit.json und bleibt '
      + 'unberuehrt; der Schluessel endet hier am Komma, weil die Ernte nur das ERSTE '
      + 'Fragment eines ueber zwei Zeilen verteilten f-Strings sieht.',
  },
  'apply: {} -> edit.json geschrieben, md-Export fehlgeschlagen ': {
    art: 'gelesen',
    beispiel: 'apply: A -> edit.json geschrieben, md-Export fehlgeschlagen (OSError: kein Platz '
      + 'auf dem Geraet); die Markdown-Fassung kann veraltet sein',
    basis: 'A',
    notiz: 'Faellt in denselben Zweig wie die Zeile darueber (^apply: (.+) -> edit.json) und '
      + 'urteilt damit done/edit — richtig so: die edit.json IST geschrieben, nur ihr Export '
      + 'nicht. Bis 17.09.2026 riss ein gescheiterter md-Export die ganze Aufnahme in den '
      + 'Fehlschlag (0/1 bei vollstaendiger edit.json).',
  },
  'apply: KAPUTT {} ({}) — ': {
    art: 'gelesen',
    beispiel: 'apply: KAPUTT A (Korrektur trifft kein Segment der Aufnahme: 0 von 12 '
      + 'Eintraegen passen zu einer Segment-Kennung) — nicht angewandt, A.correction.json '
      + 'pruefen',
    basis: 'A',
    notiz: 'T-199, EIN Eintrag fuer DREI Gruende: die Korrektur nennt eine andere Aufnahme, '
      + 'sie traegt boolesche Segment-Kennungen (in Python gleich 0 und 1, treffen also ein '
      + 'Roh-Segment ohne es zu meinen), oder sie trifft gar kein Segment. Der Grund ist der '
      + 'Klammerinhalt; die Zeile endet immer gleich und faellt damit in denselben Zweig wie '
      + 'die Schwester darunter (^apply: KAPUTT (.+) \\(.*\\1\\.correction\\.json pruefen$), '
      + 'urteilt also failed. Hier standen zuerst zwei getrennte Eintraege, und der dritte '
      + 'Grund haette denselben Aufwand noch einmal gekostet — jetzt kostet ein weiterer '
      + 'Grund eine Zeile im Erzeuger und keine hier. Der Unterschied zur Schwester bleibt: '
      + 'dort laedt die correction.json NICHT, hier laedt sie und passt trotzdem nicht.',
  },
  'apply: KAPUTT {} ({}: {}) — ': {
    art: 'gelesen',
    beispiel: 'apply: KAPUTT A (ValueError: A.correction.json: JSON-Objekt erwartet, list '
      + 'gelesen) — Korrektur nicht anwendbar, A.correction.json pruefen',
    basis: 'A',
    notiz: 'KEIN TOCTOU-Fall, anders als die beiden apply: FEHLT-Zeilen — das stand hier und '
      + 'ist widerlegt: _valid_correction prueft nur parst/dict/segments-nichtleere-Liste, '
      + 'keine Elementtypen. {"segments":[{"id":0,"text":5}]} kommt deterministisch durch und '
      + 'stirbt in apply_correction, bei JEDEM Lauf derselben Datei erneut (der reuse-Pfad '
      + 'nimmt die liegengebliebene correction.json wieder). Es ist damit ein Regelpfad-'
      + 'Ausgang einer schlechten LLM-Antwort, nicht ein Rennen. Ohne eigenen Parser-Zweig '
      + 'bliebe die Aufnahme im Spinner — dieselbe Begruendung wie bei den Nachbarn.',
  },
  'apply: SKIP {} (human_edited=true; --force zum Ueberschreiben)': {
    art: 'gelesen', beispiel: 'apply: SKIP A (human_edited=true; --force zum Ueberschreiben)', basis: 'A',
  },
  'apply: SKIP {} ({} nicht lesbar: ': {
    art: 'gelesen',
    beispiel: 'apply: SKIP A (A.edit.json nicht lesbar: JSONDecodeError: x; --force zum Ueberschreiben)', basis: 'A',
  },
  'apply: SKIP {} (waehrend des Laufs handbearbeitet; ': {
    art: 'gelesen', beispiel: 'apply: SKIP A (waehrend des Laufs handbearbeitet; --force zum Ueberschreiben)', basis: 'A',
  },
  'apply: FEHLT {}.correction.json - erst Korrektur-Workflow laufen lassen': {
    art: 'gelesen', beispiel: 'apply: FEHLT A.correction.json - erst Korrektur-Workflow laufen lassen', basis: 'A',
    notiz: 'im Job-Protokoll nur ueber ein TOCTOU-Fenster erreichbar (one() prueft _valid_correction '
      + 'vor cmd_apply); der Zweig bleibt, weil sein Wegfall dort einen Dauer-Spinner hinterliesse',
  },
  '↷ SKIP {} (human_edited=true; --force zum Neu-Korrigieren)': {
    art: 'gelesen', beispiel: '↷ SKIP A (human_edited=true; --force zum Neu-Korrigieren)', basis: 'A',
  },
  // #523: die Aufnahme wurde waehrend des Laufs geloescht und gleichnamig neu angelegt — der
  // Lauf laesst sie in Ruhe. Die Zeile gibt es NUR fuer den Austausch, nicht fuer das blosse
  // Verschwinden (das war hier immer schon ein stiller Ausstieg).
  //
  // Kein Endurteil fuer eine ausgetauschte Quelle: es stuende sonst ueber der neuen
  // Aufnahme. Die alte Arbeitsanzeige muss trotzdem enden; das Kontextereignis
  // macht diese Raeumwirkung messbar, ohne einen Zustand oder Plattenbeleg zu buchen.
  '↷ SKIP {} (Roh-Transkript waehrend des Laufs ausgetauscht)': {
    art: 'gelesen', beispiel: '↷ SKIP A (Roh-Transkript waehrend des Laufs ausgetauscht)',
    vor: ['[correction-stage] {"base":"A","stage":"context"}'],
  },
  '✗ FEHLT/ungültig: {}.correction.json — überspringe': {
    art: 'gelesen', beispiel: '✗ FEHLT/ungültig: A.correction.json — überspringe', basis: 'A',
  },
  '✗ Fehler bei {}: {} — überspringe': { art: 'gelesen', beispiel: '✗ Fehler bei A: RuntimeError — überspringe', basis: 'A' },
  'diarize: {} Datei(en) diarisiert in {}s': {
    art: 'gelesen', beispiel: 'diarize: 2 Datei(en) diarisiert in 45s', vor: ['→ Diarisiere A …'],
  },
  'prep: {} Datei(en) getaggt in {}': { art: 'gelesen', beispiel: 'prep: 3 Datei(en) getaggt in /x' },

  // ── gelesen, aber von einem ANDEREN Verbraucher ───────────────────────────────────────
  '[active] {}': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[active] A', basis: 'A',
    // Die Wirkung entsteht NUR IM VERBUND, deshalb `vor`/`nach`: die Zeile allein aendert den
    // geparsten Zustand nicht - sie laesst das FOLGENDE Endurteil durch, das sonst an `scope`
    // haengenbliebe. `vor` setzt einen Bereich, in dem `A` NICHT steht; ohne `[active] A`
    // faellt `fertig A` damit weg, mit ihr nicht. Genau das misst der Wirkungstest.
    vor: ['[scope] B'],
    nach: ['[Demo] fertig A: 1s, 2 Segmente, 1.0x'],
    // ZWEI Verbraucher, seit #431. jobs.py fuehrt daraus `active_bases` (welche Datei gerade
    // geschrieben wird, Grundlage der 409-Sperre); jobPhases.ts fuehrt daraus `gesehen` - die
    // Zulassung fuer eine Aufnahme, die erst WAEHREND des Laufs dazukam und deshalb nie im
    // `[scope]` steht. Die Umklassifizierung ist Pflicht, nicht Kosmetik: als
    // 'gelesen_anderswo' behauptete der Eintrag, die Zeile sei fuer den Parser wirkungslos.
    notiz: 'jobs.py (welche Datei gerade geschrieben wird) UND jobPhases.ts (Zulassung, #431)',
  },
  // Die Beispielzeile traegt `\\t` als ZWEI Zeichen, nicht als Tabulator — die geerntete
  // Signatur tut es auch (der Ernter behaelt Escapes roh), und der dritte Test bindet das
  // Beispiel an die Signatur. Fuer die Wirkungslosigkeit ist es gleich; als Nachbau der
  // ECHTEN Zeile taugt sie damit nicht, und das ist hier gesagt statt stillschweigend.
  '  [diagnose] {}\\t{}\\t{}': {
    art: 'gelesen_anderswo', beispiel: '  [diagnose] network\\tKeine Verbindung\\tInternet pruefen',
    notiz: 'useJobAusgang.ts: Grund einer gescheiterten Korrektur',
  },
  'korrektur: FEHLER — 0 von {} versuchten Datei(en) korrigiert ': {
    art: 'gelesen_anderswo',
    beispiel: 'korrektur: FEHLER — 0 von 3 versuchten Datei(en) korrigiert (die Transkripte sind '
      + 'geschrieben — siehe die Zeilen oben)',
    notiz: 'Bilanz-Riegel des gestaffelten Laufs (#417). Der KANAL ist nicht diese Zeile, sondern '
      + 'das SystemExit(1) dahinter: jobs.py macht daraus status=error, ausgang() {art:"fehler"}. '
      + 'useJobAusgang.grund() zieht sie zusaetzlich als Begruendung in den Toast (generischer '
      + '/FEHLER/-Filter, keine eigene Regex). Bewusst OHNE [{}]-Praefix und ohne ": " hinter '
      + 'FEHLER — ^\\[[^\\]]+\\] FEHLER (.+?): legte sonst einen perBase-Eintrag unter einem '
      + 'Basisnamen an, den es gar nicht gibt',
  },

  'apply: FEHLT {}.json - Roh-Transkript nicht gefunden': {
    art: 'gelesen', beispiel: 'apply: FEHLT A.json - Roh-Transkript nicht gefunden', basis: 'A',
    notiz: 'Erreichbar nur ueber ein TOCTOU-Fenster — und ueber ein WEITES: correct_ai_single '
      + 'prueft die Roh-JSON beim Eintritt und steigt aus, bevor [active] '
      + 'gedruckt wird; dazwischen liegt die ganze KI-Korrektur samt Treue-Pass, also Minuten. '
      + 'Ungelesen war das nicht bloss ein Spinner: cmd_apply liefert "missing", und '
      + 'correct_ai_single VERWARF den Rueckgabewert — ohne perBase-Eintrag fiel ausgang() auf '
      + '{art:"erfolg"}, also ERFOLG ueber eine nie geschriebene edit.json. Die Backend-Haelfte '
      + 'ist seit #412 zu (`!= "missing"`), dieser Zweig bleibt die Anzeige-Haelfte (#407)',
  },

  // ── bewusst ignoriert: Umgebung, Messung, Diagnose — kein Datei-Ereignis ───────────────
  // Die zwei Meldungen des Autocorrect-Riegels (#406). 'ignoriert' ist hier eine ZUSICHERUNG,
  // keine Verlegenheit: sie duerfen KEINE Phase setzen — sie sagen, dass die Korrektur gar
  // nicht erst laeuft, und eine Datei-Meldung daraus waere eine Falschaussage. Dass sie an
  // keinem Muster haengenbleiben, ist seit #413 auch strukturell zu: `^\[[^\]]+\] ` laesst
  // den fremden Grund hinter dem Praefix nicht mehr an die Datei-Muster heran.
  '[autocorrect] uebersprungen — TRANSKRIBOR_AUTOCORRECT=0': {
    art: 'ignoriert', beispiel: '[autocorrect] uebersprungen — TRANSKRIBOR_AUTOCORRECT=0',
  },
  '[autocorrect] KI-Phase uebersprungen — {}': {
    art: 'ignoriert', beispiel: '[autocorrect] KI-Phase uebersprungen — kein KI-Anbieter eingestellt',
  },
  '  apply: WARNUNG {} — {} von {} getroffenen ': {
    art: 'ignoriert',
    beispiel: '  apply: WARNUNG A — 3 von 12 getroffenen Segmenten ohne Sprecher; der Export '
      + 'fasst sie als Befragte Person zusammen',
    notiz: 'T-199. Die Zeile darf KEIN Datei-Urteil sein: das Dokument WIRD geschrieben, '
      + 'unmittelbar danach kommt die Erfolgszeile — ein terminal() hier verdraengte sie. '
      + 'Hier stand zuerst, die EINRUECKUNG halte sie aus den apply-Zweigen heraus; der '
      + 'gegnerische Review hat das widerlegt: jobPhases.ts schneidet ^ {0,2} als ERSTES weg '
      + '(Zeilenschnitt), der Einzug traegt also nichts. Harmlos ist sie, weil keine der '
      + 'fuenf ^apply:-Regexe auf WARNUNG passt — und GENAU DAS misst dieser Eintrag. Wer '
      + 'die Zeile umformuliert, verlaesst sich auf ihn, nicht auf den Einzug. Der '
      + 'GRUND_FILTER trifft sie ebenfalls nicht (kein FEHLER/Error/Traceback).',
  },
  '  KI-Anbieter: {}': { art: 'ignoriert', beispiel: '  KI-Anbieter: Anthropic (claude-opus-5)' },
  '  claude Timeout nach {}s': { art: 'ignoriert', beispiel: '  claude Timeout nach 600s' },
  '  claude exit {}: {}': { art: 'ignoriert', beispiel: '  claude exit 1: nicht angemeldet' },
  '  keine .raw.txt gefunden — überspringe Glossar': {
    art: 'ignoriert', beispiel: '  keine .raw.txt gefunden — überspringe Glossar',
  },
  '  {}': { art: 'ignoriert', beispiel: '  claude nicht gefunden auf dem PATH' },
  '  {}  ({} Audio)': { art: 'ignoriert', beispiel: '  Demo  (3 Audio)' },
  '  {}: {} Fenster, ': { art: 'ignoriert', beispiel: '  A: 28 Fenster, davon 2 englisch erkannt' },
  '  Belegvorbereitung: {} — Gesprächskontext und lokale ASR-Belege vorbereiten …': {
    art: 'ignoriert', beispiel: '  Belegvorbereitung: A — Gesprächskontext und lokale ASR-Belege vorbereiten …',
  },
  '  Lokale Zweiterkennung: {} — {}': {
    art: 'ignoriert', beispiel: '  Lokale Zweiterkennung: A — Lokale Zweiterkennung aus passendem Cache geladen.',
  },
  '  ⚠ Kontext-Nachprüfung ausgelassen: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '  ⚠ Kontext-Nachprüfung ausgelassen: Fehler beim Lesen der Quelle',
  },
  '  ⚠ {}: Kontextanalyse nicht verfügbar — {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '  ⚠ A: Kontextanalyse nicht verfügbar — Fehler beim Lesen der Quelle',
  },
  '  ⚠ {}: lokale Zweiterkennung nicht verfügbar — {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '  ⚠ A: lokale Zweiterkennung nicht verfügbar — Fehler beim Lesen der Quelle',
  },
  '  ⚠ {}: {} Segment(e) ohne Korrektur — bleiben auf Rohstand': {
    art: 'ignoriert', beispiel: '  ⚠ A: 4 Segment(e) ohne Korrektur — bleiben auf Rohstand',
  },
  '  ✓ {}: {} Blöcke zusammengeführt ({} Segmente)': {
    art: 'ignoriert', beispiel: '  ✓ A: 4 Blöcke zusammengeführt (540 Segmente)',
  },
  '  ✗ {}: Block 1 gescheitert — die weiteren Blöcke braeuchten seine ': {
    art: 'ignoriert', beispiel: '  ✗ A: Block 1 gescheitert — die weiteren Blöcke braeuchten seine Sprecherzuordnung',
  },
  '  ✗ {}: {} von {} Blöcken fehlgeschlagen — Teil-Dateien ': {
    art: 'ignoriert', beispiel: '  ✗ A: 2 von 4 Blöcken fehlgeschlagen — Teil-Dateien bleiben liegen',
  },
  'Projekt nicht gefunden: {}': { art: 'ignoriert', beispiel: 'Projekt nicht gefunden: Demo' },
  'TRANSKRIBOR_PARALLEL={} ist nicht der wirksame Wert — ': {
    art: 'ignoriert', beispiel: 'TRANSKRIBOR_PARALLEL=99 ist nicht der wirksame Wert — es gilt 3',
  },
  'WARN: ffmpeg nicht gefunden. Installiere: winget install Gyan.FFmpeg': {
    art: 'ignoriert', beispiel: 'WARN: ffmpeg nicht gefunden. Installiere: winget install Gyan.FFmpeg',
  },
  'WARN: ffmpeg nicht gefunden. Installiere: {}': {
    art: 'ignoriert', beispiel: 'WARN: ffmpeg nicht gefunden. Installiere: brew install ffmpeg',
  },
  // Die 19 Formen der beiden Module aus #409. Alle 'ignoriert': sie melden Umgebung und
  // Sperrzustand, kein Datei-Ereignis. Dass sie an keinem Muster haengenbleiben, behauptet die
  // Tabelle nicht mehr nur — der vierte Test misst es (#422), in BEIDEN kind-Zweigen.
  '[sperre] warte auf {} (raeume nach {}s auf, falls ': {
    art: 'ignoriert', beispiel: '[sperre] warte auf /x/settings.json.lock (raeume nach 65s auf, falls verwaist)',
  },
  '[sperre] {} ist kein Verzeichnis — ungeschuetzt weiter': {
    art: 'ignoriert', beispiel: '[sperre] /x/settings.json.lock ist kein Verzeichnis — ungeschuetzt weiter',
  },
  '[sperre] {} laesst sich nicht uebernehmen — ungeschuetzt ': {
    art: 'ignoriert', beispiel: '[sperre] /x/settings.json.lock laesst sich nicht uebernehmen — ungeschuetzt weiter',
  },
  '[sperre] {} nicht anlegbar ({}) — ungeschuetzt weiter': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[sperre] /x/settings.json.lock nicht anlegbar (PermissionError) — ungeschuetzt weiter',
  },
  '[sperre] {} wird uebernommen (der gemeldete Halter haelt laenger, ': {
    art: 'ignoriert',
    beispiel: '[sperre] /x/settings.json.lock wird uebernommen (der gemeldete Halter haelt laenger, '
      + 'als sein Abschnitt dauern darf)',
  },
  '[ytdlp] Anforderungen von yt-dlp unlesbar: {}: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Anforderungen von yt-dlp unlesbar: UnicodeDecodeError: invalid start byte',
  },
  '[ytdlp] Hintergrundlauf abgebrochen: {}: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Hintergrundlauf abgebrochen: OSError: Zugriff verweigert',
  },
  '[ytdlp] Kalenderpruefung beim Start uebersprungen ': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Kalenderpruefung beim Start uebersprungen (OSError: kein Zugriff)',
  },
  '[ytdlp] Kalenderpruefung uebersprungen — es aktualisiert schon jemand': {
    art: 'ignoriert', beispiel: '[ytdlp] Kalenderpruefung uebersprungen — es aktualisiert schon jemand',
  },
  '[ytdlp] Marker unlesbar ({}): {}: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: "[ytdlp] Marker unlesbar ('/x/ytdlp.geprueft'): ValueError: kaputt",
  },
  '[ytdlp] Merker fuer den pip-Lauf nicht loeschbar: {} — die Faelligkeit ': {
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '[ytdlp] Merker fuer den pip-Lauf nicht loeschbar: PermissionError — die Faelligkeit '
      + 'entscheidet der Kalender',
  },
  '[ytdlp] Metadaten von yt-dlp unlesbar: {}: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Metadaten von yt-dlp unlesbar: PackageNotFoundError: yt-dlp',
  },
  '[ytdlp] Metadaten von {} unlesbar: {}: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Metadaten von yt-dlp-ejs unlesbar: UnicodeDecodeError: invalid start byte',
  },
  '[ytdlp] Sperrverzeichnis nicht anlegbar: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] Sperrverzeichnis nicht anlegbar: PermissionError',
  },
  '[ytdlp] Update fehlgeschlagen: {}': {
    art: 'ignoriert', beispiel: '[ytdlp] Update fehlgeschlagen: TimeoutExpired',
  },
  '[ytdlp] aktualisiere (installiert: {}) …': {
    art: 'ignoriert', beispiel: '[ytdlp] aktualisiere (installiert: 2026.7.4) …',
  },
  '[ytdlp] uebersprungen — inzwischen hat ein anderer Lauf aktualisiert': {
    art: 'ignoriert', beispiel: '[ytdlp] uebersprungen — inzwischen hat ein anderer Lauf aktualisiert',
  },
  '[ytdlp] {} nicht schreibbar: {}': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '[ytdlp] /x/ytdlp.geprueft nicht schreibbar: PermissionError',
  },
  // Der erste Platzhalter ist gebunden ('ok' bzw. 'fehlgeschlagen'), der zweite ist die letzte
  // pip-Zeile — fremder Text hinter einem Klammerpraefix, also die Klasse aus #413.
  '[ytdlp] {}: {}': {
    art: 'ignoriert', beispiel: '[ytdlp] ok: Successfully installed yt-dlp-2026.7.4',
  },
  '[{}] -> {}': { art: 'ignoriert', beispiel: '[Demo] -> /x/projekte/Demo/transkripte' },
  // Seit #405/#421 vom Parser GELESEN, nicht mehr nur vom Toast: ein Wurf in der Vorbereitung
  // mit stehendem KI-Pool ist ein gescheiterter Korrekturversuch und faerbt die Aufnahme
  // 'failed' — dieselbe Aussage, die die Bilanz im Backend seit #417 trifft. `gelesen`
  // schlaegt `gelesen_anderswo`: es ist die staerkere Zusage, der Toast liest sie weiterhin
  // mit (deshalb bleibt der GRUND-Hinweis in der Notiz stehen).
  '[{}] Autocorrect-Fehler bei {}: {}': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] Autocorrect-Fehler bei A: RuntimeError',
    basis: 'A',
    notiz: `${GRUND}. Die Datei IST transkribiert — nur die angehaengte Korrektur scheiterte`,
  },
  // Der Zwilling ohne KI-Pool. Er sieht wie eine Verlegenheit aus und ist der Kern von #421:
  // aus der frueheren, GEMEINSAMEN Zeile war nicht entscheidbar, ob die Korrektur scheiterte
  // oder gar nicht angefordert war — und seit der Parser sie liest, waere das der Unterschied
  // zwischen „Aufnahme gescheitert" und einer Falschaussage ueber einen Schritt, den niemand
  // wollte. Bewusst NICHT vom Parser gelesen.
  '[{}] Vorbereitung gescheitert bei {} ': {
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '[Demo] Vorbereitung gescheitert bei A (ohne KI-Phase): RuntimeError',
  },
  '[{}] Korrektur: {} von {} Datei(en) korrigiert': {
    art: 'ignoriert', beispiel: '[Demo] Korrektur: 3 von 5 Datei(en) korrigiert',
    notiz: 'Bilanz der angehaengten Korrektur je Projekt (#417). GETRAGENE GRENZE: ein TEILausfall '
      + '(3 von 5) bleibt damit gruen — die Zeile nennt ihn, gelesen wird sie nicht. Sie in '
      + 'phases.bilanz zu ziehen ginge, macht aber die in jobAusgang.ausgang benannte Reihenfolge '
      + 'scharf (perBase schlaegt Bilanz, und ein transcribe-Lauf kann BEIDES haben) — das ist '
      + 'eine eigene Entscheidung, sie steht als #421',
  },
  '[{}] Modell {}, {} Datei(en)': { art: 'ignoriert', beispiel: '[Demo] Modell large-v3, 3 Datei(en)' },
  // #693: der einmalige Download vor der ersten Datei — ohne beide stand die Pille minutenlang
  // auf „Wartet auf Transkription".
  '[{}] Modell {} wird heruntergeladen (einmalig)': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] Modell large-v3 wird heruntergeladen (einmalig)' },
  '[{}] Modell-Download: {} GB': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] Modell-Download: 1.54 GB' },
  // Wirkt nur nach einer Ankuendigung — darum `vor`.
  '[{}] Modell-Download beendet': {
    art: 'gelesen', kind: 'transcribe', beispiel: '[Demo] Modell-Download beendet',
    vor: ['[Demo] Modell large-v3 wird heruntergeladen (einmalig)'] },
  '[{}] Warte auf verbleibende KI-Korrekturen…': {
    art: 'ignoriert', beispiel: '[Demo] Warte auf verbleibende KI-Korrekturen…',
  },
  '[{}] device={} ({}){}': { art: 'ignoriert', beispiel: '[Demo] device=cuda (NVIDIA GeForce RTX 5080)' },
  '[{}] engine=whisper.cpp (Metal)': { art: 'ignoriert', beispiel: '[Demo] engine=whisper.cpp (Metal)' },
  '[{}] keine Audiodateien in {}': {
    art: 'ignoriert', beispiel: '[Demo] keine Audiodateien in /x/projekte/Demo/audio',
  },
  '[{}] nichts zu tun — {} Datei(en) bereits transkribiert': {
    art: 'ignoriert', beispiel: '[Demo] nichts zu tun — 3 Datei(en) bereits transkribiert',
  },
  '[{}] ⚠ {}: {} Abschnitt(e) ohne Transkript ': {
    art: 'ignoriert', beispiel: '[Demo] ⚠ A: 2 Abschnitt(e) ohne Transkript (0:12-0:30) — bitte im Ton gegenhoeren',
  },
  'diarize: SKIP {} (Roh-JSON unlesbar: {})': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: 'diarize: SKIP A (Roh-JSON unlesbar: JSONDecodeError)',
  },
  'diarize: SKIP {} (kein Audio gefunden)': {
    art: 'ignoriert', beispiel: 'diarize: SKIP A (kein Audio gefunden)',
  },
  'diarize: SKIP {} (keine Sprecher erkannt)': {
    art: 'ignoriert', beispiel: 'diarize: SKIP A (keine Sprecher erkannt)',
  },
  'diarize: SKIP {} ({}: {}) — Korrektur ohne Cluster': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: 'diarize: SKIP A (RuntimeError: CUDA out of memory) — Korrektur ohne Cluster',
  },
  'prep: SKIP {} ({}: {})': { art: 'gelesen_anderswo', notiz: GRUND, beispiel: 'prep: SKIP A (OSError: kein Zugriff)' },
  // Steht hier statt oben bei seinem Zwilling, weil die Liste alphabetisch laeuft — die
  // Klassifikation ist dieselbe, und das ist der Punkt: sie war es bis zum #417-Review NICHT.
  // Die Form ist bytegleich zum `korrektur: FEHLER …`-Eintrag oben und wird vom selben
  // Verbraucher gelesen (`useJobAusgang.grund()`, generischer /FEHLER/-Filter) — es gibt sogar
  // einen Test dafuer (`useJobAusgang.test.tsx`, „ohne Dateinamen wird der GRUND nachgereicht"
  // #376/B2). Als `ignoriert` behauptete die Tabelle, die Zeile werde nirgends gelesen; wer
  // sie so las, haette sie beim naechsten Umbau bedenkenlos umformuliert.
  'run: FEHLER — 0 von {} versuchten Datei(en) korrigiert ': {
    art: 'gelesen_anderswo',
    beispiel: 'run: FEHLER — 0 von 3 versuchten Datei(en) korrigiert (siehe die Zeilen oben)',
    notiz: 'useJobAusgang.grund(): Begruendung im Toast, wenn keine Dateinamen bekannt sind. '
      + 'Zwilling der korrektur:-Form oben — zwei bytegleiche Zeilen muessen dieselbe '
      + 'Klassifikation tragen, sonst ist die Tabelle selbst die Falschaussage',
  },
  'run: fertig — {}/{} Datei(en) korrigiert': {
    art: 'ignoriert', beispiel: 'run: fertig — 3/5 Datei(en) korrigiert',
  },
  'run: keine Roh-Transkripte — erst transkribieren': {
    art: 'ignoriert', beispiel: 'run: keine Roh-Transkripte — erst transkribieren',
  },
  'run: keine solche Datei: {}': { art: 'ignoriert', beispiel: 'run: keine solche Datei: A' },
  'run: {} Datei(en) in Projekt {}': { art: 'ignoriert', beispiel: 'run: 5 Datei(en) in Projekt Demo' },
  '↷ Diarisierung deaktiviert (TRANSKRIBOR_DIARIZE=0)': {
    art: 'ignoriert', beispiel: '↷ Diarisierung deaktiviert (TRANSKRIBOR_DIARIZE=0)',
  },
  '  ↷ {} text-Feld(er) verworfen (Tiefe zusammenfassung)': {
    art: 'ignoriert', beispiel: '  ↷ 2 text-Feld(er) verworfen (Tiefe zusammenfassung)',
  },
  '  ↷ Glossar nicht raeumbar ({}) — Lauf ohne Glossar': {
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '  ↷ Glossar nicht raeumbar (PermissionError: [Errno 13] Permission denied) — Lauf ohne Glossar',
  },
  '↷ nutze vorhandene {}.correction.json': { art: 'ignoriert', beispiel: '↷ nutze vorhandene A.correction.json' },
  '↷ nutze vorhandene {}.diar.json': { art: 'ignoriert', beispiel: '↷ nutze vorhandene A.diar.json' },
  // Rueckfall auf pyannote (Entscheidung 2026-09-24): reine Auskunft ohne Basisnamen — die
  // Diarisierung der Datei laeuft danach unter ihren gewohnten Zeilen weiter.
  '↷ Nemotron 3 ist noch nicht bereit — Sprechertrennung mit pyannote': {
    art: 'ignoriert', beispiel: '↷ Nemotron 3 ist noch nicht bereit — Sprechertrennung mit pyannote',
  },
  // Traegt den Ausnahmetyp (`…Error`) und wird damit vom Toast-Grund gelesen — gewollt: faellt
  // ein Lauf danach doch noch, ist das die erste Spur (etwa ein HTTPS-pruefender Scanner, #644).
  '↷ Nemotron 3 fehlgeschlagen ({}) — Sprechertrennung mit pyannote': {
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '↷ Nemotron 3 fehlgeschlagen (RuntimeError) — Sprechertrennung mit pyannote',
  },
  '⏱ Phasen: glossar {}s · pipeline {}s · ': {
    art: 'ignoriert', beispiel: '⏱ Phasen: glossar 12s · pipeline 340s · apply 2s',
  },
  '⏱ [{}]: {} Datei(en) transkribiert in {}s ': {
    art: 'ignoriert', beispiel: '⏱ [Demo]: 3 Datei(en) transkribiert in 54s (Audio 9:27, 10.5x)',
  },
  '⏱ {}: Diarisierung {}s': { art: 'ignoriert', beispiel: '⏱ A: Diarisierung 45s' },
  '⏱ {}{}: Korrektur {}s{}': { art: 'ignoriert', beispiel: '⏱ A: Korrektur 25s' },
  '⚠ Glossar fehlt/ungültig — fahre ohne gemeinsames Glossar fort': {
    art: 'ignoriert', beispiel: '⚠ Glossar fehlt/ungültig — fahre ohne gemeinsames Glossar fort',
  },
  // Rueckfall des Eingabe-Schnappschusses: eine .raw.txt liess sich nicht identifizieren.
  // Die Korrektur laeuft weiter, nur ohne gemeinsames Glossar — fuer den Phasen-Parser
  // also dasselbe wie der Nachbar oben.
  '⚠ Glossar-Eingaben nicht lesbar — fahre ohne gemeinsames Glossar fort': {
    art: 'ignoriert', beispiel: '⚠ Glossar-Eingaben nicht lesbar — fahre ohne gemeinsames Glossar fort',
  },
  // Der Snapshot-Merker ist eine Optimierung — sein Fehlschlag beendet den Lauf NICHT,
  // darf aber auch nicht schweigen: ohne Merker baut jeder Folgelauf das korpusweite
  // Glossar neu, ein bezahlter Aufruf je Lauf (gemessen in
  // `test_gescheitertes_snapshot_schreiben_reisst_den_lauf_nicht_ab`, mit
  // Negativkontrolle). Dass er dabei auch jede Aufnahme gegen Loeschen sperrt, ist aus
  // dem korpusweiten `[active]`-Druck HERGELEITET und nicht gemessen — hier stand es
  // bis PR #628 als Tatsache.
  // `gelesen_anderswo`, nicht `ignoriert`: der Platzhalter traegt zur Laufzeit den
  // Ausnahmetyp (OSError, ValueError), und damit faellt die Zeile unter den generischen
  // /Error/-Filter des Toasts — genau wie der Nachbar darunter. `ignoriert` waere hier
  // die Falschaussage, gegen die #422/B5 geschrieben ist.
  '⚠ Glossar-Merker nicht geschrieben ({}) — ': {
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '⚠ Glossar-Merker nicht geschrieben (OSError) — der naechste Lauf baut das Glossar neu',
  },
  '⚠ Glossar-Fehler ({}) — ': { // #455: Ernte endet am Ende des ersten String-Literals
    art: 'gelesen_anderswo', notiz: GRUND,
    beispiel: '⚠ Glossar-Fehler (OSError) — fahre ohne gemeinsames Glossar fort',
  },
  '⚠ Verifikation ungültig — behalte unverifizierte {}.correction.json': {
    art: 'ignoriert', beispiel: '⚠ Verifikation ungültig — behalte unverifizierte A.correction.json',
  },
  '⚠ kontext.md nicht lesbar ({}: {}) — fahre ohne ': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '⚠ kontext.md nicht lesbar (OSError: kein Zugriff) — fahre ohne Kontext fort',
  },
  // Die Groessengrenze am Leseweg: kontext.md darf von Hand angelegt werden und kommt so
  // am PUT-Riegel vorbei. Gekuerzt wird laut, nicht still — der Lauf geht weiter.
  '⚠ kontext.md ist groesser als {} KB — ': {
    art: 'ignoriert', beispiel: '⚠ kontext.md ist groesser als 64 KB — nur der Anfang geht in die Korrektur',
  },
  '⚠ {} nicht lesbar ({}: {}) — gilt ': {
    art: 'gelesen_anderswo', notiz: GRUND, beispiel: '⚠ /x/A.edit.json nicht lesbar (JSONDecodeError: x) — gilt als handbearbeitet',
  },
}

/** Der generische Grund-Filter aus `useJobAusgang.grund()` — gespiegelt, nicht importiert.
 *  Die Zusicherung im Test bindet ihn an die Quelle. */
const GRUND_FILTER = /FEHLER|Fehler|Error|Traceback/

const fest = (w: unknown) => JSON.stringify(w, (_k, v) => (v instanceof Set ? [...v].sort() : v))

/** Vorzustand fuer die Wirkungslos-Messung (#432): drei Parser-Zweige wirken nur MIT
 *  Vorzustand — der Prozent-Zweig schreibt in active[cursor], blockDone braucht einen
 *  Bloecke-Eintrag, [done] eine laufende Diarisierung. Gegen den LEEREN Zustand gemessen
 *  kann eine Zeile wirkungslos aussehen und im Lauf doch etwas tun; die Messung dazu war
 *  bis #432 ein Einzelstück und mit dem Pruefstand verschwunden. `B` als Basisname steht
 *  in KEINEM Beispiel des INVENTAR (die heissen A oder Demo), kein Beispiel kann ihn also
 *  zufaellig treffen. Zwei Lagen wie in jener Messung: mit `[scope]` (terminal() filtert
 *  dann) und ohne. */
const PRAELUDIUM = (kind: string, mitScope: boolean): string[] => {
  const zeilen: string[] = []
  if (mitScope) zeilen.push('[scope] B')
  if (kind === 'transcribe' || kind === 'fetch') zeilen.push('[Demo] -> transkribiere B …')
  if (kind === 'correct' || kind === 'transcribe')
    zeilen.push('B: 4 Segmente → 2 Blöcke à max. 150', '→ Korrigiere B · Block 1/2 …', '→ Diarisiere B …')
  return zeilen
}

describe('Vertrag: gedruckte Statuszeilen <-> jobPhases.ts (#375)', () => {
  it('jede gedruckte Form ist klassifiziert — und keine klassifizierte ist verschwunden', () => {
    // Der eigentliche Waechter. Eine NEUE Druckzeile ist hier unbekannt und macht den Test rot;
    // wer sie eintraegt, muss dabei entscheiden, ob der Parser sie lesen soll. Eine GEAENDERTE
    // Zeile aendert ihre Signatur und wirkt wie eine neue. Eine ENTFERNTE faellt als
    // ueberzaehliger Inventareintrag auf.
    const geerntet = [...ernte().keys()].sort()
    expect(geerntet).toEqual(Object.keys(INVENTAR).sort())
  })

  it('jede als „gelesen" markierte Form bewirkt im Parser auch etwas', () => {
    // Ohne diesen Test waere „gelesen" eine Behauptung. Gemessen wird die einzige Frage, auf die
    // es ankommt: aendert die Zeile den geparsten Zustand? Genau das taten die vier Formen aus
    // #374 nicht — sie standen im Protokoll und liefen ins Leere.
    // `luecke` ist eine ABSICHT, kein Ruhezustand — und seit der letzte Eintrag auf `gelesen`
    // umgestellt wurde, ist die Art ein TOTER SCHALTER: die Schleife darunter ueberspringt
    // alles ausser `gelesen`, wer ein bekanntes Loch so markiert, bleibt also gruen. Test 1
    // zaehlt die Form als klassifiziert, dieser hier prueft sie nicht — der Vertrag verloere
    // seinen Druck genau dort, wo er gebraucht wird. Deshalb muss die Liste LEER bleiben:
    // wer wieder etwas parken will, kommt hier vorbei und entscheidet bewusst.
    // (Gefunden vom CodeRabbit-Bot; die Art wurde in DIESEM PR verwaist.)
    expect(Object.entries(INVENTAR).filter(([, e]) => e.art === 'luecke').map(([s]) => s)).toEqual([])

    const tot: string[] = []
    for (const [sig, e] of Object.entries(INVENTAR)) {
      if (e.art !== 'gelesen') continue
      expect(e.beispiel, `Beispielzeile fehlt fuer ${sig}`).toBeTruthy()
      const kind = e.kind ?? 'correct'
      const mit = parseJobPhases(kind, [...(e.vor ?? []), e.beispiel!, ...(e.nach ?? [])])
      const ohne = parseJobPhases(kind, [...(e.vor ?? []), ...(e.nach ?? [])])
      if (fest(mit) === fest(ohne)) { tot.push(`${sig} (ohne Wirkung)`); continue }
      if (e.basis && ![...Object.keys(mit.active), ...Object.keys(mit.perBase)].includes(e.basis))
        tot.push(`${sig} (Wirkung, aber nicht unter '${e.basis}')`)
    }
    expect(tot).toEqual([])
  })

  it('jeder Parser-Zweig hat noch eine lebende Druckform (#408)', () => {
    // Die GEGENRICHTUNG. Der erste Test geht von der Druckseite zum Parser; ein Regex-Zweig,
    // dessen Druckform verschwindet, faellt dort nicht auf — und genau das ist passiert:
    // `skip (vorhanden)` ist in 10098e4 (v0.48.0) ersatzlos entfallen, der Zweig dafuer lebte
    // bis #408 weiter. Ein toter Zweig ist nicht bloss Ballast: er traegt Fixtures, die eine
    // nicht mehr existierende Wirklichkeit beschreiben, und Kommentare, die dadurch falsch
    // werden.
    //
    // Gemessen wird an den BEISPIELZEILEN, nicht an einer zweiten Liste von Hand: sie haengen
    // ueber den Test darunter an ihrer geernteten Form, und die haengt ueber den ersten Test
    // am Quelltext. Damit reicht die Kette vom Regex bis zum `print(` — ohne eine einzige
    // Stelle, an der jemand zwei Seiten von Hand gleichhalten muss.
    const quelle = fs.readFileSync(path.join(HIER, PARSER), 'utf-8')
    const muster = parserMuster(quelle)
    // Genau der Zeilenschnitt, den parseJobPhases vorne macht — sonst faende kein Muster die
    // eingerueckten Blockzeilen.
    const zeilen = Object.values(INVENTAR)
      .filter((e) => e.art === 'gelesen' && e.beispiel)
      .map((e) => e.beispiel!.replace(/^ {0,2}/, ''))

    const tot = muster.filter((m) => !zeilen.some((z) => new RegExp(m).test(z)))
    expect(tot).toEqual([])

    // Negativkontrolle zum Scanner selbst: liest er nichts mehr (umgebautes jobPhases.ts,
    // kaputter Pfad), waere die Zusicherung darueber leer gegen leer — gruen, ohne je etwas
    // geprueft zu haben. Dieselbe Falle wie ein Fixture, das nie geladen wird.
    expect(muster.length).toBeGreaterThanOrEqual(20)

    // Und der Scanner ist selbst ein Waechter — einer ohne eigenen Test ist Dekoration.
    // Geprueft an einem Miniaturquelltext, weil an jobPhases.ts nur das ERGEBNIS sichtbar
    // waere: die erste Zeile ist der gemessene Fehlerfall (ein `/^` in einem KOMMENTAR frass
    // alles bis zum naechsten Schraegstrich und damit den echten Zweig dahinter), dazu beide
    // Verwendungen und die `.replace`-Form, die NICHT mitkommen darf — sie ist der
    // Zeilenschnitt, kein Zweig.
    const probe = [
      '// Prosa ueber ein Muster: /^ ohne Ende',
      "if ((m = l.match(/^\\[[^\\]]+\\] fertig (.+?): /))) terminal(m[1], 'done')",
      "else if (/^prep: \\d+ Datei/.test(l)) { global = 'prep' }",
      "else if (/^glossar: \\d+/iu.test(l)) { global = 'glossary' }",
      "const l = rawLine.replace(/^ {0,2}/, '')",
    ].join('\n')
    expect(parserMuster(probe)).toEqual([
      '^\\[[^\\]]+\\] fertig (.+?): ', '^prep: \\d+ Datei', '^glossar: \\d+',
    ])
  })

  it('was der Toast dem Nutzer zeigt, ist nicht „ignoriert" (#422/B5)', () => {
    // `useJobAusgang.grund()` sucht in den Protokollzeilen eines gescheiterten Laufs nach
    // einem Grund und zeigt ihn im Toast. Der Filter ist GENERISCH — er fragt nicht nach
    // einer Form, sondern nach vier Woertern. Damit ist jede Zeile, die eines davon traegt,
    // von einem Verbraucher gelesen, und `ignoriert` waere fuer sie eine Falschaussage:
    // wer sie beim naechsten Umbau umformuliert und dabei das Wort verliert, nimmt dem
    // Nutzer die einzige Auskunft ueber einen Fehlschlag (am Hook end-to-end gemessen).
    // Genau mit dieser Begruendung wurde `run: FEHLER …` umklassifiziert — der Massstab
    // gilt dann auch fuer die anderen.
    //
    // Die GRENZE steht dazu: geprueft wird die BEISPIELZEILE, und die setzt je Platzhalter
    // einen Wert ein. Eine Form, deren Beispiel den Filter nicht trifft, kann ihn mit
    // anderem Ausnahmetext sehr wohl treffen — das ist dieselbe Stichprobengrenze wie im
    // Test darunter, keine Zusage.
    const hookQuelle = fs.readFileSync(path.join(HIER, 'src', 'hooks', 'useJobAusgang.ts'), 'utf-8')
    // Der Filter steht dort als Literal in einer nicht exportierten Funktion. Ihn zu
    // importieren zoege React, sonner und die halbe API in diese Datei (sie laeuft bewusst
    // ohne DOM); stattdessen wird er hier gespiegelt UND an die Quelle gebunden.
    expect(hookQuelle).toContain(GRUND_FILTER.source)

    const stumm = Object.entries(INVENTAR)
      .filter(([, e]) => e.art === 'ignoriert' && e.beispiel && GRUND_FILTER.test(e.beispiel))
      .map(([sig]) => sig)
    expect(stumm).toEqual([])
  })

  it('jede Form ohne Parser-Wirkung bleibt im Parser wirklich wirkungslos (#422)', () => {
    // Spiegelbild des Tests darueber. `ignoriert` ist eine ZUSICHERUNG — die Zeilen duerfen
    // KEINE Phase setzen, weil sie von Umgebung, Messung oder Sperrzustand handeln und eine
    // Datei-Meldung daraus eine Falschaussage waere. Geprueft hat das bisher niemand: der
    // zweite Test filtert auf `gelesen`, fuer die ~66 `ignoriert`-Formen gab es kein
    // Gegenstueck. Genau diese Klasse hat das Repo zweimal getroffen (#413: `^\[.+?\]`
    // backtrackt und meldete eine erfundene Datei als FERTIG; die `apply: SKIP`-Zerlegung).
    //
    // ALLE DREI kind-Zweige, nicht nur einer: die Muster unterscheiden sich, und seit #405
    // faellt ein `transcribe`-Job zusaetzlich in den correct-Dialekt durch. Waere dieser Test
    // auf `correct` beschraenkt, deckte er ausgerechnet den Zweig nicht, den #405 neu oeffnet.
    //
    // DREI Grenzen aus #432 — (b) und (c) sind seit #432 geschlossen, (a) bleibt:
    // (a) Die Beispielzeilen setzen je Platzhalter EINEN Wert ein. Wo der gebunden ist
    //     (`{}` = 'ok' bzw. 'fehlgeschlagen'), ist das vollstaendig; wo fremder Text steht
    //     (Ausnahmemeldungen, Basisnamen), ist es eine Stichprobe. Den AUSNAHMETEXT
    //     erschöpfend zu sondieren geht nicht — das bleibt Grenze. Fuer Basisnamen ist die
    //     einzige bekannte Schadensklasse die Namenskollision, und die ist gesondert
    //     (Test darunter); fiesere Basen (Randleerzeichen, `]`) tragen eigene Tests im
    //     Parser-Test.
    // (b) GESCHLOSSEN: gemessen wird seit #432 auch MIT Vorzustand — der zweite Durchgang
    //     unten samt PRAELUDIUM-Positivkontrolle deckt die drei zustandsabhängigen Zweige
    //     dauerhaft, statt in der Einzelstück-Messung zu #422 zu ruhen.
    // (c) GESCHLOSSEN: der Stichprobenwert `Demo` vertritt den Projektnamen; unter den
    //     reservierten Altprojekt-Namen ist die Kollisionsfläche festgenagelt (Test
    //     darunter: je Name, kind und Lage alle oder keine).
    // Absichtlich boesartige Werte gehoeren NICHT hierher: sie pruefen die Haertung der
    // Muster (#413/#416), nicht die Zusicherung 'ignoriert'.
    const haengt: string[] = []
    const leer = { transcribe: fest(parseJobPhases('transcribe', [])),
                   correct: fest(parseJobPhases('correct', [])),
                   fetch: fest(parseJobPhases('fetch', [])) }
    for (const [sig, e] of Object.entries(INVENTAR)) {
      // BEIDE Arten: 'gelesen_anderswo' heisst „ein ANDERER Verbraucher liest das" — fuer
      // `parseJobPhases` ist die Zeile genauso wirkungslos, und ohne diese Zeile verloeren
      // die 16 Formen aus #422/B5 ihre Abdeckung genau durch ihre Umklassifizierung.
      if (e.art !== 'ignoriert' && e.art !== 'gelesen_anderswo') continue
      expect(e.beispiel, `Beispielzeile fehlt fuer ${sig}`).toBeTruthy()
      for (const kind of ['transcribe', 'correct', 'fetch'] as const) {
        const mit = fest(parseJobPhases(kind, [e.beispiel!]))
        if (mit !== leer[kind]) haengt.push(`${sig} (${kind}) -> ${mit}`)
      }
    }
    expect(haengt).toEqual([])

    // ZWEITER DURCHGANG, MIT VORZUSTAND (#432): derselbe Vergleich, aber gegen das Präludium
    // — der drei zustandsabhängigen Zweige wegen (siehe PRAELUDIUM). Beide Lagen wie in der
    // Einzelstück-Messung: mit und ohne `[scope]`. Bis #432 stand das als Grenze (b) im
    // Kommentar; jetzt ist es eine dauerhafte Messung mit eigener Positivkontrolle (Test
    // darüber) — der Kommentar hält den nächsten Leser fest, dieser Durchgang den nächsten
    // Umbau.
    const praehaengt: string[] = []
    for (const [sig, e] of Object.entries(INVENTAR)) {
      if (e.art !== 'ignoriert' && e.art !== 'gelesen_anderswo') continue
      for (const kind of ['transcribe', 'correct', 'fetch'] as const) {
        for (const mitScope of [true, false]) {
          const prae = PRAELUDIUM(kind, mitScope)
          const mit = fest(parseJobPhases(kind, [...prae, e.beispiel!]))
          const basis = fest(parseJobPhases(kind, prae))
          if (mit !== basis) praehaengt.push(`${sig} (${kind}${mitScope ? '' : ', ohne scope'})`)
        }
      }
    }
    expect(praehaengt).toEqual([])
  })

  it('Kontextdiagnosen lesen erlaubte Basisnamen mit Phasenpraefix als Daten', () => {
    const formen = [...ernte().keys()].filter(f =>
      f.includes('Gesprächskontext und lokale ASR-Belege vorbereiten')
      || (f.toLowerCase().includes('zweiterkennung') && !f.includes('nicht verfügbar')))
    expect(formen).toHaveLength(2)
    for (const base of ['→ Korrigiere Test', '[active] S1', '[scope] S1']) {
      for (const form of formen) {
        const zeile = form.replace('{}', base)
          .replace('{}', 'Lokale Zweiterkennung aus passendem Cache geladen.')
        for (const kind of ['transcribe', 'correct', 'fetch'] as const) {
          for (const mitScope of [true, false]) {
            const vor = PRAELUDIUM(kind, mitScope)
            expect(fest(parseJobPhases(kind, [...vor, zeile])),
              `${base}: ${form} (${kind}, scope=${mitScope})`)
              .toBe(fest(parseJobPhases(kind, vor)))
          }
        }
      }
    }
  })

  it('das Präludium der Wirkungslos-Messung stellt den Vorzustand wirklich her (#432)', () => {
    // Die Positivkontrolle zum zweiten Durchgang darunter: verlöre eine Präludium-Zeile
    // ihre Wirkung (Druckform geändert, Zweig umgebaut), maesse der Durchgang wieder gegen
    // den leeren Zustand und bliebe gruen. JEDER der drei zustandsabhängigen Zweige muss
    // unter dem Präludium feuern — gemessen an seiner WIRKUNG, nicht an seiner Zeile, und
    // je mit der isolierten Zeile daneben, die nichts bewirkt (sonst wäre der Kontrast
    // eine Behauptung).
    const prae = PRAELUDIUM('transcribe', true)
    // Prozent-Zweig: schreibt in active[cursor] — ohne cursor wirkungslos.
    expect(parseJobPhases('transcribe', [...prae, '45%| m']).active.B).toMatchObject({ pct: 45 })
    expect(parseJobPhases('transcribe', ['45%| m']).active.B).toBeUndefined()
    // blockDone: braucht einen Blöcke-Eintrag (den setzt das Präludium). Seit #347 rechnet er
    // den laufenden Eintrag SOFORT nach — bis dahin wurde er erst über die folgende
    // Korrigiere-Zeile sichtbar, und genau darauf war die Zusatzzeile begründet. Sie bleibt
    // stehen, aber aus dem anderen Grund: der OHNE-Arm braucht sie, um überhaupt ein `pct` zu
    // haben (das Präludium endet auf 'diarize', also ohne Blockfortschritt). Die
    // unterscheidende Zusicherung für #347 selbst — Balken ohne folgende Korrigiere-Zeile —
    // steht in `src/lib/jobPhases.test.ts`, sie gehört zum Parser, nicht zum Vertrag.
    const mitBlock = parseJobPhases('transcribe',
      [...prae, '  ✓ B · Block 1/2 fertig', '→ Korrigiere B · Block 2/2 …'])
    const ohneBlock = parseJobPhases('transcribe', [...prae, '→ Korrigiere B · Block 2/2 …'])
    expect(mitBlock.active.B?.pct).toBe(50)
    expect(ohneBlock.active.B?.pct).toBe(0)
    // [done]: räumt nur eine laufende DIARISIERUNG auf — das Präludium endet auf 'diarize'.
    expect(parseJobPhases('transcribe', [...prae, '[done] B']).active.B).toBeUndefined()
    expect(parseJobPhases('transcribe', prae).active.B).toBeDefined()
  })

  it('Stichprobenwerte: „ignoriert" gilt für den Wert Demo, nicht für jeden Projektnamen — die Kombinationen stehen fest (#432)', () => {
    // Grenze (c) des Issues: je Platzhalter steht EIN Wert, und `Demo` vertritt den
    // PROJEKTNAMEN. Gemessen (Issue): heisst das Projekt `fetch`, setzt dieselbe Form unter
    // kind `fetch` `global:'download'` — die Werte tragen die Aussage. Gesondert werden die
    // Namen aus paths.RESERVIERTE_NAMEN — GEERNETET, nicht gespiegelt (Review F1 zu #432):
    // das Mengen-Literal in paths.py liest derselbe node:fs-Griff wie die Druckformen, und
    // der Gleichheits-Pin darunter macht die Richtung Python->TS LAUT — legt K1 ein sechstes
    // reserviertes Wort an (der Kommentar dort rechnet ausdrücklich mit Wachstum), wird dieser
    // Test rot, bis jemand seine Erwartungszeile bewusst anlegt. Seit dem Namensraum-Riegel
    // (K1 Glied 1) legt keiner der Namen ein NEUES Projekt mehr an, Altprojekte tragen sie
    // weiter, und ihre Klammerpraefixe sind
    // zeilengleich mit Parser-Marken bzw. der Job-Art — die Klasse aus #379/#396/#478.
    //
    // DIE STRUKTUR STATT DER LISTE: die Kollision ist formenhaft — sie haengt daran, DASS
    // eine Form mit `[<name>] ` beginnt, nicht an ihrem Inhalt. Eine Liste aller ~100
    // einzelnen Treffer waere Churn ohne Bewusstsein (jede INVENTAR-Aenderung schreibt sie
    // um). Festgenagelt ist deshalb je (Name, kind, Lage), OB alle sondierten Formen
    // kollidieren — und der Waechter feuert, wenn eine Form von ihren Geschwistern
    // ABWEICHT (Zweig geaendert, Form anders gebaut) oder eine bisher stille Kombination
    // zu kollidieren anfaengt (neues Parser-Verhalten).
    // Bewusst NICHT gesondert: der Ausnahmetext in den Platzhaltern. Er kann den
    // /FEHLER|Fehler|Error|Traceback/-Filter des Toasts treffen oder nicht — fremden Text
    // erschöpfend zu sondieren geht nicht, und die Klammer-Substitution aendert an ihm
    // nichts (`[fetch]` enthaelt keines der vier Woerter). Das bleibt die benannte Grenze.
    const ERWARTET: Record<string, string[]> = {
      // Die Erstbereichszeile frisst die ERSTE Projektzeile — der Zweig steht vor der
      // kind-Weiche, also in jedem kind; nur isoliert, mit Praeludium steht der echte
      // Bereich schon und spaetere [scope]-Zeilen fallen durch.
      scope: ['transcribe/isoliert', 'correct/isoliert', 'fetch/isoliert'],
      // Der Nachtrag wirkt nur mit GESETZTEM Bereich und steht hinter der kind-Weiche —
      // also die zwei correct-Dialekt-kinds, nur mit Vorzustand.
      'scope+': ['transcribe/mit Vorzustand', 'correct/mit Vorzustand'],
      // `[active] x` buchtet den Zeilenrest in `gesehen` — hinter der kind-Weiche, in
      // beiden Lagen (der Zweig braucht keinen Vorzustand, wird aber vom leeren Ergebnis
      // genauso getragen wie vom vollen).
      active: ['transcribe/isoliert', 'correct/isoliert', 'transcribe/mit Vorzustand', 'correct/mit Vorzustand'],
      // Der [fetch]-Zweig stellt global auf 'download' — nur im eigenen kind, und nur
      // isoliert sichtbar (mit laufender Aufnahme maskiert active das global-Feld).
      fetch: ['fetch/isoliert'],
      // `[done] x` raeumt nur eine laufende Diarisierung des GENAUEN Namens auf — der
      // Zeilenrest WIRD als Basisname gelesen (jobPhases.ts loescht active[rest]), ist nur
      // im Pruefharness nie der eine diarisierende Basis 'B'. Die Leerzeile ist damit
      // HARNESS-AKZIDENTELL, nicht formenhaft wie bei den Geschwistern: eine kuenftige
      // Form, deren Klammerrest ein nacktes Wort ist, dreht diese Zeile rot — dann bewusst
      // entscheiden, nicht die Begründung hier verbiegen (Review F3 zu #432).
      done: [],
      // Gewoehnliche Projektzeilen enthalten hier kein gueltiges Stage-JSON.
      'correction-stage': [],
    }
    // Der Ernte-Pin: ERWARTETs Schluessel MUESSEN der Python-Menge entsprechen. Sensor
    // gegen die leere Ernte inklusive (kaputter Pfad, umgebautes Literal ⇒ rot statt still).
    const reserviertQuelle = fs.readFileSync(path.join(WURZEL, 'webtool', 'paths.py'), 'utf-8')
      .match(/RESERVIERTE_NAMEN = \{([^}]*)\}/)?.[1] ?? ''
    const reserviert = [...reserviertQuelle.matchAll(/["']([^"']+)["']/g)].map((m) => m[1])
    expect(reserviert.length).toBeGreaterThanOrEqual(5)
    expect(Object.keys(ERWARTET).sort()).toEqual([...reserviert].sort())
    // Beleg der zitierten Messung (Bot-Warnung „Behauptung Oder Messung" zu PR #498): der
    // Kommentar oben nennt als Mechanismus global:'download' — die Matrix darunter misst
    // nur DASS sich der Zustand aendert. Hier ist der Mechanismus selbst gepinnt, mit der
    // Form, die das Issue dafür gemessen hat.
    const fetchSonde = INVENTAR['[{}] -> {}'].beispiel!.replace(/^\[[^\]]*\]/, '[fetch]')
    expect(parseJobPhases('fetch', [fetchSonde]).global).toBe('download')
    const sondiert = Object.entries(INVENTAR)
      .filter(([sig, e]) => (e.art === 'ignoriert' || e.art === 'gelesen_anderswo') && sig.startsWith('[{}] '))
      .map(([sig]) => sig)
    // Sensor gegen die leere Sonde: gaebe es nichts zu sondieren, stünde gruen gegen gruen.
    expect(sondiert.length).toBeGreaterThanOrEqual(10)
    const alle = [...sondiert].sort()
    for (const [name, kombis] of Object.entries(ERWARTET)) {
      for (const kind of ['transcribe', 'correct', 'fetch'] as const) {
        for (const mitVorzustand of [false, true]) {
          const lage = `${kind}/${mitVorzustand ? 'mit Vorzustand' : 'isoliert'}`
          const treffer: string[] = []
          for (const sig of sondiert) {
            const sonde = INVENTAR[sig].beispiel!.replace(/^\[[^\]]*\]/, `[${name}]`)
            const prae = PRAELUDIUM(kind, true)
            const mit = fest(mitVorzustand ? parseJobPhases(kind, [...prae, sonde]) : parseJobPhases(kind, [sonde]))
            const basis = fest(mitVorzustand ? parseJobPhases(kind, prae) : parseJobPhases(kind, []))
            if (mit !== basis) treffer.push(sig)
          }
          expect(treffer.sort(), `Projekt '${name}', ${lage}`).toEqual(kombis.includes(lage) ? alle : [])
        }
      }
    }
  })

  it('jede Beispielzeile passt noch zu ihrer geernteten Form', () => {
    // Bindet die von Hand geschriebenen Beispiele an die geerntete Wahrheit: die festen Teile
    // der Signatur muessen der Reihe nach im Beispiel vorkommen. Ohne das koennte ein Beispiel
    // eine Form beschreiben, die es so nicht mehr gibt — und der Test darueber bliebe gruen,
    // waehrend er nichts mehr bewacht.
    const schief: string[] = []
    for (const [sig, e] of Object.entries(INVENTAR)) {
      if (!e.beispiel) continue
      let pos = 0
      for (const stueck of sig.split('{}')) {
        if (!stueck) continue
        const gefunden = e.beispiel.indexOf(stueck, pos)
        if (gefunden < 0) { schief.push(`${sig} -> ${e.beispiel}`); break }
        pos = gefunden + stueck.length
      }
    }
    expect(schief).toEqual([])
  })

  it('die geernteten Formen stammen aus JEDER Quelle', () => {
    // Negativkontrolle zur Ernte selbst: ein kaputter Pfad oder ein zu enger Parser liefert
    // eine leere oder halbe Menge, und die beiden Tests darueber waeren dann gruen, ohne je
    // etwas geprueft zu haben — dieselbe Falle wie ein Fixture, das nie geladen wird.
    // Je Datei geprueft, nicht ueber die Summe: eine unlesbare Quelle verschwaende sonst hinter
    // den 90+ Fundstellen der anderen (seit #409 sind es sechs statt drei).
    const orte = [...ernte().values()].flat()
    for (const { datei } of QUELLEN) expect(orte.some((o) => o.startsWith(datei))).toBe(true)
    expect(orte.length).toBeGreaterThan(80)
  })

  it('eine unlesbare print(-Form wird gemeldet statt still verschluckt (#410)', () => {
    // Der UNLESBAR-Sentinel war ein WAECHTER OHNE SENSOR: 95 print(-Zeilen in den QUELLEN, alle
    // 95 lesbar geerntet, 0 Ausloeser — und die Gegenprobe (Zweig ersatzlos entfernt) liess alle
    // vier Tests gruen. (Bis #554 war er zusaetzlich fuer den BUILD unsichtbar, weil diese
    // Datei in keinem tsconfig-`include` stand. Das gilt nicht mehr — siehe Dateikopf; der
    // Satz stand hier noch, nachdem der Grund weggefallen war.)
    // Geprueft wird deshalb der ERNTER, nicht die Quellen: haengte der
    // Waechter daran, dass irgendwann jemand ein `print(meldung)` schreibt, waere er wieder
    // ungeprueft, bis genau das passiert.
    expect(ersteZeichenkette('    print(meldung)')).toBeNull()
    expect(ersteZeichenkette('    print(')).toBeNull()
    // PFLICHT, keine Zugabe: ohne sie bliebe der Test gruen, wenn der Ernter gar nichts mehr
    // liest — und dann waere jede Form unklassifiziert, ohne dass ein Test es sagt.
    expect(ersteZeichenkette('    print(f"[{name}] fertig")')).toBe('[{name}] fertig')

    // Zweite Haelfte: der Ernter muss den Sentinel auch WIRKLICH eintragen. Die drei
    // Zusicherungen oben pruefen nur `ersteZeichenkette`; der Zweig, der daraus einen
    // Inventareintrag macht, bliebe ohne diese Zeilen genauso unbeobachtet wie zuvor.
    const formen = new Map<string, string[]>()
    formenAusZeilen('x.py', ['    print(meldung)', '    print(f"[{n}] fertig {b}: {s}")'], formen)
    expect(formen.get(UNLESBAR)).toEqual(['x.py:1'])
    expect(formen.get('[{}] fertig {}: {}')).toEqual(['x.py:2'])

    // Der EMITTER-Parameter hat einen eigenen Offsetpfad (`j = i + ruf.length`), und mit
    // `print(` allein faellt ein Fehler dort nicht auf — `sag(` ist zwei Zeichen kuerzer.
    const sag = new Map<string, string[]>()
    formenAusZeilen('w.py', [
      '    sag(f"{pct}%| {modell}")',
      '    sag = onLine or (lambda z: print(z, flush=True))',
    ], sag, 'sag(')
    expect(sag.get('{}%| {}')).toEqual(['w.py:1'])
    expect(sag.has(UNLESBAR)).toBe(false)

    // Die zweite Haelfte von #432: die Senke ist kein blinder Fleck mehr, sondern wird im
    // `print(`-Eintrag derselben Datei UEBERSPRUNGEN. Drei Zusicherungen, jede mit eigener
    // Mutation: (1) die Senkenzeile loest KEINEN Sentinel aus und hinterlaesst GAR KEINEN
    // Eintrag, (2) ein echtes direktes `print(f"…")` daneben wird geerntet — die Tuer, die
    // bis #432 offen stand —, (3) ein `print(meldung)` ohne Anfuehrungszeichen schlaegt
    // weiter an. Und der Matcher ist selbstueberwachend: passt er nicht mehr auf die
    // Senkenform, faellt die Zeile in die Ernte und schlaegt UNLESBAR (Test 1 rot) — die
    // Ausnahme kann nicht still verfallen.
    const druck = new Map<string, string[]>()
    formenAusZeilen('w.py', [
      '    sag = onLine or (lambda z: print(z, flush=True))',
      '    print(f"[{name}] fertig")',
      '    print(meldung)',
    ], druck, 'print(', SENKE)
    expect(druck.get(UNLESBAR)).toEqual(['w.py:3'])
    expect(druck.get('[{}] fertig')).toEqual(['w.py:2'])
    expect(druck.size).toBe(2)

    // Und die dritte Haelfte der Zusage: der Sentinel darf NICHT im INVENTAR stehen. Stuende er
    // dort, waere er klassifiziert — der Gleichheitstest oben bliebe bei einer unlesbaren Form
    // gruen, und genau das soll er nicht.
    expect(Object.keys(INVENTAR)).not.toContain(UNLESBAR)
  })
})

// ═══ Fixture-Wache: keine erfundene Protokollzeile in einer Testdatei ═══════════════════
//
// WARUM ES SIE GIBT — und was sie ausdruecklich NICHT kann. Beides gemessen am 2026-09-05.
//
// Der Anlass waren zwei erfundene Zeilen in Fixtures. Die naheliegende Abwehr — "jede
// Fixture-Zeile muss zu einer Erzeuger-Form passen" — haette KEINE davon gefangen:
// `prep: 1 Datei(en) getaggt in /x` IST eine gueltige Form (correct.cmd_prep). Falsch war
// allein, dass der GESTAFFELTE Lauf sie nie druckt — er ruft `prep_single`
// (transcribe.transcribe_project, schweigt bei Erfolg), waehrend die Form aus `cmd_prep` stammt, und das
// ruft nur der CLI-Unterbefehl (correct.main). Dieselbe Sorte Fehler beim zweiten Fall:
// `[autocorrect] KI-Phase uebersprungen — {}` traegt einen freien Platzhalter, ein
// erfundener Grund passt also immer hinein.
//
// DREI Wege, diese Pfad-Eigenschaft maschinell zu pruefen — alle gemessen tot:
//   (1) `kind` am INVENTAR-Eintrag: nur 15 von 112 Eintraegen tragen es, und der Default
//       'correct' ist fuer die `[autocorrect]`-Formen nachweislich falsch — die druckt
//       transcribe.transcribe_project. Ein Waechter darauf schluege an einer RICHTIGEN Fixture an.
//   (2) Quelldatei -> Job-Art: `→ Korrigiere` kommt aus correct._correct_one und steht trotzdem
//       in transcribe-Laeufen, weil der gestaffelte Weg in correct.py hineinruft.
//   (3) Aufrufgraph: waere richtig und ist kein Testmittel.
// Diese Haelfte bleibt also ungedeckt, und der Weg dorthin ist der Messstand — eine Fixture,
// die einen ganzen Lauf behauptet, wird aufgezeichnet, nicht getippt.
//
// WAS BLEIBT und billig ist: eine Zeile, die zu GAR KEINER Form passt. Die Klasse ist hier
// live — siehe die Konstante POSITIVKONTROLLE unten. Sie ist nicht nur Baseline-Eintrag,
// sondern seit dem gegnerischen Review zu diesem PR auch eine ZUSICHERUNG: kein Muster darf
// sie treffen. Ohne die haette ein zu breites Muster die Wache gruen verstummen lassen —
// `neu` und `duenn` werden dabei KLEINER, nicht groesser.
// Die zwei Faelle, die hier bis #567 standen (`prep: 1 Datei(en) vorbereitet`,
// `[fetch] geladen: {}`), sind repariert — ihre Fixturen tragen jetzt die Form, die der
// Erzeuger wirklich druckt.
//
// VERTRAG wie scripts/ruff_riegel.py und scripts/mypy_riegel.py: was heute abweicht, ist
// eingefroren; NEUES wird rot; Behobenes meldet nur, dass die Baseline hinterherhaengt —
// ein Riegel, der das Aufraeumen bestraft, wird umgangen.

/** Testdateien, deren Protokoll-Fixtures gegen die Erzeuger gehalten werden — mit einem
 *  MINDESTERTRAG je Datei. Eine Summe reicht dafuer nicht: bei einem Gesamtdeckel duerfen
 *  fuenf der SECHS Dateien einzeln stumm werden, weil `jobPhases.test.ts` allein 364 der 450
 *  Zeilen traegt. Genau diese Luecke hatte die erste Fassung, und die Mutationsprobe mass die
 *  leichte Haelfte (sie benannte ausgerechnet die grosse Datei um). Die Zahlen sind heutige
 *  Ertraege mit Luft nach unten; wer eine Datei umbaut, zieht sie mit.
 *  (Der Satz nannte bis #564 „vier der fuenf" und „297" — beides war vor der Verbreiterung
 *  richtig und danach nicht mehr.) */
const FIXTURE_DATEIEN: [string, number][] = [
  // Ertraege nach der Verbreiterung aus #564, gemessen: 371 -> 450 Zeilen. Die Boeden folgen
  // dem bisherigen Verhaeltnis (rund zwei Drittel); wo die Ernte unveraendert blieb, bleibt
  // auch der Boden stehen.
  ['jobPhases.vertrag.test.ts', 6],           // Ertrag 9 (vorher 4)
  ['src/lib/jobPhases.test.ts', 240],         // Ertrag 364 (vorher 296)
  ['src/hooks/useActiveJob.test.tsx', 30],    // Ertrag 45 (vorher 41)
  ['src/hooks/useJobAusgang.test.tsx', 12],   // Ertrag 21, unveraendert
  ['src/pages/ProjectWorkspace.test.tsx', 6], // Ertrag 9, unveraendert
  // Fehlte bis #564 GANZ — eine sechste Datei mit Protokoll-Fixturen, die nie jemand
  // eingetragen hat. Die Wache meldete ueber sie also nicht bloss zu wenig, sondern nichts.
  // Boden EXAKT auf dem Ertrag: bei zwei Zeilen ist jede Abweichung eine Aussage.
  ['src/hooks/useOsFortschritt.test.tsx', 2],
]

/* WARUM DIESE LISTE VON HAND GEFUEHRT WIRD und nicht aus einem Scan ueber alle Testdateien
 * entsteht — gemessen beim Bau von #564, weil genau das der naheliegende Riegel gegen die
 * Luecke waere, die #564 behoben hat (eine sechste Datei fehlte, und nichts sagte es):
 *
 * Zensus ueber alle 60 nicht gelisteten Testdateien, MIT den vier Regeln gerechnet: 58
 * ernten null Zeilen, ZWEI ernten etwas — und beide das Falsche.
 *   `src/lib/api.test.ts` (1): eine URL. `fetchUrls('p', ['https://youtu.be/x'])` in Zeile 64
 *   hat dieselbe Gestalt wie ein Fixture-Aufruf und ist ein API-Aufruf.
 *   `src/components/Notizen.test.tsx` (3): Release-Notiz-MARKDOWN aus einem const-Array.
 * Ein Rundum-Scan verlangte also Baseline-Eintraege fuer eine URL und drei Zeilen Markdown.
 * (Die erste Fassung dieses Absatzes zaehlte mit den ALTEN zwei Regeln und kam auf `acht
 * null, eine mit Ertrag` — der gegnerische Pruefer hat die fehlende Datei gefunden.)
 *
 * Die Aufteilung ist also bewusst: die DATEIEN sind ein Opt-in (dies hier), die BAUFORMEN
 * darin ein Opt-out (KEINE_FIXTURE). Preis, benannt: eine neue Fixture-Datei muss von Hand
 * eingetragen werden — genau der Fehler, den #564 behoben hat, bleibt also wiederholbar. */

/** tqdm kommt von faster-whisper ueber stderr, nicht aus einem `print(` in QUELLEN — es KANN
 *  keinen Inventar-Eintrag haben. Die einzige bewusste Ausnahme. */
const FREMDZEILE = /^\s*\d{1,3}%\|/

/** Eingefroren am 2026-09-05. Ein Eintrag hier heisst „diese Zeile trifft kein Muster", und
 *  dafuer gibt es VIER verschiedene Gruende — sie sind verschieden schlimm, und die Liste
 *  sagt NICHT, welcher Eintrag welchen hat (das ist je Zeile zu entscheiden, nicht pauschal):
 *
 *  (1) KUERZUNG — der Test schreibt nur so viel Zeile, wie seine Zusicherung braucht, der
 *      Parser reagiert ohnehin auf das Praefix (`apply: A -> edit.json`, `→ Glossar …`:
 *      correct._glossary druckt `→ Glossar (gemeinsame Namen/Begriffe) …`).
 *  (2) ERNTEGRENZE (seit #566) — die Zeile HAT einen Erzeuger, aber ein `${…}` verdeckt genau
 *      das Stueck, an dem die Form sie erkennen wuerde.
 *  (3) FORM AUSSER DIENST — der Erzeuger existiert und traefe die Zeile per Praefix, seine
 *      Form steht aber in OHNE_FESTES_STUECK und prueft deshalb gar nichts. Die groesste
 *      Gruppe hier: `A: 300 Segmente → …` (correct._correct_file druckt zwei fuehrende Leerzeichen,
 *      der Test schreibt keine) und die POSITIVKONTROLLE (derselbe Erzeuger, drei Leerzeichen,
 *      weil der Basisname dort selbst mit einem beginnt).
 *  (4) ECHTE ABWEICHUNG — im ganzen Python-Baum kein Erzeuger, auch kein Praefix-Treffer einer
 *      ausgefilterten Form: `starte…` und `spaet`.
 *
 *  Die Grenze zwischen (3) und (4) ist die teuerste hier, und sie wurde in diesem PR ZWEIMAL
 *  falsch gezogen: sowohl der Kommentar von vorher als auch der gegnerische Pruefer hielten
 *  die POSITIVKONTROLLE fuer eine Zeile OHNE Erzeuger. Wer hier etwas einordnet, sucht nicht
 *  nach einer identischen Form, sondern nach einer, die als PRAEFIX passt — und sieht nach,
 *  ob sie in OHNE_FESTES_STUECK steht.
 *
 *  Seit #567 sind ZWEI Eintraege der Sorte (4) weg, weil ihre Fixturen repariert wurden:
 *  `prep: 1 Datei(en) vorbereitet` traegt jetzt `getaggt in {tdir}` (correct.cmd_prep),
 *  `[fetch] geladen: {}` jetzt `[fetch] fertig {base}` (fetch.download_one — die Zeile JE Download;
 *  die Endbilanz in `fetch.main` war nie gemeint). Beide Tests blieben gruen: der eine prueft
 *  `global === 'prep'` am Praefix, der andere, dass der Grund auf die FEHLER-Zeile zeigt und
 *  nicht auf die Erfolge danach — und `[fetch] fertig {}` IST die echte Erfolgszeile.
 *  Was die Fixture damit NICHT wird: ein echter Strom. `prep: … getaggt in` druckt nur
 *  `cmd_prep` (correct.main), der gestaffelte Lauf ruft `prep_single` und schweigt — die
 *  ZUSAMMENSETZUNG einer Fixture prueft diese Wache nicht und behauptet es auch nirgends
 *  (siehe die drei toten Wege oben). Repariert ist die FORM, nicht die Dramaturgie. */
/** Die Zeile, an der die Wache beweist, dass sie ueberhaupt etwas ABLEHNT.
 *
 *  Sie hat einen Erzeuger, und das ist der Punkt: `correct._correct_file` druckt `f"  {base}: …"`,
 *  der Test in `jobPhases.test.ts` faehrt den Basisnamen `' Interview'` MIT fuehrendem
 *  Leerzeichen — zwei plus eins macht drei. Ihre Form `'  {}: {} Segmente → …'` traefe sie
 *  per Praefix mueheLOS; sie steht nur deshalb in der Baseline, weil genau diese Form in
 *  OHNE_FESTES_STUECK liegt und damit gar nicht prueft.
 *
 *  Deshalb ist sie die richtige Kontrolle: faellt `traegtEinFestesStueck` aus der Wache, kommt
 *  ihre eigene Form zurueck und trifft sie — die Zusicherung wird rot. Sie misst also nicht
 *  „es gibt eine erfundene Zeile", sondern „der Filter greift wirklich".
 *  (Die erste Fassung dieses Kommentars nannte sie „ohne Erzeuger". Das war falsch, und der
 *  gegnerische Pruefer hatte es genauso falsch — gefunden hat es der kalte Zweitleser.)
 *
 *  Eigene Konstante, damit Baseline-Eintrag und Zusicherung EIN Literal teilen: zwei Kopien
 *  liefen beim naechsten Umbau auseinander, und dann prueft die Zusicherung eine Zeile, die
 *  es nicht mehr gibt — gruen, ohne etwas zu belegen. */
const POSITIVKONTROLLE = '   Interview: 540 Segmente → 4 Blöcke à max. 150'

const FIXTURE_BASELINE = new Set<string>([
  '→ Glossar …',
  '→ Glossar (…) …',
  'A: 300 Segmente → 2 Blöcke à max. 150',
  'A: 540 Segmente → 4 Blöcke à max. 150',
  '✓ A · Block 1/2 fertig',
  '✓ A · Block 2/2 fertig',
  '✓ A · Block 1/4 fertig',
  '✗ A · Block 1/2 ohne gültiges Ergebnis',
  '↷ A · Block 1/2 schon vorhanden',
  'prep: 1 Datei(en)',
  'prep: 3 Datei(en)',
  '[scope]\tD1',
  '[scope]\tA\tB\tC',
  '[Demo] fertig A: 12s, 30 Segmente',
  '[Demo] fertig B: 1s',
  'apply: A -> edit.json',
  'apply: X -> edit.json',
  'apply: SKIP A (waehrend des Laufs handbearbeitet)',
  // Sorte (2), Erntegrenze. Seit #566 erntet `literale` auch Template-Literale — und dabei
  // bleibt der `${…}`-Ausdruck als TEXT stehen. Diese Fixture schreibt
  // `apply: SKIP ${b} ${grund}`, und im Platzhalter `grund` steckt ALLES, woran die Form die
  // Zeile erkennen wuerde: nicht nur die runde Klammer, die alle drei echten Formen hinter
  // dem Basisnamen tragen, sondern auch der feste Text DAHINTER (`human_edited=true`,
  // `nicht lesbar: `, `waehrend des Laufs handbearbeitet; ` — correct.cmd_apply). Selbst
  // mit sichtbarer Klammer paesste die Zeile also auf keine der drei.
  // Reparabel WAERE sie: die Schleife in `jobPhases.test.ts` liesse sich zu drei echten
  // Zeilen ausrollen. Das ist eine Entscheidung ueber die BAUFORM des Nachbartests, nicht
  // ueber diese Wache — deshalb hier eingefroren und benannt statt dort umgebaut.
  'apply: SKIP ${b} ${grund}',
  '✗ Fehler bei B: LLM-Ausgabe ungueltig',
  'run: FEHLER — 0 von 3 versuchten Datei(en) korrigiert',
  'starte…',
  'spaet',
  // EINE Zeile, die vorher NUR ueber den Freibrief `'  {}'` durchkam (Review F1 zu PR #563) —
  // sie ist der Preis dafuer, dass er weg ist. Sie ist zugleich die POSITIVKONTROLLE der
  // Wache und steht deshalb oben als Konstante: der Test unten prueft, dass sie WIRKLICH
  // von keinem Muster getroffen wird.
  POSITIVKONTROLLE,
  // (Die zwei `[diagnose]`-Zeilen standen hier bis #568. Sie waren nie falsch — die FORM
  //  trug den Tabulator als Escape und konnte sie deshalb nicht treffen. Behoben an der
  //  Ernte statt hier eingefroren; die Wache stellt jetzt ein Zertifikat ueber die richtige
  //  Form aus.)

  // ── Ab hier: erst mit #564 SICHTBAR geworden. Die Zeilen sind nicht neu, die Ernte war
  //    blind fuer ihre Bauform (const-Arrays, Helferaufrufe, `push`). ──

  // Sorte (3), Form ausser Dienst: Erzeuger ist correct._correct_file, seine Form
  // `'  {}: {} Segmente → …'` steht in OHNE_FESTES_STUECK und prueft damit nichts. Die Tests
  // schreiben die Zeile ohne die zwei fuehrenden Leerzeichen bzw. gekuerzt.
  'B: 4 Segmente → 2 Blöcke à max. 150',
  'A: 600 Segmente → 4 Blöcke à max. 150',
  'A: 300 Segmente → 2 Blöcke',

  // (Hier standen kurz die zwei Haelften der Phasenbilanz, mit der Begruendung „aus zwei
  //  Literalen zusammengesetzt, zusammengesetzt wuerde sie passen". Die zweite Haelfte war
  //  FALSCH — gemessen: `correct.cmd_run` druckt `glossar · pipeline · gesamt`, die Fixture
  //  trug `diarisieren · vorbereiten · glossar · korrigieren`, eine Form, die es seit #399
  //  (`da647e1`) nicht mehr gibt. Also Sorte (4), nicht (2), und damit reparierbar wie in
  //  #567: die Fixture traegt jetzt die echte Form in EINEM Literal. Gefunden vom
  //  gegnerischen Pruefer, der die Behauptung gegen den Erzeuger gehalten hat.)

  // FREMDAUSGABE — dieselbe Klasse wie der tqdm-Balken in FREMDZEILE, nur als exakte Zeilen
  // statt als Muster: `jobs.py` mischt stderr in denselben Strom, und torch schreibt dort
  // Warnungen und Traceback-Zeilen. Sie KOENNEN keinen Inventar-Eintrag haben, weil sie aus
  // keinem `print(` in QUELLEN stammen. Bewusst als Liste und nicht als zweiter Zweig in
  // FREMDZEILE (das ist EIN Regex, der tqdm-Balken): ein Muster auf Traceback- oder
  // Warnungszeilen waere breit genug, um echte Protokollzeilen mitzunehmen.
  '  warnings.warn(',
  'UserWarning: std(): degrees of freedom is <= 0',
  'W0827 21:23:19.042000 126312 torch\\utils\\flop_counter.py:29] triton not found',
  'Traceback (most recent call last):',
  '  File "E:\\...\\torch\\_ops.py", line 1503, in load_library',
  'OSError: Could not load this library: libtorchcodec_core8.dll',
])

/** Die Form als PRAEFIX der Zeile, Platzhalter frei. Praefix, weil ein INVENTAR-Schluessel
 *  die ERSTE Zeichenkette eines `print(` ist — bei mehrteiligen Ausgaben also nur ihr Anfang.
 *  Bewusst OHNE Kuerzungs-Toleranz in der Gegenrichtung: "die Zeile endet frueher" liesse
 *  sich nicht von "die Zeile hat einen anderen Schwanz" unterscheiden, und mit ihr passte
 *  `{}%| {}` (erstes Literal leer) auf jede beliebige Zeichenkette — gemessen: 0 Funde bei
 *  zwei bekannt vorhandenen Faellen. */
function alsPraefix(form: string): RegExp {
  const teile = form.split('{}').map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  return new RegExp('^' + teile.join('[^\\n]*'))
}

/** Eine Form, deren erstes festes Stueck nur aus Leerraum besteht, stellt ein Zertifikat
 *  ueber JEDE eingerueckte Zeile aus: `'  {}'` (correct.py druckt so) wird zu `^  [^\n]*`,
 *  und damit hat `'  Korrektur von A ist explodiert'` einen "Erzeuger". Betroffen waere die
 *  ganze eingerueckte Formenfamilie aus correct.py — also genau die Blockzeilen, die die
 *  Baseline fuellen. Der Docstring von `alsPraefix` wehrt dieses Problem fuer `{}%| {}`
 *  ausdruecklich ab und hatte es hier uebersehen (gegnerischer Review, F1, gemessen).
 *
 *  Sie fliegen deshalb aus der Musterliste. Der Preis steht in der Baseline: die Zeilen,
 *  die NUR ueber sie passten, brauchen dort einen Eintrag — lieber ein sichtbarer Eintrag
 *  als ein unsichtbarer Freibrief. */
function traegtEinFestesStueck(form: string): boolean {
  return form.split('{}')[0].trim() !== ''
}

/** Die Formen, die `traegtEinFestesStueck` heute aus der Wache wirft — namentlich, weil das
 *  Filtern sonst STILL waechst (#565). Der Filter ist richtig (Begruendung oben), aber er
 *  urteilt ueber die Form, nicht ueber die Absicht: eine SIEBTE Form dieser Art kaeme
 *  lautlos dazu, die Wache prueft danach weniger, und nichts wird rot.
 *
 *  Der Extremfall macht das scharf: eine Form `{}` oder `{}{}` — ein Erzeuger, dessen erste
 *  Zeichenkette ein reiner Platzhalter ist — faellt hier ebenfalls heraus. Ohne diese Liste
 *  bliebe die Wache dabei gruen, obwohl sie danach fuer JEDE Fixture-Zeile einen "Erzeuger"
 *  faende. Der Test unten prueft deshalb GLEICHHEIT, nicht Teilmenge und nicht die Anzahl.
 *
 *  Herkunft, nachgesehen statt vermutet: die ersten beiden sind tqdm-Balken aus
 *  `whispercpp.py` (die Zeile beginnt mit dem Prozentwert), von den uebrigen vier kommen
 *  ZWEI aus `correct._correct_file` und `correct._run_claude` und ZWEI aus
 *  `transcribe._transkribiere_datei` und `transcribe.main` — hier
 *  stand „die eingerueckte Familie aus correct.py", und wer die Liste danach pflegt, sucht
 *  in der falschen Datei. */
const OHNE_FESTES_STUECK: string[] = [
  '{}%| Sprachmodell',
  '{}%| {}',
  '  {}: {} Segmente → {} Blöcke à max. {}',
  '  {}',
  '  {}  ({} Audio)',
  '  {}: {} Fenster, ',
]

/** Der geklammerte Block ab `pos` (zeigt auf `auf`) bis zur passenden `zu`. Ein Regex reicht
 *  hier NICHT: er bricht am ersten `]`, und das steht in `'[scope] A'` mitten in einer
 *  Zeichenkette.
 *
 *  Seit #564 auch fuer RUNDE Klammern: `PRAELUDIUM` baut seine Fixture ueber
 *  `zeilen.push('…', '…')` statt ueber ein Array-Literal, und die Argumentliste zaehlt sich
 *  genauso. Ein zweiter Zaehler daneben waere derselbe Code mit zwei Zeichen Unterschied. */
function klammerAb(quelle: string, pos: number, auf = '[', zu = ']'): string {
  let tiefe = 0
  for (let i = pos; i < quelle.length; i++) {
    const c = quelle[i]
    if (c === "'" || c === '"' || c === '`') {
      const q = c
      for (i++; i < quelle.length && quelle[i] !== q; i++) if (quelle[i] === '\\') i++
      continue
    }
    if (c === auf) tiefe++
    else if (c === zu && --tiefe === 0) return quelle.slice(pos, i + 1)
  }
  return ''
}

/** Echte Literale ALLER DREI Quotierungen. Ein `'…'`-Muster allein zog `Demo` aus dem Inneren
 *  von "run: 3 Datei(en) in Projekt 'Demo'" heraus und meldete es als unbekannte Zeile.
 *
 *  Backticks kamen mit #566 dazu, und sie sind die riskante Form, nicht eine seltene: ein
 *  Template-Literal ist genau das, was man schreibt, wenn eine Protokollzeile einen variablen
 *  Anteil hat. Der `${…}`-Ausdruck bleibt dabei als TEXT stehen — das traegt, weil
 *  `alsPraefix` jeden Platzhalter zu `[^\n]*` macht und ihn damit ueberspringt. Ein Ausdruck
 *  mit einem Anfuehrungszeichen darin (`${x ? "a" : "b"}`) wird als Inhalt mitgelesen; heute
 *  kommt das nicht vor, und die Fehlerrichtung waere die laute (die Zeile faende keinen
 *  Erzeuger und der Test sagte es). */
function literale(block: string): string[] {
  const aus: string[] = []
  for (let i = 0; i < block.length; i++) {
    const c = block[i]
    if (c !== "'" && c !== '"' && c !== '`') continue
    let s = ''
    for (i++; i < block.length && block[i] !== c; i++) {
      if (block[i] === '\\') { s += block[i] + block[i + 1]; i++ } else s += block[i]
    }
    aus.push(s)
  }
  return aus
}

/** `\t` steht im Quelltext als zwei Zeichen, zur Laufzeit ist es ein Tabulator. */
function entschluesselt(s: string): string {
  return s.replace(/\\(.)/g, (_, c: string) => (c === 't' ? '\t' : c === 'n' ? '\n' : c))
}

/** Ersetzt Kommentare durch Leerzeichen — LAENGENTREU, damit die Fundstellen der
 *  Suchausdruecke weiter in denselben Text zeigen.
 *
 *  Ohne diesen Schritt ist die Ernte auf drei Wegen blind, die ersten beiden unabhaengig
 *  gefunden (gegnerischer Pruefer F7, CodeRabbit-Bot als Major), der dritte ist #574:
 *    * ein Blockkommentar zwischen Komma und `[` laesst den Aufruf nicht finden, weil dort
 *      nur Leerraum erlaubt ist (ein Beispiel steht im Test, nicht hier: das schliessende
 *      Kommentarzeichen beendete diesen Absatz mittendrin — einmal passiert, Parse-Fehler,
 *      und ALLE Tests der Datei liefen daraufhin gar nicht);
 *    * `lines: ['gueltig', // ]` beendet die Klammerzaehlung im Kommentar — alles danach
 *      faellt aus der Ernte, und die erfundene Zeile bleibt unentdeckt;
 *    * ein REGEX-LITERAL mit Anfuehrungszeichen verschiebt die Paarung aller folgenden
 *      Quotes (Paritaet): ein Kommentar in der falschen Spanne wird nicht gestrippt,
 *      sein `]` bricht die Klammerzaehlung, und die Zeile dahinter faellt aus der Ernte.
 *      Die Muster der Ernte selbst sind solche Regexe — der Fleck sass unmittelbar vor
 *      dem Code, der ihn ausnutzt.
 *  Der dritte Weg ist in den geernteten Dateien real: Zensus am 2026-09-10 mit der
 *  eingebauten Heuristik — 2 Regex-Literale mit Quote, beide in DIESEM Datei (die
 *  Erntemuster selbst; der Fleck sass unmittelbar vor dem Code, der ihn ausnutzt;
 *  dreifach unabhaengig gezaehlt). Eine GESAMTzahl steht bewusst nicht hier: drei
 *  Zaehlfassungen derselben Heuristik lieferten 84, 81 und 83 — die Gesamtzahl driftet
 *  mit der Zaehlmethode, die Quote-Treffer nicht. Die Zahl 17 aus Issue #574 ist unter
 *  diesem Kriterium nicht reproduzierbar; welche Form dort gezaehlt wurde, steht nicht
 *  im Repo. GRENZE, ehrlich: erkannt wird der Regex nur an Akzeptlistepositionen (siehe
 *  unten) — etwa return /x'/ (letzte bedeutungstragende Zeichen: Buchstaben) bleibt
 *  Division und kippt die Paritaet; `letzte` wird an Zeilenumbruechen nicht
 *  zurueckgesetzt, ein Regex am Zeilenanfang nach einer Wortzeile ebenfalls. Beide
 *  Blindformen sind GEMESSEN nicht praesent (Superset-Sonde, 0 Kipper in allen sechs
 *  Dateien, gegnerischer Review); der ABGERISSENE Zweig hat dafuer zwei unschaedliche
 *  Live-Treffer in ProjectWorkspace.test.tsx (Zeilenende der Routen-JSX). */
export function ohneKommentare(quelle: string): string {
  let aus = ''
  // Letztes bedeutungstragendes Zeichen VOR dem aktuellen Schraegstrich — entscheidet
  // Regex gegen Division (#574): ein `/` beginnt ein Literal nach `( , = : [ ! & | ? { } ;`
  // oder am Anfang, nach einem Wortzeichen oder schliessenden Quote ist es Division.
  // Nach einem Regex gilt `x` (Wortzeichen): `re / 2` bleibt Division.
  let letzte = ''
  for (let i = 0; i < quelle.length; i++) {
    const c = quelle[i]
    if (c === "'" || c === '"' || c === '`') {          // Zeichenkette unangetastet lassen
      const q = c
      aus += c
      for (i++; i < quelle.length && quelle[i] !== q; i++) {
        if (quelle[i] === '\\') { aus += quelle[i] + (quelle[i + 1] ?? ''); i++ }
        else aus += quelle[i]
      }
      aus += quelle[i] ?? ''
      letzte = q
      continue
    }
    if (c === '/' && quelle[i + 1] === '/') {
      while (i < quelle.length && quelle[i] !== '\n') { aus += ' '; i++ }
      aus += quelle[i] ?? ''                             // der Umbruch bleibt stehen
      continue
    }
    if (c === '/' && quelle[i + 1] === '*') {
      const ende = quelle.indexOf('*/', i + 2)
      const bis = ende < 0 ? quelle.length : ende + 2
      for (; i < bis; i++) aus += quelle[i] === '\n' ? '\n' : ' '
      i--
      continue
    }
    // REGEX-LITERAL: Koerper samt Anfuehrungszeichen darin konsumieren — genau die
    // Quotes sind der Paritaetskiller. In einer Zeichenklasse [...] schliesst `/` das
    // Muster nicht. Ein Zeilenumbruch beendet es ohne Schliesser: dann ist die Zeile
    // kein Literal, und der Rest bleibt Code (die Ernte liest zeilenweise; ein
    // abgerissenes Muster beschreibt die eigene Zeile falsch). `letzte` wird dabei
    // BEWUSST nicht am Umbruch zurueckgesetzt: eine Division ueber Zeilengrenze
    // (x = a\n/ b) ist seltener als ein Regex am Zeilenanfang, aber beide sind legal —
    // die Akzeptliste entscheidet, und ihre Grenze steht im Kopfkommentar dieser
    // Funktion.
    if (c === '/' && (letzte === '' || '(,=:[!&|?{};'.includes(letzte))) {
      aus += c
      let klasse = false
      for (i++; i < quelle.length; i++) {
        const r = quelle[i]
        if (r === '\\') { aus += r + (quelle[i + 1] ?? ''); i++; continue }
        if (r === '\n') break
        if (r === '[') klasse = true
        else if (r === ']') klasse = false
        else if (r === '/' && !klasse) break
        aus += r
      }
      if (i < quelle.length && quelle[i] === '/') { aus += '/'; letzte = 'x' }
      else { aus += quelle[i] ?? ''; letzte = ' ' }      // abgerissen — Umbruch gehoert der Zeile
      continue
    }
    aus += c
    if (!/\s/.test(c)) letzte = c
  }
  return aus
}

/** Bezeichner, deren Arrays bzw. `push`-Aufrufe KEINE Protokoll-Fixturen sind (#564).
 *
 *  Sie liegen ALLE in dieser Datei, und das ist kein Zufall: sie ist die einzige, die
 *  Fixturen UND die Maschinerie der Wache enthaelt. In den fuenf anderen Dateien ist jedes
 *  Array und jeder push, den der Selektor durchlaesst, eine Fixture — gemessen, und die
 *  einzige `push`-Stelle dort (`useOsFortschritt.test.tsx (MeldungAttrappe)`,`meldungen.push(titel)`)
 *  faellt am Selektor heraus, weil ihr Argument keine Zeichenkette ist.
 *
 *  OPT-OUT und nicht Opt-in, und die Richtung entscheidet: ein vergessener Eintrag hier macht
 *  den Test ROT (die Zeile findet keinen Erzeuger) — ein vergessener Opt-in-Marker liesse eine
 *  Fixture STILL unbewacht, also genau den Fehler, gegen den #564 geschrieben ist. */
const KEINE_FIXTURE = new Set<string>([
  // Schluessel ist DATEI:NAME, nicht der blosse Name. Ein Name allein gaelte in allen sechs
  // Dateien: eine kuenftige Fixture `const probe = [ … ]` in `jobPhases.test.ts` wuerde still
  // uebersprungen, und der Riegel unten bliebe gruen, weil sich an der Mengengleichheit
  // nichts aendert. Gefunden vom gegnerischen Pruefer als „was erlaubt der Fix NEU".
  'jobPhases.vertrag.test.ts:probe',              // Muster-Ernte aus dem Parser-Quelltext
  'jobPhases.vertrag.test.ts:klammerImKommentar', // Laufzeit-Ausloeser des Kommentar-Tests
])

/** Beginnt der geklammerte Block ab `pos` mit einem Zeichenketten-Literal?
 *
 *  DER Selektor, der Fixture von Maschinerie trennt — und er ist gemessen, nicht geraten:
 *  ohne ihn nimmt Regel B in dieser Datei **20** Stellen statt 2 (leere Puffer
 *  `const raus: string[] = []`, Spreads `[...matchAll(…)]`, Objektlisten) und in
 *  `ProjectWorkspace.test.tsx` die Sprachtabelle `const wahl = [{ id: 'ch', … }]`. Mit ihm
 *  bleiben genau die zwei uebrig, die wirklich Quelltext als Testdaten fuehren — und die
 *  stehen oben namentlich.
 *
 *  `nurEinfach` fuer Regel C: die sechs Berichts-Pushes dieser Datei (`neu`, `duenn`, `tot`,
 *  `haengt`, `praehaengt`, `schief`) tragen alle ein TEMPLATE-Literal mit `${…}`, die drei
 *  Fixture-Pushes in `PRAELUDIUM` einfache Anfuehrungszeichen. Das trennt sie ohne Namensliste.
 *  ZWEI GRENZEN, benannt statt verschwiegen:
 *  (a) Ein Fixture-`push` mit Backtick faende die Ernte nicht; ein Array-Literal (Regel B)
 *      nimmt Backticks sehr wohl. GEZAEHLT ueber die sechs Dateien, auf der bereinigten
 *      Quelle: SIEBEN push-Aufrufe mit Backtick, alle sieben in dieser Datei und alle
 *      Fehlerberichte — kein einziger eine Fixture.
 *  (b) Regel B ueberspringt jedes Array, das nicht mit einem Literal BEGINNT — also auch
 *      `const zeilen = [...GESTAFFELT, '→ Erfunden …']`, waehrend Regel A dieselbe Gestalt
 *      sehr wohl erntet (`[...prae, '45%| m']` weiter oben in dieser Datei). GEZAEHLT:
 *      FUENF eingerueckte const-Arrays beginnen mit einem Spread, alle fuenf in dieser
 *      Datei und alle Maschinerie — keines eine Fixture. Die Asymmetrie steht hier, damit
 *      sie nicht als Absicht gelesen wird. Wer sie schliessen will, erweitert den Selektor um den Spread — und muss dann
 *      `reserviert` (Regex-Literal in einem Spread) in KEINE_FIXTURE aufnehmen.
 *  Beide vom kalten Zweitleser benannt. */
function beginntMitLiteral(quelle: string, pos: number, nurEinfach = false): boolean {
  for (let i = pos + 1; i < quelle.length; i++) {
    if (/\s/.test(quelle[i])) continue
    return nurEinfach ? quelle[i] === "'" || quelle[i] === '"'
      : quelle[i] === "'" || quelle[i] === '"' || quelle[i] === '`'
  }
  return false
}

/** Die Protokoll-Literale einer Quelle, samt der uebersprungenen Bezeichner. Getrennt von
 *  `fixtureZeilen`, damit die zwei Kommentar-Faelle oben einen echten Test bekommen und nicht
 *  nur eine Behauptung.
 *
 *  VIER Bauformen, seit #564 statt zweier — 79 Fixture-Zeilen standen ausserhalb der
 *  Ernte, und die Wache meldete ueber sie Erfolg, ohne sie angesehen zu haben. */
export function ernteAusQuelle(roh: string, datei = ''): {
  zeilen: string[]; uebersprungen: string[]
} {
  const quelle = ohneKommentare(roh)
  const zeilen: string[] = []
  const uebersprungen: string[] = []
  const optOut = (name: string) => `${datei}:${name}`
  const nimm = (pos: number, auf?: string, zu?: string) =>
    zeilen.push(...literale(klammerAb(quelle, pos, auf, zu)))

  // (A) Aufruf mit Art-Zeichenkette und Array. Der NAME ist seit #564 frei: `parseJobPhases`
  // fest verdrahtet liess die sechs `von(…)`-Aufrufe in jobPhases.test.ts draussen (fuenfmal
  // mit 'correct', einmal mit 'transcribe') — dieselbe Gestalt, anderer Bezeichner.
  // BEIDE Quotierungen am ersten Argument: heute schreibt jede Fixture `'correct'`, aber
  // nichts erzwingt das (kein eslint/prettier im Frontend) — eine Datei mit `"correct"`
  // faellt sonst still aus der Ernte, und die Wache meldete darueber Erfolg. Unabhaengig
  // gefunden vom gegnerischen Pruefer (F6) und von der CodeRabbit-CLI.
  for (const m of quelle.matchAll(/\b[A-Za-z_$][\w$]*\(\s*['"][a-z]+['"]\s*,\s*\[/g)) {
    nimm(m.index + m[0].length - 1)
  }
  // `lines: [ … ]` in einer Job-Attrappe.
  for (const m of quelle.matchAll(/\blines:\s*\[/g)) nimm(m.index + m[0].length - 1)

  // (B) Eingeruecktes const-Array von Zeichenketten. Die Tabellen DIESER Datei stehen in Spalte 0
  // und fallen dadurch schon heraus; von den eingerueckten trennt `beginntMitLiteral` die
  // Maschinerie ab, und die zwei uebrigbleibenden stehen namentlich im Opt-out.
  for (const m of quelle.matchAll(/^[ \t]+const\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*\[/gm)) {
    const pos = m.index + m[0].length - 1
    if (!beginntMitLiteral(quelle, pos)) continue
    if (KEINE_FIXTURE.has(optOut(m[1]))) { uebersprungen.push(optOut(m[1])); continue }
    nimm(pos)
  }

  // (C) push-Aufruf mit Zeichenketten — `PRAELUDIUM` baut seine Fixture so. GEZAEHLT ueber
  // die sechs Dateien: DREI solche Aufrufe, alle drei aus `PRAELUDIUM`; es ist also wirklich
  // die einzige Stelle dieser Bauart. (Kein Beispiel mit Anfuehrungszeichen in diesem Kommentar: VOR #574 hielt `ohneKommentare`
  // die Quotes der Erntemuster fuer Zeichenketten und liess den Text dahinter stehen —
  // seit #574 werden Regex-Literale erkannt und der Fleck ist zu; die Vorsicht bleibt,
  // sie kostet nichts und schuetzt gegen die Akzeptlistengrenze aus dem Kopfkommentar.)
  for (const m of quelle.matchAll(/\b([A-Za-z_$][\w$]*)\.push\(/g)) {
    const pos = m.index + m[0].length - 1
    if (!beginntMitLiteral(quelle, pos, true)) continue
    if (KEINE_FIXTURE.has(optOut(m[1]))) { uebersprungen.push(optOut(m[1])); continue }
    nimm(pos, '(', ')')
  }
  return { zeilen, uebersprungen }
}

/** Nur die Zeilen — die Form, die die Kommentar-Tests brauchen. */
export function zeilenAusQuelle(roh: string): string[] {
  return ernteAusQuelle(roh).zeilen
}

function ernteAusDatei(datei: string): { zeilen: string[]; uebersprungen: string[] } {
  return ernteAusQuelle(
    fs.readFileSync(path.join(WURZEL, 'webtool', 'frontend', datei), 'utf8'), datei)
}

describe('Fixture-Wache', () => {
  it('jede Protokollzeile in einer Fixture hat einen Erzeuger', () => {
    // `entschluesselt` HIER und nicht in `alsPraefix` (#568): eine Fixture traegt zur Laufzeit
    // einen echten Tabulator, ein INVENTAR-Schluessel die zwei Zeichen aus dem Python-Quelltext
    // (`'  [diagnose] {}\\t{}\\t{}'`, der einzige Schluessel mit Rueckstrich). Ohne die
    // Umsetzung kann die Form ihre eigenen Zeilen NIE treffen. Aufgeloest wird deshalb HIER,
    // in dieser Pipeline — NICHT an den INVENTAR-Schluesseln selbst: der Test „jede
    // Beispielzeile passt noch zu ihrer geernteten Form" vergleicht Quelltext-Form gegen
    // Quelltext-Beispiel, also beide Seiten unaufgeloest, und braeche daran.
    // (Hier stand „in `alsPraefix` gezogen braeche es diesen Test" — das war falsch:
    // `alsPraefix` hat genau EINEN Aufrufer, naemlich diese Wache, und der Beispiel-Test
    // arbeitet mit `split('{}')`/`indexOf` statt mit Regexen. Kalter Zweitleser, gemessen.)
    // `entschluesselt` VOR dem Filter, nicht nur vor `alsPraefix`: sonst urteilt der Filter
    // ueber die rohe Form und die Regex ueber die aufgeloeste. Eine Form, deren festes Stueck
    // nur ein Tabulator-Escape ist (`\\t{}`), bestuende den Filter — zwei Zeichen, nicht
    // Leerraum — und wuerde nach dem Aufloesen zu `^\t[^\n]*`, also zum Freibrief fuer JEDE
    // tab-eingerueckte Zeile. GEZAEHLT: von 112 INVENTAR-Schluesseln hat NULL ein festes
    // Stueck aus lauter Escape-Sequenzen — und der Zaehler kann den Fall sehen, denn EIN
    // Schluessel traegt ueberhaupt einen Rueckstrich (`[diagnose]`, dessen festes Stueck
    // Text traegt). Die Luecke entstand mit #568 und wird hier geschlossen, statt auf ihr
    // erstes Vorkommen zu warten.
    const muster = Object.keys(INVENTAR).map(entschluesselt).filter(traegtEinFestesStueck)
      .map(alsPraefix)
    const gesehen = new Set<string>()
    const neu: string[] = []
    const duenn: string[] = []

    for (const [datei, mindestens] of FIXTURE_DATEIEN) {
      let ausDieser = 0
      for (const roh of ernteAusDatei(datei).zeilen) {
        const zeile = entschluesselt(roh)
        if (zeile.trim() === '' || FREMDZEILE.test(zeile)) continue
        ausDieser++
        if (muster.some(m => m.test(zeile))) continue
        gesehen.add(zeile)
        if (!FIXTURE_BASELINE.has(zeile)) neu.push(`${datei}: ${JSON.stringify(zeile)}`)
      }
      // Der Riegel gegen das eigene Schweigen, JE DATEI: eine kaputte Ernte (verschobene
      // Bauform, umbenannte Datei) sieht von aussen aus wie ein sauberer Baum. Als Summe
      // ueber alle Dateien traegt ihn allein die groesste — die vier uebrigen duerften
      // stumm werden, ohne dass etwas rot wird.
      if (ausDieser < mindestens) duenn.push(`${datei}: ${ausDieser} statt >= ${mindestens}`)
    }

    expect(muster.length).toBeGreaterThan(50)
    expect(duenn, `zu wenig geerntet — die Ernte passt nicht mehr auf die Bauform der `
      + `Fixtures, und eine leere Ernte sieht aus wie ein sauberer Baum:\n  `
      + `${duenn.join('\n  ')}`).toEqual([])

    expect(neu, `Fixture-Zeile(n) ohne Erzeuger-Form — im INVENTAR nachsehen, welche Form der `
      + `echte Lauf druckt (kopieren, nicht erinnern), oder die Zeile in FIXTURE_BASELINE `
      + `aufnehmen und dort begruenden:\n  ${neu.join('\n  ')}`).toEqual([])

    // POSITIVKONTROLLE — der Riegel gegen ein zu BREITES Muster, und er fehlte bis hierher.
    // Alle drei Zusicherungen darueber werden GRUENER, wenn die Muster mehr treffen: `neu`
    // und `duenn` schrumpfen, `muster.length` waechst. Faellt also `.filter(…)` weg oder
    // liefert `alsPraefix` ein `^`, zertifiziert die Wache JEDE Zeile — und meldet Erfolg.
    // (Der #565-Test daneben faengt das NICHT: er prueft die Filterfunktion fuer sich, nicht
    // ihre Anwendung hier.) Diese eine Zeile hat nachweislich keinen Erzeuger; trifft sie
    // plotzlich ein Muster, ist das Muster kaputt, nicht die Zeile.
    expect([...gesehen], `die Positivkontrolle wird jetzt von einem Muster GETROFFEN — damit `
      + `bescheinigt die Wache Zeilen, fuer die es keinen Erzeuger gibt. Sieh nach, welches `
      + `Muster zu breit geworden ist (fehlender Filter? ein leeres festes Stueck?), statt `
      + `die Zeile aus der Baseline zu nehmen.`).toContain(POSITIVKONTROLLE)

    // (Weiter unten steht der Kommentar-Test — er misst die Ernte selbst, nicht die Wache.)

    // Behobenes macht NICHT rot — ein Riegel, der das Aufraeumen bestraft, wird umgangen.
    const veraltet = [...FIXTURE_BASELINE].filter(z => !gesehen.has(z))
    if (veraltet.length) {
      console.warn(`Fixture-Baseline haengt hinterher: ${veraltet.length} Zeile(n) kommen `
        + `nicht mehr vor — ${veraltet.map(z => JSON.stringify(z)).join(', ')}`)
    }
  })

  it('ein Kommentar macht die Ernte nicht blind', () => {
    // Zwei Wege, auf denen eine erfundene Zeile unentdeckt bliebe — beide unabhaengig
    // gefunden (gegnerischer Pruefer F7, CodeRabbit-Bot als Major), beide heute in keiner
    // Datei vorhanden. Genau deshalb braucht es den Test: ein Loch, das nur niemand
    // benutzt, ist von einem geschlossenen nicht zu unterscheiden.
    // DIESE Datei steht selbst in FIXTURE_DATEIEN — die Wache erntet also ihren eigenen
    // Quelltext. Ein Beispiel, das den Ausloeser woertlich enthaelt, waere damit eine
    // Fixture mit erfundenen Zeilen und machte den Test nebenan rot (passiert, zweimal).
    // Deshalb entsteht der Ausloeser zur LAUFZEIT und steht nirgends zusammenhaengend da.
    const RUF = "parseJobPhases('correct'," + ' '
    const LIN = 'lines' + ': '

    expect(zeilenAusQuelle(RUF + "/* Fixture */ ['→ Erfunden A …'])"))
      .toContain('→ Erfunden A …')

    const klammerImKommentar = [
      'const j = { ' + LIN + "['[scope] A', // ]",
      "  '→ Erfunden B …'] }",
    ].join('\n')
    expect(zeilenAusQuelle(klammerImKommentar)).toContain('→ Erfunden B …')

    // Gegenprobe: eine Zeichenkette, die wie ein Kommentar AUSSIEHT, bleibt Inhalt —
    // sonst waere die Bereinigung selbst der naechste blinde Fleck.
    expect(zeilenAusQuelle(RUF + "['apply: A -> // kein Kommentar'])"))
      .toEqual(['apply: A -> // kein Kommentar'])
  })

  it('ein Regex-Literal macht die Ernte nicht blind (#574)', () => {
    /* Der Ausloeser entsteht zur Laufzeit (Konvention dieses Blocks): DIESE Datei steht
       selbst in den geernteten Quellen, ein woertliches Beispiel waere selbst Ernte-Futter.
       Die Mechanik ist eine PARITAETSVERSCHIEBUNG, nicht ein Entfernen: Zeichenketten
       laufen unveraendert durch, aber ein Anfuehrungszeichen IM Regex-Literal oeffnet den
       Zeichenketten-Modus, und mit UNGERADER Zahl im Muster ist jeder folgende Quote ein
       Schliesser statt Oeffner. Ein Kommentar in dieser Spanne wird nicht gestrippt,
       sein `]` beendet die Klammerzaehlung der Ernte frueh — die Fixture-Zeile dahinter
       faellt aus der Ernte, und die Wache meldet ueber sie Erfolg, ohne sie angesehen zu
       haben. Genau das Fertig-wenn von #574: die Zeile HINTER dem Muster wird gefunden.

       Die Divisionszeile oben ist kein Zierat: naehme die Heuristik JEDEN
       Schraegstrich als Regex-Anfang, frasse der falsche Regex von `anzahl / 2` bis zum
       OEFFNEN des echten Musters, und derselbe Test wird rot — er ist damit auch der
       Sensor fuer die Unterscheidung, nicht nur fuer das Vorhandensein. */
    /* Per Konkatenation, nicht als Array-Literal (Konvention dieses Blocks): DIESE Datei
       steht selbst in den geernteten Quellen, und die Zeilen als Literal-Elemente waeren
       selbst Fixture-Futter — der Lauf oben ist daran rot geworden, nicht der Fix.
       Die Divisionszeile steht absichtlich in DERSELBEN Zeile wie das Muster: ein
       abgerissenes Literal endet am Zeilenende von selbst, die Heuristik entscheidet
       also erst, wenn beides zusammen auftrifft (`a/b.test(x)`-Gestalt). */
    const RE = 'const RE = /x' + "'/"
    const FIXTUR = "'[done] B'" + ','
    expect(zeilenAusQuelle(
      'const halbe = anzahl / 2; ' + RE + '\n  const probe = [\n    // ]\n    '
      + FIXTUR + '\n  ]',
    )).toContain('[done] B')
  })

  it('ein abgerissenes Regex-Muster vergiftet die Folgezeile nicht (#574-Nachtrag)', () => {
    /* Riegel fuer die Leerzeichen-Zuweisung im abgerissenen Zweig — gegnerischer Review,
       Frage 3.1: die drei letzte-Pflegestellen von ohneKommentare hatten keine Mutation
       gegen sich, und der Zweig hat zwei Live-Treffer in ProjectWorkspace.test.tsx
       (Zeilenende der Routen-JSX: geschweifte Klammer, Leerzeichen, Schraegstrich, und
       hinter dem Schraegstrich nur noch ein Spitz-ende bis zum Umbruch). Ohne die
       Zuweisung bliebe die geschlossene Klammer als letzte stehen — sie steht IN der
       Akzeptliste —, und der Schraegstrich am Anfang der Folgezeile waere Regex-Anfang
       statt Division: er frisst bis zum naechsten Schraegstrich, und die Zeichenkette
       dahinter schluckt den Kommentar der Zeile. Mit ihr ist der Zustand danach Leerraum,
       nicht in der Liste: Division, und der Kommentar wird normal gestrippt. */
    /* Per Konkatenation (Konvention dieses Blocks): DIESE Datei steht selbst in den
       geernteten Quellen, die Zeilen als Literal-Bausteine waeren selbst Ernte-Futter. */
    const ABGERISSEN = 'a = {} />' + '\n'
    const FOLGE = '/x' + "'" + '/' + "'" + ' g ' + '// k ]' + '\n'
    expect(ohneKommentare(ABGERISSEN + FOLGE)).not.toContain('//')
  })

  it('ein Template-Literal faellt nicht aus der Ernte (#566)', () => {
    // Vier davon standen in geernteten Arrays und waren fuer die Wache unsichtbar — und
    // Backticks sind gerade die Form, in der man eine Zeile mit variablem Anteil schreibt,
    // also die riskante. Der Ausloeser entsteht wie nebenan zur LAUFZEIT: diese Datei steht
    // selbst in FIXTURE_DATEIEN, ein woertliches Beispiel waere eine Fixture mit erfundenen
    // Zeilen und machte den Test daneben rot.
    const RUF = "parseJobPhases('correct'," + ' '
    const TICK = '`'

    expect(zeilenAusQuelle(RUF + '[' + TICK + '→ Erfunden C ${b} …' + TICK + '])'))
      .toContain('→ Erfunden C ${b} …')

    // Gegenprobe: die beiden anderen Quotierungen bleiben unveraendert erreichbar — sonst
    // waere „Backticks kommen dazu" durch „nur noch Backticks" ersetzt.
    expect(zeilenAusQuelle(RUF + '[' + TICK + 'A' + TICK + ", 'B', \"C\"])"))
      .toEqual(['A', 'B', 'C'])
  })

  it('alle VIER Bauformen werden geerntet (#564)', () => {
    // Ohne diesen Test ist jede einzelne Regel unbewacht: faellt eine weg, sinkt der Ertrag —
    // und die Boeden in FIXTURE_DATEIEN haben rund ein Drittel Luft (364 gegen 240), fangen
    // den Verlust einer Regel also NICHT. GEMESSEN an der Mutationsprobe: Regel A auf
    // `parseJobPhases` zurueckgenommen macht GENAU EINEN Test rot — diesen. Der Mindestertrag
    // bleibt dabei gruen, der Verlust liegt also unter seiner Luft.
    // Ein Summenriegel traegt nur die groesste Einheit; gemessen wird deshalb je Bauform.
    // Die Ausloeser entstehen zur LAUFZEIT — diese Datei steht selbst in FIXTURE_DATEIEN,
    // woertlich hingeschrieben waeren sie Fixturen mit erfundenen Zeilen (dieselbe Technik
    // wie im Kommentar-Test).
    const ART = "'correct'"
    const z = (n: string) => "'→ Erfunden " + n + " …'"
    // Auch der AUFRUFTEXT wird zerlegt, nicht nur die Zeile: `x.push(` woertlich hier
    // hingeschrieben ist selbst ein Ernte-Ausloeser, und die Wache nebenan meldet dann die
    // Bruchstuecke dieser Zeile als Fixture ohne Erzeuger (passiert, beim Bau dieses Tests).
    const PUSH = 'x.pu' + 'sh('
    const PUSH_TL = 'y.pu' + 'sh(`x' + '${v}`)'

    // (A) beliebiger Bezeichner, nicht nur `parseJobPhases`
    expect(zeilenAusQuelle('von(' + ART + ', [' + z('A') + '])')).toContain('→ Erfunden A …')
    // (B) eingeruecktes const-Array
    expect(zeilenAusQuelle('  const x = [' + z('B') + ']')).toContain('→ Erfunden B …')
    // (C) push mit Zeichenketten
    expect(zeilenAusQuelle(PUSH + z('C') + ')')).toContain('→ Erfunden C …')
    // (lines) die zweite Altform
    expect(zeilenAusQuelle('{ ' + 'lines' + ': [' + z('D') + '] }')).toContain('→ Erfunden D …')

    // Der Opt-out-Zweig von Regel C haette sonst KEINEN roten Test: er greift in keiner der
    // sechs Dateien (0 Treffer, gemessen), das Loeschen der Zeile liesse alles gruen — ein
    // Zweig eines Waechters ohne Sensor. Hier bekommt er einen.
    expect(ernteAusQuelle('pro' + 'be.pu' + 'sh(' + z('G') + ')', 'jobPhases.vertrag.test.ts')
      .uebersprungen).toEqual(['jobPhases.vertrag.test.ts:probe'])

    // Gegenproben — die drei Faelle, an denen der Selektor haengt. Ohne sie waere „geerntet"
    // von „alles geerntet" nicht zu unterscheiden.
    // NICHT `[...spread]` als Gegenprobe: darin steckt gar kein Literal, der Selektor kann
    // also nichts mehr ausschliessen — die Zusicherung bliebe mit und ohne ihn gruen.
    // GEMESSEN, `literale` allein auf die drei Bloecke angewandt:
    //   `[...irgendwas]`            -> []                      (vacuos, alte Gegenprobe)
    //   `[x, '→ Erfunden F …']`     -> ['→ Erfunden F …']       (nur der Selektor haelt sie ab)
    //   `[{ id: '→ Erfunden E …' }]`-> ['→ Erfunden E …']       (dito)
    // Ein Array, dessen ERSTES Element ein Bezeichner ist, trennt also wirklich. (Befund vom
    // kalten Zweitleser, hier selbst nachgemessen statt uebernommen.)
    expect(zeilenAusQuelle('  const y = [x, ' + z('F') + ']')).toEqual([])
    expect(zeilenAusQuelle('  const y = [{ id: ' + z('E') + ' }]')).toEqual([])
    expect(zeilenAusQuelle(PUSH_TL)).toEqual([])
  })

  it('kein Bezeichner faellt STILL aus der Ernte (#564)', () => {
    // Zwilling des #565-Riegels, eine Schicht davor: dort geht es um Formen, die nicht
    // PRUEFEN, hier um Bezeichner, die nicht GEERNTET werden.
    //
    // WAS ER LEISTET — und die erste Fassung dieses Kommentars behauptete mehr, bis die
    // Mutationsprobe es widerlegt hat: er faengt den VERALTETEN Eintrag. Ein Name, den es im
    // Quelltext nicht mehr gibt, wird nie uebersprungen, die Mengen laufen auseinander, rot.
    // Das zaehlt, weil so ein Eintrag eine ECHTE Fixture desselben Namens spaeter lautlos
    // ausblenden wuerde.
    // WAS ER NICHT LEISTET: einen ENTFERNTEN Eintrag faengt er nicht — dann schrumpfen beide
    // Seiten gleich und bleiben gleich. Gemessen: `'probe'` aus KEINE_FIXTURE genommen laesst
    // DIESEN Test gruen und macht stattdessen die Wache nebenan rot (der TypeScript-Quelltext
    // in `probe` findet keinen Erzeuger). Gedeckt ist der Fall also, nur nicht von hier.
    const uebersprungen = new Set<string>()
    for (const [datei] of FIXTURE_DATEIEN) {
      for (const name of ernteAusDatei(datei).uebersprungen) uebersprungen.add(name)
    }
    expect([...uebersprungen].sort(), `die uebersprungenen Eintraege (DATEI:NAME) haben sich `
      + `geaendert. Ein Eintrag, der nirgends mehr greift, ist eine Ausnahme ohne `
      + `Gegenstand — sie blendet spaeter eine echte Fixture desselben Namens lautlos aus. `
      + `Das gehoert entschieden, nicht angepasst.`)
      .toEqual([...KEINE_FIXTURE].sort())
  })

  it('keine Form faellt STILL aus der Wache (#565)', () => {
    // Der Riegel gegen das eigene Schweigen, eine Ebene ueber dem Mindestertrag: der zaehlt
    // die geernteten ZEILEN, dieser hier die pruefenden FORMEN. Beide Zahlen koennen
    // unabhaengig voneinander schrumpfen, ohne dass ein Test rot wird.
    // Dieselbe Reihenfolge wie in der Wache: erst aufloesen, dann filtern (siehe dort).
    const gefiltert = Object.keys(INVENTAR).map(entschluesselt)
      .filter(f => !traegtEinFestesStueck(f)).sort()
    expect(gefiltert, `Formen ohne festes Stueck haben sich geaendert. Eine solche Form `
      + `stellt ein Zertifikat ueber JEDE passend eingerueckte Zeile aus und faellt darum `
      + `aus der Wache — das ist gewollt, aber es muss SICHTBAR sein. Neue Form bewusst? `
      + `Dann in OHNE_FESTES_STUECK aufnehmen und dort begruenden.`)
      .toEqual([...OHNE_FESTES_STUECK].sort())
  })
})

describe('live correction preparation protocol', () => {
  it('parses the Python emitter with exact identity and measured clip counts', () => {
    const output = execFileSync('python', Array.of('-c',
      "from webtool.correct import _correction_stage; _correction_stage(' A \u00b7 [scope] B ', 'audio-recognize', 2, 12)"),
      { cwd: WURZEL, encoding: 'utf8' }).trimEnd()
    const event = JSON.parse(output.slice('[correction-stage] '.length))
    expect(event).toEqual({ base: ' A \u00b7 [scope] B ', stage: 'audio-recognize', completed: 2, total: 12 })
    const p = parseJobPhases('correct', [output])
    expect(p.active[event.base]).toEqual({ phase: 'audio', detail: '2/12 Ausschnitte', pct: 17 })
  })
})
