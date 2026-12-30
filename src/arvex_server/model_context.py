"""Provider-neutral context framing and token usage normalization."""

import json

from .settings import ArvexError


DEFAULT_CONTEXT_LIMIT = 64_000
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens", "total_tokens")


def usage_counts(data, *, claude=False):
    """Normalize provider counters without guessing missing billing information."""
    if not isinstance(data, dict):
        return {}
    result = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = data.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    details = data.get("input_tokens_details")
    cached = data.get("cache_read_input_tokens") if claude else details.get("cached_tokens") if isinstance(details, dict) else None
    if type(cached) is int and cached >= 0:
        result["cached_input_tokens"] = cached
    created = data.get("cache_creation_input_tokens") if claude else None
    if type(created) is int and created >= 0:
        result["cache_creation_input_tokens"] = created
    return result


class ContextLimitError(ArvexError):
    """The provider rejected the request because it exceeded the model window."""


class ContextBuilder:
    """Keep the latest request and loaded skills intact; evict older evidence first."""
    def __init__(self, messages, limit=DEFAULT_CONTEXT_LIMIT):
        if type(limit) is not int or not 16_000 <= limit <= 256_000:
            raise ArvexError("context_limit must be between 16,000 and 256,000 characters.")
        self.limit = limit
        self.entries = [(dict(message), index == len(messages) - 1, None) for index, message in enumerate(messages)]

    def append(self, message, *, pinned=False, artifact=None):
        self.entries.append((message, pinned, artifact))

    @staticmethod
    def text_fields(message):
        # Images have their own upload limits and are counted in provider usage.
        return {key: value for key, value in message.items() if key != "images"}

    @staticmethod
    def excerpt(text, limit):
        if len(text) <= limit:
            return text
        half = max(1, (limit - 3) // 2)
        return text[:half] + " … " + text[-half:]

    @staticmethod
    def overhead(instructions, draft, schema):
        return len(instructions) + len(draft or "") + len(json.dumps(schema or {}, ensure_ascii=False)) + 2048

    def compact(self, instructions, draft=None, *, schema=None, force=False):
        """Condense replaceable history before it crowds out the next step."""
        def cost(entry):
            return len(json.dumps(self.text_fields(entry[0]), ensure_ascii=False)) + 2

        overhead = self.overhead(instructions, draft, schema)
        before = overhead + sum(cost(entry) for entry in self.entries)
        if not force and before <= self.limit * .9:
            return None
        optional = [index for index, (_, pinned, _) in enumerate(self.entries) if not pinned]
        if not optional:
            return None
        required = overhead + sum(cost(entry) for entry in self.entries if entry[1])
        target = min(self.limit * .45, before * .65) if force else self.limit * .7
        budget = max(0, min(self.limit - required, max(750, int(target) - required)))
        latest = optional[-1]
        message, _, artifact = self.entries[latest]
        recent_budget = budget - min(1700, budget // 3) if len(optional) > 1 else budget
        kept = {}
        if latest == len(self.entries) - 1:
            original = self.entries[latest]
            if cost(original) <= recent_budget:
                kept[latest] = original
            else:
                content = message["content"]
                label, sep, payload = content.partition("(quoted JSON):\n")
                if sep and "result" in label.lower():
                    prefix = label + sep
                    body = {"truncated": True, "excerpt": self.excerpt(payload, max(4, recent_budget // 3))}
                    try:
                        result = json.loads(payload)
                    except (ValueError, RecursionError):
                        result = None
                    if isinstance(result, dict):
                        for key in ("status", "tool", "operation", "path"):
                            if isinstance(value := result.get(key), str):
                                body[key] = self.excerpt(value, 160)
                    if artifact:
                        body["artifact"] = artifact
                    content = prefix + json.dumps(body, ensure_ascii=False)
                else:
                    content = self.excerpt(content, max(4, recent_budget // 3))
                shortened = ({"role": message["role"], "content": content}, False, artifact)
                if cost(shortened) <= recent_budget:
                    kept[latest] = shortened
        keep_cost = sum(cost(entry) for entry in kept.values())
        earlier = optional[:-1] if latest == len(self.entries) - 1 else optional
        for index in reversed(earlier):
            entry = self.entries[index]
            length = cost(entry)
            if keep_cost + length > recent_budget:
                break
            kept[index] = entry
            keep_cost += length
        budget -= keep_cost
        replaced = [index for index in optional if index not in kept]
        recap_entries = [{"role": self.entries[index][0]["role"],
                          "excerpt": self.excerpt(self.entries[index][0]["content"], 320)}
                         for index in replaced[-8:]]
        artifacts = [self.entries[index][2] for index in replaced if self.entries[index][2]][-20:]
        recap = None
        while recap_entries or artifacts:
            data = {"excerpts": recap_entries, "artifacts": artifacts}
            text = "Compacted context (quoted JSON):\n" + json.dumps(data, ensure_ascii=False)
            candidate = ({"role": "user", "content": text}, False, None)
            if cost(candidate) <= min(budget, 3_000):
                recap = candidate
                break
            (recap_entries or artifacts).pop(0)
        entries = ([recap] if recap else []) + [kept.get(index, entry) for index, entry in enumerate(self.entries)
                                               if entry[1] or index in kept]
        after = overhead + sum(cost(entry) for entry in entries)
        if after >= before:
            return None
        self.entries = entries
        return {"before_characters": before - 2048, "selected_characters": after - 2048, "limit_characters": self.limit}

    def build(self, instructions, draft=None, *, schema=None):
        overhead = self.overhead(instructions, draft, schema)
        chosen = {index for index, (_, pinned, _) in enumerate(self.entries) if pinned}
        if self.entries:
            chosen.add(len(self.entries) - 1)
        size = overhead + sum(len(self.entries[index][0]["content"]) for index in chosen)
        if size > self.limit:
            raise ArvexError("Required instructions, current request, or latest result exceed context_limit. "
                             "Increase the limit or request a smaller result; mandatory instructions were preserved.")
        omitted = []
        for index in range(len(self.entries) - 1, -1, -1):
            if index in chosen:
                continue
            message, _, artifact = self.entries[index]
            length = len(json.dumps(self.text_fields(message), ensure_ascii=False))
            if size + length <= self.limit:
                chosen.add(index)
                size += length
            elif artifact:
                omitted.append(artifact)
        messages = [message for index, (message, _, _) in enumerate(self.entries) if index in chosen]
        if omitted:
            note = "Earlier tool evidence omitted to fit the context budget. Read using read_artifact: " + ", ".join(omitted[:20])
            # The fixed reserve covers this bounded index and message framing.
            messages.insert(0, {"role": "user", "content": note})
        selected = overhead - 2048 + len(json.dumps([self.text_fields(message) for message in messages], ensure_ascii=False))
        if selected > self.limit:
            raise ArvexError("Context framing exceeds context_limit; increase the limit.")
        return messages, {"limit_characters": self.limit, "selected_characters": selected,
                          "included_messages": len(chosen), "omitted_messages": len(self.entries) - len(chosen)}
