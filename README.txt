VADER-SCAN
==========

Your own offline scan tool and CAN analyser: PEAK PCAN-USB + Python + a browser page.

ONE-TIME SETUP (needs internet once, for the library)
  cd C:\Users\LGV\Desktop\Vader-Scan
  python -m pip install python-can

  The PEAK driver (PCANBasic.dll) is already on this laptop from the TMM88D work.

START
  cd C:\Users\LGV\Desktop\Vader-Scan
  python vader_scan.py              (real PCAN)
  python vader_scan.py --demo       (pretend van, no PCAN needed)
  Or double-click  Start Vader-scan.bat  /  Start Vader-scan DEMO.bat

K-LINE, L-LINE AND J1850 (older cars, about 1996-2007)
  One-time:  python -m pip install pyserial
  STN1110 board (SparkFun OBD-II UART), via a 3.3 V USB-serial adapter:
    python vader_scan.py --interface elm --port COM6
  KKL USB K-line cable:
    python vader_scan.py --interface kline --port COM6
  Options:  --init auto|fast|slow   (K-line wake-up: KWP2000 fast init, 5-baud init)
            --lline rts|dtr|gpio:17 (drive the L-line during 5-baud init, where wired)
            --protocol iso9141|kwp-slow|kwp-fast|j1850pwm|j1850vpw   (STN board)
  Try without a car:  --demo-kline  (KWP2000)   --demo-kline-9141  (ISO 9141-2, 5-baud)   --demo-elm
  What works on K-line / J1850: Connect, VIN, codes, freeze frame, clear codes, live data,
  module reader (KWP2000: identify 1A, codes 18, local IDs 21, find modules).
  Not yet: Mode 06 (older format), CAN page (no bus traffic on K-line).
  Messages are logged to logs\kline_*.txt (with your marks).

RASPBERRY PI 4 ("Vader box")
  See pi\PI-SETUP.txt: install, PCAN as can0, K-line options, phone over the Pi's
  own Wi-Fi, start on power-up, power from the OBD plug.

  The page opens at http://127.0.0.1:8090
  Top bar: OBD | CAN | Gauges | Vehicles.   Stop the program: Ctrl+C in the terminal.
  Second PCAN plugged in?   python vader_scan.py --channel PCAN_USBBUS2

CABLE
  OBD-II to DB9 (CiA): OBD 6 -> DB9 7 CAN-H, OBD 14 -> DB9 2 CAN-L, OBD 4/5 -> DB9 3 ground,
  OBD 16 not on the DB9 (PCAN-USB pins 1 and 9 are "not connected / optional +5 V").

OBD PAGE  (Vader-scan talks to the van)
  Connect (finds 11-bit or 29-bit CAN by itself), VIN, calibration IDs,
  stored / pending / permanent codes with descriptions, freeze frame,
  clear codes (with a confirm), live data of every supported PID with CSV logging (logs\).
  Mode 06     The ECU's own monitor tests with limits (misfire per cylinder, EGR, boost,
              particulate filter, NOx ...). Out-of-limit tests turn red and light the flag.
  Module reader (READ-ONLY - refuses anything but 22, 19, 3E, 10 01 and OBD read modes)
              Identify     standard ID DIDs (part number, software, serial, VIN, system name)
              Read codes   the module's own codes (UDS 19 02) with status bits explained
              Read DIDs    any DIDs, e.g. ones found in the Launch capture
              Watch        keeps reading DIDs every N ms - graph them on the CAN page
              Scan DIDs    tries a DID range on one module, lists what it answers
              Find modules asks every ID in a range for its VIN (22 F190); lists who answers
              Raw read     one read request in hex
  Everything the OBD page sends and receives is recorded in recordings\obd_*.csv, and the
  CAN page shows it live (sniffer, graph, diagnostics, marks).

VISITS AND VEHICLE HISTORY
  Connect reads the VIN and opens a visit for that vehicle (Visit card on the OBD page).
  Give the vehicle a name once ("Mike's F-150 2019"); type notes as you work.
  Filed into the visit automatically: codes, freeze frame, codes cleared (with the time),
  Mode 06, module identification and module codes, and every recording made during it.
  A visit stays open (same VIN, up to 12 hours) until another vehicle connects or End visit.
  Report       one printable page for the visit (Print / save as PDF) to hand the owner.
  Vehicles page (top bar): every vehicle, its visits, engine codes across visits,
               Mode 06 values across visits, module codes across visits, modules seen.
               The flag lights when the last visit left codes or out-of-limit tests.
               Click a recording to open it on the CAN page.
  Stored in vehicles\<VIN>\vehicle.json and vehicles\<VIN>\visits\<date>.json.

CAN PAGE  (Vader-scan only listens)
  Record      PCAN in LISTEN-ONLY mode: never sends, never acknowledges a frame.
              Bit rate: Auto (tries 500k, 250k, 125k, 1M for 1 s each) or pick one.
              Every frame goes to recordings\can_YYYYMMDD_HHMMSS.csv (opens in Excel).
  Mark        Type what just happened and press Enter ("brake pressed", "R selected").
              Marks are saved in the recording and drawn on the graphs.
  Sniffer     Every CAN ID: rate, count, its bytes. Bytes that changed in the last second
              light up. Click a byte to graph it.
  Graph       Up to 8 signals, each in its own lane on one time axis, with marks.
              A signal is bytes of a CAN frame, or bytes of a diagnostic answer (DID).
              Byte, length, big/little order, signed, single bit, scale, offset.
              Hover = all values at that moment. Export CSV.
  Diagnostics Rebuilds ISO-TP messages and decodes UDS/OBD services:
              modules (request ID -> answer ID), every DID read with its value
              (DIDs whose value changes are listed first - that is live data),
              read codes, negative answers with their reason.
  DBC         Put .dbc files in the dbc\ folder and Load one: the sniffer shows decoded
              signals under each ID, and the Graph can plot them by name.
              In the Graph, "->DBC" saves a byte signal you worked out into dbc\my_signals.dbc
              (or the file named next to it), so it's named from then on.
  Sensor      Import a CSV with a time column + numbers (phone accelerometer, Pi sensor).
              If the times are clock times (epoch) they line up by themselves; otherwise
              pick the mark you pressed when the phone started, or type the offset.
              x/y/z columns also give "magnitude - average" and "vibration RMS 0.25 s".
              The lined-up copy is saved next to the recording and comes back with Load.
  Replay      Load any recording from recordings\ - ours (.csv), PCAN-View (.trc),
              Vector (.asc, .blf). Play / pause / speed / drag the timeline;
              the sniffer and graphs follow. Click the graph to jump there.

  The OBD page and the CAN page share the one PCAN: starting a recording closes the
  OBD connection, and pressing Connect on the OBD page stops a recording.

GAUGES PAGE  (cards with the numbers you pick)
  Side list, top:    Used last - what you put on screen before on this VIN, newest first.
  Side list, bottom: Available on this vehicle - every PID the vehicle said it supports,
                     per module, plus every signal of the DBC picked at the top (Bus).
  Click an item to put its card on screen, click again or x to take it off.
  Cards start empty each time; the list and "Used last" are saved per VIN in
  vehicles\<VIN>\gauges.json, so the list is there before you even connect.
  OBD cards:  only the PIDs on screen are asked - the line above the cards shows
              how long one round takes. More OBD cards = slower updates.
  Bus cards:  taken from the traffic the PCAN already receives - cost nothing.
              Also work while the CAN page is recording (OBD cards then pause).
  Bar range:  click the min or max number under a card to change it (saved per VIN).
  "no update for N s" = the value stopped coming in.

PHONE PAGE  (http://10.42.10.1:8090/phone on the Vader box hotspot)
  One column for the phone at the car:
  - Vehicle, VIN, Connect - and the voltage in the top corner, always on
    (PID 42 control module voltage; amber below 12 V; "no V" if the van doesn't report it)
  - Codes: stored / pending / permanent with descriptions, MIL. Read, and Clear
    (Clear asks for a second tap within 4 s)
  - Gauges: same cards and same saved list per VIN as the Gauges page. "+ Add gauge"
    opens Used last on top, Available below. x takes a card off.
  - Recording: while connected Vader-scan records everything by itself (obd_*.csv);
    Mark adds a mark with your text. Listen-only recording stays on the CAN page.
  Phone and laptop Gauges page share one card list on the Pi - use one at a time.

CAPTURING THE LAUNCH (to learn the Mercedes module addresses and DIDs)
  1. OBD Y-splitter: Launch on one side, PCAN cable on the other.
  2. CAN page -> Record. Ignition on.
  3. On the Launch: open one module, read its codes, show its live data. Mark each step.
  4. Stop. Diagnostics tab shows the module IDs and every DID the Launch read.

FILES
  vader_scan.py        starts everything: owns the PCAN, serves the pages
  obd.py               OBD-II over CAN (ISO 15765-4 / ISO-TP framing)
  can_tools.py         recording, sniffer, graphs, ISO-TP/UDS decoding, replay, sensor import
  uds_tools.py         module reader (read-only UDS), DID scan, module search, watch
  mode06.py            Mode 06 monitor names and unit/scaling table
  dbc.py               DBC read / decode / write (value names, e.g. gear P/R/D)
  gauges.py            Gauges page: what's available per vehicle, card values
  kline.py             K-line / L-line (raw cable or Pi chip) and STN/ELM board (also J1850)
  sim_kline.py         pretend K-line car and STN board for the --demo-kline / --demo-elm modes
  pi\                  Raspberry Pi setup notes and start-on-power-up service files
  vehicles.py          vehicle history: visits, timelines, printable report
  web\vehicles.html    Vehicles page
  dbc\demo.dbc         signal definitions for the --demo traffic
  dbc\sprinter.dbc     your 2024 Sprinter: brake switch, brake pressure, gear, reverse
  pids.py              live-data formulas (SAE J1979 PIDs)
  dtc_codes.py         code descriptions; add your own in dtc_codes_extra.csv
  demo_bus.py          pretend engine ECU for --demo (OBD page)
  web\index.html       OBD page
  web\can.html         CAN page
  web\gauges.html      Gauges page
  web\phone.html       Phone page
  logs\                OBD live-data CSV files
  recordings\          CAN recordings (drop PCAN-View .trc files here to replay them)
  dbc\                 DBC files
  vehicles\            one folder per VIN with its visits (back this folder up)

NOT IN VADER-SCAN ON PURPOSE
  Sending your own frames, writing DIDs, routines, resets, security access: a wrong frame
  on a running vehicle can do real things. The tool reads and listens only.
