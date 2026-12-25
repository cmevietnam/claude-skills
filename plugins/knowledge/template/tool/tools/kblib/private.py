"""Values a shared document should not hold: email addresses, phone numbers, public IP addresses, money amounts."""
import ipaddress
import re

EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?![\w-])")
PHONE = re.compile(r"(?<![\w.+/#:-])(?:\+?84|0)(?:[ .-]?\d){9}(?![\w-]|\.\d)")
ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
CURRENCY = r"(?:đ|₫|VND|VNĐ|vnd|vnđ|đồng)(?!\w)"
MONEY = re.compile(r"(?<![\w.,])(?:\d{1,3}(?:[.,]\d{3})+|\d{4,})\s?" + CURRENCY + r"|(?<![\w.,])\d+(?:[.,]\d+)?\s?(?:triệu|tỷ|tỉ)(?!\w)")
# Names reserved for examples (RFC 2606, RFC 6761), and two service accounts that are not people.
EXAMPLE = re.compile(r"(?i)(?:^|[@.])(?:example\.(?:com|org|net)|[\w-]+\.(?:invalid|test|example|localhost))$|^noreply@anthropic\.com$|^git@github\.com$")
EXAMPLE_NETWORKS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]


def key(kind, value):
    """One spelling per value: a phone number is the same with and without spaces, and with +84 for the first 0."""
    if kind == "email":
        return value.lower()
    if kind == "phone":
        return re.sub(r"^\+?84", "0", re.sub(r"[ .-]", "", value))
    return re.sub(r"\s", "", value)


def find(source):
    """(kind, line number, value) for each one, example values left out."""
    for number, line in enumerate(source.split("\n"), 1):
        for found in EMAIL.finditer(line):
            if not EXAMPLE.search(found.group(0)):
                yield "email", number, found.group(0)
        for found in PHONE.finditer(line):
            yield "phone", number, found.group(0)
        for found in ADDRESS.finditer(line):
            try:
                address = ipaddress.ip_address(found.group(0))
            except ValueError:
                continue
            if address.is_global and not address.is_multicast and not any(address in n for n in EXAMPLE_NETWORKS):
                yield "address", number, found.group(0)
        for found in MONEY.finditer(line):
            yield "money", number, found.group(0)
