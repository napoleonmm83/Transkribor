import { useLayoutEffect } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act } from '@testing-library/react'
import { useActiveJob } from './useActiveJob'
import { JobProvider } from '@/hooks/JobProvider'
import { useJobAusgang } from './useJobAusgang'
import * as api from '@/lib/api'

vi.mock('@/lib/api')
const toastMock = vi.hoisted(() => Object.assign(vi.fn(),
  { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn(), dismiss: vi.fn(), loading: vi.fn() }))
vi.mock('sonner', () => ({ toast: toastMock, Toaster: () => null }))

function Probe() {
  useJobAusgang()
  const { adopt } = useActiveJob()
  useLayoutEffect(() => {
    ;(globalThis as unknown as { __adopt: typeof adopt }).__adopt = adopt
  }, [adopt])
  return null
}

function zeigen() {
  render(<JobProvider intervalMs={10}><Probe /></JobProvider>)
  return (globalThis as unknown as { __adopt: (i: string, p: string, k: string) => void }).__adopt
}

/** Einen Job adoptieren und den Provider bis zum Terminalwerden laufen lassen. */
async function laufen(kind = 'correct') {
  const adopt = zeigen()
  await act(async () => { adopt('j1', 'Alpha', kind) })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
}

describe('useJobAusgang (#376)', () => {
  beforeEach(() => { vi.resetAllMocks() })

  it('ein sauberer Lauf meldet Erfolg', async () => {
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'correct',
      lines: ['apply: A -> edit.json'] })
    await laufen()
    expect(toastMock.success).toHaveBeenCalledTimes(1)
    expect(toastMock.success.mock.calls[0][0]).toContain('Alpha')
    expect(toastMock.warning).not.toHaveBeenCalled()
    expect(toastMock.error).not.toHaveBeenCalled()
  })

  it('warnt auch nach Verdrängung der ersten Fehlerzeile (#669)', async () => {
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'correct',
      lines: ['[scope] A\tB\tC', '[correction-results] {"A":"failed","B":"done","C":"skipped"}'] })
    await laufen()
    expect(toastMock.success).not.toHaveBeenCalled()
    expect(toastMock.warning.mock.calls[0][0]).toContain('1 von 2 fehlgeschlagen')
  })

  it('ein Lauf, den der Server nicht mehr kennt, meldet UNBEKANNT — nicht fehlgeschlagen (#382)',
     async () => {
    // Nach einem Neustart ist die Kennung weg (die Registry liegt im Arbeitsspeicher). Bis
    // #382 stand hier „fehlgeschlagen" — eine Behauptung ueber den Ausgang, die niemand
    // pruefen kann. Eine erste Fassung dieses Fixes schwieg stattdessen ganz; auch das war
    // falsch, denn bei einem geordneten Neustart raeumt der Lifespan die Laeufe selbst ab,
    // die Aufnahme ist also wirklich unverarbeitet.
    //
    // BEIDE Richtungen gehoeren in den Test: es MUSS etwas kommen, und es darf NICHT
    // „fehlgeschlagen" sein. Ohne die zweite Haelfte waere ein Rueckfall auf die alte
    // Falschmeldung gruen.
    vi.mocked(api.getJob).mockRejectedValue(
      Object.assign(new api.HttpFehler('kein Job', 404), { status: 404 }))
    await laufen()
    expect(toastMock.warning).toHaveBeenCalledTimes(1)
    expect(String(toastMock.warning.mock.calls[0][0])).toContain('unbekannt')
    expect(String(toastMock.warning.mock.calls[0][0])).not.toContain('fehlgeschlagen')
    expect(toastMock.error).not.toHaveBeenCalled()
    expect(toastMock.success).not.toHaveBeenCalled()
  })

  it('ein TEILfehlschlag meldet NICHT „fertig" — und nennt die Datei', async () => {
    // Der Kern von #376. `correct.main` beendet den Prozess bei Totalausfall; eine von zweien
    // gescheitert heisst Exitcode 0 und damit Job-Status `done`. Vorher lief genau das als
    // „Korrigieren fertig" durch, und weil die Etiketten am laufenden Job haengen, verschwand
    // das rote „Fehler" in derselben Sekunde: wer nicht zusah, erfuhr es nie.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'correct',
      lines: ['apply: A -> edit.json', '✗ Fehler bei B: LLM-Ausgabe ungueltig'] })
    await laufen()
    expect(toastMock.success).not.toHaveBeenCalled()
    expect(toastMock.warning).toHaveBeenCalledTimes(1)
    const [text, opts] = toastMock.warning.mock.calls[0]
    expect(text).toContain('1 von 2')
    // WELCHE Datei — das ist die Frage, die die alten Rohzeilen nicht beantwortet haben.
    expect(opts?.description).toBe('B')
  })

  it('der Nenner zaehlt nur die VERSUCHTEN, nicht die uebersprungenen (#376/B7)', async () => {
    // „Absichtlich in Ruhe gelassen ist nicht versucht": zaehlte der Nenner die
    // uebersprungenen mit, hiesse es „1 von 4 fehlgeschlagen" — und der Nutzer sucht zwei
    // Aufnahmen, die nie angefasst wurden.
    //
    // TRAEGER IST EIN correct-LAUF, und das ist kein Geschmack. Bis #408 stand hier ein
    // transcribe-Lauf mit `skip (vorhanden)` — dessen Parser-Zweig ist mit dem Wegfall der
    // Druckform entfernt worden, womit die beiden Zeilen NICHTS mehr erzeugten: der Nenner
    // war 2, ob `jobAusgang.ausgang` die uebersprungenen herausrechnet oder nicht. Der
    // Waechter war blind, und zwar erst durch jene Reparatur (Negativkontrolle: dieselbe
    // Mutation ist auf dem Elterncommit rot). 'skipped' kommt heute aus `correct`s
    // `apply: SKIP …` („deine Handarbeit bleibt stehen") — genau das steht auch in der
    // Begruendung in `jobAusgang.ts` selbst.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'correct',
      lines: ['apply: SKIP alt1 (human_edited=true; --force zum Ueberschreiben)',
              'apply: SKIP alt2 (human_edited=true; --force zum Ueberschreiben)',
              'apply: neu1 -> edit.json + md (12 Segmente, 12 korrigiert)',
              '✗ Fehler bei neu2: kaputt — überspringe'] })
    await laufen('correct')
    expect(toastMock.warning.mock.calls[0][0]).toContain('1 von 2')
  })

  it('ein URL-Import mit toten Videos meldet NICHT „fertig" (#376/B1)', async () => {
    // Der Import kennt keine Basisnamen (die Datei entsteht erst beim Laden), also gibt es
    // nie einen perBase-Eintrag — und `fetch.main` wirft nur, wenn GAR nichts geladen
    // wurde. Ohne die Bilanzzeile meldete dieser Lauf glatten Erfolg. Der Fehlschlag war
    // vorher unsichtbar; ihn als Erfolg zu BEHAUPTEN waere schlimmer.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'fetch',
      lines: ['[fetch] FEHLER https://x/1: Video nicht verfuegbar', '[fetch] 3 von 5 geladen'] })
    await laufen('fetch')
    expect(toastMock.success).not.toHaveBeenCalled()
    expect(toastMock.warning.mock.calls[0][0]).toContain('3 von 5 geladen')
  })

  it('ein vollstaendiger URL-Import meldet Erfolg', async () => {
    // Gegenrichtung: eine Bilanz ALLEIN darf nicht warnen, sonst ist jeder Import verdaechtig.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'fetch',
      lines: ['[fetch] 5 von 5 geladen'] })
    await laufen('fetch')
    expect(toastMock.warning).not.toHaveBeenCalled()
    expect(toastMock.success).toHaveBeenCalledTimes(1)
  })

  it('ohne Dateinamen wird der GRUND nachgereicht (#376/B2)', async () => {
    // Stirbt ein Lauf vor der ersten Datei, lautet die Frage nicht „welche?", sondern
    // „warum?" — und darauf antworten nur die Log-Zeilen. `useJob` zeigte dafuer die letzten
    // drei; mit dem Umzug hierher waere das ersatzlos entfallen, und weil die Zeilen mit dem
    // Job sterben (#371), stuende der Grund danach nirgends mehr.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'error', kind: 'correct',
      lines: ['prep: 3 Datei(en)', 'run: FEHLER — 0 von 3 versuchten Datei(en) korrigiert'] })
    await laufen()
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    const letzter = toastMock.error.mock.calls.at(-1)
    expect(letzter?.[1]?.description).toContain('run: FEHLER')
  })

  it('der Grund zeigt auf die FEHLER-Zeile, nicht auf die Erfolge danach (#376/B5)', async () => {
    // Der URL-Import druckt seine `[fetch] FEHLER …` beliebig weit oben und danach jeden
    // Erfolg plus die Bilanz. Die blanken letzten drei Zeilen zeigten damit auf die
    // geglueckten Downloads — also auf alles ausser den Grund.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'fetch',
      lines: ['[fetch] FEHLER https://x/1: Video nicht verfuegbar',
              '[fetch] fertig Zweites Video', '[fetch] fertig Drittes Video',
              '[fetch] 2 von 3 geladen'] })
    await laufen('fetch')
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    expect(toastMock.warning.mock.calls.at(-1)?.[1]?.description).toContain('Video nicht verfuegbar')
  })

  it('erkennt eine strukturierte Diagnose (z. B. Rate-Limit) und zeigt konkreten Hinweis', async () => {
    vi.mocked(api.getJob).mockResolvedValue({
      status: 'error', kind: 'correct',
      lines: [
        'prep: 1 Datei(en)',
        '  KI-Anbieter: HTTP 429: Rate limit reached',
        '  [diagnose] ratelimit\tAnfrage-Limit erreicht (Rate Limit)\tDer Anbieter bittet um eine kurze Pause. Bitte in 1–2 Minuten erneut auf „Korrigieren“ klicken.',
        'run: FEHLER — 0 von 1 versuchten Datei(en) korrigiert (Anfrage-Limit erreicht (Rate Limit) · Der Anbieter bittet um eine kurze Pause. Bitte in 1–2 Minuten erneut auf „Korrigieren“ klicken.)',
      ],
    })
    await laufen()
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    const letzter = toastMock.error.mock.calls.at(-1)
    expect(letzter?.[1]?.description).toBe('Anfrage-Limit erreicht (Rate Limit): Der Anbieter bittet um eine kurze Pause. Bitte in 1–2 Minuten erneut auf „Korrigieren“ klicken.')
  })

  it('ein ganz gescheiterter Lauf meldet einen Fehler', async () => {
    vi.mocked(api.getJob).mockResolvedValue({ status: 'error', kind: 'transcribe', lines: [] })
    await laufen('transcribe')
    expect(toastMock.error).toHaveBeenCalledTimes(1)
    expect(toastMock.error.mock.calls[0][0]).toContain('Alpha')
    expect(toastMock.success).not.toHaveBeenCalled()
  })

  it('ein haengender getJob verschluckt die Meldung NICHT (CodeRabbit-CLI, Major)', async () => {
    // Seit die Begruendung VOR dem Toast geholt wird, wuerde ein haengender `getJob` die
    // GANZE Meldung schlucken — also genau der stille Ausgang, gegen den dieser Hook gebaut
    // ist. In der Fassung davor (Toast zuerst) war ein Haenger folgenlos; die Umstellung hat
    // den Fall erst scharf gemacht. Nach der Frist muss die Meldung trotzdem stehen, ohne
    // Grund, und GENAU EINMAL.
    let aufloesen: ((w: unknown) => void) | undefined
    let rufe = 0
    vi.mocked(api.getJob).mockImplementation(() => {
      rufe += 1
      // Der erste Aufruf ist der Poll des Providers (er muss den Job terminal melden), erst
      // der zweite ist die Diagnose — und nur der haengt.
      if (rufe === 1) return Promise.resolve({ status: 'error', kind: 'correct', lines: [] })
      return new Promise(r => { aufloesen = r as (w: unknown) => void })
    })
    const adopt = zeigen()
    await act(async () => { adopt('j1', 'Alpha', 'correct') })
    await act(async () => { await new Promise(r => setTimeout(r, 40)) })
    expect(toastMock.error).not.toHaveBeenCalled()          // haengt noch: nichts gemeldet
    await act(async () => { await new Promise(r => setTimeout(r, 3100)) })
    expect(toastMock.error).toHaveBeenCalledTimes(1)
    expect(toastMock.error.mock.calls[0][1]?.description).toBeUndefined()
    // Und die verspaetete Antwort darf keine ZWEITE Meldung nachschieben.
    await act(async () => { aufloesen?.({ status: 'error', kind: 'correct', lines: ['spaet'] }) })
    expect(toastMock.error).toHaveBeenCalledTimes(1)
  }, 10000)

  it('ein Abbruch ist kein Fehler', async () => {
    // Eine Entscheidung des Nutzers darf nicht wie ein Unfall klingen — derselbe Wortlaut wie
    // in useOsFortschritt, damit dieselbe Sache nicht zwei Namen hat.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'cancelled', kind: 'correct', lines: [] })
    await laufen()
    expect(toastMock.error).not.toHaveBeenCalled()
    expect(toastMock.warning).toHaveBeenCalledTimes(1)
    expect(toastMock.warning.mock.calls[0][0]).toContain('abgebrochen')
  })

  it('die Ellipse aus KIND_LABEL steht nicht im Ausgang', async () => {
    // `KIND_LABEL` ist als LAUFENDE Beschriftung gebaut ("Korrigieren…"); ungekuerzt ergaebe
    // das "Korrigieren… fertig", einen halben Satz. Kleiner Wachposten, aber er faellt sonst
    // beim naechsten Label-Umbau lautlos wieder auf.
    vi.mocked(api.getJob).mockResolvedValue({ status: 'done', kind: 'correct', lines: [] })
    await laufen()
    expect(toastMock.success.mock.calls[0][0]).not.toContain('…')
  })
})
