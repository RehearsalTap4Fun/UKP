"""Metrics are derived from verified event IDs, never from model-provided counts."""

from collections import Counter
from statistics import mean

from .schema import DIMENSIONS
from .vision import GRADED
from .vision import available as view_available
from .vision import limited


def discovery(rows):
    """Natural first-exposure window. Return successes, eligible, excluded."""
    unique = {row["id"]: row for row in rows}
    success = eligible = 0
    for row in unique.values():
        start = row.get("start")
        if row.get("mode") != "natural" or start is None or row.get("hinted"):
            continue
        found = row.get("found")
        if found is not None and 0 <= found - start <= 90:
            success += 1
        elif row["seconds"] - start < 90 and row["reason"] not in {"abandon", "stop"}:
            continue
        eligible += 1
    return success, eligible, len(unique) - eligible


def segment(t):
    return [e for e in t["events"] if e["seq"] > t.get("prior_steps", 0)]


def segment_intent(t):
    return next(
        (
            e["seq"]
            for e in segment(t)
            if e.get("exit_intent") or e.get("kind") == "abandon"
        ),
        None,
    )


FRAMES = 12
TEXTS = 80
TIMINGS = ("capture", "inference", "preflight", "execution", "settle", "readback")


def segment_stats(t):
    """Measured costs are scoped to this run. Settlement is part of execution."""
    events = segment(t)
    first = next(
        (e for e in events if e.get("kind") == "click" and e.get("input_sent", True)),
        None,
    )
    point = (
        {k: first.get(k) for k in ("seq", "x", "y", "outside_clear")} if first else None
    )
    intent = next(
        (
            r
            for r in t.get("rejections", [])
            if r.get("kind") == "click"
            and (not first or r["decision"] < first.get("decision", first["seq"]))
        ),
        None,
    )
    timing = {}
    for key in TIMINGS:
        values = [(e.get("timing_ms") or {}).get(key) for e in events]
        timing[key] = sum(values) if values and None not in values else None
    timing["simulated"] = None
    results = Counter()
    opportunities = 0
    if t.get("player_policy") == "feedback-v1":
        for event in events[:-1]:
            if limited(t) and not event.get("input_sent"):
                continue
            opportunities += 1
            following = feedback_event(t, event["seq"] - 1)
            if following:
                results[following["feedback"]["result"]] += 1
    return dict(
        feedback=dict(
            opportunities=opportunities,
            assessed=sum(results.values()),
            met=results["met"],
            unmet=results["unmet"],
            unknown=results["unknown"],
        ),
        steps=len(events),
        decisions=len(events) + t.get("skipped_count", 0) + int("cutoff_ms" in t),
        looks=sum(e.get("kind") == "look" for e in events),
        first_click=point,
        first_intent_point=({"x": intent["x"], "y": intent["y"]} if intent else point),
        seconds=round(t["seconds"] - t.get("prior_seconds", 0), 2),
        first_intent=segment_intent(t),
        inputs=sum(
            e.get(
                "input_sent", e.get("kind") in ("click", "nickname", "drag", "scroll")
            )
            for e in events
        ),
        forced=sum(bool(e.get("forced_continue")) for e in events),
        timing_ms=timing,
        interval_ms=t.get("interval_ms"),
        skipped_ms=t.get("skipped_ms", 0),
        skipped_count=t.get("skipped_count", 0),
        stale_ms=t.get("stale_ms", 0),
        stale_count=t.get("stale_count", 0),
        cutoff_ms=t.get("cutoff_ms", 0),
    )


def feedback_event(t, index):
    """Match one receipt to its input. A provisional observation may be clarified."""
    if t.get("player_policy") != "feedback-v1" or not 0 <= index < len(t["events"]):
        return None
    event = t["events"][index]
    player = t["player"]["id"]
    if (
        not event.get("id")
        or event.get("seq") != index + 1
        or event.get("player", player) != player
        or event.get("outcome") != "observed"
        or event.get("forced_continue")
        or event.get("issue") == "执行异常"
        or event["seq"] == t.get("prior_steps")
        or (limited(t) and not event.get("input_sent"))
    ):
        return None
    candidate = None
    for i in range(index + 1, len(t["events"])):
        following = t["events"][i]
        if (
            following.get("segment_start")
            or following.get("seq") != i + 1
            or following.get("attempt") != event.get("attempt")
            or following.get("player", player) != player
            or following.get("outcome") != "observed"
        ):
            break
        fb = following.get("feedback") or {}
        if (
            fb.get("event_id") == event["id"]
            and fb.get("event") == event["seq"]
            and fb.get("result") in ("met", "unmet", "unknown")
        ):
            candidate = following
            if fb["result"] != "unknown":
                break
        if (
            not limited(t)
            or following.get("input_sent")
            or following.get("response_to")
            or following.get("forced_continue")
        ):
            break
    return candidate


def carries_feedback(t, event):
    ref = (event.get("feedback") or {}).get("event")
    return type(ref) is int and feedback_event(t, ref - 1) is event


def assessment(t, index):
    """Only the player's own validated receipt can resolve the outcome."""
    if t.get("player_policy") != "feedback-v1":
        return "legacy"
    event = t["events"][index]
    if limited(t) and not event.get("input_sent"):
        return "not_applicable"
    if event["seq"] == t.get("prior_steps"):
        return "unassessed_terminal"
    if index + 1 < len(t["events"]):
        following = t["events"][index + 1]
        if following.get("segment_start"):
            return "unassessed_terminal"
        if feedback_event(t, index):
            return "assessed"
        return "discontinuous"
    if t.get("finish") or t["state"] in ("done", "cancelled", "failed"):
        return "unassessed_terminal"
    if (
        t.get("skipped")
        or t.get("stale")
        or t["state"] in ("blocked", "paused", "waiting")
    ):
        return "discontinuous"
    return "pending"


def complaints(t):
    return [
        dict(event=e["seq"], text=e["bother"].strip())
        for e in segment(t)
        if (e.get("bother") or "").strip()
    ]


def spread(chosen, rest, count):
    """Add steps one by one, each the farthest from those already taken."""
    chosen, rest, order = list(chosen), sorted(rest, reverse=True), []
    while rest and len(order) < count:
        far = max(rest, key=lambda i: min((abs(i - c) for c in chosen), default=0))
        rest.remove(far)
        chosen.append(far)
        order.append(far)
    return order


def review_plan(t, folder):
    """Choose whole pairs first. Text and frames share an explicit evidence index."""
    events = segment(t)
    available = {
        e["seq"]: e
        for e in events
        if e.get("outcome") == "observed"
        and (not limited(t) or view_available(folder, e))
        and all((folder / e[side]).is_file() for side in ("before", "after"))
    }
    focus = []
    if t["mode"] == "target" and events:
        focus.append(events[-1]["seq"])
    focus.append(segment_intent(t))
    issues = [e["seq"] for e in events if e.get("issue") not in (None, "无")]
    for e in events:
        feedback = e.get("feedback") or {}
        if feedback.get("result") == "unmet" and feedback.get("event") in available:
            focus.append(feedback["event"])
            break
    else:
        focus.extend(issues[:1])
    if available:
        # Two adjacent complaints may be the same obstacle. Keep the end of
        # the run in view before spending a second full pair on that obstacle.
        bothered = [c["event"] for c in complaints(t)]
        focus.extend((max(available), *bothered[:1], *issues, min(available)))
    # An ordinary report can use five files, a continuation eight. A long run gets
    # more, or most of it would go unseen.
    limit = max(8 if t.get("prior_steps") else 5, min(FRAMES, len(events) // 4))
    ordered = list(dict.fromkeys(i for i in focus if i in available))
    # Issues can be many. Half the pairs stay free to cover the rest of the run.
    ordered = ordered[: max(3, limit // 4 + 1)]
    ordered += spread(ordered, set(available) - set(ordered), limit)
    paired = ordered[: limit // 2]
    frames = [
        available[i][side] for i in sorted(paired) for side in ("before", "after")
    ]
    text = set(paired)
    if len(frames) < limit and len(ordered) > len(paired):
        extra = ordered[len(paired)]
        frames.append(available[extra]["after"])
        text.add(extra)
    # Include the following self-report even for a turning point in a long run.
    text.update(i + 1 for i in paired if i + 1 <= events[-1]["seq"])
    if limited(t):
        for i in paired:
            judged = feedback_event(t, i - 1)
            if judged:
                text.add(judged["seq"])
    text.update(e["seq"] for e in events[:3])
    for e in reversed(events):
        if len(text) >= TEXTS:
            break
        text.add(e["seq"])
    return {"text": [e["seq"] for e in events if e["seq"] in text], "frames": frames}


def evidence(t, root):
    folder = root / "frames" / t["id"]
    review = t.get("review")
    text = set((review or {}).get("text", []))
    frames = set((review or {}).get("frames", []))
    rows = []
    for e in segment(t):
        exists = all((folder / e[k]).is_file() for k in ("before", "after"))
        sent = e["seq"] in text
        before = e["before"] in frames
        after = e["after"] in frames
        if (
            not exists
            or e.get("outcome") != "observed"
            or (limited(t) and not view_available(folder, e))
        ):
            status = "missing"
        elif review is None and "player_policy" not in t:
            status = "legacy"
        elif sent and before and after:
            status = "paired"
        else:
            status = "partial" if sent or before or after else "omitted"
        rows.append(
            dict(
                event=e["seq"],
                text_sent=sent,
                before_sent=before,
                after_sent=after,
                files_present=exists,
                review_status=status,
            )
        )
    return rows


def validate_report(t, report, root):
    rows = evidence(t, root)
    usable = {r["event"] for r in rows if r["review_status"] in ("paired", "legacy")}
    scores = {}
    for score in report.get("scores", []):
        name = score["name"]
        if (
            type(score["event"]) is int
            and score["event"] in usable
            and name in DIMENSIONS
            and type(score["score"]) is int
            and 1 <= score["score"] <= 5
            and name != "商业化体验"
        ):
            scores[name] = score
    valid = [
        f
        for f in report.get("findings", [])
        if type(f["event"]) is int and f["event"] in usable
    ]
    ok = bool(
        t["mode"] == "target"
        and report.get("goal_met") is True
        and type(report.get("goal_event")) is int
        and report.get("goal_event") in usable
    )
    missing = [r["event"] for r in rows if r["review_status"] == "missing"]
    return {
        **{k: v for k, v in report.items() if k != "feedback_checks"},
        "evidence": rows,
        "reviewed": [r["event"] for r in rows if r["review_status"] == "paired"],
        "scores": list(scores.values()),
        "findings": valid,
        "goal_met": ok,
        "goal_event": report["goal_event"] if ok else 0,
        "missing": missing,
        "coverage": report.get("coverage", "未覆盖") if usable else "未覆盖",
        "summary": report.get("summary", "")
        if usable and not missing
        else "记录不完整，需结合原始事件复核。",
        "unrated": [d for d in DIMENSIONS if d not in scores],
    }


def repetitions(tasks):
    """Consecutive clicks within a 3% neighborhood, without assuming intent or failure."""
    rows = []
    for t in tasks:
        group = []
        for e in [*segment(t), {"kind": "end"}]:
            if group and (
                e["kind"] != "click"
                or max(abs(e[k] - group[0][k]) for k in ("x", "y")) > 0.03
            ):
                if len(group) >= 3:
                    rows.append(
                        dict(
                            task=t["id"],
                            player=t["player"]["name"],
                            start=group[0]["seq"],
                            end=group[-1]["seq"],
                        )
                    )
                group = []
            if e["kind"] == "click":
                group.append(e)
    return rows


def comparison(tasks):
    unique = {t["player"]["id"]: t for t in tasks}
    ready = [t for t in unique.values() if t.get("report") and t["state"] == "done"]
    first_clicks = dict(inside=0, outside=0, none=0, full=0, unknown=0)
    for t in ready:
        click = (t.get("segment") or segment_stats(t)).get("first_click")
        if click is None:
            key = "none"
        elif not limited(t):
            key = "full"
        elif click.get("outside_clear") is None:
            key = "unknown"
        else:
            key = "outside" if click["outside_clear"] else "inside"
        first_clicks[key] += 1
    scores = []
    for name in DIMENSIONS:
        entries = [
            dict(player=t["player"]["name"], task=t["id"], **s)
            for t in ready
            for s in t["report"]["scores"]
            if s["name"] == name
        ]
        if entries:
            scores.append(
                dict(
                    name=name,
                    n=len(entries),
                    mean=round(mean(x["score"] for x in entries), 2),
                    entries=entries,
                    missing=len(unique) - len(entries),
                )
            )
    findings = []
    for t in ready:
        for f in t["report"]["findings"]:
            findings.append({**f, "player": t["player"]["name"], "task": t["id"]})
    outcomes = [
        dict(
            id=t["id"],
            name=t["player"]["name"],
            intent=segment_intent(t),
            lifetime_intent=t["first_intent"],
            lifetime_steps=len(t["events"]),
            lifetime_seconds=t["seconds"],
            player_policy=t.get("player_policy", "classic"),
            resumed=bool(t.get("prior_steps")),
            mode=t["mode"],
            forced=sum(bool(e.get("forced_continue")) for e in segment(t)),
            stopped=any(e.get("kind") == "stop" for e in segment(t)),
            abandoned=any(e.get("kind") == "abandon" for e in segment(t)),
            finish=t["finish"],
            reason=t["message"],
            steps=len(segment(t)),
            seconds=round(t["seconds"] - t.get("prior_seconds", 0), 2),
            status=t["state"],
            depth=(t.get("report") or {}).get("coverage", "未评估"),
        )
        for t in unique.values()
    ]
    return dict(
        first_clicks=first_clicks,
        repetitions=repetitions(ready),
        count=len(ready),
        observed=sum(bool(segment(t)) for t in ready),
        total=len(unique),
        scores=scores,
        findings=findings,
        players=outcomes,
        missing=[p for p in outcomes if p["status"] != "done"],
        intentions=sum(segment_intent(t) is not None for t in ready),
    )


def patience_line(row):
    def when(leave):
        return f"第 {leave} 步" if leave else "未离开"

    others = "，".join(f"{x['name']}{when(x['leave'])}" for x in row["others"])
    return (
        f"耐心推算　本人剩 {row['left']}/{row['max']}，{when(row['leave'])}　同一段经历换成{others}"
        "　扣分规则为假设值，未经真人校准，不能当作流失预测。"
    )


def markdown(plan, tasks):
    """Portable report with stable local evidence references and explicit sample counts."""
    import re

    def safe(text):
        return re.sub(r"([*#<>\[\]_|])", r"\\\1", str(text).replace("\n", " "))

    def cost(ms):
        return "未记录" if ms is None else f"{ms / 1000:.2f} 秒"

    def intent(seq):
        return f"#{seq}" if seq else "未记录"

    status = {
        "legacy": "旧记录未跟踪送审范围",
        "paired": "文字及前后帧",
        "partial": "部分送审",
        "missing": "文件或回执缺失",
        "omitted": "未送审",
    }
    status_text = {"new": "新出现", "existing": "原本就有", "unknown": "无法核对"}
    reaction = {
        "changed": "落点附近有变化",
        "unchanged": "未见局部变化",
        "unknown": "无法核对",
    }
    goal = {"met": "达成", "unmet": "未达成", "unknown": "未确认"}
    cause = {"yes": "是", "no": "否", "unknown": "未确认"}
    results = {"met": "符合预期", "unmet": "预期落空", "unknown": "结果不明"}
    progress = {
        "closer": "更接近目标",
        "setback": "倒退",
        "same": "无进展",
        "unknown": "进展不明",
    }
    memory = {
        "goal": "未完目标",
        "supported": "得到支持",
        "questioned": "受到质疑",
        "hypothesis": "猜测",
    }
    group = comparison(tasks)
    lines = [
        f"# {safe(plan['build']['name'])} · {safe(plan['title'])}",
        "",
        f"AI 模拟体验　{safe(plan['build']['version'])}　{plan['depth']}　有效报告 {group['count']}/{group['total']}",
        "",
        safe(plan["question"] or "自由观察"),
        "",
        "结果仅描述本次样本。评分范围 1 至 5，缺失项不计零分。个人报告中的事件编号可在工作台中复核。",
        "",
        "## 同版本群体对比",
        "",
        f"本段有退出意愿 {group['intentions']}/{group['observed'] or '—'} 人。分母仅包括本段有回执的已完成报告，未观测 {group['total'] - group['observed']} 人。",
        "",
    ]
    if limited(plan):
        clicks = group["first_clicks"]
        lines.extend(
            [
                f"已完成报告的本段首次实际点击　清晰区内 {clicks['inside']}，区外 {clicks['outside']}，无点击 {clicks['none']}，位置未知 {clicks['unknown']}。每人最多计一次。",
                "",
            ]
        )
    for s in group["scores"]:
        entries = "，".join(
            f"{safe(x['player'])} {x['score']} 分（#{x['event']}）"
            for x in s["entries"]
        )
        lines.append(
            f"- {s['name']}　均分 {s['mean']}　有效 {s['n']}/{group['total']}　{entries}"
        )
    if group["repetitions"]:
        lines.extend(
            [
                "",
                "### 重复操作线索",
                "",
                "连续三次以上点击画面同一小块区域。请结合场景判断，重复操作不一定表示受阻。",
                "",
            ]
        )
        for row in group["repetitions"]:
            lines.append(
                f"- {safe(row['player'])}　第 {row['start']} 至 {row['end']} 步"
            )
    for task in tasks:
        p = task["player"]
        r = task["report"]
        stats = task.get("segment") or segment_stats(task)
        timing = stats["timing_ms"]
        policy = (
            "反馈与记忆增强"
            if task.get("player_policy") == "feedback-v1"
            else "经典策略"
        )
        lines.extend(
            [
                "",
                f"## {safe(p['name'])} · {safe(p['archetype'])}",
                "",
                f"{policy}　模拟月预算 {p['spend']} 元　{safe(task['finish'] or task['message'])}",
                "",
                f"本段 {stats['steps']} 步，输入 {stats['inputs']} 次，用时 {stats['seconds']:.2f} 秒，首次退出意愿 {intent(stats['first_intent'])}，按约束继续 {stats['forced']} 次。",
                "",
                f"累计 {len(task['events'])} 步，用时 {task['seconds']:.2f} 秒，首次退出意愿 {intent(task['first_intent'])}。",
                "",
                f"任务 {task['id']}　模型 {safe(task['model'])}",
                "",
                f"取帧 {cost(timing['capture'])}，模型耗时 {cost(timing['inference'])}，输入检查 {cost(timing['preflight'])}，执行 {cost(timing['execution'])}（含等待 {cost(timing['settle'])}），回读 {cost(timing['readback'])}。模拟反应时间未校准。",
                "",
                f"保护跳过 {stats['skipped_count']} 次（{cost(stats['skipped_ms'])}），超时截断 {cost(stats['cutoff_ms'])}，另有过期动作 {stats['stale_count']} 次（{cost(stats['stale_ms'])}，未计入预算）。",
                "",
            ]
        )
        if limited(task):
            first = stats["first_click"]
            landing = "无实际点击"
            if first:
                quality = {True: "落点未看清", False: "清晰区内", None: "位置未知"}[
                    first["outside_clear"]
                ]
                landing = f"首次实际点击 #{first['seq']}（{quality}）"
            look = "可再看" if task.get("allow_look") else "关闭再看"
            lines.extend(
                [
                    f"有限视野{'·有余光' if task['vision_policy'] == GRADED else ''}（{look}）　本段决策 {stats['decisions']} 次，再看 {stats['looks']} 次，拦截 {stats['skipped_count']} 次。{landing}。",
                    "",
                ]
            )
            point = stats["first_intent_point"]
            if point:
                actual = f"（{first['x']:.1%}，{first['y']:.1%}）" if first else "无"
                lines.extend(
                    [
                        f"首次点按意图（{point['x']:.1%}，{point['y']:.1%}）　实际落点{actual}。坐标从左上角起算。",
                        "",
                    ]
                )
            for rejected in task.get("rejections", []):
                lines.extend(
                    [
                        f"- 第 {rejected['decision']} 次决策被拦截（{rejected['x']:.1%}，{rejected['y']:.1%}）　{safe(rejected['reason'])}",
                        "",
                    ]
                )
        if task.get("patience"):
            lines.extend([patience_line(task["patience"]), ""])
        if task.get("prior_steps"):
            lines.extend(
                [
                    f"原档续玩间隔 {cost(stats['interval_ms'])}，仅统计本段，事件号沿用原档。",
                    "",
                ]
            )
        if task.get("player_policy") == "feedback-v1":
            counts = stats["feedback"]
            unit = "次可核对输入" if limited(task) else "个相邻步骤"
            lines.extend(
                [
                    f"本人反馈 {counts['assessed']}/{counts['opportunities']} {unit}。符合预期 {counts['met']} 次，预期落空 {counts['unmet']} 次，结果不明 {counts['unknown']} 次，无法归因 {counts['opportunities'] - counts['assessed']} 次。",
                    "",
                ]
            )
        if not r:
            lines.append("尚无完整个人报告，未纳入评分。")
            continue
        if "feedback_checks" in r:
            lines.extend(
                [
                    "### 模型复盘",
                    "",
                    "操作反馈的研究核对另见行动日记。「新出现」也可能是弹窗关闭后露出的旧内容。达成预期和因果由研究者标记。",
                    "",
                ]
            )
        lines.extend([safe(r["summary"]), "", safe(r["coverage"]), ""])
        reviewed = r.get("reviewed", [])
        coverage = {row["event"]: row for row in r.get("evidence", [])}
        checks = {row["event"]: row for row in r.get("feedback_checks", [])}
        if coverage and all(
            row["review_status"] == "legacy" for row in coverage.values()
        ):
            lines.extend(["旧版报告未记录送审清单，无法确认图文覆盖。", ""])
        else:
            lines.extend(
                [
                    f"成对送审 {len(reviewed)}/{stats['steps']} 步　"
                    + ("、".join(map(intent, reviewed)) or "无")
                    + "。图文齐备仍需人工核对。",
                    "",
                ]
            )
        if task["mode"] == "target":
            judgment = "目标达成" if r["goal_met"] else "目标尚未证实达成"
            if "feedback_checks" in r:
                judgment = "模型对本段的判断 · " + judgment
            lines.extend([judgment, ""])
        for s in r["scores"]:
            lines.append(
                f"- {s['name']}　{s['score']}/5　{safe(s['reason'])}（#{s['event']}）"
            )
        lines.extend(["", "未评估或不适用　" + "、".join(r["unrated"]), ""])
        for f in r["findings"]:
            lines.extend([f"### {safe(f['title'])}（#{f['event']}）", ""])
            for name, key in (
                ("证据", "evidence"),
                ("推断", "inference"),
                ("备选解释", "alternative"),
                ("影响群体", "impact"),
                ("改进建议", "suggestion"),
                ("复测", "retest"),
            ):
                lines.append(f"- **{name}**　{safe(f[key])}")
            lines.append("")
        lines.extend(["### 行动与模拟日记", ""])
        for e in segment(task):
            i = e["seq"]
            proof = coverage.get(i)
            method = (
                "按约束继续"
                if e.get("forced_continue")
                else ("实际输入" if e.get("input_sent") else "未发送输入")
            )
            if "input_sent" not in e:
                method = "历史记录"
            if limited(task):
                status_note = {
                    "ready": "可回放",
                    "pending": "待补传",
                    "missing": "缺图",
                }.get(e.get("view_status"), "状态未知")
                method += " · 玩家视图" + status_note
                if e["kind"] == "look":
                    method += f" · 再看 {e['played']:.2f} 秒"
                if e.get("outside_clear"):
                    method += " · 落点未看清"
            lines.extend(
                [
                    f"**#{i}　{safe(e['label'])}**　{safe(e['emotion'])} · {method}",
                    "",
                    safe(e["observation"]),
                    "",
                    "操作前预期　" + safe(e.get("expected") or "未记录"),
                    "",
                    "> " + safe(e["diary"]),
                    "",
                ]
            )
            if proof:
                sent = [
                    word
                    for key, word in (
                        ("text_sent", "文字"),
                        ("before_sent", "前帧"),
                        ("after_sent", "后帧"),
                    )
                    if proof[key]
                ]
                lines.append(
                    "- 证据　"
                    + status[proof["review_status"]]
                    + (
                        "（" + "、".join(sent) + "）"
                        if sent and proof["review_status"] != "paired"
                        else ""
                    )
                )
            if e.get("memory_used"):
                lines.append(f"- 沿用记忆　#{e['memory_used']}")
            if e.get("memory"):
                note = memory.get(e.get("memory_status"), "个人记忆")
                if e.get("memory_revises"):
                    note += f" · 修订 #{e['memory_revises']}"
                lines.append(f"- {note}　{safe(e['memory'])}")
            if check := checks.get(i):
                detail = check.get("reason") or ("延迟出现" if check["delayed"] else "")
                lines.append(
                    f"- 研究核对 · #{check['observed']}　{status_text[check['status']]} "
                    f"{detail}　界面反应 · {reaction[check['reaction']]}　"
                    f"达成预期 · {goal[check['achievement']]}　由本次操作造成 · {cause[check['causation']]}"
                )
            state = e.get("assessment") or assessment(task, i - 1)
            if state == "assessed":
                following = feedback_event(task, i - 1)
                fb = following["feedback"]
                lines.append(
                    f"- {'后续' if limited(task) else '下一步'}本人判断（#{following['seq']}）　{results[fb['result']]} · {progress[fb['progress']]}　{safe(fb['evidence'])}　→ {safe(following['label'])}"
                )
            elif state not in ("legacy", "not_applicable"):
                lines.append(
                    "- 本人判断　"
                    + {
                        "pending": "待下一步",
                        "unassessed_terminal": "终局未评估",
                        "discontinuous": "不连续，无法归因",
                    }[state]
                )
            lines.append("")
    return "\n".join(lines)
