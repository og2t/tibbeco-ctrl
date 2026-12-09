# Tibbeco Control

Price-aware control for an Ebeco EB-Therm 500 floor heating thermostat, using Tibber electricity prices. It's a small web app on port 8080 that you can add to your phone's home screen. Run it on a Raspberry Pi (installed in `~/tibbeco-ctrl` as the `tibbeco` service) or in Docker on any Mac, PC or Linux machine that stays on. Below, `<pi>` is your Pi's host name or IP address.

<p>
  <img src="docs/screenshot-main.webp" width="300" alt="Status, mode buttons and today's price and temperature graph">
  <img src="docs/screenshot-settings.webp" width="300" alt="Cost so far today, savings and schedule settings">
</p>

## How it works

1. Fetches 15-minute electricity prices from Tibber (or elprisetjustnu.se) for today and tomorrow. Tomorrow's prices are published around 13:00.
2. **Comfort times** (for example 06:45–08:00 and 20:00–23:00) get the comfort temperature, starting a set number of minutes early so the floor is warm on time. Everything else gets the eco temperature.
3. **Never heat above** a price wins over everything: a comfort slot above it stays at eco.
4. Optional extra heating outside comfort times: the cheapest hours of each day block, or any slot at or below a price.
5. Every minute it checks what the thermostat should be doing and sends a change through the Ebeco Connect API only when needed. It reads the thermostat every 3 minutes, well under Ebeco's limit of 30 requests per minute.
6. The mode buttons are **Eco**, **Schedule**, **Comfort** and **Off**. **Eco** lasts until midnight. **Comfort** lasts until the schedule's next change. **Off** stays off until you press **Schedule**.

The app keeps the thermostat on the **Manual** program and undoes changes made elsewhere (the Ebeco app, a Tibber power-up, a week program). Each such change is logged in Activity as "Changed outside this app", so turn off any other control of the thermostat.

If prices are missing (for example the Tibber login expired), it holds the comfort temperature and shows the error at the top of the page.

## Setup on a Raspberry Pi

### 1. Tibber API client

At https://data-api.tibber.com/clients/manage/ create a client:

- **Redirect URI:** the address you'll open the app at, plus `/tibber/callback`, for example `http://<pi>:8080/tibber/callback`
- **Scopes:** `openid`, `offline_access`, `data-api-user-read`, `data-api-homes-read`, `data-api-prices-read`

Put the client ID in `tibbeco.env`. The app logs in with PKCE, so it doesn't need the client secret.

### 2. Install on the Pi

```bash
echo <pi> > .pi-host                                   # once: where deploy.sh copies to
./deploy.sh                                            # Mac: copy to the Pi
ssh <pi> 'bash ~/tibbeco-ctrl/setup.sh'        # Pi: venv + config template
ssh <pi> 'nano ~/tibbeco-ctrl/tibbeco.env'   # fill in Ebeco login + Tibber client
ssh <pi> 'bash ~/tibbeco-ctrl/setup.sh'        # again: installs and starts the service
```

This needs no sudo and no Docker. It runs as a user service on port 8080, so it can share the Pi with other web services.

### 3. Connect Tibber

Open http://<pi>:8080, tap **Log in with Tibber** and approve access. Tibber sends you back to the app. If the return page doesn't load, copy its full address into the app and tap **Connect**. The app refreshes the login by itself after that. If it ever expires, the card comes back.

### 4. Add it to your phone's home screen

Open the app in the phone's browser, then:

- **iPhone (Safari):** tap Share, then **Add to Home Screen**.
- **Android (Chrome):** tap the ⋮ menu, then **Add to Home screen** (or **Install app**).

It opens full screen like an app, with the Tibbeco icon.

### Everyday use (from the Mac)

```bash
./deploy.sh                                                  # syntax-check, copy, restart
ssh <pi> journalctl --user-unit tibbeco -f      # live log
ssh <pi> systemctl --user restart tibbeco
```

On the Pi, settings, the override, cached prices and 48 h of thermostat readings are in `~/tibbeco-ctrl/data/state.json`. Tibber tokens are in `~/tibbeco-ctrl/data/tibber_tokens.json`. Neither is in the repo.

## Run with Docker (Mac, PC or Linux)

Needs Docker Desktop (Mac, Windows) or Docker Engine (Linux). The computer must stay on and awake, because the app controls the thermostat around the clock.

1. Create a Tibber client as in step 1 above, with the redirect URI `http://localhost:8080/tibber/callback`. To open the app from your phone too, use the computer's address instead, for example `http://192.168.1.20:8080/tibber/callback`.
2. Create the config and fill in your Ebeco login and Tibber client ID. Set `TIBBER_REDIRECT_URI` to the same address as in the Tibber client.

   ```bash
   cp tibbeco.env.example tibbeco.env
   ```

3. Build and start it:

   ```bash
   docker compose up -d --build
   ```

4. Open http://localhost:8080 and tap **Log in with Tibber**. To use it from your phone, open the computer's address instead and add it to the home screen as in step 4 above.

Settings, readings and the Tibber login are kept in `./data`, so they survive restarts and rebuilds. `restart: unless-stopped` starts it again after a reboot once Docker is running.

```bash
docker compose logs -f              # live log
docker compose up -d --build        # update after pulling changes
docker compose down                 # stop
```

To try it without a thermostat or Tibber account:

```bash
docker build -t tibbeco . && docker run --rm -p 8080:8080 -e EBECO_MOCK=1 -e PRICE_SOURCE=mock tibbeco
```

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
| `Dockerfile`, `compose.yaml` | Docker image and setup |
| `deploy.sh`, `setup.sh`, `tibbeco.service` | Raspberry Pi install and deploy |

## Security

- The app has no login unless you set `APP_PASSWORD` in `tibbeco.env`. Keep it on your home network and don't forward port 8080 from your router. For access away from home, use a VPN such as WireGuard or Tailscale.
- `APP_PASSWORD` uses HTTP Basic auth over plain HTTP, so it keeps out other people on your network but isn't encrypted.
- Requests that change anything are refused when they come from another website.
- `tibbeco.env` (your Ebeco password) and `data/` (the Tibber login) are created with owner-only permissions and are never committed.

## Notes

- Times follow `TZ_NAME` in `tibbeco.env` (default `Europe/Stockholm`), in Docker too.
- The Ebeco API is the documented Ebeco Connect cloud API (`ebecoconnect.com/api`, same login as the app). Ebeco may change its rate limits without notice.
- Tibber prices include Tibber's markup and VAT. Grid fees (`thirdPartyPrice`) are added when Tibber reports them, because time-of-day grid fees change which slots are cheapest.
- **Cost so far today** uses the thermostat's minutes-on counter and installed effect, with each minute priced at the 15-minute slot it ran in. The comfort time costs under the graph assume the heater runs the whole time, so they're upper bounds.
- To keep the thermostat's screen on, set **Settings → Screen saver → No** on the thermostat itself. The API has no display setting.
