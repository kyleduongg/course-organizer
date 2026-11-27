"""Literal terminal rendering for untrusted display strings."""


def safe_terminal_text(value: str) -> str:
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in value)
