"""Decode public list responses, including the API's compressed representation."""
import gzip


def read_text(response):
    raw = response.read()
    if getattr(response, "headers", {}).get("Content-Encoding", "").strip().lower() == "gzip":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")

