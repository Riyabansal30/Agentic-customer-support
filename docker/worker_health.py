"""Worker health check. Prints a redacted message and exits 1 when Neon is unreachable."""

import sys

from sqlalchemy import text

from app.database import redact_secrets, session_scope


def main() -> None:
    try:
        with session_scope() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        sys.stderr.write(redact_secrets(str(exc))[:300] + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
