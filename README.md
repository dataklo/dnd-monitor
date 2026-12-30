# DND Monitor für Snom D385

Ein einfaches Dashboard, das den Telefonstatus deiner Snom-Telefone als große Kacheln im Browser anzeigt.
Perfekt für Empfang, Backoffice oder ein Wand-Tablet.

- 🟩 **Grün durchgehend** = frei
- 🟩 **Grün pulsierend** = Hörer abgenommen, wählt
- 🟨 **Gelb pulsierend** = eingehender Anruf
- 🟨 **Gelb durchgehend** = im Gespräch
- 🟦 **Blau** = dauerhafte Rufumleitung aktiv
- 🟥 **Rot** = DND aktiv
- ⬛ **Schwarz mit Rand** = nicht erreichbar
- **Grau** = Status unbekannt

![Beispielansicht DND Monitor](docs/dashboard-example.svg)

---

## Inhalt

1. [Was macht das Projekt?](#was-macht-das-projekt)
2. [Voraussetzungen](#voraussetzungen)
3. [Schnellstart (interaktiv)](#schnellstart-interaktiv)
4. [Was installiert das Skript genau?](#was-installiert-das-skript-genau)
5. [Weboberflächen und Login](#weboberflächen-und-login)
6. [Telefone benennen und sortieren](#telefone-benennen-und-sortieren)
7. [Snom Action-URLs](#snom-action-urls)
8. [DND per Klick auf Kachel](#dnd-per-klick-auf-kachel)
9. [Betrieb im Alltag](#betrieb-im-alltag)
10. [Update](#update)
11. [Deinstallation](#deinstallation)
12. [Tipps für Dauerbetrieb (Tablet/Monitor)](#tipps-für-dauerbetrieb-tabletmonitor)
13. [Fehlerbehebung](#fehlerbehebung)

---

## Was macht das Projekt?

Der DND Monitor nimmt Statusmeldungen von Snom-Telefonen entgegen und zeigt sie live als Dashboard an.

Zusätzlich gibt es eine zweite, schreibgeschützte Ansicht für Kollegen (mit Login), die nur den Status sehen sollen.

---

## Voraussetzungen

- Ubuntu / Debian (auch als Proxmox-Container möglich)
- Internetzugang auf dem Server
- Root-Zugriff oder Benutzer mit `sudo`
- Snom-Telefone, die Action-URLs senden dürfen

---

## Schnellstart (interaktiv)

> Die Installation ist jetzt interaktiv und fragt dich Schritt für Schritt.

### 1) Als root anmelden

```bash
sudo -i
```

### 2) Git installieren (falls noch nicht vorhanden)

```bash
apt update
apt install -y git
```

### 3) Repository klonen

```bash
cd /opt
git clone https://github.com/dataklo/dnd-monitor.git dnd-monitor
cd dnd-monitor
```

### 4) Interaktive Installation starten

```bash
./install.sh
```

Während der Installation fragt das Skript z. B.:

- ob die Installation gestartet werden soll
- ob am Ende direkt der Service-Status angezeigt werden soll

Am Ende bekommst du eine kompakte Zusammenfassung mit URLs und den nächsten Befehlen.

---

## Was installiert das Skript genau?

Das Installationsskript führt folgende Aufgaben aus:

1. installiert Systempakete
2. kopiert das Projekt nach `/opt/dnd-monitor`
3. baut eine Python-Virtualenv
4. installiert Python-Abhängigkeiten
5. erstellt Standard-Konfigurationen (falls nicht vorhanden)
6. schreibt den systemd-Service
7. aktiviert und startet den Service

Installierte Pakete:

- `python3`
- `python3-venv`
- `python3-pip`
- `rsync`
- `git`
- `curl`
- `nano` ✅
- `htop` ✅

Damit sind **nano** (Editor) und **htop** (Systemmonitor) direkt mit dabei.

---

## Weboberflächen und Login

Nach erfolgreicher Installation:

- Verwaltung (Port 80): `http://<SERVER-IP>/`
- Hauptoberfläche: `http://<SERVER-IP>:5000`
- Nur-Anzeige (mit Login): `http://<SERVER-IP>:5001`

Beispiel:

```text
http://192.168.1.20:5000
```

Die Read-Only-Zugangsdaten werden in dieser Datei abgelegt:

```text
/opt/dnd-monitor/config/readonly-auth.env
```

Anzeigen mit:

```bash
cat /opt/dnd-monitor/config/readonly-auth.env
```

Hinweis:
Die Event/API-Endpunkte (`/status/...` und `/api/...`) bleiben erreichbar,
damit Telefone weiterhin Status senden können.

---

## Telefone benennen und sortieren

Öffne die Verwaltung unter `http://<SERVER-IP>/` auf Port 80.
Beim Laden ist die Bearbeitung ausgeschaltet. Über **Kacheln bearbeiten** kannst du Namen, Anordnung, Überschriften und DND-Freigaben ändern. Mit **Bearbeitung beenden** kehrst du zur Ansicht zurück. Falls Änderungen offen sind, kannst du das Verwerfen abbrechen und erst speichern. Der Schalter schützt vor versehentlichen Änderungen und ist keine Zugangskontrolle.

Klicke auf eine Kachel und danach auf ihren Zielplatz. Ein erneuter Klick auf dieselbe Kachel bricht die Auswahl ab.
Bearbeite die Namen direkt und ziehe eine Kachel am Griff auf ihre Zielposition.
Auf dem Tablet kannst du die Pfeiltasten verwenden. Belegte Plätze werden getauscht.
Mit **+ Freier Platz** ergänzt du eine Lücke am Ende. Beim Verschieben auf eine
Lücke bleibt der alte Platz frei. Entfernen eines freien Platzes rückt den Rest auf.
**Ausblenden** lässt den Platz frei. **Einblenden** nutzt die erste Lücke oder
hängt das Telefon an. Alternativ ein ausgeblendetes Telefon direkt auf einen
freien Platz ziehen. Neue Telefone bleiben bis dahin ausgeblendet.
Mit **+ Zwischenüberschrift** ergänzt du z. B. Büro oder Homeoffice. Bearbeite den Titel, verschiebe ihn mit den Pfeilen und wähle **Speichern**. Jede Überschrift beginnt eine neue Zeile auf beiden Dashboards.

Die IP-Adresse stammt aus der letzten Statusmeldung. Darunter zeigt die Verwaltung für jedes Telefon die zuletzt erkannte **Firmware-Version**. Der Monitor liest sie bei Aktions- und Poll-Meldungen aus dem HTTP-Header `User-Agent` des Snom-Telefons. Die Versionsnummer bleibt auch bei einem Ausfall gespeichert. Solange keine Version erkannt wurde, erscheint „Firmware: unbekannt“.

Bei angepasstem User-Agent kannst du die Poll-URL am Telefon optional um `&fw=$firmware_version` ergänzen (in XML `&amp;fw=$firmware_version`), sofern die Firmware diese Variable auflöst. Der Monitor akzeptiert z. B. `10.1.175.10` oder `snomD385-SIP 10.1.175.10`. Leere oder nicht ersetzte Werte überschreiben den letzten bekannten Stand nicht.

Der Statuspunkt zeigt alle drei Sekunden Frei (grün), Wählt (grün pulsierend), Klingelt oder Im Gespräch (gelb),
Umgeleitet (blau), DND (rot), Offline (schwarz) oder Unbekannt (grau). Je nach Bildschirmbreite erscheinen 4, 2 oder 1 Kachel pro Zeile.
Verschieben, Platzänderungen sowie Ein- und Ausblenden speichern automatisch
auch offene Namensänderungen. Beide Dashboards fragen alle 1,5 Sekunden neu ab.
Für reine Namensänderungen und Importvorschauen **Speichern** wählen.

**Exportieren** lädt den aktuellen Bearbeitungsstand als `users.json` herunter.
**Importieren** prüft eine JSON-Datei bis 1 MB und zeigt eine Vorschau.
Erst **Speichern** ersetzt die Namens- und Sortierkonfiguration. Bestehende
Statusdaten bleiben erhalten. Telefone mit Status, die im Import fehlen,
erscheinen ausgeblendet unter ihrer MAC-Adresse. Zugangsdaten sind im Export nicht enthalten.

Port 80 erlaubt die Verwaltung ohne Anmeldung. Beschränke den Zugriff auf
vertrauenswürdige Geräte. Auf den Ports 5000 und 5001 ist die Verwaltung gesperrt.

### Telefon und Firmware-Seite öffnen

Ein Klick auf die **IP-Adresse** öffnet die Telefonoberfläche in einem neuen Tab. **Firmware** öffnet die Update-Seite desselben Telefons, z. B. `https://192.168.11.143/update.htm`. Dabei startet kein Update. Beide Links funktionieren auch beim Bearbeiten und bei ausgeblendeten Telefonen. Sie erscheinen nur bei direkt gemeldeten privaten IPv4-Adressen im LAN oder VPN. Der Browser muss das Telefon auf Port 443 erreichen können und prüft das Zertifikat selbst. Bei einer Warnung das Zertifikat am Gerät prüfen und gegebenenfalls im Browser als vertrauenswürdig hinterlegen.

Für den gemeinsamen Webzugang aller Telefone öffnest du **Telefon-Anmeldung**, trägst Benutzername und Passwort ein und wählst **Anmeldung speichern**. Der Monitor ergänzt die Daten erst beim Öffnen, z. B. `https://benutzer:passwort@192.168.11.143/update.htm`. Sonderzeichen werden automatisch kodiert. Je nach Browser und Telefon kann trotzdem ein Anmeldedialog erscheinen. Die DND-Schaltung verwendet weiterhin ihre eigenen Zugangsdaten.

Die erste Einrichtung schaltet diesen Browser frei. In einem weiteren Browser einmal dieselben Daten eingeben und **Browser freischalten** wählen. Die Freigabe gilt per Cookie für maximal ein Jahr. **Diesen Browser abmelden** entfernt das Cookie. **Zugangsdaten ändern** widerruft die anderen Freigaben. **Anmeldung für alle löschen** entfernt die gespeicherten Daten. Bereits im Browser gespeicherte Telefonanmeldungen können bis zum Beenden des Browsers aktiv bleiben.

#### Sicherheit

Die Zugangsdaten stehen auf dem Server im Klartext in `/opt/dnd-monitor/data/phone-login.json` mit Dateirechten `0600`. Sie gehören weder zur exportierten Konfiguration noch zum Git-Repository. Die Verwaltung auf Port 80 überträgt die Zugangsdaten und die Weiterleitung zum Telefon weiterhin über unverschlüsseltes HTTP. Die Ziel-URL kann samt Passwort im Browser, im Verlauf oder in Protokollen sichtbar sein. Zugriff auf den Monitor, die Statusmeldungen und die Telefone auf vertrauenswürdige Geräte im LAN oder VPN beschränken. Die IP-Adresse vor dem Öffnen prüfen.

### Konfiguration von Hand bearbeiten

Alternativ die Konfigurationsdatei öffnen:

```bash
nano /opt/dnd-monitor/config/users.json
```

Beispiel:

```json
{
  "users": {
    "00041393C660": {
      "name": "Empfang",
      "id": 1
    },
    "00041393C661": {
      "name": "Büro 1",
      "id": 2
    }
  }
}
```

### Bedeutung der `id` und der Plätze

Bei alten Dateien ohne `slots` bestimmt die ID die Sortierung. Nach dem Speichern
ist `slots` maßgeblich. Beispiel für zwei Telefone mit einer Lücke dazwischen
ist `"slots": ["00041393C660", null, "00041393C661"]` neben `users`.
Telefone ohne Platz sind ausgeblendet. Export und Import erhalten auch leere Randplätze.

Für die alte Sortierung gilt

- `1` = links oben
- danach fortlaufend in Leserichtung
- fehlende IDs werden einfach übersprungen

Unbekannte MAC-Adressen werden automatisch in `users.json` angelegt
und bekommen die nächste freie ID (ab `101`).

Danach neu starten:

```bash
systemctl restart dnd-monitor
```

---

## Snom Action-URLs

Unter **Kacheln verwalten → Snom-Aktions-URLs zum Kopieren** findest du die Adressen mit dem aktuellen Hostnamen. Verwende einen Namen, den die Telefone im LAN oder VPN auflösen und erreichen können. Trage am Snom unter **Aktions-URL** die Adressen in die gleichnamigen Felder ein. Lass `$mac` stehen.

| Feld am Telefon | URL |
| --- | --- |
| DND ein | `http://<SERVER-IP>:5000/status/dnd-on?mac=$mac` |
| DND aus | `http://<SERVER-IP>:5000/status/dnd-off?mac=$mac` |
| Weiterleitung an | `http://<SERVER-IP>:5000/status/redirection-on?mac=$mac` |
| Weiterleitung aus | `http://<SERVER-IP>:5000/status/redirection-off?mac=$mac` |
| Eingehender Anruf | `http://<SERVER-IP>:5000/status/incoming?mac=$mac` |
| Telefon betriebsbereit | `http://<SERVER-IP>:5000/status/ready?mac=$mac&dnd=$dnd_mode1&calls=$nr_ongoing_calls` |
| Beim Hörer abnehmen | `http://<SERVER-IP>:5000/status/offhook?mac=$mac` |
| On-hook (Auflegen) | `http://<SERVER-IP>:5000/status/onhook?mac=$mac` |
| Verpasster Anruf | `http://<SERVER-IP>:5000/status/missed?mac=$mac` |
| Anruf verbunden | `http://<SERVER-IP>:5000/status/connected?mac=$mac` |
| Anruf beendet | `http://<SERVER-IP>:5000/status/disconnected?mac=$mac` |
| Poll-URL | `http://<SERVER-IP>:5000/status/heartbeat?mac=$mac&dnd=$dnd_mode1&calls=$nr_ongoing_calls` |

Trage **beide Hörer-Aktionen** ein. Beim Abnehmen ohne eingehenden oder verbundenen Anruf pulsiert die Kachel sanft grün und zeigt „Wählt“, auch bei aktivem DND. Das Telefon meldet das Abheben bereits vor der ersten gewählten Ziffer. Beim Auflegen ohne Gespräch wird die Kachel wieder grün oder bei aktivem DND rot. Bleibt die Meldung zum Auflegen aus, endet „Wählt“ nach zwei Minuten. Ein Poll mit null Gesprächen beendet das Wählen nicht.

Bei einem eingehenden Anruf pulsiert die Kachel gelb und zeigt „Klingelt“. Sobald das Gespräch verbunden ist, leuchtet die Kachel durchgehend gelb. Beide Zustände haben Vorrang vor „Wählt“. Auch bei verpassten oder beendeten Anrufen endet das Pulsieren.

„Wählt“ und „Klingelt“ pulsieren im gleichen Takt. Der Hintergrund wird eine Sekunde lang dunkler und eine Sekunde lang wieder heller. Schrift und Kachelgröße bleiben unverändert. Bei reduzierter Bewegung auf dem Tablet fällt der Helligkeitsunterschied geringer aus.

**Weiterleitung an** und **Weiterleitung aus** melden die dauerhafte Rufumleitung am jeweiligen Telefon. Ist sie aktiv, erscheint die Kachel blau mit „Umgeleitet“. Beim Wählen, Klingeln und im Gespräch sowie bei DND oder Offline bleibt die jeweilige Farbe erhalten. „Umgeleitet“ erscheint dann als zusätzlicher Hinweis. Diese Einstellung bleibt bis zur nächsten Umleitungsmeldung gespeichert. Der Poll erfasst sie nicht. War die Umleitung bereits vor der Einrichtung aktiv, erkennt der Monitor sie erst bei der nächsten Meldung vom Telefon.

### XML für die Provisionierung

Kopiere den Block unter **Kacheln verwalten → Snom-Aktions-URLs zum Kopieren → XML für die Provisionierung**. Ein Klick in das Textfeld markiert den ganzen Block. Ersetze die bisherigen Einträge innerhalb von `<phone-settings>` durch den Block. Die [Poll-URL](https://service.snom.com/spaces/wiki/pages/234341222/action_poll_url) ist bei der D-Serie ab Firmware **10.1.35.0** verfügbar. Im folgenden Beispiel steht `dnd-monitor.example` für den internen Hostnamen des Monitors.

```xml
<!-- Aktions-URL -->
<action_dnd_on_url perm="R">http://dnd-monitor.example:5000/status/dnd-on?mac=$mac</action_dnd_on_url>
<action_dnd_off_url perm="R">http://dnd-monitor.example:5000/status/dnd-off?mac=$mac</action_dnd_off_url>
<action_redirection_on_url perm="R">http://dnd-monitor.example:5000/status/redirection-on?mac=$mac</action_redirection_on_url>
<action_redirection_off_url perm="R">http://dnd-monitor.example:5000/status/redirection-off?mac=$mac</action_redirection_off_url>
<action_incoming_url perm="R">http://dnd-monitor.example:5000/status/incoming?mac=$mac</action_incoming_url>
<action_setup_url perm="R">http://dnd-monitor.example:5000/status/ready?mac=$mac&amp;dnd=$dnd_mode1&amp;calls=$nr_ongoing_calls</action_setup_url>
<action_offhook_url perm="R">http://dnd-monitor.example:5000/status/offhook?mac=$mac</action_offhook_url>
<action_onhook_url perm="R">http://dnd-monitor.example:5000/status/onhook?mac=$mac</action_onhook_url>
<action_missed_url perm="R">http://dnd-monitor.example:5000/status/missed?mac=$mac</action_missed_url>
<action_connected_url perm="R">http://dnd-monitor.example:5000/status/connected?mac=$mac</action_connected_url>
<action_disconnected_url perm="R">http://dnd-monitor.example:5000/status/disconnected?mac=$mac</action_disconnected_url>
<action_poll_url perm="R">http://dnd-monitor.example:5000/status/heartbeat?mac=$mac&amp;dnd=$dnd_mode1&amp;calls=$nr_ongoing_calls</action_poll_url>
<action_poll_mode perm="R">rel</action_poll_mode>
<action_poll_period perm="R">60</action_poll_period>
```

Der [relative Modus](https://service.snom.com/spaces/wiki/pages/234342064/action_poll_mode) sendet die Poll-Meldung alle [60 Sekunden](https://service.snom.com/spaces/wiki/pages/234341808/action_poll_period). Dafür ist kein tägliches Zeitfenster erforderlich.

### Status pro Telefon abgleichen

Bei gemeinsamer Rufnummer bleibt jede MAC-Adresse eine eigene Kachel. Die Start- und Poll-URLs übermitteln den lokalen DND-Zustand der ersten Identität (`$dnd_mode1`) und die Zahl laufender Gespräche (`$nr_ongoing_calls`). Die normalen Aktions-URLs melden Änderungen weiterhin sofort. In XML steht zwischen den Parametern `&amp;`, im Eingabefeld des Telefons ein einfaches `&`.

- **Telefon neu gestartet** – „Telefon betriebsbereit“ verwirft den bisherigen Gesprächs-, Klingel-, Wahl- und DND-Zustand und übernimmt die frisch gemeldeten Werte. Die Startmeldung ersetzt keine regelmäßige Poll-Meldung.
- **Monitor neu gestartet** – Gespeicherte Live-Zustände bleiben bis zur neuen Meldung grau. Als offline erkannte Geräte bleiben schwarz. Für Grün müssen DND und Gesprächsstatus neu bestätigt sein. Ein reines Lebenszeichen oder ein erreichbarer HTTPS-Port genügt dafür nicht.
- **Tablet neu gestartet** – Nach dem Laden ruft die Anzeige sofort den Serverstand ab, danach alle 1,5 Sekunden. Fällt die Verbindung aus, zeigt eine Warnung den letzten erfolgreichen Abruf.

Unter **Letzte Poll-Meldung** kannst du die Werte der letzten Start- und Poll-Meldung vergleichen. Bleiben DND oder Gespräche nach dem Start unbekannt, prüfe die Poll-URL am Telefon. Bei einem regulären Intervall von 60 Sekunden sollte der nächste erfolgreiche Poll fehlende Werte ergänzen. Klingeln, Hörerstatus und Rufumleitung kommen über eigene Aktionen.

Teste die neue Poll-URL zunächst an einem Gerät. [Snom dokumentiert die Variablen](https://github.com/Snomio/Documentation/blob/master/docs/xml_minibrowser/triggering.md#runtime-variables), weist aber auf Unterschiede je nach Ereignis hin. Klappe in der Verwaltung **Letzte Poll-Meldung** auf. Prüfe bei ein- und ausgeschaltetem DND sowie während eines längeren Gesprächs, ob die angezeigten Werte nach dem nächsten Poll stimmen. Bei einer anderen lokalen Identität die Ziffer in `$dnd_mode1` anpassen.

Der Monitor wertet DND (`on`/`off` oder `1`/`0`) und Gesprächszahl separat aus. Bei „nicht gemeldet“ bleibt der zuletzt bekannte Wert erhalten. Das gilt auch für die alte Poll-URL ohne Statusparameter. Eine Kachel mit ausschließlich einem Lebenszeichen bleibt grau, bis ein Status vorliegt. Ein Gesprächszähler von null beendet kein Klingeln. Dafür gibt es die Ereignisse „Verpasster Anruf“ und „Anruf beendet“.

### Erreichbarkeit im LAN und VPN

**Polling ist für alle Telefone aktiv.** Die erste gültige Poll-Meldung kann ein neues Telefon anlegen. Es erscheint unter **Ausgeblendet** und hat keine DND-Freigabe. Alte Konfigurationen und Importe mit `use_poll` funktionieren weiterhin. Der Monitor ignoriert diesen Schalter und lässt ihn beim nächsten Speichern weg.

- **Bis zur ersten Poll-Meldung** prüft der Monitor direkt gemeldete private IPv4-Adressen (RFC 1918) über TCP-Port 443. Die Prüfung wartet höchstens zwei Sekunden und pausiert 20 Sekunden zwischen den Runden. Nach zwei Fehlversuchen wird die Kachel schwarz. Eine erfolgreiche Verbindung oder direkte Statusmeldung hebt den Ausfall auf. Bei weitergeleiteten Meldungen mit abweichender Quell-IP, öffentlichen IPs und IPv6 entfällt die Portprüfung.
- **Ab der ersten Poll-Meldung** ersetzt das Lebenszeichen die Portprüfung für dieses Telefon. Nach drei Minuten ohne Poll- oder Aktionsmeldung wird die Kachel schwarz. Die nächste Meldung hebt den Ausfall auf.
- **Bei der Einrichtung** unter **Aktions-URL-Poll-Einstellungen** den Modus **Relativ** und das Intervall **60 Sekunden** prüfen. In der Verwaltung muss sich „Letzte Poll-Meldung“ regelmäßig aktualisieren. Falls das Telefon `$mac` in der Poll-URL nicht ersetzt, in der Verwaltung auf der Kachel die Poll-Meldung aufklappen und die Adresse mit fester MAC übernehmen.

DND per Klick erfordert weiterhin eine Verbindung vom Monitor zum Telefon.

---

## DND per Klick auf Kachel

Setze in der Verwaltung pro Telefon den Haken **DND-Umschalten erlauben** und wähle **Speichern**. Ohne Freigabe (auch bei alten Konfigurationen) ist der Schaltbefehl gesperrt. Statusmeldungen funktionieren weiterhin.

Tippe in der Hauptansicht auf eine beliebige Stelle der freigegebenen Kachel und bestätige das Umschalten. Mit der Tastatur funktionieren auch Eingabetaste und Leertaste.

Der Monitor schaltet DND über HTTPS auf Port 443 an der direkt gemeldeten privaten IPv4-Adresse. Nur für diesen Aufruf akzeptiert er auch selbstsignierte, abgelaufene oder auf einen anderen Namen ausgestellte Zertifikate. Die Verbindung ist verschlüsselt, die Identität des Telefons wird dabei nicht geprüft. Nur im vertrauenswürdigen LAN oder VPN verwenden. Die Aktions- und Poll-URLs vom Telefon zum Monitor auf Port 5000 bleiben unverändert.

Bei der Digest-Anmeldung fordert das Telefon mit HTTP 401 zunächst eine Anmeldung an. Lehnt es den Schaltbefehl danach mit 401 ab, wartet der Monitor eine halbe Sekunde und versucht es einmal mit einer neuen Digest-Anmeldung. Die Sitzungscookies gelten nur für diesen Klick. Bei einer erneuten Ablehnung erscheint eine Fehlermeldung.

**Wenn die HTTPS-Antwort ausbleibt**, kann DND bereits umgeschaltet sein. Der Monitor berücksichtigt Rückmeldungen seit dem Klick und wartet nach einem Verbindungsabbruch oder einer Zeitüberschreitung noch bis zu zwei Sekunden. Nur eine passende DND-Meldung von derselben MAC- und IP-Adresse bestätigt den Wechsel. War der vorherige Zustand unbekannt, zählt nur eine direkte Aktion „DND ein“ oder „DND aus“. Ein Poll kann den Wechsel nur bestätigen, wenn er einen geänderten DND-Wert liefert.

Bei „DND-Umschaltung nicht bestätigt“ prüfe vor dem nächsten Klick den DND-Status am Telefon. Ein zweiter Klick könnte DND wieder zurückschalten. Der Monitor wiederholt den Befehl bei fehlender Antwort oder bei einer abgelehnten Folgeseite nach einer Weiterleitung nicht.

Der folgende Befehl fragt nach dem Passwort und **schaltet DND um**.

```bash
curl --insecure --digest -u root "https://<telefon-ip>/command.htm?key=DND"
```

Schutzmechanismen:

- Sicherheitsabfrage vor dem Auslösen
- Pro Telefon ist nur ein Schaltvorgang gleichzeitig möglich. Zwischen zwei Klicks liegen mindestens fünf Sekunden.

---

## Betrieb im Alltag

Service-Status:

```bash
systemctl status dnd-monitor --no-pager
```

Neustarten:

```bash
systemctl restart dnd-monitor
```

Logs live:

```bash
journalctl -u dnd-monitor -f
```

Hilfreiche Admin-Tools:

```bash
nano /opt/dnd-monitor/config/users.json
htop
```

---

## Update

Solange die Verwaltung geöffnet ist, prüft der Server beim Aufruf und danach
etwa alle fünf Minuten den Branch `main` auf GitHub. Bei Fehlern versucht er
es nach einer Minute erneut. Der graue Button wird nur bei einem neueren,
per Fast-forward installierbaren Stand aktiv. Erst Klick und Bestätigung
starten die Installation. Es ist kein Update-Passwort erforderlich.
Wer Port 80 erreicht, kann das Update auslösen. Zugriff auf das Verwaltungsnetz
beschränken. Die Anmeldung auf Port 5001 bleibt unverändert.

Der separate systemd-Dienst holt `main` von GitHub per Fast-forward, installiert
Python-Abhängigkeiten, startet den Monitor neu und prüft alle drei Ports.
Voraussetzung ist ein sauberer Checkout auf `main` mit GitHub-Lesezugriff.
Bei Fehlern `journalctl -u dnd-monitor-update -n 50 --no-pager` prüfen.
Kein automatisches Rollback. Änderungen an Systempaketen oder systemd-Units
erfordern weiterhin das Konsolenupdate.

```bash
cd /opt/dnd-monitor
./update.sh
```

Ablauf:

- `git pull`
- `install.sh` erneut ausführen
- Service mit neuer Version starten

---

## Deinstallation

```bash
cd /opt/dnd-monitor
./uninstall.sh
```

Dabei werden Service und Projektverzeichnis entfernt.

---

## Tipps für Dauerbetrieb (Tablet/Monitor)

Die Legende bleibt unten stehen. Ist ein Telefon länger als zehn Minuten schwarz, zeigt die Kachel den letzten bestätigten Kontakt mit Datum und Uhrzeit in der Zeitzone des Tablets. Für die Portprüfung zählt auch eine erfolgreiche Verbindung ohne Anruf.

Kann das Tablet die Daten nicht abrufen, erscheint nach einem Fehler oder spätestens beim Anfrage-Timeout nach sechs Sekunden eine Warnung. Vorhandene Kacheln zeigen den letzten Stand, DND-Klicks sind gesperrt. Das Dashboard versucht es alle 1,5 Sekunden erneut und blendet die Warnung beim nächsten Erfolg aus. Die Telefonzustände auf dem Server bleiben davon unberührt.

- Browser im Vollbild
- Bildschirm-Sperre deaktivieren
- Dashboard als Startseite setzen
- Optional: Kiosk-Modus verwenden

---

## Fehlerbehebung

### Service startet nicht

```bash
journalctl -u dnd-monitor -n 200 --no-pager
```

### Port 80, 5000 oder 5001 nicht erreichbar

Alle drei Ports müssen frei sein. Port 80 erfordert ggf. Binderechte (CAP_NET_BIND_SERVICE). Ein anderer Webserver auf Port 80 verhindert den Start des Dienstes.

- Firewall prüfen
- Container/VM-Netzwerk prüfen
- Mit `ss -tulpen | grep 500` kontrollieren, ob Prozesse lauschen

### Login für Port 5001 vergessen

```bash
cat /opt/dnd-monitor/config/readonly-auth.env
```

---

Viel Erfolg beim Einrichten 👋
