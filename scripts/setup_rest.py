"""
scripts/setup_rest.py

Finishes Uncle Jay Knows setup (everything except Ollama and alert channels):

  1. Checks Python, the virtual environment, the install and the spaCy model
  2. Creates .env if needed and asks for each missing API key (Enter = skip)
  3. Adds the Etsy source to config/sources/commerce.yaml (if missing)
  4. Lets you set your own watchlist terms and brands
  5. Tests the keys (scripts/check_keys.py)
  6. Optionally pings every source (trend validate, ~2 min)
  7. Takes a first backup (backups then run nightly under `trend run`)
  8. Windows: starts `trend run --serve` automatically at logon (Task Scheduler)
  9. Windows: stops the PC sleeping while plugged in
 10. Shows what's left to do

Run from the project folder with the venv active:

    python scripts/setup_rest.py              # everything, asks before each change
    python scripts/setup_rest.py --all-keys   # also re-enter keys that are already set
    python scripts/setup_rest.py --task-only  # only the auto-start task (e.g. in an Administrator terminal)
    python scripts/setup_rest.py --yes        # accept every yes/no question (key prompts still shown)

Safe to run again: it only changes what you confirm. .env and YAML files keep their comments;
a .bak copy is written before each file is changed.
"""
from __future__ import annotations

import argparse
import getpass
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from rich.console import Console
    from rich.progress_bar import ProgressBar
    from rich.table import Table
except ImportError:                                   # before `pip install -e .`
    print("rich is not installed. Activate the venv and run: pip install -e \".[dev,sources]\"")
    raise SystemExit(1) from None

console = Console()
IS_WIN = platform.system() == "Windows"
TASK_NAME = "TrendingAgent"
STEPS = 10

# (env name, label, where to get it, secret?, validator regex or None, hint on mismatch)
KEYS: list[tuple[str, str, str, bool, str | None, str]] = [
    ("CONTACT_EMAIL", "Contact email (required for Wikipedia, SEC)", "your email", False,
     r"[^@\s]+@[^@\s]+\.[^@\s]+", "must look like name@example.com"),
    ("GITHUB_TOKEN", "GitHub token", "github.com > Settings > Developer settings > Tokens (classic), no scopes", True,
     r"(ghp_|github_pat_)\S+", "GitHub tokens start with ghp_ or github_pat_"),
    ("GUARDIAN_API_KEY", "Guardian", "open-platform.theguardian.com/access", True, r"[0-9a-f-]{20,}", ""),
    ("NYT_API_KEY", "New York Times", "developer.nytimes.com > Apps > your app > API Keys > Key", True,
     r"(?![0-9a-f]{8}-[0-9a-f]{4}-)[A-Za-z0-9]{20,}", "that looks like the App ID (a UUID); copy the Key instead"),
    ("YOUTUBE_API_KEY", "YouTube", "console.cloud.google.com > YouTube Data API v3 > Credentials", True,
     r"AIza\S{30,}", "Google API keys start with AIza"),
    ("TWITCH_CLIENT_ID", "Twitch client ID", "dev.twitch.tv/console/apps", False, None, ""),
    ("TWITCH_CLIENT_SECRET", "Twitch client secret", "same app > New Secret", True, None, ""),
    ("TMDB_API_KEY", "TMDB", "themoviedb.org > Settings > API (the API Key, not the token)", True,
     r"[0-9a-f]{32}", "TMDB v3 keys are 32 hex characters"),
    ("LASTFM_API_KEY", "Last.fm", "last.fm/api/account/create", True, r"[0-9a-f]{32}", "Last.fm keys are 32 hex characters"),
    ("CMC_API_KEY", "CoinMarketCap", "pro.coinmarketcap.com (Basic plan)", True, None, ""),
    ("FRED_API_KEY", "FRED", "fredaccount.stlouisfed.org > API Keys", True, r"[0-9a-f]{32}", "FRED keys are 32 lowercase hex characters"),
    ("DATA_GOV_API_KEY", "api.data.gov (Congress, FDA)", "api.data.gov/signup", True, r"[A-Za-z0-9]{40}", "data.gov keys are 40 characters"),
    ("USAJOBS_API_KEY", "USAJobs key", "developer.usajobs.gov", True, None, ""),
    ("USAJOBS_EMAIL", "USAJobs email (the one you registered)", "", False, r"[^@\s]+@[^@\s]+\.[^@\s]+", "must be an email"),
    ("ADZUNA_APP_ID", "Adzuna app ID", "developer.adzuna.com > API Access Details", False, None, ""),
    ("ADZUNA_APP_KEY", "Adzuna app key", "same page", True, None, ""),
    ("TICKETMASTER_API_KEY", "Ticketmaster (Consumer Key)", "developer.ticketmaster.com > My Apps", True, None, ""),
    ("ETSY_API_KEY", "Etsy keystring", "etsy.com/developers/your-apps", True, None, ""),
    ("ETSY_SHARED_SECRET", "Etsy shared secret", "same page", True, None, ""),
    ("EBAY_CLIENT_ID", "eBay App ID (Production)", "developer.ebay.com > Application Keysets", False, None, ""),
    ("EBAY_CLIENT_SECRET", "eBay Cert ID (Production)", "same page", True, None, ""),
    ("REDDIT_CLIENT_ID", "Reddit client ID (after approval)", "reddit.com/prefs/apps", False, None, ""),
    ("REDDIT_CLIENT_SECRET", "Reddit secret", "same page", True, None, ""),
    ("STACKEXCHANGE_KEY", "Stack Exchange key (optional)", "stackapps.com", False, None, ""),
]

ETSY_YAML = '''
# Etsy: new listings for your watchlist terms (free key: etsy.com/developers/your-apps)
- id: etsy_watch
  type: json_api
  tier: FREE-API
  title_is_term: true
  schedule: "daily 13:15"
  auth_env: [ETSY_API_KEY, ETSY_SHARED_SECRET]
  rate_limit: { per_second: 2 }
  url: "https://api.etsy.com/v3/application/listings/active"
  lang: en
  params:
    iterate_from: terms
    query: { keywords: "{item}", sort_on: created, sort_order: desc, limit: 100 }
    headers: { x-api-key: "${ETSY_API_KEY}:${ETSY_SHARED_SECRET}" }
    items_path: "$.results"
    title_template: "{item}"
    mapping:
      native_id: "$.listing_id"
      title: "$.title"
      text: "$.title"
      url: "$.url"
      published_at: "$.created_timestamp"
      metrics.likes: "$.num_favorers"
      metrics.views: "$.views"
'''

done: list[tuple[str, str]] = []           # (step, result) for the summary
todo: list[str] = []


# ------------------------------------------------------------------ helpers --

def step(n: int, title: str) -> None:
    console.print()
    console.print(ProgressBar(total=STEPS, completed=n - 1, width=40), f" [bold]Step {n}/{STEPS}[/] {title}")


def ask_yes(question: str, default: bool, auto_yes: bool) -> bool:
    if auto_yes:
        console.print(f"{question} [dim](yes: --yes)[/]")
        return True
    hint = "Y/n" if default else "y/N"
    try:
        ans = input(f"{question} [{hint}] ").strip().lower()
    except EOFError:
        return default
    return default if not ans else ans in ("y", "yes")


def backup_file(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))


def run(cmd: list[str], **kw) -> int:
    console.print(f"[dim]$ {' '.join(cmd)}[/]")
    return subprocess.call(cmd, cwd=ROOT, **kw)


def trend_cmd() -> list[str]:
    return [sys.executable, "-m", "trending_agent"]


def mask(v: str) -> str:
    return "" if not v else (v[:3] + "…" + v[-2:] if len(v) > 8 else "set")


# ------------------------------------------------------------- .env helpers --

def read_env(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    vals: dict[str, str] = {}
    for ln in lines:
        m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*)$", ln)
        if m:
            vals[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return lines, vals


def write_env(path: Path, lines: list[str], updates: dict[str, str]) -> None:
    seen = set()
    out = []
    for ln in lines:
        m = re.match(r"\s*([A-Z0-9_]+)\s*=", ln)
        if m and m.group(1) in updates:
            out.append(f"{m.group(1)}={updates[m.group(1)]}")
            seen.add(m.group(1))
        else:
            out.append(ln)
    extra = [k for k in updates if k not in seen]
    if extra:
        out += ["", f"# added by setup_rest.py {datetime.now():%Y-%m-%d}"] + [f"{k}={updates[k]}" for k in extra]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


# ---------------------------------------------------------- watchlist edits --

def watch_items(text: str, group: str) -> list[str]:
    m = re.search(rf"(?m)^{group}:\s*\n((?:[ \t]+-.*\n?|[ \t]*#.*\n?|[ \t]*\n)*)", text)
    if not m:
        return []
    items = []
    for ln in m.group(1).splitlines():
        mm = re.match(r"\s+-\s+(.*?)\s*(#.*)?$", ln)
        if not mm:
            continue
        val = mm.group(1)
        t = re.search(r"term:\s*([^,}]+)", val)
        items.append((t.group(1) if t else val).strip().strip('"\''))
    return items


def watch_add(text: str, group: str, names: list[str]) -> str:
    m = re.search(rf"(?m)^{group}:\s*\n((?:[ \t]+-.*\n?|[ \t]*#.*\n?)*)", text)
    if not m:
        return text.rstrip() + f"\n\n{group}:\n" + "".join(f"  - {n}\n" for n in names)
    end = m.end(1)
    block = text[m.start(1):end]
    if block and not block.endswith("\n"):
        block += "\n"
    return text[:m.start(1)] + block + "".join(f"  - {n}\n" for n in names) + text[end:]


def watch_remove(text: str, names: list[str]) -> str:
    for n in names:
        pat = rf"(?m)^[ \t]+-[ \t]+(?:\{{\s*term:\s*)?[\"']?{re.escape(n)}[\"']?(?:\s*,.*?\}}|\s*\}})?[ \t]*(#.*)?\n"
        text = re.sub(pat, "", text, count=1, flags=re.IGNORECASE)
    return text


# -------------------------------------------------------------------- steps --

def s1_environment(auto_yes: bool) -> bool:
    step(1, "Environment")
    ok = True
    py = sys.version_info
    console.print(f"Python {py.major}.{py.minor}.{py.micro}", "[green]OK[/]" if py >= (3, 12) else "[red]needs 3.12+[/]")
    ok &= py >= (3, 12)
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    console.print("Virtual environment:", "[green]active[/]" if in_venv else
                  "[yellow]not active[/] (run .venv\\Scripts\\Activate.ps1 first)")
    if importlib.util.find_spec("trending_agent") is None or importlib.util.find_spec("apscheduler") is None:
        console.print("[yellow]Package not installed.[/]")
        if ask_yes("Install now (pip install -e \".[dev,sources]\")?", True, auto_yes):
            ok &= run([sys.executable, "-m", "pip", "install", "-e", ".[dev,sources]"]) == 0
    else:
        console.print("Package: [green]installed[/]")
    if importlib.util.find_spec("en_core_web_sm") is None:
        console.print("[yellow]spaCy model en_core_web_sm missing[/]")
        if ask_yes("Download it now (~13 MB)?", True, auto_yes):
            ok &= run([sys.executable, "-m", "spacy", "download", "en_core_web_sm"]) == 0
    else:
        console.print("spaCy model: [green]installed[/]")
    done.append(("Environment", "OK" if ok else "problems: see above"))
    return ok


def s2_keys(all_keys: bool) -> None:
    step(2, "API keys (.env)")
    env_path, example = ROOT / ".env", ROOT / ".env.example"
    if not env_path.exists():
        if example.exists():
            shutil.copy2(example, env_path)
            console.print("Created .env from .env.example")
        else:
            env_path.write_text("", encoding="utf-8")
    lines, vals = read_env(env_path)
    console.print("For each key: paste it and press Enter. [bold]Enter alone[/] skips (keeps what's there), "
                  "[bold]-[/] clears it. Secrets aren't shown while typing.")
    updates: dict[str, str] = {}
    asked = 0
    for name, label, where, secret, pattern, hint in KEYS:
        current = vals.get(name, "")
        if current and not all_keys:
            continue
        asked += 1
        prompt = f"{label}" + (f" [dim]({where})[/]" if where else "") + (f" [current: {mask(current)}]" if current else "")
        console.print(prompt)
        while True:
            try:
                v = (getpass.getpass("  > ") if secret else input("  > ")).strip().strip('"').strip("'")
            except EOFError:
                v = ""
            if v == "-":
                updates[name] = ""
                break
            if not v:
                break
            if pattern and not re.fullmatch(pattern, v):
                console.print(f"  [yellow]Hmm: {hint}.[/] Keep it anyway? [y/N] ", end="")
                if input().strip().lower() not in ("y", "yes"):
                    continue
            updates[name] = v
            break
    if updates:
        backup_file(env_path)
        write_env(env_path, lines, updates)
    _, vals = read_env(env_path)
    have = sum(1 for k, *_ in KEYS if vals.get(k))
    console.print(f"{len([u for u in updates.values() if u])} keys saved; {have}/{len(KEYS)} keys set"
                  + ("" if asked else " (all set; use --all-keys to change them)"))
    done.append((".env keys", f"{have}/{len(KEYS)} set"))
    if not vals.get("CONTACT_EMAIL"):
        todo.append("Set CONTACT_EMAIL in .env (Wikipedia returns 403 without it)")
    if not vals.get("REDDIT_CLIENT_ID"):
        todo.append("Reddit: wait for API approval, then add REDDIT_CLIENT_ID / SECRET (rerun this script)")


def s3_etsy(auto_yes: bool) -> None:
    step(3, "Etsy source")
    path = ROOT / "config" / "sources" / "commerce.yaml"
    text = path.read_text(encoding="utf-8") if path.exists() else "# config/sources/commerce.yaml\n"
    if "id: etsy_watch" in text:
        console.print("etsy_watch already configured")
        done.append(("Etsy source", "already there"))
        return
    if ask_yes("Add the etsy_watch source (new Etsy listings for your watchlist terms)?", True, auto_yes):
        backup_file(path)
        path.write_text(text.rstrip() + "\n" + ETSY_YAML, encoding="utf-8")
        console.print("[green]Added[/] to config/sources/commerce.yaml")
        done.append(("Etsy source", "added"))
    else:
        done.append(("Etsy source", "skipped"))


def s4_watchlist(auto_yes: bool) -> None:
    step(4, "Watchlist")
    path = ROOT / "config" / "watchlists.yaml"
    text = path.read_text(encoding="utf-8")
    terms, brands = watch_items(text, "terms"), watch_items(text, "brands")
    console.print(f"[bold]Terms[/] ({len(terms)}): {', '.join(terms)}")
    console.print(f"[bold]Brands[/] ({len(brands)}): {', '.join(brands)}")
    console.print("These drive Watchlist movers and alerts in the report, and the SEC, Adzuna, Etsy and eBay searches.")
    if auto_yes or not ask_yes("Edit them now?", True, False):
        done.append(("Watchlist", f"{len(terms)} terms, {len(brands)} brands (unchanged)"))
        return

    def ask_list(q: str) -> list[str]:
        try:
            raw = input(f"{q} (comma-separated, Enter = none): ").strip()
        except EOFError:
            raw = ""
        return [x.strip() for x in raw.split(",") if x.strip()]

    remove = ask_list("Remove which (exact names from the lists above)")
    add_terms = [t for t in ask_list("Add terms (topics, products, ideas)") if t.lower() not in {x.lower() for x in terms}]
    add_brands = [b for b in ask_list("Add brands (companies, people)") if b.lower() not in {x.lower() for x in brands}]
    if not (remove or add_terms or add_brands):
        done.append(("Watchlist", "unchanged"))
        return
    backup_file(path)
    text = watch_remove(text, remove)
    if add_terms:
        text = watch_add(text, "terms", add_terms)
    if add_brands:
        text = watch_add(text, "brands", add_brands)
    path.write_text(text, encoding="utf-8")
    import yaml
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as e:
        shutil.copy2(path.with_name(path.name + ".bak"), path)
        console.print(f"[red]Edit produced invalid YAML, restored the original:[/] {e}")
        done.append(("Watchlist", "edit failed, restored"))
        return
    terms, brands = watch_items(text, "terms"), watch_items(text, "brands")
    console.print(f"[green]Saved.[/] Now {len(terms)} terms, {len(brands)} brands.")
    done.append(("Watchlist", f"-{len(remove)} +{len(add_terms) + len(add_brands)} -> {len(terms)} terms, {len(brands)} brands"))


def s5_check_keys() -> None:
    step(5, "Testing keys (Ollama and alert channels are checked separately)")
    import importlib.util as iu
    spec = iu.spec_from_file_location("check_keys", ROOT / "scripts" / "check_keys.py")
    ck = iu.module_from_spec(spec)
    spec.loader.exec_module(ck)
    names = [n for n in ck.CHECKS if n not in ("ollama", "discord_webhook")]
    code = run([sys.executable, str(ROOT / "scripts" / "check_keys.py"), "--only", *names])
    done.append(("Key test", "all OK" if code == 0 else "some FAIL: see table above"))
    if code:
        todo.append("Fix the keys marked FAIL (python scripts/check_keys.py), then rerun this script")


def s6_validate(auto_yes: bool, do_validate: bool) -> None:
    step(6, "Ping every source (optional, ~2 min, stores nothing)")
    if not do_validate and (auto_yes or not ask_yes("Run trend validate now?", False, False)):
        done.append(("Source check", "skipped (run: trend validate)"))
        return
    code = run(trend_cmd() + ["-q", "validate", "-w", "8"])
    done.append(("Source check", "all working" if code == 0 else "some errors: see table"))


def s7_backup() -> None:
    step(7, "First backup")
    code = run(trend_cmd() + ["-q", "backup"])
    if code == 0:
        done.append(("Backup", "done; nightly 03:45 under trend run (settings.yaml > backup)"))
    else:
        done.append(("Backup", "failed (is trend run running? stop it and run: trend backup)"))


def _task_xml(user: str) -> str:
    venv_trend = Path(sys.executable).with_name("trend.exe")
    cmd = str(venv_trend) if venv_trend.exists() else sys.executable
    args = "run --serve" if venv_trend.exists() else "-m trending_agent run --serve"
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Uncle Jay Knows: collect, score, report and serve the local API (trend run --serve)</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{esc(user)}</UserId>
      <Delay>PT1M</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{esc(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure><Interval>PT5M</Interval><Count>5</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{esc(cmd)}</Command>
      <Arguments>{esc(args)}</Arguments>
      <WorkingDirectory>{esc(str(ROOT))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def s8_task(auto_yes: bool) -> None:
    step(8, "Start automatically at logon")
    if not IS_WIN:
        console.print(f"Not Windows: add `cd {ROOT} && {' '.join(trend_cmd())} run --serve` to your login items, "
                      "a systemd user service, or use docker-compose.yml.")
        done.append(("Auto-start", "not Windows: manual"))
        return
    exists = subprocess.call(["schtasks", "/Query", "/TN", TASK_NAME], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL) == 0
    q = "Replace the existing Uncle Jay Knows task?" if exists else \
        "Create a Task Scheduler task that starts `trend run --serve` 1 minute after you log on?"
    if not ask_yes(q, True, auto_yes):
        done.append(("Auto-start", "skipped"))
        return
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', getpass.getuser())}".lstrip("\\")
    xml_path = ROOT / "TrendingAgent-task.xml"
    xml_path.write_text(_task_xml(user), encoding="utf-16")
    res = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path), "/F"],
                         capture_output=True, text=True, check=False)
    if res.returncode == 0:
        xml_path.unlink(missing_ok=True)
        console.print(f"[green]Task created.[/] It starts at your next logon; to start it now: "
                      f"[bold]schtasks /Run /TN {TASK_NAME}[/]")
        console.print("While it runs, stop it before using other trend commands: "
                      f"[bold]schtasks /End /TN {TASK_NAME}[/] (start again with /Run).")
        done.append(("Auto-start", f"task '{TASK_NAME}' at logon"))
    else:
        err = (res.stderr or res.stdout).strip()
        console.print(f"[yellow]Couldn't create the task:[/] {err}")
        console.print("Fix: open PowerShell as Administrator (right-click > Run as administrator), activate the venv, "
                      "and run: [bold]python scripts/setup_rest.py --task-only[/]")
        console.print(f"Or import [bold]{xml_path.name}[/] by hand: Task Scheduler > Action > Import Task.")
        done.append(("Auto-start", "needs Administrator: rerun with --task-only"))
        todo.append("Create the auto-start task: Administrator terminal -> python scripts/setup_rest.py --task-only")


def s9_power(auto_yes: bool) -> None:
    step(9, "Keep the PC awake while plugged in")
    if not IS_WIN:
        console.print("Not Windows: set your system to not sleep while Uncle Jay Knows runs.")
        done.append(("Sleep settings", "not Windows: manual"))
        return
    if not ask_yes("Set sleep and hibernate to Never when plugged in (screen can still turn off)?", True, auto_yes):
        done.append(("Sleep settings", "unchanged"))
        return
    codes = [subprocess.call(["powercfg", "/change", k, "0"]) for k in ("standby-timeout-ac", "hibernate-timeout-ac")]
    if all(c == 0 for c in codes):
        console.print("[green]Done.[/] On battery, normal sleep still applies.")
        done.append(("Sleep settings", "never sleep on AC power"))
    else:
        console.print("[yellow]powercfg failed.[/] Set it by hand: Settings > System > Power > Sleep: Never (plugged in).")
        done.append(("Sleep settings", "failed: set by hand"))
        todo.append("Settings > System > Power > Sleep when plugged in: Never")


def s10_summary() -> None:
    console.print()
    console.print(ProgressBar(total=STEPS, completed=STEPS, width=40), f" [bold]Step {STEPS}/{STEPS}[/] Summary")
    t = Table(title="Setup")
    t.add_column("Step", no_wrap=True)
    t.add_column("Result", overflow="fold")
    for name, res in done:
        t.add_row(name, res)
    console.print(t)
    console.print("[bold]Still yours to do:[/] Ollama + alert channels (see README), "
                  "and replace any starter watchlist terms you didn't change.")
    for item in todo:
        console.print(f"  - {item}")
    console.print("\nNext: [bold]trend backfill --days 30[/], then [bold]trend collect[/], [bold]trend report --open[/], "
                  "then start the scheduler (log off/on, or [bold]schtasks /Run /TN TrendingAgent[/], "
                  "or [bold]trend run --serve[/]).")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all-keys", action="store_true", help="also ask for keys that are already set")
    ap.add_argument("--yes", "-y", action="store_true", help="answer yes to every yes/no question")
    ap.add_argument("--validate", action="store_true", help="run trend validate without asking")
    ap.add_argument("--task-only", action="store_true", help="only create the auto-start task")
    args = ap.parse_args(argv)
    os.chdir(ROOT)
    console.rule("[bold]Uncle Jay Knows setup[/]")
    if args.task_only:
        s8_task(True)
        s10_summary()
        return 0
    if not s1_environment(args.yes):
        console.print("[red]Fix the environment problems above first, then rerun.[/]")
        return 1
    s2_keys(args.all_keys)
    s3_etsy(args.yes)
    s4_watchlist(args.yes)
    s5_check_keys()
    s6_validate(args.yes, args.validate)
    s7_backup()
    s8_task(args.yes)
    s9_power(args.yes)
    s10_summary()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped.[/] Nothing after the last finished step was changed.")
        raise SystemExit(130) from None
