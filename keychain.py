"""macOS Keychain access via the `security` CLI.

API keys live under service "plaid-finances" (client_id, secret_sandbox,
secret_production). Per-item access tokens live under
"plaid-finances-token-<env>", keyed by Plaid item_id.

Values are written through `security -i` on stdin so tokens never appear
in process arguments.
"""

import subprocess

KEY_SERVICE = "plaid-finances"


def _token_service(env: str) -> str:
    return f"plaid-finances-token-{env}"


def get(service: str, account: str) -> str | None:
    result = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def put(service: str, account: str, value: str) -> None:
    for part in (service, account, value):
        if any(c in part for c in ' "\'\\\n'):
            raise ValueError("unexpected characters in keychain value")
    cmd = f"add-generic-password -U -s {service} -a {account} -w {value}\n"
    result = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True)
    if result.returncode != 0 or "error" in result.stderr.lower():
        raise RuntimeError(f"keychain write failed: {result.stderr.strip()}")


def delete(service: str, account: str) -> None:
    subprocess.run(
        ["security", "delete-generic-password", "-s", service, "-a", account],
        capture_output=True,
    )


def api_keys(env: str) -> tuple[str, str]:
    client_id = get(KEY_SERVICE, "client_id")
    secret = get(KEY_SERVICE, f"secret_{env}")
    if not client_id or not secret:
        raise SystemExit(
            f"Missing Plaid keys in Keychain (service '{KEY_SERVICE}', "
            f"accounts 'client_id' and 'secret_{env}')."
        )
    return client_id, secret


def get_token(env: str, item_id: str) -> str | None:
    return get(_token_service(env), item_id)


def put_token(env: str, item_id: str, token: str) -> None:
    put(_token_service(env), item_id, token)


def delete_token(env: str, item_id: str) -> None:
    delete(_token_service(env), item_id)
