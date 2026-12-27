import json, os, smtplib, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText

SERVICE = "tvYeyakTennis2026"  # 해가 바뀌어 서비스명이 달라지면 여기만 수정
BOOK = "https://yeyak.seoul.go.kr/web/reservation/selectReservView.do?rsv_svc_id="
DIGEST_DAYS = 14
NOW = datetime.now(timezone(timedelta(hours=9)))
TODAY = NOW.strftime("%Y-%m-%d")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data, indent=1):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent, sort_keys=True,
                  separators=None if indent else (",", ":"))


def fetch(start):
    key = os.environ["SEOUL_API_KEY"].strip()
    url = f"http://openapi.seoul.go.kr:8088/{key}/json/{SERVICE}/{start}/{start + 999}/"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as res:
                return json.load(res)[SERVICE]
        except Exception:
            time.sleep(3 * (attempt + 1))
    # 일부만 받은 데이터로 판단하지 않도록 중단 (주소에 키가 있어 출력하지 않음)
    raise SystemExit(f"API 호출 실패: {start}번째부터")


def fetch_all():
    first = fetch(1)
    starts = range(1001, int(first["list_total_count"]) + 1, 1000)
    with ThreadPoolExecutor(max_workers=5) as pool:
        pages = [first] + list(pool.map(fetch, starts))
    return [r for p in pages for r in p["row"]]


def day_label(d):
    x = date.fromisoformat(d)
    return f"{x.month}/{x.day}({'월화수목금토일'[x.weekday()]})"


def send(subject, body):
    user = os.environ["GMAIL_ADDRESS"].strip()
    msg = MIMEText(body, _charset="utf-8")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = os.environ["MAIL_TO"].strip()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(user, os.environ["GMAIL_APP_PASSWORD"].replace(" ", ""))
        smtp.send_message(msg)


def main(rows, settings, state):
    now_key = (TODAY, NOW.strftime("%H:%M"))
    catalog, empty = {}, {}
    for r in rows:
        if r["USE_DE"] < TODAY:
            continue
        svc = catalog.setdefault(r["PLACE_NM"], {}).setdefault(
            r["SVC_ID"], {"name": r["SVC_NM"], "dates": {}})
        svc["dates"].setdefault(r["USE_DE"], set()).add(r["USE_BEGIN_HM"])
        if (r["RESVE_POSBL_YN"] == "Y" and r["REMNDR_CO"] >= 1
                and (r["USE_DE"], r["USE_BEGIN_HM"]) > now_key):
            empty.setdefault(r["SVC_ID"], set()).add((r["USE_DE"], r["USE_BEGIN_HM"]))
    live = {s for courts in catalog.values() for s in courts}
    save("catalog.json", {p: {s: {"name": c["name"],
                                  "dates": {d: sorted(t) for d, t in c["dates"].items()}}
                              for s, c in courts.items()}
                          for p, courts in catalog.items()}, indent=None)

    opened = state.setdefault("open", {})
    ended = state.setdefault("ended", [])
    current, new_mails, end_lines = {}, [], []
    for a in settings.get("alerts", []):
        if "date" in a:      # 캘린더에서 날짜를 고른 알림
            label = f"{day_label(a['date'])} {a['time']} · {a['court']}"
            if (a["date"], a["time"]) <= now_key:
                continue     # 지난 일정: 화면에 회색으로 보이고 메일은 보내지 않음
            found = [a["date"]] if (a["date"], a["time"]) in empty.get(a["svc"], set()) else []
        else:                # 예전 방식(요일) 알림
            label = f"{a['court']} {'일월화수목금토'[a['day']]} {a['time']}"
            if a["svc"] not in live:
                if a["id"] not in ended:
                    end_lines.append(label)
                    ended.append(a["id"])
                continue
            found = sorted(d for d, t in empty.get(a["svc"], set())
                           if t == a["time"]
                           and (date.fromisoformat(d).weekday() + 1) % 7 == a["day"])
        current[a["id"]] = found
        fresh = [d for d in found if d not in opened.get(a["id"], [])]
        if fresh:
            if "date" in a:
                title, detail = label, label
            else:            # 요일 알림은 새로 열린 날짜를 제목에 넣음
                more = f" 외 {len(fresh) - 1}일" if len(fresh) > 1 else ""
                title = f"{day_label(fresh[0])} {a['time']}{more} · {a['court']}"
                detail = f"{', '.join(day_label(d) for d in fresh)} {a['time']} · {a['court']}"
            new_mails.append((title, f"{detail}\n\n예약: {BOOK}{a['svc']}"))

    for title, body in new_mails:   # 알림 하나에 메일 하나
        send(f"[오늘의 코트] {title}에 빈 코트가 생겼어요!", body)
    state["open"] = current
    if end_lines:
        send("[오늘의 코트] 종료된 알림이 있어요",
             "이용 기간이 끝났어요. 새 코트로 다시 추가해 주세요.\n\n" + "\n".join(end_lines))
    save("seen.json", state)

    favorites = settings.get("favorites", [])
    if (favorites and state.get("digestDate") != TODAY
            and now_key[1] >= settings.get("digestTime", "09:00")):
        until = (NOW + timedelta(days=DIGEST_DAYS)).strftime("%Y-%m-%d")
        blocks = []
        for place in favorites:
            lines = []
            for svc, court in catalog.get(place, {}).items():
                by_day = {}
                for d, t in empty.get(svc, set()):
                    if d <= until:
                        by_day.setdefault(d, []).append(t)
                lines += [(d, f"{day_label(d)} {court['name']}: {', '.join(sorted(ts))}")
                          for d, ts in by_day.items()]
            body = "\n".join(text for _, text in sorted(lines)) or "빈자리가 없어요."
            blocks.append(f"■ {place}\n{body}")
        send("[오늘의 코트] 즐겨찾는 코트의 잔여 코트를 확인하세요!",
             "\n\n".join(blocks) + "\n\n예약: https://yeyak.seoul.go.kr")
        state["digestDate"] = TODAY
        save("seen.json", state)


if __name__ == "__main__":
    main(fetch_all(), load("settings.json", {}), load("seen.json", {}))
