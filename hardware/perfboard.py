#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
Vent Intent - perfboard layout drawings.

Writes one drawing per build variant:

    docs/perfboard.svg          minimal build (no extra parts)
    docs/perfboard-switch.svg   with the high-side fan power switch

Each shows a 5 x 7 cm single-hole perfboard (18 x 24 holes) seen from the
component side, next to the solder side (board flipped over left to right)
with every trace. Pure Python, no dependencies:

    python3 hardware/perfboard.py

Parts, net list and traces live in layout.py; both layouts and the upgrade
path between them are re-checked (no shorts, no opens, no overlaps) every
time the drawings are generated.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout as L  # noqa: E402

DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs")
OUT = {"minimal": os.path.join(DOCS, "perfboard.svg"),
       "switch": os.path.join(DOCS, "perfboard-switch.svg")}

S = 10.0                    # px per mm
BG = "#fbfaf6"
INK = "#1f2933"
MUTED = "#52606d"
BOARD = "#e4c995"
BOARD_EDGE = "#b08d55"
RING = "#c99a5b"
RING_USED = "#9c6a2f"
HOLE = "#fbf6ea"
PART_EDGE = "#3e4c59"

VIEW_W = L.BOARD_W * S
VIEW_H = L.BOARD_H * S
OX = (90.0, 90.0 + VIEW_W + 220.0)      # left edge of the two boards
OY = 190.0                              # top edge of the boards
W = OX[1] + VIEW_W + 90.0


class View:
    """Maps board mm to canvas px; the solder side is mirrored left/right."""

    def __init__(self, ox, mirrored):
        self.ox, self.mirrored = ox, mirrored

    def x(self, x):
        return self.ox + S * ((L.BOARD_W - x) if self.mirrored else x)

    def y(self, y):
        return OY + S * y

    def xy(self, x, y):
        return self.x(x), self.y(y)

    def hole(self, rc):
        return self.xy(*L.pos(rc))

    def rect(self, x0, y0, x1, y1):
        a, b = self.x(x0), self.x(x1)
        return min(a, b), self.y(y0), abs(b - a), S * (y1 - y0)


# --------------------------------------------------------------------------
# Board, holes, coordinates
# --------------------------------------------------------------------------

def draw_board(svg, v, lay):
    x, y, w, h = v.rect(0, 0, L.BOARD_W, L.BOARD_H)
    svg.rect(x, y, w, h, fill=BOARD, stroke=BOARD_EDGE, width=2, rx=8)
    used = {rc for p in lay.parts for rc in p["pins"].values()}
    used |= {rc for _, _, a, b in lay.links for rc in (a, b)}
    for r in range(L.ROWS):
        for c in range(L.COLS):
            cx, cy = v.hole((r, c))
            svg.circle(cx, cy, 8.5, fill=RING_USED if (r, c) in used else RING)
            svg.circle(cx, cy, 4.0, fill=HOLE)
    # coordinates: letters along top and bottom, numbers along both sides
    for c in range(L.COLS):
        cx = v.x(L.hx(c))
        svg.text(cx, v.y(0) - 10, L.COL_NAMES[c], 12, "middle", "bold", MUTED)
        svg.text(cx, v.y(L.BOARD_H) + 22, L.COL_NAMES[c], 12, "middle", "bold", MUTED)
    for r in range(L.ROWS):
        cy = v.y(L.hy(r)) + 4
        left, right = v.x(0) - 50, v.x(L.BOARD_W) + 50
        if v.mirrored:
            left, right = v.x(L.BOARD_W) - 50, v.x(0) + 50
        svg.text(left, cy, str(r + 1), 12, "middle", "bold", MUTED)
        svg.text(right, cy, str(r + 1), 12, "middle", "bold", MUTED)


# --------------------------------------------------------------------------
# Traces and wire links
# --------------------------------------------------------------------------

def draw_traces(svg, v, lay, faint):
    for net, pts in lay.traces:
        xy = [v.hole(p) for p in pts]
        if faint:
            svg.poly(xy, lay.color(net), 4, ' stroke-opacity="0.45" stroke-dasharray="7 5"')
        else:
            svg.poly(xy, "#fdf8ee", 13)
    if faint:
        return
    for net, pts in lay.traces:
        svg.poly([v.hole(p) for p in pts], lay.color(net), 8)
    # wire links sit on the component side: only their solder joints show here
    for ref, net, a, b in lay.links:
        svg.poly([v.hole(a), v.hole(b)], lay.color(net), 3, ' stroke-dasharray="6 5"')
        for rc in (a, b):
            cx, cy = v.hole(rc)
            svg.circle(cx, cy, 6.5, fill="#c3c9cf", stroke=lay.color(net), width=3)
    # solder joints on every component pin
    for p in lay.parts:
        for name, rc in p["pins"].items():
            net = lay.pin_net.get((p["ref"], name))
            cx, cy = v.hole(rc)
            if net:
                svg.circle(cx, cy, 6.5, fill="#c3c9cf", stroke=lay.color(net), width=3)
            else:
                svg.circle(cx, cy, 5.5, fill="#c3c9cf", stroke="#8a939c", width=1.5)


def draw_links(svg, v, lay):
    """Wire links (component side): a bare wire bridge with a highlighted label."""
    for ref, net, a, b in lay.links:
        (x1, y1), (x2, y2) = v.hole(a), v.hole(b)
        svg.poly([(x1, y1), (x2, y2)], "#ffffff", 13)
        svg.poly([(x1, y1), (x2, y2)], lay.color(net), 7)
        for x, y in ((x1, y1), (x2, y2)):
            svg.circle(x, y, 6, fill="#c3c9cf", stroke=lay.color(net), width=3)
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        svg.rect(mx + 12, my - 13, 34, 22, fill=lay.color(net), rx=4)
        svg.text(mx + 29, my + 3, ref, 13, "middle", "bold", "#ffffff")


# --------------------------------------------------------------------------
# Components (top view)
# --------------------------------------------------------------------------

def shape_svg(svg, v, shape, fill, stroke, width=1.5, extra=""):
    if shape[0] == "circle":
        _, cx, cy, r = shape
        svg.circle(v.x(cx), v.y(cy), r * S, fill=fill, stroke=stroke, width=width, extra=extra)
    else:
        x, y, w, h = v.rect(*shape[1:])
        svg.rect(x, y, w, h, fill=fill, stroke=stroke, width=width, rx=3, extra=extra)


def center(shape):
    if shape[0] == "circle":
        return shape[1], shape[2]
    return (shape[1] + shape[3]) / 2, (shape[2] + shape[4]) / 2


def leads(svg, v, part):
    """Short lead lines from each pin towards the body centre."""
    sh = L.body(part)
    cx, cy = center(sh)
    for rc in part["pins"].values():
        x, y = L.pos(rc)
        svg.line(v.x(x), v.y(y), v.x(cx + (x - cx) * 0.55), v.y(cy + (y - cy) * 0.55),
                 "#8a939c", 3)


def draw_part(svg, v, p):
    ref, kind, sh = p["ref"], p["kind"], L.body(p)
    cx, cy = center(sh)
    X, Y = v.x(cx), v.y(cy)
    vertical = sh[0] == "rect" and (sh[4] - sh[2]) > (sh[3] - sh[1])

    if kind == "res":
        leads(svg, v, p)
        shape_svg(svg, v, sh, "#a9cbe8", PART_EDGE, 2)
        svg.text(X, Y + 4, f"{ref} {p['value'].replace(' ', '')}", 11, "middle", "bold", INK,
                 rotate=-90 if vertical else None)
    elif kind == "fan4":
        shape_svg(svg, v, sh, "#f4f1e8", PART_EDGE, 2)
        # friction ramp along pins 1..3, on the side away from the ESP32
        p1, p3 = L.pos(p["pins"]["1"]), L.pos(p["pins"]["3"])
        x, y, w, h = v.rect(p3[0] - 1.1, sh[4] - 0.95, p1[0] + 1.1, sh[4] - 0.2)
        svg.rect(x, y, w, h, fill="#cfc8b6", stroke=PART_EDGE, width=1)
        for rc in p["pins"].values():
            hx_, hy_ = v.hole(rc)
            svg.rect(hx_ - 5, hy_ - 5, 10, 10, fill="#d9b44a")
    elif kind == "term2":
        shape_svg(svg, v, sh, "#2e8b57", "#1d5c39", 2)
        for rc in p["pins"].values():
            hx_, hy_ = v.hole(rc)
            svg.circle(hx_, hy_, 11, fill="#b9c2c9", stroke="#5f6b75", width=1.5)
            svg.line(hx_ - 7, hy_ - 7, hx_ + 7, hy_ + 7, "#5f6b75", 2)
    elif kind == "to92":
        leads(svg, v, p)
        x0, y0, x1, y1 = sh[1:]
        r = (x1 - x0) / 2
        # D-shaped body, flat side at the bottom (y1)
        svg.add(f'<path d="M {v.x(x0):.1f} {v.y(y1):.1f} '
                f'A {r * S:.1f} {(y1 - y0) * S:.1f} 0 0 1 {v.x(x1):.1f} {v.y(y1):.1f} Z" '
                f'fill="#3a3a3a" stroke="{PART_EDGE}" stroke-width="2"/>')
    elif kind == "to220":
        x0, y0, x1, y1 = sh[1:]
        x, y, w, h = v.rect(x0, y0, x1, y1)
        svg.rect(x, y, w, h, fill="#333333", stroke=PART_EDGE, width=2, rx=2)
        if p.get("tab") == "down":                                          # metal tab
            x, y, w, h = v.rect(x0 + 0.3, y1 - 1.3, x1 - 0.3, y1 - 0.15)
        else:
            x, y, w, h = v.rect(x0 + 0.3, y0 + 0.15, x1 - 0.3, y0 + 1.3)
        svg.rect(x, y, w, h, fill="#b9c2c9")
    elif kind == "buck":
        shape_svg(svg, v, sh, "#1e4d8c", "#0f2e57", 2)
    for rc in p["pins"].values():
        if kind in ("res", "to92", "to220", "buck"):
            hx_, hy_ = v.hole(rc)
            svg.circle(hx_, hy_, 4.5, fill="#c3c9cf", stroke="#5f6b75", width=1)


def part_labels(svg, v, lay):
    """Labels that sit next to the parts (positions chosen by hand)."""
    P = lay.part

    def at(rc, dx=0.0, dy=0.0):
        x, y = L.pos(rc)
        return v.x(x + dx), v.y(y + dy)

    # buck converter
    sh = L.body(P["U2"])
    cx, cy = center(sh)
    svg.text(v.x(cx), v.y(cy - 1.6), "U2  buck", 14, "middle", "bold", "#ffffff")
    svg.text(v.x(cx), v.y(cy + 0.4), "12 V → 5 V", 12, "middle", "normal", "#ffffff")
    svg.text(v.x(cx), v.y(cy + 2.3), "set 5.0 V first!", 12, "middle", "bold", "#ffd166")
    for name, rc in P["U2"]["pins"].items():
        x, y = at(rc, 0, 2.0 if name.startswith("OUT") else -1.4)
        svg.text(x, y + 4, name, 11, "middle", "bold", "#ffffff")
    # 12 V terminal
    x, y = at(P["J1"]["pins"]["-"], 2.54, 1.9)
    svg.text(x, y + 4, "J1  12 V in", 12, "middle", "bold", "#ffffff")
    for name in ("-", "+"):
        x, y = at(P["J1"]["pins"][name], 0, -1.9)
        svg.text(x, y + 5, "−" if name == "-" else "+", 15, "middle", "bold", "#ffffff")
    # fan header: pin numbers above, functions below the pins, name above the body
    for name, label in (("4", "PWM"), ("3", "TACH"), ("2", "+12V"), ("1", "GND")):
        x, y = at(P["J2"]["pins"][name], 0, -1.2)
        svg.text(x, y, name, 11, "middle", "bold", INK)
        x, y = at(P["J2"]["pins"][name], 0, 1.6)
        svg.text(x, y, label, 8.5, "middle", "bold", INK)
    sh = L.body(P["J2"])
    cx, _ = center(sh)
    svg.rect(v.x(cx) - 62, v.y(sh[2]) - 20, 124, 16, fill=HOLE, rx=3, extra=' fill-opacity="0.9"')
    svg.text(v.x(cx), v.y(sh[2]) - 8, "J2  4-pin fan", 12, "middle", "bold", INK)

    if "Q1" in P:
        sh = L.body(P["Q1"])
        for name, rc in P["Q1"]["pins"].items():
            x, y = at(rc, 0, -1.1)
            svg.text(x, y, name, 11, "middle", "bold", "#ffffff")
        cx, cy = center(sh)
        svg.text(v.x(cx), v.y(sh[4]) + 18, "Q1  IRF9540N", 12, "middle", "bold", INK)
        # Q2
        for name, rc in P["Q2"]["pins"].items():      # letters on the body, above each lead
            x, y = at(rc, {"C": 0.85, "B": 0.0, "E": -0.85}[name], -0.85)
            svg.text(x, y, name, 10, "middle", "bold", "#ffffff")
        x, y = at(P["Q2"]["pins"]["E"], 1.9 if not v.mirrored else -1.9, -0.6)
        svg.rect(x - 3, y - 12, 66, 32, fill=HOLE, rx=3, extra=' fill-opacity="0.9"')
        svg.text(x, y, "Q2", 12, "start", "bold", INK)
        svg.text(x, y + 15, "BC547", 11, "start", "normal", INK)


def draw_esp(svg, v, lay, solder):
    """The raised ESP32 board: see-through outline, headers, pin names."""
    x0, y0, x1, y1 = L.esp_outline()
    x, y, w, h = v.rect(x0, y0, x1, y1)
    if solder:
        svg.rect(x, y, w, h, stroke="#5f6b75", width=1.5, rx=10,
                 extra=' stroke-dasharray="8 6" stroke-opacity="0.7"')
        return
    svg.rect(x, y, w, h, fill="#20324a", stroke="#20324a", width=2, rx=10,
             extra=' fill-opacity="0.08" stroke-dasharray="10 5"')
    # antenna strip
    ax, ay, aw, ah = v.rect(x0, (y0 + y1) / 2 - 9.0, x0 + L.ESP_ANTENNA_LEN, (y0 + y1) / 2 + 9.0)
    svg.rect(ax, ay, aw, ah, fill="#7a8a99", extra=' fill-opacity="0.35"')
    svg.text(ax + aw / 2, ay + ah / 2, "antenna", 12, "middle", "bold", "#33414e", rotate=-90)
    # USB connector at the right end
    ux, uy, uw, uh = v.rect(x1 - 5.5, (y0 + y1) / 2 - 3.9, x1 + 0.8, (y0 + y1) / 2 + 3.9)
    svg.rect(ux, uy, uw, uh, fill="#b9c2c9", stroke="#5f6b75", width=1.5, rx=2)
    svg.text(ux + uw / 2, uy + uh / 2, "USB", 12, "middle", "bold", INK, rotate=-90,
             extra=' dominant-baseline="middle"')
    for s in L.header_bodies():
        hx0, hy0, hw, hh = v.rect(*s[1:])
        svg.rect(hx0, hy0, hw, hh, fill="#262626", rx=2)
    for row, names, r in (("top", L.ESP_PINS_TOP, L.ESP_ROW_TOP),
                          ("bot", L.ESP_PINS_BOT, L.ESP_ROW_BOT)):
        for i, n in enumerate(names):
            hx_, hy_ = v.hole((r, L.ESP_COL0 + i))
            net = lay.pin_net.get(("U1", L.esp_key(n, row)))
            svg.rect(hx_ - 5, hy_ - 5, 10, 10, fill="#d9b44a" if net else "#7d858c")
    # name plate in the free middle of the board
    tx = v.x(L.hx(8))
    ty = v.y((L.hy(L.ESP_ROW_TOP) + L.hy(L.ESP_ROW_BOT)) / 2 + 0.6)
    svg.rect(tx - 100, ty - 30, 200, 60, fill=HOLE, rx=5, extra=' fill-opacity="0.85"')
    svg.text(tx, ty - 11, "U1  ESP32 DevKit V1", 14, "middle", "bold", "#20324a")
    svg.text(tx, ty + 6, "on 2 × 15 female headers", 11, "middle", "normal", "#20324a")
    svg.text(tx, ty + 21, "nothing underneath", 11, "middle", "normal", "#20324a")


def esp_labels(svg, v, lay, solder):
    """Pin names just above each header, on small plates."""
    for row, names, r in (("top", L.ESP_PINS_TOP, L.ESP_ROW_TOP),
                          ("bot", L.ESP_PINS_BOT, L.ESP_ROW_BOT)):
        for i, n in enumerate(names):
            hx_, hy_ = v.hole((r, L.ESP_COL0 + i))
            net = lay.pin_net.get(("U1", L.esp_key(n, row)))
            if solder and not net:
                continue
            ty = hy_ - 17
            if net or row == "bot":
                svg.rect(hx_ - 12.5, ty - 11, 25, 14, fill=HOLE, rx=3,
                         extra=' fill-opacity="0.92"')
            svg.text(hx_, ty, n, 11, "middle", "bold" if net else "normal",
                     lay.color(net) if net else "#56606b")


def draw_view(svg, v, lay, solder):
    draw_board(svg, v, lay)
    if solder:
        for p in lay.parts:
            sh = L.body(p)
            if sh:
                shape_svg(svg, v, sh, "none", "#8a939c", 1.2, ' stroke-dasharray="4 3"')
                cx, cy = center(sh)
                svg.text(v.x(cx), v.y(cy) + 4, p["ref"], 11, "middle", "normal", "#6b7682")
        draw_esp(svg, v, lay, True)
        draw_traces(svg, v, lay, faint=False)
        esp_labels(svg, v, lay, True)
    else:
        draw_traces(svg, v, lay, faint=True)
        for p in lay.parts:
            if p["kind"] != "esp":
                draw_part(svg, v, p)
        draw_links(svg, v, lay)
        draw_esp(svg, v, lay, False)
        part_labels(svg, v, lay)
        esp_labels(svg, v, lay, False)


# --------------------------------------------------------------------------
# Legend
# --------------------------------------------------------------------------

def notes(lay):
    n = L.hole_name
    common_head = ["Set U2 to 5.0 V with a meter BEFORE plugging in the ESP32 "
                   "(12 V on VIN kills it)."]
    common_tail = ["Rows of your DevKit 22.86 mm apart? Set ESP_ROW_SPACING = 9 in layout.py.",
                   "Antenna overhangs the left edge; USB at the right edge. No metal near "
                   "the antenna."]
    if lay.variant == "minimal":
        (_, _, a, b), = lay.links
        return common_head + [
            "PWM and tacho go straight to the fan; the firmware enables the ESP32's",
            "internal pull-up on the tacho pin. Nothing sits under the ESP32.",
            f"W1: wire link {n(a)}–{n(b)} on the component side, feeds +12 V to fan pin 2.",
            "Fan keeps turning at 0 %? Build the switch variant and set the power pin",
            "to GPIO32 in the web UI. Upgrade: remove W1, keep every trace, add the",
            "switch parts and traces (docs/perfboard-switch.svg).",
        ] + common_tail
    q1, q2 = lay.part["Q1"]["pins"], lay.part["Q2"]["pins"]
    (_, _, wa, wb), = [lk for lk in L.Layout("minimal").links]
    return common_head + [
        f"Q1: printed face toward the ESP32, metal tab to the bottom edge; G-D-S as",
        f"seen on the face, so S {n(q1['S'])}, D {n(q1['D'])}, G {n(q1['G'])}.",
        f"Q2 BC547: flat side toward the bottom edge, C {n(q2['C'])}, B {n(q2['B'])}, "
        f"E {n(q2['E'])}.",
        "R1 and R2 stand over the fan trace in row 16 (it runs under them on the "
        "solder side).",
        "Set the power pin to GPIO32 in the web UI (high = fan powered).",
        f"Upgrading a minimal board: remove wire link W1 ({n(wa)}–{n(wb)}) first, Q1 D",
        f"goes into {n(q1['D'])} between its holes. All minimal traces stay; add the rest.",
    ] + common_tail


def legend(svg, lay, y0):
    col = [OX[0] - 60, OX[0] - 60 + 380, OX[0] - 60 + 950]
    svg.text(col[0], y0, "Solder-side traces (bare tinned wire)", 15, weight="bold", fill=INK)
    y = y0 + 26
    for net, (c, desc, _) in lay.nets.items():
        svg.line(col[0], y - 4, col[0] + 36, y - 4, "#fdf8ee", 12)
        svg.line(col[0], y - 4, col[0] + 36, y - 4, c, 7)
        svg.text(col[0] + 46, y, f"{net}: {desc}" if net not in desc else desc, 12, fill=INK)
        y += 21
    for ref, net, a, b in lay.links:
        y += 4
        svg.line(col[0], y - 4, col[0] + 36, y - 4, "#ffffff", 12)
        svg.line(col[0], y - 4, col[0] + 36, y - 4, lay.color(net), 6)
        svg.text(col[0] + 46, y, f"{ref}: wire link on the component side", 12, fill=INK)
        y += 21

    svg.text(col[1], y0, "Parts", 15, weight="bold", fill=INK)
    y = y0 + 26
    for p in lay.parts:
        svg.text(col[1], y, p["ref"], 12, weight="bold", fill=INK)
        svg.text(col[1] + 42, y, f"{p['value']} – {p['desc']}", 12, fill=INK)
        y += 21
    for ref, *_ in lay.links:
        svg.text(col[1], y, ref, 12, weight="bold", fill=INK)
        svg.text(col[1] + 42, y, L.W1_DESC, 12, fill=INK)
        y += 21
    for line in ["2 × 1×15 female header 2.54 mm for U1",
                 "Perfboard 5 × 7 cm, 18 × 24 holes; tinned wire 0.5–0.6 mm"]:
        svg.text(col[1] + 42, y, line, 12, fill=INK)
        y += 21

    svg.text(col[2], y0, "Notes", 15, weight="bold", fill=INK)
    y = y0 + 26
    for line in notes(lay):
        svg.text(col[2], y, line, 12, fill=INK)
        y += 21


def render(variant, summary):
    lay = L.Layout(variant)
    n_net_rows = len(lay.nets) + len(lay.links)
    n_part_rows = len(lay.parts) + len(lay.links) + 2
    legend_h = 26 + 21 * max(n_net_rows, n_part_rows, len(notes(lay))) + 30
    H = OY + VIEW_H + 80 + legend_h
    svg = L.Svg(max(W, 1640), H, BG)
    svg.text(OX[0] - 60, 48, "Vent Intent – perfboard layout, " + L.VARIANT_TITLE[variant], 26,
             weight="bold", fill=INK)
    svg.text(OX[0] - 60, 76,
             f"5 × 7 cm perfboard ({L.BOARD_W:.0f} × {L.BOARD_H:.0f} mm), {L.COLS} × {L.ROWS} holes, "
             "2.54 mm grid. Parts on the component side, all connections as bare tinned wire on the "
             "solder side.", 13, fill=MUTED)
    other = "perfboard-switch.svg" if variant == "minimal" else "perfboard.svg"
    svg.text(OX[0] - 60, 96,
             "Same board and positions of U1, U2, J1, J2 as docs/" + other +
             ". Generated by hardware/perfboard.py – " + summary + ".", 13, fill=MUTED)
    views = ((View(OX[0], False), "Component side (top view)"),
             (View(OX[1], True), "Solder side (board flipped over left to right)"))
    for v, title in views:
        svg.text(v.x(0) if not v.mirrored else v.x(L.BOARD_W), OY - 44, title, 16,
                 weight="bold", fill=INK)
    for v, _ in views:
        draw_view(svg, v, lay, v.mirrored)
    legend(svg, lay, OY + VIEW_H + 80)
    svg.save(OUT[variant])
    print("wrote", os.path.relpath(OUT[variant]))


def main():
    summaries = {v: L.check(L.Layout(v)) for v in L.VARIANTS}
    upgrade = L.check_upgrade()
    for v in L.VARIANTS:
        print(f"{v}: {summaries[v]}")
    print(upgrade)
    for v in L.VARIANTS:
        render(v, summaries[v])


if __name__ == "__main__":
    main()
