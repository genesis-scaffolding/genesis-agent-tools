"""Web search, extraction, fetching, and screenshot utilities."""
from .cli import app as cli_app

METADATA = {
    "description": "Search, read, fetch, and capture public web content safely.",
    "skills": ["web-fetch"],
    "cli_command": "web",
}

__all__ = ["METADATA", "cli_app"]
