# SPDX-License-Identifier: MIT
"""
Vent Intent - shared hardware data for the generated diagrams.

Everything both drawings need lives here: the parts list, the net list, the
perfboard geometry, the hand-routed solder-side traces and a self-check that
proves the traces realise the net list. perfboard.py and wiring.py import it.

There are two build variants, generated from the same data:

  "minimal"  ESP32 DevKit, buck module, 12 V terminal and fan header, nothing
             else. Enough for ordinary 4-pin PC fans.
  "switch"   the same board plus a high-side switch (Q1, Q2, R1-R4) in the
             fan's +12 V line, for fans that keep turning at 0 % PWM.

Both share the board, the positions of U1, U2, J1, J2 and every trace of the
minimal board. The minimal board feeds the fan through the wire link W1; to
upgrade it, remove W1 and add the switch parts and their traces.
check_upgrade() verifies that relation on every run.

Perfboard coordinates: units are mm, origin is the top-left corner of the
board seen from the component side, x to the right, y down. Holes are
addressed as (row, col): row 0 is the top edge (printed "1"), col 0 is the
left edge (printed "A").
"""
from xml.sax.saxutils import escape

VARIANTS = ("minimal", "switch")
VARIANT_TITLE = {
    "minimal": "minimal build: no extra parts",
    "switch": "with fan power switch for fans that do not stop at 0 % PWM",
}

# --------------------------------------------------------------------------
# Board
# --------------------------------------------------------------------------
# Plain single-hole perfboard sold as "5 x 7 cm": 18 x 24 holes, 2.54 mm.
# (4 x 6 cm / 14 x 20 holes is too narrow for the 15-pin DevKit plus the
# antenna overhang and the buck module.)
PITCH = 2.54
COLS, ROWS = 18, 24
BOARD_W, BOARD_H = 50.0, 70.0
GRID_X0 = (BOARD_W - (COLS - 1) * PITCH) / 2      # left edge to column A
GRID_Y0 = (BOARD_H - (ROWS - 1) * PITCH) / 2      # top edge to row 1
COL_NAMES = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[:COLS]


def hx(col):
    return GRID_X0 + col * PITCH


def hy(row):
    return GRID_Y0 + row * PITCH


def hole_name(rc):
    return f"{COL_NAMES[rc[1]]}{rc[0] + 1}"


# --------------------------------------------------------------------------
# ESP32 DevKit (DOIT ESP32 DevKit V1, 30 pins). CHECK YOUR BOARD:
# most 30-pin boards have their two pin rows 25.4 mm (10 holes) apart, some
# clones 22.86 mm (9 holes). Set ESP_ROW_SPACING accordingly; the layout
# below is written relative to the two rows and re-checked on every run.
# --------------------------------------------------------------------------
ESP_PINS_PER_ROW = 15
ESP_ROW_SPACING = 10            # holes between the two pin rows (10 = 25.4 mm)
ESP_ROW_BOT = 10                # row of the EN ... VIN header (faces the power part)
ESP_ROW_TOP = ESP_ROW_BOT - ESP_ROW_SPACING
ESP_COL0 = 1                    # column of EN / D23, the antenna end
# Outline (approximate, clones vary by a millimetre or two)
ESP_ANT_TO_PIN1 = 9.0           # antenna edge of the board to the first pin
ESP_LAST_PIN_TO_USB = 7.0       # last pin (VIN / 3V3) to the USB edge
ESP_W = ESP_ROW_SPACING * PITCH + 2.9
ESP_ANTENNA_LEN = 6.5           # PCB antenna strip of the ESP-WROOM-32 module

# Standard DOIT DevKit V1 pin order, seen from the top with the antenna
# pointing up: left header EN ... VIN, right header D23 ... 3V3, both from the
# antenna end towards the USB end. On the perfboard the board is turned 90
# degrees counter-clockwise (antenna to the left), so the left header becomes
# the bottom row and the right header the top row.
ESP_PIN_ORDERS = {
    15: (["EN", "VP", "VN", "D34", "D35", "D32", "D33", "D25", "D26", "D27",
          "D14", "D12", "D13", "GND", "VIN"],
         ["D23", "D22", "TX0", "RX0", "D21", "D19", "D18", "D5", "TX2", "RX2",
          "D4", "D2", "D15", "GND", "3V3"]),
}
if ESP_PINS_PER_ROW not in ESP_PIN_ORDERS:
    raise SystemExit(f"layout.py: no pin order for a 2 x {ESP_PINS_PER_ROW} pin board; "
                     "add it to ESP_PIN_ORDERS and re-route the traces")
ESP_PINS_BOT, ESP_PINS_TOP = ESP_PIN_ORDERS[ESP_PINS_PER_ROW]

# GPIO defaults of the firmware (all three can be changed in the web UI)
GPIO_PWM, GPIO_TACH, GPIO_POWER = 25, 27, 32


def esp_key(name, row):
    """Unique pin key of the ESP32 board: 'GND' exists on both headers."""
    return f"{name}/{row}" if name == "GND" else name


def esp_pins():
    pins = {}
    for row, names, r in (("bot", ESP_PINS_BOT, ESP_ROW_BOT), ("top", ESP_PINS_TOP, ESP_ROW_TOP)):
        for i, n in enumerate(names):
            pins[esp_key(n, row)] = (r, ESP_COL0 + i)
    return pins


def esp_outline():
    """(x0, y0, x1, y1) of the DevKit board in mm."""
    x0 = hx(ESP_COL0) - ESP_ANT_TO_PIN1
    x1 = hx(ESP_COL0 + ESP_PINS_PER_ROW - 1) + ESP_LAST_PIN_TO_USB
    yc = (hy(ESP_ROW_TOP) + hy(ESP_ROW_BOT)) / 2
    return x0, yc - ESP_W / 2, x1, yc + ESP_W / 2


# --------------------------------------------------------------------------
# Parts. pins: name -> (row, col). "variants" lists the builds that use it.
# Everything below the ESP32 is routed relative to its bottom row RB, which
# does not move when ESP_ROW_SPACING changes; nothing sits under the ESP32.
# --------------------------------------------------------------------------
RB = ESP_ROW_BOT
BOTH, SWITCH = VARIANTS, ("switch",)

ALL_PARTS = [
    dict(ref="U1", kind="esp", value="ESP32 DevKit V1 (30 pin)", pins=esp_pins(),
         desc="on 2 × 1×15 female headers", variants=BOTH),
    dict(ref="U2", kind="buck", value="Mini360 / MP1584, set to 5.0 V",
         pins={"OUT-": (12, 14), "OUT+": (12, 17), "IN-": (18, 14), "IN+": (18, 17)},
         desc="buck converter module 12 V -> 5 V", variants=BOTH),
    dict(ref="J1", kind="term2", value="12 V DC in",
         pins={"-": (22, 15), "+": (22, 17)},
         desc="2-pin screw terminal, 5.08 mm", variants=BOTH),
    dict(ref="J2", kind="fan4", value="4-pin PWM fan",
         pins={"4": (RB + 3, 9), "3": (RB + 3, 10), "2": (RB + 3, 11), "1": (RB + 3, 12)},
         desc="4-pin PC fan header, 2.54 mm", variants=BOTH),
    # high-side fan power switch
    dict(ref="Q1", kind="to220", value="IRF9540N / FQP27P06",
         pins={"S": (22, 1), "D": (22, 2), "G": (22, 3)}, tab="down",
         desc="P-MOSFET, high-side fan switch", variants=SWITCH),
    dict(ref="Q2", kind="to92", value="BC547",
         pins={"C": (20, 4), "B": (20, 5), "E": (20, 6)},
         desc="NPN gate driver", variants=SWITCH),
    dict(ref="R1", kind="res", value="1 kΩ", pins={"1": (RB + 4, 5), "2": (18, 5)},
         desc="base resistor GPIO32 -> Q2", variants=SWITCH),
    dict(ref="R2", kind="res", value="100 kΩ", pins={"1": (RB + 4, 7), "2": (18, 7)},
         desc="GPIO32 pull-down: fan off while booting", variants=SWITCH),
    dict(ref="R3", kind="res", value="1 kΩ", pins={"1": (17, 3), "2": (21, 3)},
         desc="Q2 collector -> Q1 gate", variants=SWITCH),
    dict(ref="R4", kind="res", value="10 kΩ", pins={"1": (22, 5), "2": (22, 9)},
         desc="gate to source: Q1 off by default", variants=SWITCH),
]

# --------------------------------------------------------------------------
# Nets: name -> (colour, description per variant, [(ref, pin, variants)])
# --------------------------------------------------------------------------
NET_DEFS = {
    "+12V":  ("#d62828", {"minimal": "+12 V from the supply (also fan pin 2)",
                          "switch": "+12 V from the supply"},
              [("J1", "+", BOTH), ("U2", "IN+", BOTH), ("J2", "2", ("minimal",)),
               ("Q1", "S", SWITCH), ("R4", "2", SWITCH)]),
    "FAN12": ("#f08c00", {"switch": "+12 V to the fan (switched by Q1)"},
              [("Q1", "D", SWITCH), ("J2", "2", SWITCH)]),
    "GND":   ("#1c1c1c", {"minimal": "Ground", "switch": "Ground"},
              [("J1", "-", BOTH), ("U2", "IN-", BOTH), ("U2", "OUT-", BOTH),
               ("U1", "GND/bot", BOTH), ("J2", "1", BOTH),
               ("Q2", "E", SWITCH), ("R2", "2", SWITCH)]),
    "+5V":   ("#c2187a", {"minimal": "+5 V from the buck converter to VIN",
                          "switch": "+5 V from the buck converter to VIN"},
              [("U2", "OUT+", BOTH), ("U1", "VIN", BOTH)]),
    "PWM":   ("#1f6feb", {v: f"PWM  GPIO{GPIO_PWM} -> fan pin 4 (direct)" for v in VARIANTS},
              [("U1", f"D{GPIO_PWM}", BOTH), ("J2", "4", BOTH)]),
    "TACH":  ("#1e9e4a", {v: f"Tacho  fan pin 3 -> GPIO{GPIO_TACH} (internal pull-up)"
                          for v in VARIANTS},
              [("U1", f"D{GPIO_TACH}", BOTH), ("J2", "3", BOTH)]),
    "POWER": ("#8e44ad", {"switch": f"Fan power  GPIO{GPIO_POWER} -> R1 / R2"},
              [("U1", f"D{GPIO_POWER}", SWITCH), ("R1", "1", SWITCH), ("R2", "1", SWITCH)]),
    "BASE":  ("#c39bd3", {"switch": "Q2 base (after R1)"},
              [("R1", "2", SWITCH), ("Q2", "B", SWITCH)]),
    "COLL":  ("#00838f", {"switch": "Q2 collector -> R3"},
              [("Q2", "C", SWITCH), ("R3", "1", SWITCH)]),
    "GATE":  ("#8d5a2b", {"switch": "Q1 gate (R3, R4)"},
              [("Q1", "G", SWITCH), ("R3", "2", SWITCH), ("R4", "1", SWITCH)]),
}
# In the minimal build there is no Q1: what is FAN12 in the switch build is
# plain +12V there.
NET_ALIAS = {"minimal": {"FAN12": "+12V"}, "switch": {}}

# --------------------------------------------------------------------------
# Solder side: bare tinned wire / solder traces, straight runs from hole to
# hole (row, col). A trace connects every hole it passes over. Traces of the
# minimal board (BOTH) stay untouched in the switch build; the switch build
# only adds traces (SWITCH).
# --------------------------------------------------------------------------
TRACES_ALL = [
    # ---- both builds -----------------------------------------------------
    ("+5V",   [(RB, 15), (RB + 1, 15), (RB + 1, 17), (12, 17)], BOTH),      # VIN <- OUT+
    ("GND",   [(RB, 14), (22, 14), (22, 15)], BOTH),     # spine: ESP GND, OUT-, IN-, J1 -
    ("GND",   [(RB + 3, 12), (RB + 3, 14)], BOTH),       # fan pin 1 -> spine
    ("+12V",  [(18, 17), (22, 17)], BOTH),               # U2 IN+ -> J1 +
    ("+12V",  [(22, 17), (23, 17), (23, 2)], BOTH),      # 12 V along the bottom edge
    ("FAN12", [(RB + 3, 11), (15, 11), (15, 2), (21, 2)], BOTH),   # fan pin 2 -> W1 / Q1 D
    ("PWM",   [(RB, 8), (RB + 2, 8), (RB + 2, 9), (RB + 3, 9)], BOTH),
    ("TACH",  [(RB, 10), (RB + 3, 10)], BOTH),
    # ---- added for the fan power switch -----------------------------------
    ("+12V",  [(23, 2), (23, 1), (22, 1)], SWITCH),      # rail -> Q1 S
    ("FAN12", [(21, 2), (22, 2)], SWITCH),               # Q1 D
    ("+12V",  [(22, 9), (23, 9)], SWITCH),               # R4 -> rail
    ("GATE",  [(21, 3), (22, 3), (22, 5)], SWITCH),      # R3 - Q1 G - R4
    ("POWER", [(RB, 6), (RB + 4, 6), (RB + 4, 5)], SWITCH),   # GPIO32 -> R1
    ("POWER", [(RB + 4, 6), (RB + 4, 7)], SWITCH),       # -> R2
    ("BASE",  [(18, 5), (20, 5)], SWITCH),
    ("GND",   [(18, 14), (18, 7)], SWITCH),              # spine -> R2
    ("GND",   [(20, 6), (20, 7), (18, 7)], SWITCH),      # Q2 E
    ("COLL",  [(20, 4), (20, 3), (17, 3)], SWITCH),      # Q2 C -> R3
]

# Wire links on the component side: (ref, net, (row, col), (row, col), variants).
# W1 stands in for Q1 in the minimal build; removing it is the only thing the
# upgrade to the switch build takes away.
LINKS_ALL = [
    ("W1", "FAN12", (21, 2), (23, 2), ("minimal",)),
]
W1_DESC = "wire link, +12 V to fan pin 2 (stands in for Q1)"


class Layout:
    """Parts, nets, traces and links of one variant."""

    def __init__(self, variant):
        if variant not in VARIANTS:
            raise ValueError(variant)
        self.variant = variant
        alias = NET_ALIAS[variant]
        self.parts = [dict(p) for p in ALL_PARTS if variant in p["variants"]]
        self.part = {p["ref"]: p for p in self.parts}
        self.nets = {}
        for net, (col, desc, members) in NET_DEFS.items():
            m = [(ref, pin) for ref, pin, vs in members if variant in vs]
            if not m:
                continue
            name = alias.get(net, net)
            if name in self.nets:
                self.nets[name][2].extend(m)
            else:
                self.nets[name] = (col, desc[variant], m)
        self.traces = [(alias.get(n, n), pts) for n, pts, vs in TRACES_ALL if variant in vs]
        self.links = [(ref, alias.get(n, n), a, b) for ref, n, a, b, vs in LINKS_ALL
                      if variant in vs]
        self.pin_net = {(ref, pin): net for net, (_, _, m) in self.nets.items()
                        for ref, pin in m}

    def color(self, net):
        return self.nets[net][0]


def layout(variant):
    return Layout(variant)


# --------------------------------------------------------------------------
# Body outlines on the component side (mm), used for drawing and the
# overlap check. Returns (shape, params): ("rect", x0, y0, x1, y1) or
# ("circle", cx, cy, r).
# --------------------------------------------------------------------------
def pos(rc):
    return hx(rc[1]), hy(rc[0])


def body(part):
    k = part["kind"]
    pts = [pos(rc) for rc in part["pins"].values()]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    vertical = max(ys) - min(ys) > max(xs) - min(xs)

    def rect(w, h, dx=0.0, dy=0.0):
        if vertical:
            w, h = h, w
        return ("rect", cx + dx - w / 2, cy + dy - h / 2, cx + dx + w / 2, cy + dy + h / 2)

    if k == "res":
        return rect(6.3, 2.5)
    if k == "fan4":
        return rect(10.0, 5.8)
    if k == "term2":
        return ("rect", cx - 5.0, cy - 3.6, cx + 5.0, cy + 4.0)    # wire entry at the bottom
    if k == "to92":
        return ("rect", cx - 2.4, cy - 2.4, cx + 2.4, cy + 1.4)    # flat side at the bottom
    if k == "to220":
        if part.get("tab") == "down":
            return ("rect", cx - 5.1, cy - 1.9, cx + 5.1, cy + 2.7)
        return ("rect", cx - 5.1, cy - 2.7, cx + 5.1, cy + 1.9)    # tab at the top
    if k == "buck":
        return ("rect", cx - 5.6, cy - 8.65, cx + 5.6, cy + 8.65)  # Mini360 17.3 x 11.2
    if k == "esp":
        return None
    raise ValueError(k)


def header_bodies():
    """The two 1 x 15 female headers under the ESP32."""
    out = []
    for r in (ESP_ROW_TOP, ESP_ROW_BOT):
        x0 = hx(ESP_COL0) - PITCH / 2
        x1 = hx(ESP_COL0 + ESP_PINS_PER_ROW - 1) + PITCH / 2
        out.append(("rect", x0, hy(r) - PITCH / 2, x1, hy(r) + PITCH / 2))
    return out


def _bbox(shape):
    if shape[0] == "circle":
        _, cx, cy, r = shape
        return cx - r, cy - r, cx + r, cy + r
    return shape[1:]


def _overlap(a, b, tol=0.05):
    if a[0] == "circle" and b[0] == "circle":
        return ((a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5 < a[3] + b[3] - tol
    if a[0] == "circle" or b[0] == "circle":
        c, r = (a, b) if a[0] == "circle" else (b, a)
        x0, y0, x1, y1 = r[1:]
        nx, ny = min(max(c[1], x0), x1), min(max(c[2], y0), y1)
        return ((nx - c[1]) ** 2 + (ny - c[2]) ** 2) ** 0.5 < c[3] - tol
    ax0, ay0, ax1, ay1 = a[1:]
    bx0, by0, bx1, by1 = b[1:]
    return ax0 < bx1 - tol and bx0 < ax1 - tol and ay0 < by1 - tol and by0 < ay1 - tol


def _inside(shape, x, y):
    if shape[0] == "circle":
        return (x - shape[1]) ** 2 + (y - shape[2]) ** 2 < shape[3] ** 2
    x0, y0, x1, y1 = shape[1:]
    return x0 < x < x1 and y0 < y < y1


# --------------------------------------------------------------------------
# Self-check
# --------------------------------------------------------------------------
class LayoutError(Exception):
    pass


def _holes_of(points):
    out = []
    for (r1, c1), (r2, c2) in zip(points, points[1:]):
        if r1 != r2 and c1 != c2:
            raise LayoutError(f"diagonal trace segment {hole_name((r1, c1))}-{hole_name((r2, c2))}")
        dr = (r2 > r1) - (r2 < r1)
        dc = (c2 > c1) - (c2 < c1)
        r, c = r1, c1
        out.append((r, c))
        while (r, c) != (r2, c2):
            r, c = r + dr, c + dc
            out.append((r, c))
    return out


def check(lay):
    """Raise LayoutError unless the perfboard layout of `lay` realises its nets.

    1. every component pin sits on its own hole inside the board,
    2. every pin of the parts belongs to exactly one net (unused ESP32 pins
       count as their own single-pin net) and every net pin exists,
    3. union-find over the holes joined by traces and wire links: each
       connected group holds the pins of exactly one net and each net is one
       connected group (no shorts, no opens),
    4. no two component bodies overlap, no pin sits under a foreign body,
       no body hangs over the board edge or sits under the ESP32.
    Returns a short summary string.
    """
    def inside(rc):
        return 0 <= rc[0] < ROWS and 0 <= rc[1] < COLS

    err = f"[{lay.variant}] "

    # 1. pins on distinct holes
    owner = {}
    for p in lay.parts:
        for name, rc in p["pins"].items():
            if not inside(rc):
                raise LayoutError(err + f"{p['ref']}.{name} at {rc} is off the board")
            if rc in owner:
                raise LayoutError(err + f"{p['ref']}.{name} and {owner[rc]} share hole "
                                  f"{hole_name(rc)}")
            owner[rc] = f"{p['ref']}.{name}"

    # 2. pin -> net
    pin_net = {}
    for net, (_, _, members) in lay.nets.items():
        for ref, pin in members:
            if ref not in lay.part or pin not in lay.part[ref]["pins"]:
                raise LayoutError(err + f"net {net}: unknown pin {ref}.{pin}")
            key = f"{ref}.{pin}"
            if key in pin_net:
                raise LayoutError(err + f"{key} is in nets {pin_net[key]} and {net}")
            pin_net[key] = net
        if len(members) < 2:
            raise LayoutError(err + f"net {net} has fewer than two pins")
    for p in lay.parts:
        for name in p["pins"]:
            key = f"{p['ref']}.{name}"
            if key not in pin_net:
                if p["kind"] != "esp":
                    raise LayoutError(err + f"{key} is not connected to any net")
                pin_net[key] = "n/c " + key       # unused ESP32 pin
    hole_net = {rc: pin_net[key] for rc, key in owner.items()}

    # 3. union-find
    parent = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        parent[find(a)] = find(b)

    trace_holes = []
    for net, pts in lay.traces:
        if net not in lay.nets:
            raise LayoutError(err + f"trace of unknown net {net}")
        hs = _holes_of(pts)
        for h in hs:
            if not inside(h):
                raise LayoutError(err + f"{net} trace leaves the board at {h}")
        for a, b in zip(hs, hs[1:]):
            union(a, b)
        trace_holes.append((net, hs))
    for ref, net, a, b in lay.links:
        if a[0] != b[0] and a[1] != b[1]:
            raise LayoutError(err + f"{ref} is not straight")
        for h in (a, b):
            if h in owner:
                raise LayoutError(err + f"{ref} end {hole_name(h)} sits on a component pin")
        union(a, b)
        trace_holes.append((net, [a, b]))

    groups = {}
    for rc, net in hole_net.items():
        groups.setdefault(find(rc), set()).add(net)
    for root, nets in groups.items():
        if len(nets) > 1:
            raise LayoutError(err + "short circuit between " + ", ".join(sorted(nets)))
    for net, hs in trace_holes:
        nets = groups.get(find(hs[0]), set())
        if nets != {net}:
            raise LayoutError(err + f"{net} trace at {hole_name(hs[0])} reaches "
                              f"{sorted(nets) or 'no pin'}")
    for net, (_, _, members) in lay.nets.items():
        roots = {find(lay.part[ref]["pins"][pin]) for ref, pin in members}
        if len(roots) != 1:
            raise LayoutError(err + f"net {net} is split into {len(roots)} unconnected parts")

    # 4. bodies
    shapes = [(p["ref"], body(p)) for p in lay.parts if body(p)]
    shapes += [("U1 header", s) for s in header_bodies()]
    ex0, ey0, ex1, ey1 = esp_outline()
    esp_shape = ("rect", ex0, ey0, ex1, ey1)
    for ref, s in shapes:
        x0, y0, x1, y1 = _bbox(s)
        if x0 < 0 or y0 < 0 or x1 > BOARD_W + 0.6 or y1 > BOARD_H:
            raise LayoutError(err + f"{ref} hangs over the board edge")
        if not ref.startswith("U1") and _overlap(s, esp_shape):
            raise LayoutError(err + f"{ref} sits under the ESP32")
    for i, (ra, sa) in enumerate(shapes):
        for rb_, sb in shapes[i + 1:]:
            if _overlap(sa, sb):
                raise LayoutError(err + f"{ra} and {rb_} overlap")
    for ref, s in shapes:
        for rc, key in owner.items():
            if key.split(".")[0] != ref.split()[0] and _inside(s, *pos(rc)):
                raise LayoutError(err + f"pin {key} sits under {ref}")

    n_pins = sum(len(m) for _, _, m in lay.nets.values())
    return (f"self-check passed: {len(lay.nets)} nets, {n_pins} net pins, "
            f"{len(lay.traces)} traces, {len(lay.links)} wire links, "
            "no shorts, no opens, no overlaps")


def check_upgrade():
    """The switch board must be the minimal board minus W1 plus new parts/traces."""
    mini, sw = Layout("minimal"), Layout("switch")
    for p in mini.parts:
        if sw.part.get(p["ref"], {}).get("pins") != p["pins"]:
            raise LayoutError(f"[upgrade] {p['ref']} moves between the variants")
    sw_holes = {}
    for net, pts in sw.traces:
        for h in _holes_of(pts):
            sw_holes.setdefault(h, set()).add(net)
    for net, pts in mini.traces:
        hs = _holes_of(pts)
        for a, b in zip(hs, hs[1:]):
            if not any((a, b) == (x, y) or (b, a) == (x, y)
                       for _, q in sw.traces for x, y in zip(_holes_of(q), _holes_of(q)[1:])):
                raise LayoutError(f"[upgrade] minimal trace {hole_name(a)}-{hole_name(b)} "
                                  "is missing in the switch build")
    switch_pins = {rc for p in sw.parts if p["ref"] not in mini.part for rc in p["pins"].values()}
    for net, pts in mini.traces:
        for h in _holes_of(pts):
            if h in switch_pins:
                raise LayoutError(f"[upgrade] minimal trace covers switch hole {hole_name(h)}")
    removed = [ref for ref, *_ in mini.links if ref not in {r for r, *_ in sw.links}]
    return f"upgrade check passed: minimal -> switch removes {', '.join(removed) or 'nothing'}"


# --------------------------------------------------------------------------
# Small SVG writer shared by both generators
# --------------------------------------------------------------------------
FONT = "Helvetica, Arial, sans-serif"


class Svg:
    def __init__(self, w, h, bg):
        self.w, self.h = w, h
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
                      f'width="{w:.0f}" height="{h:.0f}" font-family="{FONT}">',
                      f'<rect width="100%" height="100%" fill="{bg}"/>']

    def add(self, s):
        self.parts.append(s)

    def text(self, x, y, s, size=12, anchor="start", weight="normal", fill="#1c1c1c",
             rotate=None, extra=""):
        tr = f' transform="rotate({rotate} {x:.1f} {y:.1f})"' if rotate else ""
        self.add(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
                 f'font-weight="{weight}" fill="{fill}"{tr}{extra}>{escape(s)}</text>')

    def line(self, x1, y1, x2, y2, stroke, width=2, extra=""):
        self.add(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                 f'stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def rect(self, x, y, w, h, fill="none", stroke="none", width=1, rx=0, extra=""):
        self.add(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" '
                 f'fill="{fill}" stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def circle(self, x, y, r, fill="none", stroke="none", width=1, extra=""):
        self.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{fill}" '
                 f'stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def poly(self, pts, stroke, width=2, extra=""):
        d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        self.add(f'<polyline points="{d}" fill="none" stroke="{stroke}" stroke-width="{width}" '
                 f'stroke-linecap="round" stroke-linejoin="round"{extra}/>')

    def save(self, path):
        import os
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.parts + ["</svg>"]) + "\n")


def check_all():
    """Check both variants and the upgrade path; return the summary lines."""
    out = [f"{v}: {check(Layout(v))}" for v in VARIANTS]
    out.append(check_upgrade())
    return out


if __name__ == "__main__":
    print("\n".join(check_all()))
