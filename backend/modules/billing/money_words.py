"""Format saved INR amounts without recalculating any invoice component."""

from decimal import Decimal

ONES = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
        "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen")
TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _below_thousand(value: int) -> list[str]:
    words = []
    hundreds, value = divmod(value, 100)
    if hundreds:
        words.extend((ONES[hundreds], "Hundred"))
    if value >= 20:
        tens, value = divmod(value, 10)
        words.append(TENS[tens])
    if value:
        words.append(ONES[value])
    return words


def inr_words(amount: Decimal) -> str:
    rupees, paise = divmod(int(amount * 100), 100)
    words = ["Indian Rupees"]
    if not rupees:
        words.append("Zero")
    for divisor, scale in ((10000000, "Crore"), (100000, "Lakh"), (1000, "Thousand")):
        part, rupees = divmod(rupees, divisor)
        if part:
            words.extend(_below_thousand(part))
            words.append(scale)
    words.extend(_below_thousand(rupees))
    if paise:
        words.extend(["and", *_below_thousand(paise), "Paise"])
    words.append("Only")
    return " ".join(words)
