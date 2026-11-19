"""Print the secret keys inside a Google Authenticator export QR code.

In Google Authenticator: menu → Transfer accounts → Export accounts. Scan the
QR code it shows with any QR reader (e.g. the iPhone camera, "copy text") to
get a link starting with otpauth-migration://offline?data=... then run:

    python tools/decode_google_export.py 'otpauth-migration://offline?data=...'

Keep the output private: anyone with a secret key can generate your codes.
"""

import base64
import sys
from urllib.parse import parse_qs, urlparse


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def _fields(buf: bytes):
    """Yield (field_number, value) from a protobuf message (varint and bytes fields only)."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 2:
            length, i = _varint(buf, i)
            value, i = buf[i : i + length], i + length
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        yield number, value


def decode(uri: str) -> list[dict]:
    data = parse_qs(urlparse(uri.strip()).query)["data"][0]
    payload = base64.b64decode(data + "=" * (-len(data) % 4))
    accounts = []
    for number, value in _fields(payload):
        if number != 1:  # 1 = repeated OtpParameters
            continue
        acc = {"secret": "", "name": "", "issuer": ""}
        for n, v in _fields(value):
            if n == 1:
                acc["secret"] = base64.b32encode(v).decode().rstrip("=")
            elif n == 2:
                acc["name"] = v.decode()
            elif n == 3:
                acc["issuer"] = v.decode()
        accounts.append(acc)
    return accounts


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("otpauth-migration://"):
        raise SystemExit(__doc__)
    for acc in decode(sys.argv[1]):
        label = f"{acc['issuer']} – {acc['name']}" if acc["issuer"] else acc["name"]
        print(f"{label}\n  secret: {acc['secret']}\n")
