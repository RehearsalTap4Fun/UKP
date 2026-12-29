"""Metrics are derived from verified event IDs, never from model-provided counts."""

from collections import Counter
from statistics import mean

from .schema import DIMENSIONS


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


TIMINGS = ("capture", "inference", "preflight", "execution", "settle", "readback")


def segment_stats(t):
    """Measured costs are scoped to this run. Settlement is part of execution."""
    events = segment(t)
    timing = {}
    for key in TIMINGS:
        values = [(e.get("timing_ms") or {}).get(key) for e in events]
        timing[key] = sum(values) if values and None not in values else None
    timing["simulated"] = None
    results = Counter()
    for index, following in enumerate(t["events"][1:]):
        if (
            following["seq"] > t.get("prior_steps", 0) + 1
            and assessment(t, index) == "assessed"
        ):
            results[following["feedback"]["result"]] += 1
    opportunities = (
        max(0, len(events) - 1) if t.get("player_policy") == "feedback-v1" else 0
    )
    return dict(
        feedback=dict(
            opportunities=opportunities,
            assessed=sum(results.values()),
            met=results["met"],
            unmet=results["unmet"],
            unknown=results["unknown"],
        ),
        steps=len(events),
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


def assessment(t, index):
    """The next receipt, never the click or its changed pixels, carries feedback."""
    if t.get("player_policy") != "feedback-v1":
        return "legacy"
    event = t["events"][index]
    if event["seq"] == t.get("prior_steps"):
        return "unassessed_terminal"
    if index + 1 < len(t["events"]):
        following = t["events"][index + 1]
        if following.get("segment_start"):
            return "unassessed_terminal"
        feedback = following.get("feedback") or {}
        player = t["player"]["id"]
        if (
            event.get("id")
            and feedback.get("event_id") == event["id"]
            and feedback.get("event") == event["seq"]
            and feedback.get("result") in ("met", "unmet", "unknown")
            and following["seq"] == event["seq"] + 1
            and following.get("attempt") == event.get("attempt")
            and following.get("player", player) == event.get("player", player) == player
            and following.get("outcome") == event.get("outcome") == "observed"
            and not event.get("forced_continue")
            and event.get("issue") != "执行异常"
        ):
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


def review_plan(t, folder):
    """Choose whole pairs first. Text and frames share an explicit evidence index."""
    events = segment(t)
    available = {
        e["seq"]: e
        for e in events
        if e.get("outcome") == "observed"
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
        focus.extend((max(available), *issues, min(available)))
    # An ordinary report can use five files, a continuation eight.
    limit = 8 if t.get("prior_steps") else 5
    ordered = list(
        dict.fromkeys(i for i in [*focus, *reversed(available)] if i in available)
    )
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
    text.update(e["seq"] for e in events[:3])
    for e in reversed(events):
        if len(text) >= 48:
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
        if not exists or e.get("outcome") != "observed":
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
        **report,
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
            lines.extend(
                [
                    f"本人反馈 {counts['assessed']}/{counts['opportunities']} 个相邻步骤。符合预期 {counts['met']} 次，预期落空 {counts['unmet']} 次，结果不明 {counts['unknown']} 次，无法归因 {counts['opportunities'] - counts['assessed']} 次。",
                    "",
                ]
            )
        if not r:
            lines.append("尚无完整个人报告，未纳入评分。")
            continue
        lines.extend([safe(r["summary"]), "", safe(r["coverage"]), ""])
        reviewed = r.get("reviewed", [])
        coverage = {row["event"]: row for row in r.get("evidence", [])}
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
            lines.extend(["目标达成" if r["goal_met"] else "目标尚未证实达成", ""])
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
            state = e.get("assessment") or assessment(task, i - 1)
            if state == "assessed":
                following = task["events"][i]
                fb = following["feedback"]
                lines.append(
                    f"- 下一步本人判断（#{i + 1}）　{results[fb['result']]} · {progress[fb['progress']]}　{safe(fb['evidence'])}　→ {safe(following['label'])}"
                )
            elif state != "legacy":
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
