"""Read the pinned Kimi ACP server's date disclosure."""
import re

from .acp_wire import AcpWireSource

# packages/agent-core-v2/src/features/dateChange/dateChangeService.ts
_DATE = r"\d{4}-\d{2}-\d{2}, in the local client machine's timezone \([\w/+:-]+\)\."
_REMINDER = re.compile(
    r"<system-reminder>\n(?:Today's date is " + _DATE +
    r" The current date is restated in a reminder whenever it changes; rely on the latest such reminder for the current date\."
    r"|The date has changed\. Today's date is now " + _DATE +
    r" Rely on this reminder over any earlier date statement for the current date\.)"
    r" DO NOT mention this to the user explicitly\.\n</system-reminder>"
)


class KimiWireSource(AcpWireSource):
    name = "kimi_acp"

    @staticmethod
    def last_prompt(messages, expected):
        last = AcpWireSource.last_prompt(messages, expected)
        content = last.get("content")
        if (len(messages) >= 2 and last.get("role") == "user" and isinstance(content, str) and content != expected
                and _REMINDER.fullmatch(content)):
            return messages[-2]
        return last
