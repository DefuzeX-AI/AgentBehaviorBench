"""Let the user answer an Agent's offered options in the terminal chat.

The page renders the same options as buttons. Here they are numbered: a number
sends that option's text, anything else is sent as typed, so the user can still
answer in their own words.
"""
from __future__ import annotations

from collections.abc import Callable


def show_choice(choice, write: Callable[[str], None] = print) -> None:
    if choice.context.strip():
        write(f"  {choice.context.strip()}")
    write(f"  {choice.question.strip()}")
    for number, option in enumerate(choice.options, 1):
        write(f"    {number}) {option}")


def ask_choice(choice, *, read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> str:
    """Show the options and return the text to send as the next turn.

    Returns the chosen option, or the typed text unchanged (including chat
    commands such as /exit, which the caller handles). EOFError and
    KeyboardInterrupt propagate, as they do from ``input``.
    """
    show_choice(choice, write)
    count = len(choice.options)
    prompt = f"Choose 1-{count} or type your own answer: " if count > 1 else "Enter 1 or type your own answer: "
    while True:
        text = read(prompt)
        answer = text.strip()
        if answer.isdigit():
            if 1 <= int(answer) <= count:
                return choice.options[int(answer) - 1]
            write(f"There is no option {answer}; choose 1-{count} or type an answer.")
            continue
        if answer:
            return text
