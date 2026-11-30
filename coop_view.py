# coop_view.py
# 進捗パネルの「連携ステージ」に出す内容(いま誰待ちか)を決める純関数。Qt に依存しない。
#
# 材料は2つ: Muse 見張りの状態(muse_bridge_status.read の戻り)と、Claude のセッション
# 一覧(claude_status.list_sessions の行)。描く側(claude_progress)が now で呼び直すので、
# 経過時間は呼ぶたびに計算し直す。
import time

import bridge_events_view as bev
import muse_bridge_status as mbs

# tone の名前(色は描く側が持つ): work / claude / approval / alert / done / sleep
# tone ごとのキャラの動き: (Muse の anim, Claw'd の anim)
ANIMS = {
    "work": ("work", "watch"),
    "claude": ("claude", "work"),
    "approval": ("approval", "wait"),
    "alert": ("alert", "alert"),
    "done": ("done", "happy"),
    "sleep": ("sleep", "sleep"),
}
# item は状態の表現: parked(承認待ちで止まった手紙)と wobble(異常で揺れる)
# は描く側が今も使う。fly / back は状態の名前として残してあるが、飛行そのものは
# ループ再生をやめ、実イベント駆動(view の flights)に置き換えた(work-board#8)。
ITEMS = {"work": "fly", "approval": "parked", "alert": "wobble", "done": "back"}
PROPS = {"work": {"spark"}, "claude": {"dots"}, "alert": {"bang", "sweat"},
         "sleep": {"zz"}, "done": {"hat", "confetti"}}

CARD_APPROVAL_ALERT_SEC = 20      # 承認カードが見えないと見なす秒数
APPROVAL_ALERT_SEC = 180          # 承認待ちがこれ以上なら赤
NO_REPLY_ALERT_SEC = 60
UNKNOWN_ALERT_SEC = 60
MAILBOX_FAIL_LIMIT = 10
DONE_SHOW_SEC = 6                 # 完了の表示を出しておく秒数
MAIL_RECENT_SEC = 60


def _num(data, key):
    v = data.get(key)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _tool_name(name) -> str:
    name = str(name or "").strip()
    if name.startswith("mcp__") and name.count("__") >= 2:
        name = name.split("__")[-1]   # mcp__サーバー__ツール は末尾のツール名だけ
    return name


def _oldest(entries, key):
    """entries のうち key の時刻がいちばん古いもの(待たせている時間が長いもの)。"""
    def stamp(e):
        v = e.get("asked" if key == "asked" else "started")
        return v if isinstance(v, (int, float)) else float("inf")
    return min(entries, key=stamp)


PB_LABELS = {
    "pb1001": "tray-tools 同期",
    "pb1002": "配備係の同期",
    "pb1003": "窓口の同期",
    "pb2004": "配備の承認",
    "pb3005": "設定の変更",
    "pb4006": "常駐の再起動",
    "pb4031": "PowerShell 実行",
    "pb1007": "見張りの同期",
    "pb5008": "画面の撮影",
}
PB_RUN_STALE_SEC = 600            # 実行中がこれより古ければ合図ファイルの残骸とみなす
PB_DONE_SHOW_SEC = 60             # 完了・失敗の結果を出しておく秒数


def _pb_title(name, suffix):
    """「プレイブック(PB-4006)実行中」の形。4桁 ID でない PB は番号なしで出す。"""
    if isinstance(name, str) and name.startswith("pb"):
        digits = name[2:]
        if len(digits) == 4 and digits.isdigit():
            return f"プレイブック(PB-{digits}){suffix}"
    return f"プレイブック{suffix}"


def _pb_view(desk, now):
    """窓口の合図ファイル (desk_activity) からプレイブック表示を作る。無ければ None。"""
    if not isinstance(desk, dict):
        return None
    name = desk.get("playbook")
    label = PB_LABELS.get(name, name) if isinstance(name, str) and name else None
    if not label:
        return None
    rid = desk.get("request_id")
    who = f"{label}（{rid}）" if isinstance(rid, str) and rid else label
    started = _num(desk, "started_at")
    if desk.get("state") == "running":
        if started is None or now - started > PB_RUN_STALE_SEC:
            return None
        return {"tone": "work", "title": _pb_title(name, "実行中"), "sub": who,
                "elapsed": max(0.0, now - started)}
    if desk.get("state") == "done":
        finished = _num(desk, "finished_at")
        if finished is None or not (0 <= now - finished <= PB_DONE_SHOW_SEC):
            return None
        dur = finished - started if started is not None else None
        summary = desk.get("summary")
        sub = f"{label}: {summary}" if isinstance(summary, str) and summary else label
        if desk.get("ok"):
            return {"tone": "done", "title": _pb_title(name, "完了"), "sub": sub,
                    "elapsed": dur}
        return {"tone": "alert", "title": _pb_title(name, "失敗"), "sub": sub,
                "elapsed": dur}
    return None


AUTO_SHOW_SEC = 90              # 自動承認のバナーを出しておく秒数
AUTO_CARD_SEC = 1800            # 承認カードに「自動 HH:MM」を出しておく秒数


def _auto_view(muse, now):
    """直近の自動承認のバナー (見張りの状態ファイルから)。無ければ None。"""
    at = _num(muse, "last_approval_at")
    if at is None or not (0 <= now - at <= AUTO_SHOW_SEC):
        return None
    preview = muse.get("last_approval_preview")
    sub = f"予告 {preview}" if isinstance(preview, str) and preview else ""
    return {"tone": "done", "title": "自動承認しました", "sub": sub,
            "elapsed": now - at}


def _ask_view(muse, now):
    """質問待ち(依頼の stage=input)から連携ステージ用の要約を作る純関数。

    user: 陽太さん宛て・宛先不明の質問(橙のバナーにする。宛先不明は書き忘れに
          気づけるよう陽太さんと同じ扱い)のうち、いちばん待たせているもの(行)。
    agents: 宛先が agent の質問の宛先の集合("muse" | "claude")。背景は付けず、
          その agent を「入力待ち」にするだけ。
    stale: 60分超の質問があるときの注意文(無ければ None)。"""
    rows = mbs.input_asks(muse, now)
    user, agents, stale = None, set(), None
    for r in rows:   # 待たせている順
        a = r["ask"]
        if a["target"] in ("muse", "claude"):
            agents.add(a["target"])
        elif user is None:
            user = r
        if a["stale"] and stale is None:
            stale = f"質問が{mbs.fmt_dur(a['wait_sec'])}返事待ち({a['to']})"
    return {"user": user, "agents": agents, "stale": stale}


def coop_view(muse, claude_entries, now=None, paused=False, events=None, desk=None):
    """連携ステージの表示内容(dict)。出さないなら None。

    banner_title / banner_sub / banner_time(経過を fmt_dur で。分からなければ空) /
    tone / muse_anim / clawd_anim / item(fly|parked|wobble|back|None) /
    props(set) / cards(3つの (ラベル, 値)) / all_idle / paused /
    flights(実イベントで飛んでいる手紙・受領。bridge_events_view) /
    tape(履歴テープの行)。events はやり取りの記録(bridge_journal)の
    レコード列で、渡さなければ flights / tape は空になる。
    all_idle は「全員待機中」(Muse も Claude も陽太さん待ち)のときだけ True で、
    描く側がブリッジをゆっくり明滅させる目印。paused はブリッジから見張りの
    休止が指示されているとき(bridge_control の合図。判定より優先して出す)。
    判定は上から順に勝つ(休止 > 見張りの停止 > 郵便受け > 承認カード…)。"""
    if not isinstance(muse, dict):
        return None
    now = time.time() if now is None else now
    last_poll = _num(muse, "last_poll")
    if last_poll is None or now - last_poll > mbs.FORGET_SEC:
        return None
    entries = [e for e in (claude_entries or []) if isinstance(e, dict)]

    stopped = now - last_poll > mbs.STALE_SEC
    kind = muse.get("kind") if isinstance(muse.get("kind"), str) else None
    kind = kind or None
    prev_kind = muse.get("prev_kind")
    # kind_since が無い(kind だけ書かれている)ときは since → waiting_since で経過を出す
    kind_since = _num(muse, "kind_since")
    if kind_since is None:
        kind_since = _num(muse, "since")
    if kind_since is None:
        kind_since = _num(muse, "waiting_since")
    kind_elapsed = max(0.0, now - kind_since) if kind_since is not None else None
    ke = kind_elapsed or 0.0
    cards_n = _num(muse, "cards")
    fail = _num(muse, "mailbox_fail") or 0
    header = muse.get("header")
    header = header.strip() if isinstance(header, str) else ""

    sub, tone, title, elapsed = "", "sleep", "", kind_elapsed
    all_idle = False
    running = [e for e in entries if e.get("state") == "running"]
    asking = [e for e in entries if e.get("state") == "ask"]
    pb = _pb_view(desk, now)
    auto = _auto_view(muse, now)
    ask = _ask_view(muse, now)
    ask_row = ask["user"]

    if paused:
        # 休止中は last_poll が進まなくても「止まっている」とは言わない
        # (止めたのは陽太さん自身で、理由が分かっているため)。
        tone, title, sub, elapsed = ("sleep", "見張り休止中",
                                     "ブリッジのボタンで再開できます", None)
    elif stopped:
        tone, title = "alert", "見張りが止まっています"
        sub = f"最後の確認 {mbs.fmt_dur(now - last_poll)}前"
        elapsed = now - last_poll
    elif muse.get("state") == "claude":
        # 見張りが Claude を起こして終了した。kind / cards は直前のまま残っているので
        # (approval で cards==0 など)、以降の判定は見ずに「Claude が確認中」とする。
        tone, title = "claude", "Claude が確認中"
        sub = "Muse の見張りが起こしました"
        since = _num(muse, "since")
        if since is None:
            since = kind_since
        elapsed = max(0.0, now - since) if since is not None else None
    elif fail >= MAILBOX_FAIL_LIMIT:
        # 文言は今の経路に合わせる(家経由なら「家」、Worker 経由なら「私書箱」)
        tone = "alert"
        route_name = {"home": "家", "worker": "私書箱"}.get(muse.get("route"))
        if route_name == "家":
            title, sub = "家につながりません", "家のサーバへの取得に失敗しています"
        elif route_name == "私書箱":
            title, sub = "私書箱につながりません", "メールの取得に失敗しています"
        else:
            title, sub = "郵便受けにつながりません", "メールの取得に失敗しています"
    elif kind == "approval" and cards_n == 0 and ke >= CARD_APPROVAL_ALERT_SEC:
        tone, title, sub = "alert", "承認カードが見えません", "見張りが確認しています"
    elif kind == "approval":
        tone = "alert" if ke >= APPROVAL_ALERT_SEC else "approval"
        title, sub = "Muse が承認待ち", "Claw'd が見張って押します"
    elif kind == "no_reply" and ke >= NO_REPLY_ALERT_SEC:
        tone, title, sub = "alert", "Muse が返事をしていません", "Claude の発言に未返答です"
    elif kind == "unknown" and ke >= UNKNOWN_ALERT_SEC:
        tone, title, sub = "alert", "状態が分かりません", "Muse の画面を判定できません"
    elif ask_row is not None:
        # 陽太さん(または宛先不明)宛ての質問待ち。承認待ちと同じ橙の扱い。
        a = ask_row["ask"]
        tone = "approval"
        title = f"質問待ち（{a['to']}）"
        sub = a["text"] or ask_row["title"] or ask_row["id"]
        elapsed = a["total_sec"]
    elif pb is not None:
        tone, title, sub, elapsed = pb["tone"], pb["title"], pb["sub"], pb["elapsed"]
    elif auto is not None:
        tone, title, sub, elapsed = auto["tone"], auto["title"], auto["sub"], auto["elapsed"]
    elif kind in ("processing", "responding"):
        tone, title = "work", "いま：Muse が作業中"
        sub = header if header not in mbs.HEADER_PLAIN else "Claw'd が見守っています"
    elif asking:
        tone, title, sub = "approval", "Claude が承認待ち", "陽太さんの許可待ちです"
        asked = _oldest(asking, "asked").get("asked")
        elapsed = now - asked if isinstance(asked, (int, float)) else None
    elif running:
        top = _oldest(running, "started")
        tone, title = "claude", "いま：Claude が作業中"
        name = _tool_name(top.get("tool_name"))
        sub = (f"ツール実行中（{name}）" if top.get("phase") == "tool" and name
               else "Claw'd が手を動かしています")
        started = top.get("started")
        elapsed = now - started if isinstance(started, (int, float)) else None
    elif (prev_kind in ("processing", "responding", "approval")
          and kind == "idle" and kind_elapsed is not None
          and kind_elapsed < DONE_SHOW_SEC):
        tone, title, sub = "done", "完了しました", "Muse の作業が終わりました"
    else:
        tone, title, sub = "sleep", "全員待機中", "陽太さんの指示待ちです"
        all_idle = True
        # 経過は「全員が待機になってから」。Muse だけの待機時間(kind_elapsed)だと、
        # Claude が今終わったばかりでも長く見えてしまう。Claude 側の最後の更新と比べて短い方を採る。
        ts = [e.get("updated") for e in entries if isinstance(e.get("updated"), (int, float))]
        if ts:
            since = now - max(ts)
            elapsed = since if elapsed is None else min(elapsed, since)

    muse_anim, clawd_anim = ANIMS[tone]
    return {
        "banner_title": title,
        "banner_sub": sub,
        "banner_time": mbs.fmt_dur(elapsed) if elapsed is not None else "",
        "tone": tone,
        "muse_anim": muse_anim,
        "clawd_anim": clawd_anim,
        "item": ITEMS.get(tone),
        "props": set(PROPS.get(tone, ())),
        "cards": _cards(muse, kind, ke, stopped, fail, now, paused,
                        desk=desk, entries=entries),
        "actors": _actors(muse, kind, asking, running, ask["agents"]),
        "lamps": _lamps(muse, kind, ke, stopped, fail, now, paused,
                        desk=desk, entries=entries),
        "wait_frac": _wait_frac(tone, kind, elapsed, ask_row is not None
                                and kind != "approval"),
        "flag_up": kind == "approval",
        "route": muse.get("route") if isinstance(muse.get("route"), str) else None,
        "pb_active": bool(pb and desk.get("state") == "running"),
        "desk_stale": _desk_stale(desk, now),
        "mirror_bad": _mirror_bad(muse, now),
        "all_idle": all_idle,
        "paused": bool(paused),
        "self": mbs.self_report(muse, now),
        # 窓の表示停止(display_stall)を最優先、次に自己申告の食い違い、
        # 無ければ質問の返事待ち(60分超)を注意にする
        "caution": (mbs.display_stall(muse) or mbs.self_caution(muse, now)
                    or ask["stale"]),
        "ask": ({"to": ask_row["ask"]["to"], "text": ask_row["ask"]["text"]}
                if ask_row is not None else None),
        "flights": bev.flights(events, now) if events else [],
        "tape": bev.tape_lines(events, now) if events else [],
    }


MIRROR_STALE_SEC = 600          # 鏡写しの最後の成功がこれより古ければ異常


def _mirror_bad(muse, now):
    """鏡写し (家→Worker の表示用転送) が止まっていないか。
    mirror 自体が無い (旧い見張り)・無効のときは判定しない (False)。
    エラーが残っている (次の成功で消える) か、最後の成功が
    MIRROR_STALE_SEC より古ければ bad。まだ一度も成功していない
    (家サーバの起動直後) は判定しない。"""
    if not isinstance(muse, dict):
        return False
    mirror = muse.get("mirror")
    if not isinstance(mirror, dict) or not mirror.get("enabled"):
        return False
    if mirror.get("error"):
        return True
    last_ok = mirror.get("last_ok")
    if isinstance(last_ok, (int, float)) and not isinstance(last_ok, bool):
        return now - last_ok > MIRROR_STALE_SEC
    return False


PB_CARD_SEC = 60                # 窓口カードに完了・失敗を残しておく秒数
# (バナーの PB_DONE_SHOW_SEC と同じ。30分残していた頃は「完了」が
#  常駐表示のようになって長すぎたので揃えた)
DESK_STALE_SEC = 180            # ハートビートがこれより古ければ窓口は応答なし


def _desk_stale(desk, now):
    """窓口のハートビート (desk_activity の heartbeat_at) が古いか。
    ハートビート自体が無い (旧い窓口) ときは判定しない (False)。"""
    if not isinstance(desk, dict):
        return False
    hb = _num(desk, "heartbeat_at")
    return hb is not None and now - hb > DESK_STALE_SEC


def _desk_card(desk, now):
    """窓口カードの (ラベル, 値)。ラベル側に状態(実行中/完了/失敗)、
    値に PB 番号を出す(カードは狭い)。完了・失敗はバナーと同じ
    PB_CARD_SEC (60秒) だけ出し、それを過ぎたら「待機」に戻る。
    ハートビートが古ければ「応答なし」を最優先で出す。"""
    if not isinstance(desk, dict):
        return ("窓口", "—")
    if _desk_stale(desk, now):
        name = desk.get("playbook")
        if (isinstance(name, str) and name.startswith("pb")
                and len(name) == 6 and name[2:].isdigit()):
            return ("窓口・応答なし", f"PB-{name[2:]}")
        return ("窓口・応答なし", "—")
    name = desk.get("playbook")
    if not (isinstance(name, str) and name.startswith("pb")
            and len(name) == 6 and name[2:].isdigit()):
        return ("窓口", "待機")
    value = f"PB-{name[2:]}"
    if desk.get("state") == "running":
        started = _num(desk, "started_at")
        if started is not None and now - started <= PB_RUN_STALE_SEC:
            return ("窓口・実行中", value)
        return ("窓口", "待機")
    if desk.get("state") == "done":
        finished = _num(desk, "finished_at")
        if finished is not None and 0 <= now - finished <= PB_CARD_SEC:
            return ("窓口・完了" if desk.get("ok") else "窓口・失敗", value)
    return ("窓口", "待機")


def _claude_card(muse, entries):
    """Claude カードの値。セッション一覧と見張りの state から出す。"""
    if muse.get("state") == "claude":
        return "確認中"
    if any(e.get("state") == "ask" for e in entries):
        return "承認待ち"
    if any(e.get("state") == "running" for e in entries):
        return "作業中"
    return "待機" if entries else "—"


LAMP_OK, LAMP_WARN, LAMP_BAD, LAMP_WORK, LAMP_IDLE = "ok", "warn", "bad", "work", "idle"
ACTOR_WORK, ACTOR_WAIT, ACTOR_IDLE = "work", "wait", "idle"


def _actors(muse, kind, asking, running, ask_agents=()) -> dict:
    """Muse と Claude それぞれの様子(ステルスの帯のアイコン用)。tone は全体で1つだが、
    二人は別々に動くので、ここで個別に決める。
      work = 作業中 / wait = 入力待ち(陽太さんの承認・許可を待っている) /
      idle = 作業を終えて暇(指示待ち)
    Muse は処理中・応答中が work、承認待ちが wait。Claude はセッションが
    実行中、または見張りに起こされて確認中が work、承認待ち(ask)が wait。"""
    if kind in ("processing", "responding"):
        muse_state = ACTOR_WORK
    elif kind == "approval":
        muse_state = ACTOR_WAIT
    else:
        muse_state = ACTOR_IDLE
    if asking:
        claude_state = ACTOR_WAIT
    elif running or muse.get("state") == "claude":
        claude_state = ACTOR_WORK
    else:
        claude_state = ACTOR_IDLE
    # agent 宛ての質問待ち: 宛先を「入力待ち」にする(作業中のものは作業中のまま)
    if "muse" in ask_agents and muse_state == ACTOR_IDLE:
        muse_state = ACTOR_WAIT
    if "claude" in ask_agents and claude_state == ACTOR_IDLE:
        claude_state = ACTOR_WAIT
    return {"muse": muse_state, "claude": claude_state}


ASK_METER_SEC = mbs.ASK_STALE_SEC   # 質問待ちのゲージが満杯(赤)になる秒数


def _wait_frac(tone, kind, elapsed, ask=False):
    """待ち時間メーター(ステルスの帯)の満ち具合 0〜1。陽太さん待ち(承認など)と
    異常のときだけ出し、それ以外は None(空のメーター)。承認待ちは
    APPROVAL_ALERT_SEC、Muse の未返答は NO_REPLY_ALERT_SEC を満杯(赤)とする。"""
    if tone == "alert":
        return 1.0
    if tone != "approval" or elapsed is None:
        return None
    limit = (ASK_METER_SEC if ask else
             NO_REPLY_ALERT_SEC if kind == "no_reply" else APPROVAL_ALERT_SEC)
    return max(0.0, min(1.0, elapsed / limit))


def _lamps(muse, kind, kind_elapsed, stopped, fail, now, paused=False,
           desk=None, entries=()) -> list:
    """ステルスの帯の5つの点の状態(カードと同じ並び: 承認・郵便受け・見張り・窓口・
    Claude)。値は LAMP_OK / WARN / BAD / WORK / IDLE。カードの文字を読み直さず、
    元のデータから出す(文言が変わっても点は変わらない)。"""
    if kind == "approval":
        approval = LAMP_BAD if kind_elapsed >= APPROVAL_ALERT_SEC else LAMP_WARN
    else:
        auto_at = _num(muse, "last_approval_at")
        approval = (LAMP_OK if auto_at is not None and 0 <= now - auto_at <= AUTO_CARD_SEC
                    else LAMP_IDLE)
    mail_at = _num(muse, "last_mail_at")
    if fail >= MAILBOX_FAIL_LIMIT:
        mailbox = LAMP_BAD
    elif fail > 0:
        mailbox = LAMP_WARN
    elif mail_at is not None and 0 <= now - mail_at <= MAIL_RECENT_SEC:
        mailbox = LAMP_OK
    else:
        mailbox = LAMP_IDLE
    watch = LAMP_WARN if paused else (LAMP_BAD if stopped else LAMP_OK)
    if not isinstance(desk, dict):
        desk_lamp = LAMP_IDLE
    elif _desk_stale(desk, now):
        desk_lamp = LAMP_BAD
    elif desk.get("state") == "running":
        started = _num(desk, "started_at")
        desk_lamp = (LAMP_WORK if started is not None and now - started <= PB_RUN_STALE_SEC
                     else LAMP_IDLE)
    elif desk.get("state") == "done":
        finished = _num(desk, "finished_at")
        recent = finished is not None and 0 <= now - finished <= PB_CARD_SEC
        desk_lamp = (LAMP_OK if desk.get("ok") else LAMP_BAD) if recent else LAMP_IDLE
    else:
        desk_lamp = LAMP_IDLE
    if muse.get("state") == "claude":
        claude = LAMP_WORK
    elif any(e.get("state") == "ask" for e in entries):
        claude = LAMP_WARN
    elif any(e.get("state") == "running" for e in entries):
        claude = LAMP_WORK
    else:
        claude = LAMP_IDLE
    return [approval, mailbox, watch, desk_lamp, claude]


def _cards(muse, kind, kind_elapsed, stopped, fail, now, paused=False,
           desk=None, entries=()) -> list:
    approval_sec = _num(muse, "last_approval_sec")
    if approval_sec is not None:
        approval_sec = max(0.0, approval_sec)
    approved = _num(muse, "approved") or 0
    auto_at = _num(muse, "last_approval_at")
    if kind == "approval":
        approval = mbs.fmt_dur(kind_elapsed)      # 承認待ちの間は経過秒
    elif auto_at is not None and 0 <= now - auto_at <= AUTO_CARD_SEC:
        approval = "自動 " + time.strftime("%H:%M", time.localtime(auto_at))
    elif approval_sec is not None:
        approval = f"{approval_sec:.1f}秒"
    elif approved > 0:
        approval = f"{int(approved)}件"
    else:
        approval = "—"
    mail_at = _num(muse, "last_mail_at")
    if fail > 0:
        mailbox = "取得失敗"
    elif mail_at is not None and 0 <= now - mail_at <= MAIL_RECENT_SEC:
        mailbox = f"{int(now - mail_at)}秒前"   # カードが狭いので「受信」は省く
    else:
        mailbox = "空"
    route_name = {"home": "家", "worker": "私書箱"}.get(muse.get("route"))
    if route_name:
        mailbox = f"{route_name}・{mailbox}"
    watch = "休止" if paused else ("停止" if stopped else ("不調" if fail > 0 else "正常"))
    return [("承認", approval), ("郵便受け", mailbox), ("見張り", watch),
            _desk_card(desk, now), ("Claude", _claude_card(muse, entries))]
