"""Decides whether a log line reports a problem."""

ERROR_PATTERN = r"(?i)(?:error|exception)\b|\b(?:fatal|panic|traceback|severe|refused|unavailable|timed?[ -]?out)\b"
