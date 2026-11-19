# meal-bot

A self-hosted Telegram bot that fetches **360 Welfare meal tokens** for a small,
trusted group. Send `/token`, tick the people you want in the menu that opens,
and the bot logs into 360 Welfare as each of them and replies with their
current token numbers:

```
🍽 Alice: 482913
🍽 Bob: 771204
```

It works with 360 Welfare accounts that sign in through the **Politecnico di
Milano login** (Codice Persona + password + authenticator app).

> **Disclaimer.** This is an unofficial project. It is not affiliated with or
> endorsed by 360 Welfare or Politecnico di Milano. Only register accounts that
> you own, or whose owners have agreed, and check that this use is allowed by the
> terms of your meal benefit and of the services involved. You are responsible for
> how you use it. It may stop working if either site changes its login.

## How it works

For each member, on every request, the bot:

1. opens `login.360welfare.it/politecnico_auth.php`, which forwards to the Polimi login,
2. submits the Codice Persona and password,
3. submits a 6-digit authenticator (TOTP) code generated from the member's secret key,
4. follows the redirect back to 360 Welfare, which creates a session,
5. calls `titolare3/titolare_exe.php?azione=GENERA_TOKEN`, which returns the token.

Members are logged in in parallel, with a fresh login every time (no long-lived
sessions). Logins are stored in a local SQLite file, encrypted with a key that
only you hold.

## Requirements

- Python 3.11 or newer
- A Telegram account, to create the bot with @BotFather
- For each member: a Polimi account with two-factor authentication, and its
  authenticator **secret key** (see below)
- Somewhere to run it. Your own computer works for testing; for always-on use
  see [DEPLOY.md](DEPLOY.md) (free Oracle Cloud server)

## Quick start

### 1. Install

```bash
git clone https://github.com/aerengns/meal-bot.git
cd meal-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Get your authenticator secret key

The bot needs the secret key behind your 2FA QR code, not a 6-digit code. It
accepts the key as base32 text (e.g. `JBSW Y3DP EHPK 3PXP`) or as an
`otpauth://` link.

- **Google Authenticator:** menu → *Transfer accounts* → *Export accounts*. Scan
  the QR code it shows with any QR reader to get an `otpauth-migration://...`
  link, then run:
  ```bash
  python tools/decode_google_export.py 'otpauth-migration://offline?data=...'
  ```
- **Microsoft Authenticator** and most others can't export keys. Set up the
  Polimi two-factor authentication again, choose the option to enter the key
  manually, and save that key. Add it to your authenticator app as well so your
  phone keeps working.

Treat the secret key like a password: anyone who has it can generate your codes.

### 3. Test your login without Telegram

```bash
python -m mealbot.cli
```

It asks for your Codice Persona, password and secret key, and prints a meal
token if everything works. Nothing is saved.

### 4. Create and configure the bot

1. In Telegram, open **@BotFather**, send `/newbot` and copy the token it gives you.
2. Create your settings file and an encryption key:
   ```bash
   cp .env.example .env
   python -m mealbot.genkey
   ```
3. Edit `.env`: set `BOT_TOKEN` to the BotFather token and `MASTER_KEY` to the
   key `genkey` printed.
4. Start the bot:
   ```bash
   python -m mealbot
   ```
5. Send `/whoami` to the bot, put your user ID in `ADMIN_USER_IDS` in `.env`,
   and restart the bot.
6. Add the bot to your group chat and send `/linkgroup` there. From now on,
   **everyone in that group can use the bot**: to give someone access, add
   them to the group. In the group settings, allow only admins to add members.
7. Each member sends `/register` to the bot **in a private chat** and answers
   four questions: display name, Codice Persona, password, secret key. The bot
   deletes the password and key messages and runs a test login.
   If the Polimi account has more than one matricola, the bot asks which one to use.
8. Send `/token`: a menu opens with you selected. Tap names to add or remove
   people, then tap **Get**. Only the person who opened a menu can use it.

The bot sets its own command menu and description in Telegram when it starts,
so there's nothing else to configure in BotFather.

## Configuration

All settings live in `.env` (see [.env.example](.env.example)).

| Variable | Required | Description |
| --- | --- | --- |
| `BOT_TOKEN` | yes | Bot token from @BotFather |
| `MASTER_KEY` | yes | Encryption key for saved logins, from `python -m mealbot.genkey`. If it's lost or changed, everyone has to `/register` again. |
| `ADMIN_USER_IDS` | yes | Your Telegram user ID (from `/whoami`). Admins can run `/linkgroup` and always have access. Comma-separated if several. |
| `ALLOWED_USER_IDS` | no | Extra user IDs allowed without being in the group. |
| `GROUP_CHAT_ID` | no | Fix the linked group here instead of using `/linkgroup` (the group's ID from `/whoami` sent in the group). |
| `TOKEN_MESSAGE_TTL` | no | Delete `/token` replies after this many seconds. `0` (default) keeps them. |
| `DEBUG` | no | `1` saves every login page to `data/debug/` for troubleshooting. These files contain personal data. |
| `DB_PATH` | no | Database location. Default: `data/mealbot.db` |

## Commands

| Command | Where | What |
| --- | --- | --- |
| `/token` | group or private | opens a menu to pick whose tokens to get, with you pre-selected. Only you can use your menu; it expires after 5 minutes. |
| `/token name name…` | group or private | opens the menu with those members pre-selected, e.g. `/token mert ayse` (each name matches the start of a member's name) |
| `/members` | anywhere | who is registered |
| `/register` | private only | save or update your login |
| `/unregister` | anywhere | delete your saved login |
| `/matricola` | private only | choose which matricola to use, if your Polimi account has several |
| `/whoami` | anywhere | your Telegram user ID and the chat ID |
| `/help` | anywhere | how to use the bot |
| `/cancel` | private | stop a registration in progress |
| `/linkgroup` | group, admin only | make this group the bot's group |

## Security

Running this bot means holding other people's full Polimi logins, so set it up
only for people who trust you, and keep it locked down.

- **What's stored:** each member's Codice Persona, password and authenticator
  secret, encrypted with `MASTER_KEY` (Fernet: AES-128 + HMAC) in
  `data/mealbot.db`. The database and key together give full access to those
  accounts. Keep `.env` and `data/` private; both are in `.gitignore`.
- **Who can use it:** members of the linked group, plus admins and anyone in
  `ALLOWED_USER_IDS`. Membership is checked with Telegram on each use (cached
  for a minute). Everyone else gets a refusal and the bot does no logins for
  them. In group chats the bot only works inside the linked group, so tokens
  are never posted anywhere else. Set the group so only admins can add members.
- **Leaving the group:** the member's saved login is deleted automatically,
  either when Telegram reports that they left or at the next `/token`. Give the
  bot admin rights in the group for the most reliable leave notifications.
- **During registration:** the bot deletes the messages containing the password
  and secret key. An unfinished registration is discarded after 5 minutes.
- **Network:** the bot only makes outgoing connections (Telegram, Polimi, 360
  Welfare). It doesn't need any open ports or a domain.
- **Tokens in chat:** set `TOKEN_MESSAGE_TTL` to remove token messages after a while.

## Troubleshooting

- **"Polimi rejected the Codice Persona or password"**: check them by logging in
  on the website.
- **"Polimi rejected the authenticator code"**: the secret key is wrong, or the
  server's clock is off. Compare a code from `python -m mealbot.cli` with your
  authenticator app.
- **"Unexpected page during login"**: Polimi or 360 Welfare probably changed
  their pages. Run `python -m mealbot.cli --debug`, look at the pages saved in
  `data/debug/` (delete them afterwards), and open an issue describing what
  changed, without attaching the files.
- **"This Polimi account has more than one matricola"**: Polimi asks which
  matricola to use after the login code. The bot shows the options as buttons
  during `/register`; pick the one your meal benefit belongs to. Send
  `/matricola` to change it later.
- **Two copies running:** Telegram only allows one running copy per bot token.
  Stop the other one.

## Deploying

See [DEPLOY.md](DEPLOY.md) to run it 24/7 on a free Oracle Cloud server.

## License

[MIT](LICENSE)
