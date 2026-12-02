#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["flights>=0.11", "rich>=13"]
# ///
"""Cheapest flight per date between any airports, in the cabin you choose, under N hours.

    busca-voo volta 2026-12-01 2026-12-31                  # shortcut: MCO -> CNF
    busca-voo cnf mco 2026-12                              # a whole month (AAAA-MM)
    busca-voo cnf mco 2026-12 --export html                # page with booking links, opened in Chrome
    busca-voo cnf mco 2026-12 --export json                # the results as JSON on stdout (scripts, Claude)
    busca-voo TPA CNF 2026-12-01 2026-12-31 --order price  # any route
    busca-voo MCO,TPA CNF 2026-12-10 2026-12-20            # several airports per side
    busca-voo CNF LIS 2027-03-01 2027-03-15 --max-hours 0  # no duration cap
    busca-voo CNF MCO 2027-01-10 --return 2027-01-20       # round trip on two exact dates
    busca-voo CNF MCO 2027-01 --return 10                  # 10-day round trips leaving any day of January
    busca-voo CNF MCO 2027-01 --adults 2 --children 1      # total price for the whole party
    busca-voo CNF MCO 2027-01 --anim noite                 # another animation: noite, aurora, or off

`fli dates` has no max-duration flag and only returns prices, so each date is searched with
SearchFlights (one Google page per date, the same cost as `fli dates`) and the cheapest
itinerary under the cap is kept, which also gives its duration, stops and airline.
A round trip costs 1 + RETURN_OPTIONS pages per date: the outbound flights (each priced as
the cheapest round trip that starts with it), then the return flights of the cheapest ones.
Dependencies come from the inline metadata above, not from `uv tool install`.
The animation goes to stderr and only shows on a terminal; the table goes to stdout.
"""

import argparse
import calendar
import json
import logging
import math
import os
import random
import re
import signal
import subprocess
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from fli.core import resolve_airports
from fli.core.parsers import ParseError
from fli.models import (
    Airport,
    FlightResult,
    FlightSearchFilters,
    FlightSegment,
    PassengerInfo,
    SeatType,
    SortBy,
    TripType,
)
from fli.search import SearchFlights
from rich import box
from rich.color import Color
from rich.console import Console, ConsoleOptions, RenderResult
from rich.live import Live
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text

try:  # the search page's own token, so "all flights of the day" keeps the cabin, return and passengers
    from fli.search._tfs import build_tfs
except ImportError:  # private in fli: if a later version moves it, that link falls back to a text search
    build_tfs = None

ALIASES = {"ida": ("CNF", "MCO"), "volta": ("MCO", "CNF")}  # shortcuts for the routes searched most
CABINS = {
    "ECONOMY": "econômica",
    "PREMIUM_ECONOMY": "premium economy",
    "BUSINESS": "executiva",
    "FIRST": "primeira classe",
}
CABIN_QUERY = {  # how Google Flights' search box names each cabin (used in the "all flights of the day" link)
    "ECONOMY": "economy",
    "PREMIUM_ECONOMY": "premium economy",
    "BUSINESS": "business class",
    "FIRST": "first class",
}
EXPORT_DIR = Path.home() / ".cache" / "busca-voo"
HTML_HEAD = (
    '<!doctype html>\n<html lang="pt-BR">\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
)
EXAMPLES = """exemplos:
  busca-voo cnf mco 2026-12                            (o mês inteiro: AAAA-MM)
  busca-voo cnf mco 2026-12 --export html              (página com links de reserva, abre no Chrome)
  busca-voo cnf mco 2026-12 --export json              (resultados em JSON, para scripts e para o Claude)
  busca-voo volta 2026-12-01 2026-12-31
  busca-voo TPA CNF 2026-12-01 2026-12-31 --order price
  busca-voo MCO,TPA CNF 2026-12-10 2026-12-20         (vários aeroportos: aparece a coluna Rota)
  busca-voo CNF LIS 2027-03-01 2027-03-15 --max-hours 0   (sem limite de duração)
  busca-voo CNF LIS 2027-03-01 --class BUSINESS        (executiva; o padrão é econômica)
  busca-voo CNF MCO 2027-01-10 --return 2027-01-20     (ida e volta: sai dia 10, volta dia 20)
  busca-voo CNF MCO 2027-01 --return 10                (ida e volta: cada dia de janeiro, volta 10 dias depois)
  busca-voo CNF MCO 2027-01 --adults 2 --children 1    (preço total para 2 adultos e 1 criança)
  busca-voo CNF MCO 2027-01 --anim noite               (outra animação: noite, aurora; off desliga)"""
KIDS_NOTE = (  # Google prices children and infants in the browser: its page often carries few rows, or none
    "com criança ou bebê o Google mostra menos voos (às vezes nenhum, sobretudo em ida e volta e em "
    "executiva) e pode faltar o mais barato: compare com uma busca só de adultos, ou só de ida"
)
WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
AIRLINES = {  # IATA code -> short name; any other carrier shows as its code
    "AD": "Azul",
    "CM": "Copa",
    "LA": "LATAM",
    "JJ": "LATAM",
    "G3": "Gol",
    "AV": "Avianca",
    "UA": "United",
    "AA": "American",
    "DL": "Delta",
    "B6": "JetBlue",
    "AM": "Aeroméxico",
    "TP": "TAP",
    "IB": "Iberia",
    "UX": "Air Europa",
    "AF": "Air France",
    "KL": "KLM",
    "LH": "Lufthansa",
    "LX": "Swiss",
    "BA": "British",
    "AZ": "ITA",
    "TK": "Turkish",
    "AC": "Air Canada",
    "AR": "Aerolíneas",
    "AT": "Royal Air Maroc",
    "AY": "Finnair",
    "CX": "Cathay Pacific",
    "EI": "Aer Lingus",
    "EK": "Emirates",
    "ET": "Ethiopian",
    "EY": "Etihad",
    "JL": "JAL",
    "LO": "LOT",
    "NH": "ANA",
    "OS": "Austrian",
    "QF": "Qantas",
    "QR": "Qatar",
    "SK": "SAS",
    "SN": "Brussels",
    "SQ": "Singapore",
    "VS": "Virgin Atlantic",
}
MAX_PAGES = 93  # Google pages per command; the library's shared limiter allows ~10 per second
RETURN_OPTIONS = 2  # on a round trip, the cheapest outbound flights whose return flights are fetched (a page each)
WORKERS = 10
BAR_WIDTH = 10

PHASES = (
    "decolando",
    "ganhando altitude",
    "consultando o Google Flights",
    "caçando as melhores poltronas",
    "comparando tarifas",
)
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Fare(NamedTuple):
    day: date
    trip: tuple[FlightResult, ...]  # the outbound flight, then the return flight on a round trip

    @property
    def price(self) -> float:
        """The whole trip for the whole party: on a round trip Google puts it on the return flight."""
        return self.trip[-1].price

    @property
    def duration(self) -> int:
        return sum(flight.duration for flight in self.trip)


# Terminal animation (stderr, terminals only): a pixel-art scene redrawn on every refresh. Each terminal cell shows
# two stacked pixels through a half block ("▀": its colour is the upper pixel, its background the lower one), and
# rich turns the RGB colours into 256 colours on terminals without truecolor. Everything moves as a function of the
# time since the start, so a slow frame never makes anything jump.
Rgb = tuple[int, int, int]
SCENE_WIDTH = 60  # pixels at most: a narrower terminal gets a narrower scene
SCENE_HEIGHT = 16  # pixels: 8 terminal rows
SPAWN_GAP = 0.45  # seconds between two date sprites, so a burst of finished dates comes in a line
TRAIL_SPEED = 18  # pixels per second the contrail streams back
TRAIL_LIFE = 1.7  # seconds a bit of contrail lasts
PLANE_SPRITE = (  # 18x7 pixels, facing right; "." is transparent
    "RR................",
    "RRR...............",
    "RRRwwwwwwwwwww....",
    ".BBKBKBKBKBKBKBCC.",
    ".rRRRRRRRRRRRRRRBB",
    "..SSSSSSSSSSSSSSS.",
    "......GGGGEEe.....",
)
STROBE, BEACON, WINGTIP, EXHAUST = (0, 0), (8, 1), (6, 6), (9, 6)  # spots on the sprite
DAY_PLANE = {
    "w": (255, 255, 255), "B": (232, 237, 246), "S": (176, 187, 210), "R": (236, 72, 92), "r": (172, 40, 66),
    "K": (50, 76, 122), "C": (118, 196, 252), "G": (148, 160, 188), "E": (224, 230, 242), "e": (40, 44, 62),
}
NIGHT_PLANE = {  # moonlit, with the cabin lights on
    "w": (150, 158, 196), "B": (104, 112, 150), "S": (62, 68, 104), "R": (150, 52, 82), "r": (100, 32, 58),
    "K": (255, 214, 120), "C": (130, 170, 240), "G": (80, 88, 122), "E": (110, 118, 156), "e": (20, 22, 36),
}
BALLOON = (".bab.", "ababa", "ababa", ".bab.", "..k..", "..c..")  # 5x6 hot-air balloon
BALLOON_COLOURS = (
    ((236, 64, 72), (255, 206, 84)),
    ((64, 132, 236), (244, 244, 252)),
    ((70, 196, 120), (255, 226, 96)),
    ((156, 92, 220), (255, 150, 200)),
    ((255, 140, 56), (60, 196, 200)),
)
STAR_WRAP = SCENE_WIDTH + 4  # stars scroll round a strip a little wider than the widest scene
STAR_LAYERS = ((1.2, 0.45), (3.0, 0.7), (6.5, 1.0))  # (pixels per second, brightness): nearer stars pass faster
STAR_COLOURS = ((255, 255, 255), (200, 220, 255), (255, 240, 200))
CITY_LIGHTS = ((255, 210, 120), (255, 160, 90), (240, 240, 255), (255, 120, 150))


def blend(a: Rgb, b: Rgb, amount: float) -> Rgb:
    """Mix two colours: amount 0 gives `a`, 1 gives `b`."""
    return (
        int(a[0] + (b[0] - a[0]) * amount),
        int(a[1] + (b[1] - a[1]) * amount),
        int(a[2] + (b[2] - a[2]) * amount),
    )


def gradient(*stops: tuple[int, Rgb]) -> list[Rgb]:
    """One colour per pixel row, blended between (row, colour) stops; the last stop is the bottom row."""
    colours = []
    for y in range(SCENE_HEIGHT):
        (y0, c0), (y1, c1) = next((a, b) for a, b in zip(stops, stops[1:]) if y <= b[0])
        colours.append(blend(c0, c1, max(0.0, (y - y0) / (y1 - y0))))
    return colours


def noise(n: int) -> int:
    """A repeatable pseudo-random 32-bit number for an integer."""
    n = (n * 2654435761) & 0xFFFFFFFF
    return ((n ^ (n >> 15)) * 2246822519) & 0xFFFFFFFF


@lru_cache(maxsize=8192)
def cell_style(top: Rgb, bottom: Rgb) -> Style:
    return Style(color=Color.from_rgb(*top), bgcolor=Color.from_rgb(*bottom))


class Canvas:
    """A grid of RGB pixels, painted back to front."""

    def __init__(self, width: int) -> None:
        self.width = width
        self.pixels: list[list[Rgb]] = []

    def sky(self, colours: list[Rgb]) -> None:
        """The background: one colour per row."""
        self.pixels = [[colour] * self.width for colour in colours]

    def dot(self, x: float, y: float, colour: Rgb, alpha: float = 1.0) -> None:
        x, y = math.floor(x), math.floor(y)  # floor, not int(): int(-0.5) is 0
        if 0 <= x < self.width and 0 <= y < SCENE_HEIGHT and alpha > 0.01:
            self.pixels[y][x] = colour if alpha >= 1 else blend(self.pixels[y][x], colour, alpha)

    def soft_dot(self, x: float, y: float, colour: Rgb, alpha: float) -> None:
        """A dot at a fractional row, shared between the two rows it falls on."""
        below = y - math.floor(y)
        self.dot(x, y, colour, alpha * (1 - below))
        self.dot(x, y + 1, colour, alpha * below)

    def disc(self, cx: float, cy: float, radius: float, colour: Rgb, alpha: float = 1.0, soft: bool = False) -> None:
        """A filled circle; a soft one fades out from its centre (glows and halos)."""
        for y in range(math.floor(cy - radius), math.ceil(cy + radius) + 1):
            for x in range(math.floor(cx - radius), math.ceil(cx + radius) + 1):
                d = math.hypot(x + 0.5 - cx, y + 0.5 - cy) / radius
                if d < 1:
                    self.dot(x, y, colour, alpha * (1 - d) ** 2 if soft else alpha)

    def sprite(self, x: int, y: int, rows: tuple[str, ...], palette: dict[str, Rgb]) -> None:
        for dy, row in enumerate(rows):
            for dx, key in enumerate(row):
                if key != ".":
                    self.dot(x + dx, y + dy, palette[key])

    def segments(self) -> RenderResult:
        for y in range(0, SCENE_HEIGHT, 2):
            for (top, bottom), run in groupby(zip(self.pixels[y], self.pixels[y + 1])):
                yield Segment("▀" * sum(1 for _ in run), cell_style(top, bottom))
            yield Segment.line()


def bank(
    canvas: Canvas,
    shift: float,
    scale: float,
    base: float,
    height: float,
    colours: tuple[Rgb, Rgb, Rgb],
    shape: str = "rolling",
    bottom: int = SCENE_HEIGHT,
    crest: float = SCENE_HEIGHT,
    alpha: float = 1.0,
) -> None:
    """Clouds or mountains, `shift` pixels scrolled to the left: each column rises up to `height` above row `base`
    and is filled down to row `bottom`. colours: the top edge (only where it rises above row `crest`: snow on the
    peaks), the body and the foot."""
    edge, body, foot = colours
    for x in range(canvas.width):
        s = (x + shift) / scale
        if shape == "puffy":
            wave = 0.65 * abs(math.sin(s)) + 0.35 * abs(math.sin(1.9 * s + 0.7))
        elif shape == "peaks":
            wave = 0.6 * (1 - abs(s % 2 - 1)) + 0.4 * (1 - abs((1.7 * s + 0.3) % 2 - 1))
        elif shape == "patchy":  # separate clouds, with sky between them
            wave = max(0.0, math.sin(s) + 0.5 * math.sin(2.1 * s + 1.3) - 0.6) / 0.9
        else:
            wave = 0.5 + 0.35 * math.sin(s) + 0.15 * math.sin(2.3 * s + 1)
        top = round(base - height * wave)
        for y in range(max(top, 0), bottom):
            colour = edge if y == top and top < crest else blend(body, foot, min(1.0, (y - top) / 4))
            canvas.dot(x, y, colour, alpha)


def make_stars(rng: random.Random, count: int, rows: int) -> list[tuple[float, float, int, float, Rgb]]:
    """(x, y, layer, twinkle phase, colour) for each star."""
    return [
        (rng.uniform(0, STAR_WRAP), rng.uniform(0, rows), rng.choice((0, 0, 0, 1, 1, 2)), rng.uniform(0, 7),
         rng.choice(STAR_COLOURS))
        for _ in range(count)
    ]


def draw_stars(canvas: Canvas, stars: list, t: float, pace: float = 1.0) -> None:
    for x, y, layer, phase, colour in stars:
        speed, brightness = STAR_LAYERS[layer]
        canvas.dot((x - t * speed * pace) % STAR_WRAP, y, colour, brightness * (0.6 + 0.4 * math.sin(t * 2.6 + phase)))


class Scene:
    """What every scene shares: the plane with its contrail and blinking lights, and one sprite per date done."""

    palette = DAY_PLANE
    night = False  # glowing lights
    trail: tuple[Rgb, float] = ((255, 255, 255), 0.85)  # contrail colour and opacity

    def __init__(self) -> None:
        self.rng = random.Random(7)
        self.flyers: list[list[float]] = []  # the date sprites on screen, each from its launch time on
        self.seen = self.queued = self.launched = 0
        self.last_launch = -SPAWN_GAP

    def launch(self, t: float, done: int) -> bool:
        """Whether a date sprite starts now: one per date done, at most one every SPAWN_GAP seconds."""
        self.queued += done - self.seen
        self.seen = done
        if self.queued and t - self.last_launch >= SPAWN_GAP:
            self.queued -= 1
            self.launched += 1
            self.last_launch = t
            return True
        return False

    @staticmethod
    def plane_x(width: int, t: float) -> float:
        return width * 0.22 + 1.5 * math.sin(t * 0.7)  # drifts a little back and forth

    @staticmethod
    def plane_y(t: float) -> float:
        return 3.5 + 0.5 * math.sin(t * 2.4)  # the sprite rounds it: a one-pixel bob

    def fly(self, canvas: Canvas, t: float) -> None:
        """The contrail, then the plane and its lights."""
        colour, opacity = self.trail
        for step in range(1, int(TRAIL_SPEED * TRAIL_LIFE)):
            age = step / TRAIL_SPEED  # one puff per pixel travelled, however fast the frames come
            x = self.plane_x(canvas.width, t - age) + EXHAUST[0] - step
            y = self.plane_y(t - age) + EXHAUST[1]
            fade = opacity * (1 - age / TRAIL_LIFE) ** 1.5
            canvas.soft_dot(x, y, colour, fade)
            canvas.soft_dot(x, y - 1, colour, fade * min(0.5, age))  # it spreads as it ages
        x, y = math.floor(self.plane_x(canvas.width, t)), round(self.plane_y(t))
        canvas.sprite(x, y, PLANE_SPRITE, self.palette)
        beat = t % 1.2
        self.light(canvas, x + BEACON[0], y + BEACON[1], (255, 60, 60), beat < 0.15)
        self.light(canvas, x + WINGTIP[0], y + WINGTIP[1], (60, 255, 120), 0.6 <= beat < 0.75)
        self.light(canvas, x + STROBE[0], y + STROBE[1], (255, 255, 255), 0.3 <= beat < 0.35 or 0.42 <= beat < 0.47)

    def light(self, canvas: Canvas, x: int, y: int, colour: Rgb, on: bool) -> None:
        if on:
            if self.night:
                canvas.disc(x + 0.5, y + 0.5, 2.5, colour, 0.55, soft=True)
            canvas.dot(x, y, colour)


class Sunset(Scene):
    """The default: flying into the sunset above the clouds; each date done lets a hot-air balloon drift by."""

    SKY = gradient((0, (30, 62, 156)), (8, (96, 140, 222)), (12, (240, 170, 146)), (15, (250, 132, 124)))

    def draw(self, canvas: Canvas, t: float, done: int) -> None:
        w = canvas.width
        canvas.sky(self.SKY)
        sun_x, sun_y = w * 0.8, 9.0
        canvas.disc(sun_x, sun_y, 9, (255, 186, 110), 0.75, soft=True)
        canvas.disc(sun_x, sun_y, 2.6, (255, 236, 160))
        shine = 0.55 * (0.5 + 0.5 * math.sin(t * 3))
        for d in (3, 4, 5):  # rays, pulsing
            for dx, dy in ((d, 0), (-d, 0), (0, -d)):
                canvas.dot(sun_x + dx, sun_y + dy, (255, 244, 200), shine * (1 - (d - 3) / 3))
        bank(canvas, t * 5, 5, 10, 2, ((255, 206, 204), (238, 164, 186), (238, 164, 186)), "patchy", 10, alpha=0.8)
        bank(canvas, t * 8, 7, 13.2, 2.2, ((252, 196, 206), (222, 158, 192), (200, 140, 186)))
        if self.launch(t, done):  # three lanes, so a line of balloons doesn't pile up
            height = 0.5 + 2.4 * (self.launched % 3) + self.rng.uniform(-0.4, 0.4)
            self.flyers.append([t, height, self.rng.uniform(9, 11), self.launched])
        for t0, height, speed, n in self.flyers:
            age = t - t0
            a, b = BALLOON_COLOURS[int(n) % len(BALLOON_COLOURS)]
            palette = {"a": a, "b": b, "k": (96, 70, 64), "c": (150, 96, 58)}
            canvas.sprite(math.floor(w + 1 - speed * age), round(height + 0.8 * math.sin(age * 1.8)), BALLOON, palette)
        self.flyers = [f for f in self.flyers if w + 1 - f[2] * (t - f[0]) > -6]
        bank(canvas, t * 22, 5, 16.2, 4, ((255, 248, 242), (250, 222, 230), (232, 192, 214)), "puffy")
        self.fly(canvas, t)


class Night(Scene):
    """A night flight under the stars and a crescent moon, above a city; each date done is a shooting star."""

    SKY = gradient((0, (6, 8, 28)), (10, (22, 24, 64)), (15, (64, 42, 88)))
    MOON = (250, 244, 220)
    palette, night, trail = NIGHT_PLANE, True, ((190, 200, 255), 0.4)

    def __init__(self) -> None:
        super().__init__()
        self.stars = make_stars(random.Random(11), 46, 12)

    def draw(self, canvas: Canvas, t: float, done: int) -> None:
        w = canvas.width
        canvas.sky(self.SKY)
        draw_stars(canvas, self.stars, t)
        mx, my = w * 0.8, 3.8
        canvas.disc(mx, my, 7, (170, 190, 255), 0.35, soft=True)
        for y in range(8):  # the moon's disc minus a shifted one: a crescent
            for x in range(math.floor(mx) - 3, math.floor(mx) + 4):
                if math.hypot(x + 0.5 - mx, y + 0.5 - my) < 2.8 and math.hypot(x - 0.8 - mx, y + 1.1 - my) > 2.4:
                    canvas.dot(x, y, self.MOON)
        if self.launch(t, done):
            self.flyers.append([t, self.rng.uniform(w * 0.4, w + 8), self.rng.uniform(-1, 3)])
        for t0, x0, y0 in self.flyers:
            age = t - t0
            fade = min(1.0, 1.5 * (1 - age))
            for i in range(10):  # the head, then its tail
                x, y = x0 - 50 * age + i, y0 + 17 * age - i / 3
                canvas.dot(x, y, blend((255, 255, 255), (130, 180, 255), i / 10), fade * (1 - i / 10))
        self.flyers = [f for f in self.flyers if t - f[0] < 1]
        for x in range(w):  # the city: a warm haze over a skyline with lit windows
            canvas.dot(x, 11, (150, 80, 100), 0.08)
            canvas.dot(x, 12, (150, 80, 100), 0.16)
            k = math.floor(x + t * 6)
            lot = noise(k // 4)
            for y in range(SCENE_HEIGHT - (0 if lot % 6 == 0 else 1 + lot % 4), SCENE_HEIGHT):
                window = noise(k * 16 + y)
                if window % 3:
                    canvas.dot(x, y, (18, 16, 38))
                else:
                    glow = 0.7 + 0.3 * math.sin(t * 4 + window % 11)
                    canvas.dot(x, y, CITY_LIGHTS[(window >> 4) % len(CITY_LIGHTS)], glow)
        bank(canvas, t * 11, 6, 11, 3, ((116, 124, 176), (50, 54, 98), (42, 44, 84)), "patchy", 11, alpha=0.95)
        self.fly(canvas, t)


class Aurora(Scene):
    """Northern lights over snowy mountains; each date done sends a paper lantern up."""

    SKY = gradient((0, (4, 8, 26)), (10, (10, 30, 56)), (15, (22, 48, 78)))
    palette, night, trail = NIGHT_PLANE, True, ((200, 236, 255), 0.35)

    def __init__(self) -> None:
        super().__init__()
        self.stars = make_stars(random.Random(5), 30, 9)

    def draw(self, canvas: Canvas, t: float, done: int) -> None:
        w = canvas.width
        canvas.sky(self.SKY)
        draw_stars(canvas, self.stars, t, pace=0.5)
        for x in range(w):  # folded curtains of light, green at the hem and violet on top, with rays
            xs = x + t * 2
            fold = math.sin(xs * 0.19 + 1.7 * math.sin(t * 0.6 + xs * 0.045))
            strength = max(0.0, 0.3 + 0.7 * fold) * (0.75 + 0.25 * math.sin(xs * 1.3 + t * 2))
            hem = 7.5 + 1.5 * math.sin(xs * 0.09 + t * 0.5)
            height = 3.5 + 3 * strength
            for y in range(max(0, math.floor(hem - height)), math.floor(hem) + 1):
                rise = min(1.0, (hem - y) / height)
                canvas.dot(x, y, blend((80, 255, 160), (186, 90, 255), rise**1.3), strength * (0.95 - 0.6 * rise))
        bank(canvas, t * 3, 7, 14, 6.5, ((220, 230, 250), (52, 68, 110), (40, 54, 92)), "peaks", crest=10)
        if self.launch(t, done):
            self.flyers.append([t, self.rng.uniform(w * 0.3, w)])
        for t0, x0 in self.flyers:
            age = t - t0
            x, y = x0 - 5 * age, 13 - 2.6 * age
            canvas.disc(x + 0.5, y + 1, 2.6, (255, 150, 70), 0.5, soft=True)
            canvas.dot(x, y, (255, 226, 150))
            canvas.dot(x, y + 1, (255, 140, 60))
        self.flyers = [f for f in self.flyers if 13 - 2.6 * (t - f[0]) > -3]
        bank(canvas, t * 10, 4, 16, 3, ((110, 126, 166), (22, 30, 56), (16, 22, 44)), "peaks", crest=13.5)
        self.fly(canvas, t)


SCENES = {"aviao": Sunset, "noite": Night, "aurora": Aurora}


class FlyingPlane:
    """Live renderable: an animated scene (none with --anim off) over a status line, while the search runs."""

    def __init__(self, route: str, total: int, scene: str = "aviao") -> None:
        self.route = route
        self.total = total
        self.done = 0
        self.scene = SCENES[scene]() if scene in SCENES else None
        self.started = time.monotonic()

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        elapsed = time.monotonic() - self.started
        if self.scene and console.color_system and not console.no_color:  # without colours it is just blocks
            canvas = Canvas(min(options.max_width, SCENE_WIDTH))
            self.scene.draw(canvas, elapsed, self.done)
            yield from canvas.segments()

        spinner = SPINNER[int(elapsed * 12) % len(SPINNER)]
        phase = f"{PHASES[int(elapsed / 1.2) % len(PHASES)]}… "
        counters = f"{self.done}/{self.total} · {self.route} · {elapsed:.1f}s"
        parts = [(f" {spinner} ", "yellow"), (phase, "cyan"), (counters, "dim")]
        if 3 + len(phase) + len(counters) > options.max_width:  # a narrow terminal loses the phrase first
            del parts[1]
        yield Text.assemble(*parts, no_wrap=True, overflow="ellipsis")  # never wraps: the live area keeps its height


def parse_period(text: str) -> tuple[date, date]:
    """`AAAA-MM-DD` is one day, `AAAA-MM` is the whole month; returns its first and last day."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}", text):
            first = date.fromisoformat(f"{text}-01")
            return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])
        day = date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"data inválida '{text}', use AAAA-MM-DD ou AAAA-MM (mês inteiro)") from None
    return day, day


def airports(text: str) -> list[Airport]:
    try:
        return resolve_airports(text)
    except ParseError:
        raise ValueError(f"aeroporto inválido '{text}' (ache o código com: fli airports <cidade>)") from None


def parse_trip(words: list[str]) -> tuple[list[Airport], list[Airport], date, date]:
    """`ida|volta INICIO [FIM]` or `ORIGEM DESTINO INICIO [FIM]`; each date is a day or a whole month."""
    shortcut = ALIASES.get(words[0])
    route, dates = (shortcut, words[1:]) if shortcut else (words[:2], words[2:])
    if len(route) != 2 or not 1 <= len(dates) <= 2:
        raise ValueError("use: ida|volta INICIO [FIM]  ou  ORIGEM DESTINO INICIO [FIM]")
    periods = [parse_period(text) for text in dates]
    origins, destinations = airports(route[0]), airports(route[1])
    if set(origins) & set(destinations):
        raise ValueError("origem e destino não podem ter o mesmo aeroporto")
    return origins, destinations, min(start for start, _ in periods), max(end for _, end in periods)


def parse_return(text: str) -> int | date:
    """`--return`: the return date (AAAA-MM-DD), or how many days after each departure."""
    if text.isdigit() and 0 < int(text) <= 365:
        return int(text)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"volta inválida '{text}': use a data (AAAA-MM-DD) ou os dias depois da ida (ex.: 10)"
        ) from None


def parse_party(adults: int, children: int, infants: int) -> PassengerInfo:
    """Google Flights' limits: at least 1 adult, at most 9 travellers, one lap infant per adult."""
    if adults < 1 or children < 0 or infants < 0:
        raise ValueError("passageiros: pelo menos 1 adulto, e nenhum número negativo")
    if adults + children + infants > 9:
        raise ValueError("passageiros: no máximo 9 por busca (limite do Google Flights)")
    if infants > adults:
        raise ValueError("passageiros: cada bebê de colo precisa de um adulto")
    return PassengerInfo(adults=adults, children=children, infants_on_lap=infants)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="busca-voo",
        usage="%(prog)s (ida | volta | ORIGEM DESTINO) INICIO [FIM] [opções]",
        description="Voo mais barato por data entre quaisquer aeroportos, na classe escolhida e abaixo de N horas.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "words",
        nargs="+",
        metavar="ROTA DATAS",
        help="ida = CNF→MCO, volta = MCO→CNF, ou ORIGEM DESTINO (códigos IATA; vários por lado "
        "separados por vírgula: MCO,TPA); depois INICIO [FIM] (AAAA-MM-DD, ou AAAA-MM para o mês inteiro)",
    )
    parser.add_argument(
        "--class",
        dest="cabin",
        type=str.upper,
        choices=list(CABINS),
        default="ECONOMY",
        help="classe (padrão: ECONOMY)",
    )
    parser.add_argument(
        "--max-hours",
        type=float,
        default=16,
        help="duração total máxima, exclusive; 0 = sem limite (padrão: 16)",
    )
    parser.add_argument(
        "--return",
        dest="back",
        type=parse_return,
        metavar="VOLTA",
        help="ida e volta: a data da volta (AAAA-MM-DD) ou quantos dias depois de cada ida (ex.: 10)",
    )
    parser.add_argument("--adults", type=int, default=1, metavar="N", help="adultos (padrão: 1)")
    parser.add_argument(
        "--children", type=int, default=0, metavar="N", help="crianças de 2 a 11 anos (padrão: 0)"
    )
    parser.add_argument(
        "--infants", type=int, default=0, metavar="N", help="bebês de colo, menores de 2 anos (padrão: 0)"
    )
    parser.add_argument("--currency", default="USD", help="código da moeda (padrão: USD)")
    parser.add_argument(
        "--order", choices=("date", "price"), default="date", help="ordenação (padrão: date)"
    )
    parser.add_argument(
        "--export",
        choices=EXPORT_FORMATS,
        help="html = página com o link de reserva do Google Flights em cada data, aberta no "
        "navegador; json = imprime os resultados em JSON, sem tabela (para scripts e para o Claude)",
    )
    parser.add_argument(
        "--anim",
        choices=(*SCENES, "off"),
        default="aviao",
        help="animação no terminal durante a busca: aviao (pôr do sol), noite, aurora, ou off "
        "(só a linha de progresso) (padrão: aviao)",
    )
    args = parser.parse_args()
    try:
        args.origins, args.destinations, args.first, args.last = parse_trip(args.words)
        args.party = parse_party(args.adults, args.children, args.infants)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def codes(airport_list: list[Airport]) -> str:
    return ",".join(airport.name.lstrip("_") for airport in airport_list)


def endpoints(flight: FlightResult) -> tuple[str, str]:
    """Airports the itinerary really leaves from and lands at (they differ when a side has several)."""
    return (
        flight.legs[0].departure_airport.name.lstrip("_"),
        flight.legs[-1].arrival_airport.name.lstrip("_"),
    )


def limit_text(args: argparse.Namespace) -> str:
    return f"abaixo de {args.max_hours:g}h" if args.max_hours else "sem limite de duração"


def travelers(party: PassengerInfo) -> int:
    return party.adults + party.children + party.infants_on_lap


def party_text(party: PassengerInfo) -> str:
    """'1 adulto', '2 adultos e 1 criança', '2 adultos, 1 criança e 1 bebê'."""
    counts = ((party.adults, "adulto"), (party.children, "criança"), (party.infants_on_lap, "bebê"))
    parts = [f"{n} {word}{'s' if n > 1 else ''}" for n, word in counts if n]
    return " e ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 1 else parts[0]


def return_day(day: date, args: argparse.Namespace) -> date | None:
    """When the round trip leaving on `day` comes back (None on a one-way search)."""
    return day + timedelta(args.back) if isinstance(args.back, int) else args.back


def date_range(args: argparse.Namespace) -> list[date]:
    """Every departure date from first to last, skipping past ones and, on a round trip, those after its return."""
    days = [args.first + timedelta(n) for n in range((args.last - args.first).days + 1)]
    days = [day for day in days if day >= date.today()]
    if not days:
        sys.exit("erro: todas as datas já passaram")
    if isinstance(args.back, date):
        days = [day for day in days if day <= args.back]
        if not days:
            sys.exit(f"erro: a volta ({args.back}) é antes de todas as datas de ida")
    pages = 1 + RETURN_OPTIONS if args.back else 1
    if len(days) > MAX_PAGES // pages:
        cost = f"em ida e volta cada data são {pages} buscas" if args.back else "cada data é uma busca"
        sys.exit(
            f"erro: {len(days)} datas passa do limite de {MAX_PAGES // pages} "
            f"({cost} no Google); reduza o intervalo"
        )
    return days


def search_filters(day: date, args: argparse.Namespace) -> FlightSearchFilters:
    """The Google Flights search for `day`: its outbound flights and, on a round trip, the way back."""
    legs = [(args.origins, args.destinations, day)]
    if back := return_day(day, args):
        legs.append((args.destinations, args.origins, back))
    return FlightSearchFilters(
        trip_type=TripType.ROUND_TRIP if back else TripType.ONE_WAY,
        passenger_info=args.party,
        flight_segments=[
            FlightSegment(
                departure_airport=[[airport, 0] for airport in leaving],
                arrival_airport=[[airport, 0] for airport in arriving],
                travel_date=when.isoformat(),
            )
            for leaving, arriving, when in legs
        ],
        seat_type=SeatType[args.cabin],
        max_duration=int(args.max_hours * 60) - 1 if args.max_hours else None,  # strictly under, each way
        sort_by=SortBy.CHEAPEST,  # a round trip fetches the return flights of the first RETURN_OPTIONS
    )


def cheapest_trip(day: date, args: argparse.Namespace) -> Fare | None:
    """Cheapest trip leaving on `day` within the duration cap each way (ties: the shortest)."""
    results = SearchFlights().search(search_filters(day, args), currency=args.currency, top_n=RETURN_OPTIONS)
    trips = (result if isinstance(result, tuple) else (result,) for result in results or [])
    fares = [Fare(day, trip) for trip in trips if trip[-1].price and all(flight.legs for flight in trip)]
    return min(fares, key=lambda fare: (fare.price, fare.duration), default=None)


def sweep(
    days: list[date], args: argparse.Namespace, plane: FlyingPlane
) -> tuple[list[Fare], dict[date, BaseException]]:
    """Search every date in parallel; a date that errors is reported, not fatal."""
    fares: list[Fare] = []
    failed: dict[date, BaseException] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(cheapest_trip, day, args): day for day in days}
        for future in as_completed(futures):
            day = futures[future]
            plane.done += 1
            if (error := future.exception()) is not None:
                failed[day] = error
            elif (fare := future.result()) is not None:
                fares.append(fare)
    return fares, failed


def cancel(live: Live, console: Console) -> None:
    """Ctrl-C handler: worker threads would keep the process alive until the whole sweep
    ends (even after sys.exit), so stop the animation and leave right away."""
    live.stop()
    console.print("cancelado")
    os._exit(130)


def money(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def duration_text(minutes: int) -> str:
    return f"{minutes // 60}h{minutes % 60:02d}"


def stops_text(flight: FlightResult) -> str:
    if not flight.stops:
        return "direto"
    via = ", ".join(leg.arrival_airport.name.lstrip("_") for leg in flight.legs[:-1])
    return f"{flight.stops} · {via}"


def airline_names(flight: FlightResult) -> list[str]:
    """Carriers in flight order, once each: ['Copa'], or ['United', 'Copa'] on a mixed itinerary."""
    codes_in_order = (leg.airline.name.lstrip("_") for leg in flight.legs)
    return list(dict.fromkeys(AIRLINES.get(code, code) for code in codes_in_order))


def airlines_text(flight: FlightResult) -> str:
    return " + ".join(airline_names(flight))


def weekday_text(day: date) -> Text:
    return Text(WEEKDAYS[day.weekday()], style="cyan" if day.weekday() >= 5 else "")


def render_table(
    fares: list[Fare], total_days: int, args: argparse.Namespace, elapsed: float, width: int
) -> Table:
    several = len(args.origins) > 1 or len(args.destinations) > 1
    group = travelers(args.party) > 1
    show_bar = width >= 100  # decoration only: dropped before rich has to wrap real columns
    low = min(f.price for f in fares)
    high = max(f.price for f in fares)

    def price_style(price: float) -> str:
        if price == low:
            return "bold green"
        position = (price - low) / (high - low)  # high > low here
        return "green" if position < 1 / 3 else "yellow" if position < 2 / 3 else "red"

    title = [f"{codes(args.origins)} → {codes(args.destinations)}", CABINS[args.cabin], limit_text(args)]
    if args.back:
        title.insert(1, "ida e volta")
    if group:
        title.append(party_text(args.party))
    table = Table(
        box=box.ROUNDED,
        title=" · ".join(title),
        title_style="bold",
        caption=f"{len(fares)} de {total_days} datas · menor {money(low)} {args.currency.upper()} · {elapsed:.1f}s",
        caption_style="dim",
    )
    for name in ("Ida", "Volta") if args.back else ("Data", "Dia"):
        table.add_column(name)
    if several:
        table.add_column("Rota")
    table.add_column("Total" if args.back or group else "Preço", justify="right")
    if show_bar:
        table.add_column("")
    table.add_column("Duração", justify="right")
    table.add_column("Escalas")
    table.add_column("Companhia")
    for fare in fares:
        style = price_style(fare.price)
        if args.back:  # one column per direction, each with its weekday
            days = (fare.day, return_day(fare.day, args))
            cells = [Text.assemble(f"{day:%Y-%m-%d} ", weekday_text(day)) for day in days]
        else:
            cells = [f"{fare.day:%Y-%m-%d}", weekday_text(fare.day)]
        if several:
            cells.append(" / ".join("→".join(endpoints(flight)) for flight in fare.trip))
        cells.append(Text(money(fare.price), style=style))
        if show_bar:
            cells.append(Text("█" * max(1, round(BAR_WIDTH * fare.price / high)), style=style))
        cells += [  # outbound / return
            " / ".join(duration_text(flight.duration) for flight in fare.trip),
            " / ".join(stops_text(flight) for flight in fare.trip),
            " / ".join(dict.fromkeys(airlines_text(flight) for flight in fare.trip)),  # once if both agree
        ]
        table.add_row(*cells)
    return table


def leg_data(flight: FlightResult) -> dict:
    """One direction of a trip: duration, stops, airlines, flight numbers and times."""
    departure, arrival = endpoints(flight)
    leaves, lands = flight.legs[0].departure_datetime, flight.legs[-1].arrival_datetime
    return {
        "duration": flight.duration,
        "stops": flight.stops,
        "via": [leg.arrival_airport.name.lstrip("_") for leg in flight.legs[:-1]],
        "airlines": airline_names(flight),
        "flights": [f"{leg.airline.name.lstrip('_')} {leg.flight_number}" for leg in flight.legs],
        "from": departure,
        "to": arrival,
        "dep": leaves.strftime("%H:%M"),
        "arr": lands.strftime("%H:%M"),
        "arr_plus": (lands.date() - leaves.date()).days,
    }


def search_url(fare: Fare, args: argparse.Namespace) -> str:
    """Google Flights' results page for that date (and its return), in the same cabin and for the same party."""
    currency = args.currency.upper()
    if build_tfs:
        return f"https://www.google.com/travel/flights?tfs={build_tfs(search_filters(fare.day, args))}&curr={currency}"
    departure, arrival = endpoints(fare.trip[0])
    back = return_day(fare.day, args)
    search = f"Flights from {departure} to {arrival} on {fare.day} {f'through {back}' if back else 'one way'}"
    return f"https://www.google.com/travel/flights?q={quote(f'{search} {CABIN_QUERY[args.cabin]}')}&curr={currency}"


def fare_row(fare: Fare, client: SearchFlights, args: argparse.Namespace, links: bool = True) -> dict:
    """One date as the HTML page and the JSON output need it; `links` adds the Google Flights URLs to book it."""
    row = {
        "date": fare.day.isoformat(),
        "weekday": WEEKDAYS[fare.day.weekday()],
        "price": round(fare.price),
        **leg_data(fare.trip[0]),
    }
    if back := return_day(fare.day, args):
        row["return"] = {"date": back.isoformat(), "weekday": WEEKDAYS[back.weekday()], **leg_data(fare.trip[1])}
    if links:
        row["booking_url"] = client.build_flight_booking_url(
            fare.trip,
            currency=args.currency,
            seat_type=SeatType[args.cabin],
            passenger_info=args.party,
        )
        row["search_url"] = search_url(fare, args)
    return row


def results_data(
    fares: list[Fare], days: list[date], failed: dict[date, BaseException], args: argparse.Namespace, compact: bool
) -> dict:
    """The results as plain data; each price is the whole trip for the whole party. The HTML page gets a booking
    link on every date; the compact form (JSON output, read by scripts and by Claude) leaves the links off the
    list and keeps them on the 5 cheapest only."""
    client = SearchFlights()
    party = args.party
    data = {
        "origins": [a.name.lstrip("_") for a in args.origins],
        "destinations": [a.name.lstrip("_") for a in args.destinations],
        "trip": "ida e volta" if args.back else "só ida",
        "cabin": CABINS[args.cabin],
        "limit": limit_text(args),
        "party": party_text(party),
        "passengers": {"adults": party.adults, "children": party.children, "infants": party.infants_on_lap},
        "currency": args.currency.upper(),
        "generated": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "first": days[0].isoformat(),
        "last": days[-1].isoformat(),
        "total_days": len(days),
        "failed": [day.isoformat() for day in sorted(failed)],
        "fares": [fare_row(fare, client, args, links=not compact) for fare in sorted(fares, key=lambda f: f.day)],
    }
    if compact:
        cheapest = sorted(fares, key=lambda f: (f.price, f.duration, f.day))[:5]
        data["cheapest"] = [fare_row(fare, client, args) for fare in cheapest]
    return data


def open_page(path: Path) -> None:
    """Open a page in Chrome when this is a Mac that has it, else in the default browser."""
    if sys.platform == "darwin" and not subprocess.run(
        ["open", "-a", "Google Chrome", str(path)], stderr=subprocess.DEVNULL
    ).returncode:
        return
    webbrowser.open(path.as_uri())


def export_html(
    fares: list[Fare], days: list[date], failed: dict[date, BaseException], args: argparse.Namespace
) -> Path:
    """Write the results as one self-contained page and open it in the browser."""
    data = results_data(fares, days, failed, args, compact=False)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    tags = [args.cabin.lower()]
    if args.back:
        tags.append(f"volta-{args.back}")  # volta-10 (days) or volta-2027-01-20
    if travelers(args.party) > 1:  # 2a1c0b: adults, children, lap infants
        tags.append(f"{args.party.adults}a{args.party.children}c{args.party.infants_on_lap}b")
    name = f"{codes(args.origins)}-{codes(args.destinations)}_{days[0]}_{days[-1]}_{'_'.join(tags)}.html"
    path = EXPORT_DIR / name.replace(",", "+")
    path.write_text(HTML_HEAD + HTML_TEMPLATE.replace("__DATA__", payload), encoding="utf-8")
    open_page(path)
    return path


EXPORT_FORMATS = ("html", "json")


def fli_command(fare: Fare, args: argparse.Namespace) -> str:
    """The `fli flights` command that lists every flight of that date (and return), for a closer look."""
    departure, arrival = endpoints(fare.trip[0])
    options = {
        "--return": return_day(fare.day, args),
        "--passengers": args.party.adults if args.party.adults > 1 else None,
        "--children": args.party.children or None,
        "--infants-on-lap": args.party.infants_on_lap or None,
    }
    extra = "".join(f" {flag} {value}" for flag, value in options.items() if value)
    return f"fli flights {departure} {arrival} {fare.day} --class {args.cabin}{extra}"


def main() -> None:
    args = parse_args()
    route = f"{codes(args.origins)} → {codes(args.destinations)}"
    days = date_range(args)
    out, err = Console(), Console(stderr=True)
    kids = args.party.children + args.party.infants_on_lap > 0
    logging.getLogger("fli.search.flights").setLevel(logging.ERROR)  # its per-date warning: KIDS_NOTE once instead

    started = time.monotonic()
    plane = FlyingPlane(route, len(days), args.anim)
    with Live(plane, console=err, transient=True, refresh_per_second=20) as live:
        signal.signal(signal.SIGINT, lambda *_: cancel(live, err))
        fares, failed = sweep(days, args, plane)
    elapsed = time.monotonic() - started

    if not fares:
        if failed:
            sys.exit(f"erro: {len(failed)} datas falharam, por exemplo: {next(iter(failed.values()))}")
        sys.exit(f"{route}: nenhum voo {limit_text(args)} nessas datas" + (f"; {KIDS_NOTE}" if kids else ""))

    if args.export == "json":  # data only on stdout: no table, no extra lines
        print(json.dumps(results_data(fares, days, failed, args, compact=True), ensure_ascii=False, indent=1))
        return

    fares.sort(key=lambda f: (f.price, f.day) if args.order == "price" else f.day)
    out.print(render_table(fares, len(days), args, elapsed, out.width))

    best = min(fares, key=lambda f: (f.price, f.day))
    out.print(f"detalhes: {fli_command(best, args)}", style="dim", highlight=False)
    if kids:
        out.print(KIDS_NOTE, style="yellow", highlight=False)
    if failed:
        names = ", ".join(f"{day:%Y-%m-%d}" for day in sorted(failed))
        out.print(f"sem resposta do Google em {names}: rode de novo", style="yellow", highlight=False)
    if args.export == "html":
        out.print(f"html: {export_html(fares, days, failed, args)}", style="dim", highlight=False)


# Page written by --export html (design "Calendário"); __DATA__ becomes the results as JSON.
HTML_TEMPLATE = r"""<title>Busca Voo Calendário</title>
<style>
/* Concept: the month at a glance. Every day is a button whose colour is its price (teal-green cheap -> amber -> coral dear),
   the picked day opens a boarding-style detail card with the one filled button on the page: Reservar. */
:root{
  --bg:#eef2f5; --panel:#ffffff; --ink:#10202b; --muted:#56687a; --line:#dbe3ea; --line2:#c4d0da;
  --accent:#0b63ce; --accent-ink:#ffffff; --accent-soft:#e3effd;
  --sat:58%; --lum:88%; --cell-line:62%; --cell-ink:#10202b; --off:#e6ecf1;
  --sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
  color-scheme:light;
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --bg:#0c1319; --panel:#141d25; --ink:#e5edf3; --muted:#92a4b4; --line:#223039; --line2:#30424f;
  --accent:#6fb0ff; --accent-ink:#06121f; --accent-soft:#12283f;
  --sat:42%; --lum:21%; --cell-line:42%; --cell-ink:#eaf1f6; --off:#10181f;
  color-scheme:dark;
}}
:root[data-theme="dark"]{
  --bg:#0c1319; --panel:#141d25; --ink:#e5edf3; --muted:#92a4b4; --line:#223039; --line2:#30424f;
  --accent:#6fb0ff; --accent-ink:#06121f; --accent-soft:#12283f;
  --sat:42%; --lum:21%; --cell-line:42%; --cell-ink:#eaf1f6; --off:#10181f;
  color-scheme:dark;
}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 var(--sans);-webkit-font-smoothing:antialiased}
.wrap{max-width:1100px;margin:0 auto;padding-block:28px 56px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
.top{display:flex;flex-wrap:wrap;gap:14px 24px;align-items:flex-end;justify-content:space-between}
.eyebrow{margin:0 0 6px;font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
h1{margin:0;font-size:clamp(26px,4.2vw,38px);line-height:1.08;letter-spacing:-.022em;font-weight:700;text-wrap:balance}
h1 .arrow{padding-inline:.2em;font-weight:400;color:var(--muted)}
.sub{margin:8px 0 0;color:var(--muted)}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{padding:4px 11px;border:1px solid var(--line2);border-radius:999px;background:var(--panel);font-size:12px;font-weight:600}
.layout{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:20px;margin-top:22px;align-items:start}
@media (max-width:900px){.layout{grid-template-columns:minmax(0,1fr)}}
.cal{display:grid;gap:22px}
.month{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--panel)}
.month h2{margin:0 0 12px;font-size:16px;font-weight:700}
.grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px}
.dow{padding-bottom:2px;text-align:center;font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.cell{position:relative;display:flex;flex-direction:column;justify-content:space-between;min-height:74px;padding:7px 8px;border:1px solid hsl(var(--h) var(--sat) var(--cell-line)/.55);border-radius:10px;
  background:hsl(var(--h) var(--sat) var(--lum));color:var(--cell-ink);font:inherit;text-align:left;cursor:pointer}
.cell:hover{border-color:hsl(var(--h) 70% 45%)}
.cell:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.cell[aria-pressed=true]{outline:2px solid var(--accent);outline-offset:1px;box-shadow:0 4px 14px rgb(0 0 0/.18)}
.cell .n{font-size:11px;opacity:.75;font-variant-numeric:tabular-nums}
.cell .p{font-size:clamp(12px,1.6vw,16px);font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.cell .m{font-size:10.5px;opacity:.75;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cell.best::after{content:"";position:absolute;top:7px;right:7px;width:8px;height:8px;border-radius:50%;background:hsl(150 70% 38%);box-shadow:0 0 0 2px var(--panel)}
.empty{min-height:74px;padding:7px 8px;border-radius:10px;background:var(--off);color:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.empty.none{border:1px dashed var(--line2);background:transparent}
.legend{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-top:14px;color:var(--muted);font-size:12px}
.legend .ramp{flex:0 1 220px;height:8px;border-radius:4px;background:linear-gradient(90deg,hsl(150 58% 62%),hsl(45 70% 62%),hsl(8 68% 62%))}
.legend .dot{display:inline-block;width:8px;height:8px;margin-right:6px;border-radius:50%;background:hsl(150 70% 38%)}
.side{position:sticky;top:16px;display:grid;gap:14px}
@media (max-width:900px){.side{position:static}}
.card{padding:18px;border:1px solid var(--line);border-radius:14px;background:var(--panel)}
.card .when{margin:0;color:var(--muted);font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase}
.card h3{margin:2px 0 0;font-size:20px;letter-spacing:-.01em}
.price{margin:12px 0 0;font-size:34px;line-height:1;font-weight:800;letter-spacing:-.03em;font-variant-numeric:tabular-nums}
.tag{display:inline-block;margin-left:10px;padding:3px 9px;border-radius:999px;background:hsl(150 55% 88%);color:hsl(150 70% 22%);font-size:12px;font-weight:700;letter-spacing:0;vertical-align:middle}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) .tag{background:hsl(150 40% 18%);color:hsl(150 60% 72%)}}
:root[data-theme="dark"] .tag{background:hsl(150 40% 18%);color:hsl(150 60% 72%)}
.total{margin:6px 0 0;color:var(--muted);font-size:12px}
.leg{margin:18px 0 -10px;font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.route{display:grid;grid-template-columns:auto 1fr auto;gap:10px;align-items:center;margin:18px 0 6px}
.end b{display:block;font-size:22px;line-height:1.1;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.end span{color:var(--muted);font-size:12px;font-weight:600;letter-spacing:.06em}
.end.r{text-align:right}
.end sup{margin-left:2px;font-size:11px;color:var(--muted);font-weight:600}
.line{position:relative;display:grid;justify-items:center;gap:4px;min-width:0;padding-top:14px}
.line::before{content:"";position:absolute;top:21px;left:0;right:0;height:2px;border-radius:1px;background:var(--line2)}
.line .dots{position:absolute;top:17px;left:0;right:0;display:flex;justify-content:space-evenly}
.line .dots i{width:10px;height:10px;border-radius:50%;background:var(--panel);border:2px solid var(--accent)}
.line .dur{position:relative;z-index:1;margin-top:10px;padding:0 6px;background:var(--panel);font-weight:700;font-variant-numeric:tabular-nums}
.line small{color:var(--muted);font-size:12px;text-align:center}
.facts{display:grid;grid-template-columns:auto 1fr;gap:6px 14px;margin:14px 0 0;padding-top:14px;border-top:1px solid var(--line)}
.facts dt{color:var(--muted)}
.facts dd{margin:0;min-width:0;font-weight:600;overflow-wrap:anywhere}
.facts .mono{font-family:var(--mono);font-size:12.5px;font-weight:500}
.cta{display:flex;align-items:center;justify-content:center;margin-top:16px;padding:12px 16px;border-radius:10px;background:var(--accent);color:var(--accent-ink);font-weight:700;font-size:15px;text-decoration:none}
.cta:hover{filter:brightness(1.08)}
.cta:focus-visible,.alt:focus-visible,.pick:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.alt{display:block;margin-top:10px;text-align:center;color:var(--muted);font-size:13px;text-decoration:underline;text-underline-offset:3px}
.alt:hover{color:var(--ink)}
.picks h4{margin:0 0 10px;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.picklist{display:flex;flex-wrap:wrap;gap:8px}
.pick{padding:6px 10px;border:1px solid var(--line2);border-radius:8px;background:var(--panel);color:var(--ink);font:inherit;font-size:13px;cursor:pointer;font-variant-numeric:tabular-nums}
.pick:hover{border-color:var(--accent)}
.pick b{margin-left:6px}
.foot{margin:18px 0 0;color:var(--muted);font-size:12px;max-width:70ch}
.foot .warn{color:#b86a00}
@media (max-width:480px){.cell{min-height:62px;padding:5px 5px}.cell .m{display:none}.grid{gap:4px}.month{padding:12px}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>

<div class="wrap">
  <header class="top">
    <div>
      <p class="eyebrow">Busca Voo · calendário de preços</p>
      <h1 id="route"></h1>
      <p class="sub" id="sub"></p>
    </div>
    <div class="chips" id="chips"></div>
  </header>

  <div class="layout">
    <section class="cal" id="cal" aria-label="Calendário de preços"></section>
    <aside class="side">
      <article class="card" id="detail" aria-live="polite"></article>
      <div class="card picks">
        <h4>Datas mais baratas</h4>
        <div class="picklist" id="picks"></div>
      </div>
    </aside>
  </div>
  <p class="foot" id="foot"></p>
</div>

<script type="application/json" id="data">__DATA__</script>
<script>
(()=>{
const D=JSON.parse(document.getElementById('data').textContent),F=D.fares;
const $=id=>document.getElementById(id);
const h=(tag,cls,...kids)=>{const n=document.createElement(tag);if(cls)n.className=cls;n.append(...kids.filter(k=>k!=null&&k!==false));return n};
const money=n=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:D.currency,maximumFractionDigits:0}).format(n);
const num=n=>n.toLocaleString('pt-BR');
const dur=m=>Math.floor(m/60)+'h'+String(m%60).padStart(2,'0');
const dm=s=>s.slice(8)+'/'+s.slice(5,7);
const dmy=s=>dm(s)+'/'+s.slice(0,4);
const at=s=>new Date(s+'T12:00:00');
const cap=s=>s.charAt(0).toUpperCase()+s.slice(1);
const longDate=s=>cap(at(s).toLocaleDateString('pt-BR',{weekday:'long',day:'numeric',month:'long'}));
const shortDate=s=>cap(at(s).toLocaleDateString('pt-BR',{weekday:'short',day:'numeric',month:'short'}));
const reveal=()=>$('detail').scrollIntoView?.({block:'nearest',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'});
const stopsText=f=>f.stops?f.stops+(f.stops>1?' escalas':' escala')+' · '+f.via.join(', '):'voo direto';
const by=new Map(F.map(f=>[f.date,f]));
const lo=Math.min(...F.map(f=>f.price)),hi=Math.max(...F.map(f=>f.price));
const hue=p=>{const t=hi===lo?0:(p-lo)/(hi-lo);return Math.round(t<.5?150-105*(t/.5):45-37*((t-.5)/.5))};
// round trip: each fare has a `return` leg; a group's or a round trip's price is the total
const RT=F.some(f=>f.return),P=D.passengers,group=P.adults+P.children+P.infants>1,kids=P.children+P.infants>0;

$('route').append(D.origins.join(', '),h('span','arrow',RT?'⇄':'→'),D.destinations.join(', '));
document.title=D.origins.join(',')+(RT?' ⇄ ':' → ')+D.destinations.join(',')+' · '+D.cabin+' · busca-voo';
$('sub').textContent=F.length+' de '+D.total_days+' datas com voo · '+dmy(D.first)+' a '+dmy(D.last)+' · gerado em '+D.generated;
for(const t of [D.trip,D.cabin,D.limit,D.party,D.currency])$('chips').append(h('span','chip',t));

// one grid per month in the searched range
const cells=[];
const first=at(D.first),last=at(D.last);
for(let y=first.getFullYear(),m=first.getMonth();y<last.getFullYear()||(y===last.getFullYear()&&m<=last.getMonth());m++){
  if(m>11){m=0;y++}
  const box=h('div','month',h('h2',null,cap(new Date(y,m,1).toLocaleDateString('pt-BR',{month:'long',year:'numeric'}))));
  const grid=h('div','grid');
  ['dom','seg','ter','qua','qui','sex','sáb'].forEach(d=>grid.append(h('div','dow',d)));
  for(let i=0;i<new Date(y,m,1).getDay();i++)grid.append(h('div'));
  for(let d=1,n=new Date(y,m+1,0).getDate();d<=n;d++){
    const key=y+'-'+String(m+1).padStart(2,'0')+'-'+String(d).padStart(2,'0');
    const f=by.get(key),inRange=key>=D.first&&key<=D.last;
    if(!f){grid.append(h('div','empty'+(inRange?' none':''),String(d),inRange?' · sem voo':''));continue}
    const b=h('button','cell'+(f.price===lo?' best':''),
      h('span','n',String(d)),h('span','p',num(f.price)),
      h('span','m',f.return?'volta '+dm(f.return.date):dur(f.duration)+' · '+(f.stops?f.stops+' esc.':'direto')));
    b.type='button';b.style.setProperty('--h',hue(f.price));b.setAttribute('aria-pressed','false');
    b.setAttribute('aria-label',longDate(f.date)+(f.return?', volta '+longDate(f.return.date):'')+', '+money(f.price)+', '+dur(f.duration)+', '+stopsText(f));
    b.addEventListener('click',()=>{select(f);reveal()});
    cells.push([f,b]);grid.append(b);
  }
  box.append(grid);$('cal').append(box);
}
$('cal').append(h('div','legend',h('span',null,num(lo)),h('span','ramp'),h('span',null,num(hi)),
  h('span',null,h('span','dot'),'menor preço do período')));

// one direction: departure, a line with a dot per stop, arrival
const leg=l=>{
  const dots=h('span','dots');for(let i=0;i<l.stops;i++)dots.append(h('i'));
  return h('div','route',
    h('div','end',h('b',null,l.dep),h('span',null,l.from)),
    h('div','line',dots,h('span','dur',dur(l.duration)),h('small',null,stopsText(l))),
    h('div','end r',h('b',null,l.arr,l.arr_plus?h('sup',null,'+'+l.arr_plus):null),h('span',null,l.to)));
};

function select(f){
  for(const[g,b]of cells)b.setAttribute('aria-pressed',String(g===f));
  const legs=f.return?[f,f.return]:[f];
  const book=h('a','cta','Reservar no Google Flights ↗');book.href=f.booking_url;book.target='_blank';book.rel='noopener';
  const all=h('a','alt',f.return?'Ver todos os voos dessas datas ↗':'Ver todos os voos desse dia ↗');all.href=f.search_url;all.target='_blank';all.rel='noopener';
  $('detail').replaceChildren(...[
    h('p','when',f.return?'Ida e volta escolhida':'Data escolhida'),
    h('h3',null,f.return?shortDate(f.date)+' → '+shortDate(f.return.date):longDate(f.date)),
    h('p','price',money(f.price),f.price===lo?h('span','tag','menor preço'):null),
    f.return||group?h('p','total','total · '+D.party+(f.return?' · ida e volta':'')):null,
    ...legs.flatMap((l,i)=>[f.return?h('p','leg',(i?'Volta · ':'Ida · ')+shortDate(l.date)):null,leg(l)]),
    h('dl','facts',
      h('dt',null,'Companhia'),h('dd',null,[...new Set(legs.flatMap(l=>l.airlines))].join(' + ')),
      h('dt',null,'Voos'),h('dd','mono',legs.flatMap(l=>l.flights).join(' · ')),
      h('dt',null,'Classe'),h('dd',null,D.cabin),
      h('dt',null,'Passageiros'),h('dd',null,D.party)),
    book,all].filter(Boolean));
}

// cheapest dates as quick jumps
[...F].sort((a,b)=>a.price-b.price||a.duration-b.duration||a.date.localeCompare(b.date)).slice(0,8).forEach(f=>{
  const p=h('button','pick',dm(f.date),h('b',null,num(f.price)));p.type='button';
  p.addEventListener('click',()=>{select(f);reveal()});
  $('picks').append(p);
});

select([...F].sort((a,b)=>a.price-b.price||a.duration-b.duration||a.date.localeCompare(b.date))[0]);

$('foot').append('Cada dia mostra '+(RT?'a ida e volta mais barata que sai nele':'o voo mais barato')+' abaixo do limite. Preços do Google Flights: '
  +D.cabin+', '+D.party+', '+D.trip+(RT||group?', valor total':'')+'. Mudam até a compra, então confira na página de reserva.');
if(kids)$('foot').append(h('span','warn',' Com criança ou bebê o Google mostra menos voos (às vezes nenhum, sobretudo em ida e volta e em executiva) e pode faltar o mais barato: compare com uma busca só de adultos, ou só de ida.'));
if(D.failed.length)$('foot').append(h('span','warn',' Sem resposta do Google em '+D.failed.map(dm).join(', ')+': rode de novo.'));
})();
</script>
"""


if __name__ == "__main__":
    main()
