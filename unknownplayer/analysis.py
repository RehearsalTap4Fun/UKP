"""Metrics are derived from verified event IDs, never from model-provided counts."""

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


def evidence(t, root):
    return {
        e["seq"]
        for e in t["events"]
        if e.get("outcome") == "observed"
        and all(
            (root / "frames" / t["id"] / e[k]).is_file() for k in ("before", "after")
        )
    }


def validate_report(t, report, root):
    usable = evidence(t, root)
    scores = {}
    for score in report.get("scores", []):
        name = score["name"]
        if (
            score["event"] in usable
            and name in DIMENSIONS
            and 1 <= score["score"] <= 5
            and name != "商业化体验"
        ):
            scores[name] = score
    valid = [f for f in report.get("findings", []) if f["event"] in usable]
    ok = bool(
        t["mode"] == "target"
        and report.get("goal_met")
        and report.get("goal_event") in usable
    )
    missing = [e["seq"] for e in t["events"] if e["seq"] not in usable]
    return {
        **report,
        "scores": list(scores.values()),
        "findings": valid,
        "goal_met": ok,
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
        for e in [*t["events"], {"kind": "end"}]:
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
            intent=t["first_intent"],
            finish=t["finish"],
            reason=t["message"],
            steps=len(t["events"]),
            status=t["state"],
            depth=(t.get("report") or {}).get("coverage", "未评估"),
        )
        for t in unique.values()
    ]
    return dict(
        repetitions=repetitions(ready),
        count=len(ready),
        total=len(unique),
        scores=scores,
        findings=findings,
        players=outcomes,
        missing=[p for p in outcomes if p["status"] != "done"],
        intentions=sum(t["first_intent"] is not None for t in ready),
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
        lines.extend(
            [
                "",
                f"## {safe(p['name'])} · {safe(p['archetype'])}",
                "",
                f"模拟月预算 {p['spend']} 元　累计 {task['seconds']:.0f} 秒　{len(task['events'])} 步　{safe(task['finish'] or task['message'])}",
                "",
                f"任务 {task['id']}　模型 {safe(task['model'])}",
                "",
            ]
        )
        if task.get("patience"):
            lines.extend([patience_line(task["patience"]), ""])
        if not r:
            lines.append("尚无完整个人报告，未纳入评分。")
            continue
        lines.extend([safe(r["summary"]), "", safe(r["coverage"]), ""])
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
        for e in task["events"]:
            lines.extend(
                [
                    f"**#{e['seq']}　{safe(e['label'])}**　{safe(e['emotion'])}",
                    "",
                    safe(e["observation"]),
                    "",
                    "> " + safe(e["diary"]),
                    "",
                ]
            )
    return "\n".join(lines)
