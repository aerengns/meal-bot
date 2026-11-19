# meal-bot

A Telegram bot for a small group of friends. Anyone in the group sends `/token`
and the bot logs into 360 Welfare (through the Polimi login) as each member and
posts everyone's meal token number.

## How it works

For each member, on every request, the bot:

1. opens `login.360welfare.it/politecnico_auth.php`, which forwards to the Polimi login,
2. submits the Codice Persona and password,
3. submits a 6-digit authenticator code generated from the member's secret key,
4. follows the redirect back to 360 Welfare (this creates the session),
5. calls `titolare3/titolare_exe.php?azione=GENERA_TOKEN`, which returns `barcode-url|123456`.

Members are logged in in parallel. Logins are stored in `data/mealbot.db`,
encrypted with `MASTER_KEY`.

## Setup

### 1. Install

```bash
git clone git@github.com:aerengns/meal-bot.git
cd meal-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Get your authenticator secret key

The bot needs the secret behind your 2FA QR code, not a 6-digit code.

- **Google Authenticator:** menu → *Transfer accounts* → *Export accounts*. Read
  the QR code with any QR reader to get an `otpauth-migration://...` link, then:
  ```bash
  python tools/decode_google_export.py 'otpauth-migration://offline?data=...'
  ```
- **Microsoft Authenticator** can't export secrets. Set up the Polimi 2FA again,
  choose the option to enter the key manually, save that key, and add it to
  your authenticator app as well so your phone keeps working.

### 3. Test your login without Telegram

```bash
python -m mealbot.cli --debug
```

It asks for your Codice Persona, password and secret key, then prints a meal
token. `--debug` saves every login page to `data/debug/` so a failure can be
diagnosed. Those files contain personal data: delete them afterwards.

### 4. Create the Telegram bot

1. In Telegram, talk to **@BotFather** → `/newbot` → copy the token.
2. `cp .env.example .env` and fill in:
   - `BOT_TOKEN` – the BotFather token
   - `MASTER_KEY` – output of `python -m mealbot.genkey`
3. Start the bot: `python -m mealbot`
4. Each friend DMs the bot `/whoami`. Put all their user IDs in
   `ALLOWED_USER_IDS` (comma-separated) and restart the bot.
5. Each friend DMs the bot `/register` (name → Codice Persona → password →
   secret key). The bot deletes the password and secret messages and runs a
   test login.
6. Add the bot to your group chat and send `/token`.

## Commands

| Command | Where | What |
| --- | --- | --- |
| `/token` | group or DM | everyone's meal token |
| `/token name` | group or DM | one member's token (name prefix) |
| `/members` | anywhere | who is registered |
| `/register` | DM only | save or update your login |
| `/unregister` | anywhere | delete your login |
| `/whoami` | anywhere | your user ID and the chat ID |

## Running it all the time

`python -m mealbot` uses polling, so it needs no domain or open ports. It
runs anywhere that stays on: a Raspberry Pi, a small VPS, or your Mac (it
stops when the Mac sleeps). Copy the folder including `.env` and `data/`.

## Security notes

- `data/mealbot.db` + `MASTER_KEY` = everyone's full Polimi login. Keep `.env`
  and `data/` private and never commit them (they're in `.gitignore`).
- Only IDs in `ALLOWED_USER_IDS` can use the bot.
- Set `TOKEN_MESSAGE_TTL` (seconds) to auto-delete token messages from the chat.
- If the login stops working, run `python -m mealbot.cli --debug` and look at
  the saved pages: Polimi may have changed its login form.
