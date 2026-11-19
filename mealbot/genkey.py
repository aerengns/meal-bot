"""Print a new MASTER_KEY for .env."""

from cryptography.fernet import Fernet

print(Fernet.generate_key().decode())
