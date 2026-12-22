from .auth import TokenStore, login


def handle_login(request):
    store = TokenStore()
    return login(store, request["user"])


def handle_logout(store, token):
    store.revoke(token)
