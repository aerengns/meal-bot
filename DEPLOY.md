# Deploying

The bot needs a machine that's always on. It only makes outgoing connections
(Telegram, Polimi, 360 Welfare), so it needs no domain and no open ports
except SSH for you to log in.

This guide uses a **free Oracle Cloud server in Milan**, but steps 3–6 work on
any Ubuntu or Debian server (Hetzner, a Raspberry Pi, a home server, …).

## 1. Create an Oracle Cloud account

1. Sign up at <https://signup.cloud.oracle.com> as an **Individual**.
2. **Home Region: choose _Italy Northwest (Milan)_**, or another region near
   you. Always Free servers only exist in your home region, and it can't be
   changed later. An Italian region means logins to Polimi come from Italy.
3. Oracle asks for a card to verify your identity. Always Free resources are
   not charged.
4. Turn on **two-factor authentication** for your Oracle login. Someone with
   access to your account could create paid resources.

## 2. Create the server

Console → **Compute → Instances → Create instance**:

| Setting | Value |
| --- | --- |
| Name | `meal-bot` |
| Image | **Canonical Ubuntu 24.04** |
| Shape | **Ampere → VM.Standard.A1.Flex**, 1 OCPU, 6 GB RAM (Always Free) |
| | or **VM.Standard.E2.1.Micro** (also Always Free) |
| Networking | create a new virtual cloud network and a new **public** subnet; turn **on** "Automatically assign public IPv4 address" |
| SSH keys | **Paste public key**: the contents of your `~/.ssh/id_ed25519.pub` |
| Boot volume | default size |

No SSH key yet? Create one on your computer with `ssh-keygen -t ed25519`. On
macOS, `pbcopy < ~/.ssh/id_ed25519.pub` copies the public key.

Click **Create** and wait until the instance is *Running*.

**Things that commonly go wrong:**

- **The cost estimate shows a price** (e.g. for the boot volume): the estimate
  ignores the free tier. Always Free includes 200 GB of block storage in total,
  so one default boot volume is free. Check that the shape and image are marked
  "Always Free-eligible".
- **"Out of capacity"**: free servers often run out. Retry at another time of
  day, try other sizes or fault domains (*Placement → Advanced options*), or
  upgrade the account to Pay As You Go, which gets better access to capacity
  and is still free within the Always Free limits. The upgrade places a
  temporary hold of about $100 on your card to verify it. If you upgrade, set a
  budget alert (*Billing → Budgets*, e.g. €1) so any real charge is visible.
- **No public IP on the instance page**: open the instance → *Networking* →
  the attached VNIC → *IP administration* → ⋮ on the private IP → *Edit* →
  *Public IP type: Ephemeral public IP*. If that's refused, the subnet is
  private: recreate the instance in a public subnet.

## 3. Connect

```bash
ssh ubuntu@<PUBLIC_IP>
```

## 4. Install

On the server:

```bash
git clone https://github.com/aerengns/meal-bot.git
cd meal-bot
./deploy/setup.sh
```

`setup.sh` installs Python, creates the virtual environment, installs the
requirements, and registers a `meal-bot` systemd service that starts on boot
and restarts if the bot crashes. It's safe to run again.

<details>
<summary>Deploying your own private fork?</summary>

The server needs read access to the repo. On the server:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/github_meal_bot -C "meal-bot server"
printf 'Host github.com\n  IdentityFile ~/.ssh/github_meal_bot\n  IdentitiesOnly yes\n' >> ~/.ssh/config
cat ~/.ssh/github_meal_bot.pub
```

On GitHub: your repo → **Settings → Deploy keys → Add deploy key**, paste the
key and leave "Allow write access" **unticked**. Then clone with
`git clone git@github.com:<you>/<repo>.git`.

</details>

## 5. Configure and start

**Fresh setup** (configure directly on the server):

```bash
cd ~/meal-bot
cp .env.example .env
.venv/bin/python -m mealbot.genkey   # paste the output as MASTER_KEY
nano .env                            # set BOT_TOKEN, MASTER_KEY, ADMIN_USER_IDS
chmod 600 .env
sudo systemctl start meal-bot
```

**Moving a bot that already runs on your computer:** stop it there first
(Telegram only allows one running copy per bot token). Then, from the project
folder on your computer:

```bash
scp .env ubuntu@<PUBLIC_IP>:meal-bot/.env
scp data/mealbot.db ubuntu@<PUBLIC_IP>:meal-bot/data/mealbot.db
```

and on the server:

```bash
chmod 600 ~/meal-bot/.env ~/meal-bot/data/mealbot.db
sudo systemctl restart meal-bot
```

## 6. Check it

```bash
journalctl -u meal-bot -f
```

You should see `Application started`. If the group isn't linked yet, send
`/linkgroup` in it, then try `/token`.

## Everyday commands (on the server)

| What | Command |
| --- | --- |
| Live logs | `journalctl -u meal-bot -f` |
| Status | `systemctl status meal-bot` |
| Restart (e.g. after editing `.env`) | `sudo systemctl restart meal-bot` |
| Update to the latest code | `~/meal-bot/deploy/update.sh` |

## Backups

`data/mealbot.db` can only be decrypted with `MASTER_KEY` from `.env`. Keep a
copy of `.env` somewhere safe, such as a password manager. If the database is
lost, members just run `/register` again.
