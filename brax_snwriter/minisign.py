"""Verification of minisign signatures (https://jedisct1.github.io/minisign/) without dependencies.

Only verification, only of the prehashed kind ('ED': Ed25519 over the BLAKE2b-512 of the file), which
is what current minisign writes. The Ed25519 check follows RFC 8032 and is written for clarity, not
speed: it verifies two signatures per file, which takes a few milliseconds.
"""
import base64
import binascii
import hashlib

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)
_CHUNK = 1024 * 1024


class SignatureError(ValueError):
    """The signature is malformed, made by another key, or does not match the file."""


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    return _P - x if (x & 1) != sign else x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return E * F % _P, G * H % _P, F * G % _P, E * H % _P


def _mul(scalar, point):
    result = (0, 1, 1, 0)
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _decode(raw):
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, 'little')
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


def _same(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def ed25519_verify(public, message, signature):
    """True when signature (64 bytes) is the Ed25519 signature of message by public (32 bytes)."""
    if len(public) != 32 or len(signature) != 64:
        return False
    A, R = _decode(public), _decode(signature[:32])
    s = int.from_bytes(signature[32:], 'little')
    if A is None or R is None or s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), 'little') % _L
    return _same(_mul(s, _G), _add(R, _mul(h, A)))


def _b64(text, length, what):
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise SignatureError(f'The {what} is not valid.') from None
    if len(raw) != length:
        raise SignatureError(f'The {what} is not valid.')
    return raw


def file_digest(path):
    """The BLAKE2b-512 of a file, which a prehashed minisign signature signs."""
    digest = hashlib.blake2b(digest_size=64)
    with open(path, 'rb') as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.digest()


def verify(public_key, signature_text, digest):
    """Checks a .minisig text against a file digest (file_digest). Returns the trusted comment.

    public_key: the base64 minisign public key. Raises SignatureError when the signature was made by
    another key, is of an unsupported kind, or does not match the file or its trusted comment.
    """
    key = _b64(public_key, 42, 'public key')
    if key[:2] != b'Ed':
        raise SignatureError('The public key is not valid.')
    lines = [line.strip() for line in str(signature_text).replace('\r', '').split('\n') if line.strip()]
    if len(lines) != 4 or not lines[0].startswith('untrusted comment:') or not lines[2].startswith('trusted comment: '):
        raise SignatureError('The signature file is not a minisign signature.')
    signature = _b64(lines[1], 74, 'signature')
    comment = lines[2][len('trusted comment: '):]
    if signature[:2] != b'ED':
        raise SignatureError('The signature is of a kind this app does not check (not prehashed).')
    if signature[2:10] != key[2:10]:
        raise SignatureError('The signature was made by another key than the one built into this app.')
    if not ed25519_verify(key[10:], digest, signature[10:]):
        raise SignatureError('The signature does not match the file.')
    if not ed25519_verify(key[10:], signature[10:] + comment.encode('utf-8'), _b64(lines[3], 64, 'signature')):
        raise SignatureError('The signature does not match its comment.')
    return comment
