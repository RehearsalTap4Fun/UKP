"""Personal observations and revision history. No access to research or game state."""

from math import exp

from .schema import FeedbackDecision


def enhanced(task):
    # Old persisted tasks have no strategy. Never opt them in on resume.
    return task.get("player_policy") == "feedback-v1"


def previous_event(task):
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


def apply_observation(task, action, event):
    """Called only while preparing a receipt. A rejected input never reaches here."""
    seq = event["seq"]
    if not enhanced(task):
        if action.memory:
            task["memory"].append(
                dict(event=seq, text=action.memory, emotion=action.emotion)
            )
        return

    # References address the exact, bounded memory projection sent for this turn.
    visible = {m["event"] for m in recall(task)}
    prior = previous_event(task)
    if isinstance(action, FeedbackDecision):
        event["scene"] = action.scene
        event["recalled"] = sorted(visible)
        if prior:
            certain = bool(
                action.prior_evidence.strip()
                and action.issue not in ("识别存疑", "执行异常")
            )
            event["feedback"] = dict(
                event=prior["seq"],
                event_id=prior["id"],
                result=action.prior_result if certain else "unknown",
                evidence=action.prior_evidence,
                progress=action.progress if certain else "unknown",
            )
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
        if (ref and ref not in visible) or action.issue in ("识别存疑", "执行异常"):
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
