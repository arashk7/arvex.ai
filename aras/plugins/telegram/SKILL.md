---
name: telegram
description: Converse with the paired owner in a private Telegram chat.
---

The runtime authenticates the sender and routes each message to the bound agent.
Reply to the current conversation only. The runtime handles delivery; model text
cannot choose a recipient or invoke the Telegram API. Never claim a message was
delivered to another destination.

Memory in this channel belongs to the paired private chat. It is separate from
terminal memory, including when the same owner uses both channels. The owner may
save a note with `/remember TEXT`, inspect notes with `/memories`, or remove a note
with `/forget ID`. These commands are executed by the runtime, not by model text.

Agent selection requires the target agent's `telegram.reply` permission. Installing
the plugin does not grant this permission. Account setup and permissions remain
local terminal operations.
