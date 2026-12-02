# busca-voo

Find the **cheapest day to fly** between two airports by scanning a **whole month at once** on Google Flights, one way or **round trip**, for one person or a **whole party**, keep only flights **under a total-duration cap**, and open a page with a **Google Flights booking link** for each date.

It is a command-line tool built on [fli](https://github.com/punitarani/fli): for every date it keeps the cheapest itinerary under your limit and shows its price, duration, stops and airline. If you use [Claude Code](https://claude.com/claude-code), it also installs a skill, so you can just **ask Claude** ("how much is a cheap flight from Confins to Orlando?") and let it run the searches for you.

```
$ busca-voo CNF MCO 2027-02-01 2027-02-07

                  CNF → MCO · econômica · abaixo de 16h
╭────────────┬─────┬───────┬────────────┬─────────┬─────────┬───────────╮
│ Data       │ Dia │ Preço │            │ Duração │ Escalas │ Companhia │
├────────────┼─────┼───────┼────────────┼─────────┼─────────┼───────────┤
│ 2027-02-01 │ seg │   598 │ ████████   │    9h05 │ direto  │ Azul      │
│ 2027-02-02 │ ter │   626 │ ████████   │   14h15 │ 1 · CGH │ LATAM     │
│ 2027-02-03 │ qua │   513 │ ███████    │   14h25 │ 1 · GRU │ LATAM     │
│ 2027-02-04 │ qui │   598 │ ████████   │    9h05 │ direto  │ Azul      │
│ 2027-02-05 │ sex │   762 │ ██████████ │   12h05 │ 1 · VCP │ Azul      │
│ 2027-02-06 │ sáb │   735 │ ██████████ │   12h05 │ 1 · VCP │ Azul      │
│ 2027-02-07 │ dom │   548 │ ███████    │    9h05 │ direto  │ Azul      │
╰────────────┴─────┴───────┴────────────┴─────────┴─────────┴───────────╯
                   7 de 7 datas · menor 513 USD · 2.9s
```

> **The interface is in Portuguese.** In the table: *Data* = date, *Dia* = weekday, *Preço* = price, *Duração* = duration, *Escalas* = stops (`direto` = nonstop, `1 · CMN` = one stop in Casablanca), *Companhia* = airline, *econômica* = economy class (*executiva* = business class), *abaixo de 16h* = under 16 hours. On round trips and for several passengers: *ida e volta* = round trip, *Ida* / *Volta* = outbound / return, *Total* = the whole trip for every passenger, *adultos* / *crianças* / *bebês* = adults / children / infants.

In the terminal the lowest price is shown in bold green, and a colorful pixel-art animation plays while it searches: a plane flying into the sunset, with a hot-air balloon drifting by for every date searched (`--anim noite` for a night flight over a city, `--anim aurora` for the northern lights). With `--export html` you get a calendar page, one color per price, with a **Reservar no Google Flights** (book on Google Flights) button for the day you pick.

## Install

One command, on macOS or Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh | bash
```

No `sudo`. Run it again whenever you want to update. The installer:

1. installs [uv](https://docs.astral.sh/uv/) if you don't have it (uv manages Python for you, so you don't need to install anything else);
2. installs [fli](https://github.com/punitarani/fli), the library that queries Google Flights (`uv tool install flights`);
3. puts the `busca-voo` command in `~/.local/bin`;
4. if `~/.local/bin` is not on your `PATH` yet, adds it to your shell startup files (set `BUSCA_VOO_NO_MODIFY_PATH=1` to leave them alone);
5. if [Claude Code](https://claude.com/claude-code) is installed, adds the [Claude Code skill](#ask-claude) (set `BUSCA_VOO_NO_SKILL=1` to skip it);
6. prepares the script's environment, so your first search is fast.

When it finishes, open a new terminal and run `busca-voo --help`.

**Prefer to read it before running it?**

```bash
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh -o install.sh
less install.sh      # under 90 lines
bash install.sh
```

Optional installer variables: `BUSCA_VOO_REF` (tag or branch, default `main`), `BUSCA_VOO_BIN` (where the commands go, default `~/.local/bin`), `BUSCA_VOO_NO_MODIFY_PATH=1` and `BUSCA_VOO_NO_SKILL=1`.

### Manual step by step

This is exactly what the installer does:

```bash
# 1. uv (or: brew install uv)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. fli
uv tool install --python 3.13 flights

# 3. the script (it declares its own dependencies, uv installs them on the first run)
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/busca-voo.py -o ~/.local/bin/busca-voo
chmod +x ~/.local/bin/busca-voo

# 4. only if ~/.local/bin is not on your PATH
uv tool update-shell

# 5. optional, only if you use Claude Code: the skill
mkdir -p ~/.claude/skills/busca-voo
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/skills/busca-voo/SKILL.md -o ~/.claude/skills/busca-voo/SKILL.md

busca-voo --help
```

Tested on macOS 27 and Ubuntu 24.04, both arm64, starting from a machine with neither `uv` nor `fli`.

## Usage

```
busca-voo (ida | volta | ORIGIN DESTINATION) START [END] [options]
```

```bash
busca-voo GRU LIS 2027-03                       # the whole month (YYYY-MM)
busca-voo GRU LIS 2027-03-10 2027-03-20         # a date range
busca-voo GRU LIS 2027-03-20 2027-04            # from March 20 to the end of April
busca-voo GIG,GRU LIS 2027-03                   # several departure airports (adds a route column)
busca-voo GRU LIS 2027-03 --order price         # cheapest first
busca-voo GRU LIS 2027-03 --class BUSINESS      # business class (the default is economy)
busca-voo GRU LIS 2027-03 --max-hours 0         # no duration cap
busca-voo GRU LIS 2027-03 --export html         # booking-link page, opens in your browser
busca-voo GRU LIS 2027-03-10 --return 2027-03-20   # round trip: out on the 10th, back on the 20th
busca-voo GRU LIS 2027-03 --return 10              # 10-day round trips, leaving any day of March
busca-voo GRU LIS 2027-03 --adults 2 --children 1  # total price for 2 adults and 1 child
busca-voo GRU LIS 2027-03 --anim noite             # night-flight animation (or aurora, or off)
```

| Argument | What it is |
|---|---|
| `ORIGIN DESTINATION` | IATA (or ICAO) codes. Several per side, comma separated: `GIG,GRU`. Don't know the code? `fli airports lisbon` (names are in English) |
| `START [END]` | `YYYY-MM-DD` or `YYYY-MM` (the whole month). You can mix them, in any order. Days already in the past are skipped. At most 93 dates per search (31 for round trips). On a round trip these are the departure dates |
| `--return` | Round trip. A date (`YYYY-MM-DD`): every departure comes back that day. Or a number of days (`10`): each departure comes back that many days later. Without it, one way |
| `--adults`, `--children`, `--infants` | Passengers: adults (default 1), children aged 2 to 11, infants under 2 on a lap. Up to 9 in all, one infant per adult. Prices are the total for everyone |
| `--class` | `ECONOMY` (default), `PREMIUM_ECONOMY`, `BUSINESS` or `FIRST` |
| `--max-hours` | Maximum total duration, **exclusive**: 16 means up to 15h59. `0` removes the cap (default: 16) |
| `--currency` | Price currency (default: `USD`) |
| `--order` | `date` (default) or `price` |
| `--export html` | Writes a page and opens it in your browser (Chrome when available, otherwise the default one) |
| `--export json` | Prints the results as JSON instead of the table: every date, plus booking links for the 5 cheapest. Meant for scripts and for Claude |
| `--anim` | The animation while it searches: `aviao` (default: a plane at sunset, a hot-air balloon per date), `noite` (night flight over a city, a shooting star per date), `aurora` (northern lights over mountains, a paper lantern per date) or `off` (only the progress line). It is drawn on stderr, only on a color terminal, and disappears when the results come |

`ida` ("outbound") and `volta` ("return") are shortcuts for the author's own routes (`CNF→MCO` and `MCO→CNF`). Replace them with yours at the top of the script (see [Customize](#customize)).

### Round trips and several passengers

`--return` makes every date a round trip, priced the way Google prices round trips (often less than two one-way tickets). One departure date with a return date is a single round trip; a whole month with a number of days shows which week is cheapest for a trip of that length. The table then has an *Ida* (outbound) and a *Volta* (return) column, and duration, stops and airline read outbound / return.

With `--adults`, `--children` or `--infants`, every price is the total for the whole party, as Google shows it, and the booking link opens with the same passengers. Extra adults change nothing else. Children and infants do: Google prices them in the browser, so the page this tool reads carries fewer flights for them, sometimes none (round trips and premium cabins most of all), and the cheapest one can be missing. Compare with an adults-only search, or search each way as one way.

### The HTML page

`--export html` writes a single self-contained file (no network, no dependencies) to `~/.cache/busca-voo/` (repeating the same search overwrites it) and opens it. It is a calendar: each day is colored by its price, the selected day shows times, stops, airline and flight numbers (both flights on a round trip), and the **Reservar no Google Flights** button opens the Google Flights booking page with that exact trip already selected, for the same passengers. There is also a link to see every flight of that day, in the same cabin and for the same passengers.

## Ask Claude

If you use [Claude Code](https://claude.com/claude-code), the installer adds a skill to `~/.claude/skills/busca-voo/` (or to `$CLAUDE_CONFIG_DIR` if you set it). Then just ask, in any language:

- *"Quanto tem passagem barata saindo de Confins até Orlando?"*
- *"What's the cheapest month to fly from London to Lisbon in business class?"*
- *"Passagem de GRU para Lisboa em março, até 12 horas de viagem, em reais"*
- *"Ida e volta de Confins para Orlando em janeiro, 10 dias, para 2 adultos e 1 criança"*

Claude turns the question into a `busca-voo` command (airport codes, months, round trip, passengers, cabin, duration cap, currency), reads the results as JSON (`--export json`) and answers with the cheapest dates, durations, stops, airlines and Google Flights booking links, plus what to look at next.

The skill is a single file, [`skills/busca-voo/SKILL.md`](skills/busca-voo/SKILL.md). It only lets Claude run `busca-voo` and `fli airports`, it asks before installing anything, and it opens the browser calendar only when you ask for it. If Claude Code is not installed when you run the installer, nothing is added; install Claude Code and run the installer again. The uninstall command removes the skill too.

## How it works

`fli dates` only returns the price of each date and has no duration filter. `busca-voo` searches **every date** (one Google Flights page per date, in parallel, about 10 per second, so a month takes around 3 seconds), drops the itineraries over your hour cap and keeps the cheapest one of each day (on a tie, the shortest). That is what makes it possible to show the duration, stops, airline and the link to the exact flight.

A round trip takes three pages per date: the outbound flights (Google prices each one as the cheapest round trip that starts with it), then the return flights of the two cheapest ones. That is why a round-trip search covers up to 31 dates, about 10 seconds.

## Limitations

- **Unofficial.** fli reads Google Flights' results page. If Google changes it, this can break until fli is updated (`uv tool upgrade flights`). This project is not affiliated with Google; use it sparingly and for personal use.
- **Google only shows part of the flights** (somewhere between 20 and 45 itineraries per date). "Cheapest under 16h" is the cheapest among the ones that came back, and prices move during the day. Always confirm on the booking page.
- **Round trips** only look at the return flights of the two cheapest outbound flights of each date, and the hour cap applies to each direction.
- **Children and infants:** Google returns fewer flights for them, sometimes none, so the cheapest can be missing (see [Round trips and several passengers](#round-trips-and-several-passengers)).
- The interface is in Portuguese.

## Customize

Everything is in a single file, [`busca-voo.py`](busca-voo.py):

- **The `ida` / `volta` shortcuts:** the `ALIASES` dictionary at the top.
- **Airline names:** the `AIRLINES` dictionary (IATA code → name). Carriers that are not in it are shown by their code.
- **The look of the HTML page:** the `HTML_TEMPLATE` constant at the end of the file.
- **The animation:** each scene is a class listed in `SCENES` (`Sunset`, `Night`, `Aurora`) that paints a 60x16 pixel canvas on every frame; a terminal cell shows two pixels with the `▀` half block. The plane is the `PLANE_SPRITE` drawing, one letter per pixel.

To run from a clone: `git clone https://github.com/rafakapela/busca-voo && ./busca-voo/busca-voo.py --help`.

## Update and uninstall

Update: run the install command again.

Uninstall:

```bash
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh | bash -s -- --uninstall
uv tool uninstall flights      # optional: also removes fli
```

The first command removes `busca-voo`, its cache and its Claude Code skill (only if it is this project's skill).

## Troubleshooting

| Symptom | What to do |
|---|---|
| `busca-voo: command not found` | Open a new terminal, or run `export PATH="$HOME/.local/bin:$PATH"` |
| `nenhum voo abaixo de 16h` (no flight under 16h) | Raise `--max-hours`, use `--max-hours 0`, or check the route and the cabin |
| `sem resposta do Google em ...` (no answer from Google for these dates) | One-off failure: run it again. If it keeps happening, wait a bit and run `uv tool upgrade flights` |
| Google asks for verification ("Verifying") | Stop for a while; many searches in a row can be rate limited |

## Credits

Built on [fli](https://github.com/punitarani/fli) by Punit Arani (MIT) and [rich](https://github.com/Textualize/rich).

## License

[MIT](LICENSE)
