---
name: busca-voo
description: Finds the cheapest days and prices to fly between two places by scanning whole months on Google Flights (economy, business or first, with an optional cap on total flight time) and gives Google Flights booking links. Use when the user asks about cheap flights, airfare or the best dates to fly, for example "quanto tem passagem barata saindo de Confins até Orlando?", "qual o mês mais barato para ir a Lisboa?" or "how much is a flight from London to New York in March?". Runs the busca-voo command.
allowed-tools: Bash(busca-voo:*), Bash(fli airports:*), Bash(command -v busca-voo)
---

# busca-voo

`busca-voo` scans every date of the months you give it on Google Flights and keeps the cheapest itinerary of each day (price, total duration, stops, airline), with Google Flights booking links. Use it to answer questions about flight prices and best dates.

## 1. Check that it is installed

Run `command -v busca-voo`. If nothing prints, tell the user it is not installed and show the one-line installer (it installs `uv`, `fli` and this command, no `sudo`):

```
curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh | bash
```

Run it only if the user says yes.

## 2. Turn the question into one command

```
busca-voo ORIGIN DESTINATION START [END] --class CLASS --max-hours N --currency CUR --export json
```

- **Places.** IATA codes. A city with several airports takes a comma list (`GRU,CGH,VCP`). Common ones: Confins / Belo Horizonte `CNF` · São Paulo `GRU` (also `CGH`, `VCP`) · Rio `GIG` (`SDU`) · Brasília `BSB` · Salvador `SSA` · Recife `REC` · Fortaleza `FOR` · Porto Alegre `POA` · Curitiba `CWB` · Orlando `MCO` · Miami `MIA` · Fort Lauderdale `FLL` · Tampa `TPA` · New York `JFK,EWR,LGA` · Lisbon `LIS` · Porto `OPO` · Madrid `MAD` · Barcelona `BCN` · Paris `CDG,ORY` · London `LHR,LGW,STN` · Rome `FCO` · Buenos Aires `EZE` · Santiago `SCL` · Bogotá `BOG` · Panama City `PTY` · Mexico City `MEX`. For anything else run `fli airports <name in English>` (`lisbon`, not `lisboa`) and check the country in the answer. If a name is ambiguous, ask.
- **Dates.** `YYYY-MM` is a whole month, `YYYY-MM-DD` one day; two dates make a range, and months and days can be mixed. At most 93 dates per command (about 3 months). Use today's date from the conversation (or `date +%F`) to resolve "next month" or "in December". If the user gives no timing, scan the next 3 months starting next month (`START` = next month, `END` = two months after it) and say which range you used.
- **Class.** The default is economy. Pass `--class` explicitly anyway, so the answer always matches what you tell the user: `ECONOMY` unless they ask for business ("executiva" → `BUSINESS`), premium economy (`PREMIUM_ECONOMY`) or first class (`FIRST`).
- **Flight time.** `--max-hours 0` (no cap) unless the user states a limit: "até 12 horas" is `--max-hours 12`, which means strictly under 12 hours. Cheap fares often come with long layovers, so always show the duration.
- **Currency.** `USD` unless the user names a currency: reais or R$ → `--currency BRL`, euros → `--currency EUR`. Do not guess it from the language of the question.
- **Output.** Always `--export json`.

## 3. Run it and read the result

One search per question (a month takes about 3 seconds, 93 dates about 10); at most two or three variants, for example to compare airports or cabins.

The JSON on stdout has: `fares` (every date that has a flight, without links), `cheapest` (the 5 cheapest, each with `booking_url` and `search_url`), `failed` (dates Google did not answer), `total_days`, `cabin`, `limit`, `currency`.

Errors come as one line on stderr and exit code 1: `nenhum voo ...` means nothing was found (suggest another cap, class or dates); `sem resposta do Google ...` deserves one more try, and if Google keeps refusing, stop and say so.

## 4. Answer

- Reply in the user's language.
- Start with the cheapest price and its date (weekday and day), then two to four alternatives. For each option give the price with its currency, the total duration (like `13h30`), the stops and where, and the airline.
- Point out patterns when they help: many dates tied at the lowest price, cheaper weekdays, the gap between the cheapest and the typical price.
- Give booking links for the cheapest options from `cheapest[*].booking_url` as markdown links ("Reservar no Google Flights"), and `search_url` when the user wants to see every flight of a day.
- Be upfront: prices are a Google Flights snapshot for one adult, one way; Google shows only part of the flights for each date; prices move, so the booking page decides. The tool has no round trip: search the outbound and the return separately and add them.
- Offer next steps: other months or airports, another cabin, a visual price calendar.

## Other commands

- `busca-voo ... --export html` writes a price calendar page and **opens it in the browser**. Run it only when the user asks for it.
- `ida` and `volta` are the author's personal shortcuts; do not use them.
- `fli airports <name>` looks up airport codes.
