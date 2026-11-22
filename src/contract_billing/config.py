"""Load local configuration without putting secrets in source code."""

from pathlib import Path

from dotenv import dotenv_values


def load_api_key(env_path: str | Path | None = None) -> str:
    """Read the Anthropic API key from the project's .env file."""
    if env_path is None:
        project_root = Path(__file__).resolve().parents[2]
        env_path = project_root / ".env"

    env_path = Path(env_path)

    if not env_path.is_file():
        raise FileNotFoundError(
            "The .env file was not found in the project folder."
        )

    key = dotenv_values(env_path).get("ANTHROPIC_API_KEY")

    if not key or not key.strip():
        raise ValueError("ANTHROPIC_API_KEY is missing or empty in .env.")

    return key.strip()