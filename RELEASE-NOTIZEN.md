# Release-Notizen

**Eine Zeile je Änderung, in der Sprache der Nutzerin.** Was sie davon hat, nicht was im Code
passiert ist — „Auf Touch-Geräten sind die ⋯-Menüs wieder sichtbar", nicht „opacity-Klasse für
`any-pointer:coarse` ergänzt". Ein Satz reicht; wer zwei braucht, hat wahrscheinlich zwei
Änderungen.

Sie gehört unter `## Unveröffentlicht`, in **einen** der drei Blöcke — `**Neu**`, `**Behoben**`,
`**Sicherheit**` —, und zwar im selben PR wie die Änderung. Beim nächsten Release über den
Workflow wandert der ganze Abschnitt automatisch unter die neue Versionsnummer und landet als
Release-Text auf GitHub; `## Unveröffentlicht` bleibt leer zurück. (Ein von Hand gesetzter Tag
ist der Sonderweg: er veröffentlicht diese Zeilen, rotiert sie aber nicht — sie kommen beim
nächsten regulären Release also noch einmal mit.) Interne Umbauten, Testarbeit und
Abhängigkeits-Updates brauchen keine Zeile — dort ändert sich für niemanden etwas.

Scheitert ein Release-Lauf nach dem Rotieren, ist nichts verloren: das nächste Release hängt
die Abschnitte an, zu denen es kein veröffentlichtes Release gibt (ein liegengebliebener
Entwurf zählt als keines).

**Keine `##`-Überschriften innerhalb eines Abschnitts** — jede beginnt einen neuen. Alles
dahinter bliebe beim Rotieren als heimatloser Abschnitt in dieser Datei zurück und käme in
kein Release. Fettzeilen (`**Neu**`) sind genau dafür da.

Steht beim Freigeben nichts hier, veröffentlicht der Workflow ersatzweise die Commit-Titel
seit der letzten Fassung — dieselbe Auswahl, die auch die Versionsnummer hebt (`feat`, `fix`,
`perf` und alles mit `!` bzw. `BREAKING CHANGE`) — und schreibt dazu, dass eine Notiz gefehlt
hat. Lesbar, aber unschön — das ist Absicht.

## Unveröffentlicht

**Behoben**
- Auch nach langen Korrekturläufen melden die App und die Systembenachrichtigung, wie viele Aufnahmen fehlgeschlagen sind.
- Beim Umbenennen einer Aufnahme bleiben ihre Einstellungen (Sprache, „Enthält weitere Sprachen“, Sprecherzahl, Korrektur-Tiefe) erhalten; bisher fiel sie danach still auf die Projekt-Standards zurück.

## v0.62.0 — 2026-11-22

**Neu**
- Heisst eine Aufnahme schon so, wie du sie nennen willst, hängt Transkribor selbst eine Zahl an („Antonia“ wird „Antonia-2“) und sagt es dir — du musst nicht mehr ausweichen.

**Behoben**
- Eine Aufnahme, die der laufende Lauf schon ganz erledigt hat (transkribiert und, wo eine KI eingestellt ist, korrigiert), lässt sich umbenennen, ohne dass du auf das Ende des ganzen Laufs warten musst.

## v0.61.0 — 2026-10-25

**Neu**
- Auf Wunsch zählt Transkribor mit, dass es benutzt wird: einmal am Tag eine Gerätenummer, die Fassung und das Betriebssystem — nur nach deinem Ja beim ersten Start, unter „Version“ jederzeit abschaltbar und dort genau einsehbar.
- Fehlt das gewählte Whisper-Modell noch, zeigt die Aufnahme beim Transkribieren „Modell wird heruntergeladen“ mit der schon geladenen Menge (oder ohne Zahl, wenn sie sich unterwegs nicht messen lässt), statt minutenlang nur „Wartet auf Transkription“.

**Behoben**
- Hast du früher einen Modell-Download abgebrochen, bevor die grosse Modelldatei fertig war, zeigt die Aufnahme beim nächsten Versuch wieder „Modell wird heruntergeladen“ statt nur „Wartet auf Transkription“.

## v0.60.0 — 2026-10-20

**Neu**
- Eine animierte Punkt-Kugel zeigt in der Laufleiste und neben der gerade bearbeiteten Aufnahme, woran die KI arbeitet: jede Phase (Transkribieren, Sprecher trennen, Korrigieren, Prüfen) hat ihre eigene Bewegung und Farbe.

**Behoben**
- Folgt eine vor v0.59.3 hochgeladene Aufnahme der Projekteinstellung „Enthält weitere Sprachen“ nicht, stellst du sie im ⋯-Menü der Aufnahme unter „Sprache, Sprecher & Korrektur“ auf „Folgt dem Projekt“ zurück; danach zieht sie wieder mit.

## v0.59.3 — 2026-10-19

**Behoben**
- Modelle lassen sich unter Windows auch mit der neuen Hugging-Face-Bibliothek herunterladen; nach dem Update erscheint dafür einmalig die Einrichtungsseite.
- Eine Aufnahme lässt sich nach dem Umbenennen erneut umbenennen, löschen und neu transkribieren, statt mit „nicht eindeutig zuordenbar“ abgewiesen zu werden; das gilt auch für früher umbenannte Aufnahmen, solange ihr alter Name nicht inzwischen von einer anderen Aufnahme belegt ist (dann nennt die Meldung diesen Namen).
- Neu hochgeladene Dateien übernehmen wieder die Projekteinstellung „Enthält weitere Sprachen“, auch bei frisch eingerichteter Umgebung.

## v0.59.2 — 2026-10-15

**Behoben**
- Viele abgewiesene Anfragen einer Sorte verdrängen im Protokoll der Desktop-App nicht mehr die erste abgewiesene Anfrage einer anderen Sorte.

## v0.59.1 — 2026-10-15

**Behoben**
- Audiofehler erscheinen auch ohne technische Fehlermeldung; die Wiedergabeknöpfe bleiben dabei gesperrt.
- Der Editor reagiert beim Abspielen und Bearbeiten langer Aufnahmen flüssiger.
- Während der Korrekturvorbereitung zeigt die App jetzt den tatsächlichen Arbeitsschritt und den Fortschritt der erneut geprüften Audioausschnitte.

## v0.59.0 — 2026-10-11

**Neu**
- Die volle Korrektur berücksichtigt Gesprächsbezüge über die ganze Aufnahme, prüft besonders unsichere Stellen zusätzlich mit lokalem Audio und nutzt diese Hinweise auch bei der anschliessenden Treueprüfung.

**Behoben**
- Scheitert eine erneute Vollkorrektur, bleibt ein zuvor zur Aufnahme und ihrem Kontext passendes Korrekturergebnis erhalten.
- Wenn die Projekt-Einstellungen beim erneuten Öffnen nicht geladen werden können, lässt sich nicht mehr versehentlich der alte Stand speichern.
- Wer während des Speicherns von Projekt- oder Datei-Einstellungen zu einem anderen Projekt oder einer anderen Aufnahme wechselt, bekommt deren Dialog nicht mehr von der späten Antwort geschlossen.

## v0.58.2 — 2026-09-30

**Behoben**
- Der Gesamtfortschritt der Einrichtung beginnt beim Wechsel zum nächsten Paket nicht mehr von vorn; Download-Prozent und Restzeit beziehen sich getrennt auf die aktuelle Datei.
- Nach der Nemotron-Einrichtung funktionieren Transkription und Sprecher-Erkennung auch mit den gemeinsam installierten Audio-Paketen wieder.
- Nemotron lässt sich nur mit einer geeigneten NVIDIA-GPU auswählen und laden; bei ungeeigneter Hardware erscheint der Grund direkt in den Einstellungen.

## v0.58.1 — 2026-09-29

**Neu**
- Die Nemotron-Einrichtung zeigt ihren aktuellen Schritt und beim Herunterladen, soweit messbar, Fortschritt, Geschwindigkeit und Restzeit für die jeweilige Datei.
- Der Verbindungstest in den Einstellungen zeigt während der Prüfung einen laufenden Status und danach das Ergebnis direkt am Knopf.

**Behoben**
- Nemotron 3 lässt sich auch nach einer früheren Einrichtung mit Python 3.14 installieren: Unter Windows baut Transkribor die Python-Umgebung mit 3.13 neu auf und behält Projekte und Einstellungen.

## v0.58.0 — 2026-09-29

**Neu**
- Beim ChatGPT-Abo kannst du für die Korrektur „Automatisch“, Astra, Sol oder Luna wählen und bei Bedarf eine weitere Modell-ID eingeben.
- In den Einstellungen lässt sich für die Sprecher-Erkennung optional NVIDIA Nemotron 3 wählen; pyannote bleibt die Voreinstellung.
- Bei Auswahl von Nemotron 3 richtet Transkribor die benötigten NeMo-Pakete in einer von uns geprüften Fassung selbst ein; den neuesten Stand von NVIDIA holt auf Wunsch ein Knopf in den Einstellungen.
- Fehlerberichte lassen sich jetzt mit einer Vorschau direkt an uns senden; ein Mailprogramm ist dafür nicht mehr nötig.
- Sind automatische Fehlerberichte eingeschaltet, werden jetzt auch Fehler in der Oberfläche gemeldet; Benutzerpfade sowie die Namen vorhandener Projekte und Aufnahmen werden dabei unkenntlich gemacht.

**Sicherheit**
- Bei langen Windows-Benutzernamen oder solchen mit Umlauten wird der Benutzerordner in Fehlerberichten jetzt auch in seiner abgekürzten Schreibweise (etwa `C:\Users\MARCUS~1`) unkenntlich gemacht.

**Behoben**
- Auch bei leichter Korrektur werden klar erkennbare Musik- und Gesangspassagen als „[Musik]“ markiert, statt erfundenen Liedtext zu übernehmen.
- Der Qualitätsvergleich kennzeichnet Zeitfenstergrenzen nicht mehr pauschal als unsicher; Fälle ohne brauchbare Wortzeiten und fehlende Ergebnisse bleiben im Bericht erkennbar.
- Beim Löschen, Neu-Transkribieren und Umbenennen einer Aufnahme bleiben Transkripte anderer Aufnahmen mit Punkten im Namen erhalten.
- Ist eine Transkriptdatei nicht sicher zuordenbar, bricht die Aktion ab, bevor Ton oder Text verändert werden.
- Alte Transkript-Sicherungen ohne lesbaren Zeitstempel werden beim Start nicht mehr automatisch gelöscht.
- Beim bewussten Löschen einer Aufnahme werden ihre eindeutig zuordenbaren alten Sicherungen mit entfernt.
- Beim Umbenennen einer Aufnahme ziehen ihre eindeutig zuordenbaren Sicherungen ohne lesbaren Zeitstempel mit um.

## v0.57.0 — 2026-09-23

**Neu**
- Im Projektmenü kannst du unter „Namen & Fachbegriffe“ bekannte Schreibweisen für die nächsten Korrekturen hinterlegen.

**Behoben**
- Wartende Aufnahmen aus der Seitenleiste werden jetzt bis zu ihrem Start verfolgt; scheitert das Einreihen, meldet Transkribor das.
- Nach dem Löschen eines Projekts können verspätete Speicherungen nicht mehr in ein neu angelegtes Projekt mit demselben Namen geraten.
- Die Werkzeugleiste im Editor bricht ab 768 Pixel Fensterbreite bei Bedarf um, damit Speicherstatus, Suche und Export vollständig sichtbar bleiben.
- Lässt sich die Merkdatei der gemeinsamen Namensliste nicht schreiben — etwa weil die Festplatte voll ist —, bricht der Korrekturlauf nicht mehr ab, sondern sagt es und macht weiter.
- Wartende Aufnahmen bleiben während der gemeinsamen Glossarerstellung korrekt in der Korrekturschlange sichtbar.
- Nach geändertem Projektwissen verwendet die nächste Korrektur keine veralteten KI-Ergebnisse weiter. Schlägt die neue Korrektur fehl, bleibt die bisherige Editorfassung erhalten.
- Eine beschädigte Aufnahme bricht den Korrekturlauf nicht mehr ab: sie wird übersprungen und beim Namen genannt, und der Lauf arbeitet mit den übrigen geeigneten Aufnahmen weiter.
- Konnte nur die Markdown-Fassung nicht geschrieben werden, gilt die Korrektur nicht mehr als fehlgeschlagen: das Ergebnis bleibt erhalten, und der Lauf sagt dazu, dass die Markdown-Fassung veraltet sein kann.
- Passt ein Korrekturergebnis nicht zur Aufnahme, wird daraus kein neues Transkript mehr geschrieben und der Lauf sagt warum: bisher blieb in so einem Fall unbemerkt der unkorrigierte Text stehen, während Erfolg gemeldet wurde.
- Fehlen in einem Korrekturergebnis die Sprecher, sagt der Lauf das jetzt im Protokoll — bisher wurde daraus stillschweigend ein Monolog, in dem die Frage der interviewenden Person der befragten zugeschrieben war.
- Scheitert ein Korrekturlauf, nennt die Schlussmeldung den KI-Anbieter nur noch dann als Ursache, wenn er wirklich nichts geliefert hat — sonst verweist sie auf die Fehlerzeilen des Laufs.

## v0.56.0 — 2026-09-12

**Neu**
- Aus einer geöffneten Aufnahme führt dich der Pfeil links oben zurück auf die Seite des Projekts — und der Projektname in der Seitenleiste bringt dich dorthin statt gleich zur Übersicht.

**Behoben**
- Widersprechen sich zwei Angaben im Gespräch — etwa ein Ort, der nicht zum genannten Land passt —, achtet die Korrektur jetzt darauf: sie klärt den Widerspruch oder schreibt ihn unter „Anmerkungen“, statt ihn wegzuerklären.
- Lässt du eine Aufnahme mit der vollen Korrektur neu durchlaufen, wird die gemeinsame Namensliste des Projekts jetzt mit erneuert statt die alte weiterzuverwenden.

## v0.55.0 — 2026-09-12

**Neu**
- Bei eingeschaltetem Fehlerbericht-Schalter werden jetzt auch Fehler aus Transkription, Korrektur und Video-Import gemeldet — dafür erscheint nach dem Update einmalig die Einrichtungsseite.

**Behoben**
- Die Knöpfe der Seitenleiste heben sich wieder deutlich vom Hintergrund ab.
- Übersicht, Arbeitsfläche, Einstellungen und Versionsseite laufen in schmalen Browserfenstern nicht mehr seitlich aus dem Bild.
- Scheitert der Aufbau des gemeinsamen Glossars an einem Systemfehler, stürzt die Korrektur nicht mehr als Ganzes ab — der Lauf warnt und arbeitet ohne Glossar weiter.
- Beantwortest du die einmalige Frage zu automatischen Fehlerberichten, zeigt der Schalter auf der Versionsseite ab sofort denselben Zustand, der gespeichert ist — vorher konnte er das Gegenteil anzeigen, bis die Seite neu geladen wurde.
- Bei langen Transkriptionsläufen zeigt eine früh fertig gewordene Aufnahme jetzt ihren Zustand statt bis zum Schluss wieder „In Warteschlange…“ — bei einem einzeln gestarteten Korrekturlauf ändert sich noch nichts.
- Löschst du eine Aufnahme während eines Laufs und lädst unter demselben Namen eine neue hoch, zeigt ein zweites Fenster nicht mehr „Fertig“, solange die neue Aufnahme noch gar nicht bearbeitet wurde.
- Trifft ein zweiter Video-Import genau das Ende des ersten und schlägt dann fehl, wird der erste jetzt trotzdem weiterverarbeitet, statt liegenzubleiben — brichst du den zweiten dagegen selbst ab, bleibt auch der erste liegen.

## v0.54.0 — 2026-09-08

**Behoben**
- Eine Aufnahme, die du hochlädst, während schon etwas läuft, meldet ihr Ergebnis jetzt auch dann, wenn sie erst danach an die Reihe kommt.
- Wenn Transkribor kurz nicht antwortet, wird der laufende Vorgang nicht mehr als „fehlgeschlagen" gemeldet: die Anzeige bleibt stehen und zeigt danach das richtige Ergebnis.
- Nach dem Hochladen siehst du jetzt auch, welche Aufnahmen noch auf ihre Korrektur warten und wie viele vor ihnen liegen, statt nur „Transkribiert — noch nicht korrigiert".
- Lädst du mehrere Aufnahmen auf einmal hoch, verfolgt Transkribor jetzt jede von ihnen sofort — vorher nur die zuletzt hinzugefügte, und die Meldung darüber sagte dann das Falsche.
- Klappt ein Video-Import gerade nicht, weil schon einer läuft, sagt Transkribor jetzt, dass die Links in der Liste stehenbleiben — vorher versprach es, sie kämen von selbst danach dran, was für Links nie stimmte.
- Nach einem Video-Import zeigt Transkribor die anschliessende Transkription sofort an — vorher tauchte sie erst mit der nächsten Aktualisierung der Liste auf, und eine, die noch davor scheiterte, meldete sich gar nicht.
- Bei langen Läufen bleibt die Auskunft „Wartet auf Korrektur · noch N vor dieser“ jetzt auch dann richtig, wenn schon sehr viel im Protokoll steht — vorher fielen einzelne Aufnahmen daraus heraus und die Zahl der übrigen war zu klein.

## v0.53.0 — 2026-09-03

**Neu**
- Die Frage, ob Fehler automatisch gemeldet werden dürfen, erscheint jetzt im Fenster von Transkribor statt in einem grauen Kasten des Betriebssystems.
- Auf dem Mac braucht Transkribor ab dieser Fassung macOS 13 oder neuer — mit macOS 12 bleibt v0.52.0 die letzte nutzbare Fassung, auch wenn die App eine neuere meldet; Windows und Linux sind nicht betroffen.

**Behoben**
- Ein Korrekturlauf meldet nicht mehr fälschlich „fehlgeschlagen", wenn nebenbei eine Transkription eine neue Aufnahme ablegt — vorher zählte die fremde Datei als versucht und die Meldung schob es dem KI-Anbieter zu.
- Wer eine Aufnahme während eines laufenden Korrekturlaufs löscht und gleich wieder hochlädt, bekommt sie jetzt sauber neu verarbeitet — vorher konnte der alte Lauf noch über die neue Aufnahme schreiben.
- Auf dem Mac wird eine Fassung, die das laufende macOS gar nicht starten kann, nicht mehr zum Laden angeboten, sondern erklärt, welche macOS-Version sie braucht — beim Sprung von v0.52.0 auf diese Fassung greift das noch nicht, weil dort die alte App entscheidet.

## v0.52.0 — 2026-09-03

**Neu**
- Fehler können auf Wunsch automatisch an uns gehen, ganz ohne Mailprogramm: beim ersten Start fragt Transkribor einmal, danach entscheidet ein Haken unter „Version" — Namen von Projekten, Aufnahmen und Benutzer werden vorher unkenntlich gemacht.

**Behoben**
- Das App-Symbol hat auf dem Mac jetzt die richtige Grösse — im Dock und im Programme-Ordner stand es bisher rund ein Viertel grösser da als seine Nachbarn.
- Die Symbole für Roh-Wörter und Notiz stehen im Transkript kräftiger da — auf Tablets waren sie kaum zu erkennen, weil es dort kein Darüberfahren mit der Maus gibt.
- Ein Fehlerbericht enthält jetzt auch dann noch deine eigentliche Fehlermeldung, wenn Transkribor kurz davor viele Links abgewiesen hat — vorher konnte die Mail ganz ohne den Fehler abgehen, wegen dem du schreibst.
- Die Protokolldateien halten jetzt die vorgesehene Grösse ein — bei sehr langen Einträgen wuchsen sie bisher auf fast das Doppelte an.
- Auf dem Mac legt Transkribor beim ersten Start keine Python-Zwischendateien mehr in seinem eigenen Programmpaket ab — dadurch bleibt dessen Signatur gültig.

**Sicherheit**
- Das Programmfenster bekommt keine Systemrechte mehr zugesprochen, die Transkribor nicht braucht (Kamera, Mikrofon, Standort und ähnliche) — die Fertig-Meldung und das Kopieren des Lizenzschlüssels funktionieren weiterhin.

## v0.51.0 — 2026-09-02

**Neu**
- Wartende Aufnahmen sagen jetzt, worauf sie warten und wie viele noch davor liegen — statt nur „In Warteschlange“.

**Behoben**
- Bricht ein Löschen mittendrin ab, versucht Transkribor den Platz beim nächsten Start wieder freizugeben, sobald der Rest etwa zehn Minuten alt ist — vorher blieb er unsichtbar liegen.
- Ein zu langer Name beim Umbenennen meldet jetzt „Name zu lang“ statt eines Serverfehlers.
- Enthält der neue Name ein Zeichen, das Windows nicht erlaubt, steht das jetzt in der Meldung — vorher hiess es dort fälschlich „Name zu lang“.
- Der Fortschrittsbalken einer gestückelten Korrektur bleibt am Ende nicht mehr eine Stufe zu niedrig stehen.
- Eine Aufnahme, deren Handarbeit geschützt wurde, heisst nicht mehr „Übersprungen" — das las sich, als sei sie liegen geblieben.
- Die Meldung beim Löschen einer laufenden Aufnahme spricht nicht mehr von „Transkription", wenn gerade korrigiert wird.
- Wenn die App einen Link nicht öffnet, steht im Protokoll jetzt der richtige Grund — vorher hiess es immer „Schema nicht erlaubt", auch wenn das gar nicht stimmte.
- Diese Meldung verstummt nicht mehr bis zum Neustart: bisher schwieg sie nach 20 abgelehnten Links, egal wie viel Zeit verging.

## v0.50.2 — 2026-09-01

**Behoben**
- Aufnahmen bleiben nicht mehr versehentlich bis zum Ende eines Auftrags gesperrt (Löschen wurde immer wieder mit „läuft gerade“ abgewiesen), wenn der Fortschrittsbalken oder ein Fehler die interne Buchhaltung durcheinanderbringt.
- Projektnamen, die wie Protokoll-Schlagwörter aussehen (zum Beispiel „active"), und Namen mit eckigen Klammern werden abgelehnt — sie verstellten vorher Fortschrittsanzeige und Dateisperren. Ein altes Projekt mit so einem Namen bleibt nur lesbar, bis es einmal umbenannt ist.
- Der „Korrigieren"-Knopf einer einzelnen Aufnahme wird abgewiesen, solange dieselbe Aufnahme gerade von einem laufenden Auftrag geschrieben wird — statt daneben her zu korrigieren.
- Der projektweite „Alles korrigieren"-Knopf wird abgewiesen, solange eine laufende Transkription die Aufnahmen selbst korrigiert — statt dass zwei Korrekturläufe dieselben Dateien schreiben.
- Löschst du eine wartende Aufnahme und lädst sofort eine gleichnamige neu hoch, während ein Lauf läuft, gilt sie wieder als Teil des Laufs — Umbenennen und Neu-Transkribieren warten dann korrekt, statt der laufenden Verarbeitung in die Quere zu kommen.
- Eine Aufnahme, die während eines laufenden Projektlaufs fertig wird, zeigt sofort ihren richtigen Stand, statt bis zu vier Sekunden lang „Nur Audio — noch nicht transkribiert“ zu behaupten.
- Eine während eines Laufs gelöschte und gleichnamig neu hochgeladene Aufnahme zeigt ihren echten Stand statt „Fertig“ oder „Fehler“ aus dem Lauf der gelöschten Datei — auch dann, wenn der Lauf sie erst Minuten später erneut erreicht.

## v0.50.1 — 2026-08-30

**Behoben**
- Eine während eines laufenden Projektlaufs hinzugefügte Aufnahme zeigt jetzt ihren Fortschritt, statt bis zum Ende des Laufs auf dem Wartesymbol zu stehen — auch bei sehr langen Läufen mit vielen Aufnahmen, und scheitert sie, sagt die Abschlussmeldung das jetzt ebenfalls.
- Lässt du mehrere Aufnahmen auf einmal korrigieren, bleibt keine mehr fälschlich als „in Arbeit“ stehen — sie zeigt wieder ihren richtigen Stand und lässt sich auch wieder löschen. Läuft gleichzeitig eine Transkription, kann es noch vorkommen.
- Lädst du weitere Aufnahmen hoch, während schon eine Transkription läuft, stehen sie als „In Warteschlange“ in der Liste, sobald die gerade laufende Aufnahme fertig ist — statt bis zu ihrem eigenen Beginn wie unbearbeitetes Audio auszusehen.

## v0.50.0 — 2026-08-28

**Neu**
- Die Release-Seite sagt jetzt, was sich in der Fassung geändert hat, statt nur den Hinweis zu Gatekeeper und SmartScreen zu zeigen.

**Behoben**
- Eine einzelne, sehr lange Protokollzeile leert den Fehlerbericht nicht mehr — sie wird gekürzt und als gekürzt markiert.
- Löschen, Umbenennen oder Neu-Transkribieren einer Aufnahme, die gerade bearbeitet wird, meldet „wird gerade bearbeitet — bitte warten" statt eines Fehlers und lässt die Aufnahme nie halb zurück.

## v0.49.1 — 2026-08-28

**Neu**
- Fehlerbericht direkt aus der App (unter *Version*): vorbereitete E-Mail mit Protokollauszug, Vorschau vor dem Senden.
- Startseite zeigt bis zu acht Projekte als Karten mit Fortschritt.

**Behoben**
- Auf Touch-Geräten sind die `⋯`-Menüs und die Sprecherauswahl wieder sichtbar.
- Das Schliesskreuz bleibt in gescrollten Dialogen oben.
- Die Anzeige während eines Laufs zeigt die Korrekturphasen wieder; ein Totalausfall der Korrektur endet rot statt „fertig".
- Eine während eines Laufs hinzugefügte Aufnahme geht bei Fehlschlag oder Abbruch nicht mehr verloren.
- Löschen einer Aufnahme in Bearbeitung meldet „bitte warten" statt einen Fehler mit halb gelöschter Aufnahme.

**Sicherheit (Desktop-App)**
- Links aus Transkripten öffnen nur noch normale Web-Adressen; das Fenster kann nicht mehr auf fremde Seiten umgelenkt werden.

`v0.49.0` ist nur eine Markierung ohne Download — inhaltlich gleich.
