def normalize_email(email: str) -> str:
    normalized = email.strip().casefold()
    if not normalized:
        raise ValueError("email must not be blank")
    return normalized
