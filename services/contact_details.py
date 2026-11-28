"""Shared normalization for contact numbers; these are not login credentials."""
import re


def clean_phone(value: str) -> str:
    return re.sub(r"[\s.\-()]", "", value)


def phone_identity(value: str) -> str:
    number = clean_phone(value)
    if number.startswith("+84"):
        return "0" + number[3:]
    if number.startswith("84") and len(number) == 11:
        return "0" + number[2:]
    return number
