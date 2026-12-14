"""
Just Eat courier signup watcher (Ferrara + Bologna by default).

Reads the vehicle options that the signup form offers for each city and sends a
Telegram message when they change, e.g. when "Driver E-Bike" becomes available.

The options for every Italian city live in the page HTML (window.language ->
city_options -> form_questions -> vehicle_type -> options), so one download
covers all cities and no form filling is needed.

Environment variables:
  TELEGRAM_BOT_TOKEN   bot token from @BotFather
  TELEGRAM_CHAT_ID     your chat id
  CITY_SLUGS           optional, comma-separated, default "ferrara,bologna"
  FORCE_NOTIFY         optional, "1" = always send the current status (test run)
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

CITIES = [
    c.strip().lower()
    for c in (os.environ.get("CITY_SLUGS") or "ferrara,bologna").split(",")
    if c.strip()
]
PAGE_URL = "https://www.justeat.it/en/courier/form?city={city}"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
MARKER = "window.language = "

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9,it;q=0.8",
}


def fetch_html(attempts: int = 3) -> str:
    url = PAGE_URL.format(city=CITIES[0])
    last_err = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=40) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception as e:  # network errors, 403, 5xx ...
            last_err = e
            if i < attempts - 1:
                time.sleep(20)
    raise RuntimeError(f"Could not download the page: {last_err}")


def parse_language(html: str) -> dict:
    start = html.find(MARKER)
    if start == -1:
        raise RuntimeError("window.language not found in the page (site layout changed?)")
    data, _ = json.JSONDecoder().raw_decode(html[start + len(MARKER):])
    return data


def vehicle_options(data: dict, slug: str) -> dict:
    city = next((c for c in data.get("city_options", []) if c.get("slug") == slug), None)
    if city is None:
        raise RuntimeError(f"City '{slug}' not found in the page data")
    for q in city.get("form_questions") or []:
        fq = q.get("form_question") or {}
        if fq.get("data_key") == "vehicle_type":
            opts = q.get("options") or {}
            return {str(k): bool(v) for k, v in opts.items()}
    raise RuntimeError(f"Vehicle question not found for '{slug}'")


def is_bike(name: str) -> bool:
    return "bike" in name.lower()


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
            return state if isinstance(state, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def send_telegram(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[telegram not configured] " + text)
        return
    body = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    ).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Telegram error {resp.status}")


def status_lines(options: dict) -> str:
    return "\n".join(f"{'✅' if on else '❌'} {name}" for name, on in sorted(options.items()))


def city_message(slug: str, options: dict, previous, force: bool):
    """Message for one city, or None if nothing worth sending."""
    name = slug.capitalize()
    url = PAGE_URL.format(city=slug)
    newly_open = [k for k, v in options.items() if v and not (previous or {}).get(k)]
    bike_newly_open = [k for k in newly_open if is_bike(k)]

    if previous is None or force:
        return f"📍 {name}\n" + status_lines(options) + f"\n{url}"
    if bike_newly_open:
        return (
            f"🚨🚨 {name} : گزینه دوچرخه باز شد! سریع ثبت‌نام کن:\n"
            + "\n".join(f"👉 {k}" for k in bike_newly_open)
            + f"\n\n{url}\n\nوضعیت کامل:\n"
            + status_lines(options)
        )
    if options != previous:
        closed = [k for k, v in previous.items() if v and not options.get(k)]
        msg = f"ℹ️ {name} : گزینه‌های وسیله تغییر کرد.\n"
        if newly_open:
            msg += "باز شد: " + ", ".join(newly_open) + "\n"
        if closed:
            msg += "بسته شد: " + ", ".join(closed) + "\n"
        return msg + "\n" + status_lines(options) + f"\n{url}"
    return None


def main() -> int:
    state = load_state()
    prev_cities = state.get("cities") or {}
    force = os.environ.get("FORCE_NOTIFY", "") == "1"
    new_state = {"cities": dict(prev_cities), "error": False}
    messages, errors = [], []

    try:
        data = parse_language(fetch_html())
    except Exception as e:
        data = None
        errors.append(str(e))

    if data is not None:
        for slug in CITIES:
            try:
                options = vehicle_options(data, slug)
            except Exception as e:
                errors.append(str(e))
                continue
            print(slug, json.dumps(options))
            msg = city_message(slug, options, prev_cities.get(slug), force)
            if msg:
                messages.append(msg)
            new_state["cities"][slug] = options

    if errors:
        print("ERROR:", errors)
        new_state["error"] = True
        if not state.get("error"):
            messages.append(
                "⚠️ ربات Just Eat نتوانست بررسی را کامل کند:\n"
                + "\n".join(errors)
                + "\nاگر چند ساعت ادامه پیدا کرد، یعنی سایت تغییر کرده یا ربات را بلاک کرده."
            )
    elif state.get("error"):
        messages.append("✅ ربات دوباره کار می‌کند.")

    first_run = not prev_cities
    if messages:
        if first_run or force:
            messages.insert(0, "🤖 ربات Just Eat فعال است. وضعیت فعلی وسیله‌ها:")
        send_telegram("\n\n".join(messages))

    if new_state != state:
        save_state(new_state)
    # Always exit 0 so GitHub doesn't email a failure every 10 minutes;
    # the Telegram warning is the alert.
    return 0


if __name__ == "__main__":
    sys.exit(main())
