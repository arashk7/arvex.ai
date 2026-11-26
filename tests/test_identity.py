import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from aras.oauth import ISSUER, validate_identity
from aras.security import ArasError

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    jwt = None


@unittest.skipUnless(jwt, "Install .[auth] for cryptographic identity tests")
class IdentityCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def token(self, overrides=None, key=None):
        claims = {"iss": ISSUER, "aud": "client", "sub": "subject", "nonce": "nonce",
                  "iat": int(time.time()), "exp": int(time.time()) + 300}
        claims.update(overrides or {})
        return jwt.encode(claims, key or self.private, algorithm="RS256", headers={"kid": "test"})

    def validate(self, token, **options):
        with patch("jwt.PyJWKClient") as client:
            client.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.private.public_key())
            return validate_identity(token, "client", "nonce", **options)

    def test_valid_signature_and_identity(self):
        self.assertEqual("subject", self.validate(self.token())["sub"])

    def test_wrong_issuer_audience_nonce_expiry_and_identity(self):
        for overrides in ({"iss": "https://attacker.example"}, {"aud": "other-client"},
                          {"nonce": "other-nonce"}, {"exp": 1}, {"sub": ""},
                          {"aud": ["client", "another"], "azp": "another"}):
            with self.subTest(overrides=overrides), self.assertRaises(ArasError):
                self.validate(self.token(overrides))
        with self.assertRaises(ArasError):
            self.validate(self.token(), previous_subject="someone-else")

    def test_forged_signature(self):
        with self.assertRaises(ArasError):
            self.validate(self.token(key=self.other))

    def test_unsigned_token_rejected(self):
        with self.assertRaises(ArasError):
            self.validate(jwt.encode({"sub": "attacker"}, key=None, algorithm="none"))
