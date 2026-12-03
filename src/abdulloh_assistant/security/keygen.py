"""Generate fresh encryption keys: ``python -m abdulloh_assistant.security.keygen``."""

import secrets

from cryptography.fernet import Fernet


def main() -> None:
    print("SESSION_ENCRYPTION_KEY=" + Fernet.generate_key().decode())
    print("BACKUP_ENCRYPTION_KEY=" + secrets.token_urlsafe(48))


if __name__ == "__main__":
    main()
