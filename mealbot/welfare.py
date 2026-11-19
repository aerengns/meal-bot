"""Log in to 360 Welfare through the Polimi login and generate meal tokens.

Flow (mapped from the live site):
  1. GET  login.360welfare.it/politecnico_auth.php   -> auto-submitting form to Polimi OAuth
  2. POST oauthidp.polimi.it/oauthidp/oauth2/auth     -> 303 to aunicalogin.polimi.it login page
  3. POST login form (fields: login, password, evn_conferma)
  4. POST authenticator-code form (field detected at runtime)
  5. redirects back to login.360welfare.it/politecnico_return_uri.php?code=... -> PHPSESSID
  6. GET  titolare3/titolare_exe.php?azione=GENERA_TOKEN -> "<barcode url>|<6 digits>" (we keep the digits)

The login steps are handled by a small generic form walker so that minor page
changes (extra hidden fields, an extra auto-submitting page) don't break it.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
import pyotp
from bs4 import BeautifulSoup, Tag

log = logging.getLogger(__name__)

WELFARE = "https://login.360welfare.it"
AUTH_START = f"{WELFARE}/politecnico_auth.php"
DASHBOARD = f"{WELFARE}/titolare3/index.php"
ACTION_URL = f"{WELFARE}/titolare3/titolare_exe.php"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
MAX_STEPS = 10
TOTP_PERIOD = 30
TOTP_MIN_REMAINING = 4  # seconds; don't submit a code that's about to expire

# Input types a person would type into.
_TYPABLE = {"text", "number", "tel", "password", ""}
_OTP_HINT = re.compile(r"otp|totp|token|code|codice|pin|verif", re.I)
_ERROR_CLASS = re.compile(r"error|errore|alert|warning|jaf-message|messag", re.I)
_TOKEN_RESPONSE = re.compile(r"(\S+)\|(\d{4,12})")


class WelfareError(Exception):
    """An error whose message is safe to show to users."""


class LoginError(WelfareError):
    pass


@dataclass
class Profile:
    """One matricola offered on Polimi's "Selezione della matricola" page."""

    matricola: str
    details: str  # e.g. "Studente, Attivo"
    href: str

    @property
    def label(self) -> str:
        return f"{self.matricola} – {self.details}" if self.details else self.matricola


class ProfileChoiceNeeded(WelfareError):
    """The account has several matricole and none (or an unavailable one) was chosen."""

    def __init__(self, profiles: list[Profile]):
        self.profiles = profiles
        super().__init__(
            "This Polimi account has more than one matricola ("
            + ", ".join(p.label for p in profiles)
            + "). Choose one with /matricola in a private chat with the bot."
        )


@dataclass
class MealToken:
    number: str


# ---------------------------------------------------------------------------
# Authenticator secrets / codes
# ---------------------------------------------------------------------------

def normalize_secret(raw: str) -> str:
    """Accept a base32 secret (spaces/dashes allowed) or an otpauth:// URI."""
    raw = raw.strip()
    if raw.lower().startswith("otpauth://"):
        qs = parse_qs(urlparse(raw).query)
        if "secret" not in qs:
            raise ValueError("That otpauth:// link has no secret in it.")
        raw = qs["secret"][0]
    secret = re.sub(r"[\s-]", "", raw).upper().rstrip("=")
    try:
        base64.b32decode(secret + "=" * (-len(secret) % 8))
    except Exception:
        raise ValueError("That doesn't look like an authenticator secret key (base32 letters A-Z and digits 2-7).")
    if len(secret) < 16:
        raise ValueError("That secret key is too short; it is usually 16-32 characters.")
    return secret


_last_totp_step: dict[str, int] = {}


async def fresh_totp(secret: str) -> str:
    """Return a TOTP code that has not been used yet and won't expire mid-login.

    Login servers usually refuse a code that was already used, so if this
    secret already used the current 30 s window we wait for the next one.
    """
    totp = pyotp.TOTP(secret, interval=TOTP_PERIOD)
    while True:
        now = time.time()
        step = int(now // TOTP_PERIOD)
        remaining = TOTP_PERIOD - (now % TOTP_PERIOD)
        if step != _last_totp_step.get(secret) and remaining > TOTP_MIN_REMAINING:
            _last_totp_step[secret] = step
            return totp.at(now)
        await asyncio.sleep(remaining + 0.5)


# ---------------------------------------------------------------------------
# HTML form helpers
# ---------------------------------------------------------------------------

def _input_type(tag: Tag) -> str:
    default = "submit" if tag.name == "button" else "text"
    return (tag.get("type") or default).lower()


def _form_fields(form: Tag) -> dict[str, str]:
    """Collect the values a browser would submit (excluding submit buttons)."""
    data: dict[str, str] = {}
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name:
            continue
        if el.name == "select":
            opt = el.find("option", selected=True) or el.find("option")
            data[name] = (opt.get("value") or opt.get_text(strip=True)) if opt else ""
            continue
        if el.name == "textarea":
            data[name] = el.get_text()
            continue
        kind = _input_type(el)
        if kind in {"submit", "button", "image", "reset", "file"}:
            continue
        if kind in {"checkbox", "radio"} and not el.has_attr("checked"):
            continue
        data[name] = el.get("value", "")
    return data


def _default_submit(form: Tag) -> tuple[str, str] | None:
    """The submit button a browser would use when pressing Enter."""
    for el in form.find_all(["button", "input"]):
        if _input_type(el) == "submit" and el.get("name") and not el.get("formaction"):
            return el["name"], el.get("value", "")
    return None


def _typable_inputs(form: Tag) -> list[Tag]:
    return [
        el for el in form.find_all("input")
        if el.get("name") and _input_type(el) in _TYPABLE
    ]


def _page_error(soup: BeautifulSoup) -> str:
    texts = []
    for el in soup.find_all(class_=_ERROR_CLASS):
        text = " ".join(el.get_text(" ", strip=True).split())
        if text and text not in texts:
            texts.append(text)
    return " / ".join(texts)[:300]


def _has_autosubmit_script(soup: BeautifulSoup) -> bool:
    return any(".submit()" in (s.string or "") for s in soup.find_all("script"))


def _classify(soup: BeautifulSoup) -> tuple[str, Tag | None, str | None]:
    """Return (kind, form, otp_field_name) for the current page.

    kind is one of: "login", "auto", "otp", "unknown".
    """
    forms = soup.find_all("form")

    for form in forms:
        names = {el.get("name") for el in form.find_all("input")}
        if "login" in names and "password" in names:
            return "login", form, None

    if _has_autosubmit_script(soup):
        for form in forms:
            typable = _typable_inputs(form)
            if form.get("action") and all(el.get("value") for el in typable):
                return "auto", form, None

    otp_candidates: list[tuple[int, Tag, Tag]] = []
    for form in forms:
        for el in _typable_inputs(form):
            if el.get("value"):
                continue
            score = 0
            hint_text = " ".join(
                str(el.get(attr, "")) for attr in ("name", "id", "placeholder", "autocomplete", "aria-label")
            )
            if _OTP_HINT.search(hint_text):
                score += 2
            if el.get("inputmode") == "numeric" or _input_type(el) in {"number", "tel"}:
                score += 1
            if el.get("maxlength") in {"6", "8"}:
                score += 1
            otp_candidates.append((score, form, el))
    if otp_candidates:
        otp_candidates.sort(key=lambda c: c[0], reverse=True)
        best_score, form, el = otp_candidates[0]
        # Only one empty field on the page, or a clearly-named one.
        if best_score >= 2 or len(otp_candidates) == 1:
            return "otp", form, el["name"]

    for form in forms:
        if form.get("action") and not _typable_inputs(form) and form.find("input", type="hidden"):
            return "auto", form, None

    return "unknown", None, None


# ---------------------------------------------------------------------------
# Login + token
# ---------------------------------------------------------------------------

class _DebugDump:
    def __init__(self, directory: Path | None, label: str):
        self.dir = directory
        self.prefix = f"{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9]+', '_', label) or 'user'}"

    def save(self, step: int, resp: httpx.Response) -> None:
        if not self.dir:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{self.prefix}-step{step}.html"
        path.write_text(f"<!-- {resp.status_code} {resp.url} -->\n{resp.text}", encoding="utf-8")
        log.info("debug: saved %s", path)


def _find_profiles(soup: BeautifulSoup, base_url: str) -> list[Profile]:
    """Parse the matricola-selection table: one link per row, other cells describe it."""
    profiles: list[Profile] = []
    for table in soup.find_all("table"):
        header = " ".join(table.get_text(" ", strip=True).split()[:12]).lower()
        if "matricola" not in header:
            continue
        for row in table.find_all("tr"):
            link = row.find("a", href=True)
            if not link:
                continue
            href = link["href"].strip()
            if href.lower().startswith(("javascript:", "#")):
                continue
            matricola = " ".join(link.get_text(" ", strip=True).split())
            others = [
                " ".join(cell.get_text(" ", strip=True).split())
                for cell in row.find_all(["td", "th"])
                if not cell.find("a")
            ]
            profiles.append(Profile(matricola, ", ".join(c for c in others if c), urljoin(base_url, href)))
    return profiles


def _pick_profile(profiles: list[Profile], wanted: str | None) -> Profile:
    if wanted:
        for p in profiles:
            if p.matricola.lower() == wanted.lower():
                return p
        raise ProfileChoiceNeeded(profiles)  # saved matricola no longer offered
    if len(profiles) == 1:
        return profiles[0]
    raise ProfileChoiceNeeded(profiles)


def _describe_page(resp: httpx.Response, soup: BeautifulSoup) -> str:
    """A log-safe summary of a page: structure and visible headings, never field values."""
    parts = [f"{resp.status_code} {resp.url.host}{resp.url.path}"]
    if soup.title:
        parts.append(f"title={soup.title.get_text(' ', strip=True)[:100]!r}")
    headings = [" ".join(h.get_text(" ", strip=True).split())[:100] for h in soup.find_all(["h1", "h2", "h3", "legend", "label"])]
    if headings := [h for h in headings if h][:12]:
        parts.append(f"headings={headings}")
    if error := _page_error(soup):
        parts.append(f"messages={error!r}")
    for i, form in enumerate(soup.find_all("form")):
        fields = [
            f"{el.get('name') or el.get('id') or '?'}:{_input_type(el) if el.name != 'select' else 'select'}"
            for el in form.find_all(["input", "select", "textarea", "button"])
            if el.get("name") or el.get("id")
        ]
        action = urlparse(urljoin(str(resp.url), form.get("action") or "")).path
        parts.append(f"form{i}({form.get('method', 'get')} {action}): {fields[:25]}")
    links = []
    for a in soup.find_all("a", href=True)[:20]:
        href = a["href"].strip()
        target = href.split(":", 1)[0] + ":…" if href.lower().startswith("javascript:") else urlparse(href).path
        links.append(f"{' '.join(a.get_text(' ', strip=True).split())[:40]!r}->{target}")
    if links:
        parts.append(f"links={links}")
    return " | ".join(parts)


def _on_welfare(resp: httpx.Response) -> bool:
    return resp.url.host == "login.360welfare.it"


async def _submit(client: httpx.AsyncClient, resp: httpx.Response, form: Tag, data: dict[str, str]) -> httpx.Response:
    url = urljoin(str(resp.url), form.get("action") or str(resp.url))
    if (form.get("method") or "get").lower() == "post":
        return await client.post(url, data=data, headers={"Referer": str(resp.url)})
    return await client.get(url, params=data, headers={"Referer": str(resp.url)})


async def _login(
    client: httpx.AsyncClient, codice: str, password: str, secret: str, profile: str | None, dump: _DebugDump
) -> None:
    resp = await client.get(AUTH_START)
    sent_credentials = sent_otp = chose_profile = False

    for step in range(MAX_STEPS):
        dump.save(step, resp)
        resp.raise_for_status()

        if _on_welfare(resp) and resp.url.path.startswith("/titolare3/"):
            return

        soup = BeautifulSoup(resp.text, "html.parser")

        # Accounts with several matricole get a "Selezione della matricola" table of links.
        profiles = _find_profiles(soup, str(resp.url)) if sent_credentials else []
        if profiles:
            if chose_profile:
                raise LoginError("Polimi showed the matricola choice again after choosing one.")
            choice = _pick_profile(profiles, profile)
            log.debug("step %d: choosing matricola %s", step, choice.matricola)
            resp = await client.get(choice.href, headers={"Referer": str(resp.url)})
            chose_profile = True
            continue

        kind, form, otp_field = _classify(soup)
        log.debug("step %d: %s at %s", step, kind, resp.url)

        if kind == "unknown":
            if _on_welfare(resp) and sent_credentials:
                return  # back on 360 Welfare but not on the dashboard; try the token call anyway
            stage = "after the code" if sent_otp else "after the password" if sent_credentials else "before the password"
            log.warning(
                "unexpected login page %s (step %d): %s",
                stage, step, _describe_page(resp, soup),
            )
            title = soup.title.get_text(" ", strip=True)[:80] if soup.title else ""
            raise LoginError(
                f"Unexpected page during login {stage} ({resp.url.host}{resp.url.path}"
                + (f", “{title}”" if title else "")
                + "). The bot admin can see details in the logs."
            )

        assert form is not None
        data = _form_fields(form)

        if kind == "login":
            if sent_credentials:
                detail = _page_error(soup)
                raise LoginError("Polimi rejected the Codice Persona or password." + (f" ({detail})" if detail else ""))
            data["login"] = codice
            data["password"] = password
            sent_credentials = True
        elif kind == "otp":
            if sent_otp:
                detail = _page_error(soup)
                raise LoginError("Polimi rejected the authenticator code. Check the secret key." + (f" ({detail})" if detail else ""))
            assert otp_field is not None
            data[otp_field] = await fresh_totp(secret)
            sent_otp = True

        button = _default_submit(form)
        if button:
            data.setdefault(button[0], button[1])
        resp = await _submit(client, resp, form, data)

    raise LoginError("Login took too many steps; the Polimi login flow may have changed.")


_user_locks: dict[str, asyncio.Lock] = {}


async def get_meal_token(
    codice: str,
    password: str,
    secret: str,
    *,
    profile: str | None = None,
    label: str = "",
    debug_dir: Path | None = None,
) -> MealToken:
    """Log in from scratch and generate one meal token.

    `profile` is the matricola to pick for accounts that have several. Without
    it, such accounts raise ProfileChoiceNeeded listing the options.
    """
    lock = _user_locks.setdefault(codice, asyncio.Lock())
    async with lock:
        dump = _DebugDump(debug_dir, label or codice)
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(30.0),
            headers={"User-Agent": USER_AGENT, "Accept-Language": "it-IT,it;q=0.9,en;q=0.8"},
        ) as client:
            try:
                await _login(client, codice, password, secret, profile, dump)
                resp = await client.get(
                    ACTION_URL,
                    params={"azione": "GENERA_TOKEN"},
                    headers={"X-Requested-With": "XMLHttpRequest", "Referer": DASHBOARD},
                )
                dump.save(99, resp)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise WelfareError(f"Network error talking to {exc.request.url.host}: {type(exc).__name__}") from exc

            match = _TOKEN_RESPONSE.fullmatch(resp.text.strip())
            if not match:
                raise WelfareError("Logged in, but 360 Welfare did not return a token (session not accepted?).")
            return MealToken(number=match.group(2))
