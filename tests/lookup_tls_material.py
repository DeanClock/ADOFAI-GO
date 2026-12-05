import base64
import textwrap


CERTIFICATE = "MIIC0zCCAbugAwIBAgIIYc1uirmeuzowDQYJKoZIhvcNAQELBQAwFDESMBAGA1UEAxMJbG9jYWxob3N0MB4XDTIwMDEwMTAwMDAwMFoXDTQwMDEwMTAwMDAwMFowFDESMBAGA1UEAxMJbG9jYWxob3N0MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAzURrJ96IWUwI0kZUje19mgimMv95TL8J3p8UZuNDNTnS1w5t1GJzZn1/22HPF3ouDGZ5qhYG8xGiMEMOEjRrFBoCLeMByeDWLCtmZSfLrf+vKBcaby+pkJSS0hbM65hFUIKsbU3oJY11RTfH3KMhKMKvcTKEp9N8MhvWvF6wurKZDCKUkbMW7PsUFy7NBvhQc5K1SGko1mXjKLVNXAjlevqTOVzFqBvCkLWDERmn0dR7o+oUCt0D4uLtu5S5F2tJ+0UCvIr1nXoxY8y2cL6TQylF3fjG/onXl6JIFopX/vzpkRsGmyzjf3B83PD2yEx0kIGS5zoU3Fi2QhNOwkPsYQIDAQABoykwJzAPBgNVHRMBAf8EBTADAQH/MBQGA1UdEQQNMAuCCWxvY2FsaG9zdDANBgkqhkiG9w0BAQsFAAOCAQEAFVl8QsVvKstsxTn01qr2Js2XhIgBzq9vKyxYPOqizU4jsD+jPpZhJCpYT/in8FM7fMywMLxlgl/a42I/J7oIsZn+eLinTMho/JPZxDjsgulDvMA2r7rTDnt8H474tTCLy4Qt0t8ZnEv+tJZDYTv1Zhda2OODyQvyFfvitnxNW1fYLnWWd5X9RH7Cmei6A2AnL3oSri1AJWStKH5CyxQmbY/JZWFu+aJZ+MmpW/IWD+hGKk/FeLZalb7zq8DDJERSwcZkuUt6Pvmmvr1axsHIu7TjGm7Fs5wHM664E2G1NoL8FoR8o/mGyLjPvEmrnEk+X6l8is9+nNxMyXGRaSMIZA=="
EXPIRED_CERTIFICATE = "MIIC1DCCAbygAwIBAgIJAIvH3Dwrgv5TMA0GCSqGSIb3DQEBCwUAMBQxEjAQBgNVBAMTCWxvY2FsaG9zdDAeFw0wMDAxMDEwMDAwMDBaFw0wMTAxMDEwMDAwMDBaMBQxEjAQBgNVBAMTCWxvY2FsaG9zdDCCASIwDQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAM1EayfeiFlMCNJGVI3tfZoIpjL/eUy/Cd6fFGbjQzU50tcObdRic2Z9f9thzxd6LgxmeaoWBvMRojBDDhI0axQaAi3jAcng1iwrZmUny63/rygXGm8vqZCUktIWzOuYRVCCrG1N6CWNdUU3x9yjISjCr3EyhKfTfDIb1rxesLqymQwilJGzFuz7FBcuzQb4UHOStUhpKNZl4yi1TVwI5Xr6kzlcxagbwpC1gxEZp9HUe6PqFArdA+Li7buUuRdrSftFAryK9Z16MWPMtnC+k0MpRd34xv6J15eiSBaKV/786ZEbBpss439wfNzw9shMdJCBkuc6FNxYtkITTsJD7GECAwEAAaMpMCcwDwYDVR0TAQH/BAUwAwEB/zAUBgNVHREEDTALgglsb2NhbGhvc3QwDQYJKoZIhvcNAQELBQADggEBAMF89c+Py0pk7mBf3qrRLZTPxYQAiE/s5b92QmDfnhglYUENwmj33kRQdRGFqX1U90q7NhwIdlQNe1Vsfz9bNyH9oU9KevXbrsN1bnaoRhqVs31esJagw9A9wsiUX0zznx5JUuHj3BLtLv9sBS8cXkq5sv0y+TiRFALtbzBSh8O8KRyNwkQxS6SgLJzvwQBToebEC/uBcCzXZOPClRCi0yo4NkACHPpG6LQTzYHlxstpSttpIbFQbbd8ZJNwyUBN3uWjF1jDt336X4U5s46RCSlkYiXB7JwUKNnxRemygve10QJPDOZ42pe1Q9QUbUnBG+7sqlbtYUSvo1zx0KikzZc="
RSA_PARAMETERS = (
    "zURrJ96IWUwI0kZUje19mgimMv95TL8J3p8UZuNDNTnS1w5t1GJzZn1/22HPF3ouDGZ5qhYG8xGiMEMOEjRrFBoCLeMByeDWLCtmZSfLrf+vKBcaby+pkJSS0hbM65hFUIKsbU3oJY11RTfH3KMhKMKvcTKEp9N8MhvWvF6wurKZDCKUkbMW7PsUFy7NBvhQc5K1SGko1mXjKLVNXAjlevqTOVzFqBvCkLWDERmn0dR7o+oUCt0D4uLtu5S5F2tJ+0UCvIr1nXoxY8y2cL6TQylF3fjG/onXl6JIFopX/vzpkRsGmyzjf3B83PD2yEx0kIGS5zoU3Fi2QhNOwkPsYQ==",
    "AQAB",
    "ddKZ926isS8VuS0ph7YUbIAedhNymvzlO2XwngZBI6InRc5AeLJyLxhGdbS03HMDT5baqyitoIQ0pqM2xnhUJluveItfEXP/O6dFxTaMkTm8XrS0NbIUEKtXg0QXJ/xlfQsk0jDv2e5SrAKStDDm7bCiZ8Vpo7OfDFwybDmmE+M888c7KCumT9IsYQwKSia5Djjzc1Ne7OGUb9ZvDLYD2G0XiSC7pORZiUle0QqBX7zd9ny3LU17BHO44BPEQ/nwP0JNiythFmhxr9L8qgb7jK7Wi3XPmvykYaEIlRRL9vNvMk6gLapGOsZFbbBBms/WxzJTHwVTx4C9DHAmoiFPyQ==",
    "3qLax8SyDMOkj7kygVCR/MXfTqjIlADqNmUJXdgoIUGN33MHgq7N4WfBSYEAVnq3LjQZ3SlTxju/LZcQU9vEBIjsg+wscyCzyfSVnEC8+GGGEbTB2KWQj8UwuVr4586F/df4q+3/IM4/LGq6sLaJExlH8wKlPOWXVbMJ4vZd60c=",
    "7Ac6qNUR0XM54RLWzaaT0Y4/MlSBW2/Lqx8WZBTSmBwS8PPUxe/KXzWXjNs7xtaPxNUgFUbLNXI7B3MPHIOK7sRN7ZtniB+kOjfwOqRFBU3hFRYP6oR/m2AGJ9YkuVnUuTBq+f/Do97vI3owndYVvZ2Ldl8nkrHCnKsX76qwbxc=",
    "eUsueLG/81ZPfIIAcxVrQ9Sl8ZvhE0lgUNxA+yC91Eh7u+ZWjCsiPZCibKJchcD7ta9q++P9IT4BzRvFKHrN006p1MHCAcMqUHfxXpyil4vCWDkrdxXUqY9cGU/n1Zrdw0t7zmeunLfhERjgt0/rZD1cxpeFYKURCv6s/zsMNhc=",
    "4ZK/IyAPWWeQR2Uj2YN7/mi+STGuN18O/UpGsfuckTczewjtrwZPGNM1Na9I3+2rlWhCs1LnXvr/I015gbzOCQefmphNSDFFWUag1sqsFDesB+T/7RgYhLwu5d+pVWNfBGYbtzYTGggz8GoVEKPMP13ULZsfTPmKjwSNacZtvJ0=",
    "2f/2ouCo3mBhZkKG3ivUpb1TWcx2C95xefBGiNonuBMf1WVbqF45QfMVjOG5Lm50MyH1xJ+S51ZWnX1XI/cT/f+TYmStIBLmBU9maWXO+Z5qlydLAyJpNr2uJ2wWOOenHl+hao46JX6LtygvEv6ROI2A0nnyN/bT3GgWdA4SrGM=",
)
UNRELATED_CA = "MIIC1zCCAb+gAwIBAgIIW0rn/iktt8gwDQYJKoZIhvcNAQELBQAwITEfMB0GA1UEAxMWc3ludGhldGljLXVucmVsYXRlZC1jYTAeFw0yMDAxMDEwMDAwMDBaFw00MDAxMDEwMDAwMDBaMCExHzAdBgNVBAMTFnN5bnRoZXRpYy11bnJlbGF0ZWQtY2EwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQDN0+Z6p/rhLHk+7rl2LZb34Suo2L2niBFUuFaAMgYWgNwLzDR0nf55WtnqaGta86qxzsxWXOP91Ye2MiUepiYr5TlLGuqhNIDTqkQ7ZHI3oQ4SrDUVnR0eJHprWouNNdeMM8j2N/KKOIe/3zVDMKIclrjVGD6tJABDuGu6picPNF5MANeDPBpWEgWVpQfuJn4uqqPBUG5gm+KvDhLUyn5YVQO1lN3LCb2h17KoLtWKERuFuAgWPDmSRo3FAFGjxB2/jNi7U4ZLt/KHEmtBtEfkqQN0QBEe7CubAc0X+0Q4NwDWr0wxuJz3rlwnFMcf14at5zCiaOnYVaxLsg+qdEktAgMBAAGjEzARMA8GA1UdEwEB/wQFMAMBAf8wDQYJKoZIhvcNAQELBQADggEBAJqzuAbBtRWUXgmN5Y3FiAnUppShHyYr0+nWn4z/F5aSYuGCwK4WALkFvY2f9BimW9Yw6ikcq4nHHBo44S2iqoDKlBFbaHjrKGb3fkN/awzFxPcypnoHK8muwJrS/c1J+QsCbObm2mkilkBnCApXSnndFOpOzo4oyuFjkDlWM46H4PXzbquY+o2/IbpV3Ktxwq/OYDwNOQc7/GCPWKASldA3rN1WdWG0UpunJJnSnMEOCPlT5gbUjJ+Ji72Pxa6XMFFzfHK+W81CiufwEwYrgRw64/Fo2ckNakW1HuypAHmrr25l7Qzq4q0HiRPM4tAETP+gmUcWu6MkQyhDkCcVDC4="


def write_unrelated_ca(directory):
    path = directory / "synthetic-unrelated-ca.pem"
    path.write_text(_pem("CERTIFICATE", base64.b64decode(UNRELATED_CA)), encoding="ascii")
    return path


def _der(tag, payload):
    length = len(payload)
    encoded_length = bytes([length]) if length < 128 else length.to_bytes((length.bit_length() + 7) // 8, "big")
    if length >= 128:
        encoded_length = bytes([128 + len(encoded_length)]) + encoded_length
    return bytes([tag]) + encoded_length + payload


def _pem(label, payload):
    encoded = base64.b64encode(payload).decode("ascii")
    return f"-----BEGIN {label}-----\n" + "\n".join(textwrap.wrap(encoded, 64)) + f"\n-----END {label}-----\n"


def write_tls_material(directory, expired=False):
    integers = [_der(2, b"\x00")]
    for encoded in RSA_PARAMETERS:
        raw = base64.b64decode(encoded)
        integers.append(_der(2, b"\x00" + raw if raw[0] & 128 else raw))
    private_key = directory / "synthetic-key.pem"
    private_key.write_text(_pem("RSA PRIVATE KEY", _der(48, b"".join(integers))), encoding="ascii")
    certificate = directory / "synthetic-certificate.pem"
    certificate.write_text(
        _pem("CERTIFICATE", base64.b64decode(EXPIRED_CERTIFICATE if expired else CERTIFICATE)),
        encoding="ascii",
    )
    return certificate, private_key
