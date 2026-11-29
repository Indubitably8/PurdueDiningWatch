from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from dining_bot.data_manager import Config


# Builds an Argon2id hasher with the strength settings from config.json
def _hasher(config: Config) -> PasswordHasher:
    return PasswordHasher(
        time_cost=config.argon2_time_cost,
        memory_cost=config.argon2_memory_cost,
        parallelism=config.argon2_parallelism,
    )


# Turns a password into a hash string to store, e.g. "$argon2id$v=19$m=65536,t=3,p=4$<salt>$<hash>"
# (each hash gets its own random salt, stored inside it)
def hash_password(password: str, config: Config | None = None) -> str:
    return _hasher(config or Config()).hash(password)


# Checks a password against a stored hash. Returns (matches, new hash to store or None).
# A new hash is only returned when the stored one used different Argon2 settings than config.json now has,
# so changing the settings upgrades each password the next time it's used.
def verify_password(stored_hash: str | None, password: str, config: Config | None = None) -> tuple[bool, str | None]:
    if not stored_hash:
        return False, None
    hasher = _hasher(config or Config())
    try:
        hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False, None
    new_hash = hasher.hash(password) if hasher.check_needs_rehash(stored_hash) else None
    return True, new_hash
