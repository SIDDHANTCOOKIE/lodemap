"""Auth helpers."""
TOKEN_TTL = 3600


class TokenStore:
    def __init__(self):
        self.tokens = {}

    def issue(self, user):
        token = make_token(user)
        self.tokens[token] = user
        return token

    def revoke(self, token):
        self.tokens.pop(token, None)


def make_token(user):
    return f"{user}-{hash(user)}"


def login(store, user):
    return store.issue(user)
