import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional

from logger import log
from timezone_utils import WARSAW_TZ, now_warsaw, today_warsaw, format_warsaw, get_current_polish_tzname

DATA_DIR = Path(__file__).resolve().parent / "data"
PAUSE_STATE_FILE = DATA_DIR / "pause_state.json"


def load_pause_state() -> Dict[str, Any]:
    """Wczytuje aktualny stan przerwy świątecznej / wstrzymania bota z data/pause_state.json."""
    if not PAUSE_STATE_FILE.exists():
        return {"active": False}
    try:
        with open(PAUSE_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception as e:
        log(f"[!] Błąd wczytywania data/pause_state.json: {e}")
    return {"active": False}


def save_pause_state(state: Dict[str, Any]) -> None:
    """Zapisuje stan przerwy świątecznej do data/pause_state.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(PAUSE_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def get_resume_datetime(state: Optional[Dict[str, Any]] = None) -> Optional[datetime]:
    """Zwraca obiekt datetime (Europe/Warsaw) dokładnego terminu wznowienia działania bota."""
    if state is None:
        state = load_pause_state()
    raw = str(state.get("resume_at_warsaw", "")).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=WARSAW_TZ)
        return dt.astimezone(WARSAW_TZ)
    except Exception:
        return None


def get_pause_status(now: Optional[datetime] = None, resume_window_seconds: int = 5400) -> Dict[str, Any]:
    """
    Zwraca pełny status przerwy świątecznej:
    - active: czy flaga przerwy jest włączona w pliku stanu
    - is_paused: czy aktualny czas jest PRZED dokładną godziną wznowienia
    - needs_resume_action: czy przerwa była aktywna i właśnie wybiła (lub minęła) godzina wznowienia
    - in_resume_window: czy do wznowienia zostało <= resume_window_seconds (domyślnie 90 min)
    - seconds_remaining: ile sekund zostało do wznowienia
    """
    state = load_pause_state()
    now_pl = (now.astimezone(WARSAW_TZ) if now and now.tzinfo else now.replace(tzinfo=WARSAW_TZ)) if now else now_warsaw()
    active = bool(state.get("active", False))
    resume_dt = get_resume_datetime(state)

    if not active:
        return {
            "active": False,
            "is_paused": False,
            "needs_resume_action": False,
            "in_resume_window": False,
            "seconds_remaining": 0.0,
            "resume_dt": resume_dt,
            "resume_display": state.get("resume_display", ""),
            "reason": state.get("reason", ""),
            "state": state,
        }

    if resume_dt is None:
        # Przerwa bez daty końcowej — wstrzymany bezterminowo
        return {
            "active": True,
            "is_paused": True,
            "needs_resume_action": False,
            "in_resume_window": False,
            "seconds_remaining": float("inf"),
            "resume_dt": None,
            "resume_display": state.get("resume_display", "do odwołania"),
            "reason": state.get("reason", "Przerwa techniczna"),
            "state": state,
        }

    remaining = (resume_dt - now_pl).total_seconds()
    is_paused = remaining > 0
    needs_resume_action = remaining <= 0
    in_resume_window = is_paused and (0 < remaining <= resume_window_seconds)

    return {
        "active": True,
        "is_paused": is_paused,
        "needs_resume_action": needs_resume_action,
        "in_resume_window": in_resume_window,
        "seconds_remaining": max(0.0, remaining),
        "resume_dt": resume_dt,
        "resume_display": state.get("resume_display") or format_warsaw(resume_dt),
        "reason": state.get("reason", "Przerwa świąteczna"),
        "state": state,
    }


def is_holiday_paused(now: Optional[datetime] = None) -> bool:
    """Szybka weryfikacja, czy bot jest aktualnie wstrzymany (przed dokładną godziną wznowienia)."""
    return bool(get_pause_status(now=now)["is_paused"])


def wait_until_exact_resume(max_wait_seconds: int = 5400) -> bool:
    """
    Wbudowany zegar wznowienia po przerwie świątecznej:
    Jeśli do godziny wznowienia (np. 2027-01-04 01:15:00 CET) pozostało <= max_wait_seconds,
    czeka z dokładnością co do sekundy i zwraca True dokładnie o wyznaczonej godzinie.
    """
    status = get_pause_status(resume_window_seconds=max_wait_seconds)
    if not status["active"]:
        return False
    if status["needs_resume_action"]:
        return True
    if not status["in_resume_window"] or status["resume_dt"] is None:
        return False

    resume_dt = status["resume_dt"]
    now_pl = now_warsaw()
    rem = (resume_dt - now_pl).total_seconds()

    log("\n" + "═" * 62)
    log("🎄⏰ [ZEGAR WZNOWIENIA PO PRZERWIE ŚWIĄTECZNEJ]")
    log("─" * 62)
    log(f"📌 Powód przerwy:       {status['reason']}")
    log(f"🎯 Dokładne wznowienie: {format_warsaw(resume_dt)}")
    log(f"🇵🇱 Aktualny czas:       {format_warsaw(now_pl)}")
    log(f"⏳ Pozostało czasu:     {int(rem)}s (~{rem / 60:.1f} min)")
    log("🔒 Czekam precyzyjnie co do sekundy na wznowienie działania bota...")
    log("═" * 62 + "\n")

    last_log_min = -1
    while True:
        now_pl = now_warsaw()
        rem_sec = (resume_dt - now_pl).total_seconds()
        if rem_sec <= 0:
            break
        rem_min = int(rem_sec // 60)
        if rem_min != last_log_min and (rem_min % 5 == 0 or rem_min <= 3):
            last_log_min = rem_min
            log(
                f"[🎄 ZEGAR WZNOWIENIA] {now_pl.strftime('%H:%M:%S')} PL ➔ "
                f"Wznowienie o {resume_dt.strftime('%H:%M:%S')} ({get_current_polish_tzname()}) "
                f"— pozostało {int(rem_sec // 60)}m {int(rem_sec % 60):02d}s"
            )
        if rem_sec > 60:
            time.sleep(min(rem_sec - 30, 15.0))
        elif rem_sec > 2:
            time.sleep(0.5)
        else:
            time.sleep(max(0.05, rem_sec))

    log(f"🚀 [ZEGAR WZNOWIENIA] Wybiła dokładnie godzina {format_warsaw(now_warsaw())}! Wznawiam działanie bota!")
    return True


def complete_holiday_resume(scheduler) -> Dict[str, Any]:
    """
    Wykonuje procedurę wznowienia działania bota po przerwie świątecznej dokładnie o wyznaczonej godzinie:
    1. Aktualizuje data/pause_state.json (active=False, resumed_at_warsaw).
    2. Generuje nowy harmonogram na bieżący tydzień (np. 2027-W01).
    3. Wysyła powiadomienie o wznowieniu + plan tygodnia + plan na dziś na Discorda.
    4. Natychmiast synchronizuje zmiany z GitHubem (w CI).
    """
    # W środowisku CI najpierw dociągamy najnowszy stan z repozytorium, aby uniknąć duplikatów
    if os.getenv("GITHUB_ACTIONS") == "true":
        try:
            subprocess.run(
                ["git", "pull", "--rebase", "--autostash", "-X", "theirs", "origin", "main"],
                cwd=str(Path(__file__).resolve().parent),
                timeout=15,
                capture_output=True,
            )
        except Exception:
            pass

    state = load_pause_state()
    if not state.get("active", False):
        log("[i] Przerwa świąteczna została już wcześniej zakończona.")
        return {"already_resumed": True}

    now_pl = now_warsaw()
    state["active"] = False
    state["resumed_at_warsaw"] = format_warsaw(now_pl)
    state["resume_notified"] = True
    save_pause_state(state)

    log("🚀 [WZNOWIENIE] Wyłączono flagę przerwy świątecznej — bot wraca do pełnej pracy!")

    # Generujemy świeży harmonogram na nowy tydzień (np. 2027-W01 od poniedziałku 4 stycznia 2027)
    weekly = scheduler.get_or_create_weekly_schedule(force_new=True)
    week_key = weekly.get("week_key", "")
    today_str = today_warsaw().isoformat()
    weekly["last_weekly_plan_week"] = week_key
    weekly["last_daily_plan_date"] = today_str
    scheduler._save_weekly_schedule(weekly)

    # Powiadomienia na Discordzie
    try:
        scheduler.notifier.send_holiday_resume_notice(state, weekly)
    except Exception as e:
        log(f"[!] Błąd wysyłania powiadomienia o wznowieniu po przerwie: {e}")

    try:
        scheduler.publish_weekly_plan_to_discord()
    except Exception as e:
        log(f"[!] Błąd publikacji planu tygodnia po wznowieniu: {e}")

    try:
        scheduler.publish_today_plan_to_discord()
    except Exception as e:
        log(f"[!] Błąd publikacji planu na dziś po wznowieniu: {e}")

    # Synchronizacja z GitHubem
    scheduler.sync_git_repo_if_ci(
        f"Auto: Wznowienie bota po przerwie świątecznej ({format_warsaw(now_pl)}) [skip ci]"
    )

    return {"resumed": True, "week_key": week_key, "resumed_at": state["resumed_at_warsaw"]}
