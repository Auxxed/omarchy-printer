# Printer (for Linux & Omarchy)

**CUPS printer ink levels, one-click scanning, photocopies, and print queue control — as an Omarchy bar widget or standalone Linux CLI / Waybar helper.**

### Key Use Cases
- **At-a-Glance Ink & Error Alerts** — Monitor cartridge percentages (including tri-color bars) and get desktop notifications once when ink runs low or paper jams.
- **One-Click Scan & Photocopy** — Auto-detects document feeder vs. flatbed glass, trims scanned pages to paper edges into `Pictures/Scanned`, or scans and prints directly as a photocopy.
- **Standalone Linux / Waybar CLI** — Query printer ink & queue (`bin/printer-cli --waybar` / `--json`), print files (`bin/printer-cli print file.pdf`), cancel jobs, or scan on **any Linux desktop** with CUPS.

```bash
./bin/printer-cli                   # ink levels & active print queue
./bin/printer-cli --waybar          # Waybar JSON {text, tooltip, class}
./bin/printer-cli print doc.pdf     # print a PDF/image/text file
./bin/printer-cli scan              # scan directly to Pictures/Scanned
```

---

Your printer in the Omarchy bar: ink, one-click scanning, printing, photocopies and the print queue.

- **Bar:** a printer glyph. It lights up while something prints or scans, shows how many jobs are waiting (`2`), turns into a warning sign when ink is low and goes urgent when the printer needs you (paper jam, out of paper, a cover open). It is dim while the printer is off. The tooltip says it in words: `Ready`, `Canon TR4700 · Letter paper loaded`, `Color 100% · Black 90%`. Middle click scans.
- **Ink:** one bar per cartridge with its percentage. A tri-colour cartridge is drawn in its three colours.
- **Scan:** three buttons. **Scan** takes the feeder when it holds paper and the glass otherwise; **Glass** and **Feeder** force one. Every page is trimmed to the edges of the paper and saved as a JPEG in `Pictures/Scanned`. The newest scan is shown with a thumbnail and buttons to print it, open it or open the folder.
- **Print:** **Print a file…** opens the desktop file chooser (PDF, JPEG, PNG, GIF, text) and sends what you pick to the printer. **Copy** scans what is on the scanner and prints it at its real size, like a photocopier; the scan is kept in `Pictures/Scanned` too. **Colour / B&W** applies to both.
- **Queue:** everything waiting to print, with its state (`Waiting`, `Held`, `Printing · page 3`) and a cancel button on each job.
- **Alerts** (on by default): a notification when ink drops to the low mark, when it runs out, and when the printer stops for paper, a jam or an open cover. Each thing is announced once, and again only after it went away and came back. Nothing is announced for what was already wrong when the shell started.

## Keys in the panel

| Key | Does |
| --- | --- |
| S | Scan (feeder if it has paper, otherwise the glass) |
| G | Scan the glass |
| F | Scan the feeder |
| P | Print a file… |
| C | Copy (scan, then print) |
| Enter | Open the last scan |
| O | Open the scan folder |
| R | Look at the printer again now |
| Esc | Close the panel |

## From a script

```
omarchy-shell printer open
omarchy-shell printer close
omarchy-shell printer toggle
omarchy-shell printer refresh
omarchy-shell printer status
omarchy-shell printer scan glass
omarchy-shell printer copy
omarchy-shell printer printFile /absolute/path/to/file.pdf
```

`status` prints one line of JSON: whether the printer is on, the headline the icon is showing, the problems, each ink with its level, the paper loaded, the feeder, the jobs and the path of the last scan. `scan` takes `auto`, `glass` or `feeder` and answers `scanning`, `already scanning` or why it cannot. `printFile` takes an absolute path to a PDF, picture or text file.

The scan script also works on its own, with a name for the file if you want one:

```
bin/scan-to-photos glass alien-card
```

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `alerts` | `true` | The notifications above. Also the switch in the panel. |
| `gray` | `false` | Print in black and white. Also the Colour / B&W buttons in the panel. |
| `lowInk` | `15` | The percentage at which a cartridge counts as low (1 to 50). |
| `queue` | `""` | The CUPS queue to show. Empty follows the default printer. |

`lowInk` and `queue` are set in `shell.json`.

## How it works

One service per shell looks at the printer for every monitor's widget: every 4 seconds while a panel is open or something is printing, every 45 seconds otherwise, once a minute while the printer is off. Each look runs `bridge/printer.py status`, which is standard-library Python and asks three places:

1. **CUPS on this computer**, over its local socket, for the queue, whether it is paused, and the jobs that are waiting.
2. **The printer itself**, over IPP, for its state, its ink levels and the paper it has loaded. A queue that was added by name (`dnssd://…`) is looked up once with `ippfind`; the address is remembered for as long as it keeps answering.
3. **The printer's scanner**, over eSCL, for whether the feeder holds paper or is jammed.

Scanning is `bin/scan-to-photos` (`scanimage` at 300 dpi, then ImageMagick finds the paper against the lid and crops to it). Printing is `lp`; cancelling is `cancel`.

## What it needs

- A printer that already prints through CUPS (`lpstat -d` names it). The widget does not add printers.
- For ink and paper: a printer that answers IPP on the network. Most driverless (IPP Everywhere / AirPrint) printers do. A USB-only printer still gets the queue, printing and cancelling.
- For scanning: `sane-airscan` (`scanimage`), `imagemagick`, `curl`, and a scanner that speaks eSCL (AirScan).

## Limits, said plainly

- **The scan script is set up for one scanner**, a Canon TR4700: its device name, its network name and the colour of the inside of its lid are at the top of `bin/scan-to-photos`. `SCAN_DEVICE`, `SCAN_HOST` and `SCAN_DPI` in the environment override the first two and the resolution; the lid colour is a line to edit. With another scanner the widget still shows ink, prints and manages the queue.
- **Cropping needs flat paper.** Something thick that props the lid open, or something see-through, is saved whole or cropped loosely.
- **Ink levels are the printer's own estimate.** Many inkjets report in coarse steps (100, 90, 80…).
- **Copy prints at the scan's real size**, so it matches the original; a scan of something larger than the paper is cut off at the edges, as on a photocopier.
- **Print a file… prints with the queue's own defaults** (paper size, quality, one copy). For page ranges or duplex, use the application's print dialog.

## Privacy and safety

- Everything stays on the local network. The bridge talks to CUPS on this computer and to the printer the queue points at; it has no other address in it and uses no account or key.
- The printer is read over **plain, unencrypted IPP and eSCL**, the same way the print queue itself reaches it. That is a deliberate choice: this is read-only status (ink, paper, state) on your own network, and some printers' TLS does not work at all. A print job travels however CUPS sends it; the widget does not change that.
- The bridge writes nothing to disk and starts only four programs, by absolute path and without a shell: `lpstat`, `ippfind`, `cancel` and `lp`. The file to print is checked first (an absolute path, a regular readable file, one of six kinds, at most 256 MiB) and handed to `lp` after `--`.
- Whatever the printer or a job says about itself (names, messages, reasons) is treated as untrusted: bounded, stripped of markup, control and invisible characters, and only ever drawn as plain text.
- Scans are only ever written into `Pictures/Scanned`, never over a file that is already there.

## Tests

```
node tests/test_printer.js
python3 -I tests/test_bridge.py
python3 -I tests/test_hardening.py
```

No printer is needed and nothing is printed: a throwaway local server plays the printer, a unix socket plays CUPS, and the four programs are replaced by fakes.

## License

MIT
