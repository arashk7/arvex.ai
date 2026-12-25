"""Optional context allocations. Required runtime input is budgeted separately."""

import json

from .settings import ArvexError


MIN_CAPACITY = 16_000
MAX_CAPACITY = 256_000
RESERVE = 4_000
VOLUMES = {
    "history": ("Conversation", "Recent complete user and assistant exchanges.", 27),
    "recall": ("Memory recall", "Archived conversation summaries and matching excerpts.", 9),
    "knowledge": ("Knowledge", "Retrieved passages from documents and retrieval components.", 22),
    "components": ("Context components", "Reference text produced by attached Context components.", 9),
    "skills": ("Skills", "Instructions for enabled skills.", 8),
}


def default_layout(capacity):
    return {"capacity": capacity, "volumes": [{"kind": kind, "size": capacity * share // 100}
                                             for kind, (_, _, share) in VOLUMES.items()]}


def validate_layout(layout):
    if not isinstance(layout, dict) or set(layout) != {"capacity", "volumes"}:
        raise ArvexError("Provide a capacity and a list of Context volumes.")
    capacity = layout["capacity"]
    if type(capacity) is not int or not MIN_CAPACITY <= capacity <= MAX_CAPACITY:
        raise ArvexError("Context capacity must be between 16,000 and 256,000 characters.")
    volumes = layout["volumes"]
    if not isinstance(volumes, list) or len(volumes) > len(VOLUMES):
        raise ArvexError("Choose one volume per Context source.")
    seen, allocated = set(), 0
    for volume in volumes:
        if not isinstance(volume, dict) or set(volume) != {"kind", "size"}:
            raise ArvexError("Each Context volume needs a source and size.")
        kind, size = volume["kind"], volume["size"]
        if not isinstance(kind, str) or kind not in VOLUMES or kind in seen:
            raise ArvexError("Choose a unique, supported source for each Context volume.")
        if type(size) is not int or size < 250:
            raise ArvexError("Each Context volume needs at least 250 characters.")
        seen.add(kind)
        allocated += size
    if allocated > capacity - RESERVE:
        raise ArvexError("Leave at least 4,000 characters for required runtime context.")
    return layout


class ContextLayout:
    def __init__(self, value):
        self.allocation = None if value is None else {volume["kind"]: volume["size"]
                                                       for volume in validate_layout(value)["volumes"]}

    def limit(self, kind):
        return None if self.allocation is None else self.allocation.get(kind, 0)

    def history(self, turns):
        remaining = self.limit("history")
        if remaining is None:
            return turns
        kept = []
        for turn in reversed(turns):
            _, user, assistant = turn
            cost = len(json.dumps([{"role": "user", "content": user}, {"role": "assistant", "content": assistant}],
                                  ensure_ascii=False))
            if cost > remaining:
                break
            remaining -= cost
            kept.append(turn)
        return list(reversed(kept))

    def message(self, kind, label, content):
        text = label + json.dumps(content, ensure_ascii=False)
        limit = self.limit(kind)
        if limit is None or len(text) <= limit:
            return {"role": "user", "content": text}
        return None

    def passages(self, kind, label, passages):
        # Whole passages retain both their source labels and their JSON boundaries.
        selected = []
        for passage in passages:
            if self.message(kind, label, [*selected, passage]) is not None:
                selected.append(passage)
        return self.message(kind, label, selected) if selected else None

    def recall(self, content):
        label = "Archived conversation (quoted JSON):\n"
        if self.allocation is None:
            return self.message("recall", label, content)
        limit = self.limit("recall")
        if not limit:
            return None
        items = {"recap": "", "passages": []}
        if self.message("recall", label, {**items, "recap": content["recap"]}):
            items["recap"] = content["recap"]
        for passage in content["passages"]:
            candidate = {**items, "passages": [*items["passages"], passage]}
            if self.message("recall", label, candidate):
                items = candidate
        return self.message("recall", label, items) if items["recap"] or items["passages"] else None
