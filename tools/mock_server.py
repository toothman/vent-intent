#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
Development mock of the Vent Intent firmware's web server.

Serves the web UI from the source tree (uncompressed, no caching) and
implements the JSON API of main/web_server.c with in-memory state and a
small climate simulation, so the UI can be developed and screenshotted in
a browser without hardware.

    python3 tools/mock_server.py [--port 8080] [--role captain|crew]
                                 [--setup] [--scenario NAME]

Scenarios (captain): live (default, starts ventilating), vent, humid, nodata.
The JSON layouts mirror main/web_server.c, settings.c, history.c, crew.c and
wifi.c; keep them in sync when the firmware changes.
"""
import argparse
import copy
import glob
import json
import math
import os
import random
import re
import struct
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# --- config.h ---------------------------------------------------------------
MAX_CREW = 8
HISTORY_POINTS = 288
HISTORY_INTERVAL_S = 300
CREW_INTERVAL_S = 5
MAX_BODY = 8192
OTA_PARTITION_SIZE = 0x1E0000          # partitions.csv, ota_0 / ota_1

# Shortened for the mock so changes are visible within minutes
AUTO_MIN_HOLD_S = 20                   # firmware: 180
HA_POLL_S = 10                         # firmware: 60
WEATHER_POLL_S = 120                   # firmware: 600
RETRY_S = 20
RESTART_DELAY_S = 0.8                  # schedule_restart()
REBOOT_DOWN_S = 3.0                    # connection errors while "rebooting"

IDF_VERSION = "v5.4.1"                 # guessed, the firmware reports esp_get_idf_version()

ROLE_TOKENS = ("captain", "crew")
MODE_TOKENS = ("off", "auto", "manual")
SOURCE_TOKENS = ("none", "ha", "mqtt", "weather")
DIR_TOKENS = ("in", "out")

MISSING = object()


def fw_version():
    try:
        with open(os.path.join(ROOT, "version.txt"), encoding="utf-8") as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


FW = fw_version()

# --- small C-compatible helpers ---------------------------------------------


def c_round(x):
    """round() of C: half away from zero."""
    return math.floor(x + 0.5) if x >= 0 else -math.floor(-x + 0.5)


def f32(x):
    return struct.unpack("f", struct.pack("f", x))[0]


def trunc(s, n):
    """strlcpy into char[n] (UTF-8 bytes, stops at NUL)."""
    s = s.split("\0", 1)[0]
    return s.encode("utf-8")[: n - 1].decode("utf-8", "ignore")


def c_valueint(v):
    """cJSON valueint (saturating truncation)."""
    if isinstance(v, float) and math.isnan(v):
        return 0
    if v >= 2147483647:
        return 2147483647
    if v <= -2147483648:
        return -2147483648
    return int(v)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jget(o, k):
    """cJSON_GetObjectItem: case-insensitive, first match."""
    if not isinstance(o, dict):
        return MISSING
    kl = k.lower()
    for key, v in o.items():
        if key.lower() == kl:
            return v
    return MISSING


def first_key_dict(pairs):
    d = {}
    for k, v in pairs:
        if k not in d:
            d[k] = v
    return d


def reject_constant(name):
    raise ValueError(name)


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=first_key_dict,
                          parse_constant=reject_constant)
    except (ValueError, UnicodeDecodeError):
        return MISSING


def norm(o):
    """Number output like cJSON: NaN -> null, integral floats without '.0'."""
    if isinstance(o, float):
        if math.isnan(o) or math.isinf(o):
            return None
        return int(o) if o == int(o) and abs(o) < 1e15 else o
    if isinstance(o, dict):
        return {k: norm(v) for k, v in o.items()}
    if isinstance(o, list):
        return [norm(v) for v in o]
    return o


def num1(v):
    """add_num1(): NaN -> null, else one decimal."""
    if v is None or math.isnan(v):
        return None
    return c_round(v * 10) / 10


# --- climate.c ----------------------------------------------------------------
MAGNUS_A = 17.62
MAGNUS_B = 243.12


def dew_point(t, rh):
    if rh < 1:
        rh = 1
    g = math.log(rh / 100.0) + MAGNUS_A * t / (MAGNUS_B + t)
    return MAGNUS_B * g / (MAGNUS_A - g)


def abs_humidity(t, rh):
    svp = 6.112 * math.exp(MAGNUS_A * t / (MAGNUS_B + t))
    return 216.7 * (rh / 100.0 * svp) / (273.15 + t)


# --- settings.c -------------------------------------------------------------


class Invalid(Exception):
    pass


def default_settings(mac_tail="A1B2"):
    s = {
        "device": {"name": "Vent Intent " + mac_tail.upper(),
                   "hostname": "vent-intent-" + mac_tail.lower(),
                   "role": "captain", "tz": "CET-1CEST,M3.5.0,M10.5.0/3"},
        "wifi": {"ssid": "", "password": ""},
        "fan": {"pin_pwm": 25, "pin_tach": 27, "pin_power": -1, "tach_ppr": 2, "min_pwm": 0,
                "invert": False, "dir": "out", "trim": 100, "failsafe_s": 120},
        "control": {"mode": "auto", "manual_speed": 50, "target_rh": 60.0, "rh_hyst": 3.0,
                    "dp_on": 3.0, "dp_off": 1.5, "dp_full": 8.0,
                    "min_temp_in": 8.0, "min_temp_out": -5.0,
                    "speed_min": 30, "speed_max": 100, "boost_min": 30, "stale_min": 45,
                    "quiet": False, "quiet_from": 22 * 60, "quiet_to": 7 * 60, "quiet_max": 40},
        "inside": {"source": "none", "temp": "", "hum": ""},
        "outside": {"source": "weather", "temp": "", "hum": ""},
        "ha": {"url": "http://homeassistant.local:8123", "token": ""},
        "weather": {"lat": f32(53.55), "lon": f32(10.0), "place": "Hamburg"},
        "mqtt": {"enabled": False, "uri": "mqtt://homeassistant.local:1883", "user": "",
                 "password": "", "base_topic": "", "discovery_prefix": "homeassistant"},
        "crew": [],
    }
    s["mqtt"]["base_topic"] = trunc(s["device"]["hostname"], 40)
    return s


def js_str(o, k, dst, field, n):
    v = jget(o, k)
    if isinstance(v, str):
        dst[field] = trunc(v, n)


def js_secret(o, k, dst, field, n):
    v = jget(o, k)
    if v is None:
        dst[field] = ""
    elif isinstance(v, str) and trunc(v, n):
        dst[field] = trunc(v, n)


def js_int(o, k, dst, field, lo, hi):
    v = jget(o, k)
    if not is_num(v) or math.isnan(v):
        return
    if math.isinf(v):
        dst[field] = lo if v < 0 else hi
        return
    d = c_round(float(v))
    dst[field] = lo if d < lo else hi if d > hi else int(d)


def js_float(o, k, dst, field, lo, hi):
    v = jget(o, k)
    if not is_num(v) or math.isnan(v):
        return
    d = float(v)
    dst[field] = float(lo) if d < lo else float(hi) if d > hi else f32(d)


def js_bool(o, k, dst, field):
    v = jget(o, k)
    if isinstance(v, bool):
        dst[field] = v


def js_enum(o, k, dst, field, tokens):
    v = jget(o, k)
    if v is MISSING:
        return True
    if not isinstance(v, str):
        return False
    if v in tokens:
        dst[field] = v
        return True
    return False


def valid_hostname(v):
    return bool(re.fullmatch(r"[A-Za-z0-9-]{1,31}", v)) and v[0] != "-" and v[-1] != "-"


def valid_topic(v):
    if not v or v[0] == "/" or v[-1] == "/":
        return False
    return not any(c in v for c in "+# ")


def valid_pin(pin, output):
    if pin == -1:
        return True
    if pin < 0 or pin > 39:
        return False
    if 6 <= pin <= 11:
        return False
    if pin in (20, 24) or 28 <= pin <= 31:
        return False
    if output and pin >= 34:
        return False
    return True


def parse_side(o, side, outside):
    if not isinstance(o, dict):
        return
    if not js_enum(o, "source", side, "source", SOURCE_TOKENS):
        raise Invalid("invalid source")
    if not outside and side["source"] == "weather":
        raise Invalid("weather is an outside source")
    js_str(o, "temp", side, "temp", 96)
    js_str(o, "hum", side, "hum", 96)


def parse(root, s):
    """settings.c parse(): mutates s, raises Invalid(message)."""
    o = jget(root, "device")
    if isinstance(o, dict):
        d = s["device"]
        js_str(o, "name", d, "name", 32)
        js_str(o, "hostname", d, "hostname", 32)
        js_str(o, "tz", d, "tz", 48)
        if not js_enum(o, "role", d, "role", ROLE_TOKENS):
            raise Invalid("invalid role")
        if not d["name"]:
            raise Invalid("name must not be empty")
        if not valid_hostname(d["hostname"]):
            raise Invalid("invalid hostname (a-z, 0-9, -)")
    o = jget(root, "wifi")
    if isinstance(o, dict):
        w = s["wifi"]
        js_str(o, "ssid", w, "ssid", 33)
        js_secret(o, "password", w, "password", 65)
        n = len(w["password"].encode("utf-8"))
        if 0 < n < 8:
            raise Invalid("Wi-Fi password needs at least 8 characters")
    o = jget(root, "fan")
    if isinstance(o, dict):
        f = s["fan"]
        js_int(o, "pin_pwm", f, "pin_pwm", -1, 39)
        js_int(o, "pin_tach", f, "pin_tach", -1, 39)
        js_int(o, "pin_power", f, "pin_power", -1, 39)
        js_int(o, "tach_ppr", f, "tach_ppr", 1, 8)
        js_int(o, "min_pwm", f, "min_pwm", 0, 90)
        js_bool(o, "invert", f, "invert")
        js_int(o, "trim", f, "trim", 10, 100)
        js_int(o, "failsafe_s", f, "failsafe_s", 0, 3600)
        if not js_enum(o, "dir", f, "dir", DIR_TOKENS):
            raise Invalid("invalid direction")
        if not valid_pin(f["pin_pwm"], True):
            raise Invalid("GPIO %d cannot be used for PWM" % f["pin_pwm"])
        if not valid_pin(f["pin_power"], True):
            raise Invalid("GPIO %d cannot be used as output" % f["pin_power"])
        if not valid_pin(f["pin_tach"], False):
            raise Invalid("GPIO %d cannot be used for the tacho" % f["pin_tach"])
        if ((f["pin_pwm"] >= 0 and f["pin_pwm"] in (f["pin_tach"], f["pin_power"])) or
                (f["pin_tach"] >= 0 and f["pin_tach"] == f["pin_power"])):
            raise Invalid("every signal needs its own GPIO")
    o = jget(root, "control")
    if isinstance(o, dict):
        c = s["control"]
        if not js_enum(o, "mode", c, "mode", MODE_TOKENS):
            raise Invalid("invalid mode")
        js_int(o, "manual_speed", c, "manual_speed", 0, 100)
        js_float(o, "target_rh", c, "target_rh", 20, 95)
        js_float(o, "rh_hyst", c, "rh_hyst", 0, 20)
        js_float(o, "dp_on", c, "dp_on", 0, 20)
        js_float(o, "dp_off", c, "dp_off", -5, 20)
        js_float(o, "dp_full", c, "dp_full", 0, 30)
        js_float(o, "min_temp_in", c, "min_temp_in", -20, 30)
        js_float(o, "min_temp_out", c, "min_temp_out", -40, 30)
        js_int(o, "speed_min", c, "speed_min", 1, 100)
        js_int(o, "speed_max", c, "speed_max", 1, 100)
        js_int(o, "boost_min", c, "boost_min", 1, 240)
        js_int(o, "stale_min", c, "stale_min", 5, 720)
        js_bool(o, "quiet", c, "quiet")
        js_int(o, "quiet_from", c, "quiet_from", 0, 1439)
        js_int(o, "quiet_to", c, "quiet_to", 0, 1439)
        js_int(o, "quiet_max", c, "quiet_max", 0, 100)
        if c["dp_off"] > c["dp_on"]:
            c["dp_off"] = c["dp_on"]
        if c["dp_full"] < c["dp_on"]:
            c["dp_full"] = c["dp_on"]
        if c["speed_max"] < c["speed_min"]:
            c["speed_max"] = c["speed_min"]
    parse_side(jget(root, "inside"), s["inside"], False)
    parse_side(jget(root, "outside"), s["outside"], True)
    o = jget(root, "ha")
    if isinstance(o, dict):
        h = s["ha"]
        js_str(o, "url", h, "url", 96)
        js_secret(o, "token", h, "token", 256)
        h["url"] = h["url"].rstrip("/")
        if h["url"] and not h["url"].startswith(("http://", "https://")):
            raise Invalid("Home Assistant URL must start with http:// or https://")
    o = jget(root, "weather")
    if isinstance(o, dict):
        w = s["weather"]
        js_float(o, "lat", w, "lat", -90, 90)
        js_float(o, "lon", w, "lon", -180, 180)
        js_str(o, "place", w, "place", 48)
    o = jget(root, "mqtt")
    if isinstance(o, dict):
        m = s["mqtt"]
        js_bool(o, "enabled", m, "enabled")
        js_str(o, "uri", m, "uri", 96)
        js_str(o, "user", m, "user", 32)
        js_secret(o, "password", m, "password", 64)
        js_str(o, "base_topic", m, "base_topic", 40)
        js_str(o, "discovery_prefix", m, "discovery_prefix", 32)
        if not m["uri"].startswith(("mqtt://", "mqtts://")):
            raise Invalid("broker must start with mqtt:// or mqtts://")
        if not valid_topic(m["base_topic"]):
            raise Invalid("invalid base topic")
        if not valid_topic(m["discovery_prefix"]):
            raise Invalid("invalid discovery prefix")
    o = jget(root, "crew")
    if isinstance(o, list):
        lst = []
        for it in o:
            if len(lst) >= MAX_CREW:
                raise Invalid("at most %d crew members" % MAX_CREW)
            m = {"host": "", "name": "", "dir": "in", "trim": 100, "enabled": True}
            js_str(it, "host", m, "host", 48)
            js_str(it, "name", m, "name", 32)
            js_int(it, "trim", m, "trim", 10, 100)
            js_bool(it, "enabled", m, "enabled")
            if not js_enum(it, "dir", m, "dir", DIR_TOKENS):
                raise Invalid("invalid direction")
            if not m["host"] or "/" in m["host"] or " " in m["host"]:
                raise Invalid("crew member needs a host name or IP address")
            if not m["name"]:
                m["name"] = trunc(m["host"], 32)
            lst.append(m)
        s["crew"] = lst


def r2(v):
    return c_round(v * 100.0) / 100.0


def settings_to_json(s, with_secrets=False):
    def secret(o, key, value):
        o[key] = value if with_secrets else ""
        if not with_secrets:
            o[key + "_set"] = value != ""

    root = {}
    d = s["device"]
    root["device"] = {"name": d["name"], "hostname": d["hostname"], "role": d["role"], "tz": d["tz"]}
    o = root["wifi"] = {"ssid": s["wifi"]["ssid"]}
    secret(o, "password", s["wifi"]["password"])
    f = s["fan"]
    root["fan"] = {k: f[k] for k in ("pin_pwm", "pin_tach", "pin_power", "tach_ppr", "min_pwm",
                                     "invert", "dir", "trim", "failsafe_s")}
    c = s["control"]
    o = root["control"] = {"mode": c["mode"], "manual_speed": c["manual_speed"]}
    for k in ("target_rh", "rh_hyst", "dp_on", "dp_off", "dp_full", "min_temp_in", "min_temp_out"):
        o[k] = r2(c[k])
    for k in ("speed_min", "speed_max", "boost_min", "stale_min", "quiet", "quiet_from",
              "quiet_to", "quiet_max"):
        o[k] = c[k]
    for side in ("inside", "outside"):
        root[side] = {"source": s[side]["source"], "temp": s[side]["temp"], "hum": s[side]["hum"]}
    o = root["ha"] = {"url": s["ha"]["url"]}
    secret(o, "token", s["ha"]["token"])
    w = s["weather"]
    root["weather"] = {"lat": c_round(w["lat"] * 1e4) / 1e4, "lon": c_round(w["lon"] * 1e4) / 1e4,
                       "place": w["place"]}
    m = s["mqtt"]
    o = root["mqtt"] = {"enabled": m["enabled"], "uri": m["uri"], "user": m["user"]}
    secret(o, "password", m["password"])
    o["base_topic"] = m["base_topic"]
    o["discovery_prefix"] = m["discovery_prefix"]
    root["crew"] = [{"host": x["host"], "name": x["name"], "dir": x["dir"], "trim": x["trim"],
                     "enabled": x["enabled"]} for x in s["crew"]]
    return root


def restart_required(s, boot):
    return (s["device"]["role"] != boot["device"]["role"] or
            s["device"]["hostname"] != boot["device"]["hostname"] or
            s["wifi"]["ssid"] != boot["wifi"]["ssid"] or
            s["wifi"]["password"] != boot["wifi"]["password"] or
            s["device"]["tz"] != boot["device"]["tz"] or
            any(s["fan"][k] != boot["fan"][k] for k in ("pin_pwm", "pin_tach", "pin_power", "invert")))


# --- simulated world --------------------------------------------------------

# Other Vent Intent devices "in the network" (mDNS)
NETWORK = [
    {"host": "vent-intent-a1b2.local", "ip": "192.168.178.47", "name": "Vent Intent A1B2",
     "role": "captain", "fw": FW, "rssi": -61, "max_rpm": 1800},
    {"host": "keller-zuluft.local", "ip": "192.168.178.52", "name": "Zuluft Nord",
     "role": "crew", "fw": FW, "rssi": -58, "max_rpm": 1750},
    {"host": "keller-abluft-2.local", "ip": "192.168.178.53", "name": "Abluft Waschküche",
     "role": "crew", "fw": FW, "rssi": -74, "max_rpm": 1650},
    {"host": "vent-intent-7f3c.local", "ip": "192.168.178.61", "name": "Vent Intent 7F3C",
     "role": "crew", "fw": "0.0.9", "rssi": -67, "max_rpm": 1800},
]
FLAKY_HOST = "keller-abluft-2.local"     # offline ~20 s every ~3 min
FLAKY_PERIOD_S, FLAKY_DOWN_S = 190, 20

WIFI_NETWORKS = [
    {"ssid": "Kellernetz", "rssi": -61, "secure": True},
    {"ssid": "FRITZ!Box 7590 KL", "rssi": -70, "secure": True},
    {"ssid": "Kellernetz Gast", "rssi": -72, "secure": False},
    {"ssid": "Vodafone-8E2C", "rssi": -81, "secure": True},
    {"ssid": "DIRECT-4F-HP OfficeJet", "rssi": -86, "secure": True},
]


def network_device(host):
    h = host.lower()
    for d in NETWORK:
        if d["host"] == h or d["ip"] == h or d["host"][:-6] == h:
            return d
    return None


def smooth_noise(ts, seed):
    return (0.5 * math.sin(ts / 1730.0 + seed) + 0.3 * math.sin(ts / 613.0 + 2 * seed) +
            0.2 * math.sin(ts / 241.0 + 3 * seed))


class World:
    """Physical climate: outside follows a winter day curve plus a mild,
    moist weather front in the past; inside is a cellar whose walls release
    moisture (plus laundry drying there until shortly before the mock
    starts) and whose air the fans exchange with outside air."""

    def __init__(self, t0):
        self.t0 = t0                        # mock start (wall clock)
        self.t_in = 14.5
        self.ah_in = abs_humidity(14.5, 74.0)

    def front(self, ts):
        return math.exp(-((ts - (self.t0 - 14 * 3600)) / 5400.0) ** 2)

    def laundry(self, ts):
        return 1.0 if self.t0 - 3.5 * 3600 <= ts <= self.t0 - 0.6 * 3600 else 0.0

    def outside(self, ts):
        lt = time.localtime(ts)
        hour = lt.tm_hour + lt.tm_min / 60.0 + lt.tm_sec / 3600.0
        day = math.sin(2 * math.pi * (hour - 9) / 24)
        fr = self.front(ts)
        t = 4.0 + 3.0 * day + 6.0 * fr + 0.6 * smooth_noise(ts, 1.0)
        rh = 86.0 - 9.0 * day + 11.0 * fr + 3.0 * smooth_noise(ts, 2.0)
        return t, max(35.0, min(99.0, rh))

    def inside(self):
        rh = self.ah_in / abs_humidity(self.t_in, 100.0) * 100.0
        return self.t_in, max(5.0, min(100.0, rh))

    def step(self, dt, speed, ts, rate=1.0):
        t_out, rh_out = self.outside(ts)
        ah_out = abs_humidity(t_out, rh_out)
        s = speed / 100.0
        wall_eq = 0.78 * abs_humidity(self.t_in, 100.0)
        self.ah_in += dt * rate * (0.006 * s * (ah_out - self.ah_in) + 0.0012 * (wall_eq - self.ah_in) +
                                   0.012 * self.laundry(ts))
        self.t_in += dt * rate * (0.0006 * s * (t_out - self.t_in) + 0.002 * (14.5 - self.t_in))


class FanModel:
    def __init__(self, max_rpm=1800):
        self.max_rpm = max_rpm
        self.speed = 0
        self.rpm_f = 0.0

    def step(self, dt):
        target = 0.0 if self.speed <= 0 else (0.2 + 0.8 * self.speed / 100.0) * self.max_rpm
        if target:
            target *= 1 + random.uniform(-0.01, 0.01)
        self.rpm_f += (target - self.rpm_f) * (1 - math.exp(-dt / 2.5))
        if self.rpm_f < 5:
            self.rpm_f = 0.0

    @property
    def rpm(self):
        return int(round(self.rpm_f / 15.0)) * 15       # tacho resolution, 2 ppr / 2 s

    @property
    def running(self):
        return self.rpm > 50


# --- control.c ----------------------------------------------------------------
R_OFF, R_MANUAL, R_BOOST, R_VENT, R_NO_DATA, R_COLD_IN, R_COLD_OUT, R_DRY, \
    R_HUMID_OUT, R_HOLD, R_QUIET, R_WAITING, R_FAILSAFE, R_REMOTE, R_TEST = range(15)
REASON_TOKENS = ("off", "manual", "boost", "vent", "no_data", "cold_in", "cold_out", "dry",
                 "humid_out", "hold", "quiet", "waiting", "failsafe", "remote", "test")


class AutoState:
    def __init__(self, hold_s):
        self.on = False
        self.changed = 0                    # 0 = never
        self.hold_s = hold_s

    def evaluate(self, c, inn, out):
        if not inn["valid"] or not out["valid"]:
            return R_NO_DATA, 0
        if inn["t"] < c["min_temp_in"]:
            return R_COLD_IN, 0
        if out["t"] < c["min_temp_out"]:
            return R_COLD_OUT, 0
        if inn["rh"] < c["target_rh"] - (c["rh_hyst"] if self.on else 0):
            return R_DRY, 0
        diff = inn["dp"] - out["dp"]
        if diff < (c["dp_off"] if self.on else c["dp_on"]):
            return R_HUMID_OUT, 0
        k = (diff - c["dp_on"]) / (c["dp_full"] - c["dp_on"]) if c["dp_full"] > c["dp_on"] else 1
        k = max(0.0, min(1.0, k))
        return R_VENT, int(c_round(c["speed_min"] + k * (c["speed_max"] - c["speed_min"])))

    def decide(self, c, inn, out, now, quiet):
        """Auto part of captain_decide(); returns (reason, speed)."""
        r, speed = self.evaluate(c, inn, out)
        want = r == R_VENT
        held = self.changed and now - self.changed < self.hold_s
        if want != self.on and held and r != R_NO_DATA:
            if self.on:
                speed, r = c["speed_min"], R_VENT
            else:
                speed, r = 0, R_HOLD
            want = self.on
        if want != self.on:
            self.on = want
            self.changed = now + 1
        if want and quiet and speed > c["quiet_max"]:
            speed = c["quiet_max"]
            if speed == 0:
                r = R_QUIET
        return r, speed


def quiet_now(c, time_valid, ts):
    if not c["quiet"] or not time_valid or c["quiet_from"] == c["quiet_to"]:
        return False
    lt = time.localtime(ts)
    m = lt.tm_hour * 60 + lt.tm_min
    if c["quiet_from"] < c["quiet_to"]:
        return c["quiet_from"] <= m < c["quiet_to"]
    return m >= c["quiet_from"] or m < c["quiet_to"]


def side_values(t, rh, valid=True, age=0, source="ha", error=""):
    if t is None:
        return {"valid": False, "source": source, "t": math.nan, "rh": math.nan, "dp": math.nan,
                "ah": math.nan, "age_s": -1, "error": error}
    return {"valid": valid, "source": source, "t": t, "rh": rh, "dp": dew_point(t, rh),
            "ah": abs_humidity(t, rh), "age_s": age, "error": error}


def enc(v):
    return None if v is None or math.isnan(v) else int(c_round(v * 10))


def history_point(inn, out, speed):
    def side(c):
        if not c["valid"]:
            return [None, None, None]
        return [enc(c["t"]), enc(c["rh"]), enc(c["dp"])]
    return side(inn) + side(out) + [speed * 10]


# --- the device -------------------------------------------------------------

STATIC_SCENARIOS = {
    # (t_in, rh_in, t_out, rh_out)
    "vent": (15.0, 75.0, 8.0, 80.0),        # diff ~5.9 K -> ~70 %
    "humid": (13.5, 71.0, 16.0, 88.0),      # outside dew point above inside
    "nodata": (14.8, 68.0, 6.0, 84.0),
}


class Device:
    def __init__(self, role, setup, scenario):
        self.lock = threading.RLock()
        self.scenario = scenario
        self.t0 = time.time()
        self.world = World(self.t0)
        self.fan = FanModel(1800)
        self.member_fans = {d["host"]: FanModel(d["max_rpm"]) for d in NETWORK}
        self.down_until = 0.0
        self.pending_restart = 0.0
        self.pending_factory = False
        self.sim_captain_speed = 0

        if setup:
            self.settings = default_settings("A1B2")
            self.mac = "24:0a:c4:12:a1:b2"
            self.boot(uptime=42)
        elif role == "crew":
            s = default_settings("C3D4")
            s["device"].update(name="Zuluft Nord", hostname="keller-zuluft", role="crew")
            s["mqtt"]["base_topic"] = "keller-zuluft"
            s["wifi"].update(ssid="Kellernetz", password="kellerluft2024")
            s["fan"]["dir"] = "in"
            self.settings = s
            self.mac = "24:0a:c4:33:c3:d4"
            self.boot(uptime=3 * 86400 + 4 * 3600 + 17 * 60)
        else:
            s = default_settings("A1B2")
            s["wifi"].update(ssid="Kellernetz", password="kellerluft2024")
            s["inside"].update(source="ha", temp="sensor.keller_temperature",
                               hum="sensor.keller_humidity")
            s["ha"]["token"] = "eyJhbGciOiJIUzI1NiJ9.mock-long-lived-token"
            s["mqtt"].update(enabled=True, user="ventintent", password="mqtt-secret")
            s["crew"] = [
                {"host": "keller-zuluft.local", "name": "Zuluft Nord", "dir": "in", "trim": 100,
                 "enabled": True},
                {"host": "keller-abluft-2.local", "name": "Abluft Waschküche", "dir": "out",
                 "trim": 90, "enabled": True},
            ]
            self.settings = s
            self.mac = "24:0a:c4:12:a1:b2"
            self.boot(uptime=3 * 86400 + 4 * 3600 + 17 * 60)
            self.prefill_history()
            # As if the device had been running: values and crew already known
            self.fetch_climate(force=True)
            self.crew_tick()

    # -- lifecycle --------------------------------------------------------
    def boot(self, uptime=0):
        s = self.settings
        self.boot_mono = time.monotonic() - uptime
        self.boot_settings = copy.deepcopy(s)
        self.rev = 0
        self.connected = bool(s["wifi"]["ssid"])
        self.hostname = s["device"]["hostname"]
        self.ap_ssid = "Vent-Intent-" + self.mac[-5:].replace(":", "").upper()
        self.auto = AutoState(AUTO_MIN_HOLD_S)
        self.boost_until = self.test_until = 0
        self.test_speed = 0
        self.cmd_speed, self.cmd_at, self.cmd_from = 0, 0, ""
        self.ctl = {"target": 0, "local": 0, "reason": R_OFF, "quiet_now": False,
                    "time_valid": False, "dp_diff": math.nan, "boost_left_s": 0,
                    "test_left_s": 0, "cmd_age_s": -1, "captain": ""}
        self.last_target = -1
        self.cli = [{"t": 0.0, "rh": 0.0, "at": 0, "error": ""} for _ in range(2)]
        self.cli_next = [self.now_s() + 2, self.now_s() + 2]
        self.cli_cfg = self.climate_cfg()
        self.members = [{"host": "", "ip": "", "seen": 0, "st": self.empty_member()}
                        for _ in range(MAX_CREW)]
        self.crew_next = self.now_s() + 2
        self.history = deque(maxlen=HISTORY_POINTS)
        self.hist_last = 0
        self.next_sample = 15
        self.fan.speed = 0
        self.sim_cmd_next = self.now_s() + 4
        self.mqtt_next = 0

    def now_s(self):
        return int(time.monotonic() - self.boot_mono)

    @property
    def role(self):
        # The control, climate and crew tasks read the live setting, so a
        # role change acts at once even though it asks for a restart.
        return self.settings["device"]["role"]

    def is_down(self):
        return time.time() < self.down_until

    def schedule_restart(self, delay=RESTART_DELAY_S, factory=False):
        self.pending_restart = time.time() + delay
        self.pending_factory = factory

    # -- climate.c --------------------------------------------------------
    def climate_cfg(self):
        s = self.settings
        return (copy.deepcopy(s["inside"]), copy.deepcopy(s["outside"]), s["ha"]["url"],
                s["ha"]["token"], s["weather"]["lat"], s["weather"]["lon"], s["device"]["role"])

    def climate_refresh(self):
        cfg = self.climate_cfg()
        if cfg != self.cli_cfg:
            self.cli = [{"t": 0.0, "rh": 0.0, "at": 0, "error": ""} for _ in range(2)]
            self.cli_cfg = cfg
        self.cli_next = [0, 0]

    def true_climate(self, i, ts):
        st = STATIC_SCENARIOS.get(self.scenario)
        if st:
            t, rh = (st[0], st[1]) if i == 0 else (st[2], st[3])
            return (t + 0.15 * smooth_noise(ts, 5 + i), rh + 0.6 * smooth_noise(ts, 7 + i))
        if i == 0:
            t, rh = self.world.inside()
            return t + random.uniform(-0.05, 0.05), rh + random.uniform(-0.2, 0.2)
        return self.world.outside(ts)

    def fetch_climate(self, force=False):
        if self.role != "captain":
            return
        s = self.settings
        now = self.now_s()
        ts = time.time()
        for i, side in enumerate((s["inside"], s["outside"])):
            st = self.cli[i]
            src = side["source"]
            if src == "mqtt":
                # Pushed by the broker while MQTT is up (firmware: mqtt_ha.c)
                if st["error"]:
                    st["error"] = ""
                if self.mqtt_status()[1] and (force or now >= self.mqtt_next):
                    st["t"], st["rh"] = self.true_climate(i, ts)
                    st["at"] = now + 1
                continue
            if not force and now < self.cli_next[i]:
                continue
            if src == "none":
                st["error"] = ""
                self.cli_next[i] = now + 3600
                continue
            if not self.connected:
                st["error"] = "no Wi-Fi connection"
                self.cli_next[i] = now + 5
                continue
            err = ""
            if src == "ha":
                if not s["ha"]["url"] or not s["ha"]["token"]:
                    err = "Home Assistant URL or token missing"
                elif i == 0 and self.scenario == "nodata":
                    err = "Home Assistant unreachable"
                else:
                    for ref in (side["temp"], side["hum"]):
                        entity = ref.split("#", 1)[0]
                        if not entity:
                            err = "no entity configured"
                        elif "." not in entity:
                            err = trunc("%s not found" % entity, 64)
                        if err:
                            break
            if err:
                st["error"] = err
                self.cli_next[i] = now + RETRY_S
                continue
            st["t"], st["rh"] = self.true_climate(i, ts)
            st["at"] = now + 1
            st["error"] = ""
            self.cli_next[i] = now + (HA_POLL_S if src == "ha" else WEATHER_POLL_S)
        if now >= self.mqtt_next:
            self.mqtt_next = now + 30

    def climate_get(self):
        s = self.settings
        stale = s["control"]["stale_min"] * 60
        now = self.now_s() + 1
        res = []
        for i, src in enumerate((s["inside"]["source"], s["outside"]["source"])):
            st = self.cli[i]
            if not st["at"] or src == "none":
                res.append(side_values(None, None, source=src, error=st["error"]))
                continue
            age = now - st["at"]
            res.append(side_values(st["t"], st["rh"], valid=age <= stale, age=age, source=src,
                                   error=st["error"]))
        return res

    # -- control.c --------------------------------------------------------
    def control_tick(self):
        s = self.settings
        c = s["control"]
        now = self.now_s()
        st = dict(self.ctl)
        if self.role == "captain":
            inn, out = self.climate_get()
            st["dp_diff"] = inn["dp"] - out["dp"] if inn["valid"] and out["valid"] else math.nan
            st["time_valid"] = self.connected
            st["quiet_now"] = quiet_now(c, st["time_valid"], time.time())
            st["boost_left_s"] = self.boost_until - now if self.boost_until > now else 0
            if st["boost_left_s"] > 0:
                st["target"], st["reason"] = c["speed_max"], R_BOOST
            elif c["mode"] == "off":
                st["target"], st["reason"] = 0, R_OFF
            elif c["mode"] == "manual":
                st["target"], st["reason"] = c["manual_speed"], R_MANUAL
            else:
                st["reason"], st["target"] = self.auto.decide(c, inn, out, now, st["quiet_now"])
            st["cmd_age_s"] = -1
            st["captain"] = ""
            t = st["target"]
            st["local"] = (t * s["fan"]["trim"] + 50) // 100 if t > 0 else 0
            if t > 0 and st["local"] < 1:
                st["local"] = 1
        else:
            # crew_decide(): note that time_valid is never updated here
            st["dp_diff"] = math.nan
            st["boost_left_s"] = 0
            st["quiet_now"] = False
            st["captain"] = self.cmd_from
            if not self.cmd_at:
                st["cmd_age_s"], st["target"], st["reason"] = -1, 0, R_WAITING
            else:
                st["cmd_age_s"] = now + 1 - self.cmd_at
                fs = s["fan"]["failsafe_s"]
                if fs > 0 and st["cmd_age_s"] > fs:
                    st["target"], st["reason"] = 0, R_FAILSAFE
                else:
                    st["target"], st["reason"] = self.cmd_speed, R_REMOTE
            st["local"] = st["target"]
        st["test_left_s"] = self.test_until - now if self.test_until > now else 0
        if st["test_left_s"] > 0:
            st["local"] = self.test_speed
        self.ctl = st
        self.fan.speed = max(0, min(100, st["local"]))

        if self.role == "captain":
            if st["target"] != self.last_target:
                self.crew_next = now
            if now >= self.next_sample:
                self.next_sample = now + HISTORY_INTERVAL_S
                inn, out = self.climate_get()
                self.history.append(history_point(inn, out, st["target"]))
                self.hist_last = now
        self.last_target = st["target"]

    # -- crew.c -----------------------------------------------------------
    @staticmethod
    def empty_member():
        return {"online": False, "speed": 0, "rpm": 0, "running": False, "rssi": 0,
                "ip": "", "fw": "", "device": "", "error": ""}

    def send_command(self, m, speed):
        """Simulated POST http://<member>/api/crew/command"""
        st = dict(m["st"])
        d = network_device(m["host"])
        if d is None:
            if m["host"].lower().endswith(".local"):
                st["error"] = "name not found"
                return False, st
            st["error"] = "not reachable"
            m["ip"] = ""
            return False, st
        flaky = d["host"] == FLAKY_HOST and (time.time() - self.t0) % FLAKY_PERIOD_S > \
            FLAKY_PERIOD_S - FLAKY_DOWN_S
        if flaky or d["host"] == self.hostname + ".local":
            st["error"] = "not reachable"
            m["ip"] = ""
            return False, st
        m["ip"] = d["ip"]
        if d["role"] != "crew":
            st["error"] = "device is a captain, not crew"
            return False, st
        fan = self.member_fans[d["host"]]
        fan.speed = speed
        st.update(speed=speed, rpm=fan.rpm, running=fan.running,
                  rssi=d["rssi"] + random.randint(-3, 3), fw=d["fw"], device=d["name"], error="")
        return True, st

    def crew_tick(self):
        s = self.settings
        now = self.now_s()
        self.crew_next = now + CREW_INTERVAL_S
        lst = s["crew"]
        count = len(lst) if self.role == "captain" else 0
        for i, m in enumerate(self.members):
            if i >= count or m["host"] != lst[i]["host"]:
                m.update(host=lst[i]["host"] if i < count else "", ip="", seen=0,
                         st=self.empty_member())
            if i >= count or not lst[i]["enabled"] or not self.connected:
                continue
            t = self.ctl["target"]
            speed = (t * lst[i]["trim"] + 50) // 100 if t > 0 else 0
            if t > 0 and speed < 1:
                speed = 1
            ok, st = self.send_command(m, speed)
            st["online"] = ok
            if ok:
                m["seen"] = now + 1
            st["ip"] = m["ip"]
            m["st"] = st

    def crew_get(self, i):
        m = self.members[i]
        st = dict(m["st"])
        st["age_s"] = self.now_s() + 1 - m["seen"] if m["seen"] else -1
        return st

    # -- crew role: a simulated captain commands this device -------------
    def sim_captain(self):
        now = self.now_s()
        if self.role != "crew" or now < self.sim_cmd_next:
            return
        self.sim_cmd_next = now + CREW_INTERVAL_S
        phase = (time.time() - self.t0) % 480
        speed = 62 if phase < 150 else 35 if phase < 240 else 0 if phase < 390 else 100
        self.control_command(speed, "vent-intent-a1b2")

    def control_command(self, percent, captain):
        self.cmd_speed = max(0, min(100, percent))
        self.cmd_at = self.now_s() + 1
        self.cmd_from = trunc(captain or "", 32)

    # -- misc -------------------------------------------------------------
    def mqtt_status(self):
        en = self.settings["mqtt"]["enabled"]
        return en, en and self.connected, ""

    def tick(self):
        with self.lock:
            ts = time.time()
            if self.pending_restart and ts >= self.pending_restart:
                self.pending_restart = 0
                if self.pending_factory:
                    self.settings = default_settings(self.mac[-5:].replace(":", ""))
                self.down_until = ts + REBOOT_DOWN_S
                self.fan.speed = 0
                print("mock: rebooting (%s)" % ("factory reset" if self.pending_factory else "restart"),
                      flush=True)
                self.pending_factory = False
            if self.down_until:
                if ts < self.down_until:
                    self.step_physics(ts)
                    return
                self.down_until = 0
                self.boot()
                print("mock: up again, role %s%s" % (self.role, "" if self.connected else ", setup AP"),
                      flush=True)
            self.fetch_climate()
            self.sim_captain()
            self.control_tick()
            if self.now_s() >= self.crew_next:
                self.crew_tick()
            self.step_physics(ts)

    def step_physics(self, ts):
        speed = self.ctl["target"] if self.role == "captain" and not self.down_until else 0
        self.world.step(1.0, speed, ts)
        self.fan.step(1.0)
        for f in self.member_fans.values():
            f.step(1.0)

    # -- history prefill ----------------------------------------------------
    def prefill_history(self):
        """24 h of history from the same model, run 20x slower (real cellars
        change over hours, the live mock over minutes)."""
        c = self.settings["control"]
        now_wall = time.time()
        last_age = 137
        t_last = now_wall - last_age
        t_first = t_last - (HISTORY_POINTS - 1) * HISTORY_INTERVAL_S
        auto = AutoState(180)
        w = self.world
        w.t_in, w.ah_in = 14.3, abs_humidity(14.3, 61.0)
        dt = 10
        ts = t_first - 3 * 3600
        speed = 0
        k = 0
        gaps_in = range(171, 175)       # HA outage: 4 points
        gaps_out = range(96, 98)        # weather service: 2 points
        while k < HISTORY_POINTS:
            t_in, rh_in = w.inside()
            t_out, rh_out = w.outside(ts)
            idx = int((ts - t_first) // HISTORY_INTERVAL_S) if ts >= t_first else -1
            inn = side_values(t_in, rh_in, valid=idx not in gaps_in)
            out = side_values(t_out, rh_out, valid=idx not in gaps_out, source="weather")
            _, speed = auto.decide(c, inn, out, int(ts), False)
            if ts >= t_first + k * HISTORY_INTERVAL_S:
                self.history.append(history_point(inn, out, speed))
                k += 1
            w.step(dt, speed, ts, rate=0.05)
            ts += dt
        if self.scenario == "nodata":
            for p in list(self.history)[-3:]:
                p[0] = p[1] = p[2] = None
                p[6] = 0
        self.hist_last = self.now_s() - last_age
        self.next_sample = self.now_s() + HISTORY_INTERVAL_S - last_age
        # Live: the world continues where the history ends (the inside
        # humidity climbed during the second front, so the fans start).

    # -- API ----------------------------------------------------------------
    def status(self):
        s = self.settings
        ctl = self.ctl
        o = {"fw": FW, "idf": IDF_VERSION, "uptime_s": self.now_s(),
             "heap_free": 176000 + random.randint(-3000, 3000), "settings_rev": self.rev,
             "restart_required": restart_required(s, self.boot_settings),
             "name": s["device"]["name"], "role": s["device"]["role"],
             "mode": s["control"]["mode"], "manual_speed": s["control"]["manual_speed"]}
        o["net"] = {"connected": self.connected, "ap": not self.connected, "ap_ssid": self.ap_ssid,
                    "ssid": self.boot_settings["wifi"]["ssid"],
                    "ip": self.own_ip() if self.connected else "",
                    "mac": self.mac, "hostname": self.hostname,
                    "rssi": -61 + random.randint(-3, 3) if self.connected else 0}
        o["fan"] = {"speed": self.fan.speed, "rpm": self.fan.rpm, "running": self.fan.running,
                    "has_tach": True, "has_pwm": True, "dir": s["fan"]["dir"],
                    "trim": s["fan"]["trim"]}
        o["control"] = {"target": ctl["target"], "reason": REASON_TOKENS[ctl["reason"]],
                        "quiet_now": ctl["quiet_now"], "time_valid": ctl["time_valid"],
                        "dp_diff": num1(ctl["dp_diff"]), "boost_left_s": ctl["boost_left_s"],
                        "test_left_s": ctl["test_left_s"], "cmd_age_s": ctl["cmd_age_s"],
                        "captain": ctl["captain"]}
        if s["device"]["role"] == "captain":
            inn, out = self.climate_get()
            for key, c in (("inside", inn), ("outside", out)):
                o[key] = {"valid": c["valid"], "source": c["source"], "t": num1(c["t"]),
                          "rh": num1(c["rh"]), "dp": num1(c["dp"]), "ah": num1(c["ah"]),
                          "age_s": c["age_s"], "error": c["error"]}
            crew = o["crew"] = []
            for i, m in enumerate(s["crew"]):
                st = self.crew_get(i)
                crew.append({"host": m["host"], "name": m["name"], "dir": m["dir"],
                             "enabled": m["enabled"], "online": st["online"], "speed": st["speed"],
                             "rpm": st["rpm"], "running": st["running"], "rssi": st["rssi"],
                             "age_s": st["age_s"], "ip": st["ip"], "fw": st["fw"],
                             "error": st["error"]})
        en, conn, err = self.mqtt_status()
        o["mqtt"] = {"enabled": en, "connected": conn, "error": err}
        return o

    def own_ip(self):
        d = network_device(self.hostname + ".local")
        return d["ip"] if d else "192.168.178.70"

    def settings_doc(self):
        o = settings_to_json(self.settings, False)
        o["settings_rev"] = self.rev
        o["restart_required"] = restart_required(self.settings, self.boot_settings)
        o["max_crew"] = MAX_CREW
        return o

    def apply_settings(self, root):
        if not isinstance(root, dict):
            raise Invalid("expected a JSON object")
        work = copy.deepcopy(self.settings)
        parse(root, work)
        if work != self.settings:
            self.settings = work
            self.rev += 1
        self.climate_refresh()
        self.crew_next = self.now_s()                 # crew_notify()

    def history_json(self):
        count = len(self.history)
        age = self.now_s() - self.hist_last if count else 0
        parts = ['{"interval_s":%d,"age_s":%d,"count":%d' % (HISTORY_INTERVAL_S, age, count)]
        names = ("t_in", "rh_in", "dp_in", "t_out", "rh_out", "dp_out", "speed")
        for k, name in enumerate(names):
            vals = []
            for p in self.history:
                v = p[k]
                if v is None:
                    vals.append("null")
                elif k == 6:
                    vals.append("%d" % int(v / 10))
                else:
                    vals.append("%s%d.%d" % ("-" if v < 0 else "", abs(v) // 10, abs(v) % 10))
            parts.append(',"%s":[%s]' % (name, ",".join(vals)))
        parts.append("}")
        return "".join(parts)

    def discover(self):
        return [{"host": d["host"], "ip": d["ip"], "name": d["name"], "role": d["role"], "fw": d["fw"]}
                for d in NETWORK if d["host"] != self.hostname + ".local"]


# --- HTTP ---------------------------------------------------------------------

DEVICE = None
VERBOSE = False

ASSETS = {
    "/": ("web/index.html", "text/html; charset=utf-8"),
    "/index.html": ("web/index.html", "text/html; charset=utf-8"),
    "/app.js": ("web/app.js", "application/javascript"),
    "/app.css": ("web/.build/app.css", "text/css"),
    "/vue.js": ("tools/bin/vue-*.js", "application/javascript"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "VentIntentMock"
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):
        pass

    def log_api(self, code):
        path = self.path.split("?", 1)[0]
        if not path.startswith("/api/"):
            return
        if not VERBOSE and self.command == "GET" and path in ("/api/status", "/api/history"):
            return
        print("%s %s %s %d" % (time.strftime("%H:%M:%S"), self.command, path, code), flush=True)

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.log_api(code)

    def send_json(self, obj, code=200):
        self.send(code, json.dumps(norm(obj), ensure_ascii=False, separators=(",", ":")))

    def send_error_json(self, code, msg):
        self.send_json({"error": msg}, code)

    def send_ok(self):
        self.send_json({"ok": True})

    def content_length(self):
        try:
            return max(0, int(self.headers.get("Content-Length", "0")))
        except ValueError:
            return 0

    def drain(self, n):
        while n > 0:
            chunk = self.rfile.read(min(n, 65536))
            if not chunk:
                break
            n -= len(chunk)

    def read_json(self):
        """read_json() of web_server.c; returns MISSING after sending an error."""
        n = self.content_length()
        if n > MAX_BODY:
            self.close_connection = True
            self.send_error_json(413, "body too large")
            return MISSING
        raw = self.rfile.read(n) if n else b""
        if len(raw) < n:
            self.send_error_json(400, "incomplete body")
            return MISSING
        obj = parse_json(raw)
        if obj is MISSING:
            self.send_error_json(400, "invalid JSON")
        return obj

    def dispatch(self):
        if DEVICE.is_down():
            # Rebooting: no answer at all, the browser sees a network error
            self.close_connection = True
            return
        path = self.path.split("?", 1)[0]
        routes = API.get(path)
        if routes is not None:
            fn = routes.get(self.command)
            if fn is None:
                self.close_connection = True
                self.send(405, "Request method for this URI is not handled by server", "text/html")
                return
            fn(self)
            return
        if path in ASSETS and self.command in ("GET", "HEAD"):
            self.serve_asset(path)
            return
        if path.startswith("/api/"):
            self.send_error_json(404, "unknown API")
            return
        # Unknown URL -> the UI (captive portal behaviour of the firmware)
        self.drain(self.content_length())
        self.send(302, b"", "text/html", {"Location": "/"})

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = dispatch

    def serve_asset(self, path):
        rel, ctype = ASSETS[path]
        if "*" in rel:
            found = sorted(glob.glob(os.path.join(ROOT, rel)))
            fn = found[0] if found else None
        else:
            fn = os.path.join(ROOT, rel)
        try:
            with open(fn, "rb") as f:
                body = f.read()
        except (OSError, TypeError):
            hint = ("%s not found. Run tools/build_web.sh to build web/.build/app.css and "
                    "download tools/bin/vue-*.js." % rel)
            self.send(404, hint + "\n", "text/plain; charset=utf-8")
            return
        self.send(200, body, ctype)

    # -- API handlers -----------------------------------------------------
    def h_status(self):
        with DEVICE.lock:
            o = DEVICE.status()
        self.send_json(o)

    def h_settings_get(self):
        with DEVICE.lock:
            o = DEVICE.settings_doc()
        self.send_json(o)

    def h_settings_patch(self):
        obj = self.read_json()
        if obj is MISSING:
            return
        with DEVICE.lock:
            try:
                DEVICE.apply_settings(obj)
            except Invalid as e:
                err = trunc(str(e), 96)
                o = None
            else:
                o = DEVICE.settings_doc()
        if o is None:
            self.send_error_json(400, err)
        else:
            self.send_json(o)

    def h_history(self):
        with DEVICE.lock:
            body = DEVICE.history_json()
        self.send(200, body)

    def h_boost(self):
        obj = self.read_json()
        if obj is MISSING:
            return
        with DEVICE.lock:
            on = jget(obj, "on") is True
            minutes = DEVICE.settings["control"]["boost_min"]
            DEVICE.boost_until = DEVICE.now_s() + minutes * 60 if on else 0
            DEVICE.control_tick()
        self.send_ok()

    def h_test(self):
        obj = self.read_json()
        if obj is MISSING:
            return
        sp, secs = jget(obj, "speed"), jget(obj, "seconds")
        sp = c_valueint(sp) if is_num(sp) else 0
        secs = c_valueint(secs) if is_num(secs) else 0
        with DEVICE.lock:
            DEVICE.test_speed = max(0, min(100, sp))
            DEVICE.test_until = DEVICE.now_s() + min(secs, 600) if secs > 0 else 0
            DEVICE.control_tick()
        self.send_ok()

    def h_scan(self):
        time.sleep(1.5)
        nets = [dict(n, rssi=n["rssi"] + random.randint(-4, 4)) for n in WIFI_NETWORKS]
        nets.sort(key=lambda n: -n["rssi"])
        self.send_json(nets)

    def h_discover(self):
        time.sleep(1.5)
        with DEVICE.lock:
            o = DEVICE.discover()
        self.send_json(o)

    def h_crew_command(self):
        obj = self.read_json()
        if obj is MISSING:
            return
        with DEVICE.lock:
            role = DEVICE.settings["device"]["role"]
            name = DEVICE.settings["device"]["name"]
            speed, captain = jget(obj, "speed"), jget(obj, "captain")
            if role != "crew":
                err = (409, "device is a captain, not crew")
            elif not is_num(speed):
                err = (400, "speed missing")
            else:
                err = None
                DEVICE.control_command(c_valueint(speed), captain if isinstance(captain, str) else "")
                DEVICE.control_tick()
                o = {"ok": True, "name": name, "fw": FW,
                     "rssi": -58 + random.randint(-3, 3) if DEVICE.connected else 0,
                     "speed": DEVICE.fan.speed, "rpm": DEVICE.fan.rpm,
                     "running": DEVICE.fan.running}
        if err:
            self.send_error_json(*err)
        else:
            self.send_json(o)

    def h_restart(self):
        self.drain(self.content_length())
        self.send_ok()
        with DEVICE.lock:
            DEVICE.schedule_restart()

    def h_factory_reset(self):
        obj = self.read_json()
        if obj is MISSING:
            return
        c = jget(obj, "confirm")
        if not (isinstance(c, str) and c == "RESET"):
            self.send_error_json(400, "confirmation missing")
            return
        self.send_ok()
        with DEVICE.lock:
            DEVICE.schedule_restart(0.5, factory=True)

    def h_ota(self):
        n = self.content_length()
        if n == 0 or n > OTA_PARTITION_SIZE:
            self.close_connection = True
            self.send_error_json(400, "invalid image size")
            return
        remaining, first, ok = n, True, True
        while remaining > 0:
            chunk = self.rfile.read(min(4096, remaining))
            if not chunk:
                self.close_connection = True
                self.send_error_json(400, "ESP_FAIL")
                return
            if first:
                first = False
                ok = chunk[0] == 0xE9
            remaining -= len(chunk)
            if ok:
                time.sleep(len(chunk) / 300000.0)       # ~300 KB/s flash write
        if not ok:
            self.send_error_json(400, "not a firmware image")
            return
        print("mock: OTA image of %d bytes accepted" % n, flush=True)
        self.send_ok()
        with DEVICE.lock:
            DEVICE.schedule_restart()


API = {
    "/api/status": {"GET": Handler.h_status},
    "/api/settings": {"GET": Handler.h_settings_get, "PATCH": Handler.h_settings_patch,
                      "POST": Handler.h_settings_patch},
    "/api/history": {"GET": Handler.h_history},
    "/api/boost": {"POST": Handler.h_boost},
    "/api/test": {"POST": Handler.h_test},
    "/api/wifi/scan": {"GET": Handler.h_scan},
    "/api/discover": {"GET": Handler.h_discover},
    "/api/crew/command": {"POST": Handler.h_crew_command},
    "/api/restart": {"POST": Handler.h_restart},
    "/api/factory_reset": {"POST": Handler.h_factory_reset},
    "/api/ota": {"POST": Handler.h_ota},
}


def sim_loop():
    while True:
        start = time.monotonic()
        try:
            DEVICE.tick()
        except Exception as e:                      # keep the mock alive while editing
            print("mock: simulation error: %r" % e, file=sys.stderr, flush=True)
        time.sleep(max(0.0, 1.0 - (time.monotonic() - start)))


def main():
    global DEVICE, VERBOSE
    ap = argparse.ArgumentParser(description="Vent Intent web UI mock server")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--role", choices=ROLE_TOKENS, default="captain")
    ap.add_argument("--setup", action="store_true", help="fresh device, no Wi-Fi configured")
    ap.add_argument("--scenario", choices=("live", "vent", "humid", "nodata"), default="live")
    ap.add_argument("-v", "--verbose", action="store_true", help="also log status/history polls")
    a = ap.parse_args()
    VERBOSE = a.verbose

    DEVICE = Device(a.role, a.setup, a.scenario)
    threading.Thread(target=sim_loop, daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    mode = "setup" if a.setup else a.role
    print("Vent Intent mock (%s, scenario %s): http://%s:%d/" % (mode, a.scenario, a.host, a.port),
          flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
