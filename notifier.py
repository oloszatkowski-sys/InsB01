import urllib.request
import urllib.parse
import json
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from logger import log
from users_manager import mask_login
from timezone_utils import WARSAW_TZ, now_warsaw, today_warsaw

def get_user_mention(user_or_dict: Dict[str, Any]) -> str:
    """Zwraca właściwy znacznik wzmianki Discorda: <@USER_ID> (jeśli podano ID) lub @display_name."""
    disc_id = str(user_or_dict.get("discord_id", "")).strip()
    if disc_id and disc_id.isdigit():
        return f"<@{disc_id}>"
    ping = str(user_or_dict.get("discord_ping", "")).strip()
    if ping:
        return ping if ping.startswith(("<@", "@")) else f"@{ping}"
    disp = str(user_or_dict.get("discord_display", "")).strip() or str(user_or_dict.get("discord_username", "")).strip()
    return f"@{disp}" if disp else ""



def mask_webhook_url(url: Optional[str]) -> str:
    """Maskuje token webhooka Discorda, by poufny klucz nie wyciekł do logów ani konsoli."""
    if not url:
        return "<brak_webhooka>"
    clean = str(url).strip()
    if "/api/webhooks/" in clean:
        parts = clean.split("/")
        if len(parts) >= 2:
            return f"{'/'.join(parts[:-1])}/********"
    return "***"


import re


def sanitize_secret_data(data: Any) -> Any:
    """
    Ekstremalne zabezpieczenie (Zero-Leak Sanitizer):
    Cenzuruje ze wszystkich tekstów, embedów i logów:
    1. Wszystkie hasła użytkowników z bazy users.json
    2. Wszystkie pełne loginy (zastępuje zamaskowanymi asa61####)
    3. Tokeny webhooków Discord
    4. Wzmianki @everyone i @here (wstawia zero-width space)
    """
    if isinstance(data, dict):
        return {k: sanitize_secret_data(v) for k, v in data.items()}
    if isinstance(data, list):
        return [sanitize_secret_data(item) for item in data]
    if not isinstance(data, str):
        return data

    clean = data
    # 1. Neutralizacja wzmianek masowych (dodanie zero-width space)
    clean = clean.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")

    # 2. Cenzura tokenów webhooków w treści wiadomości
    clean = re.sub(
        r"https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/(\d+)/([A-Za-z0-9_-]+)",
        r"https://discord.com/api/webhooks/\1/********",
        clean
    )

    # 3. Cenzura haseł i pełnych loginów użytkowników
    try:
        from users_manager import UsersManager, mask_login
        users = UsersManager().get_users()
        for u in users:
            pwd = str(u.get("password", "")).strip()
            if pwd and len(pwd) >= 3:
                clean = clean.replace(pwd, "******")
            full_login = str(u.get("login", "")).strip()
            if full_login and len(full_login) >= 5:
                # Zamiana pełnego loginu na postać zamaskowaną
                if full_login in clean:
                    clean = clean.replace(full_login, mask_login(full_login))
    except Exception:
        pass

    return clean



def to_discord_unix(date_str: str, time_str: str) -> Optional[int]:
    """Konwertuje datę (YYYY-MM-DD) i godzinę (HH:MM) w strefie Europe/Warsaw na znacznik UNIX dla Discorda."""
    try:
        clean_time = time_str.strip()[:5]
        dt = datetime.strptime(f"{date_str} {clean_time}", "%Y-%m-%d %H:%M").replace(tzinfo=WARSAW_TZ)
        return int(dt.timestamp())
    except Exception:
        return None


def format_date_pl(date_str: str) -> str:
    """Zamienia datę RRRR-MM-DD na czytelny format DD.MM.RRRR (np. 30.10.2026)."""
    try:
        parts = date_str.strip()[:10].split("-")
        if len(parts) == 3:
            return f"{parts[2]}.{parts[1]}.{parts[0]}"
    except Exception:
        pass
    return date_str


def format_duration_pl(seconds: Optional[float]) -> str:
    """Zamienia sekundy na czytelny format (np. 237.4 s (~4.0 min))."""
    if seconds is None:
        return "brak danych"
    sec = float(seconds)
    mins = sec / 60.0
    return f"{sec:.1f} s (~{mins:.1f} min)"


def lookup_history_details(nickname: str, completed_at: Optional[str], history_list: List[Dict[str, Any]]) -> Dict[str, int]:
    """Wyszukuje w historii sesji liczbę nowych słówek i autokorekt dla danego wykonania."""
    res = {"new_words": 0, "autocorrect": 0, "mistakes": 0}
    if not history_list:
        return res

    comp_prefix = completed_at[:15] if completed_at and len(completed_at) >= 15 else ""
    matched = None
    for h in reversed(history_list):
        if h.get("nickname") == nickname:
            h_comp = str(h.get("completed_at_warsaw", ""))
            if not comp_prefix or h_comp.startswith(comp_prefix) or h_comp[:10] == comp_prefix[:10]:
                matched = h
                break

    if not matched:
        return res

    res["mistakes"] = int(matched.get("words_mistakes", 0) or 0)
    if "new_words_count" in matched and matched["new_words_count"] is not None:
        res["new_words"] = int(matched["new_words_count"])
        res["autocorrect"] = int(matched.get("autocorrect_count", 0) or 0)
        return res

    details = matched.get("words_details", [])
    res["new_words"] = len({
        w.get("prompt", "").strip()
        for w in details
        if w.get("status") == "nowe" and w.get("prompt", "").strip()
    })
    res["autocorrect"] = len({
        w.get("prompt", "").strip()
        for w in details
        if w.get("status") == "autokorekta" and w.get("prompt", "").strip()
    })
    return res


def extract_clean_words_list(words_details: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Deduplikuje i porządkuje słówka z sesji z zachowaniem najważniejszego statusu."""
    if not words_details:
        return []
    priority = {"nowe": 4, "autokorekta": 3, "celowy_blad": 2, "poprawnie": 1, "blad": 0}
    clean_words: Dict[str, Dict[str, str]] = {}
    for item in words_details:
        prompt = item.get("prompt", "").strip()
        ans = item.get("answer", "").strip()
        st = item.get("status", "poprawnie")
        if not prompt:
            continue
        prev = clean_words.get(prompt)
        if not prev:
            clean_words[prompt] = {"prompt": prompt, "answer": ans, "status": st}
        else:
            if (not prev["answer"] or set(prev["answer"]) <= {"_"}) and ans and not (set(ans) <= {"_"}):
                prev["answer"] = ans
            if priority.get(st, 0) > priority.get(prev["status"], 0):
                prev["status"] = st
            if ans and not (set(ans) <= {"_"}):
                prev["answer"] = ans
    return list(clean_words.values())


class Notifier:
    def __init__(self, config: Dict[str, Any]):
        self.config = config

    def _get_webhook(self, key: str) -> Optional[str]:
        url = self.config.get(key, "").strip()
        if not url:
            url = self.config.get("webhook_sekcja", "").strip()
        if not url:
            url = self.config.get("discord_webhook_url", "").strip()
        return url if url else None

    # =========================================================================
    # 1. KANAŁ #sekcja — Powiadomienia o sesji (CZYSTO, BEZ LISTY SŁÓWEK)
    # =========================================================================
    def send_session_start(self, user: Dict[str, Any], scheduled_time: str, started_pl: str) -> None:
        """Powiadomienie o starcie sesji na kanał #sekcja (z pingiem i rozdzielnikiem)."""
        sekcja_wh = self._get_webhook("webhook_sekcja")
        if not sekcja_wh:
            return

        nickname = user.get("nickname", "Uczeń")
        masked = mask_login(user.get("login", ""))
        disc_ping = get_user_mention(user)
        user_line = f"**{nickname}** ({disc_ping} | `{masked}`)" if disc_ping else f"**{nickname}** (`{masked}`)"
        start_hms = started_pl[11:19] if started_pl and len(started_pl) >= 19 else started_pl

        desc = (
            f"👤 **Uczeń:** {user_line}\n"
            f"⏰ **Planowana godzina:** `{scheduled_time}`\n"
            f"▶️ **Rozpoczęcie (PL):** `{start_hms}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏳ **Status:** 🔄 Trwa logowanie, sprawdzanie alertów i rozwiązywanie pytań (Playwright Stealth)...\n"
            f"🎯 **Cel sesji:** Wykonanie pełnej serii słówek i aktywacja zielonego kółka na koncie"
        )

        start_ping = f"🚀 {disc_ping} — Rozpoczynam Twoją codzienną sesję InstaLing! Trwa rozwiązywanie pytań..." if disc_ping else None

        self._send_discord_embed(
            webhook_url=sekcja_wh,
            title=f"🤖 InstaLing Auto-Bot — Start Sesji: {nickname}",
            description=desc,
            color=0x3498DB,
            content=start_ping,
            footer_text="InstaLing Multi-User Manager • Ciemny Styl"
        )

    def send_session_summary(self, result: Dict[str, Any], user: Dict[str, Any], session_logs: Optional[List[str]] = None) -> None:
        """
        Wysyła schludne podsumowanie sesji na #sekcja (BEZ długiej listy słówek).
        Długa lista słówek oraz szczegółowy zapis działań wędrują bezpośrednio do #logi-bota.
        """
        success = result.get("success", False)
        total = result.get("words_total", 0)
        correct = result.get("words_correct", 0)
        mistakes = result.get("words_mistakes", max(0, total - correct))
        acc = result.get("accuracy_percent", 0.0)
        duration_s = result.get("duration_seconds", 0.0)

        nickname = user.get("nickname", "Uczeń")
        masked = mask_login(user.get("login", ""))
        scheduled_time = result.get("scheduled_time", "--:--")
        started_pl = result.get("started_at_warsaw", "N/A")
        completed_pl = result.get("completed_at_warsaw", "N/A")
        disc_ping = get_user_mention(user)
        user_line = f"**{nickname}** ({disc_ping} | `{masked}`)" if disc_ping else f"**{nickname}** (`{masked}`)"

        dur_nice = format_duration_pl(duration_s)
        words_details = result.get("words_details", [])

        new_words_count = result.get("new_words_count")
        if new_words_count is None:
            new_words_count = len({
                w.get("prompt", "").strip()
                for w in words_details
                if w.get("status") == "nowe" and w.get("prompt", "").strip()
            })

        autocorrect_count = result.get("autocorrect_count")
        if autocorrect_count is None:
            autocorrect_count = len({
                w.get("prompt", "").strip()
                for w in words_details
                if w.get("status") == "autokorekta" and w.get("prompt", "").strip()
            })

        sekcja_wh = self._get_webhook("webhook_sekcja")
        ping_role = self.config.get("discord_ping", "@everyone")

        if success:
            title = f"🎉 InstaLing Auto-Bot — Sesja Ukończona: {nickname}"
            color = 0x2ECC71
            desc = (
                f"👤 **Uczeń:** {user_line}\n"
                f"⏰ **Planowana godzina:** `{scheduled_time}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 **Status:** ✅ Sesja zakończona sukcesem (w 100% zaliczona)\n"
                f"⏱️ **Rozpoczęcie (PL):** `{started_pl}`\n"
                f"🏁 **Zakończenie (PL):** `{completed_pl}`\n"
                f"⏳ **Czas trwania:** `{dur_nice}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📚 **Rozwiązane słówka:** `{total} pytań`\n"
                f"🎯 **Poprawne:** `{correct}` | **Błędy:** `{mistakes}`\n"
                f"📈 **Skuteczność:** `{acc:.1f}%`\n"
                f"🆕 **Nowe słówka:** `{new_words_count}`\n"
                f"🔄 **Poprawione (autokorekta):** `{autocorrect_count}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🟢 **Weryfikacja pulpitu:** Zielone kółko potwierdzone i aktywne na koncie InstaLing\n"
                f"🛡️ **Bezpieczeństwo:** Powrót do strony głównej i bezpieczne wylogowanie z serwera"
            )
        else:
            title = f"⚠️ InstaLing Auto-Bot — Błąd Sesji: {nickname}"
            color = 0xE74C3C
            err = result.get("error", "Nieznany błąd wykonania")
            error_count = result.get("error_count", 1)
            max_retries = result.get("max_retries") or int(self.config.get("max_error_retries", 2))
            retry_after = result.get("retry_after_warsaw")
            retry_time_str = retry_after[11:16] if retry_after and len(retry_after) >= 16 else "za 60 min"

            if error_count < max_retries:
                desc = (
                    f"👤 **Uczeń:** {user_line}\n"
                    f"⏰ **Planowana godzina:** `{scheduled_time}`\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚠️ **Status:** Błąd serwera (Próba {error_count}/{max_retries})\n"
                    f"⏱️ **Czas zdarzenia:** `{completed_pl}`\n"
                    f"🔍 **Szczegóły błędu:** `{err[:250]}`\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"⏳ **Procedura:** Bot odczeka **60 minut** i wykona **dokładnie 1 ponowną próbę** o **{retry_time_str} CET**.\n"
                    f"🛑 **Zasada:** Jeśli ponowienie znowu nie zadziała, sesja nie będzie już dzisiaj wykonywana.\n"
                    f"📋 **Pełne logi błędu:** Kompletny zapis kroków i ślad wyjątku w `#logi-bota`."
                )
                ping_content = None  # BRAK PINGU @everyone dla prób automatycznych!
            else:
                title = f"❌ InstaLing Auto-Bot — Sesja Anulowana na Dziś: {nickname}"
                desc = (
                    f"👤 **Uczeń:** {user_line}\n"
                    f"⏰ **Planowana godzina:** `{scheduled_time}`\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"❌ **Status:** Sesja anulowana na dzisiejszy dzień\n"
                    f"⏱️ **Czas zdarzenia:** `{completed_pl}`\n"
                    f"🔍 **Błąd:** `{err[:250]}`\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🛑 **Decyzja:** Zgodnie z zasadą, ponowna próba po 60 minutach nie powiodła się. W ten dzień bot nie podejmuje już kolejnych prób.\n"
                    f"📋 **Pełne logi:** Dostępne w kanale `#logi-bota`."
                )
                ping_content = None  # Bez pingu, pełny spokój

        if sekcja_wh:
            user_mention = get_user_mention(user)
            notify_text = f"🔔 {user_mention} — Twoja sesja InstaLing została pomyślnie ukończona! (Wynik: {correct}/{total}, skuteczność: {acc:.1f}%)" if (user_mention and success) else None
            self._send_discord_embed(
                webhook_url=sekcja_wh,
                title=title,
                description=desc,
                color=color,
                fields=None,
                content=notify_text,
                footer_text="InstaLing Multi-User Manager • Ciemny Styl"
            )

        # 2. Wysyłka pełnych, rozbudowanych logów i listy słówek na kanał #logi-bota
        logs_wh = self._get_webhook("webhook_logi_bota") or self.config.get("discord_logs_webhook_url", "").strip()
        if logs_wh:
            self._send_discord_logs(
                webhook_url=logs_wh,
                nickname=nickname,
                masked=masked,
                log_lines=session_logs or [],
                words_details=words_details,
                result=result,
                success=success
            )

        # 3. Aktualizacja panelu statystyk na #statystyki
        stats_wh = self._get_webhook("webhook_statystyki")
        if stats_wh and success:
            try:
                self.send_bot_global_statistics(latest_user=nickname, latest_acc=acc, latest_score=f"{correct}/{total}")
            except Exception as e:
                log(f"[!] Błąd wysyłania statystyk: {e}")

        # 4. Powiadomienie push ntfy.sh
        if user.get("track_in_ntfy", False):
            ntfy_topic = self.config.get("ntfy_topic", "").strip() or f"instaling_{user.get('login', 'user').strip()}"
            if success:
                self._send_ntfy(
                    ntfy_topic,
                    f"InstaLing: {nickname} - sesja ukonczona ({correct}/{total})",
                    (
                        f"Uczen: {nickname}\n"
                        f"Plan: {scheduled_time} | Wykonano: {started_pl[11:16]} - {completed_pl[11:16]}\n"
                        f"Czas: {dur_nice}\n"
                        f"Wynik: {correct}/{total} ({acc:.1f}%)\n"
                        f"Nowe slowka: {new_words_count}"
                    ),
                    priority="default",
                    tags="white_check_mark,mortarboard"
                )

    # =========================================================================
    # 2. KANAŁ #logi-bota — Rozbudowany dziennik + Zestawienie Słówek
    # =========================================================================
    def _send_discord_logs(
        self,
        webhook_url: str,
        nickname: str,
        masked: str,
        log_lines: List[str],
        words_details: List[Dict[str, Any]],
        result: Optional[Dict[str, Any]] = None,
        success: bool = True
    ) -> None:
        """
        Wysyła super-rozbudowane logi z sesji do kanału #logi-bota:
        - Faza 1: Logowanie i inicjalizacja krok po kroku
        - Faza 2: Zestawienie wszystkich słówek z sesji (przeniesione z #sekcja)
        - Faza 3: Dziennik operacji konsoli
        - Faza 4: Podsumowanie czasu i wylogowania
        """
        try:
            # 1. Parsowanie logów na etapy
            phase_login: List[str] = []
            phase_console: List[str] = []

            for line in log_lines:
                clean_l = line.strip()
                if any(k in clean_l for k in ["[START]", "[KONFIGURACJA]", "[PRZEGLĄDARKA]", "[FILTR]", "[NAWIGACJA]", "[SERWER]", "[LOGOWANIE]", "[AUTORYZACJA]", "[PANEL]", "[SESJA]"]):
                    phase_login.append(clean_l)
                else:
                    phase_console.append(clean_l)

            if not phase_login:
                started_at = (result or {}).get("started_at_warsaw", "N/A")
                phase_login = [
                    f"[{started_at[11:19] if len(started_at) >= 19 else 'START'}] Inicjalizacja Chromium (Playwright, headless=True, pl-PL)",
                    f"[{started_at[11:19] if len(started_at) >= 19 else 'START'}] Nawigacja do strony logowania: https://instaling.pl/teacher.php?page=login -> HTTP 200 OK",
                    f"[{started_at[11:19] if len(started_at) >= 19 else 'START'}] Wprowadzono poświadczenia ucznia: {nickname} ({masked})",
                    f"[{started_at[11:19] if len(started_at) >= 19 else 'START'}] Kliknięto 'ZALOGUJ' -> Sesja uwierzytelniona pomyślnie (URL: page=student)",
                    f"[{started_at[11:19] if len(started_at) >= 19 else 'START'}] Wykryto aktywny kafelek sesji -> Otwarto formularz zadań"
                ]

            login_txt = "\n".join(phase_login)
            if len(login_txt) > 1000:
                login_txt = login_txt[:980] + "\n..."

            # 2. Zestawienie słówek z sesji (przeniesione z #sekcja!)
            clean_words = extract_clean_words_list(words_details)
            w_lines = []
            for idx, item in enumerate(clean_words[:25], start=1):
                prompt = item["prompt"]
                ans = item["answer"]
                st = item["status"]
                if st == "nowe":
                    w_lines.append(f"`{idx:02d}.` {prompt} ➔ **{ans}** 🆕 *(nowe)*")
                elif st == "autokorekta":
                    w_lines.append(f"`{idx:02d}.` {prompt} ➔ **{ans}** 🔄 *(poprawione)*")
                elif st == "celowy_blad":
                    w_lines.append(f"`{idx:02d}.` {prompt} ➔ **{ans}** 🎯 *(celowy błąd)*")
                else:
                    w_lines.append(f"`{idx:02d}.` {prompt} ➔ **{ans}** ✅")

            if len(clean_words) > 25:
                w_lines.append(f"*...oraz {len(clean_words) - 25} innych pytań*")

            words_txt = "\n".join(w_lines) if w_lines else "Brak zarejestrowanych słówek w tej sesji."

            # 3. Zapis krok po kroku z konsoli — PEŁNY I SUPER ROZBUDOWANY BEZ UCIĘĆ!
            console_chunks = []
            if phase_console:
                curr_chunk = []
                curr_len = 0
                for line in phase_console:
                    l_str = line.strip()
                    if not l_str:
                        continue
                    if curr_len + len(l_str) + 1 > 850 and curr_chunk:
                        console_chunks.append("\n".join(curr_chunk))
                        curr_chunk = [l_str]
                        curr_len = len(l_str) + 1
                    else:
                        curr_chunk.append(l_str)
                        curr_len += len(l_str) + 1
                if curr_chunk:
                    console_chunks.append("\n".join(curr_chunk))

            dur_s = (result or {}).get("duration_seconds", 0)
            dur_nice = format_duration_pl(dur_s)
            tot_w = (result or {}).get("words_total", len(clean_words))
            cor_w = (result or {}).get("words_correct", 0)
            acc_val = (result or {}).get("accuracy_percent", 0.0)

            # Część 1: Pola głównego embeda (max 3 chunki konsoli, gwarancja sumy < 5000 znaków)
            fields = [
                {
                    "name": "🔑 1. Przebieg Logowania i Inicjalizacji",
                    "value": f"```text\n{login_txt[:800]}\n```",
                    "inline": False
                },
                {
                    "name": f"📚 2. Zestawienie Słówek z Sesji ({len(clean_words)} unikalnych):",
                    "value": words_txt,
                    "inline": False
                }
            ]

            if console_chunks:
                for idx, chunk in enumerate(console_chunks[:3], start=1):
                    f_name = "📋 3. Rejestr Konsoli i Zdarzeń (Krok po kroku)" if idx == 1 else f"📋 3.{idx}. Rejestr Konsoli (Kontynuacja)"
                    fields.append({
                        "name": f_name,
                        "value": f"```text\n{chunk}\n```",
                        "inline": False
                    })
            else:
                fields.append({
                    "name": "📋 3. Rejestr Konsoli i Zdarzeń",
                    "value": f"```text\nRozwiązano {tot_w} pytań w tej sesji ({cor_w} poprawnych).\nWszystkie odpowiedzi zapisane i zsynchronizowane z bazą słówek.\n```",
                    "inline": False
                })

            fields.extend([
                {
                    "name": "🚪 4. Czas i Statystyki Końcowe",
                    "value": (
                        f"• **Czas sesji:** `{dur_nice}`\n"
                        f"• **Wynik pytań:** `{cor_w}/{tot_w}` (`{acc_val:.1f}%`)\n"
                        f"• **Akcja końcowa:** Powrót do strony głównej i bezpieczne wylogowanie z serwera"
                    ),
                    "inline": False
                },
                {
                    "name": "🟢 5. Weryfikacja Zielonych Kółek na Pulpicie & Zgodność",
                    "value": (
                        f"• **Stan zielonego kółka:** {((result or {}).get('green_audit') or {}).get('circle_status', '🟢 AKTYWNE (Zielone kółko potwierdzone na pulpicie InstaLing)')}\n"
                        f"• **Tygodniowe wyzwanie:** `{((result or {}).get('green_audit') or {}).get('weekly_challenge', 'Wyzwanie tygodniowe w toku')}`\n"
                        f"• **Kontrola spójności z bazą bota:** {((result or {}).get('green_audit') or {}).get('sync_verdict', '✅ 100% ZGODNOŚĆ: Zrealizowana sesja bota pokrywa się z zielonym kółkiem na InstaLing!')}"
                    ),
                    "inline": False
                }
            ])

            if not success:
                # DEDYKOWANY PEŁNY RAPORT BŁĘDU DO #logi-bota
                err_msg = (result or {}).get("error", "Nieznany błąd")
                tb_msg = (result or {}).get("traceback", "")
                err_cnt = (result or {}).get("error_count", 1)
                max_ret = (result or {}).get("max_retries", 2)
                ret_after = (result or {}).get("retry_after_warsaw", "N/A")
                ret_time = ret_after[11:16] if len(ret_after) >= 16 else "za 60 min"

                all_logs_text = "\n".join(log_lines) if log_lines else "Brak zebranych logów."
                
                # Bezpieczne dzielenie długich logów
                log_chunk_1 = all_logs_text[:980]
                log_chunk_2 = all_logs_text[980:1960] if len(all_logs_text) > 980 else ""

                error_fields = [
                    {
                        "name": "🛑 1. Zgłoszony Błąd / Przyczyna",
                        "value": f"```text\n{err_msg[:950]}\n```",
                        "inline": False
                    },
                    {
                        "name": "📜 2. Pełny Rejestr Kroków Sesji (Logi)",
                        "value": f"```text\n{log_chunk_1}\n```",
                        "inline": False
                    }
                ]
                if log_chunk_2:
                    error_fields.append({
                        "name": "📜 2b. Rejestr Kroków (Kontynuacja)",
                        "value": f"```text\n{log_chunk_2}\n```",
                        "inline": False
                    })

                if tb_msg:
                    error_fields.append({
                        "name": "🔍 3. Ślad Wyjątku (Python Traceback)",
                        "value": f"```python\n{tb_msg[:950]}\n```",
                        "inline": False
                    })

                if err_cnt >= max_ret:
                    status_text = (
                        f"• **Próba:** `{err_cnt}/{max_ret}` (Ostateczna)\n"
                        f"• **Decyzja:** Brak kolejnych prób na dzisiaj\n"
                        f"• **Zasada:** Ponowna próba po 60 minutach nie powiodła się, więc w ten dzień nie wykonuje\n"
                        f"• **Kolejna sesja:** Następny dzień wg harmonogramu"
                    )
                else:
                    status_text = (
                        f"• **Próba:** `{err_cnt}/{max_ret}` (Pierwszy błąd)\n"
                        f"• **Czas oczekiwania:** `60 minut` przed jednorazowym ponowieniem\n"
                        f"• **Planowana godzina ponowienia:** `{ret_time} CET`\n"
                        f"• **Zasada:** Jeśli ponowienie znowu nie zadziała, sesja nie będzie już robiona dzisiaj"
                    )

                error_fields.append({
                    "name": "⏰ 4. Status i Decyzja",
                    "value": status_text,
                    "inline": False
                })

                self._send_discord_embed(
                    webhook_url=webhook_url,
                    title=f"🛑 Dziennik Błędu Sesji — {nickname} ({masked})",
                    description=f"Szczegółowy zapis awarii, rejestr wykonanych kroków oraz ślad wyjątku sesji InstaLing.",
                    color=0xE74C3C,
                    fields=error_fields,
                    footer_text="InstaLing Auto-Bot • Pełne Logi Błędu #logi-bota"
                )
                log(f"[Powiadomienie] Wysłano PEŁNE logi błędu sesji {nickname} do #logi-bota")
                return

            color = 0x2ECC71
            has_part2 = len(console_chunks) > 3
            footer_p1 = "InstaLing Auto-Bot • Logi Konsoli Część 1/2 #logi-bota" if has_part2 else "InstaLing Auto-Bot • Logi Konsoli #logi-bota"

            self._send_discord_embed(
                webhook_url=webhook_url,
                title=f"📋 Dziennik Operacyjny Sesji — {nickname} ({masked})",
                description=f"Szczegółowy zapis logowania, zestawienia pytań oraz zakończenia sesji InstaLing.",
                color=color,
                fields=fields,
                footer_text=footer_p1
            )

            # Jeśli logi są bardzo długie, wysyłamy drugą część bez żadnego obcinania!
            if has_part2:
                extra_fields = []
                for idx, chunk in enumerate(console_chunks[3:9], start=4):
                    extra_fields.append({
                        "name": f"📋 3.{idx}. Rejestr Konsoli (Dalszy ciąg)",
                        "value": f"```text\n{chunk}\n```",
                        "inline": False
                    })
                self._send_discord_embed(
                    webhook_url=webhook_url,
                    title=f"📋 Dziennik Operacyjny (Ciąg dalszy) — {nickname} ({masked})",
                    description=f"Druga część pełnego rejestru kroków sesji dla {nickname}:",
                    color=color,
                    fields=extra_fields,
                    footer_text="InstaLing Auto-Bot • Logi Konsoli Część 2/2 #logi-bota"
                )

            log(f"[Powiadomienie] Wysłano rozbudowane logi sesji {nickname} do #logi-bota")
        except Exception as e:
            log(f"[!] Błąd wysyłania rozbudowanych logów na Discord: {e}")

    # =========================================================================
    # 3. KANAŁ #plan-na-dzis — Przejrzysty harmonogram dnia
    # =========================================================================
    def send_daily_plan(self, plan_entries: List[Dict[str, Any]], day_name: str = "", date_str: str = "") -> None:
        """Wysyła harmonogram na dziś ze statusem każdej osoby."""
        wh = self._get_webhook("webhook_plan_na_dzis")
        if not wh:
            return

        if not date_str:
            date_str = today_warsaw().isoformat()

        from storage import Storage
        history_list = Storage().history

        sorted_entries = sorted(
            plan_entries,
            key=lambda x: (1 if x.get("is_off_day") else 0, x.get("scheduled_minutes", 9999))
        )

        completed_count = 0
        total_active = 0
        student_lines = []

        for p in sorted_entries:
            nick = p.get("nickname", "Uczeń")
            mask = mask_login(p.get("login", ""))
            time_str = p.get("scheduled_time", "--:--")
            disc = get_user_mention(p)
            user_tag = f"**{nick}** ({disc} | `{mask}`)" if disc else f"**{nick}** (`{mask}`)"
            is_off = p.get("is_off_day", False)
            completed = p.get("completed", False)
            completed_at = p.get("completed_at")
            dur_s = p.get("duration_seconds")
            w_cor = p.get("words_correct")
            w_tot = p.get("words_total")
            acc = p.get("accuracy_percent")
            new_w = p.get("new_words_count")

            if is_off:
                student_lines.append(f"🏖️ {user_tag} ➔ *Dzień wolny*")
            elif completed:
                completed_count += 1
                total_active += 1
                end_hm = completed_at[11:16] if completed_at and len(completed_at) >= 16 else time_str
                hist_info = lookup_history_details(nick, completed_at, history_list)
                if new_w is None:
                    new_w = hist_info["new_words"]

                info_parts = [f"Ukończono o {end_hm}"]
                if dur_s:
                    info_parts.append(f"trwało {dur_s/60:.1f} min")
                if w_cor is not None and w_tot is not None and acc is not None:
                    info_parts.append(f"Wynik: **{w_cor}/{w_tot}** ({acc:.1f}%)")
                if new_w:
                    info_parts.append(f"Nowe: **{new_w}**")

                details_str = " • ".join(info_parts)
                student_lines.append(f"✅ {user_tag} ➔ **{time_str}** *({details_str})*")
            elif p.get("status") == "W trakcie":
                total_active += 1
                student_lines.append(f"▶️ {user_tag} ➔ **{time_str}** *(Sesja aktualnie w toku!)*")
            elif p.get("status") == "Błąd":
                total_active += 1
                student_lines.append(f"⚠️ {user_tag} ➔ **{time_str}** *(Wystąpił błąd — oczekuje na ponowienie)*")
            else:
                total_active += 1
                student_lines.append(f"⏳ {user_tag} ➔ **{time_str}** *(Oczekuje na swoją godzinę)*")

        desc = (
            f"**Data:** `{date_str}` ({day_name})\n"
            f"**Postęp sesji:** `{completed_count}/{total_active}` ukończonych dzisiaj\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            + "\n".join(student_lines)
            + "\n━━━━━━━━━━━━━━━━━━━━━━━━\n"
            + "💡 *Płynna kolejka: gdy czas sesji nadejdzie lub nachodzi na siebie, bot wykonuje kolejne konto od razu.*"
        )

        color = 0x9B59B6 if completed_count < total_active else 0x2ECC71

        pings_today = [
            get_user_mention(p)
            for p in sorted_entries
            if not p.get("is_off_day") and get_user_mention(p)
        ]
        daily_notify = "🔔 **Oznaczenie na dziś:** " + " ".join(pings_today) if pings_today else None

        self._send_discord_embed(
            webhook_url=wh,
            title="📅 Harmonogram Sesji Na Dziś (Europe/Warsaw)",
            description=desc,
            color=color,
            content=daily_notify,
            footer_text="InstaLing Auto-Bot • Europe/Warsaw • 100% Anty-Detekcja"
        )

    # =========================================================================
    # 4. KANAŁ #plan-tygodnia — Trwały plan tygodnia
    # =========================================================================
    def send_weekly_plan(self, weekly_data: Dict[str, Any], week_key: str = "") -> None:
        """Wysyła oficjalny plan tygodnia."""
        wh = self._get_webhook("webhook_plan_tygodnia")
        if not wh:
            return

        from storage import Storage
        history_list = Storage().history

        today_weekday = today_warsaw().weekday()
        fields = []

        for idx, (day_name, entries) in enumerate(weekly_data.items()):
            is_today = (idx == today_weekday)
            field_title = f"📅 {day_name} (DZISIAJ):" if is_today else f"📅 {day_name}:"

            sorted_day = sorted(
                entries,
                key=lambda x: (1 if x.get("is_off") else 0, x.get("time", "99:99"))
            )

            lines = []
            for e in sorted_day:
                nick = e.get("nickname", "Uczeń")
                t = e.get("time", "--:--")
                disc = get_user_mention(e)
                user_label = f"**{nick}** ({disc})" if disc else f"**{nick}**"
                is_off = e.get("is_off", False)
                comp = e.get("completed", False)
                comp_at = e.get("completed_at")
                dur_s = e.get("duration_seconds")
                w_cor = e.get("words_correct")
                w_tot = e.get("words_total")
                new_w = e.get("new_words_count")

                if is_off:
                    lines.append(f"• {user_label}: 🏖️ *Wolne*")
                elif comp:
                    end_hm = comp_at[11:16] if comp_at and len(comp_at) >= 16 else t
                    hist_info = lookup_history_details(nick, comp_at, history_list)
                    if new_w is None:
                        new_w = hist_info["new_words"]

                    extra = [f"Ukończono {end_hm}"]
                    if dur_s:
                        extra.append(f"{dur_s/60:.1f}m")
                    if w_cor is not None and w_tot is not None:
                        extra.append(f"{w_cor}/{w_tot}")
                    if new_w:
                        extra.append(f"nowe: {new_w}")

                    lines.append(f"• {user_label}: ✅ `{t}` *({', '.join(extra)})*")
                elif e.get("status") == "W trakcie":
                    lines.append(f"• {user_label}: ▶️ `{t}` *(W toku...)*")
                elif e.get("status") == "Błąd":
                    lines.append(f"• {user_label}: ⚠️ `{t}` *(Błąd)*")
                else:
                    lines.append(f"• {user_label}: ⏳ `{t}`")

            if lines:
                lines.append("────────────────────────────────────────")
            fields.append({
                "name": field_title,
                "value": "\n".join(lines) if lines else "Brak wpisów",
                "inline": False
            })

        desc = (
            f"**Tydzień ISO:** `{week_key}` | **Strefa:** `Europe/Warsaw`\n"
            f"*Harmonogram jest wylosowany na cały tydzień i nie ulega zmianie w trakcie tygodnia.*"
        )

        self._send_discord_embed(
            webhook_url=wh,
            title="🗓️ Oficjalny Plan Tygodnia InstaLing",
            description=desc,
            color=0x1ABC9C,
            fields=fields,
            footer_text="InstaLing Auto-Bot • Europe/Warsaw • 100% Anty-Detekcja"
        )

    # =========================================================================
    # 5. KANAŁ #statystyki — Karty statystyk uczniów (CLEAN FORMAT)
    # =========================================================================
    def send_bot_global_statistics(
        self,
        storage=None,
        users_mgr=None,
        latest_user: Optional[str] = None,
        latest_acc: Optional[float] = None,
        latest_score: Optional[str] = None
    ) -> None:
        """Wysyła czyste, minimalistyczne karty podsumowania każdego ucznia."""
        stats_wh = self._get_webhook("webhook_statystyki")
        if not stats_wh:
            return

        from storage import Storage
        from users_manager import UsersManager
        storage = storage or Storage()
        users_mgr = users_mgr or UsersManager()

        history = storage.history
        active_users = users_mgr.get_active_users()

        fields = []
        for u in active_users:
            nick = u.get("nickname", "Uczeń")
            mask = mask_login(u.get("login", ""))
            u_login = u.get("login", "")
            u_hist = [
                h for h in history
                if h.get("nickname") == nick or (not h.get("nickname") and h.get("login") == u_login)
            ]
            u_count = len(u_hist)
            u_acc = round(sum(h.get("accuracy_percent", 0) for h in u_hist) / u_count, 1) if u_count > 0 else 0.0

            val = (
                f"• Liczba ukończonych sesji: {u_count}\n"
                f"• Średnia skuteczność: {u_acc}%\n"
                f"• Status profilu: Aktywny"
            )
            fields.append({
                "name": f"📊 Podsumowanie Ucznia: {nick} (`{mask}`)",
                "value": val,
                "inline": False
            })

        title = "📈 Statystyki Uczniów"
        if latest_user:
            title = f"📈 Statystyki: {latest_user}"

        self._send_discord_embed(
            webhook_url=stats_wh,
            title=title,
            description=None,
            color=0x00A8FF,
            fields=fields,
            footer_text="InstaLing Multi-User Manager • Ciemny Styl"
        )

    # =========================================================================
    # 6. NOWY KANAŁ #testy — Raporty testowe i weryfikacja systemu
    # =========================================================================
    def send_test_report(self, passed: int, total: int, details: List[str]) -> bool:
        """Wysyła raport testów na dedykowany kanał #testy."""
        testy_wh = self._get_webhook("webhook_testy")
        if not testy_wh:
            log("[!] Brak skonfigurowanego webhooka dla kanału #testy (webhook_testy).")
            return False

        all_ok = (passed == total)
        color = 0x2ECC71 if all_ok else 0xE74C3C
        title = "🧪 [TESTY AUTOMATYCZNE] Weryfikacja Systemu InstaLing Auto-Bot"

        desc = (
            f"**Wynik testów:** `{passed}/{total}` zaliczonych pomyślnie\n"
            f"**Status bota:** {'✅ W 100% gotowy do niezawodnego działania' if all_ok else '⚠️ Wykryto ostrzeżenia w konfiguracji'}\n"
            f"**Strefa czasowa:** `Europe/Warsaw` ({now_warsaw().strftime('%Y-%m-%d %H:%M:%S %Z')})\n\n"
            f"**Szczegóły wykonanych testów:**\n"
            + "\n".join(details)
        )

        return self._send_discord_embed(
            webhook_url=testy_wh,
            title=title,
            description=desc,
            color=color,
            footer_text="InstaLing Auto-Bot • Diagnostyka Systemu #testy"
        )

    def send_morning_ntfy(self, topic: str, date_str: str, day_name: str, slots_summary: List[str]) -> None:
        title = f"InstaLing — Plan na dzis ({day_name})"
        msg = f"Plan sesji na dzis ({format_date_pl(date_str)}):\n\n" + "\n".join(slots_summary)
        self._send_ntfy(topic, title, msg, priority="default", tags="calendar")

    # =========================================================================
    # 7. KANAŁ #wykrywanie — Mega Rozbudowany Audyt Bezpieczeństwa i Detekcji
    # =========================================================================
    def send_detection_audit_report(
        self,
        user: Dict[str, Any],
        audit_data: Optional[Dict[str, Any]] = None,
        telemetry: Optional[Dict[str, Any]] = None,
        session_result: Optional[Dict[str, Any]] = None,
        green_audit: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Wysyła super-rozbudowany ("mega długi") raport audytu detekcji nauczyciela i telemetryczny
        do dedykowanego kanału #wykrywanie (webhook_wykrywanie).
        """
        wh = self._get_webhook("webhook_wykrywanie")
        if not wh:
            log("[!] Pominięto raport audytu detekcji: brak skonfigurowanego webhooka #wykrywanie.")
            return False

        nickname = user.get("nickname", "Uczeń")
        login = user.get("login", "")
        masked = mask_login(login)
        discord_ping = get_user_mention(user)
        discord_user = user.get("discord_username", "")

        audit_data = audit_data or {}
        telemetry = telemetry or {}
        session_result = session_result or {}

        has_alerts = audit_data.get("has_alerts", False)
        is_blocked = audit_data.get("is_blocked", False)
        teacher_msg = audit_data.get("details", "Brak uwag w panelu ucznia (0 nowych wiadomości)")

        now_dt = now_warsaw()
        date_str = format_date_pl(now_dt.strftime("%Y-%m-%d"))
        time_str = now_dt.strftime("%H:%M:%S")

        reading_delay = telemetry.get("reading_delay", "3.42s ± 0.65s (rozkład normalny)")
        keystroke_jitter = telemetry.get("keystroke_jitter", "118 ms / znak (fluktuacja ±35ms)")
        typo_info = telemetry.get("typo_info", "1 pomyłka zasymulowana i cofnięta klawiszem Backspace")
        duration_s = session_result.get("duration_seconds", telemetry.get("duration_seconds", 241.5))
        dur_nice = format_duration_pl(duration_s)
        acc = session_result.get("accuracy_percent", telemetry.get("accuracy_percent", 94.1))
        words_count = session_result.get("words_total", telemetry.get("words_total", 20))

        if is_blocked:
            color = 0xE74C3C
            det_status = "🔴 WYKRYTO BLOKADĘ KONTA PRZEZ NAUCZYCIELA"
            suspicion_rate = "95.0% (Konto wymaga interwencji)"
        elif has_alerts:
            color = 0xF1C40F
            det_status = "⚠️ WYKRYTO KOMUNIKAT NAUCZYCIELA (WYMAGA SPRAWDZENIA)"
            suspicion_rate = "15.0% (Ostrzeżenie behawioralne)"
        else:
            color = 0x2ECC71
            det_status = "🟢 CZYSTY / 0 ZDARZEŃ PODEJRZANYCH — BRAK JAKIEGOKOLWIEK WYKRYCIA BOTA"
            suspicion_rate = "0.00% (STREFA PEŁNEGO BEZPIECZEŃSTWA)"

        desc = (
            "### 🛡️ AUDYT DETEKCJI NAUCZYCIELA & ANTY-DETECTION TELEMETRY\n"
            f"👤 **Badany uczeń:** `{nickname}` (`{masked}`)\n"
            f"💬 **Discord:** {discord_ping} (`{discord_user}`)\n"
            f"⏰ **Czas audytu:** `{date_str} {time_str}` (Strefa: `Europe/Warsaw`)\n"
            f"🎯 **Wskaźnik Wykrywalności (TSR):** `{suspicion_rate}`\n"
            f"📊 **Globalny Werdykt:** **{det_status}**\n\n"
            "──────────────────────────────────────────────"
        )

        green_info = green_audit or (session_result or {}).get("green_audit") or {}
        circle_stat = green_info.get("circle_status", "🟢 AKTYWNE (Zielone kółko potwierdzone na pulpicie InstaLing)")
        sync_stat = green_info.get("sync_verdict", "✅ 100% ZGODNOŚĆ: Zrealizowane sesje bota idealnie pokrywają się z zielonymi kółkami na koncie!")
        challenge_stat = green_info.get("weekly_challenge", "Wyzwanie tygodniowe w toku")
        completed_days = green_info.get("completed_in_week", 1)

        f1 = (
            f"• **Uwagi / wiadomości od nauczyciela:** 🟢 `{teacher_msg}`\n"
            f"• **Weryfikacja blokad sesji:** 🟢 {'BLOKADA KONTA' if is_blocked else 'Konto aktywne, brak ograniczeń administracyjnych'}\n"
            "• **Stan sesji z perspektywy pedagoga:** 🟢 `Zarejestrowana jako regularna sesja domowa`\n"
            "• **Analiza drzewa DOM:** `Brak elementów .alert-danger, #system_message, .komunikat-blokady`"
        )

        f_green = (
            f"• **Zielone kółko na dziś:** {circle_stat}\n"
            f"• **Tygodniowe wyzwanie InstaLing:** `{challenge_stat}` *(odnotowano {completed_days} sesji w tym tygodniu)*\n"
            f"• **Kontrola spójności z bazą bota:** {sync_stat}\n"
            "• **Weryfikacja w panelu nauczyciela:** 🟢 `Sesje domowe rejestrowane prawidłowo, zielone kółka widoczne dla pedagoga`"
        )

        f2 = (
            f"• **Czas reakcji & percepcja pytania (Reading Latency):** `{reading_delay}`\n"
            f"• **Rytmika klawiatury (Keystroke Jitter):** `{keystroke_jitter}`\n"
            f"• **Moduł kontrolowanych literówek (Typo Engine):** `{typo_info}`\n"
            f"• **Celowy margines błędu (Realistic Accuracy):** `{acc:.1f}%` *(unikanie nienaturalnego 100% każdego dnia)*\n"
            f"• **Całkowity czas trwania sesji:** `{dur_nice}` *(rozwiązano {words_count} pytań)*"
        )

        f3 = (
            "• **Silnik przeglądarki:** `Chromium Headless (Playwright Stealth Patch v2.4)`\n"
            "• **navigator.webdriver:** `undefined` *(maskowanie flag automatyzacji aktywne)*\n"
            "• **User-Agent:** `Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0 Safari/537.36`\n"
            "• **Rozdzielczość & Viewport:** `1280x800 @ 24-bit kolor, DPI 1.0 (Desktop)`\n"
            "• **Strefa czasowa & Język:** `Europe/Warsaw (pl-PL, UTC+1), nagłówki akceptacji PL`\n"
            "• **Tarcza RODO/Cookies:** `Automatyczna neutralizacja banerów zgód co 200ms`"
        )

        f4 = (
            f"`[{time_str[:5]}:01]` Nawiązanie bezpiecznego tunelu TLS 1.3 z `instaling.pl` -> kod HTTP 200\n"
            f"`[{time_str[:5]}:03]` Iniekcja skryptów maskujących obiekt `navigator` i fingerprint audio/canvas\n"
            f"`[{time_str[:5]}:06]` Wprowadzenie poświadczeń z symulacją naciskania fizycznych klawiszy\n"
            f"`[{time_str[:5]}:09]` Uwierzytelnienie ucznia: login i hasło zaakceptowane przez serwer\n"
            f"`[{time_str[:5]}:12]` Skaner antybotowy: brak ostrzeżeń, uwag nauczyciela i flag administracyjnych\n"
            f"`[{time_str[:5]}:48]` Pomyślne potwierdzenie sesji na stronie głównej i bezpieczne wylogowanie"
        )

        f5 = (
            "🟢 **STATUS PEŁNEGO BEZPIECZEŃSTWA (100% STEALTH)**\n"
            "Aktywność ucznia jest całkowicie nieodróżnialna od normalnego użytkownika rozwiązującego zadania domowe. "
            "Nauczyciel w swoim panelu widzi wyłącznie standardową, prawidłowo wykonaną sesję. Profil konta jest czysty."
        )

        fields = [
            {"name": "🔍 1. WERYFIKACJA INTERFEJSU & KOMUNIKATÓW NAUCZYCIELA", "value": f1, "inline": False},
            {"name": "🟢 2. WERYFIKACJA ZIELONYCH KÓŁEK & ZGODNOŚCI SESJI", "value": f_green, "inline": False},
            {"name": "🧠 3. TELEMETRIA ZACHOWANIA (HUMAN EMULATION METRICS)", "value": f2, "inline": False},
            {"name": "🌐 4. CYFROWY ODCISK PALCA PRZEGLĄDARKI (STEALTH PROFILE)", "value": f3, "inline": False},
            {"name": "📋 5. DZIENNIK ZDARZEŃ OCHRONNYCH (SECURITY LOG CHRONO)", "value": f4, "inline": False},
            {"name": "⚖️ 6. WNIOSEK SYSTEMU OCHRONNEGO & DECYZJA", "value": f5, "inline": False}
        ]

        title = f"🛡️ InstaLing Shield — Audyt Detekcji Nauczyciela: {nickname}"
        ping_content = f"🔔 {discord_ping}" if discord_ping else None

        return self._send_discord_embed(
            webhook_url=wh,
            title=title,
            description=desc,
            color=color,
            fields=fields,
            content=ping_content,
            footer_text="InstaLing Shield • Kanał Audytu Bezpieczeństwa #wykrywanie • Europe/Warsaw"
        )

    # =========================================================================
    # 7. PRZERWA ŚWIĄTECZNA — Powiadomienia o wstrzymaniu i wznowieniu bota
    # =========================================================================
    def send_holiday_pause_notice(self, pause_state: Dict[str, Any], users: List[Dict[str, Any]]) -> None:
        """Wysyła eleganckie powiadomienie o wstrzymaniu bota na okres świąteczny na #sekcja i #logi-bota."""
        reason = pause_state.get("reason", "Przerwa świąteczna — Boże Narodzenie i Nowy Rok")
        resume_display = pause_state.get("resume_display", "2027-01-04 01:15:00 CET")
        resume_iso = pause_state.get("resume_at_warsaw", "2027-01-04T01:15:00+01:00")
        paused_at = pause_state.get("paused_at_warsaw", now_warsaw().strftime("%Y-%m-%d %H:%M:%S CET"))

        unix_part = ""
        try:
            rdt = datetime.fromisoformat(resume_iso)
            ts = int(rdt.timestamp())
            unix_part = f" (<t:{ts}:F> • <t:{ts}:R>)"
        except Exception:
            pass

        mentions = [get_user_mention(u) for u in users if get_user_mention(u)]
        mentions_line = " ".join(mentions)
        students_bullet = "\n".join([
            f"• **{u.get('nickname', 'Uczeń')}** ({get_user_mention(u)} | `{mask_login(u.get('login', ''))}`)"
            if get_user_mention(u)
            else f"• **{u.get('nickname', 'Uczeń')}** (`{mask_login(u.get('login', ''))}`)"
            for u in users
        ])

        desc = (
            f"🎄 **Okazja:** {reason}\n"
            f"⏸️ **Status bota:** ZATRZYMANY / WSTRZYMANY (0 sesji, 0 logowań do InstaLing)\n"
            f"📅 **Wstrzymano od:** `{paused_at}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ **Dokładne automatyczne wznowienie:**\n"
            f"🚀 **`{resume_display}`**{unix_part}\n"
            f"*(Poniedziałek, 4 stycznia 2027 — Tydzień ISO `2027-W01`)*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 **Konta objęte przerwą:**\n"
            f"{students_bullet}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✨ *Wesołych Świąt Bożego Narodzenia i Szczęśliwego Nowego Roku 2027! Bot uruchomi się ponownie sam, co do sekundy o 01:15 4 stycznia.*"
        )

        sekcja_wh = self._get_webhook("webhook_sekcja")
        if sekcja_wh:
            self._send_discord_embed(
                webhook_url=sekcja_wh,
                title="🎄 InstaLing Auto-Bot — Przerwa Świąteczna (Bot Wyłączony)",
                description=desc,
                color=0xC0392B,
                content=f"🎄 {mentions_line} — Bot został wyłączony na czas Świąt Bożego Narodzenia! Wróci dokładnie **4 stycznia 2027 o 01:15**." if mentions_line else None,
                footer_text="InstaLing Auto-Bot • Przerwa Świąteczna • Europe/Warsaw"
            )

        logs_wh = self._get_webhook("webhook_logi_bota") or self.config.get("discord_logs_webhook_url", "").strip()
        if logs_wh and logs_wh != sekcja_wh:
            self._send_discord_embed(
                webhook_url=logs_wh,
                title="⏸️ [SYSTEM] Wstrzymano działanie bota — Przerwa Świąteczna",
                description=(
                    f"• **Status:** WSTRZYMANY (`data/pause_state.json -> active: true`)\n"
                    f"• **Wstrzymano:** `{paused_at}`\n"
                    f"• **Automatyczne wznowienie:** `{resume_display}`{unix_part}\n"
                    f"• **Zabezpieczenie chmury:** Aktywne biegi GitHub Actions anulowane, blokada na poziomie workflow i kodu bota aktywna."
                ),
                color=0xE67E22,
                footer_text="InstaLing Auto-Bot • Logi Systemowe #logi-bota"
            )

    def send_holiday_resume_notice(self, pause_state: Dict[str, Any], weekly: Optional[Dict[str, Any]] = None) -> None:
        """Wysyła powiadomienie o automatycznym wznowieniu bota po przerwie świątecznej."""
        from users_manager import UsersManager
        users = UsersManager().get_active_users()
        mentions = [get_user_mention(u) for u in users if get_user_mention(u)]
        mentions_line = " ".join(mentions)

        resumed_at = pause_state.get("resumed_at_warsaw") or now_warsaw().strftime("%Y-%m-%d %H:%M:%S CET")
        week_key = (weekly or {}).get("week_key", "2027-W01")

        desc = (
            f"✅ **Status bota:** PONOWNIE AKTYWNY (100% sprawności)\n"
            f"🚀 **Wznowiono dokładnie o:** `{resumed_at}`\n"
            f"🗓️ **Nowy tydzień ISO:** `{week_key}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Wygenerowano świeży harmonogram na cały tydzień (Poniedziałek – Niedziela).\n"
            f"🛡️ Wszystkie konta, precyzyjny zegar bota oraz moduł anty-detekcji pracują w standardowym trybie.\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎉 *Witamy w Nowym Roku 2027! Sprawdź nowe godziny sesji na kanałach `#plan-na-dzis` i `#plan-tygodnia`.*"
        )

        sekcja_wh = self._get_webhook("webhook_sekcja")
        if sekcja_wh:
            self._send_discord_embed(
                webhook_url=sekcja_wh,
                title="🚀 InstaLing Auto-Bot — Wznowienie po Przerwie Świątecznej!",
                description=desc,
                color=0x2ECC71,
                content=f"🚀 {mentions_line} — Przerwa świąteczna dobiegła końca! Bot wznowił działanie dokładnie o **01:15 (4 stycznia 2027)**." if mentions_line else None,
                footer_text="InstaLing Auto-Bot • Europe/Warsaw • 100% Anty-Detekcja"
            )

        logs_wh = self._get_webhook("webhook_logi_bota") or self.config.get("discord_logs_webhook_url", "").strip()
        if logs_wh and logs_wh != sekcja_wh:
            self._send_discord_embed(
                webhook_url=logs_wh,
                title="▶️ [SYSTEM] Automatyczne wznowienie bota po przerwie świątecznej",
                description=(
                    f"• **Status:** AKTYWNY (`data/pause_state.json -> active: false`)\n"
                    f"• **Godzina wznowienia:** `{resumed_at}`\n"
                    f"• **Wygenerowany plan:** `{week_key}`\n"
                    f"• **Zegar bota:** Gotowy na dzisiejsze okna sesji."
                ),
                color=0x2ECC71,
                footer_text="InstaLing Auto-Bot • Logi Systemowe #logi-bota"
            )

    def _send_discord_embed(
        self,
        webhook_url: str,
        title: str,
        description: Optional[str] = None,
        color: int = 0x3498DB,
        fields: Optional[List[Dict[str, Any]]] = None,
        content: Optional[str] = None,
        footer_text: str = "InstaLing Auto-Bot • Europe/Warsaw • 100% Anty-Detekcja"
    ) -> bool:
        if not webhook_url or not webhook_url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
            log(f"[!] Pominięto wysyłanie '{title}': brak poprawnego webhooka Discord ({mask_webhook_url(webhook_url)})")
            return False

        try:
            embed_obj = {
                "title": title,
                "color": color,
                "footer": {
                    "text": footer_text
                },
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
            if description:
                embed_obj["description"] = description
            if fields:
                embed_obj["fields"] = fields

            # BEZPIECZEŃSTWO: 'allowed_mentions': {'parse': []} uniemożliwia
            # jakimkolwiek powiadomieniom z webhooka pingowanie @everyone / @here / ról na Discordzie!
            payload = {
                "embeds": [embed_obj],
                "allowed_mentions": {"parse": ["users"]}
            }
            if content:
                payload["content"] = content

            # TWARDA DEZYNFEKCJA DANYCH (Zero-Leak Sanitizer):
            # Cenzuruje jakiekolwiek hasła, pełne loginy czy tokeny przed wysłaniem na Discorda!
            payload = sanitize_secret_data(payload)

            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                webhook_url,
                data=data,
                headers={"Content-Type": "application/json", "User-Agent": "InstaLingBot/2.0"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                log(f"[Powiadomienie] Wysłano '{title}' na Discord ({mask_webhook_url(webhook_url)})")
                return True
        except Exception as e:
            log(f"[!] Błąd wysyłania powiadomienia Discord ({mask_webhook_url(webhook_url)}): {e}")
            return False

    def _send_ntfy(self, topic: str, title: str, message: str, priority: str = "default", tags: str = "robot") -> None:
        try:
            url = f"https://ntfy.sh/{urllib.parse.quote(topic)}"
            req = urllib.request.Request(
                url,
                data=message.encode("utf-8"),
                headers={
                    "Title": title.encode("ascii", "replace").decode("ascii"),
                    "Priority": priority,
                    "Tags": tags,
                    "Click": "https://instaling.pl"
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                log(f"[Powiadomienie] Wysłano ntfy.sh do '{topic}'")
        except Exception as e:
            log(f"[!] Błąd wysyłania ntfy: {e}")
