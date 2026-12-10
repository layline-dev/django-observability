"""Made-up credentials for the redaction tests, one per recognized shape.

Each is assembled from parts so that no complete credential-shaped string
appears in the source, where a secret scanner would report it. None of them
was ever valid.
"""

BODY = "4eC39HqLyjWDarjtT1zdp7dc"

BEARER = "Bearer " + "abcdefGHIJ1234.qrstuv"
BASIC = "Basic " + "dXNlcjpwYXNzd29yZA=="
JWT = ".".join(
    ("eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "dozjgNryP4J3jVmN")
)
DATABASE_URL = "postgres://shop:" + "hunter2hunter2" + "@db.internal:5432/shop"
CACHE_URL = "redis://:" + "cachepassword" + "@cache.internal:6379/0"
ERROR_DSN = "https://" + "0123456789abcdef0123456789abcdef" + "@errors.example.com/7"
STRIPE_LIVE = "sk_" + "live_" + BODY
STRIPE_TEST = "sk_" + "test_" + BODY
STRIPE_RESTRICTED = "rk_" + "live_" + BODY
STRIPE_WEBHOOK = "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
SENDGRID = (
    "SG."
    + "ngeVfQFYQlKU0ufo8x5d1A"
    + "."
    + "TwL2iGABf9DHoTf-09kqeF8tAmbihYzrnopKc-1s5cr"
)
NOTION_OLD = "secret_" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefg"
NOTION_NEW = "ntn_" + "1234567890AbCdEfGhIjKlMnOpQrStUvWxYz01234567"
OPENROUTER = "sk-" + "or-v1-" + "0123456789abcdef0123456789abcdef0123456789abcdef"
GENERIC_SK = "sk-" + "proj-" + "0123456789abcdefghijklmnopqrstuv"
AWS_KEY_ID = "AKIA" + "IOSFODNN7EXAMPLE"
AWS_TEMPORARY_KEY_ID = "ASIA" + "IOSFODNN7EXAMPLE"
GOOGLE_ACCESS = "ya29." + "a0AfH6SMBx3J9y8QhO5mN2kLpR7tUvWxYz"
GOOGLE_REFRESH = "1//" + "0gLhYwQ8x3J9yCgYIARAAGBASNwF-L9Ir"
GOOGLE_API_KEY = "AIza" + "SyA1bcDefGhIjKlMnOpQrStUvWxYz012345"
DROPBOX = "sl." + "BxyzABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"
PEM_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"
PEM = PEM_HEADER + "\nMIIEow\nIBAAKC\n" + "-----END " + "RSA PRIVATE KEY-----"
PEM_CUT_SHORT = "-----BEGIN " + "PRIVATE KEY-----" + "\nMIIEvQIBADANBg..."
CARD = "4242" + "4242" + "4242" + "4242"
CARD_SPACED = "4242 4242 " + "4242 4242"
CARD_DASHED = "4242-4242-" + "4242-4242"
CARD_AMEX = "3782" + "82246310005"

# A secret with no recognizable shape. It is caught only as a setting value.
SHAPELESS = "plain-words-with-no-shape"

# Every fake with a shape of its own, by name, for parametrized tests.
SHAPED = {
    name: value
    for name, value in globals().items()
    if name.isupper()
    and name not in {"BODY", "PEM_HEADER", "PEM_CUT_SHORT", "SHAPELESS"}
}
