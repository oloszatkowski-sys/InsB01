import sys
import time
from config import load_config
from multi_scheduler import MultiScheduler
from holiday_pause import get_pause_status, complete_holiday_resume
from logger import log
from timezone_utils import now_warsaw, today_warsaw, format_warsaw, get_current_polish_tzname

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

def run_daemon():
    print("=" * 65)
    print("   🤖 INSTALING BOT - DAEMON (HARMONOGRAM MULTI-USER)    ")
    print(f"   🇵🇱 Czas w Polsce: {format_warsaw(now_warsaw())} ({get_current_polish_tzname()})")
    print("=" * 65)
    log("[*] Demon uruchomiony. Zarządzanie zadaniami w strefie Europe/Warsaw.")
    log("[*] Naciśnij Ctrl+C, aby przerwać.\n")

    cfg = load_config()
    scheduler = MultiScheduler(cfg)

    # Przy starcie publikujemy plan dnia (tylko jeśli nie ma przerwy świątecznej)
    pause_st = get_pause_status()
    if pause_st["is_paused"]:
        log(f"🎄 [PRZERWA ŚWIĄTECZNA] Bot wstrzymany ({pause_st['reason']}). Wznowienie: {pause_st['resume_display']}.")
    else:
        try:
            scheduler.publish_today_plan_to_discord()
        except Exception as e:
            log(f"[!] Nie udało się opublikować planu startowego: {e}")

    last_logged_minute = -1
    last_published_date = today_warsaw().isoformat()

    while True:
        try:
            cfg = load_config()
            scheduler = MultiScheduler(cfg)
            today_str = today_warsaw().isoformat()
            now_pl = now_warsaw()

            pause_st = get_pause_status(now=now_pl)
            if pause_st["is_paused"]:
                time.sleep(30)
                continue
            if pause_st["needs_resume_action"]:
                complete_holiday_resume(scheduler)
                last_published_date = today_str
                time.sleep(10)
                continue

            # Nowy dzień -> publikacja nowego planu na dziś o poranku (np. po 6:00)
            if today_str != last_published_date and now_pl.hour >= 6:
                log(f"[*] Nowy dzień w Polsce ({today_str})! Generowanie i publikacja planu na dziś...")
                scheduler.publish_today_plan_to_discord()
                last_published_date = today_str

            # Sprawdzenie i wykonanie oczekującej sesji (maksymalnie 1 sesja na cykl)
            scheduler.run_due_cycle(trigger_reason="harmonogram (demon)")

            # Log statusu co 30 minut
            if now_pl.minute % 30 == 0 and now_pl.minute != last_logged_minute:
                last_logged_minute = now_pl.minute
                today_slots = scheduler.get_today_slots()
                active_status = [f"{p['nickname']} ({p['scheduled_time']}: {p['status']})" for p in today_slots]
                log(f"[{format_warsaw(now_pl)}] Status harmonogramu: " + " | ".join(active_status))

            time.sleep(30)

        except KeyboardInterrupt:
            log("\n[!] Zatrzymano demona harmonogramu.")
            break
        except Exception as e:
            log(f"[!] Błąd w pętli demona: {e}")
            time.sleep(30)

if __name__ == "__main__":
    run_daemon()
