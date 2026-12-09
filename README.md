# Clip-Recorder

Nimmt TV-Livestreams (ARD, ZDF, eigene m3u8-URLs) auf dem Heimserver auf. Clips schneidest du direkt im Browser, auch während die Aufnahme noch läuft: über In-/Out-Punkte im Editor, nach Uhrzeit oder per Knopfdruck („letzte 60 s“).

- **Aufnahme:** ffmpeg kopiert den Stream ohne Neucodierung (`-c copy`) und schreibt in jedes 4-s-Segment die echte Uhrzeit.
- **Clips:** wahlweise *schnell & verlustfrei* (Stream-Copy, auf ca. 1–2 s genau) oder *framegenau* (H.264-Neucodierung)
- **Zeitplan:** einmalig oder wöchentlich
- **Aufräumen:** Aufnahmen nach 14 Tagen, Clips nach 30 Tagen (einstellbar)
- **Speicherschutz:** Anzeige und Warnung; unter 2 GB frei werden Aufnahmen automatisch gestoppt
- **Erreichbarkeit:** `http://clip.local` im Heimnetz, über das Tailnet unter `http://clip`

---

## 1. LXC auf Proxmox anlegen

In der Proxmox-Oberfläche: **Create CT**

| Einstellung | Wert |
|---|---|
| Hostname | `clip` (daraus wird `clip.local`) |
| Template | Debian 12 |
| Unprivileged | ja |
| CPU / RAM | 2 Kerne / 2 GB (für framegenaue Clips gern 4 Kerne) |
| Disk | so viel wie möglich; Faustregel: **ca. 2–3 GB pro Stunde Aufnahme** |
| Netzwerk | DHCP oder feste IP im Heimnetz |

Danach unter *Options → Features* **nesting** und **keyctl** aktivieren (für Docker).

Für Tailscale braucht der Container `/dev/net/tun`. Trag dazu **auf dem Proxmox-Host** in `/etc/pve/lxc/<ID>.conf` diese Zeilen ein:

```
lxc.cgroup2.devices.allow: c 10:200 rwm
lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file
```

Danach den Container starten bzw. neu starten.

## 2. Im Container: Docker, mDNS, Tailscale

```bash
apt update && apt install -y curl avahi-daemon
curl -fsSL https://get.docker.com | sh

# clip.local im Heimnetz (Avahi veröffentlicht den Hostnamen automatisch)
hostnamectl set-hostname clip
systemctl enable --now avahi-daemon

# Tailnet über deinen Headscale
curl -fsSL https://tailscale.com/install.sh | sh
tailscale up --login-server https://hs.mrdtl.de --hostname clip
```

`tailscale up` zeigt einen Registrierungslink bzw. Key. Bestätigen kannst du ihn auf tuebingen:

```bash
headscale nodes register --user mannheim --key <KEY>
```

Alternativ legst du vorher einen Pre-Auth-Key an und übergibst ihn mit `--authkey`.

## 3. Clip-Recorder starten

Kopiere den Ordner `clip-recorder` in den Container, z. B. nach `/opt/clip-recorder`:

```bash
cd /opt/clip-recorder
docker compose up -d --build
```

Fertig:
- **Heimnetz:** http://clip.local
- **Tailnet:** http://clip, falls MagicDNS in Headscale aktiv ist, sonst über die `100.x.y.z`-Adresse (`tailscale ip -4`)

Alle Daten (Aufnahmen, Clips, Datenbank) liegen in `./data`.

Updates nach Codeänderungen: `docker compose up -d --build`
Logs: `docker compose logs -f`

> `.local`-Namen funktionieren auf macOS, iOS, Windows 10/11 und Linux mit Avahi. Ältere Android-Geräte lösen `.local` teils nicht auf. Dann nimmst du die IP-Adresse oder den Tailnet-Namen.

---

## 4. Erste Schritte

1. **Aufnahme:** Sender wählen, optional Titel und Stoppzeit, dann *Aufnahme starten*.
2. **Uhrzeit abgleichen (einmal pro Sender):** Ein Livestream läuft dem Fernsehbild einige Sekunden hinterher. Im Editor auf den Tagesschau-Gong um 20:00:00 spulen, pausieren und unter *Uhrzeit abgleichen* `20:00:00` eintragen. Damit stimmen alle Uhrzeiten (Clip nach Uhrzeit, Dateinamen) mit der echten Sendezeit überein.
3. **Clips:**
   - **Editor:** In-/Out-Punkt setzen, mit *Bereich abspielen* prüfen, dann *Clip erstellen*.
   - **Clips → Clip nach Uhrzeit:** Von/Bis in Sendezeit eintragen.
   - **Aufnahme-Tab:** *Letzte 30 s / 60 s / 2 min* für spontane Momente.

   Ist „Nach Fertigstellung herunterladen“ aktiv, lädt der Browser den Clip automatisch herunter.

### Tastenkürzel im Editor

| Taste | Funktion |
|---|---|
| Leertaste / K | Play/Pause |
| I / O | In- / Out-Punkt setzen |
| P | markierten Bereich abspielen |
| ← / → | ±1 s |
| Shift+← / Shift+→, J / L | ±10 s |
| , / . | ±1 Bild |

---

## Hinweise

- **Stream-URLs** ändern sich gelegentlich. Neue URL finden: Livestream in der Mediathek öffnen, Entwicklertools (F12) → Netzwerk → nach `m3u8` filtern → die `master.m3u8` unter *Einstellungen → Sender* eintragen.
- **Abbrüche:** Reißt der Stream ab, verbindet sich die Aufnahme automatisch neu. An der Lücke springt die Uhrzeitanzeige im Editor; Clips über die Lücke hinweg funktionieren trotzdem.
- **Tonspur:** Bei mehreren Tonspuren wird automatisch die normale deutsche Spur gewählt, nicht Audiodeskription oder Klare Sprache.
- **Neustart:** Laufende Aufnahmen werden bei `docker compose down` sauber beendet und nach einem Neustart automatisch fortgesetzt, solange sie nicht gestoppt wurden.
- **Rechtliches:** Aufnahmen für den privaten Gebrauch sind zulässig (§ 53 UrhG). Clips zu veröffentlichen ist nur im Rahmen des Zitatrechts (§ 51 UrhG) erlaubt. Deshalb ist die Oberfläche bewusst nur im Heimnetz und im Tailnet erreichbar.
