"""markitdown: convert documents (PDF, DOCX, PPTX, XLSX, images, etc.) and URLs to markdown via Microsoft markitdown."""

from my_extensions.markitdown.cli import app as cli_app

METADATA = {
    "description": "Convert documents (PDF, DOCX, PPTX, XLSX, images, audio, HTML, CSV, JSON, XML, ZIP, EPUB) and URLs to markdown via Microsoft markitdown (invoked through uvx).",
    "skills": [],
    "cli_command": "markitdown",
}

__all__ = ["METADATA", "cli_app"]