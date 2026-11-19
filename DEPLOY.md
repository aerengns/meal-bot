# Deploying to Oracle Cloud (Always Free, Milan)

The bot only makes outgoing connections (Telegram, Polimi, 360 Welfare), so the
server needs no open ports except SSH.

## 1. Create the Oracle Cloud account

1. Sign up at <https://signup.cloud.oracle.com>.
2. **Home Region: choose _Italy Northwest (Milan)_.** Always Free servers only
   exist in your home region, and it can't be changed later.
3. Oracle asks for a card to verify you. Free resources are not charged.
4. Optional, recommended: upgrade the account to **Pay As You Go** (Billing →
   Upgrade). You still pay nothing if you only use Always Free resources, and
   Oracle won't reclaim your server for being idle.

## 2. Create the server

Console → **Compute → Instances → Create instance**:

| Setting | Value |
| --- | --- |
| Name | `meal-bot` |
| Image | **Canonical Ubuntu 24.04** |
| Shape | **Ampere → VM.Standard.A1.Flex**, 1 OCPU, 6 GB RAM (Always Free) |
| | If it says "out of capacity": **VM.Standard.E2.1.Micro** (also Always Free) |
| Networking | defaults (new VCN, public subnet, **assign a public IPv4 address**) |
| SSH keys | **Paste public key** → contents of `~/.ssh/id_ed25519.pub` on your Mac |

Click **Create**, wait until it's *Running*, and copy the **Public IP address**.

Copy your public key on the Mac with:

```bash
pbcopy < ~/.ssh/id_ed25519.pub
```

## 3. Connect

```bash
ssh ubuntu@<PUBLIC_IP>
```

## 4. Give the server read-only access to the private repo

On the server:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/github_meal_bot -C "meal-bot server"
printf 'Host github.com\n  IdentityFile ~/.ssh/github_meal_bot\n  IdentitiesOnly yes\n' >> ~/.ssh/config
cat ~/.ssh/github_meal_bot.pub
```

On GitHub: repo → **Settings → Deploy keys → Add deploy key**, paste the key,
leave "Allow write access" **unticked**. This key can only read this one repo.

## 5. Install

On the server:

```bash
git clone git@github.com:aerengns/meal-bot.git
cd meal-bot
./deploy/setup.sh
```

## 6. Move the bot from your Mac to the server

Only one copy of the bot can run at a time (Telegram rejects the second one),
so **stop the bot on your Mac first** (Ctrl+C).

Then, on the Mac, copy the settings and the saved logins:

```bash
cd ~/Desktop/meal-bot
scp .env ubuntu@<PUBLIC_IP>:meal-bot/.env
scp data/mealbot.db ubuntu@<PUBLIC_IP>:meal-bot/data/mealbot.db
```

On the server:

```bash
chmod 600 ~/meal-bot/.env ~/meal-bot/data/mealbot.db
sudo systemctl start meal-bot
journalctl -u meal-bot -f
```

Send `/token` in the group to check it works.

## Everyday commands (on the server)

| What | Command |
| --- | --- |
| Logs | `journalctl -u meal-bot -f` |
| Status | `systemctl status meal-bot` |
| Restart | `sudo systemctl restart meal-bot` |
| Deploy new code from GitHub | `~/meal-bot/deploy/update.sh` |

The service starts on boot and restarts automatically if the bot crashes.

## Backups

`data/mealbot.db` only works together with `MASTER_KEY` from `.env`. Keep a
copy of `.env` somewhere safe (e.g. a password manager). If the database is
lost, everyone just runs `/register` again.
