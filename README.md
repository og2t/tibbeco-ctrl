# tibbeco-ctrl

Price-aware control for an Ebeco EB-Therm 500 floor heating thermostat, using Tibber electricity prices. It runs on a Raspberry Pi as a small web app on port 8080 (installed as `floorheat`) that you can add to your phone's home screen. Below, `<pi>` is your Pi's host name or IP address.

## How it works

1. Fetches 15-minute electricity prices from Tibber (or elprisetjustnu.se) for today and tomorrow. Tomorrow's prices are published around 13:00.
2. **Comfort times** (for example 06:45–08:00 and 20:00–23:00) get the comfort temperature, starting a set number of minutes early so the floor is warm on time. Everything else gets the eco temperature.
3. **Never heat above** a price wins over everything: a comfort slot above it stays at eco.
4. Optional extra heating outside comfort times: the cheapest hours of each day block, or any slot at or below a price.
5. Every minute it checks what the thermostat should be doing and sends a change through the Ebeco Connect API only when needed. It reads the thermostat every 3 minutes, well under Ebeco's limit of 30 requests per minute.
6. The mode buttons are **Eco**, **Schedule**, **Comfort** and **Off**. **Eco** lasts until midnight. **Comfort** lasts until the schedule's next change. **Off** stays off until you press **Schedule**.

The app keeps the thermostat on the **Manual** program and undoes changes made elsewhere (the Ebeco app, a Tibber power-up, a week program). Each such change is logged in Activity as "Changed outside this app", so turn off any other control of the thermostat.

If prices are missing (for example the Tibber login expired), it holds the comfort temperature and shows the error at the top of the page.

## Setup (once)

### 1. Tibber API client

At https://data-api.tibber.com/clients/manage/ create a client:

- **Redirect URI:** `http://<pi>:8080/tibber/callback`
- **Scopes:** `openid`, `offline_access`, `data-api-user-read`, `data-api-homes-read`, `data-api-prices-read`

Put the client ID in `floorheat.env`. The app logs in with PKCE, so it doesn't need the client secret.

### 2. Install on the Pi

```bash
echo <pi> > .pi-host                                   # once: where deploy.sh copies to
./deploy.sh                                            # Mac: copy to the Pi
ssh <pi> 'bash ~/floorheat/setup.sh'        # Pi: venv + config template
ssh <pi> 'nano ~/floorheat/floorheat.env'   # fill in Ebeco login + Tibber client
ssh <pi> 'bash ~/floorheat/setup.sh'        # again: installs and starts the service
```

This needs no sudo and no Docker. It runs as a user service on port 8080, so it can share the Pi with other web services.

### 3. Connect Tibber

Open http://<pi>:8080, tap **Log in with Tibber** and approve access. Tibber sends you back to the app. If the return page doesn't load, copy its full address into the app and tap **Connect**. The app refreshes the login by itself after that. If it ever expires, the card comes back.

## Everyday use (from the Mac)

```bash
./deploy.sh                                                  # syntax-check, copy, restart
ssh <pi> journalctl --user-unit floorheat -f      # live log
ssh <pi> systemctl --user restart floorheat
```

On the Pi, settings, the override, cached prices and 48 h of thermostat readings are in `~/floorheat/data/state.json`. Tibber tokens are in `~/floorheat/data/tibber_tokens.json`. Neither is in the repo.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
EBECO_MOCK=1 PRICE_SOURCE=mock DATA_DIR=/tmp/fh .venv/bin/uvicorn app.main:app --port 8091
.venv/bin/python -m pytest tests
```

Needs Python 3.10 or newer; the Pi has 3.13.

| Path | What it does |
|---|---|
| `app/main.py` | FastAPI app: state API, settings, overrides, Tibber login |
| `app/controller.py` | Background loop: refresh prices, read and set the thermostat, record readings |
| `app/planner.py` | Decides which 15-minute slots get comfort heat; cost estimates |
| `app/ebeco.py` | Ebeco Connect API client (plus a fake thermostat for testing) |
| `app/prices.py` | Tibber Data API (OAuth with PKCE), elprisetjustnu.se and fake prices |
| `app/static/` | The web app (plain HTML, CSS and JavaScript) |

## Notes

- The Ebeco API is the documented Ebeco Connect cloud API (`ebecoconnect.com/api`, same login as the app). Ebeco may change its rate limits without notice.
- Tibber prices include Tibber's markup and VAT. Grid fees (`thirdPartyPrice`) are added when Tibber reports them, because time-of-day grid fees change which slots are cheapest.
- **Cost so far today** uses the thermostat's minutes-on counter and installed effect, with each minute priced at the 15-minute slot it ran in. The comfort time costs under the graph assume the heater runs the whole time, so they're upper bounds.
- To keep the thermostat's screen on, set **Settings → Screen saver → No** on the thermostat itself. The API has no display setting.
