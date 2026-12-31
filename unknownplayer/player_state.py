"""Personal observations and revision history. No access to research or game state."""

import re
from math import exp

from .schema import FeedbackDecision, VisualFeedbackDecision
from .vision import limited, personal_feedback
from .visual_feedback import compare_views


def enhanced(task):
    # Old persisted tasks have no strategy. Never opt them in on resume.
    return task.get("player_policy") == "feedback-v1"


def _limited_input(task):
    """Return the pending input, or distinguish a settlement from a fresh start."""
    if task.get("stale"):
        return None, False
    for row in reversed(task["events"][task.get("prior_steps", 0) :]):
        if (
            row.get("attempt") != task["attempt"]
            or row.get("player") != task["player"]["id"]
            or row.get("outcome") != "observed"
            or row.get("forced_continue")
            or row.get("issue") == "执行异常"
        ):
            break
        # One receipt may both settle the old input and send a new one.
        if row.get("input_sent"):
            return row, False
        if row.get("response_to"):
            return None, True
    return None, False


def previous_event(task):
    if limited(task):
        return _limited_input(task)[0]
    if (
        not enhanced(task)
        or task.get("skipped")
        or task.get("stale")
        or len(task["events"]) <= task.get("prior_steps", 0)
    ):
        return None
    last = task["events"][-1]
    if (
        last.get("attempt") != task["attempt"]
        or last.get("player") != task["player"]["id"]
        or last.get("outcome") != "observed"
        or last.get("forced_continue")
        or last.get("issue") == "执行异常"
    ):
        return None
    return last


def _terms(text):
    """Adjacent characters also work for short Chinese labels without spaces."""
    text = "".join(text.lower().split())
    return {text[i : i + 2] for i in range(len(text) - 1)}


def recall(task):
    """Return the current versions the player can use, independent of model latency."""
    history = task["memory"]
    if not enhanced(task):
        return history[:-12][-72::6] + history[-12:]
    # The cue window, weights, decay rate and recall limits in feedback-v1 are
    # design assumptions. They have yet to be calibrated against human play.
    events = task["events"]
    current = len(events)
    player = task["player"]["id"]
    active, seen = {}, set()
    for m in history:
        i = m["event"]
        if not 0 < i <= current or i in seen:
            continue
        source = events[i - 1]
        if source.get("player", player) != player or source.get("seq") != i:
            continue
        if m.get("source_id") and m["source_id"] != source.get("id"):
            continue
        seen.add(i)
        ref = m.get("supersedes")
        if ref and ref < i:
            active.pop(ref, None)
        active[i] = m
    memories = list(active.values())
    cues = set()
    for text in [task.get("goal", ""), task["player"].get("motivation", "")]:
        cues.update(_terms(text))
    for e in events[-2:]:
        if e.get("player", player) != player:
            continue
        for key in ("scene", "label", "expected"):
            cues.update(_terms(e.get(key, "")))
    stats = task.get("recall_stats", {})

    def rank(m):
        usage = stats.get(str(m["event"]), {})
        age = current - usage.get("last_used", m["event"])
        # One unit of age is one committed decision, never a second waiting on the CLI.
        match = _terms(m.get("scene", "")) | _terms(m["text"])
        relevance = min(len(match & cues), 4)
        priority = {"questioned": 2, "goal": 2, "supported": 0.5}.get(
            m.get("status"), 0
        )
        strength = min(usage.get("count", 0), 4) / 4
        return (relevance * 2 + priority + strength + exp(-age / 24), m["event"])

    tail = memories[-4:]
    ranked = sorted(memories[:-4], key=rank, reverse=True)
    # Reserve a place for an open goal and a counterexample even in a busy scene.
    priority = []
    for status in ("goal", "questioned"):
        candidate = next((m for m in ranked if m.get("status") == status), None)
        if candidate:
            priority.append(candidate)
    selected, remaining = [], 1800
    for m in [*reversed(tail), *priority, *(m for m in ranked if m not in priority)]:
        if len(selected) == 16:
            break
        text = m["text"][:180]
        if len(text) > remaining:
            continue
        remaining -= len(text)
        selected.append(
            {
                "event": m["event"],
                "text": text,
                "scene": m.get("scene", ""),
                "status": m.get("status", "hypothesis"),
                "version": m.get("version", 1),
                "use_count": stats.get(str(m["event"]), {}).get("count", 0),
            }
        )
    return sorted(selected, key=lambda m: m["event"])


def _look_source(task, prior, event, cell):
    """Only consecutive, unresolved looks at this input can lend evidence."""
    if cell is None or task.get("skipped"):
        return None
    scene = event["vision"].get("scene_start")
    # Rejections advance the decision number without committing an event.
    decisions = event.get("decision", event["seq"]) - prior.get(
        "decision", prior["seq"]
    )
    if scene is None or decisions != event["seq"] - prior["seq"]:
        return None
    source = None
    for look in task["events"][prior["seq"] :]:
        feedback = look.get("feedback") or {}
        if (
            look["kind"] != "look"
            or feedback.get("event") != prior["seq"]
            or feedback.get("event_id") != prior["id"]
            or feedback.get("result") != "unknown"
            or look.get("issue") == "识别存疑"
            or (look.get("vision") or {}).get("scene_start") != scene
        ):
            return None
        if source is None and cell in look.get("look_transition", ()):
            source = look["seq"]
    return source


def _positive(action):
    return action.last_result == "有效果" or action.prior_result == "met"


def _check_progress(task, action, prior, event, prior_png, current_png):
    """Do not consume a pending response merely because a new detail became legible."""
    positive = _positive(action)
    claim = positive or action.progress == "closer" or action.gain != "无"
    reliable = action.issue not in ("识别存疑", "执行异常")
    provisional = (
        action.kind == "look"
        and action.prior_result == "unknown"
        and action.last_result in ("无", "不确定")
        and reliable
        and not task.get("skipped")
    )
    if not claim and not provisional:
        return action
    # Older recorded decisions have no evidence point. Check the original input
    # location, never the coordinates of the new click or look.
    point = (
        (action.evidence_x, action.evidence_y)
        if isinstance(action, VisualFeedbackDecision)
        else (prior["x"], prior["y"])
    )
    supported = False
    source = None
    check = claim and reliable and bool(action.prior_evidence.strip())
    if provisional or check:
        revisit = (
            positive
            and isinstance(action, VisualFeedbackDecision)
            and event["seq"] > prior["seq"] + 1
        )
        change = compare_views(
            prior.get("vision"),
            event.get("vision"),
            prior_png,
            current_png,
            point if check else None,
            revisit=revisit,
        )
        if provisional and change.transition:
            # Private receipt only. Never pool sub-threshold changes across looks.
            event["look_transition"] = change.transition
        if check:
            source = _look_source(task, prior, event, change.continued_cell)
            supported = change.visible or source is not None
    if not claim:
        return action
    # Preserve the original judgement on the receipt only. Consumers and
    # subsequent player turns use the checked verdict and the player's words.
    event["feedback_check"] = {
        "point": list(point),
        "supported": supported,
        "reported": action.model_dump(
            include={"last_result", "prior_result", "progress", "gain"}
        ),
    }
    if source is not None:
        event["feedback_check"]["inherited_from"] = source
    if supported:
        return action
    updates = {"gain": "无"}
    if positive:
        updates.update(last_result="不确定", prior_result="unknown", progress="unknown")
    elif action.progress == "closer":
        updates["progress"] = "unknown"
    return action.model_copy(update=updates)


def apply_observation(task, action, event, *, prior_png=None, current_png=None):
    """Called only while preparing a receipt. A rejected input never reaches here."""
    seq = event["seq"]
    unsupported = False
    personal = personal_feedback(task)
    if limited(task):
        prior, settled = _limited_input(task)
        # A narration is not proof of reading. At minimum, a precise number
        # must also appear in the player's own observation, never a full frame.
        numbers = r"\d+(?:[.,]\d+)*"
        claims = set(re.findall(numbers, action.memory))
        source = action.observation
        if isinstance(action, FeedbackDecision) and prior:
            if personal:
                # This point belongs to the player's explanation of the prior
                # input. It is never a fallback for the current action's target.
                if isinstance(action, VisualFeedbackDecision):
                    event["evidence_point"] = [action.evidence_x, action.evidence_y]
            else:
                action = _check_progress(
                    task, action, prior, event, prior_png, current_png
                )
                event["gain"] = action.gain
            source += " " + action.prior_evidence
        unsupported = not claims.issubset(re.findall(numbers, source))
        if not prior:
            event["last_result"] = "无"
            if settled and isinstance(action, FeedbackDecision) and _positive(action):
                # A repeated verdict has no pending input to reward a second time.
                event["gain"] = "无"
        elif personal:
            if action.last_result in ("有效果", "没反应"):
                event["response_to"] = prior["id"]
        elif action.issue in ("识别存疑", "执行异常"):
            event["last_result"] = "不确定"
        elif action.last_result in ("有效果", "没反应") and (
            not isinstance(action, FeedbackDecision) or action.prior_evidence.strip()
        ):
            event["response_to"] = prior["id"]
        else:
            event["last_result"] = "不确定"
    else:
        prior = previous_event(task)
    if not enhanced(task):
        if action.memory:
            memory = dict(event=seq, text=action.memory, emotion=action.emotion)
            if unsupported:
                memory["status"] = event["memory_status"] = "hypothesis"
            task["memory"].append(memory)
        return

    # References address the exact, bounded memory projection sent for this turn.
    visible = {m["event"] for m in recall(task)}
    if isinstance(action, FeedbackDecision):
        event["scene"] = action.scene
        event["recalled"] = sorted(visible)
        if prior:
            use_judgment = personal or bool(
                action.prior_evidence.strip()
                and action.issue not in ("识别存疑", "执行异常")
            )
            event["feedback"] = dict(
                event=prior["seq"],
                event_id=prior["id"],
                result=action.prior_result if use_judgment else "unknown",
                evidence=action.prior_evidence,
                progress=action.progress if use_judgment else "unknown",
            )
            if limited(task) and use_judgment and action.prior_result != "unknown":
                event["response_to"] = prior["id"]
        if action.memory_used in visible:
            use = task.setdefault("recall_stats", {}).setdefault(
                str(action.memory_used), {}
            )
            use.update(count=use.get("count", 0) + 1, last_used=seq)
            event["memory_used"] = action.memory_used

    if not action.memory:
        return
    status, ref = "hypothesis", 0
    if isinstance(action, FeedbackDecision):
        status, ref = action.memory_status, action.memory_revises
        if (
            unsupported
            or (ref and ref not in visible)
            or action.issue in ("识别存疑", "执行异常")
        ):
            status, ref = "hypothesis", 0
    previous = next((m for m in task["memory"] if m["event"] == ref), None)
    # A revision appends a new version. Never rewrite what the player used to believe.
    memory = dict(
        event=seq,
        source_id=event["id"],
        scene=event.get("scene", ""),
        text=action.memory,
        emotion=action.emotion,
        status=status,
        belief_id=previous.get("belief_id", ref) if previous else seq,
        version=previous.get("version", 1) + 1 if previous else 1,
        supersedes=ref or None,
    )
    task["memory"].append(memory)
    event["memory_status"] = status
    event["memory_version"] = memory["version"]
    if ref:
        event["memory_revises"] = ref
