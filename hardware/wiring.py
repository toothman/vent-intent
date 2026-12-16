#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
Vent Intent - wiring diagrams.

Writes one schematic-like block diagram per build variant:

    docs/wiring.svg          minimal build (no extra parts)
    docs/wiring-switch.svg   with the high-side fan power switch

The ESP32 DevKit is drawn in the same orientation as on the perfboard
(antenna left, USB right), every part with its value, and wires coloured by
net (same colours as the perfboard drawings). Pure Python, no dependencies:

    python3 hardware/wiring.py

Parts, values and net colours come from layout.py; the perfboard layouts of
both variants are re-checked on every run.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout as L  # noqa: E402

DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs")
OUT = {"minimal": os.path.join(DOCS, "wiring.svg"),
       "switch": os.path.join(DOCS, "wiring-switch.svg")}

BG = "#fbfaf6"
INK = "#1f2933"
MUTED = "#52606d"
PART_FILL = "#ffffff"
SWITCH_TINT = "#f3ecf8"         # background of the switch group
SWITCH_EDGE = "#7a3fa0"
WW = 3.2                        # wire width

W = 1480

# ESP32 block (same orientation as on the perfboard)
PIN_DX = 56
PIN_X0 = 360
ESP_X0, ESP_X1 = 300, 1200
ESP_TOP, ESP_BOT = 170, 365


def pin_x(i):
    return PIN_X0 + PIN_DX * i


def esp_pin(name, row):
    names = L.ESP_PINS_TOP if row == "top" else L.ESP_PINS_BOT
    return pin_x(names.index(name)), (ESP_TOP if row == "top" else ESP_BOT)


# --------------------------------------------------------------------------
# Drawing primitives
# --------------------------------------------------------------------------

class Ctx:
    """SVG plus the layout of the variant being drawn."""

    def __init__(self, svg, lay):
        self.svg, self.lay = svg, lay

    def c(self, net):
        return self.lay.color(net)


def wire(x, net, pts, hops=()):
    """Orthogonal wire; at each point of `hops` it jumps over a crossing wire."""
    col = x.c(net)
    d = f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        on = [(hx, hy) for hx, hy in hops
              if (x1 == x2 == hx and min(y1, y2) < hy < max(y1, y2)) or
                 (y1 == y2 == hy and min(x1, x2) < hx < max(x1, x2))]
        on.sort(key=lambda p: abs(p[0] - x1) + abs(p[1] - y1))
        for hx, hy in on:
            r = 8
            if x1 == x2:
                s = 1 if y2 > y1 else -1
                d += f" L {hx:.1f} {hy - s * r:.1f} A {r} {r} 0 0 {1 if s > 0 else 0} {hx:.1f} {hy + s * r:.1f}"
            else:
                s = 1 if x2 > x1 else -1
                d += f" L {hx - s * r:.1f} {hy:.1f} A {r} {r} 0 0 {1 if s > 0 else 0} {hx + s * r:.1f} {hy:.1f}"
        d += f" L {x2:.1f} {y2:.1f}"
    x.svg.add(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="{WW}" '
              f'stroke-linecap="round" stroke-linejoin="round"/>')


def dot(x, net, px, py):
    x.svg.circle(px, py, 5.5, fill=x.c(net))


def gnd(x, px, py):
    """Ground symbol hanging below (px, py)."""
    col = x.c("GND")
    x.svg.line(px, py, px, py + 14, col, WW)
    for i, half in enumerate((14, 9, 4)):
        yy = py + 14 + i * 5
        x.svg.line(px - half, yy, px + half, yy, col, 2.4)


def resistor(svg, x, y, vertical, ref, value, label_side=1, below=False):
    """IEC resistor centred on (x, y), 56 px long. Leads are drawn by the wires."""
    w, h = (18, 52) if vertical else (52, 18)
    svg.rect(x - w / 2, y - h / 2, w, h, fill=PART_FILL, stroke=INK, width=2.2)
    if vertical:
        tx = x + label_side * 16
        anchor = "start" if label_side > 0 else "end"
        svg.text(tx, y - 3, ref, 13, anchor, "bold", INK)
        svg.text(tx, y + 13, value, 12, anchor, "normal", INK)
    else:
        svg.text(x, y + 30 if below else y - 16, f"{ref}  {value}", 12, "middle", "bold", INK)


def pin_tag(svg, x, y, s, anchor="start", col=MUTED):
    svg.text(x, y, s, 11, anchor, "bold", col)


# --------------------------------------------------------------------------
# Blocks
# --------------------------------------------------------------------------

def draw_esp(x):
    svg = x.svg
    svg.rect(ESP_X0, ESP_TOP, ESP_X1 - ESP_X0, ESP_BOT - ESP_TOP, fill="#20324a", rx=10)
    # antenna and USB
    svg.rect(ESP_X0 - 58, ESP_TOP + 40, 66, ESP_BOT - ESP_TOP - 80, fill="#7a8a99", rx=6)
    svg.text(ESP_X0 - 26, (ESP_TOP + ESP_BOT) / 2 + 4, "antenna", 12, "middle", "bold",
             "#ffffff", rotate=-90)
    svg.rect(ESP_X1 - 6, (ESP_TOP + ESP_BOT) / 2 - 28, 40, 56, fill="#b9c2c9", stroke="#5f6b75",
             width=1.5, rx=4)
    svg.text(ESP_X1 + 18, (ESP_TOP + ESP_BOT) / 2 + 4, "USB", 12, "middle", "bold", INK,
             rotate=-90)
    svg.text((ESP_X0 + ESP_X1) / 2, (ESP_TOP + ESP_BOT) / 2 - 6,
             "U1  ESP32 DevKit V1 (DOIT, 30 pin, ESP32-WROOM-32)", 17, "middle", "bold", "#ffffff")
    svg.text((ESP_X0 + ESP_X1) / 2, (ESP_TOP + ESP_BOT) / 2 + 16,
             "top view, same orientation as on the perfboard · 2 × 15 pins, rows 25.4 mm apart "
             "(some clones 22.86 mm)", 12, "middle", "normal", "#c9d6e8")
    for row, names in (("top", L.ESP_PINS_TOP), ("bot", L.ESP_PINS_BOT)):
        for i, n in enumerate(names):
            px, py = pin_x(i), (ESP_TOP if row == "top" else ESP_BOT)
            net = x.lay.pin_net.get(("U1", L.esp_key(n, row)))
            fill = x.c(net) if net else "#7d858c"
            svg.rect(px - 9, py - 9, 18, 18, fill=fill, stroke="#ffffff" if net else "#20324a",
                     width=2, rx=3)
            ty = py + 30 if row == "top" else py - 20
            svg.text(px, ty, n, 12, "middle", "bold" if net else "normal",
                     "#ffffff" if net else "#9fb0c2")


def draw_fan_header(svg, x0, y0, pitch):
    """J2 as a pin table: rows 4..1 from the top, wires attach left/right."""
    w = 84
    svg.rect(x0, y0 - 26, w, pitch * 4 + 12, fill=PART_FILL, stroke=INK, width=2.2, rx=4)
    svg.text(x0 + w / 2, y0 - 36, "J2  fan header", 13, "middle", "bold", INK)
    rows = []
    for k, (num, name) in enumerate((("4", "PWM"), ("3", "TACH"), ("2", "+12 V"), ("1", "GND"))):
        y = y0 + k * pitch
        svg.text(x0 + w / 2, y + 4, f"{num}  {name}", 12, "middle", "bold", INK)
        rows.append(y)
    return x0, x0 + w, rows


def draw_buck(svg, x0, y0, w, h):
    svg.rect(x0, y0, w, h, fill="#1e4d8c", rx=6)
    svg.text(x0 + w / 2, y0 + h / 2 - 8, "U2  buck module", 14, "middle", "bold", "#ffffff")
    svg.text(x0 + w / 2, y0 + h / 2 + 10, "Mini360 / MP1584", 12, "middle", "normal", "#ffffff")
    svg.text(x0 + w / 2, y0 + h / 2 + 27, "set to 5.0 V first!", 12, "middle", "bold", "#ffd166")


def draw_pmos(svg, x, y):
    """P-channel MOSFET, channel at x, gate on the right; returns S, D, G points."""
    col = INK
    svg.circle(x + 4, y, 34, fill=PART_FILL, stroke=INK, width=2)
    for yy in (-16, 0, 16):
        svg.line(x, y + yy - 6, x, y + yy + 6, col, 3.5)
    svg.line(x + 12, y - 18, x + 12, y + 18, col, 3.5)            # gate plate
    svg.line(x + 12, y, x + 40, y, col, WW)                        # gate lead
    svg.line(x, y - 16, x - 18, y - 16, col, WW)                   # source
    svg.line(x - 18, y - 16, x - 18, y - 40, col, WW)
    svg.line(x, y + 16, x - 18, y + 16, col, WW)                   # drain
    svg.line(x - 18, y + 16, x - 18, y + 40, col, WW)
    svg.line(x, y, x - 18, y, col, 2)                              # body to source
    svg.line(x - 18, y, x - 18, y - 16, col, 2)
    svg.add(f'<path d="M {x - 3} {y} L {x - 12} {y - 5} L {x - 12} {y + 5} Z" fill="{col}" '
            f'transform="rotate(180 {x - 7.5} {y})"/>')           # arrow out of the channel: P
    pin_tag(svg, x - 24, y - 24, "S", "end")
    pin_tag(svg, x - 24, y + 32, "D", "end")
    pin_tag(svg, x + 30, y - 6, "G", "middle")
    return (x - 18, y - 40), (x - 18, y + 40), (x + 40, y)


def draw_npn(svg, x, y):
    """NPN, base from the right at (x + 34, y); returns C, B, E points."""
    col = INK
    svg.circle(x, y, 30, fill=PART_FILL, stroke=INK, width=2)
    svg.line(x + 8, y - 16, x + 8, y + 16, col, 3.5)
    svg.line(x + 8, y, x + 34, y, col, WW)
    svg.line(x + 8, y - 7, x - 10, y - 22, col, WW)
    svg.line(x - 10, y - 22, x - 10, y - 40, col, WW)
    svg.line(x + 8, y + 7, x - 10, y + 22, col, WW)
    svg.line(x - 10, y + 22, x - 10, y + 40, col, WW)
    svg.add(f'<path d="M {x - 10} {y + 22} l 9 -1 l -5 -7 Z" fill="{col}"/>')
    pin_tag(svg, x - 16, y - 28, "C", "end")
    pin_tag(svg, x - 16, y + 36, "E", "end")
    pin_tag(svg, x + 24, y - 6, "B", "middle")
    return (x - 10, y - 40), (x + 34, y), (x - 10, y + 40)


def draw_terminal(svg, x, y):
    """J1, pins on its left side at (x, y) (+) and (x, y + 60) (-)."""
    svg.rect(x, y - 24, 64, 108, fill="#2e8b57", rx=6)
    for k, s in enumerate(("+", "−")):
        yy = y + 60 * k
        svg.circle(x + 22, yy, 12, fill="#b9c2c9", stroke="#1d5c39", width=1.5)
        svg.line(x + 14, yy - 8, x + 30, yy + 8, "#1d5c39", 2.5)
        svg.text(x + 48, yy + 6, s, 18, "middle", "bold", "#ffffff")
    svg.text(x + 32, y + 104, "J1  12 V DC in", 13, "middle", "bold", INK)
    svg.text(x + 32, y + 120, "screw terminal", 11, "middle", "normal", MUTED)


def fan_pinout(svg, x0, y0):
    """Front view of a 4-pin fan plug with the usual wire colours."""
    svg.text(x0, y0, "4-pin PWM fan connector (standard PC pinout)", 13, "start", "bold", INK)
    bx, by = x0, y0 + 14
    svg.rect(bx, by, 176, 46, fill="#f4f1e8", stroke=INK, width=2, rx=4)
    svg.rect(bx + 4, by + 34, 126, 9, fill="#cfc8b6", stroke=INK, width=1)  # ramp: pins 1..3
    info = [("1", "GND", "#1c1c1c"), ("2", "+12 V", "#f2c500"), ("3", "Tacho (sense)", "#1e9e4a"),
            ("4", "PWM (control)", "#1f6feb")]
    for k, (num, name, wcol) in enumerate(info):
        px = bx + 22 + k * 44
        svg.rect(px - 7, by + 12, 14, 14, fill="#d9b44a", stroke="#8a6d1c", width=1)
        svg.text(px, by + 64, num, 13, "middle", "bold", INK)
        ly = by + 86 + k * 19
        svg.line(bx, ly - 4, bx + 26, ly - 4, wcol, 6)
        svg.text(bx + 34, ly, f"pin {num}: {name}", 12, "start", "normal", INK)
    svg.text(bx + 196, by + 20, "friction ramp next", 11, "start", "normal", MUTED)
    svg.text(bx + 196, by + 35, "to pins 1–3", 11, "start", "normal", MUTED)
    svg.text(bx + 196, by + 92, "typical wire colours of", 11, "start", "normal", MUTED)
    svg.text(bx + 196, by + 107, "the fan cable (they vary)", 11, "start", "normal", MUTED)


# --------------------------------------------------------------------------
# The circuit
# --------------------------------------------------------------------------

def header(x):
    svg, v = x.svg, x.lay.variant
    svg.text(40, 48, "Vent Intent – wiring, " + L.VARIANT_TITLE[v], 26, weight="bold", fill=INK)
    if v == "minimal":
        svg.text(40, 76, "ESP32 fan controller with an ordinary 12 V 4-pin PWM fan: no resistors, "
                 "no capacitors, no transistors. Generated by hardware/wiring.py.", 13, fill=MUTED)
        svg.text(40, 98, f"Firmware defaults (changeable in the web UI): PWM GPIO{L.GPIO_PWM} "
                 f"(25 kHz), tacho GPIO{L.GPIO_TACH} with the ESP32's internal pull-up. "
                 f"GPIO{L.GPIO_POWER} stays free.", 13, weight="bold", fill=INK)
    else:
        svg.text(40, 76, "The minimal circuit plus a high-side switch in the fan's +12 V line, "
                 "for fans that keep turning at 0 % PWM. Generated by hardware/wiring.py.", 13,
                 fill=MUTED)
        svg.text(40, 98, f"Firmware (web UI): PWM GPIO{L.GPIO_PWM} (25 kHz), tacho "
                 f"GPIO{L.GPIO_TACH} (internal pull-up), set the power pin to GPIO{L.GPIO_POWER} "
                 "(high = fan powered).", 13, weight="bold", fill=INK)


def common_top(x, j2_y0):
    """ESP32, its captions, PWM / TACH straight to J2; returns J2 geometry."""
    svg = x.svg
    draw_esp(x)
    d25 = esp_pin(f"D{L.GPIO_PWM}", "bot")
    d27 = esp_pin(f"D{L.GPIO_TACH}", "bot")
    gnd_b = esp_pin("GND", "bot")
    vin = esp_pin("VIN", "bot")
    svg.text(d25[0] + 9, ESP_BOT + 34, f"GPIO{L.GPIO_PWM}  PWM", 12, "start", "bold", x.c("PWM"))
    svg.text(d27[0] + 9, ESP_BOT + 34, f"GPIO{L.GPIO_TACH}  tacho", 12, "start", "bold",
             x.c("TACH"))
    svg.text(d27[0] + 9, ESP_BOT + 50, "internal pull-up,", 11, "start", "normal", x.c("TACH"))
    svg.text(d27[0] + 9, ESP_BOT + 64, "no resistor needed", 11, "start", "normal", x.c("TACH"))
    svg.text(vin[0] + 9, ESP_BOT + 34, "VIN (5 V in)", 12, "start", "bold", x.c("+5V"))
    gnd(x, gnd_b[0], gnd_b[1] + 9)
    jx0, jx1, jr = draw_fan_header(svg, d25[0] + 18, j2_y0, 40)
    wire(x, "PWM", [(d25[0], ESP_BOT + 9), (d25[0], jr[0]), (jx0, jr[0])])
    wire(x, "TACH", [(d27[0], ESP_BOT + 9), (d27[0], jr[1]), (jx1, jr[1])])
    # fan GND
    wire(x, "GND", [(jx0, jr[3]), (jx0 - 30, jr[3])])
    gnd(x, jx0 - 30, jr[3])
    return vin, jx0, jx1, jr


def power_part(x, by0, rail_y, rail_x0):
    """Buck module, VIN, 12 V terminal and the rail from J1 to rail_x0."""
    svg = x.svg
    vin = esp_pin("VIN", "bot")
    bx0, bw, bh = 1070, 180, 110
    draw_buck(svg, bx0, by0, bw, bh)
    wire(x, "+5V", [(vin[0], ESP_BOT + 9), (vin[0], by0)])
    pin_tag(svg, vin[0] + 6, by0 - 8, "OUT+")
    out_m, in_m, in_p = bx0 + 28, bx0 + 110, bx0 + 156
    pin_tag(svg, out_m, by0 + bh - 8, "OUT−", "middle", "#ffffff")
    pin_tag(svg, in_m, by0 + bh - 8, "IN−", "middle", "#ffffff")
    pin_tag(svg, in_p + 6, by0 + bh + 20, "IN+")
    gnd(x, out_m, by0 + bh)
    gnd(x, in_m, by0 + bh)
    draw_terminal(svg, 1330, rail_y)
    wire(x, "+12V", [(1330, rail_y), (rail_x0, rail_y)])
    wire(x, "+12V", [(in_p, by0 + bh), (in_p, rail_y)])
    dot(x, "+12V", in_p, rail_y)
    wire(x, "GND", [(1330, rail_y + 60), (1300, rail_y + 60)])
    gnd(x, 1300, rail_y + 60)
    svg.text(1310, rail_y - 30, "12 V DC", 12, "end", "bold", x.c("+12V"))


def render_minimal(x):
    svg = x.svg
    header(x)
    vin, jx0, jx1, jr = common_top(x, 540)
    rail_y = 780
    pwr_x = jx0 - 70
    power_part(x, 520, rail_y, pwr_x)
    # fan pin 2 straight from the 12 V rail
    wire(x, "+12V", [(jx0, jr[2]), (pwr_x, jr[2]), (pwr_x, rail_y)])
    svg.text(pwr_x - 8, jr[2] - 8, "+12 V", 12, "end", "bold", x.c("+12V"))
    # hint box where the switch would go
    bx, by, bw, bh = 60, 450, 520, 118
    svg.rect(bx, by, bw, bh, fill="#f4f1e8", stroke="#c9bfa6", width=1.5, rx=8)
    svg.text(bx + 16, by + 28, "Fan keeps turning at 0 %?", 14, "start", "bold", INK)
    for k, line in enumerate([
            "Build the switch variant (docs/wiring-switch.svg): a P-MOSFET,",
            f"a BC547 and four resistors in the fan's +12 V line, driven by",
            f"GPIO{L.GPIO_POWER}. Then set the power pin to GPIO{L.GPIO_POWER} in the web UI.",
            "Ordinary PC fans stop at 0 % and need none of it."]):
        svg.text(bx + 16, by + 52 + 19 * k, line, 12, "start", "normal", INK)
    fan_pinout(svg, 60, 640)
    return rail_y + 170


def render_switch(x):
    svg = x.svg
    header(x)
    dy = 140                                   # vertical offset of the switch group
    # switch group frame (drawn first, behind everything)
    svg.rect(176, 286 + dy, 444, 340, fill=SWITCH_TINT, stroke=SWITCH_EDGE, width=2, rx=10)
    svg.text(246, 610 + dy, "fan power switch (high side)", 13, "start", "bold", SWITCH_EDGE)
    vin, jx0, jx1, jr = common_top(x, 760)
    rail_y = 960
    power_part(x, 640, rail_y, 30)
    d32 = esp_pin(f"D{L.GPIO_POWER}", "bot")
    svg.text(d32[0] + 9, ESP_BOT + 34, f"GPIO{L.GPIO_POWER}  power", 12, "start", "bold",
             x.c("POWER"))
    # +12 V rail up the left side to the MOSFET source
    wire(x, "+12V", [(30, rail_y), (30, 330 + dy), (318, 330 + dy)])
    s_pt, d_pt, g_pt = draw_pmos(svg, 250, 400 + dy)
    svg.text(300, 466 + dy, "Q1  IRF9540N", 13, "start", "bold", INK)
    svg.text(300, 482 + dy, "or FQP27P06 (P-MOSFET)", 11, "start", "normal", INK)
    wire(x, "+12V", [s_pt, (s_pt[0], 330 + dy)])
    dot(x, "+12V", s_pt[0], 330 + dy)
    # R4 gate-source
    resistor(svg, 318, 365 + dy, True, "R4", "10 kΩ")
    wire(x, "+12V", [(318, 330 + dy), (318, 339 + dy)])
    wire(x, "GATE", [(318, 391 + dy), (318, 400 + dy), g_pt])
    wire(x, "GATE", [(318, 400 + dy), (374, 400 + dy)])
    dot(x, "GATE", 318, 400 + dy)
    resistor(svg, 400, 400 + dy, False, "R3", "1 kΩ", below=True)
    # Q2
    c_pt, b_pt, e_pt = draw_npn(svg, 470, 500 + dy)
    wire(x, "COLL", [(426, 400 + dy), (c_pt[0], 400 + dy), c_pt])
    gnd(x, e_pt[0], e_pt[1])
    svg.text(456, 584 + dy, "Q2  BC547", 13, "end", "bold", INK)
    # base: GPIO32 -> R1 -> B, R2 to GND
    node = (575, 500 + dy)
    resistor(svg, 538, 500 + dy, False, "R1", "1 kΩ")
    wire(x, "BASE", [b_pt, (512, 500 + dy)])
    wire(x, "POWER", [(564, 500 + dy), (d32[0], 500 + dy), (d32[0], ESP_BOT + 9)])
    dot(x, "POWER", node[0], node[1])
    wire(x, "POWER", [node, (node[0], 522 + dy)])
    resistor(svg, node[0], 548 + dy, True, "R2", "100 kΩ", label_side=-1)
    gnd(x, node[0], 574 + dy)
    # drain -> fan pin 2
    wire(x, "FAN12", [d_pt, (d_pt[0], jr[2]), (jx0, jr[2])])
    svg.text(d_pt[0] + 8, jr[2] - 8, "+12 V switched", 12, "start", "bold", x.c("FAN12"))
    fan_pinout(svg, 60, rail_y + 56)
    return 1250


NOTES = {
    "minimal": [
        "Set the buck converter to 5.0 V with a meter BEFORE connecting the ESP32.",
        "Common ground: J1 −, U2 IN− / OUT−, ESP32 GND, fan pin 1.",
        f"PWM: GPIO{L.GPIO_PWM} straight to fan pin 4.",
        f"Tacho: fan pin 3 straight to GPIO{L.GPIO_TACH}; the firmware enables the",
        "ESP32's internal pull-up, so no external resistor is needed.",
        "The fan always gets 12 V; its speed is set by PWM only.",
        "Fan keeps turning at 0 %? Build the switch variant and set the",
        f"power pin to GPIO{L.GPIO_POWER} in the web UI.",
    ],
    "switch": [
        "Set the buck converter to 5.0 V with a meter BEFORE connecting the ESP32.",
        "Common ground: J1 −, U2 IN− / OUT−, ESP32 GND, fan pin 1, Q2 E, R2.",
        "Why high side: switching the fan's ground would lift its tacho and PWM",
        f"lines to 12 V. GPIO{L.GPIO_POWER} high -> Q2 on -> gate pulled low -> fan powered.",
        "R2 keeps Q2 off while the ESP32 boots, so the fan stays off.",
        f"Set the power pin to GPIO{L.GPIO_POWER} in the web UI.",
        "Q1 pinout G-D-S, Q2 (BC547) C-B-E.",
        "PWM and tacho go straight to the fan, tacho with the internal pull-up.",
    ],
}


def legend(x, y0):
    svg, lay = x.svg, x.lay
    cols = [40, 440, 1000]
    svg.text(cols[0], y0, "Wire colours", 15, "start", "bold", INK)
    y = y0 + 24
    for net, (col, desc, _) in lay.nets.items():
        svg.line(cols[0], y - 4, cols[0] + 34, y - 4, col, 6)
        svg.text(cols[0] + 44, y, desc, 12, "start", "normal", INK)
        y += 20
    rows = len(lay.nets)
    svg.text(cols[1], y0, "Parts", 15, "start", "bold", INK)
    y = y0 + 24
    for p in lay.parts:
        svg.text(cols[1], y, p["ref"], 12, "start", "bold", INK)
        svg.text(cols[1] + 40, y, f"{p['value']} – {p['desc']}", 12, "start", "normal", INK)
        y += 20
    rows = max(rows, len(lay.parts))
    svg.text(cols[2], y0, "Notes", 15, "start", "bold", INK)
    y = y0 + 24
    for line in NOTES[lay.variant]:
        svg.text(cols[2], y, line, 12, "start", "normal", INK)
        y += 20
    rows = max(rows, len(NOTES[lay.variant]))
    return y0 + 24 + 20 * rows


def render(variant):
    lay = L.Layout(variant)
    svg = L.Svg(W, 10, BG)
    x = Ctx(svg, lay)
    legend_y = render_minimal(x) if variant == "minimal" else render_switch(x)
    h = legend(x, legend_y) + 20
    # set the final height now that the legend is placed
    svg.h = h
    svg.parts[0] = svg.parts[0].replace('viewBox="0 0 1480 10"', f'viewBox="0 0 {W} {h:.0f}"') \
                               .replace('height="10"', f'height="{h:.0f}"')
    svg.save(OUT[variant])
    print("wrote", os.path.relpath(OUT[variant]))


def main():
    print("\n".join(L.check_all()))   # the perfboards must agree with the net lists
    for v in L.VARIANTS:
        render(v)


if __name__ == "__main__":
    main()
