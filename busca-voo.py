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

`fli dates` has no max-duration flag and only returns prices, so each date is searched with
SearchFlights (one Google page per date, the same cost as `fli dates`) and the cheapest
itinerary under the cap is kept, which also gives its duration, stops and airline.
Dependencies come from the inline metadata above, not from `uv tool install`.
The animation goes to stderr and only shows on a terminal; the table goes to stdout.
"""

import argparse
import calendar
import json
import os
import re
import signal
import subprocess
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from fli.core import build_date_search_segments, resolve_airports
from fli.core.parsers import ParseError
from fli.models import Airport, FlightResult, FlightSearchFilters, PassengerInfo, SeatType
from fli.search import SearchFlights
from rich import box
from rich.console import Console, ConsoleOptions, RenderResult
from rich.live import Live
from rich.table import Table
from rich.text import Text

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
  busca-voo CNF LIS 2027-03-01 --class BUSINESS        (executiva; o padrão é econômica)"""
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
MAX_DATES = 93  # one Google page per date; the library's shared limiter allows ~10 per second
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
PLANE = ("        \\   \\\\", ".  . - -=====[]==>>", "        /   //")
SKY = (  # (pattern scrolled leftwards, columns per second), drawn above and below the plane
    ("  .     ·       .    ·        .      ·    .       ·   ", 5),
    ("   -      --        -    ---      -        --     -   ", 22),
)


class Fare(NamedTuple):
    day: date
    flight: FlightResult


def paint(row: list, x: int, text: str, style: str) -> None:
    """Write `text` (spaces included, so it hides what is behind) into a canvas row, clipped."""
    for i, char in enumerate(text):
        if 0 <= x + i < len(row):
            row[x + i] = (char, style)


class FlyingPlane:
    """Live renderable: a bobbing plane over scrolling air streaks, while the search runs."""

    def __init__(self, route: str, total: int) -> None:
        self.route = route
        self.total = total
        self.done = 0
        self.started = time.monotonic()

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        elapsed = time.monotonic() - self.started
        width = min(options.max_width, 60)
        canvas = [[(" ", "")] * width for _ in range(5)]
        for row, (pattern, speed) in zip((0, 4), SKY):
            shift = int(elapsed * speed)
            canvas[row] = [(pattern[(col + shift) % len(pattern)], "dim") for col in range(width)]
        top = 1 + int(elapsed * 1.5) % 2  # bob one row up and down
        for i, line in enumerate(PLANE):
            paint(canvas[top + i], width // 6, line, "bold")
        for row in canvas:
            yield Text.assemble(*row)

        spinner = SPINNER[int(elapsed * 12) % len(SPINNER)]
        phase = PHASES[int(elapsed / 1.2) % len(PHASES)]
        yield Text.assemble(
            (f" {spinner} ", "yellow"),
            (f"{phase}… ", "cyan"),
            (f"{self.done}/{self.total} · {self.route} · {elapsed:.1f}s", "dim"),
        )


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
    args = parser.parse_args()
    try:
        args.origins, args.destinations, args.first, args.last = parse_trip(args.words)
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


def date_range(args: argparse.Namespace) -> list[date]:
    """Every date from first to last, skipping the ones already past."""
    days = [args.first + timedelta(n) for n in range((args.last - args.first).days + 1)]
    days = [day for day in days if day >= date.today()]
    if not days:
        sys.exit("erro: todas as datas já passaram")
    if len(days) > MAX_DATES:
        sys.exit(
            f"erro: {len(days)} datas passa do limite de {MAX_DATES} "
            "(cada data é uma busca no Google); reduza o intervalo"
        )
    return days


def cheapest_flight(day: date, args: argparse.Namespace) -> FlightResult | None:
    """Cheapest itinerary within the duration cap on `day` (ties: the shortest)."""
    segments, trip_type = build_date_search_segments(args.origins, args.destinations, day.isoformat())
    filters = FlightSearchFilters(
        trip_type=trip_type,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=segments,
        seat_type=SeatType[args.cabin],
        max_duration=int(args.max_hours * 60) - 1 if args.max_hours else None,  # strictly under
    )
    flights = SearchFlights().search(filters, currency=args.currency) or []
    return min(
        (f for f in flights if f.price and f.legs), key=lambda f: (f.price, f.duration), default=None
    )


def sweep(
    days: list[date], args: argparse.Namespace, plane: FlyingPlane
) -> tuple[list[Fare], dict[date, BaseException]]:
    """Search every date in parallel; a date that errors is reported, not fatal."""
    fares: list[Fare] = []
    failed: dict[date, BaseException] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(cheapest_flight, day, args): day for day in days}
        for future in as_completed(futures):
            day = futures[future]
            plane.done += 1
            if (error := future.exception()) is not None:
                failed[day] = error
            elif (flight := future.result()) is not None:
                fares.append(Fare(day, flight))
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


def render_table(
    fares: list[Fare], total_days: int, args: argparse.Namespace, elapsed: float, width: int
) -> Table:
    several = len(args.origins) > 1 or len(args.destinations) > 1
    show_bar = width >= 100  # decoration only: dropped before rich has to wrap real columns
    low = min(f.flight.price for f in fares)
    high = max(f.flight.price for f in fares)

    def price_style(price: float) -> str:
        if price == low:
            return "bold green"
        position = (price - low) / (high - low)  # high > low here
        return "green" if position < 1 / 3 else "yellow" if position < 2 / 3 else "red"

    table = Table(
        box=box.ROUNDED,
        title=f"{codes(args.origins)} → {codes(args.destinations)} · {CABINS[args.cabin]} · {limit_text(args)}",
        title_style="bold",
        caption=f"{len(fares)} de {total_days} datas · menor {money(low)} {args.currency.upper()} · {elapsed:.1f}s",
        caption_style="dim",
    )
    table.add_column("Data")
    table.add_column("Dia")
    if several:
        table.add_column("Rota")
    table.add_column("Preço", justify="right")
    if show_bar:
        table.add_column("")
    table.add_column("Duração", justify="right")
    table.add_column("Escalas")
    table.add_column("Companhia")
    for fare in fares:
        flight = fare.flight
        style = price_style(flight.price)
        cells = [
            f"{fare.day:%Y-%m-%d}",
            Text(WEEKDAYS[fare.day.weekday()], style="cyan" if fare.day.weekday() >= 5 else ""),
        ]
        if several:
            cells.append("→".join(endpoints(flight)))
        cells.append(Text(money(flight.price), style=style))
        if show_bar:
            cells.append(Text("█" * max(1, round(BAR_WIDTH * flight.price / high)), style=style))
        cells += [duration_text(flight.duration), stops_text(flight), airlines_text(flight)]
        table.add_row(*cells)
    return table


def fare_row(fare: Fare, client: SearchFlights, args: argparse.Namespace, links: bool = True) -> dict:
    """One date as the HTML page and the JSON output need it; `links` adds the Google Flights URLs to book it."""
    flight = fare.flight
    departure, arrival = endpoints(flight)
    leaves, lands = flight.legs[0].departure_datetime, flight.legs[-1].arrival_datetime
    row = {
        "date": fare.day.isoformat(),
        "weekday": WEEKDAYS[fare.day.weekday()],
        "price": round(flight.price),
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
    if links:
        search = f"Flights from {departure} to {arrival} on {fare.day.isoformat()} one way {CABIN_QUERY[args.cabin]}"
        row["booking_url"] = client.build_flight_booking_url(
            flight,
            currency=args.currency,
            seat_type=SeatType[args.cabin],
            passenger_info=PassengerInfo(adults=1),
        )
        row["search_url"] = f"https://www.google.com/travel/flights?q={quote(search)}&curr={args.currency.upper()}"
    return row


def results_data(
    fares: list[Fare], days: list[date], failed: dict[date, BaseException], args: argparse.Namespace, compact: bool
) -> dict:
    """The results as plain data. The HTML page gets a booking link on every date; the compact form (JSON
    output, read by scripts and by Claude) leaves the links off the list and keeps them on the 5 cheapest only."""
    client = SearchFlights()
    data = {
        "origins": [a.name.lstrip("_") for a in args.origins],
        "destinations": [a.name.lstrip("_") for a in args.destinations],
        "cabin": CABINS[args.cabin],
        "limit": limit_text(args),
        "currency": args.currency.upper(),
        "generated": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "first": days[0].isoformat(),
        "last": days[-1].isoformat(),
        "total_days": len(days),
        "failed": [day.isoformat() for day in sorted(failed)],
        "fares": [fare_row(fare, client, args, links=not compact) for fare in sorted(fares, key=lambda f: f.day)],
    }
    if compact:
        cheapest = sorted(fares, key=lambda f: (f.flight.price, f.flight.duration, f.day))[:5]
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
    name = f"{codes(args.origins)}-{codes(args.destinations)}_{days[0]}_{days[-1]}_{args.cabin.lower()}.html"
    path = EXPORT_DIR / name.replace(",", "+")
    path.write_text(HTML_HEAD + HTML_TEMPLATE.replace("__DATA__", payload), encoding="utf-8")
    open_page(path)
    return path


EXPORT_FORMATS = ("html", "json")


def main() -> None:
    args = parse_args()
    route = f"{codes(args.origins)} → {codes(args.destinations)}"
    days = date_range(args)
    out, err = Console(), Console(stderr=True)

    started = time.monotonic()
    plane = FlyingPlane(route, len(days))
    with Live(plane, console=err, transient=True, refresh_per_second=20) as live:
        signal.signal(signal.SIGINT, lambda *_: cancel(live, err))
        fares, failed = sweep(days, args, plane)
    elapsed = time.monotonic() - started

    if not fares:
        if failed:
            sys.exit(f"erro: {len(failed)} datas falharam, por exemplo: {next(iter(failed.values()))}")
        sys.exit(f"{route}: nenhum voo {limit_text(args)} nessas datas")

    if args.export == "json":  # data only on stdout: no table, no extra lines
        print(json.dumps(results_data(fares, days, failed, args, compact=True), ensure_ascii=False, indent=1))
        return

    fares.sort(key=lambda f: (f.flight.price, f.day) if args.order == "price" else f.day)
    out.print(render_table(fares, len(days), args, elapsed, out.width))

    best = min(fares, key=lambda f: (f.flight.price, f.day))
    departure, arrival = endpoints(best.flight)
    out.print(
        f"detalhes: fli flights {departure} {arrival} {best.day:%Y-%m-%d} --class {args.cabin}",
        style="dim",
        highlight=False,
    )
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
const reveal=()=>$('detail').scrollIntoView?.({block:'nearest',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'});
const stopsText=f=>f.stops?f.stops+(f.stops>1?' escalas':' escala')+' · '+f.via.join(', '):'voo direto';
const by=new Map(F.map(f=>[f.date,f]));
const lo=Math.min(...F.map(f=>f.price)),hi=Math.max(...F.map(f=>f.price));
const hue=p=>{const t=hi===lo?0:(p-lo)/(hi-lo);return Math.round(t<.5?150-105*(t/.5):45-37*((t-.5)/.5))};

$('route').append(D.origins.join(', '),h('span','arrow','→'),D.destinations.join(', '));
document.title=D.origins.join(',')+' → '+D.destinations.join(',')+' · '+D.cabin+' · busca-voo';
$('sub').textContent=F.length+' de '+D.total_days+' datas com voo · '+dmy(D.first)+' a '+dmy(D.last)+' · gerado em '+D.generated;
for(const t of [D.cabin,D.limit,D.currency])$('chips').append(h('span','chip',t));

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
      h('span','n',String(d)),h('span','p',num(f.price)),h('span','m',dur(f.duration)+' · '+(f.stops?f.stops+' esc.':'direto')));
    b.type='button';b.style.setProperty('--h',hue(f.price));b.setAttribute('aria-pressed','false');
    b.setAttribute('aria-label',longDate(f.date)+', '+money(f.price)+', '+dur(f.duration)+', '+stopsText(f));
    b.addEventListener('click',()=>{select(f);reveal()});
    cells.push([f,b]);grid.append(b);
  }
  box.append(grid);$('cal').append(box);
}
$('cal').append(h('div','legend',h('span',null,num(lo)),h('span','ramp'),h('span',null,num(hi)),
  h('span',null,h('span','dot'),'menor preço do período')));

function select(f){
  for(const[g,b]of cells)b.setAttribute('aria-pressed',String(g===f));
  const det=$('detail');
  const book=h('a','cta','Reservar no Google Flights ↗');book.href=f.booking_url;book.target='_blank';book.rel='noopener';
  const all=h('a','alt','Ver todos os voos desse dia ↗');all.href=f.search_url;all.target='_blank';all.rel='noopener';
  const dots=h('span','dots');for(let i=0;i<f.stops;i++)dots.append(h('i'));
  det.replaceChildren(
    h('p','when','Data escolhida'),
    h('h3',null,longDate(f.date)),
    h('p','price',money(f.price),f.price===lo?h('span','tag','menor preço'):null),
    h('div','route',
      h('div','end',h('b',null,f.dep),h('span',null,f.from)),
      h('div','line',dots,h('span','dur',dur(f.duration)),h('small',null,stopsText(f))),
      h('div','end r',h('b',null,f.arr,f.arr_plus?h('sup',null,'+'+f.arr_plus):null),h('span',null,f.to))),
    h('dl','facts',
      h('dt',null,'Companhia'),h('dd',null,f.airlines.join(' + ')),
      h('dt',null,'Voos'),h('dd','mono',f.flights.join(' · ')),
      h('dt',null,'Classe'),h('dd',null,D.cabin)),
    book,all);
}

// cheapest dates as quick jumps
[...F].sort((a,b)=>a.price-b.price||a.duration-b.duration||a.date.localeCompare(b.date)).slice(0,8).forEach(f=>{
  const p=h('button','pick',dm(f.date),h('b',null,num(f.price)));p.type='button';
  p.addEventListener('click',()=>{select(f);reveal()});
  $('picks').append(p);
});

select([...F].sort((a,b)=>a.price-b.price||a.duration-b.duration||a.date.localeCompare(b.date))[0]);

$('foot').append('Cada dia mostra o voo mais barato abaixo do limite. Preços do Google Flights: '+D.cabin+', 1 adulto, só ida. Mudam até a compra, então confira na página de reserva.');
if(D.failed.length)$('foot').append(h('span','warn',' Sem resposta do Google em '+D.failed.map(dm).join(', ')+': rode de novo.'));
})();
</script>
"""


if __name__ == "__main__":
    main()
